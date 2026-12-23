# FONBET AI BETTING RESEARCH PLATFORM

## 0. Назначение документа

Этот документ является техническим контрактом и архитектурным заданием для coding-agent / нейросети, которая будет реализовывать проект.

Цель проекта — построить локально разворачиваемую исследовательскую платформу, которая собирает временной ряд линии и состояния матчей с FON.BET, обучает отдельные модели по видам спорта, формирует виртуальные ставки, проверяет их через независимый `bet-manager`, рассчитывает результат и накапливает историю для последующего обучения.

В проекте обязательно существует режим `SIMULATION`, в котором используется только виртуальный баланс. Реальный денежный executor в первой версии не реализуется и не должен включаться по умолчанию.

Официальный сайт FON.BET: https://fon.bet/. На текущей линии присутствуют как prematch, так и live-события и множество видов спорта; структура live-линии содержит состояние матча, счет/игровое время и коэффициенты рынков. Сайт также публикует страницу результатов завершенных событий. См. официальные страницы `/`, `/live/...` и `/results`.

Важно: перед эксплуатацией парсера необходимо отдельно проверить актуальные условия использования сайта, robots.txt, технические ограничения и допустимый способ автоматизированного доступа. Общий Web Research fetcher не реализует обход CAPTCHA, антибот-защиты, авторизации или иных защитных механизмов. Явно запрошенное пользователем локальное восстановление Flashscore изолировано отдельным opt-in транспортом; его границы описаны в разделе «Локальное восстановление доступа Flashscore».

---

# 1. Главные архитектурные принципы

1. **Источник истины для live-данных — FON.BET collector.** Не использовать бесплатные спортивные API для счета/времени/коэффициентов.
2. **Внешние источники теннисных данных допускаются по отдельной capability и покрытию тура.** Подтверждённые результаты, статистика и point-by-point поступают через source adapters с временем доступности, полнотой и происхождением; они не заменяют Fonbet score, status или odds связанного события. Общий web research остаётся дополнительным контекстным сигналом для LLM.
3. **Каждый вид спорта изолирован.** Общие компоненты работают через абстракции, но признаки, состояние матча, рынки, labels и ML-модели принадлежат конкретному `sport_adapter`.
4. **LLM не является основной predictive model.** Числовая ML-модель рассчитывает вероятности; LLM выступает дополнительным аналитическим агентом.
5. **Никакого свободного текста между сервисами.** Межсервисные решения передаются через versioned JSON/Pydantic schemas.
6. **Каждое решение воспроизводимо.** Сохраняются timestamp, входные данные, версии моделей, feature version, odds snapshot, LLM prompt version и итоговое решение.
7. **Никакого data leakage.** При обучении разрешены только данные, существовавшие на момент `decision_timestamp`.
8. **Сначала backtest/paper trading.** Реальная интеграция с приемом ставок не является частью MVP.
9. **Иммутируемый финансовый журнал.** Баланс не изменяется прямым `UPDATE`; изменение баланса — результат ledger entries.
10. **Fail closed.** При устаревших коэффициентах, неизвестном статусе матча, ошибке валидатора, несовпадении версии данных или недоступности необходимого источника ставка отклоняется.

---

# 2. Общая схема системы

```text
                         ┌─────────────────────┐
                         │       Frontend       │
                         │ dashboard / charts   │
                         └──────────┬──────────┘
                                    │ REST/WebSocket
                                    ▼
                         ┌─────────────────────┐
                         │       Backend       │
                         │ FastAPI / API       │
                         │ orchestration       │
                         └───┬────┬────┬──────┘
                             │    │    │
                ┌────────────┘    │    └──────────────┐
                ▼                 ▼                   ▼
       ┌────────────────┐ ┌───────────────┐  ┌────────────────┐
       │   Collector    │ │ Neural / ML   │  │ Web Research  │
       │ FON.BET        │ │ inference     │  │ + browser      │
       │ Playwright     │ │ training      │  │ + search       │
       └───────┬────────┘ └───────┬───────┘  └───────┬────────┘
               │                  │                  │
               └──────────┬───────┴──────────┬───────┘
                          ▼                   ▼
                    ┌────────────────────────────┐
                    │ Redis Streams / job queue  │
                    └─────────────┬──────────────┘
                                  ▼
                     ┌────────────────────────┐
                     │       Bet Manager      │
                     │ validation / risk      │
                     │ decision / simulation  │
                     └────────────┬───────────┘
                                  ▼
                     ┌────────────────────────┐
                     │ PostgreSQL + Timescale │
                     │ history / time-series  │
                     └────────────┬───────────┘
                                  │
              ┌───────────────────┴───────────────────┐
              ▼                                       ▼
      ┌────────────────┐                     ┌────────────────┐
      │ MinIO / object │                     │ Model Registry │
      │ raw snapshots  │                     │ model artifacts│
      └────────────────┘                     └────────────────┘
```

---

# 3. Docker Compose topology

Минимальный состав контейнеров:

```text
frontend
backend
collector
neural
llm
research
bet-manager
worker
postgres
redis
minio
```

Опционально после стабилизации:

```text
prometheus
grafana
loki
```

Для MVP не нужно делать 20 микросервисов. Некоторые компоненты могут оставаться отдельными Python processes внутри одного image, но логические границы должны сохраняться.

Рекомендуемый стек:

- `frontend`: Next.js + TypeScript.
- `backend`: Python + FastAPI + Pydantic.
- `collector`: Python + Playwright/Chromium.
- `neural`: Python + PyTorch + scikit-learn + LightGBM/XGBoost при необходимости.
- `llm`: llama.cpp server или совместимый локальный inference server.
- `research`: Python + Playwright + HTML extraction + SearXNG или другой конфигурируемый search backend.
- `bet-manager`: Python.
- `worker`: Celery/RQ/ARQ либо Redis Streams consumer. Для MVP предпочтителен простой Redis Streams worker.
- `db`: PostgreSQL с TimescaleDB extension.
- `object storage`: MinIO.

---

# 4. Почему PostgreSQL + TimescaleDB

Система генерирует временные ряды. Polling каждые 5–10 секунд быстро создает большой объем данных, особенно когда у одного события десятки рынков.

TimescaleDB нужен для:

- hypertables;
- time-based partitioning;
- compression;
- retention policies;
- быстрых запросов по временным диапазонам;
- агрегирования odds/state history.

Не создавать отдельную базу на каждый спорт. Использовать одну БД и поле `sport_code`, но каждое sports-specific расширение иметь отдельные таблицы/JSONB-модули при необходимости.

---

# 5. Главный жизненный цикл события

```text
FON.BET page
    ↓
collector poll
    ↓
raw snapshot
    ↓
parser
    ↓
canonical event model
    ↓
normalization
    ↓
DB + event bus
    ↓
feature builder
    ↓
ML prediction
    ↓
optional web research
    ↓
LLM structured verdict
    ↓
bet proposal
    ↓
bet-manager validations
    ↓
virtual execution
    ↓
virtual ledger
    ↓
settlement
    ↓
training dataset / analytics
```

---

# 6. Collector FON.BET

## 6.1 Ответственность

Collector только собирает данные и нормализует их. Он не должен принимать решения о ставках.

Collector обязан уметь:

- получать список событий;
- определять `sport_code`;
- извлекать FON.BET event identifier;
- извлекать названия участников;
- извлекать турнир/лигу;
- извлекать scheduled start;
- определять prematch/live/finished/suspended;
- извлекать live clock;
- извлекать период/set/quarter/etc.;
- извлекать текущий счет;
- извлекать доступные рынки;
- извлекать selections и odds;
- фиксировать, что рынок временно закрыт;
- сохранять время фактического наблюдения;
- сохранять checksum/hash snapshot.

## 6.2 Polling

Для каждого активного контекста polling interval должен быть псевдослучайным:

```python
delay = random.uniform(5.0, 10.0)
```

Не использовать жесткий `sleep(5)` или `sleep(10)`.

Рекомендуется дополнительно иметь:

- exponential backoff при HTTP/browser errors;
- circuit breaker;
- concurrency limit;
- page timeout;
- graceful shutdown;
- health endpoint;
- счетчики ошибок;
- логирование количества событий и времени парсинга.

Для каждой страницы/категории не создавать новый Chromium process на каждом polling cycle. Использовать долгоживущий browser context с контролируемым количеством страниц.

## 6.3 Raw data

На каждый poll создавать raw envelope:

```json
{
  "source": "fonbet",
  "collector_version": "1.0.0",
  "collected_at": "2026-10-08T17:42:12.381Z",
  "source_timestamp": null,
  "sport_code": "football",
  "page_type": "live",
  "url": "...",
  "content_hash": "sha256:...",
  "payload": {}
}
```

Raw snapshot сохраняется в MinIO. Нормализованные сущности — в PostgreSQL/TimescaleDB.

Для Fonbet live feed коллектор сохраняет отдельный content-addressed объект вербатимных исходных строк live tennis events/child events и их sport ancestors до нормализации, вместе с URL источника, `collected_at`, hash, версией collector и явной областью capture. Нерелевантный multi-sport каталог и часто меняющиеся score/odds секции не копируются: они уже сохраняются нормализованными во временной истории. Redis Stream получает только `source_payload_s3_key` и `source_payload_hash` рядом с нормализованным snapshot; исходные строки не дублируются в очереди и БД. Повторный неизменившийся payload повторно не загружается в S3 в рамках процесса. Поля рынка/формата не выводятся из турнирного текста, счёта или гендера; PIT timestamp формируется временем первого наблюдения источникового значения.

Тот же Fonbet line endpoint используется для discovery prematch singles в ближайшие 48 часов. Полный multi-sport ответ не публикуется: сохраняются исходные строки выбранных теннисных событий, цепочка sport ancestors и только факторы победителя матча `921/923`. Prematch discovery выполняется не чаще раза в 5 минут; в `fonbet.raw` публикуются только новые или изменившиеся события со статусом `prematch`, `is_live=false`, исходным `startTime` и архивными provenance-полями. Prematch envelope не выполняет live-board reconciliation и не может перевести уже live/terminal event обратно в prematch. Research worker использует существующий six-hour horizon для подготовки профилей. Это создаёт своевременные наблюдения события и запускает подготовку, но само по себе не подтверждает PIT: format, surface, identities и serve metrics должны быть получены и проверены отдельно.

Если данные не изменились, normalized duplicate rows не создавать. Raw polling может сохраняться либо агрегироваться в зависимости от retention policy.

При восстановлении `fonbet.raw` сохраняется исходный `collected_at` из payload (fallback — timestamp envelope), а не время повторной обработки. Consumers повторно claim-ят оставшиеся в pending сообщения после истечения lease. Исторический replay дописывает исходные snapshots, но не запускает live cleanup, не изменяет `last_seen_at` и не откатывает более новое состояние/счёт/результат матча.

Полный офлайн restore API-Tennis может сохранять source observations, result history и PBP без немедленного canonical projection (`import_api_tennis_archive.py --skip-canonical-projection`). Этот режим нужен для изолированной проверки/восстановления большого архива; canonical linking остаётся отдельным checkpointed процессом, неоднозначные identities автоматически не сливаются.

---

# 7. Каноническая модель матча

Match/Event является долгоживущей сущностью, snapshot — отдельным наблюдением.

Рекомендуемые поля `events`:

```text
id UUID
source TEXT = fonbet
source_event_id TEXT
sport_code TEXT
league_id TEXT
league_name TEXT
season TEXT nullable
round TEXT nullable
stage TEXT nullable
home_participant_id TEXT
home_name TEXT
away_participant_id TEXT
away_name TEXT
scheduled_start_at TIMESTAMPTZ
first_seen_at TIMESTAMPTZ
last_seen_at TIMESTAMPTZ
started_at TIMESTAMPTZ nullable
finished_at TIMESTAMPTZ nullable
status TEXT
current_period TEXT nullable
current_score JSONB
metadata JSONB
created_at TIMESTAMPTZ
updated_at TIMESTAMPTZ
```

Для индивидуальных видов спорта вместо `home/away` использовать generic participants. Футбол/хоккей/баскетбол могут иметь team participants, теннис — player participants.

Не полагаться только на названия команд для identity. Основной ключ: `source + source_event_id`. Для резервного dedup использовать нормализованные имена + scheduled start + league.

---

# 8. Timeline/state snapshots

Таблица `event_state_snapshots` должна хранить каждое наблюдаемое состояние.

Минимальный набор:

```text
id UUID
observed_at TIMESTAMPTZ
source_event_id TEXT
event_id UUID
sport_code TEXT
status TEXT
match_clock_ms BIGINT nullable
period TEXT nullable
period_index INT nullable
score_home INT nullable
score_away INT nullable
score_detail JSONB
participants_state JSONB
sport_state JSONB
source_snapshot_id UUID
```

`score_detail` и `sport_state` нужны для спортивно-специфических параметров.

Примеры:

Football:

```json
{
  "red_cards": {"home": 0, "away": 1},
  "yellow_cards": {"home": 2, "away": 3},
  "period": "2H",
  "clock_seconds": 3840,
  "score": {"home": 1, "away": 0}
}
```

Hockey:

```json
{
  "period": 3,
  "clock_seconds": 1120,
  "penalties": {"home": 2, "away": 4},
  "score": {"home": 3, "away": 2}
}
```

Basketball:

```json
{
  "quarter": 4,
  "clock_seconds": 137,
  "score": {"home": 81, "away": 78},
  "team_fouls": {"home": 4, "away": 2}
}
```

Tennis:

```json
{
  "set": 2,
  "game": 5,
  "point": "30-15",
  "sets": {"home": 1, "away": 0}
}
```

Не смешивать смысл полей разных видов спорта в общей плоской схеме.

---

# 9. Odds history

Отдельная hypertable `odds_snapshots`.

Поля:

```text
id UUID
observed_at TIMESTAMPTZ
event_id UUID
source_event_id TEXT
sport_code TEXT
market_id TEXT
market_type TEXT
market_name TEXT
selection_id TEXT
selection_name TEXT
line_value NUMERIC nullable
odds NUMERIC
status TEXT
suspension_reason TEXT nullable
is_live BOOLEAN
raw_market JSONB
source_snapshot_id UUID
```

Очень важно хранить:

- timestamp наблюдения;
- odds;
- линию/handicap/total;
- market type;
- selection;
- live/prematch;
- suspended/open;
- источник snapshot.

Odds не обновлять путем изменения старой строки. Каждое изменение — новый snapshot.

---

# 10. Deduplication и изменение коэффициентов

Для odds вычислять canonical key:

```text
event_id + market_type + line_value + selection_id
```

Если `odds`, `status` и значимые поля не изменились, не обязательно создавать полноценную normalized запись на каждом poll. Однако следует иметь возможность восстановить observation cadence из raw snapshots или lightweight observation table.

Для ML нужны оба типа данных:

1. state observations — что происходило каждые 5–10 секунд;
2. change events — когда реально изменились odds/status.

Рекомендуется хранить и `odds_change_events`, и более компактные state snapshots.

---

# 11. Sports plugin architecture

Каждый спорт должен реализовывать интерфейс вида:

```python
class SportAdapter(Protocol):
    sport_code: str

    def normalize_event(self, raw_event) -> CanonicalEvent: ...
    def normalize_state(self, raw_event) -> EventState: ...
    def normalize_markets(self, raw_event) -> list[MarketSnapshot]: ...
    def build_features(self, history: EventHistory, now: datetime) -> FeatureVector: ...
    def supported_markets(self) -> list[str]: ...
    def outcome_label(self, event_result, market, selection): ...
    def validate_state(self, state: EventState) -> ValidationResult: ...
```

Первый релиз лучше делать только для одного спорта, например football. После стабилизации добавлять hockey/basketball/tennis как отдельные adapters.

Структура:

```text
sports/
  core/
    interfaces.py
    registry.py
    schemas.py
  football/
    adapter.py
    parser.py
    state.py
    markets.py
    features.py
    labels.py
    model.py
  hockey/
    ...
  basketball/
    ...
  tennis/
    ...
```

Добавление нового спорта должно требовать реализации adapter + tests + model pipeline, а не изменения backend/bet-manager schemas.

---

# 12. Feature engineering

## 12.1 Общие признаки

Примеры:

- текущие odds;
- implied probability;
- normalized no-vig probability;
- odds delta за 5/10/30/60/300 секунд;
- скорость изменения odds;
- ускорение изменения odds;
- время до kickoff или время с начала матча;
- status transitions;
- score difference;
- momentum proxies из изменений рынков;
- market suspension frequency;
- spread/total line movement;
- volatility;
- market consistency.

## 12.2 Спорт-specific

Football:

- minute;
- score;
- red/yellow cards, если доступны на FON.BET;
- period;
- corners/other markets, только если достоверно собираются.

Hockey:

- period;
- time;
- score;
- penalties;
- shots/faceoffs, только если есть на источнике.

Basketball:

- quarter;
- game clock;
- score;
- point differential;
- available team/statistic markets.

Tennis:

- set;
- game;
- point score;
- set score;
- odds movement.

Никогда не подставлять отсутствующий статистический показатель как `0`. Использовать `NULL`/missing indicator.

---

# 13. Implied probability и value

Для рынка с взаимоисключающими исходами:

```text
raw_p_i = 1 / odds_i
no_vig_p_i = raw_p_i / sum(raw_p_j)
```

Основная модель должна возвращать вероятности, а не только class label.

Для выбранного исхода:

```text
model_probability = p_model
market_probability = p_no_vig
edge = p_model - p_no_vig
fair_odds = 1 / p_model
```

Полезно дополнительно считать:

```text
expected_return = p_model * odds - 1
```

При этом решение о ставке не должно зависеть от одного `edge` — необходимы calibration, uncertainty и risk limits.

---

# 14. ML architecture

Начать не с deep learning, а с robust baseline.

Рекомендуемый baseline:

1. Logistic Regression / calibrated linear model.
2. LightGBM/XGBoost.
3. Calibration layer.
4. Только после baseline — temporal neural network / transformer / GRU при наличии достаточного объема данных.

Причина: история изменения линии часто уже содержит значительную информацию, а сложная модель без правильной временной валидации легко переобучается.

Калибратор боевых линий учится на последних 20% матчей обучающего окна (`temporal_holdout`), а не на случайных строках тех же матчей. Смена этой схемы — minor-версия и остаётся `SHADOW` до promote.

Стенд `services/neural/app/compare` сравнивает на одних и тех же матчах вероятность букмекера без маржи, Elo/Glicko по канонической истории, логистическую регрессию, HistGradientBoosting и CatBoost. Отдельной ставкой Markov больше не является: его вероятность входит в остаток как разница логитов с линией, а сам выход ограничен отрезком от 0.02 до 0.98. Остаток — это логистическая регрессия и HistGradientBoosting, которые сдвигают логит линии не больше чем на 0.35 и не видят рыночную вероятность среди признаков. Они учатся на второй половине validation. Срезы ATP/WTA, challenger и ITF считаются отдельно, если в тесте уровня хотя бы 200 матчей. CatBoost считается на CPU. `beats_market` требует, чтобы доверительный интервал разницы log loss был целиком ниже нуля, Brier не был хуже линии больше чем на 0.02, а в тесте было не меньше 100 матчей. Положительный ROI сам по себе модели в реестр не переводит. Результат пишется в `experiment_results`.

Теннис считает матч и сеты одной линией `tennis_v2.0.0`. Вход — лента счёта до среза: каждое очко и скобки сетов, плюс слот рынка. Закрытый сет остаётся фактом для матча, даже если вердикт по нему не успели поставить. При спорной картине вердикт матча ждёт. Метка сета приходит, когда сет закрылся или когда известен итог. Без своих котировок сетов эту версию не обучают. `tennis_v1.0.0` сеты не видит.

## ML output

```json
{
  "prediction_id": "uuid",
  "event_id": "uuid",
  "sport_code": "football",
  "market_type": "1X2",
  "selection_id": "home",
  "probability": 0.583,
  "fair_odds": 1.715,
  "market_probability": 0.545,
  "edge": 0.038,
  "confidence": 0.71,
  "model_version": "football_lgbm_v17",
  "feature_version": "football_features_v5",
  "input_snapshot_at": "...",
  "created_at": "..."
}
```

---

# 15. Temporal validation

Запрещен случайный `train_test_split` для основного backtest.

Использовать:

```text
train:  T1 ---------------- T2
valid:                         T2 ---- T3
train:  T1 ----------------------- T3
valid:                                  T3 ---- T4
...
```

То есть walk-forward validation.

Дополнительно сделать purge/embargo вокруг границ, если rolling features используют данные близко к следующей части выборки.

Стенд сравнения делит историю на три периода: обучение, выбор параметров и калибратора, замороженный тест. Все срезы одного матча лежат в одной части. Список тестовых `event_id` сохраняется. Повторный подбор, который задевает эти матчи, отклоняется. Isotonic-калибровка выбирается только если в калибровочной части не меньше 1000 независимых матчей.

Каждая training sample должна иметь:

```text
event_id
decision_timestamp
feature_cutoff_timestamp
market_snapshot_id
label_timestamp
model_version
dataset_version
```

---

# 16. Dataset generation

Training sample строится не из финального результата напрямую, а как point-in-time snapshot:

```text
decision_timestamp
        ↓
взять только snapshots <= decision_timestamp
        ↓
build features
        ↓
получить model target из финального результата
```

Модель учится на срезах с реальной линией, потому что в лайве она считает вероятность на всей ленте матча. Длинный матч сжимается до равномерной ленты из 12 срезов, включая первый и последний, чтобы не перевесить короткие. Пустая котировка остаётся пустой и не проходит порог 2%. Ничья не получает метку победителя стороны B.

Проверка идёт walk-forward по матчам: каждый проверочный матч считает модель, которая видела только более ранние матчи. Метрика решения берётся с одного среза на матч — второго подряд, где та же сторона подтвердила перевес не меньше 2%. Этот срез выбирает та же модель, которая потом сохраняется для последнего окна. Метка остаётся итоговым победителем. Контекстные числа травм, усталости и новостей берутся только если они были записаны не позже среза.

Нельзя допускать:

- использование финального счета в feature;
- использование odds после decision timestamp;
- использование информации, которая появилась позднее;
- случайный train/test split по строкам одного матча.

Split всегда минимум по времени, а желательно дополнительно группировать по `event_id`.

---

# 17. LLM service

На NVIDIA GTX 1050 Ti не строить архитектуру вокруг большой GPU-модели. LLM должна быть маленькой quantized instruct-моделью, запускаемой через llama.cpp или аналогичный локальный сервер.

Ожидаемая конфигурация:

```text
1B–3B parameters
4-bit GGUF
CPU-first / optional GPU offload
context 4k–8k
structured JSON output
```

Конкретную модель держать в конфиге:

```env
LLM_MODEL_PATH=/models/model.gguf
LLM_CONTEXT_SIZE=4096
LLM_GPU_LAYERS=auto
```

Сервис `llm` не должен сам ходить в интернет. У него простой contract:

```text
POST /v1/chat/completions
```

Исследование интернета выполняется `research` service.

Фоновые периодические сборы внешних прогнозов используют синхронный coordinator и запускаются через `asyncio.to_thread`, чтобы ожидание сетевых источников и сохранение результатов не блокировали ASGI event loop и HTTP API Research.

---

# 18. Web Research agent

Web Research — отдельная подсистема.

Поток:

```text
Bet candidate
  ↓
research query generator
  ↓
search engine
  ↓
collect top N pages
  ↓
domain allowlist
  ↓
fetch/extract text
  ↓
deduplicate
  ↓
publication timestamp detection
  ↓
freshness filter
  ↓
research packet
  ↓
LLM
```

Живой и прематчевый матч ищется один раз. Пока поиск не начат, он стоит в очереди. Во время запроса статус — поиск работает. Завершённый запуск без страниц означает, что в интернете нет информации о матче, и повторно он не ставится.

Research может искать:

- новости о командах;
- новости о травмах/дисквалификациях, если сведения доступны;
- изменения состава;
- новости игроков;
- превью матчей;
- текстовые прогнозы аналитиков;
- контекст турнира.

Research не должен использовать сторонний сайт для подмены FON.BET live score.

## Research quality controls

Каждое evidence:

```json
{
  "title": "...",
  "url": "...",
  "domain": "...",
  "published_at": "...",
  "retrieved_at": "...",
  "age_seconds": 813,
  "snippet": "...",
  "content_hash": "sha256:..."
}
```

Использовать allowlist/denylist, timeout, максимум страниц и максимальный размер текста.

Не давать LLM без ограничений выполнять arbitrary HTTP requests.

## 18.1. Внешние прематч-прогнозы экспертов (External Prediction Aggregator)

Для обогащения контекста матча за несколько часов или дней до старта подсистема `services/research/app/predictions/` осуществляет регулярный парсинг прогнозов с профильных сайтов:
1. `vseprosport.ru` (VseProSport)
2. `stavka.tv` (Stavka.tv)
3. `livesport.ru` (LiveSport)
4. `kushvsporte.ru` (KushVsporte)
5. `betzona.ru` (Betzona)
6. `legalbet.ru` (Legalbet)
7. `nb-bet.com` (NB-Bet)
8. `overbetting.ru` (Overbetting)
9. `metaratings.ru` (MetaRatings)

### Жизненный цикл и правила:
- **Периодический сбор**: раз в 60 минут фоновый воркер опрашивает открытые ленты прогнозов.
- **Хранение в PostgreSQL**: модель `external_predictions` (миграция `010_external_predictions.py`) с уникальностью по `source_url`.
- **Нормализация имен игроков**: утилита `normalize_tennis_player()` с каноническим словарем фамилий (английские и русские варианты) и очисткой инициалов.
- **Сопоставление с линией Fonbet**: при появлении события в прематче или лайве (`events`) происходит привязка прогноза по участникам и окну времени `abs(scheduled_start_at - estimated_start_at) <= 24h`.
- **Автоочистка фантомных матчей (24h TTL)**: если прогноз был опубликован, но матч так и не появился в линии Fonbet, спустя 24 часа после предполагаемого времени начала (`expires_at < now() AND matched_event_id IS NULL`) запись безвозвратно удаляется из БД (`cleanup_expired_unmatched_predictions()`).
- **Инъекция в Research Packet**: при формировании пакета для локальной LLM функция `execute_research()` запрашивает консенсус `get_consensus_for_event()` и добавляет структурированное свидетельство `ResearchEvidence` с доменом `"expert_consensus"` (доля голосов за П1/П2, средний кэф, сниппеты обоснований аналитиков).

---

# 19. LLM input contract

LLM получает не весь HTML и не весь database dump, а compact JSON.

```json
{
  "event": {
    "sport": "football",
    "league": "...",
    "home": "...",
    "away": "...",
    "scheduled_start": "...",
    "status": "live",
    "clock": "67:21",
    "score": {"home": 1, "away": 0}
  },
  "market": {
    "type": "total",
    "line": 2.5,
    "selection": "under",
    "odds": 1.92,
    "observed_at": "..."
  },
  "ml": {
    "probability": 0.61,
    "market_probability": 0.52,
    "edge": 0.09,
    "confidence": 0.74,
    "model_version": "..."
  },
  "research": [
    {
      "title": "...",
      "domain": "example.com",
      "published_at": "...",
      "snippet": "..."
    }
  ],
  "constraints": {
    "max_stake_fraction": 0.01,
    "max_bet_age_seconds": 8,
    "simulation_only": true
  }
}
```

---

# 20. LLM output contract

LLM обязан возвращать только JSON:

```json
{
  "verdict": "BET",
  "market_type": "total",
  "selection_id": "under",
  "confidence": 0.72,
  "stake_recommendation_fraction": 0.006,
  "reason_codes": [
    "MODEL_EDGE",
    "POSITIVE_MARKET_MOVEMENT",
    "RESEARCH_SUPPORTS"
  ],
  "contradictions": [],
  "research_quality": 0.66,
  "research_freshness_seconds": 920,
  "invalid_or_missing_data": [],
  "summary": "short factual summary",
  "evidence": [
    {
      "url": "...",
      "domain": "..."
    }
  ]
}
```

Allowed verdicts:

```text
BET
NO_BET
INSUFFICIENT_DATA
```

LLM нельзя разрешать возвращать:

- произвольную сумму денег без ограничения;
- другой event_id;
- несуществующий market;
- новую odds;
- ссылку без evidence record;
- числовую вероятность вне `[0,1]`;
- confidence вне `[0,1]`.

Pydantic JSON Schema должен быть source of truth. Некорректный JSON = `INSUFFICIENT_DATA`.

---

# 21. Как объединять ML и LLM

Не делать:

```text
LLM говорит BET → bet immediately
```

Делать:

```text
ML probability
       +
market state
       +
LLM structured opinion
       +
research quality
       +
risk manager
       ↓
Bet Manager
```

На первом этапе LLM можно использовать как отдельный signal:

```text
llm_signal = -1 / 0 / +1
```

После накопления истории обучить calibration/meta-model, которая проверяет, дает ли LLM дополнительную predictive value поверх ML.

То есть нужно экспериментально проверить варианты:

```text
ML only
ML + odds dynamics
ML + LLM
ML + research features
ML + LLM + research
```

LLM не считать полезной автоматически только потому, что ее reasoning выглядит убедительно.

---

# 22. Bet Manager

`bet-manager` — самый важный сервис с точки зрения безопасности и воспроизводимости.

Он получает `BetProposal`, а не выполняет произвольные инструкции модели.

```json
{
  "proposal_id": "uuid",
  "event_id": "uuid",
  "market_id": "...",
  "selection_id": "...",
  "requested_stake_fraction": 0.006,
  "requested_stake": 60.0,
  "created_at": "...",
  "expires_at": "...",
  "source": {
    "ml_prediction_id": "uuid",
    "llm_decision_id": "uuid"
  }
}
```

После этого проходит validation pipeline.

---

# 23. Bet validation pipeline

Порядок:

```text
1. JSON/schema validation
2. event exists
3. event is not finished
4. market exists
5. market is open
6. selection exists
7. odds timestamp is fresh
8. current odds match proposed odds / allowed slippage
9. event state is fresh
10. no duplicate/collision bet
11. bankroll check
12. exposure check
13. stake limit check
14. daily/session loss limit
15. model confidence threshold
16. edge threshold
17. LLM quality/freshness threshold if LLM is required
18. sport-specific validation
19. simulation executor
20. immutable ledger entry
```

Любая ошибка → explicit reject reason.

Примеры `reject_reason`:

```text
STALE_ODDS
STALE_EVENT_STATE
MARKET_SUSPENDED
INSUFFICIENT_BALANCE
EXPOSURE_LIMIT
DUPLICATE_PROPOSAL
EDGE_TOO_LOW
MODEL_CONFIDENCE_TOO_LOW
LLM_DATA_INSUFFICIENT
SPORT_VALIDATION_FAILED
```

---

# 24. Virtual bankroll

Создать `virtual_accounts` и immutable `ledger_entries`.

Баланс рассчитывается как:

```text
balance = initial_balance + sum(ledger_entries.amount)
```

Типы ledger entries:

```text
INITIAL_DEPOSIT
BET_PLACED
BET_WIN
BET_LOSS
BET_VOID
ADJUSTMENT
```

`BET_PLACED` уменьшает available balance и создает exposure.

После settlement:

```text
WIN  → payout returned
LOSS → no payout
VOID → stake returned
```

В отдельном поле сохранять `locked/exposed_balance`.

---

# 25. Stake sizing

LLM может предложить размер только в ограниченной доле банка, но окончательный размер определяет Risk Manager.

Базовая схема:

```text
risk_fraction = min(
    configured_max_fraction,
    model_edge_based_fraction,
    exposure_limit_remaining,
    bankroll_limit
)
```

Можно реализовать fractional Kelly как эксперимент, но не делать Kelly единственным способом sizing.

Теннисная боевая линия считает долю Келли из `sports/tennis/tennis.cfg`, затем ограничивает её долей банка, свободным балансом и остатком экспозиции. `bet-manager` пересчитывает ожидаемую ценность по свежему коэффициенту. В журнал попадает только ставка со статусом `ACTIVE`; тень остаётся в `model_bet_journal`. На карточках Live по умолчанию видны только зарегистрированные ставки с суммой.

Например:

```text
kelly = (p * odds - 1) / (odds - 1)
fractional_kelly = kelly * KELLY_FRACTION
```

Рекомендуется начинать с малого `KELLY_FRACTION` или фиксированного cap и сравнивать стратегии в backtest.

---

# 26. Execution simulator

`simulation-executor` должен имитировать то, что произошло бы при ставке в момент решения.

Правило по умолчанию:

```text
execution_odds = last valid odds snapshot at decision time
```

Нельзя использовать более поздние odds.

Опционально добавить реалистичную latency model:

```text
decision_at
+ execution_latency
→ find next available snapshot
→ accept/reject depending on odds movement
```

Таким образом backtest не должен получать идеальную ставку по будущему коэффициенту.

---

# 27. Settlement

После завершения события:

```text
finished event
  ↓
result parser
  ↓
canonical result
  ↓
bet settlement worker
  ↓
resolve market
  ↓
ledger entries
  ↓
P&L
```

Не settlement-ить по предположению.

Если результат неоднозначен или market rules невозможно однозначно применить:

```text
SETTLEMENT_REVIEW_REQUIRED
```

В первую очередь поддержать небольшой набор рынков, которые можно однозначно рассчитать.

---

# 28. Database model

Минимальные таблицы:

```text
users / system_settings
sports
leagues
participants
participant_aliases
events
event_state_snapshots
raw_snapshots
markets
market_selections
odds_snapshots
odds_change_events
web_research_runs
web_documents
web_evidence
feature_snapshots
ml_predictions
model_bet_journal
llm_decisions
bet_proposals
bet_validation_results
virtual_accounts
ledger_entries
bets
bet_settlements
model_versions
training_runs
training_datasets
experiment_results
audit_log
ext_tennis_players
ext_tennis_matches
ext_tennis_rankings
ext_tennis_serve_logs
ext_tennis_canonical_players
ext_tennis_canonical_matches
```

Внешняя теннисная история (Jeff Sackmann / Tennis Abstract, CC BY-NC-SA 4.0, только некоммерческое использование; сезонная лента `OnlineData/raw/ten`; линия `OnlineData/raw/odds/atp_tennis.csv`; charting подач) загружается `scripts/import_external_tennis.py`. Сырые строки остаются в `ext_tennis_matches`. `scripts/build_canonical_tennis.py` склеивает повторы в `ext_tennis_canonical_matches` и `ext_tennis_canonical_players`: общий id Sackmann/TML, иначе фамилия с инициалом, пол, покрытие, окно 14 дней и не противоречащий счёт. Коэффициенты берутся из `atp_odds`, затем из `ten`. Статистика подачи — из Sackmann, затем из TML. `available_at` — самый ранний честный срок. Выгрузка лежит в `OnlineData/canonical`. Результат матча виден модели только при `available_at <= cutoff`. `scripts/link_tennis_players.py` связывает имя Fonbet с каноническим игроком, только если фамилия и инициал однозначны в окне дат. Пустой инициал связывается, когда фамилия и пол дают ровно одного игрока. Ручные пары читаются из `sports/tennis/data/fonbet_name_overrides.csv`. Уверенность пишется в `participant_aliases.link_confidence`.

Для Flashscore реализован отдельный research-адаптер `services/research/app/tennis_flashscore.py`. Полная история профиля по умолчанию загружается обычными GET-запросами: начальный `summary-results_s` feed и `allEventsCount` разбираются из серверного HTML, а страницы `pr_2_<country>_<player>_<zero_based_page>_1_en_1` запрашиваются напрямую с `flashscore.ninja`. Если HTML ответил 200, но feed отсутствует или не содержит строк игрока и кода страны, один раз используется Chromium fallback; на 403/429 срабатывает общий cooldown без браузерного повтора. HTTP-путь не занимает browser slot. Каждый GET проходит durable source regulator; два активных запроса и минимум две секунды между стартами сохраняются. Feed включает одиночные и парные результаты, а `allEventsCount` считает только одиночные. Полный архив подтверждается лишь двумя успешными пустыми ответами и известным `allEventsCount`, точно совпадающим с числом уникальных одиночных ID; неизвестный счётчик и его нулевое значение не смешиваются. Парные и смешанные ID остаются в архиве, но не входят в метрики одиночного игрока. Успешное 30-дневное перекрытие помечается `history_scope=overlap`, полный обход доступной через feed истории — `full_accessible`, остальные случаи — `partial`; это не означает полноту всей карьеры. Каждая feed-страница архивируется до разбора с URL, ID, временем, HTTP-статусом, способом загрузки, счётчиком расхождения и причиной окончания. Парсер новой версии может повторно обработать проверенные документы предыдущих версий, сверяя профиль, feed URL, непрерывный номер страницы и SHA-256; контрольная точка сохраняет архивный префикс. Повторный импорт идемпотентен по ID/содержимому; A→B→A сохраняет версии и время доступности. Внешние результаты сопоставляются с каноническим архивом только при совпадении пары игроков, дня и места турнира; разные source match ID внутри одного импорта не схлопываются из-за похожего контекста.

Поиск игрока использует read-only `GET https://s.livesport.services/api/v2/search/?q=...` — это тот же JSON endpoint, который вызывает обычный поиск на теннисной странице Flashscore. DomainFilter разрешает только `livesport.services` для этого вызова, каждый отдельный GET получает общий source slot с межзапросным интервалом не менее двух секунд и Referer `https://www.flashscore.com/tennis/`; payload принимается только для сущностей типа Player и спорта Tennis. Ответ 200 должен быть валидным JSON для каждой использованной вариации имени; timeout, parse failure, HTTP 403/429 и прочие сетевые ошибки остаются ошибками источника и никогда не превращаются в `not_found`. Это убирает запуск Chromium на поиске профиля; Chromium остаётся для получения истории профиля и PBP.

Доступ к Flashscore проходит через durable PostgreSQL очередь и глобальный регулятор из миграции 026. По умолчанию два сетевых слота назначаются короткой транзакцией, между стартами выдерживается минимум две секунды, а сетевой запрос выполняется без открытого соединения БД. Приоритеты: live point-by-point — 0, подготовка участника — 10, архивная страница — 20; архив повышается до ранга 5 после десяти секунд ожидания. Cooldown при распознанной блокировке снижает число слотов до одного. Очередь, lease и занятые слоты сохраняются в `flashscore_source_requests` и `flashscore_source_control`. Быстрое обнаружение live/prematch и PBP выполняется с интервалом 5 секунд (`FLASHSCORE_DISCOVERY_SECONDS`); подготовка игроков отдельно ограничена минутным интервалом (`FLASHSCORE_PREPARATION_SECONDS`), а сканирование всей завершённой Fonbet-истории для низкоприоритетного PBP backfill запускается раз в 900 секунд (`FLASHSCORE_ARCHIVE_DISCOVERY_SECONDS`). Это не перечитывает тысячи завершённых событий на каждом live-цикле и не запускает повторную подготовку игроков на каждом проходе. Внутри archive enrollment существующие матчи, связи, задания, документы, заявки подтверждения и названия лиг загружаются пакетами, а не отдельным запросом для каждого события. Docker healthcheck отдельного Flashscore worker проверяет возраст `/tmp/healthy` (не старше 45 секунд), чтобы не считать застрявший executor здоровым из-за оставшегося после старта файла.

Операционная таблица очереди показывает только работу, которая требует внимания исполнителя. `SEARCH_COMPLETED_NO_MATCH` получает недельную паузу и появляется снова только по наступлении `next_run_at`; отсутствие Flashscore player IDs, неразрешённая страна и отклонённые по имени кандидаты переводят задачу в dependency/identity wait без сетевых повторов и скрываются до появления новых данных или явного ручного исправления. `PERSISTENT_TRANSPORT_FAILURE` не повторяется после суток непрерывного сбоя: задача становится `blocked`, сохраняет checkpoint и историю попыток и возобновляется после восстановления источника/явного requeue. Для старых записей без времени первого сбоя возраст определяется от `created_at` после трёх попыток. `EVENT_NO_LONGER_FRESH_LIVE` остаётся последним в сортировке; ожидание не отправляет поисковые запросы, пока событие не станет свежим. Скрытие в API не удаляет durable job, ошибки или provenance.

В dedicated Flashscore worker live PBP dispatch выполняется раньше подготовки профилей. После сравнения двух и трёх слотов штатный общий browser budget Research и worker возвращён к двум процессам (`FLASHSCORE_BROWSER_PROCESSES=2`, `FLASHSCORE_WORKER_BROWSER_PROCESSES=2`): один executor обслуживает live PBP, второй — поиск и подготовку актуальных матчей вместе с архивом, source PBP и фоновыми профилями. Worker ограничен 1.5 CPU и 2 GiB RAM. Три слота дали больше завершённых профилей и продвижение архива, но p95 ожидания live PBP вырос на 385%, поэтому условие сохранения трёх слотов не выполнено. После HTTP-перехода архивного чтения сравнение следует повторить; до этого используются два слота. Итоговый контроль фиксируется в Roadmap и исследовательском отчёте. Discovery и управление очередью работают в отдельном control pool. Research и worker используют общую директорию kernel-lock слотов, поэтому одновременные Chromium процессы ограничены общим бюджетом. Отдельный durable source controller ограничивает внешние Flashscore запросы двумя активными слотами и интервалом 2 секунды. Worker за один проход claim-ит максимум одну live PBP job.

В актуальном browser lane одновременно захватывается не более одной работы: готовый поиск матча имеет приоритет над профилями live и prematch до +6 часов; архив/source PBP и фоновые профили обслуживаются отдельным lane с чередованием категорий. Live PBP остаётся в отдельном зарезервированном executor. Lease содержит время начала текущей попытки; queue API показывает ожидание только для готовых к запуску задач, длительность текущей попытки, последнюю активность, число попыток, состояние lease и ёмкость/активность browser lanes. Повторы полного архива ограничены часовым экспоненциальным backoff; CAPTCHA challenge ставит задание в `blocked` на общий шестичасовой cooldown (настраивается), сохраняя raw/checkpoint и причину; по окончании паузы профильные и архивные задания автоматически возвращаются в работу. Неоднозначный country code требует новых данных или ручного решения; таймауты и сетевые ошибки остаются автоматическими повторами с backoff. Ошибки пагинации повторяются не чаще раза в сутки. Неполные ответы Flashscore не считаются успешными. 30-минутное сравнение 2026-10-23 показало рост p95 ожидания live PBP с 13 до 63 секунд, поэтому штатно оставлены два слота; повторную оценку трёх слотов нужно проводить после HTTP-перехода архивного чтения. Причины Flashscore ошибок и прежние измерения описаны в Roadmap и `docs/research/flashscore_capacity_trial_3slots_2026-10-23.md`.

Историю и статистику профиля сначала читают из canonical facts и альтернативного coverage; Flashscore вызывается только для действительно отсутствующей capability. Свежесть и полнота истории, подачи и PBP независимы: пригодная история закрывает повторное получение истории, но отдельный PBP gap может остаться открытым. Альтернативная неполная лента остаётся partial и не закрывает требование полной последовательности.

`CAPTCHA_CHALLENGE_ABORTED` открывает общий circuit breaker в `flashscore_source_control`: стандартная пауза — 6 часов (`FLASHSCORE_CAPTCHA_COOLDOWN_HOURS`, диапазон 1–72 часа); обычный HTTP 403/429 сохраняет 15-минутный cooldown. Пока пауза активна, dispatchers не захватывают профильные, поисковые, архивные и PBP задания. Challenge останавливает оставшиеся профили в текущем архивном batch. Задание сохраняет причину и checkpoint; активная очередь скрывает его до срока retry. После истечения паузы профильные и архивные задания автоматически возвращаются в очередь, PBP и match lookup используют сохранённый `next_run_at`; доступен также явный ручной retry. Это уменьшает повторные обращения, но само по себе не отменяет блокировку Flashscore.

Операционная очередь скрывает задания, которые не могут продвинуться без изменения входных данных: `PLAYER_SOURCE_IDS_MISSING`, `PLAYER_COUNTRY_CODE_UNRESOLVED` и `SEARCH_CANDIDATES_REJECTED_BY_NAME` остаются в БД, но не отображаются до снятия причины или явного повторного запуска. `SEARCH_COMPLETED_NO_MATCH` скрывается до наступления сохранённого недельного `next_run_at`, после чего снова виден как готовый retry. `PERSISTENT_TRANSPORT_FAILURE` скрывается через 24 часа от сохранённого первого сбоя; для старых заданий без этой отметки после трёх попыток отсчёт берётся от создания задания, чтобы каждое обновление не продлевало видимость. Сохранённая durable job и её история не удаляются. `EVENT_NO_LONGER_FRESH_LIVE` получает минимальный приоритет и сортируется после любой другой работы; lookup остаётся ожидающим и не запускает сетевой поиск, пока событие снова не попадёт в свежее live-окно. Скрытие в API не удаляет историю попыток, checkpoint или идентификаторы заданий.

Chromium вынесен в общий внутренний `research-browser` на официальном Playwright server image `v1.64.1-noble`; сервис Research и Flashscore worker используют закреплённый Python-клиент Playwright `1.64.1` и подключаются по внутреннему WebSocket. Образ приложения не устанавливает браузеры: изменения Python-кода больше не скачивают повторно Chromium. Оба клиента продолжают брать общие file-lock slots перед удалённым подключением и закрывают свой browser session после работы; сеть матча использует тот же proxy, переданный изолированному browser context. Версии клиента и сервера фиксированы в одном patch-релизе, а healthcheck выделенного сервиса проверяет доступность WebSocket-порта.

Post-match refresh сначала рассматривает завершённые события с `first_seen_at` за последние сутки и ожидающим архивным PBP; порядок отдаёт предпочтение заданиям, уже проходившим попытки поиска. Это не даёт старому архивному backfill поглотить весь ограниченный бюджет актуализации профилей. Каждое обновление остаётся обычным durable player job и проходит общий source regulator; `finished_at` сам по себе не служит историческим временем доступности результата.

Первый контрольный набор завершил доступный обход десяти профилей: Antonius 53, Djokovic 1 591, Alcaraz 502, Sinner 593, Swiatek 613, Sabalenka 787, Gauff 683, Medvedev 838, Zverev 1 142 и Fritz 924 распознанных завершённых матчей. Числа относятся к результатам каждого профиля и пересекаются между участниками; это не количество уникальных матчей. Полные повторы Sinner и Gauff вернули те же 593 и 683 записи и не добавили внешних матчей; Gauff продолжился из checkpoint после страницы 14. Поиск профиля использует описанный выше read-only JSON endpoint без запуска Chromium; Chromium остаётся для feed, истории и PBP. Для фонового импорта lease продлевается heartbeat только при совпадении текущего attempt token и неистёкшего lease. SQL-транзакция закрыта на время сетевой операции; межпроцессные ограничения выдаёт глобальный durable регулятор источника.
Поиск профиля читает JSON-ответ, который Flashscore генерирует при обычном вводе в собственный поиск; принимаются только строки типа `Player` из Tennis со стабильным ID и совпадающим именем. HTML-ссылки больше не являются единственным источником результатов. Найденный профиль сначала сохраняется как кандидат и отдельно ставится в durable import queue: его полная доступная история архивируется и импортируется без присвоения метрик участнику Fonbet. Имя само по себе не подтверждает личность; запись в метрики разрешается владельцу refresh-задания либо после point-in-time `confirmed` source identity. После ручного подтверждения участник использует тот же source ID, а повторная подготовка разбирает архивированные страницы для построения его метрик.

Каждая распознанная версия результата дополнительно записывается в неизменяемую `ext_tennis_match_observations`: ключ версии вычисляется по каноническому содержимому распознанной записи, а `available_at`, URL, хеш исходной страницы и версия парсера сохраняют происхождение и момент доступности. `ext_tennis_matches` служит текущей проекцией и обновляется при повторном разборе, если новая версия парсера исправила распознанные поля; observations при этом не перезаписываются. Повтор той же записи идемпотентен, а исправление позднее создаёт новую версию. Durable job v8 прошёл на десяти профилях, подтвердил точное равенство singles count и `allEventsCount` и исправил текущие категории ATP/BO5; контрольные числа и ограничения ручной PBP-сверки находятся в `docs/research/flashscore_profile_pagination_2026-10-20.md`.

### Внешние теннисные источники и временный архив API-Tennis

`external-tennis-sources` — отдельный HTTP worker. Он не использует Chromium и не меняет общий сетевой регулятор Flashscore. API-Tennis обслуживает разовую архивную выгрузку с максимальным темпом один запрос на два секунды и верхним бюджетом 6 000 вызовов в сутки; более низкий лимит источника имеет приоритет. После 2026-11-07 00:00 UTC запросы к API-Tennis запрещены. Состояние интервалов и manifest находятся в `external_tennis_source_jobs`/`external_tennis_source_state`, raw ответы сжимаются gzip и сохраняются в MinIO с SHA-256 до фиксации checkpoint. Ошибка записи raw не закрывает checkpoint как успешный; 401/403 останавливают выгрузку, а 429 учитывает `Retry-After`.

После сохранения raw worker продолжает низкоприоритетную офлайн-материализацию API-Tennis даже при исчерпанной квоте или после cutoff: по умолчанию раз в минуту он обрабатывает до трёх последовательных ограниченных 100-строчных страниц отдельно для PBP и canonical projection; лимит настраивается `API_TENNIS_OFFLINE_BATCHES_PER_TICK` в диапазоне 1–5. Импорт читает только `ext_tennis_match_observations`, фиксирует output вместе с durable `(available_at, source_match_id)` checkpoint и может продолжиться после перезапуска без повторного запроса источнику. Завершённый checkpoint больше не запускается; ошибка текущей страницы откатывает её транзакцию, логируется и не останавливает сбор остальных источников. Эти архивные факты сохраняют retrospective `available_at` и не становятся live-наблюдениями.

Успешное завершение ограниченной страницы обозначается `checkpointed`, а не `paused`: это значит, что checkpoint сохранён и следующий batch продолжится плановым циклом. Состояние `complete` означает, что источник observations исчерпан; `paused` зарезервирован для реальной приостановки. `checkpointed_at` заменяет старый `paused_at` после продолжения импорта.

Для каждой API-Tennis записи сохраняется `available_at` фактического получения, исходный payload и `retrospective=true`. Архивные результаты могут пополнять `ext_tennis_matches`, но не получают фиктивное время live-наблюдения и сами по себе не доказывают point-in-time доступность для модели. `pointbypoint` и `statistics` имеют независимые признаки наличия; непустая лента считается `partial_or_unknown`, пока полнота не подтверждена сравнением с итоговым счётом и концом ленты. Пустой ответ — сохранённый результат проверки интервала, а не доказательство, что архив на более старых датах отсутствует.

Внешние результатные адаптеры (API-Tennis, TennisExplorer, TennisMyLife, Tennis Abstract, Match Charting Project и Flashscore) записывают общий immutable observation envelope. Он содержит source/external ID, URL, хэш и ссылку на сохранённый исходный документ, время доступности, parser version, ingestion status (`parsed`, `partial`, `rejected` или `legacy`) и provenance каждого нормализованного поля (статус, исходное поле, источник, parser, время и хэш значения). `observation_hash` детерминирован source ID, нормализованными полями и parser version, но не временем повторной загрузки или хэшем целой профильной страницы: один матч, импортированный с профилей обоих игроков, не дублируется. Raw-document hash при этом сохраняется в provenance; точный повтор и возврат `A → B → A` идемпотентны, а новая версия parser или изменённые нормализованные поля создают отдельное observation. Миграция `051_external_tennis_ingestion` добавляет envelope и включает hash в ключ версии `(source, source_match_id, available_at, observation_hash)`: повторный разбор исходного fetch новой версией parser может сосуществовать с прежним observation, а `available_at` остаётся отдельным временем PIT-доступности. Source-specific adapters сохраняют прежние raw документы и проецируют только однозначно канонизируемые факты; неоднозначные кандидаты остаются в архиве observations.

Новые API-Tennis одиночные результаты дополнительно проецируются в общую каноническую историю инкрементально, без пересоздания UUID и без автоматического подтверждения неоднозначных имён. Каноническая связь сначала ищется по provider player ID и сверяется с именем и полом; если этот ID ранее попал в API-only canonical person, проектор может использовать единственного уже установленного TML/Sackmann игрока с той же фамилией, инициалом и полом. Матч объединяется только после проверки обеих сторон, даты в пределах суток, турнира и сета за сетом. Тай-брейк в скобках удаляется перед сравнением набора геймов (`7-6(5)` и `6(7)-7` эквивалентны `7-6` и `6-7`). Сетовый счёт, полученный в winner-first порядке, записывается лишь после проверки завершённого результата, последовательности сетов и согласованного победителя. Старый summary вида `2 - 0` можно заменить подробным счётом геймов только если число сетов совпадает. Raw observation остаётся неизменяемым источником версии. Строки с неоднозначной личностью, счётом или турниром остаются в source archive.

Для уже сохранённых observations предусмотрен `scripts/import_api_tennis_canonical_archive.py`: он читает только PostgreSQL, обрабатывает страницы по 100 записей и сохраняет cursor вместе с результатом проекции в одной транзакции. `--dry-run` проверяет одну страницу и откатывает её. Checkpoint можно продолжить после остановки; importer не вызывает API-Tennis и не меняет временную доступность исходных данных.

Восстановление нормализованных observations из MinIO выполняется `scripts/import_api_tennis_archive.py` без API-ключа. Перед импортом скрипт распаковывает raw object, проверяет SHA-256 тела против content-addressed hash в ключе MinIO и валидирует envelope API-Tennis; повреждённые объекты пропускаются, а исходный key/hash и fetch-time сохраняются в observations. Восстановление PBP из уже сохранённых observations выполняется отдельным `scripts/import_api_tennis_pbp_archive.py` с checkpoint в БД; запросов к провайдеру оно не делает. Все три offline importers включены в Research image.

TennisExplorer profile parser v2 может определить ITF/Futures по заголовку турнира без ссылки и использует gender уже подтверждённого профиля, когда категория не задаёт пол. Изменение parser version инвалидирует семидневный profile cache и отключает ETag/Last-Modified на первом повторном запросе, чтобы ответ 304 не помешал повторному разбору raw page. Эти заголовки и категории не подтверждают пагинацию или полноту карьеры; источник остаётся partial до отдельной проверки конца доступной истории.

Ограниченный бюджет TennisExplorer ITF-профилей (на 2026-10-24 установлен в 20 запросов в сутки; `TENNIS_EXPLORER_PROFILE_DAILY_BUDGET`) сначала расходуется на игроков, которые встречаются в актуальных Fonbet событиях в live-окне и шестичасовом prematch-окне. Ранее бюджет 10/сутки регулярно исчерпывался без 429/cooldown; увеличение остаётся ограниченным и приостанавливается провайдерским Retry-After/cooldown. Приоритет определяется только для порядка HTTP-загрузки по фамилии и инициалу; он не создаёт и не подтверждает identity link. Остальные свежие ITF-кандидаты идут после актуальных. Результат профиля проходит прежнюю каноническую проверку и остаётся partial, пока полнота карьеры не доказана. Это повышает вероятность закрыть актуальную историю альтернативой до обращения к Flashscore, не меняя критерии качества идентификации.

Свежая (не старше семи дней) API-Tennis история может участвовать в расчётах после материализации метрик и подтверждения canonical identity как `partial/incomplete`. Она не считается полной карьерой и не закрывает отдельные требования к statistics или PBP. Для расчётов используется `available_at` фактического получения, а матчевое время не подменяет время наблюдения; такие архивные данные не становятся задним числом live PIT-признаками. До успешного развёртывания новой проекции эта возможность не считается доступной в production.

При подготовке нового события профиль с уже свежей TML-историей также проверяется на непредставленные canonical результаты TennisExplorer, API-Tennis и Tennis Abstract, полученные за последние семь дней. Только факты с подтверждённым source alias и ещё отсутствующие в `TennisPlayerResultFact` запускают ленивую рематериализацию общей истории. Повторное событие не создаёт повторную fact-запись и само по себе не инициирует полный обход Flashscore.

Поиск canonical игрока для Fonbet использует индексируемые варианты русско-латинской транслитерации только для расширения списка кандидатов: в том числе `Серундоло` → `Cerundolo`, `Грикспор` → `Griekspoor`, а также уже проверенные `Крету` → `Cretu` и выпадение конечной `e`. Перед материализацией каждый кандидат проходит полную проверку имени, проверку одиночного профиля и требование единственного подходящего canonical ID; варианты написания сами по себе не создают alias и не подтверждают неоднозначное совпадение. Production E2E 2026-10-24 для Серундоло—Грикспора разрешил обоих участников через TML и использовал 293/407 фактов с полной свежей историей, без нового Flashscore задания.

TennisMyLife текущие CSV проверяются ежечасно и теперь нормализуются наряду с ежедневными сезонными CSV. Тест 2026-10-23 подтвердил статистику подачи обеих сторон у 2526/2576 ATP, 2356/2375 WTA и 6425/6447 Challenger сезонных записей; ongoing содержит 63/50/124 завершённых записи. На 20-матчевой когорте TML найден у 5/5 ATP, 5/5 WTA и 4/5 Challenger, все 14 счетов совпали с TennisExplorer. Для ускорения подготовки игроков TML назначен основным пакетным источником этих туров, TennisExplorer — резервом и приоритетным дополнением ITF. Автоматическое назначение фактов конкретному Fonbet участнику требует canonical/source-ID linking; пока новые данные пополняют external history, не подменяя identities.

При обновлении текущих и сезонных CSV TennisMyLife используются ETag/Last-Modified только для сохранённого raw с SHA-256, разобранного текущей версией парсера. HTTP 304 обновляет время проверки без повторного импорта строк; совпавший SHA-256 также пропускает разбор. Ошибка или challenge сохраняет прежний успешный snapshot. Использование источников подтверждено владельцем для некоммерческого исследования 2026-10-23; это записано в `usage_review`, дополнительная проверка прав не является блокером. Условия данных TennisMyLife маркируются `provider_terms`, не MIT. Match Charting Project сохраняется как выборочный архив (CC BY-NC-SA 4.0). Worker загружает CSV метаданных для мужчин и женщин и шесть поколений point files (2020s, 2010s, до 2009 года), сохраняет исходники с SHA-256 в MinIO, метаданные — как append-only `ext_tennis_match_observations`, а очки/удары — как версии `tennis_point_documents`/`tennis_point_history_versions`. Парсер помечает их `complete=false` и `retrospective=true`. Для завершённых Fonbet событий допускается только однозначная историческая связь по уникальной canonical паре, дате, полным именам и специфичному токену турнира; связанная выборочная лента остаётся partial и не участвует в live PBP или обучении. Tennis Abstract обнаруживает актуальный `jsfrags` URL профиля, проверяет полное имя и хранит частичные результаты как историческое дополнение; проценты без знаменателя не становятся статистикой подачи. Профильный сбор допускает и остановленные Flashscore CAPTCHA refresh jobs, чтобы независимый источник мог закрыть историю; ежедневный бюджет, недельный checkpoint и запрет на вывод неоднозначной личности сохраняются. Live Tennis API Free работает как дополнительный каталог с бюджетом ≤80/сутки и ≤24/минуту; HTTP 403 `upgrade_required` подтвердил недоступность Free PBP/statistics. LiveScore подключён как низкочастотный каталог обнаружения с durable лимитом 24/сутки и 1/минуту; эти каталоги не заменяют счёт Fonbet и не закрывают PBP. `/api/tennis-history/sources/status` показывает фактические покрытия, квоты, partial point documents и причины недоступности возможностей.

Для Live Tennis API поиск публичного профиля должен использовать полное canonical display name, а не локализованную строку участника Fonbet; одно имя дедуплицируется между событиями. Негативное состояние подавляет повтор только для той же exact `requested_name`, чтобы исправленная canonical форма могла быть запрошена без ожидания суточного TTL. Кандидаты без как минимум двух пригодных латинских name tokens не расходуют provider quota. Этот endpoint даёт профильное дополнение, но не подтверждает canonical identity, карьерную историю, serve statistics или PBP; отдельные search/detail обращения учитываются в общей квоте.

Для PIT event format/surface внешний collector опрашивает Live Tennis API upcoming fixtures (`status=upcoming`) ежечасно. Только явные `format=BO3/BO5` и поддерживаемое `surface` могут попасть в event metadata; запись требует однозначной подтверждённой пары участников и timestamp не раньше первого получения каталога и подтверждения identity обеих сторон. Это не меняет Fonbet score authority. Ретроспективный каталог либо результат матча не может быть датирован временем расписания: если источник наблюдён после forecast cutoff, значение остаётся недоступным этому прогнозу.

Реальный HTTP feed выявил дефект собственного PBP-парсера: обычный гейм, завершающийся 6:6, ошибочно считался тай-брейком и падал на advantage. В parser v7 исправлено распознавание, добавлены отдельные `HB=Tiebreak - Set N` секции с последовательными point indices и проверкой итогового счёта. Один сохранённый трёхсетовый feed разбирается в 249 подтверждённых point events и два terminal set records без parser gaps. `omkarcloud/flashscore-scraper` проверен на том же raw как parser-кандидат; он использует те же feeds, а не независимый источник. Этот тест не разрешает считать весь тур полностью покрытым PBP.

API-Tennis общий дневной запрос при ReadTimeout теперь разбивается на задания по event types; уже разделённое задание повторяется с сохранением причины. Запросы явно используют UTC. Наблюдаемый ответ `{"success":1}` без `result` хранится как пустой интервал с `provider_empty_without_result`; failed/malformed envelopes остаются ошибками с raw-ссылкой. Прямой маршрут в пробе давал timeout на общем дне и Challenger/ITF, но рабочий proxy подтвердил полный день 2026-10-22 (396 записей, 335 с point rows, 72 со statistics); все 20 когортных результатов совпали с TennisExplorer, 56 сравниваемых эйсов/двойных — с TML. Архив запущен, первые 13 дневных интервалов сохранены; ошибка прямого маршрута не объявляется отсутствием данных источника. Матрица ролей по данным и туру, измерения, фиксированные ID когорты, SHA-256 и MinIO raw keys: [`docs/research/tennis_source_matrix_2026-10-23.md`](docs/research/tennis_source_matrix_2026-10-23.md) и [`docs/research/tennis_alternative_sources_2026-10-23.json`](docs/research/tennis_alternative_sources_2026-10-23.json). Исторические данные не получают фиктивный live timestamp; наличие результата, статистики, PBP и доказательство её полноты хранятся раздельно.

Каноническая сборка выполняется инкрементально: она не очищает таблицы, сохраняет существующие UUID игроков/матчей и повторно использует матч, только если его сохранённый source ID указывает на единственную прежнюю запись. Межисточниковый дубль разрешается автоматически лишь при точном общем namespaced source match ID, совпадающих подтверждённых канонических участниках, поле/турнире и нормализованном счёте; такой ID допускает расхождение календарной даты до семи дней, встречающееся у weekly feeds. Сохраняются обе canonical строки через `duplicate_of_id`, все source aliases и явная запись `source_date_conflicts`; исходные raw-наблюдения не меняются. Уже существующие дочерние дубли перепривязываются непосредственно к survivor. Совпадение только имён или близких дат недостаточно; неоднозначные случаи остаются отдельными. Для локализованных французских фамилий допускается узкое phonetic-сопоставление только при уникальном совпадении фамилии/инициала, IOC `FRA` и подтверждённых TML + TennisExplorer IDs; общий порог fuzzy matching не понижается. После сборки сохраняется digest TML-файлов, вошедших в projection. HTTP 200 не делает TML-данные свежими для расчётов: CSV сначала проверяется и разбирается, а profile coverage получает статус `available` только после совпадения hash файла с канонической projection и свежей материализацией метрик.

Поиск сырых архивных матчей по `(source, winner_player_id)` и `(source, loser_player_id)` использует concurrent индексы `idx_ext_tennis_matches_source_winner_id` и `idx_ext_tennis_matches_source_loser_id` (миграция `046_external_player_id_idx`). Это bounded путь для выборочного повторного canonical projection после подтверждения или исправления source-player alias; он не сканирует и не обновляет всю таблицу результатов. Сохранённые API-Tennis строки переигрываются пакетами по дате с транзакционным checkpoint, исходные observations остаются неизменными. Проверенный production replay четырёх adjudicated API player IDs обработал 772 строки в 666 date batches: 21 новая canonical строка, 10 точных merges, 347 unchanged; 101 неоднозначная и 293 несопоставленные строки оставлены без принудительного связывания. `EXPLAIN` использует оба новых индекса через `BitmapOr`; проектор и alias регрессии — 33 теста. Такой replay не меняет критерии admission и сам по себе не доказывает полное покрытие туров.

После подключения пакетной истории Research API `GET /api/tennis-history/sources/status` остаётся runtime-контрактом для проверки маршрутизации. Snapshot 2026-10-24 17:35 UTC: TennisMyLife сообщает 143/143 завершённых исторических partition и 81 свежий пригодный профиль; TennisExplorer — 19 свежих partial профилей; Flashscore — 0 HTTP запросов за rolling 24h. Метрика предотвращённых профильных запросов за то же окно: 42 через TML, 6 через TennisExplorer, 2 через API-Tennis и 58 через сохранённые метрики. API-Tennis достиг дневного бюджета 6,000; его архив продолжает offline checkpointed replay (134,700 PBP observations / 38,334 documents, 129,200 canonical observations). Это подтверждает фактическую разгрузку профильного пути и сохранение архивного прогресса, но не доказывает полную PBP замену: cohort остаётся 0/20 complete point tapes, а Flashscore всё ещё резерв для недостающих данных.

Свежесть хранится отдельно для участника и возможности (`match_history`, `serve_statistics`, `point_by_point`) в `tennis_player_data_coverage`. Для истории установлен семидневный предел; timestamps позже момента расчёта и старше семи дней не принимаются. Полная история имеет `available/complete`; подтверждённые snapshots TennisExplorer и Tennis Abstract могут иметь `partial/incomplete` и использоваться для расчётов только после свежей материализации метрик, подтверждённой личности и `usable_for_metrics=true`. Подготовка, диспетчер и worker завершают соответствующее ожидающее задание без Flashscore, сохраняя частичность в API (`history_coverage_status`, `history_complete`). Это не подтверждает полную карьеру и не закрывает отдельные потребности в статистике подачи или PBP. Если canonical-профиль уже содержит рассчитанную историю, она остаётся доступной расчётам и при возрасте старше семи дней; обновление планируется фоново с низким приоритетом. Сам факт устаревания сохранённой истории не запускает медленный полный Flashscore-архив. При отдельном незакрытом PBP-пробеле допускается разрешить Flashscore ID, но полный профильный архив пропускается. Flashscore история используется только когда пригодных локальных и внешних данных нет. Для закрытий по локальной истории ведётся отдельный rolling-счётчик `stored_profile_metrics.prevented_flashscore`, не приписываемый внешнему провайдеру. Без сохранённых фактов и подходящих свежих альтернатив остаётся Flashscore путь.

Публикация coverage не должна останавливаться на первом пригодном провайдере: после материализации профиля проверяются все подключённые адаптеры отдельно. Полная свежая TML coverage сохраняет `sync_status=available`, одновременно допускаются самостоятельные `partial/incomplete` записи API-Tennis, TennisExplorer и Tennis Abstract. Потребитель выбирает возможность по её источнику, свежести и полноте, а не по одному общему статусу профиля.

Статический пакет `FLASHSCORE_TENNIS_PROFILE_URLS` не запускается автоматически без `FLASHSCORE_STATIC_PROFILE_ARCHIVE_ENABLED=true`: пакетный обход не знает о потребности конкретного события и повторно загружал профили с уже доступной историей. Адресные задания при отсутствии нужной возможности сохраняются. Явный ручной `/api/tennis-history/flashscore/import` не зависит от этого флага; старые пакетные задания без `request_origin` закрываются с диагностической причиной, а не возобновляются автоматически. Их blocked-записи и checkpoints остаются в PostgreSQL для аудита/ручного восстановления, но причина `STATIC_PROFILE_ARCHIVE_DISABLED_OR_UNVERIFIED` скрывается из активной очереди и видна только с включённым показом отложенных заданий.

Статистика подачи имеет собственную coverage запись и не наследует свежесть истории игрока. В `serve_statistics` попадают только материализованные explicit `serve_points`/`serve_points_won` факты TML/API-Tennis с provenance и source-observation timestamp не старше семи дней. Поскольку факты покрывают лишь часть карьеры, их состояние остаётся `partial/incomplete`; проценты без знаменателя не принимаются, нулевое или неизвестное значение не синтезируется. Source-status API считает свежую частичную coverage пригодной только при `usable_for_metrics=true` для `match_history` и `serve_statistics`; это отражает отдельную возможность и не делает архив полным. Queue API возвращает evidence по каждой capability отдельно.

Backend предоставляет read-only `/api/tennis-history/sources/status`: состояние адаптеров, capability и предполагаемые туры, квота API, число point-history документов, агрегированное покрытие профилей по источнику/capability (всего, свежее за 7 дней, пригодное для расчётов, последняя проверка) и почасовые rolling-24h счётчики запросов, HTTP-ошибок, публикаций, задержки и предотвращённых профильных обращений к Flashscore берутся из source state и сохранённых таблиц; секреты не возвращаются. API-Tennis включает `offline_imports` с durable курсором, строками, версиями PBP и счётчиками projected/merged/ambiguous/unlinked для локальной материализации архива. `stored_profile_metrics` — локальный кэш, а не внешний источник: его счётчик предотвращённых обращений показывает, сколько профильных Flashscore-обходов отменено благодаря уже сохранённой истории. Неполное покрытие учитывается как пригодное только при явном `usable_for_metrics`; оно не выдаётся за полное. Метрики источника являются наблюдаемыми счётчиками, не доказательством полноты данных. Очередь планировщика показывает эту сводку отдельно от Flashscore queue. Статус «кандидат/не подключён» явно сохраняется для источников, у которых есть HTTP-проба, но нет подтверждённой нормализации.

Маршрутизация данных проходит через независимые `TENNIS_SOURCE_{SOURCE}_{CAPABILITY}_ENABLED` gates для `MATCH_HISTORY`, `SERVE_STATISTICS` и `POINT_BY_POINT`. Выключение источника исключает его coverage из выбора этой возможности и не позволяет свежему кэшированному заданию закрыть запрос для Flashscore; оно также не позволяет последнему Flashscore profile success служить подтверждением свежей истории. Другие возможности и источники продолжают работать. Неуказанные flags по умолчанию сохраняют прежнее поведение. Одинаковые значения передаются в Research и Backend: первый выбирает источники, второй показывает действующий маршрут и не маркирует отключённое coverage как пригодное. Секреты и содержимое провайдеров API не возвращаются.

`GET /api/events/{event_id}/point-history` сохраняет совместимые поля `source`, `source_match_id`, `sequence` и `versions`, но источник берётся из выбранного point document, а не константой Flashscore. Ответ также содержит `sources`, `source_coverage` по версии/провайдеру и `complete`; частичные API-Tennis/MCP последовательности не выдаются за полную PBP. Непустая последовательность остаётся доступной как наблюдаемая частичная история, а её `available_at`, gaps, confirmed points и retrospective provenance не теряются.

Перед поиском Flashscore сборщик проверяет версии PBP, уже напрямую привязанные к Fonbet event. Версия альтернативного источника (`api_tennis` или `match_charting_project`) закрывает потребность только при включённом capability gate, `availability_status=known`, завершённом parse, непустой последовательности с `confirmed=true` у каждой нормализованной записи, явном `quality.complete=true` и отсутствии gaps. Для live дополнительно требуется `retrospective=false` и доступность не старше 90 секунд; для завершённого события допускается сохранённая retrospective версия. В этом случае задание завершается как `available` с исходным source и без нового документа; счётчик `prevented_flashscore` увеличивается в rolling-24h метрике источника. Если Flashscore PBP отключён, match lookup и live PBP dispatch не захватывают задания и не делают запросов; уже running PBP попытка завершится с причиной `SOURCE_CAPABILITY_DISABLED`, а её blocked job возобновится при включении gate. Частичная, неизвестная, просроченная live или не привязанная к событию версия не препятствует включённому Flashscore fallback. Это безопасный cache-hit путь, но он пока не доказывает массовое сокращение Flashscore запросов: текущие проверенные API-Tennis/MCP архивы PBP частичные, а автоматическое связывание альтернативных PBP с Fonbet event ещё не подтверждено.

Строки профильной очереди сохраняют прежние поля и дополняются `source_context`: подтверждённые namespaced source IDs и последнее покрытие отдельно для истории, статистики подачи и PBP. Для каждого capability API сообщает источник, статус, полноту, checked-at, возраст не более семи дней и пригодность; `fallback_reason` отличает пригодную историю от пробела/просрочки и неподтверждённой личности. Frontend использует ограниченную ширину первой колонки и показывает краткий статус источника истории; детальный объект доступен в API.

Tennis Abstract recent fragment может пополнять canonical singles историю только после точной проверки профиля и однозначного разрешения оппонента по фамилии, инициалу и полу. TA target-perspective score сначала проверяется на согласованность с исходом, затем нормализуется к победителю, как требует canonical контракт. Существующий матч объединяется при совпадении пары, счёта и совместимого турнира в пределах одного дня; широкий поиск до 30 дней обнаруживает сдвиг даты и оставляет такую строку в raw для проверки, не создавая второй матч. Материализованная свежая история публикуется только как `partial/incomplete`; проценты TA без знаменателей не становятся статистикой подачи. 2026-10-24 сохранённые raw-профиль и fragment Kuan Yu Chen были разобраны без новых HTTP-запросов: 10 наблюдений дало 8 canonical projections и 2 точных merges, после чего partial coverage стало доступно метрикам. Профили без `jsfrags` теперь сохраняются как отдельная недоступность capability вместе с raw-key и не повторяются семь дней. Это подтверждает один путь TA, но не покрытие остальных игроков; fallback отключается только для реально свежей пригодной истории.

У Flashscore full-archive transient HTTP `ConnectError`, `ConnectTimeout` и `ReadTimeout` сохраняют текущий checkpoint и допускают автоматический повтор не чаще одного раза в сутки. Это ограничивает бесполезные сетевые повторы, не объявляя архив успешным и не удаляя исходную ошибку.

Состояние реализации 2026-10-23: последняя инкрементальная projection сохранена без `TRUNCATE`, включила 1,269,349 canonical matches и 51,648 canonical players, исключила 130,435 парных записей и сохранила прежние UUID. Её manifest также включает digest сезонных файлов TennisMyLife, вошедших в projection. Эти числа заменяют прежний предварительный подсчёт, который включал парные записи; экспорт gzip в `OnlineData/canonical` ещё формируется и не является условием фиксации БД. Для поиска профиля по роли проигравшего используется индекс `(loser_player_id, played_at, canonical_key)` из migration `038_canonical_loser_idx` после coverage migration 037. Smoke-проверка Alexander Bublik нашла строго совпадающий TML ID `BK92`, материализовала 443 одиночных результата и записала полное свежее `match_history` coverage; это подтверждает pipeline для одного однозначно связанного ATP профиля, но не является доказательством покрытия остальных туров или полного отсутствия Flashscore в live preparation.

Архивный `pointbypoint` API-Tennis нормализуется в `tennis_point_documents` и `tennis_point_history_versions` с исходным source match ID, MinIO object key, fetch-time и `retrospective=true`. Переходы счёта и подающий сохраняются отдельно; поскольку провайдер не подтверждает терминальное очко каждого гейма и конец ленты, такие документы всегда остаются `partial` и не закрывают требование полной PBP. Возобновляемый bounded backfill `scripts/import_api_tennis_pbp_archive.py` читает только сохранённые observations, не отправляет новых запросов API-Tennis и хранит checkpoint в `external_tennis_source_state`. Проверка обнаружила, что курсор v1 `(source_match_id, available_at)` пропускал поздние observations для старых source IDs. Cursor v2 теперь упорядочивает `(available_at, source_match_id)` и использует concurrent partial index `040_api_tennis_available_cursor`; v1 checkpoint сохранён для аудита, после чего replay идёт идемпотентно с начала. На 2026-10-24 06:38 UTC cursor v2 обработал 5,500 строк и добавил 3,967 версионированных point documents; backfill продолжает ограниченными batch. Пустые массивы `pointbypoint`/`statistics` исключаются, так как не доказывают наличие данных. Из match-level `Service Points Won` и `Return Points Won` используются только валидные пары `stat_won/stat_total`; пустые и нулевые знаменатели остаются unknown, а ранее сохранённая статистика не стирается. Новые проверки покрытия и качество источника не меняют point-in-time метки: архивные события остаются retrospective.

TennisExplorer date-results адаптер нормализует завершённые singles за скользящую неделю; runtime-окно 2026-10-24 содержит 1,646 матчей с raw hash, fetch time и parser version. Его namespaced player IDs добавляются к canonical aliases только при уникальном совпадении. Ограниченный projector обрабатывает это семидневное окно, не перестраивая всю таблицу: совпадения связываются по однозначным игрокам, полу, дате, счёту и турниру; неоднозначные или конфликтующие записи остаются только в raw. Runtime source status подтвердил 1,173 проецированных записей, включая 121 merge; 46 остались неоднозначными и 306 без однозначно разрешённых участников. Дополнительно worker загружает доступные страницы ITF профилей `?annual=all`: девять снимков содержат 16–1,139 нормализованных результатов на игрока. Есть durable лимит 10 запросов/сутки и повтор не чаще семи дней; страницы не доказывают полную карьеру. Для подтверждённой личности снимок может помечать свежую, материализованную историю как `partial/incomplete`, пригодную для расчётов. Подготовка и queued/retry worker задания используют её без Flashscore; статистика подачи и PBP остаются отдельными возможностями. Runtime E2E на матче Fonbet Паньшина—Хомутянская подтвердил `ready=true` по 100 материализованным матчам Паньшиной из свежего частичного TennisExplorer coverage; у Хомутянской отсутствие истории осталось явным (`not_found`). Долгий retry Паньшиной завершён из внешнего кэша без новой попытки Flashscore; счётчик TennisExplorer показывает одно предотвращённое обращение. Объединённые source/canonical/coverage/PBP/worker регрессии — 195 passed, Research и Flashscore worker пересобраны и healthy. Это подтверждает маршрут для одной однозначно связанной личности и не доказывает полноту карьеры, покрытие всех туров или целевое ускорение. Tennis Abstract worker обнаруживает `jsfrags` из страницы профиля, требует совпадения нормализованного полного имени, сохраняет raw/hash и недавние результаты append-only; профильные запросы ограничены 10 HTTP calls/day с интервалом не менее двух секунд и cooldown при отказах. Его недавний фрагмент остаётся `partial`, не является полной карьерой; provider percentages без знаменателей не передаются в метрики подачи. Результаты TA пока не проецируются в canonical history и не снимают Flashscore fallback. MCP — ретроспективный выборочный архив и тоже требует подтверждённой идентификации перед использованием в расчётах. Raw-ответ или массив point rows сами по себе не снимают Flashscore резерв. Результаты Fonbet остаются источником счёта и статуса связанного матча.

Runtime identity audit фиксированной когорты TennisExplorer от 2026-10-24 подтвердил безопасное связывание 18 из 20 матчей, с совпадающими canonical scores; 2 записи оставлены без автопривязки из-за конфликтующих provider IDs у Uchijima и Rodriguez Taverna. Для составных фамилий допускается единственный canonical-кандидат только при совпадении всех фамильных токенов, инициала и пола и отсутствии конфликтующего source ID; это связало ITF матч Bassols Ribera—Cabrera. Проекция идемпотентна по детерминированному ключу source match: идентичный повтор считается unchanged/merge, а конфликт участника или результата остаётся ambiguous без перезаписи. Это предотвращает падение всей пакетной проекции из-за повторного primary key. Проверены 16 unit tests; когортное покрытие и оставшиеся конфликты зафиксированы в `docs/research/tennis_production_cohort_2026-10-24.md`. Два спорных соответствия намеренно не подтверждены.

Runtime verification 2026-10-24 06:59 UTC: 24-hour soak is not a prerequisite for integration and was stopped at the user's direction. Research, Backend, external-tennis-sources, Flashscore worker, and frontend were rebuilt and report healthy; Backend migration head is `040_api_tennis_available_cursor`. A current Fonbet Alcaraz—Sinner event returned `ready=true` from fresh complete TennisMyLife coverage (624/749 matches per player), without refreshing Flashscore history. A separate event whose abbreviated player names could not be resolved remained not ready, preserving the identity/coverage failure instead of treating it as success. Source status reports TennisMyLife 26/26 usable fresh profiles and 5 avoided Flashscore refreshes, TennisExplorer one usable partial profile and one avoided refresh, API-Tennis at its 6,000-request daily cap with 185,788 partial PBP documents, and Live Tennis API at 25/80 requests. Bounded local replay, without provider requests, advanced API-Tennis PBP cursor v2 to 10,600 rows / 9,036 versioned documents and canonical cursor v2 to 5,100 rows (816 projections, 1,986 exact merges, 185 ambiguous, 283 unlinked). Bounded imports persist `paused` status plus checkpoint when stopping at `--max-batches`, and resume without duplicating the prior page. Both checkpoints remain resumable; ambiguous/unlinked identities are not auto-confirmed. These checks confirm deployed routing and archive progress, not complete archive coverage, full live PBP replacement, or the paired throughput target.

Tennis Abstract raw replay and retry diagnostics — 2026-10-24: saved Kuan Yu Chen profile/fragment responses were replayed from MinIO after validating exact full-name identity and unique canonical player. Ten result rows produced 8 new canonical matches and 2 merges; profile metrics were materialized and fresh partial coverage published. This used no provider calls, so TA's daily quota did not increase. A no-fragment profile such as Enrique Olivares is now stored as an HTTP-200 capability gap with its raw object key and a seven-day retry window, rather than a generic parse error. Focused source tests: 43 passed; Research and external-tennis-sources were rebuilt, restarted and healthy. This is one successful TA profile; provider remains supplemental and percentages are not serve-count facts.

---

# 29. Important database relationships

```text
sport
  └── leagues
        └── events
              ├── event_state_snapshots
              ├── markets
              │     └── market_selections
              │           └── odds_snapshots
              ├── feature_snapshots
              ├── ml_predictions
              ├── llm_decisions
              └── bet_proposals
                         └── bets
                              └── bet_settlements
```

Все timestamp fields должны быть `TIMESTAMPTZ` в UTC.

Frontend локализует timestamp в timezone пользователя.

---

# 30. Auditability

Каждое решение должно отвечать на вопросы:

- какой матч;
- какой рынок;
- какой коэффициент был в момент решения;
- какое было состояние матча;
- какие признаки увидела ML;
- какая вероятность была предсказана;
- какая версия ML использовалась;
- какие web evidence были доступны;
- какой JSON вернула LLM;
- какой validation result получен;
- сколько было поставлено виртуально;
- почему ставка была принята/отклонена;
- чем закончилась ставка;
- какой P&L получен.

Это важнее красивого UI.

---

# 31. API backend

Основные endpoints:

```text
GET  /api/health
GET  /api/sports
GET  /api/events
GET  /api/events/{id}
GET  /api/events/{id}/timeline
GET  /api/events/{id}/odds
GET  /api/events/{id}/predictions
GET  /api/events/{id}/research
GET  /api/bets
GET  /api/bets/{id}
GET  /api/account
GET  /api/ledger
GET  /api/performance
GET  /api/models
GET  /api/training/runs
POST /api/research/run
POST /api/models/train
POST /api/simulation/reset
```

Не добавлять endpoint вида `POST /bet` без прохождения `bet-manager`.

Для frontend использовать WebSocket/SSE для live updates.

---

# 32. Redis Streams

Рекомендуемые streams:

```text
fonbet.raw
fonbet.events
fonbet.state
fonbet.odds
features.ready
ml.predictions
research.requests
research.results
llm.requests
llm.results
bet.proposals
bet.validated
bet.executed
bet.settled
training.jobs
```

Messages должны иметь:

```json
{
  "message_id": "uuid",
  "schema_version": "1",
  "created_at": "...",
  "event_id": "uuid",
  "sport_code": "football",
  "payload": {}
}
```

Consumer должен быть idempotent.

---

# 33. Research scheduling

Не отправлять LLM/research запрос по каждому событию каждые 5 секунд.

Это приведет к ненужной нагрузке и шуму.

Сделать candidate filter:

```text
all live events
  ↓
liquid/interesting markets
  ↓
ML edge above threshold
  ↓
fresh odds
  ↓
research only for top candidates
```

Research cache key:

```text
event_id + normalized_query + time_bucket
```

Например, не искать одну и ту же новость повторно каждую секунду.

---

# 34. Frontend

Dashboard должен показывать:

1. Live events.
2. Current score/time.
3. Current odds.
4. Odds movement chart.
5. ML probability vs implied probability.
6. LLM verdict.
7. Research evidence.
8. Bet proposal/validation result.
9. Virtual bankroll.
10. P&L and drawdown.
11. Model version.
12. Event timeline.

Отдельная страница event detail:

```text
MATCH HEADER
score / clock / status

MARKETS
odds table

TIMELINE
state snapshots

ML
probability / edge / calibration

LLM
structured verdict / evidence

BET MANAGER
validation chain

RESULT
settlement / P&L
```

---

# 35. Training pipeline

Offline training не должен блокировать collector.

Pipeline:

```text
DB history
  ↓
Dataset builder
  ↓
point-in-time join
  ↓
feature matrix
  ↓
time split
  ↓
train
  ↓
calibration
  ↓
walk-forward validation
  ↓
metrics
  ↓
model artifact
  ↓
model registry
  ↓
staging
  ↓
shadow inference
  ↓
activate
```

Модель нельзя автоматически активировать только по одному ROI. Обязательно учитывать calibration и стабильность по периодам.

Для объединённой независимой tennis match/set линии promote и rollback работают как единый переход двух целей. Перед promote сохраняются UUID, line/market identity, путь и SHA-256 всех заменяемых ACTIVE checkpoint-ов. Rollback принимает `model_version_id`; `target_version_tag` разрешён только при однозначном совпадении. Перед восстановлением сервис проверяет наличие, идентичность и хеши всего predecessor-набора и возвращает его в `ACTIVE` одной транзакцией. При отсутствии или изменении любого файла откат не выполняется частично. Match/set кандидат нельзя promote или rollback без checkpoint-bound успешного future-holdout отчёта; `force` запрещён.

---

# 36. Metrics

ML:

```text
log loss
Brier score
ROC-AUC where applicable
PR-AUC where applicable
calibration error
reliability curve
```

Betting simulation:

```text
ROI
P&L
yield
hit rate
average odds
average edge
max drawdown
profit factor
number of bets
turnover
exposure
P&L by sport
P&L by market
P&L by confidence bucket
P&L by edge bucket
P&L by odds bucket
```

Important: `ROI = profit / turnover`, а не только `profit / initial bankroll`.

---

# 37. Backtest realism

Backtest должен учитывать:

- timestamped odds;
- suspension;
- stale quotes;
- execution latency;
- odds movement;
- insufficient balance;
- duplicate bets;
- exposure;
- limits;
- multiple simultaneous bets;
- exact settlement rules.

Не разрешать модели смотреть на окончательный коэффициент, если ставка произошла раньше.

Исторический replay админки использует ту же ленту признаков, что и live inference: срез видит только наблюдения не позже своего времени, сохранённый к этому моменту research/LLM контекст или нейтральные значения, правило подтверждающих срезов и исполнение с задержкой. Его банкролл отдельный. Walk-forward `make backtest` по-прежнему обучает модель заново и не заменяет этот replay.

---

# 38. Model registry

Каждая модель имеет:

```text
model_id
sport_code
model_type
version
training_dataset_id
feature_version
code_commit
created_at
metrics
artifact_uri
status
```

Statuses:

```text
TRAINING
CANDIDATE
STAGING
SHADOW
ACTIVE
RETIRED
FAILED
```

---

# 39. Model inference isolation

`neural` сервис не должен напрямую писать в `bets`.

Он пишет только `ml_predictions` / `bet_proposals`.

`llm` также не имеет доступа на запись в financial ledger.

Только `bet-manager` может создавать virtual bets и ledger entries.

`tennis_composite` остаётся поддерживаемым legacy checkpoint форматом; описание находится в [`03-COMPOSITE-MODEL.md`](03-COMPOSITE-MODEL.md). Новый `tennis_market_offset_boosting` checkpoint хранит независимые match/set heads одной записью реестра. Он использует строгий упорядоченный список из 23 tennis-v4 признаков, включая `market_is_set`; старые checkpoint читают сохранённый при обучении список. Формула и метрики выпуска фиксируются в [`NewModels.md`](NewModels.md).

---

# 40. Security

Даже для локальной системы:

- secrets только через `.env`/Docker secrets;
- PostgreSQL не публиковать наружу без необходимости;
- Redis/MinIO не публиковать наружу без необходимости;
- frontend → backend only;
- backend service-to-service network;
- research sandbox;
- никакого arbitrary shell tool от LLM;
- никакого arbitrary URL POST/PUT от LLM;
- allowlist web domains;
- resource limits для Chromium;
- контейнеры non-root, где возможно.

---

# 41. Observability

Каждый сервис должен иметь:

```text
/health
/ready
```

Логировать минимум:

```text
timestamp
service
level
request_id
event_id
sport_code
operation
latency
result
error
```

Добавить metrics:

```text
collector_polls_total
collector_errors_total
collector_events_seen
collector_parse_latency
odds_updates_total
ml_predictions_total
llm_requests_total
research_requests_total
bet_proposals_total
bet_rejected_total
bet_executed_total
settlements_total
```

---

# 42. Failure handling

Если FON.BET недоступен:

```text
collector degraded
→ no new betting proposals
→ existing virtual bets remain tracked
```

Если DB unavailable:

```text
do not make bets
```

Если LLM unavailable:

- если конфигурация `LLM_REQUIRED=true` → no bet;
- иначе допускается ML-only strategy только в отдельном experiment mode.

Если research unavailable:

- никогда не считать отсутствие research отрицательным фактом;
- выставить `research_quality=0`;
- LLM может вернуть `INSUFFICIENT_DATA`.

---

# 43. Конфигурация

Пример `.env.example`:

```env
APP_ENV=development
LOG_LEVEL=INFO

POSTGRES_HOST=postgres
POSTGRES_PORT=5432
POSTGRES_DB=fonbet_ai
POSTGRES_USER=fonbet
POSTGRES_PASSWORD=change_me

REDIS_URL=redis://redis:6379/0
MINIO_ENDPOINT=minio:9000
MINIO_ACCESS_KEY=minio
MINIO_SECRET_KEY=change_me
MINIO_BUCKET_RAW=raw-snapshots

FONBET_POLL_MIN_SECONDS=5
FONBET_POLL_MAX_SECONDS=10
FONBET_MAX_CONCURRENCY=4

ML_MIN_EDGE=0.03
ML_MIN_CONFIDENCE=0.60
MIN_STAKE=50
MAX_STAKE_FRACTION=0.20
MAX_EVENT_EXPOSURE_FRACTION=0.02
MAX_DAILY_LOSS_FRACTION=0.05
MAX_ODDS_AGE_SECONDS=8

LLM_MODEL_PATH=/models/model.gguf
LLM_CONTEXT_SIZE=4096
LLM_GPU_LAYERS=auto
LLM_REQUIRED=true

RESEARCH_ENABLED=true
RESEARCH_MAX_PAGES=5
RESEARCH_MAX_AGE_SECONDS=86400
RESEARCH_TIMEOUT_SECONDS=10

BET_MODE=SIMULATION
```

Все параметры, влияющие на решение, должны попадать в snapshot/config version для воспроизводимости эксперимента.

---

# 44. Что не надо делать

Не делать:

- микросервис на каждый endpoint;
- прямые SQL-запросы из frontend;
- LLM с прямым доступом к PostgreSQL write access;
- LLM с direct browser control без sandbox;
- random train/test split;
- обучение по текущим результатам до момента decision timestamp;
- одну общую модель для всех видов спорта на старте;
- hardcoded parser selectors без tests;
- бесконечный research loop;
- парсинг каждые 5 секунд без jitter;
- реальные денежные ставки в MVP;
- автоматическое продвижение модели в ACTIVE без backtest + shadow period.

---

# 45. Recommended repository structure

```text
fonbet-ai/
├── docker-compose.yml
├── .env.example
├── README.md
├── Makefile
├── migrations/
├── configs/
│   ├── sports/
│   ├── models/
│   └── risk/
├── services/
│   ├── backend/
│   ├── collector/
│   ├── neural/
│   ├── llm/
│   ├── research/
│   ├── bet-manager/
│   └── worker/
├── frontend/
├── packages/
│   ├── contracts/
│   ├── sports-core/
│   └── db/
├── sports/
│   ├── football/
│   ├── hockey/
│   ├── basketball/
│   └── tennis/
├── infra/
│   ├── postgres/
│   ├── redis/
│   ├── minio/
│   └── monitoring/
├── tests/
│   ├── contract/
│   ├── collector/
│   ├── sports/
│   ├── neural/
│   ├── llm/
│   └── betting/
└── docs/
```

---

# 46. Development order

Правильный порядок реализации:

```text
1. contracts
2. DB schema + migrations
3. one FON.BET parser
4. event/state/odds ingestion
5. historical data viewer
6. feature builder
7. baseline ML
8. backtester
9. virtual bankroll
10. bet-manager
11. LLM JSON interface
12. research service
13. ML + LLM ensemble
14. frontend analytics
15. monitoring
16. second sport
```

Не начинать с LLM. Без качественного timestamped dataset LLM ничего принципиально не исправит.

---

# 47. Minimum viable scientific experiment

До сложного deep learning система должна уметь провести такой эксперимент:

```text
Collect football live data
↓
Store every event state
↓
Store odds history
↓
Create snapshots at decision times
↓
Train baseline model
↓
Walk-forward backtest
↓
Simulate bets through bet-manager
↓
Measure P&L/drawdown/calibration
↓
Repeat with LLM disabled
↓
Repeat with LLM enabled
↓
Compare statistically
```

Главный научный вопрос проекта:

> Дает ли информация, извлекаемая только из временной динамики линии FON.BET и состояния матча, дополнительное предсказательное преимущество после учета букмекерской вероятности и расходов/ограничений исполнения, и дает ли текстовый web research + LLM дополнительную информацию поверх этого baseline?

---

# 48. Definition of Done для первой рабочей версии

MVP считается рабочим, когда одновременно выполняется:

- `docker compose up -d` запускает все обязательные сервисы;
- collector получает FON.BET events;
- collector работает с random 5–10 sec polling;
- raw snapshots сохраняются;
- normalized events/state/odds сохраняются;
- frontend показывает live timeline;
- есть хотя бы один sport adapter;
- есть baseline ML model;
- prediction сохраняется с model/feature versions;
- LLM возвращает JSON по schema;
- research packet может быть передан LLM;
- bet-manager валидирует proposal;
- virtual bankroll изменяется только через ledger;
- virtual bet settlement работает;
- есть walk-forward backtest;
- есть P&L/drawdown/calibration metrics;
- есть test на отсутствие future leakage;
- при stale odds система не создает virtual bet;
- при restart контейнеров история не теряется.

---

# 49. Основные открытые настройки, которые надо вынести в config

Не хардкодить:

```text
sports enabled
markets enabled per sport
polling interval
max collector concurrency
odds freshness limit
minimum edge
minimum confidence
stake cap
exposure cap
daily loss cap
LLM required/optional
LLM model path
research domains
research freshness
research frequency
backtest latency
retention periods
```

---

# 50. Финальная логика решения

Итоговый pipeline должен выглядеть так:

```text
                    ┌──────────────┐
                    │ FON.BET data │
                    └──────┬───────┘
                           ▼
                     Feature Builder
                           │
                           ▼
                     Numerical ML
                           │
                     probabilities
                           │
               ┌───────────┴───────────┐
               ▼                       ▼
          Market signal            Candidate
                                       │
                                       ▼
                                  Web Research
                                       │
                                       ▼
                                      LLM
                                       │
                                structured JSON
                                       │
               ┌───────────────────────┘
               ▼
          Bet Proposal
               │
               ▼
          BET MANAGER
               │
       ┌───────┴────────┐
       │                │
    REJECT            ACCEPT
                        │
                        ▼
               Virtual Executor
                        │
                        ▼
               Immutable Ledger
                        │
                        ▼
                    Settlement
                        │
                        ▼
                   Training data
```

Ключевая архитектурная граница: **ML/LLM предлагают, `bet-manager` решает, executor исполняет только то, что прошло проверки, а база хранит каждую стадию с timestamp.**

## Маршрутизация теннисных источников и резерв Flashscore

Порядок получения фактов: подтверждённые локальные snapshots и канонический архив → работающие альтернативные HTTP-адаптеры → Flashscore только когда для конкретного участника/матча и конкретной возможности нет сохранённых данных. Счёт и результат связанного с Fonbet события всегда берутся из Fonbet; Flashscore не вызывается для повторного получения этих полей. Качество и полнота каждой возможности учитываются раздельно, поэтому история игрока не запускает запрос PBP и наличие результата не означает наличие статистики.

TennisExplorer profile `?annual=all` включает блоки `matches-YYYY-N` и `matches-YYYY-N-data`; парсер учитывает все страницы ответа, сверяет их номера и отбрасывает doubles team rows. Parser upgrade переигрывает все сохранённые профили, включая игроков вне текущей ITF-выборки, только по SHA-256-проверенному raw из MinIO и с исходным `available_at`, без нового HTTP запроса. Такая локальная обработка продолжается при паузе источника и исчерпании HTTP-квоты. `pagination_complete` означает лишь согласованность видимых страниц одного ответа: это не подтверждает полную карьеру, квалификации или перенесённые встречи; coverage остаётся `partial`.

Для истории игрока любой сохранённый профильный набор с ненулевым числом матчей остаётся доступным расчётам, даже когда его coverage устарело. В этом случае профиль помечается `stale` и refresh-задание завершается с причиной `STORED_HISTORY_EXISTS`; медленный полный архив Flashscore не запускается. Обновление выполняют фоновые внешние источники; возраст и `source_watermark` не подменяются временем расчёта метрик. Если сохранённых матчей нет, разрешён Flashscore fallback после проверки альтернативного архива. Само отсутствие Flashscore ID не запускает поиск профиля: identity lookup допустим только для уже существующего PBP задания со статусом `waiting_players` и причиной `PLAYER_SOURCE_IDS_MISSING`; после разрешения ID сохранённую историю всё равно не пересканируем.

Для PBP Flashscore разрешается только если нет пригодной по качеству альтернативной последовательности требуемого временного среза. Диспетчер live PBP проверяет сохранённую API-Tennis/MCP ленту до поиска Flashscore ID и не создаёт сетевую работу, пока полная альтернативная лента остаётся свежей. Неполная последовательность не объявляется полной и не объединяется с Flashscore автоматически: она остаётся отдельной версией с исходными gaps, а fallback должен быть обоснован отсутствием пригодной PBP, а не отсутствием результата/истории в целом. Любой fallback сохраняет причину, источник и качество; 403/cooldown и queue backoff не обходятся.

Архивный PBP-dispatcher следует тому же порядку: для завершённого матча он сначала пытается связать уже сохранённый API-Tennis/MCP документ по строгим canonical/player-ID и временным условиям. Если tape найден, job завершается с указанием источника и полноты; partial остаётся partial. Только при отсутствии такой записи допускается искать Flashscore ID и ставить Flashscore fallback. Активный lease сохраняет право завершить задачу сам; повторный dispatcher не перехватывает running job.

При ленивой материализации архива поиск кандидатов учитывает подтверждённые варианты транслитерации фамилии; например, русская «К» в имени Cretu может передаваться латинской `C`. Это только поиск кандидата: запись связывается с участником, если полное имя источника проходит проверку и остаётся ровно одна полная личность TennisMyLife; множественные совпадения и короткие aliases не разрешаются порядком источников. Если свежие внешние факты появились после постановки профильной Flashscore-задачи, задача закрывается как `completed_from_external_cache`, её attempt token отзывается, и старый scraper не может опубликовать результат. Та же reconciliation применяется к `queued`, `retry` и `blocked` задачам, если включённый источник уже покрыл `match_history`; `running` задачи с действующим lease не затрагиваются. Сохранённые метрики истории также закрывают неактуальную профильную работу, кроме отдельной потребности Flashscore identity для PBP. Независимая потребность PBP identity не закрывается историей игрока.

Так как внешние HTTP-адаптеры и Flashscore dispatcher работают независимо, worker повторно проверяет профильную историю непосредственно перед началом полного Flashscore scrape. Если альтернативная история появилась во время поиска или подтверждения профиля, scrape не начинается: задача закрывается как `completed_before_archive_from_alternative_history`, её lease token отзывается, а источник записывается в метрике предотвращённых Flashscore-запросов. Повторная проверка учитывает и ранее материализованные метрики с устаревшей coverage: их возраст помечается как stale, но сам по себе не является основанием заново загружать профильный архив.

Queue API для профильной задачи, которая выполняет только поиск Flashscore identity из-за отдельного пробела PBP, показывает `required_capability=point_by_point` и причину `PBP_IDENTITY_MISSING_HISTORY_AVAILABLE`. Так наличие свежей истории не маскирует узкую недостающую возможность и не выглядит как повторная загрузка уже доступной истории.

Отрицательные ответы Flashscore не должны превращаться в горячую очередь: `LIVE_MATCH_NOT_FOUND` использует экспоненциальную паузу до шести часов, а диспетчер обязан уважать `next_run_at`. Для профильного поиска `SEARCH_COMPLETED_NO_MATCH` повторяется не чаще одного раза в семь дней; точное отклонение кандидата по имени, CAPTCHA и неразрешимая страна блокируют автоматические попытки до ручного решения или нового точного сопоставления. Обычное событие не снимает сохранённый backoff. Если альтернативный источник добавил историю, расчёт использует её и завершает лишнее задание без Flashscore.

## Независимый live-прогноз тенниса (research-контур)

`TennisForecast` — отдельный прогнозный контракт без коэффициентов, рыночных вероятностей, суммы и рекомендации ставки. Он хранит неизменяемые срезы вероятностей следующего очка, текущего гейма, сета и матча, сценарии на три очка и два гейма, качество/причины и версии модели/признаков. `neural` рассчитывает этот контур отдельно от обычных ML-предложений; результат может существовать без котировки и не создаёт запись в bankroll. `bet-manager` остаётся единственным компонентом регистрации ставок.

Для выбора событий прогнозный контур включает свежие одиночные Fonbet live-матчи (`last_seen_at` не старше 90 секунд) и prematch-матчи с `scheduled_start_at` от текущего времени до шести часов вперёд. Завершённые события, stale live-флаги и doubles исключаются из текущего прогнозного serving-контура. Prematch-срез строится из состояния 0:0 и помечает отсутствие live-состояния; live-срез использует последнее достоверное состояние. Если live-состояние отсутствует или не разбирается, сохраняется недоступность с причиной, а не прогноз из 0:0. Более поздние prematch события не обрабатываются этим контуром. Окно не меняет общую очередь ставок и её policy.

#### Парный теннис: отдельный контур данных

Парные события регистрируются в теннисной research queue и получают ожидание `DOUBLES_ROSTER_PENDING`; collector больше не отбрасывает парные prematch строки. Составная строка Fonbet разбивается на четыре candidate display names. Эти строки не являются подтверждёнными личностями: каждый участник проходит индивидуальное сопоставление источников, а slash-имя команды не создаёт профиль одиночного игрока. Дисциплина хранится отдельно как `mens_doubles`, `womens_doubles`, `mixed_doubles` или `unknown_doubles` и должна опираться на данные источника.

Flashscore worker выполняет полный keyset проход сохранённого doubles-event архива отдельными пакетами до 100 событий, сохраняя UUID checkpoint после подготовки пакета; один запуск ограничен 15 минутами, общий объём не ограничен. Проход повторно регистрирует задания идемпотентно и подготавливает четыре individual candidate profiles. Он не подтверждает стороны пары и сам по себе не запускает doubles PBP match lookup.

`tennis_doubles_roster_observations` хранит append-only версии состава A/B, scoring-format evidence, источник и `available_at`; незавершённый roster остаётся pending. `tennis_doubles_pairs` идентифицирует пару неупорядоченными двумя подтверждёнными canonical player IDs. `tennis_doubles_match_observations` сохраняет парные результаты отдельно от одиночных проекций; score-only запись не устанавливает победителя без доказанного формата. Смена партнёра создаёт другую пару, смена ориентации сторон сохраняется как другая раскладка события. Scoring rules обязательны как отдельный версионированный источник; код не выводит advantage/no-ad или tie-break формат из пола, названия тура либо дисциплины.

Это foundational storage/registration, а не admission: doubles PBP linking, подтверждение четырёх участников и ориентации, переходы счёта и независимый контракт `tennis_doubles_odds_free_v1` ещё не завершены. Singles matcher и его coverage остаются изолированы; наличие парных строк не увеличивает singles coverage. Обучение doubles запрещено до полного archive replay, отдельного digest и chronological folds, PIT-аудита и прохождения существующих порогов 500 train / четыре окна по 100 / holdout 200 с обоими классами.

Текущий исследовательский baseline использует исторические очки подачи только с известными знаменателями и точные правила счёта для расчёта ближайших состояний. У serving observations отдельно хранятся `source_event_at`, время первого известного импорта `available_at`, `availability_provenance`, `source_confidence` и `retrospective`; event date не используется как время доступности. Для старых charting rows прежний backdated `available_at` сохраняется в `legacy_available_at`, а новые PIT-срезы видят такую строку только с момента исправления. Окно serving features ограничено событиями за предшествующие 365 дней и дополнительно требует `available_at <= as_of`; объём, свежесть, происхождение, доверие к источнику и retrospective-флаг сохраняются в forecast provenance. Обычные Fonbet score polls не доказывают, что между опросами произошло ровно одно очко, поэтому не обновляют оценку подачи и не становятся очковыми метками. Повторные одинаковые снимки и пропуски не считаются наблюдениями. Baseline не читает Fonbet odds. Внешний importer по умолчанию использует разрешённый доступ; отдельное opt-in восстановление Flashscore описано в разделе «Локальное восстановление доступа Flashscore». Логистическая регрессия, бустинг, отдельная GRU, аудит и стратегия оценки цены остаются исследовательскими этапами roadmap; до выполнения model-release гейтов кандидаты не становятся боевыми.

Независимые LR/GB/GRU primitives пока принимают только переданные вызывающей стороной примеры и не загружают БД. Их экспериментальные checkpoint используют schema 2: фиксируют ordered feature names/version, target, seed, training device (включая текст причины CPU fallback), параметры модели и инференса, версии inference contract и калибровки. Пока калибратор не обучен, записывается явный `uncalibrated_v1`; он не означает калиброванную вероятность. Save/load parity проверяется только на fixtures. Это checkpoint contract, а не разрешение запускать обучение по рабочей выборке.

Снимки доступны через `GET /api/events/{event_id}/forecasts` и `/forecasts/latest`, а карточка матча показывает прогнозный срез отдельно от существующих вердиктов и ставок: вероятность обоих игроков, счёт на момент среза, изменение счёта/качества относительно предыдущего доступного среза, причины качества и короткие сценарии. Соседний повтор состояния подавляется по digest. Последовательность `A → B → A` сохраняется: повторный `A` получает следующий `sequence_no` и не схлопывается со старым срезом.

Для раздельной оценки цены Backend предоставляет read-only `GET /api/tennis/odds-free/strategy-replay?confirm_positive_ev=false`. Маршрут выбирает все live-события и только prematch с началом в ближайшие шесть часов; читает forecasts и odds snapshots за последние шесть часов. `TennisForecast` остаётся odds-free: replay выбирает двухсторонние цены `match_winner`/текущего `set_winner` с `observed_at <= execution_at`, где `execution_at = calculated_at + execution_latency_sec`; задержка по умолчанию 2 секунды задаётся в `sports/tennis/tennis.cfg`. Обе стороны должны быть активны, иметь валидную цену и быть не старше `max_odds_staleness_sec` на момент исполнения (по умолчанию 15 секунд). Replay применяет окна, минимальные/максимальные edge и число подтверждений из `tennis.cfg`; `confirm_positive_ev=true` дополнительно требует `probability × odds − 1 > 0` на каждом срезе подтверждения. Версия политики, задержка и предел свежести хешируются в ответе. Маршрут выдаёт только read-only candidate signals: он не создаёт `Bet`, `ModelBetJournal`, `LedgerEntry`, `BetProposal` или bankroll-операцию и не вызывает `bet-manager`. Это сохраняет границу replay/live: сигнал не является принятым решением; любое реальное предложение проходит все штатные проверки `bet-manager`. Неполная/устаревшая/закрытая линия, будущая котировка, недоступный прогноз или повтор того же timestamp не засчитываются как подтверждение.

### Подготовка участников и сохранённые метрики

Перед сохранением независимого tennis forecast `neural` вызывает `POST /api/tennis-history/prepare`. Research подбирает канонические профили обоих участников и параллельно обновляет их; первый прогноз ждёт готовности пары. Точные неоднозначные совпадения не объединяются. Новая история импортируется полностью с архивом исходных документов. Неполная первая пагинация остаётся в ожидании, а сохранённые метрики можно использовать как `stale`, если последующее обновление не удалось. Повторные опросы счёта не инициируют повторный полный импорт.

`tennis_player_profiles` содержит текущий материализованный агрегат и курсор; `tennis_player_metric_snapshots` хранит неизменяемые point-in-time версии вместе с `source_player_id` подтверждённой личности, использованной при их построении; `tennis_player_result_facts` хранит версии результатов отдельно по участникам с `played_at` и временем фактической доступности `available_at`. Поле `valid` — append-only коррекция: невалидная версия исключает результат из текущего агрегата, сохраняя старое значение для чтения `as_of` до момента исправления. При сборке метрик сначала выбирается последняя версия факта, затем применяются `valid` и временные ограничения. Новые более поздние матчи обновляют счётчики, Elo/Glicko-2/RD, форму, нагрузку и известные объёмы подачи инкрементально. Поздняя коррекция или out-of-order факт перестраивает метрики из выбранных версий фактов вне пути инференса. Сохранённая последовательность последних результатов позволяет пересчитать окна 90/365 дней при чтении без обхода полного архива. При коррекциях `A → B → A` сравнивается только последняя версия результата; старое совпадение `A` не подавляет новое исправление.

Метрики включают результат/объём по поверхности и уровню турнира, форму за последние 10/20 матчей и 90/365 дней, нагрузку и числители/знаменатели статистики подачи. Неизвестный объём не заменяется синтетическим числом. Независимый replay обновляет парный Glicko-2 для обеих сторон из общего предматчевого состояния с учётом рейтинга и RD соперника; serving/return residual корректируется относительно доступной истории приёма/подачи соперников. Версия snapshots `tennis_independent_metrics_v4` также сохраняет H2H по canonical opponent ID только для подтверждённых участников; live использует H2H лишь при совпадающих взаимных записях обеих PIT snapshots. Official singles ranking допустим из `live_tennis_api_official`: provider profile должен иметь `ranking_status=ranked`, точное подтверждённое имя/ID, ATP/WTA tour, raw document, content hash и реальное `available_at`. Бесплатный endpoint не публикует effective ranking week, поэтому `ranking_date` остаётся неизвестной; свежесть определяется по `available_at` (не старше 30 дней), а архивная дата не подставляется. Непроверенные, устаревшие и неоднозначные записи исключаются.

Для независимого baseline Research переиспользует локальные архивы и `ext_tennis_*`: фоновый причинный replay подтверждённых canonical singles результатов сохраняет общий и surface Elo, парный Glicko-2, rolling win-rate за 10/20 матчей и 90/365 дней, H2H и opponent-adjusted serve/return. Каждое окно несёт число матчей, побед, поражений и win-rate; окна дат пересчитываются относительно forecast cutoff. Версии snapshots неизменяемы и содержат dependency digest. В worktree baseline `tennis_odds_free_v3` / `tennis_v1.2.0` добавляет H2H как отдельный компонент равновесной смеси и вектор признаков; старые сохранённые прогнозы остаются в своих версиях. Ranking observations принимаются только из профилей, где провайдер явно подтвердил позицию в ATP/WTA singles table; ID присоединяется через точное подтверждённое имя/ID и сохранённый raw response. Дата публикации недельной таблицы не представлена бесплатным endpoint и не реконструируется; доступность фиксируется фактическим временем получения и ограничивается 30-дневным окном.

Research предоставляет `GET /api/tennis-history/players/{participant_id}`. Backend отдаёт краткую метрику в карточке матча и профильный API. `last_full_history_scan_at` отделяет полный первоначальный/ежемесячный обход от обычной актуализации; между полными обходами загрузка продолжается до 30-дневного overlap от сохранённого source watermark. Ни подготовка игроков, ни прогноз не создают предложений ставок или операций bankroll.

### Подготовка участника и сохранённые метрики

Для одиночного теннисного события neural перед записью независимого прогноза вызывает `POST /api/tennis-history/prepare`. Research находит обоих участников по каноническим Fonbet ID/однозначным алиасам, параллельно актуализирует профили, а прогноз получает только после готовности обоих. Безопасное автоматическое сопоставление разрешено для совпавшего полного имени, а также для единственной пары с простой однословной фамилией и совпадающей первой буквой имени. Составные/дефисные фамилии, несколько частей имени, нечёткие совпадения и несколько подходящих профилей остаются в ручных подтверждениях. Неподтверждённые старые ссылки без записи в `tennis_player_identity_links` не считаются валидными. После подтверждения запускается импорт страниц до проверяемого конца доступной истории; если конец не подтверждён, профиль остаётся неполным. При последующем сбое подтверждённые ранее метрики допускаются со статусом `stale`. Подтверждённо пустая история допускает prior с высокой неопределённостью. Повторные score polls используют профильный кэш и не загружают историю заново.

Связь варианта Fonbet participant с Flashscore player ID хранится append-only в `tennis_player_identity_links` с `candidate`/`confirmed`/`revoked`, доказательствами и `available_at`. Однозначное совпадение полного имени или простой пары «полная фамилия + первая буква имени» подтверждается автоматически и может использовать общую историю профиля. Более сложные и неоднозначные формы сначала сохраняются как кандидат и требуют ручного решения. Существующий ручной маршрут `/api/tennis-history/players/{participant_id}/resolve` подтверждает выбранный ID новой версией, а перепривязка создаёт отзыв старой связи. Neural выбирает последнее решение на `as_of`; более поздний отзыв не должен возрождать старое подтверждение. Подтверждённые варианты Fonbet, ссылающиеся на один внешний ID, могут читать одну сохранённую историю, но исходные события и участники не сливаются.

`tennis_player_profiles` хранит актуальный агрегат и курсор истории; `tennis_player_metric_snapshots` — неизменяемые point-in-time версии; `tennis_player_result_facts` — версии результатов на уровне участника. Новые матчи дописываются инкрементально, а исправления/поздно импортированные матчи запускают пересборку из выбранных версий фактов. Окна формы и нагрузки истекают при чтении метрик из последней годовой последовательности; live-прогноз не сканирует весь архив. В профиле учитываются результаты и объёмы по поверхности/уровню, последние 10/20 матчей, окна 90/365 дней, Elo, Glicko-2/RD и известные числитель/знаменатель подачи. Если знаменатель подачи неизвестен, это хранится отдельно. В текущем компактном Glicko-2 профильном кэше неизвестный соперник получает prior 1500/RD 350; использование совместной хронологии рейтингов, официальный рейтинг ATP/WTA и личные встречи остаются последующим этапом.

Результат доступен только после фактического `available_at` и snapshot метрик выбирается с ограничением `available_at <= forecast calculated_at`. Версии источника `A → B → A` сохраняются, а повтор неизменного снимка подавляется. Версия/digest доступных профилей входит в объяснение и fingerprint прогноза, поэтому обновление метрик пересчитывает прогноз и при неизменном счёте. Кэш профиля пригоден для расчётов, если последняя успешная синхронизация была не более семи дней назад; метрики каждого участника по-прежнему читаются в point-in-time срезе, поэтому свежая история одного участника не подменяет отсутствующую историю второго. Подготовка матча не ждёт Flashscore: она сразу использует уже сохранённые свежие метрики, а истёкший или отсутствующий профиль ставится на фоновое обновление с низким приоритетом. Новый матч сам по себе не запускает обновление истории игрока. Research предоставляет `GET /api/tennis-history/players/{participant_id}` и `POST /api/tennis-history/refresh-due`; worker ставит отслеживаемые профили в очередь по истечении семидневного окна. Backend отдаёт текущую сводку профиля в событии и проксирует просмотр. Подготовка профилей и forecast path не вызывают bet-manager и не создают операции virtual bankroll.


Очередь `tennis_player_refresh_jobs` хранит одно задание на участника, объединяет конкурентные запросы атомарным upsert и содержит статус, число попыток, lease, прогресс и ошибку. Worker забирает queued/просроченные задания через блокировку `SKIP LOCKED`; после перезапуска истёкший lease можно выполнить повторно. Работа скрейпера выполняется Research в отдельном потоке, HTTP endpoint только сохраняет задание.

Операционная таблица Flashscore не показывает ожидающие внешние данные задания: отсутствие кандидата ждёт недельного срока повтора, а `blocked`/`waiting_players` и ошибки отсутствующих идентификаторов скрыты до появления новых данных или ручного решения. `retry`/`queued` без срока запуска также не показываются как будто они готовы. `PERSISTENT_TRANSPORT_FAILURE` скрывается после суток от первого сбоя при сохранении задания и checkpoint. `EVENT_NO_LONGER_FRESH_LIVE` остаётся видимым последним с приоритетом 999, но является зависимым ожиданием: старый `next_run_at` не показывается как следующая попытка. Research возвращает такое задание в очередь только когда тот же Fonbet event снова активен, не завершён и обновлялся не более 90 секунд назад; до этого оно не захватывается dispatcher-ом и не создаёт запросов к источнику.

Research принимает `RESEARCH_HTTP_PROXY` для публичных источников. `HTTP_PROXY`/`HTTPS_PROXY` маршрутизируют внешние HTTP-клиенты и Chromium, а `NO_PROXY` всегда дополняется внутренними Docker-хостами, включая MinIO и PostgreSQL, даже если окружение хоста уже задаёт собственное значение. Compose добавляет host-network relay, слушающий только адрес gateway проектной сети и перенаправляющий запросы в локальный proxy. На этом сервере UFW разрешает только TCP от `172.26.0.0/16` к `172.26.0.1:17890`; правило сохранено в `/etc/ufw/before.rules`. Внешний GET к Flashscore и запись в MinIO проверены из Research, в том числе после его перезапуска.

### Point-by-point история тенниса

Очковые ленты Flashscore хранятся отдельно от Fonbet score snapshots. Счёт, статус и результат известного Neurobet матча берутся из Fonbet; PBP — дополнительная детальная лента для анализа розыгрышей и не требуется для получения обычного счёта. Основной сбор PBP использует компактный HTTP feed `https://global.flashscore.ninja/2/x/feed/df_mh_2_{source_match_id}` с общим Flashscore rate limiter и `x-fsign`. Ответ содержит опубликованные point-by-point данные всех сетов; неизменённый payload не сохраняется повторно, а новая версия появляется при изменении feed. При HTTP 403/429 применяется общий cooldown без браузерного повтора. Для live-события пустой HTTP 200 означает, что feed ещё не опубликовал розыгрыши: браузер не открывается, durable-задача повторяет HTTP по штатному интервалу. Для пустого/неразбираемого feed завершённого матча и обычной сетевой ошибки остаётся Chromium fallback. При fallback Research загружает обычной Chromium-сессией доступные вкладки сетов, архивирует каждый полученный HTML в object storage и записывает `tennis_point_documents` с отдельными `retrieved_at`, `parsed_at`, `available_at`, content hash и версией парсера. Фактические ссылки на матч и вкладки PBP берутся из DOM профиля/страницы матча; на проверенной локали вкладки имеют путь `summary/point-by-point/set-N`. `tennis_point_history_versions` содержит неизменяемый результат разбора, порядок очков, счёт до/после, подающего, победителя и качество перехода. Сторона home/away Flashscore сопоставляется со сторонами Fonbet только по наблюдаемым ID участников в источнике, сверенным с подтверждёнными профилями; либо по явному ручному подтверждению с сохранённым evidence. Порядок фамилий в URL slug не является доказательством ориентации. Если источник не позволяет однозначно сопоставить оба ID, ориентация остаётся `unknown`, а такие очки не используются как размеченные исходы. Парсер учитывает заголовки сетов и тай-брейка на русском и английском и структуру, где тай-брейк может располагаться вне основного history wrapper. Старые строки без доказуемого времени доступности имеют `availability_status=unknown_legacy` и не выдаются при `as_of`; время завершения разбора старого документа не переносится задним числом в прошлые live-срезы. Общий sport helper `is_legal_point_state` проверяет допустимость очкового состояния и используется парсером PBP и `neural` при чтении текущего счёта. Повтор соседнего документа с тем же хешем не добавляет подтверждений; изменившийся документ создаёт новую версию, включая возврат `A → B → A`. После изменения парсера новый parser version позволяет переобработать прежний HTML без изменения старых версий. Исторические страницы помечены `retrospective=true` и не становятся live-срезами задним числом.

Неоднозначный live-кандидат PBP получает отдельную durable-задачу `tennis_point_source_refresh_jobs`, ключ которой — `source_match_id`, поэтому загрузка и архивирование не ждут Fonbet link. Задача выполняется в общем background browser lane; зарезервированный live-PBP lane сохраняется. Lease и fencing token позволяют подобрать просроченную задачу после перезапуска worker, а старый исполнитель не может записать результат после потери lease. Пока матч не связан с событием Fonbet, документы и версии сохраняют `fonbet_event_id=NULL`, `retrospective=true` и исходную сторону Flashscore; они не становятся размеченными исходами. После подтверждения связи API может прочитать версии по source ID, но ориентация сторон по-прежнему требует подтверждённого evidence.

Сопоставление хранится в `tennis_point_match_links`. Автоматическая связь допустима только при единственном совпадении обеих сторон, временного окна и турнира; если внешние ID игроков ещё не привязаны, допускается сравнение обеих полных имён вместе с датой и турниром. Одного имени или одной фамилии недостаточно; неоднозначность остаётся кандидатом до ручного подтверждения. Фактический URL матча берётся из ссылки, сохранённой в DOM профиля, когда он доступен. Чтение сначала выбирает последнюю на `as_of` версию назначения каждой связи, затем применяет её статус; старое подтверждение не воскресает после новой версии. API `GET /api/events/{event_id}/point-history` поддерживает `as_of`, возвращает `resolved_as_of`, стабильную пагинацию событий, а `include_versions=true` запрашивает историю версий; состояние задания выбирается из append-only событий статуса на тот же момент. Клиент фиксирует `resolved_as_of` из первой страницы и передаёт его при запросе следующих страниц. У каждой версии хранится set number даже при пустом разборе, но пустая страница без подтверждённой PBP-вкладки, с отсутствующей разметкой или fetch error не считается исправлением и не заменяет ранее принятую последовательность. Затереть предыдущий сет может только отдельная авторитетная версия с `explicit_empty_correction=true`; общая проверка `is_authoritative_point_history_version` используется в API, аудите и corpus review. Сырой HTML сначала сохраняется в MinIO, затем запускается парсер. Исследовательская карточка показывает число подтверждённых очков, время источника и разрывы. PBP не является обязательным условием baseline-прогноза по достоверному Fonbet state и не создаёт ставку.

Завершённые одиночные матчи Fonbet с числовым ID пополняют исторический PBP backfill независимо от шестичасового окна прогноза. Он переиспользует сохраняемую `tennis_point_refresh_jobs`, общие source slots и lease fencing; live задания имеют приоритет перед архивными. Перед PBP сборщик требует корректный завершённый результат и ищет архивный матч по двум подтверждённым профилям, дате и турниру. Неоднозначные кандидаты переходят в общую очередь ручных подтверждений, отклонённая пара исключается из последующих поисков. Архивные последовательности остаются retrospective: они могут подтвердить метку только для сохранённого Fonbet-среза с единственной совпадающей позицией. При импорте профилей пересекающиеся наборы Flashscore player/match ID сериализуются transaction advisory locks в детерминированном порядке; текущие projection и последнее observation читаются пакетно для всей страницы, что устраняет check-then-insert конфликт уникального match ID и заменяет несколько запросов на матч тремя пакетными чтениями. Для PBP-вкладок глобальный source regulator уже обеспечивает минимальный интервал запросов, поэтому повторная локальная пауза между сетами применяется только при автономном вызове без общего регулятора. Formatter Research принудительно использует UTC независимо от `TZ`: время событий и `available_at` в БД остаётся UTC, и логовый суффикс `UTC` теперь совпадает с фактическим временем, а не с локальным временем контейнера.

Аудит допуска (`scripts/research/tennis_label_audit.py`) строит один immutable manifest на общих матчах и временных границах, маскируя неизвестные цели. В train/validation/holdout считаются только уникальные матчи, у которых есть метка конкретной цели; число всех матчей окна выводится отдельно как `candidate_matches`. В хронологию входят только реальные `available_at`/`observed_at` официального результата: `scheduled_start_at` и время завершения не заменяют время знания результата. Для поиска доказанного Fonbet snapshot аудитор использует точный score и индивидуальный `first_seen_at`; сохраняемое время берётся из последнего найденного точного snapshot как консервативная верхняя граница доступности. Поиск идёт индексом `(event_id, observed_at)` и не восстанавливает более раннее знание по расписанию. Каждый выровненный пример записывается в JSONL provenance артефакт со ссылкой на Fonbet-срез, PBP-документ/версию и связь сторон. Архивные Fonbet raw-свидетельства для event state связываются с точным snapshot через append-only `tennis_event_state_raw_evidence` (миграция 058): проверяются исходное `collected_at`, content hash/object key, единственный source event и повторный разбор того же score/state. MinIO `LastModified` используется только для поиска кандидатов и никогда как `available_at`; исправления добавляются новой записью, старые snapshots не меняются. Research повторяет bounded PIT coverage audit последних 48 часов каждые шесть часов и сохраняет summary плюс gzip JSONL с результатом каждой группы/причиной отказа в архиве и `external_tennis_source_state`. Отчёт об обнаружении данных не разрешает обучение: оно закрыто до прохождения фиксированных порогов четырёх целей и сертификации каждого обязательного входа.

Версионированный вход кандидатов `tennis_odds_free_v1` задаётся `ODDS_FREE_FEATURE_NAMES` в `services/neural/app/tennis_forecast.py`: Elo и разница Elo, 90-дневная форма и объём истории обоих игроков, маски отсутствующих метрик, сглаженная вероятность подачи и вес выборки, сет/гейм/очковое состояние, подающий, тай-брейк, формат best-of и поверхность. Этот контракт и уже записанные прогнозы v1 сохранены для воспроизводимости. Независимый исследовательский baseline использует отдельные `tennis_odds_free_v2` и `tennis_v1.1.0`; он не подключает LR/GB/GRU и не является подтверждением качества. Новый writer читает только подтверждённую PIT-связь личности, canonical metric snapshots и ranking observations с `available_at`, записывает использованные компоненты, пропуски, объёмы и digest параметров в forecast provenance. Фоновый source worker запускает хронологический replay при изменении канонических результатов, versioned serve facts, подтверждённых identity-links или сохранённых внешних ranking-профилей. Generation state coalesces изменения, dependency digest фиксирует вход истории, а snapshots и ranking observations остаются append-only. Архивный `ranking_date` без source observation не преобразуется в PIT-время; текущие ranking records берутся из сохранённого точного provider profile с source reference и content hash. Схема и защита snapshots находятся в миграциях 047–050. Live inference читает готовые snapshots, а неизвестный формат оставляет match-win недоступным. Коэффициенты и рыночные вероятности не входят в новый контракт.

Сбор live point history запускается через durable `tennis_point_refresh_jobs`; worker проверяет очередь, Research берёт lease и повторяет сбор с интервалом 30 секунд. Полный импорт профилей хранится в `flashscore_import_jobs`, прогресс страницы и профиля пишется в БД, а повторный вызов маршрута коалесцируется в почасовое задание с версией парсера в ключе. Каждый браузерный обход профиля выполняется в отдельном процессе с жёстким таймаутом; по превышении процесс завершается, а его checkpoint продолжает durable job после перезапуска. Запросы к Flashscore проходят через PostgreSQL очередь с приоритетами live PBP, подготовка участника, затем архив; каждая заявка обновляет heartbeat, lease продлевается во время ожидания и работы, а строки без heartbeat 15 секунд удаляются даже при ещё действующем lease. Каждая операция держит advisory lock на непулируемом соединении; записи результата по игроку дополнительно требуют актуальные token, running status и lease. Повторная обработка архивных строк разрешена для назначения фактов после позднего подтверждения личности; неизменённые факты подавляются по последней версии и остаются идемпотентными. Neural и API профиля скрывают legacy-метрики, пока нет действующей подтверждённой связи, и отклоняют кэш, чей source ID конфликтует с выбранной связью. Checkpoint хранит страницу, match IDs, архивный документ и следующее действие; при восстановлении текущая первая страница сравнивается с архивом, а сохранённый префикс принимается только при непрерывной нумерации и проверяемом содержимом. Ответ пустой страницы (`0`/пустое тело) считается завершением полной доступной истории только после второго последовательного HTTP 200 и точного совпадения `allEventsCount` с уникальными одиночными ID; нестабильный ответ, несовпадение счётчика, сетевой сбой, лимит страниц или неподдерживаемое тело оставляют импорт неполным. `allEventsCount` в Flashscore относится к одиночным результатам, тогда как общий feed включает парные/смешанные события; общий и одиночный счётчики архивируются отдельно. Парные строки остаются в источниковых документах, но не становятся метками результата одиночного игрока. Парсер новой версии может повторно обработать проверенные документы предыдущих версий по профилю, feed URL, номеру страницы и SHA-256, не загружая неизменённые страницы повторно. Полный импорт различает завершённые исходы и исключённые строки с причиной; если новая версия парсера снимает прежнюю метку, она дописывает `valid=false` fact и пересчитывает snapshot, не удаляя старую версию. Интервал между операциями не менее двух секунд. Ошибки получают backoff; завершённый матч получает статус `finalized` только после подтверждённой полной загрузки и явного маркера конца. Токены попыток fencing-ят просроченные процессы; запись результата требует действующий токен, `running` и неистёкший lease. Завершения и статусы записываются транзакционно, а append-only история доступна для `as_of`. Разбиение эксперимента записывается в единый хешированный manifest по целым матчам и применяется ко всем целям с масками меток; качество закрытого holdout не открывается до выбора кандидата. В развернутом окружении egress проходит через host relay на gateway проектной сети и ограниченное UFW правило. Runtime-проверка одного завершённого матча подтвердила три архивных сета, 224 подтверждённых ретроспективных события и непустой `as_of` API. Приёмка полного этапа всё ещё требует ручной сверки 20 матчей и тестов восстановления/fencing очереди.

## Отдельный исполнитель Flashscore

Сервис `flashscore-worker` собирается из Research image отдельной командой и исполняет durable очереди профилей, point history и архивного импорта. Он раз в 15 секунд ищет одиночные теннисные события: live с Fonbet-обновлением не старше 90 секунд и prematch до шести часов. Сначала он подготавливает оба профиля, затем ставит PBP только live-матчам. Общий Redis worker больше не dispatch-ит эти задания, HTTP Research не подбирает archive jobs при включённом dedicated executor. Существующие API подготовки/dispatch/import остаются совместимыми.

В dedicated worker default executor ограничивается `FLASHSCORE_BROWSER_PROCESSES` (по умолчанию 2, максимум 4). Chromium/Playwright pool thread-local, поэтому этот лимит уменьшает число browser owners внутри worker. Дополнительно Research и worker используют общий Docker volume с двумя OS file-lock слотами: каждый слот удерживается с момента запуска Chromium до закрытия браузера, а ядро освобождает его при падении процесса. Это охватывает также изолированные scraper subprocess, которые не ограничивались executor threads. При отсутствии свободного слота новая задача ждёт заданный `FLASHSCORE_BROWSER_SLOT_WAIT_SECONDS`; общий Postgres source limiter независимо ограничивает сетевые операции и интервалы запросов.

После часового прогона в поток добавлены `tennis_match_lookup_jobs` и поле `tennis_player_refresh_jobs.next_run_at`. Ошибки поиска профиля хранят причину и backoff; подтверждённый ответ без профиля перепроверяется через шесть часов, а неоднозначная личность ждёт ручного подтверждения. Match lookup работает только с подтверждёнными Flashscore ID обоих игроков. Снимок общей live-страницы переиспользуется 30 секунд; уникальное совпадение по двум ID создаёт версионируемую связь и немедленно будит PBP. PBP без ID или связи остаётся в `waiting_players`/`waiting_match` и не считается просроченным. Неоднозначные ссылки попадают в существующий поток ручного разрешения. Очередь показывает поиск матча, коды причины, следующую попытку, число новых PBP-документов и подтверждённых связей за последний час.

Проверка live-поиска выявила, что серверный HTML показывал кнопку раньше, чем Flashscore подключал её обработчик, а появившееся поле имело текстовый тип и placeholder `Type your search here`. Поиск теперь дожидается завершения загрузки страницы, нажимает видимую кнопку `aria-label=Search` и выбирает видимое поле по placeholder. Контрольный запрос `Arantxa Rus` вернул профиль `Rus Arantxa` (`84GyAaXB`) без автоматического изменения подтверждённых связей. При последней runtime-проверке 11 матчей оставались подходящими, 3 игрока были подготовлены; PBP-документы и связи за последний час не появились, так как соперники части матчей ещё не имеют подтверждённых профилей.

Глобальный регулятор `flashscore_source_control` (миграция 026) ограничивает всех исполнителей двумя активными запросами и интервалом не менее двух секунд между стартами. Заявки хранятся в `flashscore_source_requests`; слот назначается короткой транзакцией, а PostgreSQL-соединение закрыто на время сети. Live PBP сохраняет приоритет, архив повышается после 10 секунд ожидания. Cooldown при распознанном 403/429 временно снижает лимит до одного запроса. Ожидание свободного network slot для live PBP ограничено 60 секундами (или меньшим общим/специальным лимитом); timeout до отправки HTTP возвращается как `SOURCE_QUEUE_TIMEOUT`, не запускает Chromium fallback и освобождает live executor. Остальные категории сохраняют `FLASHSCORE_SOURCE_LOCK_WAIT_SECONDS`. API очереди `GET /api/tennis-history/flashscore/queue` и статуса `GET /api/events/{event_id}/flashscore-research` только читают БД. Вкладка планировщика показывает эту очередь отдельно от существующего web research.

После закрытия подтверждения задание со старым статусом `waiting_confirmation` может остаться без активной заявки из-за прежнего поведения очереди. При dispatch Research теперь проверяет такие строки: если заявка ещё `pending`, задание остаётся замороженным; если заявка закрыта или отсутствует, поиск возобновляется без автоматического одобрения кандидата. Для матчевого задания сначала возобновляется только поиск источника, а PBP остаётся в `waiting_match` до установленной связи. На preflight-срезе 2026-10-21 обнаружено 199 таких заданий; после выкладки повторный проход вернул 200 заданий в очередь, оставил ноль ожиданий без pending-заявки и создал три новые неоднозначные заявки с тремя корректно замороженными заданиями.

Экспериментальный odds-free контракт `tennis_odds_free_v1` хранит упорядоченный allowlist в `services/neural/app/tennis_forecast.py`. Группы происхождения — метрики игроков, serving-оценки каждого участника, состояние события, формат матча и покрытие — перечислены рядом с признаками. `sets_to_win` зависит от `best_of` и проходит отдельную обязательную PIT-группу `event_format`; неизвестный формат нельзя считать contract default. `validate_odds_free_feature_availability` отвергает отсутствующий или будущий source timestamp, кроме явно указанной группы с точным contract default. Default не получает фиктивного source timestamp: он отражается отдельно в provenance и должен соответствовать пропуску/приору в фактическом feature vector. Point-in-time сертификация не означает достаточность или качество наблюдаемых спортивных данных.

Для прогноза tennis score format `best_of` должен быть явно известен как 3 или 5. Collector и sport adapter сохраняют только такое явное значение из поля источника `best_of`; формат не выводится из турнира, gender, текущего счёта или номера сета. При первой записи в `Event.metadata_json.best_of_available_at` фиксируется время наблюдения Neurobet; последующие одинаковые значения не сдвигают timestamp, а новое значение получает время новой доступности. При отсутствии timestamp/value или неподдерживаемом значении live parser и prematch baseline сохраняют недоступность `UNSUPPORTED_FORMAT`. Это предотвращает ложные вероятности матча и сценарии при неизвестном формате. Формат входит в odds-free feature contract и должен быть доступен не позже cutoff прогноза.

Live Tennis API catalog обходится постранично с исходными bytes, hash, параметрами, полученным временем и checkpoint. Для поиска Fonbet overlap имена обеих сторон сравниваются в прямом и обратном порядке; совпадения по имени сохраняются только как диагностические candidates с score. Они не создают identity link и не делают metadata PIT-доступными. Для проекции explicit `best_of`/surface требуется подтверждённая связь обеих сторон; timestamp проекции не может быть раньше каталога и identity evidence. Неоднозначные пары остаются unresolved до проверенного source-profile/alias или отдельного подтверждения.

Сценарные ветви на 3 очка и 2 гейма объединяются по полному конечному состоянию, включая подающего и тай-брейк. Нельзя отбрасывать маловероятные состояния ради UI top-N: оставшийся набор перенормируется до вероятностной массы 1. Завершённый матч является поглощающим состоянием. Regression в октябре 2026 выявила потерю массы при усечении неизвестного подающего до восьми исходов; усечение удалено и добавлены тесты для deuce, tie-break, best-of-5 и terminal match.

Поиск Flashscore-профиля использует потокобезопасный process-level `httpx.Client` с keep-alive пулом максимум из двух соединений. Каждый реальный GET отдельно резервирует durable source slot, поэтому повторное использование TCP/TLS не обходит общий интервал или concurrency limit. Пул закрывается при завершении Research/worker. Парный короткий замер на 2026-10-21 для одинакового поискового GET показал медиану 0.21665 с с новым клиентом против 0.07025 с с pooled connection; это latency endpoint, не end-to-end throughput. Подробности — `docs/research/flashscore_http_pool_benchmark_2026-10-21.json`.

`services/neural/app/independent_tennis_models.py` содержит fixture-only основу последовательного odds-free GRU: статические признаки игрока плюс до 64 доступных состояний с интервалом и маской пропусков, отдельные heads point/game/set/match, loss маскирует неизвестные цели, веса нормируются по целому матчу. Префикс выбирает только `observed_at <= as_of`, сжимает соседние одинаковые polling-снимки, но сохраняет последовательности `A → B → A`. Checkpoint фиксирует feature allowlist/version, цели, seed и архитектуру; CPU загрузка parity-tested. Этот модуль не строит выборку из БД и не запускает обучение.

Если dispatch отзывает устаревший архивный player-refresh lease ради участника текущего live/prematch события, профиль не остаётся в UI в ложном состоянии `running`: при наличии метрик он переводится в `stale`, без метрик — в `pending`, с причиной `REFRESH_PREEMPTED_FOR_CURRENT_EVENT`. Ранее сохранённые метрики не меняются; старый изолированный subprocess остаётся ограждён fencing token и не может опубликовать результат.

Свежий рабочий preflight от 07:50 UTC сохранён в `docs/research/tennis_label_audit_2026-10-21_0750.json`, manifest `tennis_training_manifest_6d13c80e7fdd.json`. В manifest 1,860 матчей; point/game/set размечены в 22 матчах глобально, но только 15 на общей timeline (train 6, validation 2/2/1/1, holdout 3), все PBP ретроспективны. Матчевая цель имеет размеры train 892, validation 149 каждое, holdout 372, но все temporal precedence folds провалились. Feature PIT 0/3,266, 470 результатов без доказанного source-времени. Gate `blocked`; holdout quality закрыт.

Инкрементальный refresh известного Flashscore-профиля ограничен отдельным deadline (по умолчанию 120 секунд), поскольку он читает только recent-overlap окно; первичная полная история сохраняет 300 секунд. Настройки — `FLASHSCORE_TENNIS_INCREMENTAL_TIMEOUT_SECONDS` и `FLASHSCORE_TENNIS_PROFILE_TIMEOUT_SECONDS`. Timeout прекращает изолированный Chromium-процесс, оставляет задание повторяемым и не удаляет ранее сохранённые метрики. Выкладка 2026-10-21 16:22 UTC прошла с healthy Research/worker; первый короткий API snapshot не является замером ускорения. Post-change soak и парное измерение profile/PBP latency остаются обязательными.

Последний preflight срез после runtime soak сохранён в `docs/research/tennis_label_audit_2026-10-21_0623.json`, общий manifest — `docs/research/tennis_training_manifest_c51b3556c006.json`; сводка всех срезов и provenance в `docs/research/tennis_training_preflight_2026-10-21.md`. На 06:23 UTC рабочая БД содержит 2,299 подходящих одиночных событий, 2,132 матчевые метки и PBP-метки в 12–13 уникальных матчах: 233 point, 229 game и 23 set примера. Сохранено 79 версий PBP-документов для 20 внешних матчей и 20 связей; все обучающие PBP-исходы ретроспективны. Общий manifest содержит 1,840 датированных матчей, из них 1,472 development и 368 закрытый holdout. На общей временной линии игровых целей семь матчей: два в начальном train, по одному в каждом validation и один в holdout; сетовая цель дополнительно не имеет обоих классов во всех окнах. Матчевая цель проходит пороги, общий gate `blocked`. У 456 событий нет доказанного времени доступности результата, а feature-level PIT certification не подключена к dataset builder. Архивный `available_at` означает фактическое время повторного получения и не восстанавливает историческую доступность. Holdout quality не открывался, обучение независимой модели не запускалось.

При принятии завершённого официального результата `EventResultMatcher` записывает `available_at` в `fonbet_official_result`. Для того же результата сохраняется первое время наблюдения, новая официальная коррекция получает собственное время. Legacy исходы без доказуемого времени не датируются `scheduled_start_at` или `finished_at` и не входят в обучение.

Очередь поддерживает серверные фильтры по типу, статусу, режиму и поисковой строке, стабильную пагинацию и отдельное включение завершённых задач за последние сутки. Её сводка не зависит от фильтра страницы и показывает число подходящих событий, подготовленных профилей, заданий по статусам, требующих идентификации игроков, просроченных live PBP, активных сетевых слотов и последнее heartbeat executor. Список обновляется вместе с вкладкой scheduler; если запрос API не удался, интерфейс оставляет последнее успешное значение и помечает его устаревшим.

Счётчик просроченного live PBP включает только runnable `queued`/`retry` задания с подтверждённой связью источника и истёкшим `next_run_at`. `running`, `waiting_players`, `waiting_match` и `waiting_confirmation` не считаются просроченными только из-за старой даты предыдущей попытки.

Маршрутизация PBP проверяет версию альтернативного источника до поиска Flashscore. Для завершённого матча API-Tennis архив можно лениво связать с Fonbet через два уже подтверждённых canonical player ID, единственную canonical встречу в окне дат ±1 день, её API-Tennis source alias и точные provider ID первого/второго игрока. Перед сохранением очки приводятся к порядку сторон Fonbet; `available_at` связи ставится на фактическое время линковки, а исходная ретроспективная версия остаётся неизменной. Любая неоднозначность оставляет матч без связи. Связанная API-Tennis/MCP последовательность хотя бы с одним подтверждённым очком может удовлетворить запрос на уже имеющиеся данные даже при неполной ленте: ответ остаётся `partial`, а `quality_json.gaps`, неподтверждённые события и `complete=false` сохраняются. Это не даёт частичной записи статус полной PBP и не разрешает использовать её как полный последовательный матч. Для live альтернативная PBP должна быть не ретроспективной и полученной не более 90 секунд назад. Flashscore остаётся резервом, когда связанной пригодной записи альтернативы нет; его вызов не выполняется ради повторного получения уже сохранённых частичных ретроспективных очков.

Match Charting Project (MCP) связывается с завершённым Fonbet событием только через две подтверждённые canonical личности, единственную canonical встречу в окне дат ±1 день, совпадающую дату metadata, точные нормализованные полные имена обоих игроков и точное совпадение специфических токенов названия турнира после удаления общих слов (`Open`, `Championships`, названия туров и формата). Несколько source match ID или любое расхождение оставляют запись несопоставленной. Запрос MCP ограничен индексом по дате; создаётся новая retrospective версия с ориентацией сторон Fonbet, gaps и `complete=false`. MCP — выборочный архив: он не закрывает live PBP и не превращает partial tape в полную последовательность. Если для требуемого типа данных альтернативы нет, только тогда допускается соответствующий Flashscore fallback.

## Административные подтверждения внешних данных

Неоднозначные связи Flashscore с участником Fonbet или событием Fonbet сохраняются в общей таблице `manual_confirmation_requests`; типизированные факты подтверждения и отказа дополняются append-only аудитом `manual_confirmation_decisions`. Первая версия обрабатывает профиль игрока и внешний матч, схема допускает новые типы ручной проверки. Для каждого кандидата показывается отдельная заявка с доказательствами и парой действий «Да»/«Нет». Решение проверяет версию заявки и выполняется в одной транзакции с изменением append-only identity/match links и постановкой следующего durable job. Пока заявка имеет статус `pending`, её evidence и версия неизменны; связанное задание хранится в `waiting_confirmation` без lease и токена попытки. Планировщики подготовки, live-поиска, суточного обновления и архивного backfill пропускают эту сущность, поэтому ожидание не занимает сетевой слот. Подтверждение закрывает заявку и возобновляет зависимое задание; отказ закрывает только эту пару и возобновляет поиск, если для сущности не осталось других ожидающих решений.

Подтверждение профиля запускает обновление метрик. Отказ сохраняет только отклонённую пару Fonbet participant ↔ Flashscore player, исключает этот ID из следующих поисков и ставит новое задание профиля. Подтверждение матча фиксирует порядок сторон и ставит PBP; отказ сохраняет пару event ↔ source match и повторно ищет матч, не присоединяя отвергнутый кандидат к другому событию. При отсутствии альтернатив очередь показывает `NO_ALTERNATIVE_PROFILE_DATA` или `NO_ALTERNATIVE_MATCH_DATA`; профиль/PBP остаются без подтверждённых входов.

Административная карточка является сохраняемым снимком предложения. Если профильная строка `tennis_player_profiles` отсутствует к моменту решения, backend восстанавливает её из канонического Fonbet participant и сохранённых `candidate_id`/`profile_url` в заявке. Отсутствующая денормализованная строка не делает доступный в снимке Flashscore-кандидат недоступным; неполным считается только само сохранённое предложение без стабильного source ID или URL.

Ручная проверка нужна для составных или неразрешённых личностей. Помимо полного имени в том же порядке, автоматически подтверждается только имя из ровно двух простых слов «полная фамилия + инициал» против ровно двух слов Flashscore, где полная фамилия совпадает и первое имя кандидата начинается с того же символа; порядок двух слов может различаться. Дефисы, дополнительные части, несколько инициалов, близкие написания, несовпавшая первая буква, несколько безопасных кандидатов и конфликт с ранее подтверждённым ID остаются на ручную проверку. Старые pending-заявки проходят то же правило; автоматическое решение создаёт identity link и audit event, ставит обновление профиля и закрывает конкурирующие заявки. При ручном подтверждении candidate может нести `manual_evidence` с URL и кратким основанием; этот объект сохраняется в append-only identity link `evidence_json`, чтобы решение можно было воспроизвести.

Админская сессия выдаётся backend после сверки настроенных `ADMIN_USERNAME` и SHA-256 digest `ADMIN_PASSWORD_SHA256`; подписанный короткоживущий HttpOnly/SameSite cookie подписывается `ADMIN_SESSION_SECRET`. Если серверная конфигурация отсутствует, mutating confirmation endpoints закрыты. Research-only legacy resolve route требует `ADMIN_INTERNAL_TOKEN`. Frontend больше не содержит парольный digest. Решения не создают ставки и не меняют ledger.

### Независимый tennis PIT-аудит и повторный разбор PBP

`scripts/research/tennis_label_audit.py` формирует единый whole-match manifest и provenance каждой цели. Для каждого сохранённого примера он также проверяет timestamp источников закрытого odds-free контракта (`player_metrics`, обе стороны подачи, `event_state`, `event_format`, `event_surface`) относительно времени Fonbet-среза. Отсутствующий timestamp или время позже среза оставляет пример несертифицированным; `event_format` не разрешено default-ить. Текущий audit fail-closed: timestamp состояния известен, но метрики игроков, подача и покрытие не имеют достаточной point-in-time истории; такие признаки нельзя заменять сегодняшней версией профиля или ретроспективной статистикой.

Финальный training gate требует одновременного прохождения размеченных уникальных матчей и обоих классов в initial train, четырёх expanding validation и закрытом holdout; временного предшествования меток train прогнозам validation; PIT каждого входа; и доказанного времени доступности каждого результата. Любая неудача оставляет `blocked`. Независимый контракт `tennis_odds_free_v1` — ровно 30 спортивных полей без коэффициентов и производных рынка; это отдельная линия от существующего baseline `tennis_market_v4`. Fixture-only LR/GB и GRU в `services/neural/app/independent_tennis_models.py` принимают признаки явно, не подключены к рабочему загрузчику/реестру, применяют маски неизвестных целей, match-balanced weights, causal GRU до 64 состояний, фиксированный seed, CPU fallback и версионированное сохранение checkpoint. Наличие этого кода не означает обучения модели.

Срез после исправления неавторитетных пустых PBP-версий 2026-10-21 08:32 UTC: point/game/set имеют по 24 матча с метками и 759/452/52 размеченных примера; match — 2,162. Odds-free feature PIT 0/3,382. Единый manifest содержит 1,870 матчей (1,496 development / 374 закрытый holdout); метрики holdout не раскрывались. Пороговые игровые цели не выполнены, temporal precedence не подтверждён, feature PIT не сертифицирован; независимое обучение заблокировано. Интеграционная проверка `as_of` подтверждает историю `A → B → A`, неизменность старого чтения после поздней неавторитетной страницы и явного снятия связи; отдельный PostgreSQL test подтверждает fencing истёкшего refresh lease/token. Отдельный тест процесса перезапуска браузерного worker ещё не выполнен. После фикса backend, Research и flashscore-worker пересобраны; API реально отдал 164 PBP-события на контрольном связанном матче. Подробности и provenance находятся в `docs/research/tennis_training_preflight_2026-10-21.md` и связанных JSON/JSONL артефактах.

После 30-минутного soak 2026-10-21 08:42–09:12 UTC (60/60 queue API HTTP 200 и healthy worker samples, без cooldown, максимум два сетевых слота) свежий независимый audit содержит 408 PBP-документов по 41 внешнему матчу и 45 Fonbet-связей. Метки point/game/set есть только в 25 уникальных матчах на цель (793/468/54 тренировочных примера); match — 2,174. Observed PBP — 0; odds-free feature PIT — 0/3,489. Manifest `tennis_training_manifest_1a88d8469f69.json`: 1,882 матчей, 1,505 development и 377 закрытый holdout. Gate `blocked`: игровые цели существенно ниже минимума, метки train не предшествуют validation прогнозам и признаки не сертифицированы. В последнем soak sample был один кратковременный overdue PBP; контрольная API-проверка через три минуты показала ноль. Техническая сверка 20 PBP-архивов без score/server/TB mismatch и материалы сохранены в `docs/research/tennis_pbp_manual_review_2026-10-21.*`. Свежие детали, backlog очереди и неразрешённые проверки — в `docs/research/tennis_training_preflight_2026-10-21.md`.

После этого baseline-периода runtime выявил, что profile parser иногда вызывал `asyncio.run()` из потока с уже запущенным event loop. Добавлен `_run_browser_awaitable`, который переносит coroutine в отдельный event-loop thread для такого sync caller; regressions тестируют этот путь. Research + tennis point-history suite прошёл 116 тестов, обновлённые Research и Flashscore worker развернуты. Контейнеры были пересозданы, пока глобальный source limiter показывал 1/2 активных слота и очередь — один running job; новый executor восстановил dispatch и heartbeat, активные DB leases валидны, profile imports снова проходят. Новый 30-минутный soak после фикса ещё собирается; предыдущий soak и его audit являются baseline до данного исправления, а не финальной runtime-приёмкой.

Player profile refresh выполняется через отдельный `spawn` process, чтобы timeout или потеря lease завершали назначенный Chromium. Child process пишет page checkpoints только при текущих `participant_id`, fencing token, `running` status и неистёкшем lease; parent продлевает lease heartbeat и прекращает child при потере владельца. После rollout финального process-isolated пути сервисы поднялись из пересоздания во время активного Flashscore slot и возобновили dispatch. Research+tennis point-history suite: 116 tests passed. 30-минутный post-rollout soak записывается в `docs/research/flashscore_soak_2026-10-21_after-profile-child.jsonl`; начальный snapshot после рестарта временно показывал два overdue PBP, поэтому acceptance зависит от дальнейшей динамики очереди.

Завершившиеся player scraping и archive import children обязательно `join()`-ятся, чтобы не накапливать zombie process. После этого финальные образы снова пересобраны и пересозданы; API, Research и worker поднялись healthy. Финальный read-only soak `docs/research/flashscore_soak_2026-10-21_post-process-reaping.jsonl` завершён: 60/60 HTTP 200, worker healthy 60/60, cooldown отсутствовал, слоты ≤2. В 10 из 60 замеров был один overdue PBP, последний и отдельный итоговый queue snapshot показывали 0. После soak аудит `docs/research/tennis_label_audit_2026-10-21_final.json` (10:05:52 UTC) создал manifest на 1,902 матча, но gate остался закрыт: point/game/set — по 25 размеченных матчей, 0 observed PBP; match — 2,194; PIT — 0/3,509; 498 result timestamps неизвестны, 420 размеченных исходов исключены из manifest; временной порядок train labels и validation forecasts не проходит. Holdout quality не открывался. Кодовые тесты после сборки: research/PBP 65, fencing integration 1, odds-free model primitives 17 passed. Никакого обучения или SHADOW не выполнялось.

Парсер `flashscore-point-history-v4` сохраняет завершение стандартного тай-брейка отдельным `terminal_from_tiebreak_result` событием. Это событие даёт исход текущего tie-break/game и финальный счёт сета `[7,6]` либо `[6,7]`, но не считается дополнительным очком. Активная сторона подачи извлекается только из единственного узла `matchHistoryRow__servis`, помеченного `matchHistoryRow__highlight`; у Flashscore есть placeholder для обеих сторон, поэтому порядок DOM-узлов не является признаком подачи. Если уникального маркера нет, подающий остаётся неизвестным.

Версия v4 исправляет дефект v3, который выбирал последний placeholder и фактически записывал неверную сторону подачи. Сохранённые версии v3 неизменяемы; 2026-10-21 append-only replay добавил 122 версии v4 из 209 документов (87 соседних повторов/дубликатов подавлены, отсутствующих архивов и parse errors нет). Для последующих replay утилита подавляет только соседнее повторение одного content hash, сохраняя переход A→B→A отдельным событием. Прежнее чтение `as_of=2026-10-21T07:23:33.334131Z` для Fonbet event `5fd2d2ab-6230-4b26-9818-702d1d3674b6` осталось полностью идентичным после replay; новое чтение использует v4 и оставляет подачу неизвестной там, где нет уникального source marker.

Read-only source review 2026-10-21 сравнил архивы 30 связанных матчей: у 20 найдены point rows (177 геймов, 925 исходных состояний, 152 deuce/advantage-события), в источнике обнаружено 14 очков тай-брейка. Состояния очков, известные маркеры подачи и маркер победителя тай-брейка совпали с оригинальными DOM-узлами (0 расхождений). Из 177 проверенных геймов у 127 не было уникального server marker; это `unknown`, не догадка. В 10/30 архивов point rows отсутствовали или не распознались. Полные данные: `docs/research/tennis_pbp_source_review_2026-10-21_postv4.json`.

Повторная source parity проверка 08:18 UTC использует все извлечённые parser point states, включая `ambiguous`, чтобы source review измерял точность разбора DOM отдельно от пригодности label. В матче Tamm–Shepp один первый переход 0:0→30:0 остаётся ambiguous из-за пропуска промежуточного очкового состояния; он сравнивается с источником, но не подтверждается для обучения. Сводка 30 матчей: 19 с PBP, 169 геймов, 882 состояния, 144 deuce/advantage, 28 tie-break rows, ноль расхождений; подробности `docs/research/tennis_pbp_source_review_2026-10-21_0820.json`. Двенадцать матчей имеют явные пробелы/отсутствующую PBP-разметку, а ручная проверка оригиналов остаётся открытой.

Расширенный read-only срез 08:19 UTC охватил 36 уникальных связанных матчей; 25 содержали PBP, проверено 222 гейма и 1,169 состояний, 198 deuce/advantage и 39 tie-break rows. Score/server/tie-break mismatch — 0; 12 матчей имеют gaps или отсутствующую разметку. Артефакт: `docs/research/tennis_pbp_source_review_2026-10-21_0821.json`. Автоматическая проверка не закрывает требование ручного осмотра исходного HTML.

Очковый label audit выравнивает подтверждённый переход по уникальному счёту/позиции, даже если источник не сообщает подающего; если подающий известен, он должен совпасть со снимком. Повторившийся идентичный счёт остаётся неоднозначным и исключается. Для неизвестных значений сохраняется признак missing; это не основание подставлять сторону. Аудит 07:29 UTC после v4 находит 20 матчей/616 очковых примеров (301/315 классы), 20/365 геймовых, 20/42 сетовых и 2,148 матчевых. Все PBP-примеры retrospective. PIT остаётся `0/3,171`, 472 результата не имеют надёжного source timestamp, walk-forward и временной порядок не проходят; обучение запрещено. Полный JSON, provenance и общий manifest — `docs/research/tennis_label_audit_2026-10-21_postv4.json` и соседние артефакты.

Изменение parser version само по себе не меняет старые выводы. `scripts/research/reparse_tennis_point_documents.py` читает сохранённые исходные HTML из object storage и добавляет новую пару DB document/history-version с текущими `parsed_at`/`available_at`; исходный `retrieved_at`, старые версии и прежнее `as_of` остаются неизменными. Утилита по умолчанию dry-run; `--apply` явно включает append-only запись. `scripts/research/tennis_pbp_corpus_review.py` создаёт read-only structural consistency отчёт по последним подтверждённым связям и версиям. Такой отчёт не подменяет осмотр оригинальных HTML человеком.

Синхронный Flashscore PBP-fetcher переиспользует Chromium в границах одного worker-потока через `ThreadLocalChromium`; каждый матч получает новый browser context, который закрывается после задания. Browser process перезапускается после 50 заданий, 15 минут или необработанной ошибки навигации. Это убирает повторный запуск Chromium между PBP-заданиями, сохраняя изоляцию cookies/storage. Настройки `FLASHSCORE_BROWSER_MAX_JOBS` и `FLASHSCORE_BROWSER_MAX_AGE_SECONDS` задаются отдельно. Частоту сетевых операций по-прежнему обеспечивает глобальный source regulator; production paired benchmark числа запусков, времени и памяти остаётся отдельной проверкой.

Когда для матча уже подтверждён стабильный Flashscore ID, PBP-сбор начинает с `/summary/point-by-point/`, пропуская загрузку summary page. При 404 или отсутствующих сетовых вкладках используется прежний summary-first discovery; архивирование, парсер и правила качества не меняются. Direct raw HTTP GET не заменяет браузер: проверенный ответ не содержал PBP DOM. Read-only пилот на `WAlDxZFD` собрал те же два сета за три навигации direct-index против четырёх summary-first; задержка сети менялась от 13.5 до 36.4 секунд на тех же данных, поэтому это измерение количества запросов, а не устойчивого speedup. Подробности: `docs/research/flashscore_pbp_route_benchmark_2026-10-21.json`, `docs/research/tennis_point_parser_benchmark_2026-10-21.json`; полный throughput benchmark и process-launch comparison остаются открыты.

The dedicated executor writes its process liveness heartbeat from a daemon thread rather than the asyncio dispatch loop. Database locks or long Chromium coordination can delay the dispatcher without falsely marking an otherwise working process unhealthy. Durable job ownership, fencing, and result writes remain controlled by their existing leases; heartbeat does not extend job leases. A regression test verifies the heartbeat thread writes independently. After redeploy on 2026-10-21 10:30 UTC, the queue API reported `healthy=true`, a fresh heartbeat, and the worker resumed PBP dispatch with two running jobs; this smoke check is not a substitute for a long soak or restart/fencing verification.

Профильная очередь планируется по текущей ценности события: сначала участники live-матчей с Fonbet-наблюдением не старше 90 секунд, затем участники prematch-матчей в окне 0–6 часов, после них — исторический backlog. В срезе 14:08 UTC обнаружено, что старая сортировка только по `next_run_at` отправляла первые слоты на задания участников уже неактуальных событий возрастом более двух часов; 17 первых записей не относились к текущему окну. Диспетчер теперь сортирует по классу актуальности и, когда старые активные попытки занимают все слоты, отзывает их fencing token и lease; дочерний скрапер видит потерю владения и завершается, а его результат отклоняется. Архивные задания сохраняются и продолжают работу после актуальных событий. Приоритет и выборка preemption покрыты SQL-регрессиями; throughput после выкладки проверяется отдельно.

Preflight после этой правки (2026-10-21 14:17 UTC) построил общий manifest на 2,015 матчах, но он не открывает допуск: P/G/S имеют по 31 размеченному матчу (22 на общей хронологии; train 9, validation 3/1/2/1, holdout 6), а матчевые метки нарушают train-label-before-validation порядок во всех fold. В live-сборе и в обучающем архиве наблюдавшихся PBP по-прежнему 0; исторические последовательности ретроспективны. Полные counts и ограничения записаны в `docs/research/tennis_training_preflight_2026-10-21_queue_priority.md`. Рабочее обучение и SHADOW остаются закрыты.

Источник времени результата отдельно проверен в коде: `CanonicalMatchResult.available_at` optional, а `EventResultMatcher` заполняет его текущим `utc_now()`, если источник не передал значение. Для старых Fonbet-результатов это время текущего получения, не историческая публикация. Оно сохраняется без backdating; более ранний cutoff допускается только при доказательстве из архивного первичного документа. Текущая odds-free схема audit/inference — `tennis_odds_free_v1`; отдельного `v2` writer в коде не найден.

The tennis training audit may use a current, confirmed Flashscore match link and the archived `tour_level`/gender to improve retrospective ATP/WTA/Challenger/ITF reporting where Fonbet tournament metadata is insufficient. Mixed `atp_wta` and female Challenger levels are normalized using the archived match gender. The report records which source supplied each category. These retrospective labels are descriptive audit metadata only: they are excluded from the odds-free feature vector, PIT certification, and the chronological input manifest.

The 2026-10-21 post-heartbeat 30-minute soak completed with 60/60 successful queue API samples and a healthy executor in every sample, while respecting the two-slot source cap. Thirteen samples briefly showed overdue PBP and the final queue returned zero; this is evidence of recovery, not a zero-lag guarantee. The regenerated audit classifies confirmed archived tour metadata only for retrospective reporting (never model inputs) and still blocks training: point/game/set are far below admission counts, train labels were first observed after some validation forecasts, and no feature set has complete point-in-time provenance. See `docs/research/tennis_training_preflight_2026-10-21.md` for counts and artifacts.

For confirmed live links found before a profile-history row exists, PBP collection now reuses the durable link's Flashscore URL after validating its host, match path, and both confirmed player IDs, then reconstructs a canonical summary URL and side order. If direct point-by-point navigation times out or returns 404, collection retries the confirmed summary URL and continues set-tab discovery. This repaired a real `unmatched` case for Fonbet `69148307` and archived the source page, but that page contained no point history; it remains in retry with `point_history_unavailable`. A confirmed URL and successful HTTP response do not certify that Flashscore has published PBP data.


#### Проверка сценарного движка и повторный допуск — 2026-10-21

После устранения обрезания ветвей при неизвестном подающем создана и выкачена новая сборка `neural`. SHA-256 исходного `tennis_forecast.py` совпадает с файлом в контейнере, healthcheck healthy. Odds-free forecast и fixture-only LR/GB/GRU прошли 21 тест. Свежий audit `docs/research/tennis_label_audit_2026-10-21_after_scenario_fix.json` (12:01 UTC) построил manifest `tennis_training_manifest_after_scenario_fix.json`: 1,961 матч, 1,568 development / 393 закрытый holdout. P/G/S имеют по 26 размеченных матчей, но только 19 на общей временной линии; train 9, validation 3/4/0/3, holdout 0. Match содержит 2,253 метки, но временной порядок train→validation не проходит ни в одном fold. Feature PIT 0/3,649; 484 result timestamps неизвестны, 420 меток исключены. Качество holdout не открывалось, gate остаётся `blocked`, рабочее обучение и SHADOW не выполнялись.


Официальные результаты и их исправления сохраняются в `Event.metadata_json.fonbet_official_result_observations` как последовательность доступных Neurobet версий. Повтор неизменённого результата не добавляет запись; correction и возврат `A → B → A` дают три версии со своими `available_at`. Исторические события без достоверного времени этой логикой не backfill-ятся. Это сохраняет временную историю новых результатов, но не восстанавливает отсутствующие старые наблюдения; аудит продолжает исключать неизвестные времена.


`TennisPipeline` пишет live-снимки как `status=live`; официальный result matcher отдельно переводит `Event` в finished. Поэтому старые расписания и `finished_at` не используются как время появления результата. Для последующих наблюдений matcher сохраняет явную version history; старые строки без первичного доказательства остаются исключёнными из PIT admission.


Live PBP discovery может вернуть `matched`, `ambiguous` или отсутствие связи. Потребитель обязан проверять tagged union до чтения match ID. Для `ambiguous` он сохраняет все кандидаты и подтверждения, затем паркует PBP job в `waiting_confirmation`; такой job не должен занимать browser/source slot или повторять поиск до решения. Ошибка формы ответа не считается сетевым retry.

Выкладка 2026-10-21 добавила проверку tagged-union результата live discovery, сохранение кандидатных Fonbet↔Flashscore связей и парковку PBP задания при неоднозначности. URL каждого кандидата валидируется через allowlist Flashscore, а query `mid` должен совпадать с идентификатором источника. Unit/integration suite и runtime health проверены; полное поведение на реальном неоднозначном live-матче, отсутствие lease во время ожидания и пробуждение PBP после решения остаются отдельным acceptance gate.

Для ускорения локального PBP-разбора Research устанавливает `lxml` и использует C-backed HTML tree; встроенный `HTMLParser` остаётся fail-safe fallback для других потребителей общего tennis package. Версия парсера — `flashscore-point-history-v5`; on-disk raw HTML и формат событий не меняются. На 30 документах v5 дал 3.55× parse throughput (рост на 254.6%) при точном совпадении 240/240 event signatures; fallback совпадает по результатам на parser fixtures, но не получает ускорения lxml. Это не оценивает сетевую задержку получения страницы.

Admission report рабочей БД от 2026-10-21 12:49 UTC: [`tennis_label_audit_2026-10-21_post-lxml.json`](docs/research/tennis_label_audit_2026-10-21_post-lxml.json), общий manifest — `tennis_training_manifest_da9f2222643d.json`. На timeline есть 28 матчей с метками point/game/set и 1,986 с матчевой меткой; P/G/S распределены по окнам 9 train, 3/0/3/1 validation и 5 holdout, матч — 952 train, 159 в каждом validation и 398 holdout. Holdout quality не открывались. Время доступности архивных результатов позже части исторических validation forecasts, а feature PIT сертифицировано для 0/3,754 примеров; admission остаётся `blocked`, обучение запрещено до новых доказательств и повторного допуска.

#### Уточнение PIT-источников и контрактных priors — 2026-10-21

Прогнозный `tennis_odds_free_v1` читает поверхность только при наличии `metadata_json.surface_available_at <= calculation cutoff`; простое наличие поля `surface` в текущих метаданных не является историческим доказательством. При отсутствии времени или при будущем timestamp используется `unknown`. Идентичный упорядоченный feature vector теперь входит в fingerprint forecast, поэтому изменение спортивного входа не теряется как повтор неизменного счёта.

Label audit проверяет те же источники, что и inference: metric snapshots с их `available_at` и действующей на срезе подтверждённой Flashscore-идентичностью; serve в метриках либо `ExtTennisServeLog` по точному нормализованному полному имени и окну 365 дней; сохранённый Fonbet state; surface с её отдельным временем доступности. Когда источник не был доступен, audit допускает только явные значения самого контракта (player prior + missing flag, serve prior `0.62` + sample weight `0`, surface `unknown`) и считает их отдельно как `contract_defaulted`, а не как наблюдённое покрытие. Будущий/поздний источник нельзя подставить вместо prior.

Последний срез `docs/research/tennis_label_audit_2026-10-21_feature_provenance.json` от 14:05 UTC проверил 3,977 примеров: PIT-проверка входов пройдена для всех только потому, что каждый пропущенный источник явно прошёл через контрактный default; полностью наблюдавшиеся player metrics есть у 63 примеров. У serve и surface нет безопасно сопоставленных наблюдений. `source_available_at` остаётся null для default; audit отдельно пишет `contract_defaulted_sources`, не приписывая prior выдуманное время источника. Это сертифицирует причинность fallback, но не качество и не достаточность спортивных данных. Исторический v1 исключает Glicko и H2H; они не должны молча добавляться в тот же контракт.

Тот же отчёт оставляет admission `blocked`: P/G/S имеют по 31 уникальному размеченному матчу (1,009 point, 596 game, 67 set examples), все метки retrospective, observed PBP — 0; общая timeline даёт 9 initial-train, validation 3/1/2/1 и holdout 6 матчей. Для match есть 2,305 меток; общая manifest timeline — 2,013 матчей (966 train, 161 в каждом validation, 403 holdout), но все validation-folds нарушают temporal precedence: часть train результатов стала известна только 2026-10-21 после прогнозов 12–14 октября. Из 2,499 допустимых событий 484 результата без доказанного времени доступности; 420 подтверждённых исходов исключены из manifest. Holdout quality не открывалось. Обучение LR/GB/GRU и SHADOW остаются закрыты.

Повторный рабочий admission audit после live PBP-проверки сохранён в `docs/research/tennis_label_audit_2026-10-21_after_live_pbp_check.json` (2026-10-21 13:20 UTC), с единым manifest `tennis_training_manifest_89fd0bc624ef.json` и examples provenance `tennis_training_examples_c94c03672579.jsonl`. В текущем срезе 29 уникальных P/G/S-матчей и 2,286 матчевых меток; в общем хронологическом manifest для игровых целей остаются 22 матча: initial train 9, validation 3/0/3/1, holdout 6. Для match это 957 train, 160/159/159/160 validation и 399 holdout. Все четыре временных validation-folds провалены, поскольку часть меток стала известна позже прогнозных срезов. Из 3,800 проверенных odds-free примеров ни один не имеет полного PIT-доказательства входов; holdout quality не открывались. У обоих проверенных live Flashscore матчей (`d0zFZ3Fj`, `dI1TK15L`) связи и URL валидны, но сохранённые HTML содержат Summary/Odds/H2H/Draw без PBP/set links; подтверждённая связь сама по себе не означает наличие очковой истории. Обучение остаётся закрытым, пороги не меняются.

Если у полученной страницы нет source-provided PBP/set tabs, Research архивирует именно summary HTML с `fetch_status=point_history_tab_missing`, `set=null` и `collection_status=PBP_TAB_NOT_PUBLISHED`; сборщик не синтезирует сет 1 и не отправляет лишний запрос на несуществующую вкладку. Для других неполных результатов `TennisPointRefreshJob.last_error` сохраняет детальную причину (`result.reason`), а не теряет её за общим `partial`. Это состояние не считается пустым исправлением и не удаляет предшествующую авторитетную последовательность.

Происхождение PBP-документа определяется ближайшим `EventStateSnapshot` с `observed_at <= retrieved_at`: только свежий (не старше 90 секунд) snapshot со статусом `live`, при отсутствии завершения матча на момент получения, позволяет поставить `retrospective=false`. Время `available_at` и каждого события не переносится назад к предполагаемому моменту розыгрыша; точная очковая позиция всё равно должна однозначно выравниваться с сохранённым Fonbet-срезом. Все прочие документы остаются retrospective.

После выкладки этой логики повторный аудит 2026-10-21 13:33 UTC сохранён в `docs/research/tennis_label_audit_2026-10-21_after_live_provenance_fix.json`, manifest `tennis_training_manifest_015d7f19e00a.json`. В срезе 29 P/G/S матчей (train 9, validation 3/0/3/1, holdout 6), матч — 2,289 (train 958, validation 160/160/159/160, holdout 400). Все временные validation-folds провалены; PIT — 0/3,848, observed PBP — 0; holdout quality закрыто. Новый provenance-контракт ещё не получил реальной live PBP последовательности и пока подтверждён unit-тестами, не фактическим production-документом.

#### Глобальный предел Chromium и async profile fetch — 2026-10-21

Лимит в два браузера реализован общими kernel `flock` слотами в Docker volume, смонтированном одновременно в Research и `flashscore-worker`. Слоты используются sync PBP browser pool и async Playwright profile pagination; при завершении процесса ядро освобождает lock. Обнаруженный в runtime async profile launcher, который обходил sync pool, переведён на `ThreadLocalChromium.browser_slot()`. Регрессии блокировки: async и sync pool конкурируют за общий лимит; прежние 58 Research/Flashscore тестов прошли до rollout. После сборки нового image Research и worker используют одинаковый digest. Короткая runtime-проверка видела два живых browser roots в worker, ноль в Research; async acquisition в Research завершился ожидаемым `FLASHSCORE_BROWSER_SLOT_TIMEOUT`. Первый worker memory sample был около 930 MiB. Эти снимки подтверждают lock-путь, но стабильность под длительной ротацией ещё проверяется 30-минутным soak в `docs/research/flashscore_soak_2026-10-21_async-profile-slot.jsonl` и `docs/research/flashscore_resources_2026-10-21_async-profile-slot.jsonl`.

Для ускорения следующих Research builds Docker context исключает локальные архивы (`OnlineData`, `models`, `backups`), research отчёты и frontend; Dockerfile их не копирует. Это снижает передачу контекста с сотен MiB до нескольких MiB и не влияет на данные, монтируемые runtime.

#### Итог soak и ограничение повторного admission audit — 2026-10-21

После добавления общего async/sync browser-slot lock завершён 30-минутный read-only soak (15:31:54–16:01:54 UTC). Все 60 запросов очереди ответили HTTP 200; latency p50 0.591 s, p95 1.461 s, максимум 5.243 s. Heartbeat Flashscore worker был healthy во всех 60 срезах, cooldown не включался, суммарное число Chromium root-процессов не превышало 2. Максимальные Docker memory readings: worker 929.8 MiB / 2 GiB, Research 192.7 MiB / 1.5 GiB. Из 55 измерений ресурсов одно завершилось `docker stats` timeout; API и worker в это время продолжили работу. `overdue_pbp` временами достигал 2 из-за ограниченной конкурентности PBP и оставался видимым в сохраняемой очереди; потерянных задач не выявлено. Сырые измерения находятся в `docs/research/flashscore_soak_2026-10-21_async-profile-slot.jsonl` и `docs/research/flashscore_resources_2026-10-21_async-profile-slot.jsonl`.

Последний полностью завершённый label audit — 2026-10-21 14:17 UTC (`docs/research/tennis_label_audit_2026-10-21_queue_priority.json`). Он нашёл 31 уникальный матч с P/G/S-метками: 9 матчей в первом train, 3/1/2/1 в четырёх validation-окнах и 6 в holdout; все эти PBP-метки retrospective, observed PBP — 0. Match-цель имела 2,307 меток, но temporal precedence не прошёл ни один validation fold: доступность части train результатов зафиксирована 21 октября после forecast-срезов 12–14 октября. Матчевые coverage минимумы пройдены, качество holdout не открывалось. Feature contract `tennis_odds_free_v1` прошёл causal audit для 3,979 примеров через явные contract defaults, но полностью наблюдавшиеся metric snapshots были только у малой доли входов; defaults не подтверждают полноту или качество признаков.

Повторный полный audit был запущен после soak, но остановлен до завершения, когда PostgreSQL достиг примерно 1.999 GiB из лимита 2 GiB. Сервис оставался healthy; частичный пустой вывод не является отчётом. Безопасная census-проверка на 16:06 UTC показала 635 PBP documents/versions, 59 source match IDs, 67 distinct confirmed Fonbet event links и 3,152 numeric Fonbet tennis events. Эти агрегаты не равны пересчитанным обучающим меткам и не заменяют новую версию manifest. См. `docs/research/tennis_training_preflight_2026-10-21_async-profile-slot.md`. Обучение LR/GB/GRU остаётся закрыто до полного аудита с минимальными метками по каждой цели и доказанной временной доступностью.

#### Исправление ошибочного ручного решения — 2026-10-21

Запросы админских подтверждений можно исправить после решения, пока это последнее terminal-решение по сущности и нет нового ожидающего предложения. В API передаётся противоположное решение с текущей версией; исходная заявка сохраняется, а `ManualConfirmationDecision` append-only журналируется с полем `corrected_previous_status`. Подтверждённая player identity при исправлении на reject получает новую temporal link-версию `rejected`, удаляется из текущего `source_identities` и ставится повторный поиск. Если по ошибочной identity уже импортировались результаты, система добавляет `valid=false` версии этих фактов с причиной `admin_rejected_profile_identity` и новую метрику-снимок, исключающую отклонённого профиля; прежние факты, снимки и ссылки не переписываются, поэтому фиксированный `as_of` остаётся воспроизводимым. Исправление reject на approve создаёт новую `confirmed` link-версию и восстанавливает только факты, инвалидированные этим исправлением, после чего ставится обновление профиля. UI показывает «Отменить подтверждение» / «Отменить отказ» только для последнего исправляемого решения. Superseded, устаревшие решения и заявки с новым pending предложением защищены `409`.

В 16:13 UTC вручную исправлена ошибочная связь «Иванович И» ↔ Flashscore `Ivanovic Gala` (`xAN9eFGN`, request `0984f81c-2c24-4df6-8024-9ebd9f5e4816`): approved заменён на rejected, профиль поставлен на повторный поиск, этот ID добавлен в rejection list. Предыдущая отдельная связь того же Flashscore ID с «Иванович Г» сохранена. API/DB подтверждают новое состояние; журнал содержит оба решения с версиями 1 и 2.

#### Безопасный потоковый admission audit — 2026-10-21 16:17 UTC

Полный PIT label audit переведён на потоковое чтение больших наборов PBP-версий и лёгкие отдельные счётчики документов, чтобы не загружать весь архив в ORM-списки при лимите PostgreSQL 2 GiB. Отчёт `docs/research/tennis_label_audit_2026-10-21_streaming.json` построил общий manifest `tennis_training_manifest_2026-10-21_streaming_retry.json` (2,060 целых матчей; 1,648 development; 412 закрытый holdout; digest `aa4483be6a99ab4ec8755fbbca2987838f3eb609b61fc845e67971cd6910857f`). Gate остаётся `blocked`: point/game/set — по 31 уникальному матчу (train 9, validation 3/1/2/1, holdout 6), все игровые последовательности retrospective; match — 2,352 метки и количественные минимумы проходят, но train-label availability позже validation forecasts во всех четырёх folds. Odds-free PIT проверен на 4,024 примерах с явными defaults; реальные metric snapshots есть у 69, serve/surface наблюдений нет. Holdout quality не вычислялось. Подробные counts, причины и дальнейшие блокеры: `docs/research/tennis_training_preflight_2026-10-21_streaming.md`.

#### Доказательство более раннего времени результата — 2026-10-21

Для legacy-события более раннее время знания результата допустимо только если сохранённый `EventStateSnapshot` уже содержит полный numeric match score, и все упорядоченные числовые токены точно совпадают с позднее проверенным official final score. Используется `observed_at` этого конкретного Fonbet-снимка; `scheduled_start_at` и изменяемый `Event.finished_at` не подставляются и метаданные результата не переписываются. Эти исходные версии сохраняются в audit provenance. Начальная проверка 20 матчей нашла точное совпадение у 19; в этих 19 наблюдение предшествовало сегодняшнему времени дозаписи metadata. До завершения полного пересчёта admission manifest остаётся прежним и обучение не допускается. Поиск точных счетов в audit выполняется отдельным `event_id` lookup с точным regex-фильтром и `LIMIT 1`, используя индекс события/времени; широкие `OR`-пачки по hypertable упирались в timeout. Полный результат после смены метода пока не получен.

#### Транслитерация и автоматическое подтверждение Flashscore — 2026-10-21

Автоподтверждение сокращённого имени разрешено только при точном совпадении фамилии после нормализации распространённых вариантов транслитерации и совпадении первой буквы полного имени с инициалом; составные и дефисные имена остаются ручными. Для Flashscore учитываются варианты `ж↔zh/j`, `ш↔sh/s`, `ц↔ts/c`, `ч↔ch/c/tch`, `х↔kh/h`, а также распространённые варианты `я/ю/е`. Источники и исходные написания сохраняются без переписывания. На live-странице повторные ссылки с одним `mid` сворачиваются в один матч-кандидат; связь матча проверяется по двум отдельным URL-slug профилей с точным ID, а не по произвольному вхождению подстроки. Единственная пара подтверждённых профилей автоматически связывается с одним найденным live-матчем; если для той же пары остаётся несколько разных `mid`, они требуют ручного выбора.

Свежий 30-минутный runtime soak после slug matching и heartbeat healthcheck завершён 18:00–18:31 UTC: 59 запросов, 57 HTTP 200 и 2 таймаута по 10 секунд; среди успешных ответов latency p50 0.606 s, p95 2.071 s, максимум 9.562 s. Worker heartbeat был healthy во всех 57 успешных срезах, cooldown не включался, `overdue_pbp` оставался 0. Сводка eligible events колебалась от 0 до 25; зафиксированные rolling counts — 12–16 документов и 12 подтверждённых связей. Отдельный 11-минутный срез ресурсов не зафиксировал ошибок: максимум worker 510.7 MiB / 2 GiB, Research 201.4 MiB / 1.5 GiB и два Chromium root-процесса. Два timeout означают, что безошибочный API soak и восстановление после искусственно воспроизведённого I/O stall не подтверждены; исходные данные сохранены в `docs/research/flashscore_soak_2026-10-21_post-stale-health.jsonl` и `docs/research/flashscore_resources_2026-10-21_post-stale-health-labels.jsonl`.

По результату проверен и ускорен backend queue API: job-запросы теперь ограничены текущими eligible events плюс завершениями за последние 24 часа, выборка player jobs ограничена участниками актуальных матчей, а история связей использует только последнюю доступную версию каждого source match. Backend пересобран и healthy. Десять последовательных запросов с `limit=50` дали HTTP 200, p50 0.057 s, максимум 0.349 s; worker healthy и `overdue_pbp=0` во всех ответах. API regression на bounded projection прошёл (1 passed). Это smoke после изменения, не заменяет 30-минутный soak.

Для устаревших заявок связи матча добавлена автоматическая reconciliation-проверка: она закрывает заявку только если у события остался один pending кандидат, у обеих сторон есть однозначные подтверждённые профили Flashscore, `mid` совпадает и ID профилей находятся в двух отдельных match slug. Другой pending кандидат, конфликт уже подтверждённой связи, отказ пары или неполные IDs оставляют ручное подтверждение. Системное решение append-only журналируется, версия заявки повышается, PBP job возобновляется. Recovery запустили на реальном сохранённом наборе: две заявки (Адкар—Шкутова и Ла Серна—Торрес) были единственными кандидатами и прошли точную проверку; обе стали `approved` с `system:auto_exact_confirmed_player_ids`, обе матчевые связи получили `matched`, PBP jobs — `queued`. Point-history API для обоих событий отвечает 200, пока `total=0`; фактическая загрузка документов ещё ожидается. Regression helper: `test_confirmation_recovery.py` — 5 passed.

В `tennis_flashscore._name_word_groups` сохранена кириллическая `й` при Unicode NFKD-folding: буква временно защищается от разложения в `и + combining breve`, затем сравнивается с распространёнными написаниями `i/y/j`. Это устраняет ложное расхождение фамилий вида `Чайковская` ↔ `Caykovskaya` и не расширяет замену `i` на `y` для всего имени. Для `ч/ц/ш/ж` продолжают применяться варианты `ch/c`, `ts/c`, `sh/s`, `zh/j`; автоподтверждение требует полного совпадения фамилии по варианту транслитерации и первой буквы имени, многословные/дефисные фамилии остаются ручными. Regression tests покрывают варианты фамилий и инициалов и отрицательный похожий вариант; это проверка правила, не подтверждение конкретной личности без условий matcher.
#### Полный admission audit с пакетным поиском времени результата — 2026-10-22

После завершения event `69173294` полный read-only аудит был повторён с ограниченными пакетами exact-score lookup. Артефакты: `docs/research/tennis_label_audit_2026-10-22_batched.json` (SHA-256 `a3574ed94149379d1a7c2f198385f58e4d1f1c92afe01d3d1a88a7759deb6d16`), manifest `tennis_training_manifest_77fcc1b3a797.json` (2,400 whole matches, 1,920 development / 480 sealed holdout) и provenance `tennis_training_examples_6af68a476573.jsonl` (4,284 rows). Для 143 событий с неизвестным временем результата метка исключена; включённые времена получены из точного ранее наблюдавшегося финального счёта (2,293) или официальной result metadata (107). Расписание и изменяемый `finished_at` не подставлялись.

Admission остаётся `blocked`: point/game/set имеют по 35 размеченных матчей и не проходят фиксированные минимумы; у match количественные окна достаточны, но train-label availability позже validation forecast во всех четырёх folds. Feature PIT сертифицирован для 4,284 примеров только по контрактной семантике explicit defaults/unknown; все 4,284 имеют contract defaults, полностью source-observed примеров 0. Это подтверждает причинность разрешённого fallback, а не полноту входных данных. Holdout quality metrics не открывались, обучение и SHADOW не запускались. Подробности и контрольные суммы находятся в `docs/research/tennis_training_preflight_2026-10-22_batched.md`.
#### Target-specific causal purge в admission manifest — 2026-10-22

Admission manifest v2 сохраняет неизменные общие whole-match expanding folds и для каждой target/fold пары фиксирует фактические `target_train_event_ids`. Матч входит в train только если последняя доступность его target label не позже самого раннего validation forecast этой target. Поздние и недатированные labels исключаются из обучения; при неизвестном validation cutoff train membership пуст. Это purge внутри прежних fold boundaries, а не сдвиг окон и не снижение порогов. Аудит считает minima по фактическому causal train membership и отдельно показывает полные target-labelled candidate counts, причины purge и temporal precedence. Holdout membership остаётся последними 20% целых матчей; quality metrics не вычисляются при admission. Текущий derived check: `docs/research/tennis_training_preflight_2026-10-22_purged-validation.md`.

Manifest v2 построен из target label provenance; `dataset_digest` фиксирует общий порядок событий/результатов, а SHA-256 файла фиксирует также target-specific train masks. Первичный полный source/data audit от 01:57:42 UTC остаётся источником категорий и примеров; последующий purge recheck не выполнял DB rescan и не менял example provenance.

#### TML serve counts в versioned player facts — 2026-10-24

Canonical история TennisMyLife может содержать числа `w_svpt/l_svpt`, `w_1stWon/l_1stWon` и `w_2ndWon/l_2ndWon`; API-Tennis хранит для `service points won` явные `stat_won/stat_total` и ID игрока. При формировании истории подтверждённого игрока Research находит исходную строку через сохранённые `source` IDs. Показатель переносится в `TennisPlayerResultFact` только когда проверены имена обеих сторон, сторона провайдера и целые полные значения (`won <= serve_points`). Проценты и неполные поля не используются для восстановления объёмов.

`serve_points` равен явному `svpt` для TML или `stat_total` API-Tennis; `serve_points_won` равен сумме первых и вторых выигранных подач TML либо `stat_won` API-Tennis. Для каждой исходной строки сохраняются provider, match ID и время наблюдения. Если ранее сохранённый результат позже обогащён статистикой, добавляется новая версия факта с временем обнаружения обогащения; прежний `as_of` продолжает видеть только старую версию. Исторические сезонные CSV имеют retrospective происхождение и не становятся live-наблюдениями. В БД проверено 12,115 строк TML с явными счётчиками стороны победителя; rollback-only smoke на Бублике А материализовал 443 результата и 49 фактов подачи. Runtime-проверка сохранённых профилей позднее подтвердила агрегаты подачи в 18 профилях на 452 фактах `canonical_archive` с явными числителем и знаменателем; coverage остаётся частичной. Новые проверки подтвердили, что результат без статистики остаётся пригодной историей с явным неизвестным объёмом, и что позднее обогащение через canonical materializer сохраняет обе версии и границу `as_of` (PostgreSQL rollback-only test). Пригодность API-Tennis match-level показателей после массового canonical linking остаётся непроверенной из-за неполной выгрузки.

#### TennisMyLife исторические сезоны — 2026-10-24

External Tennis Sources Worker загружает годовые ATP, WTA и Challenger CSV от текущего завершённого сезона назад, сохраняя cursor в `external_tennis_source_state` под `source=tennis_my_life, state_key=historical_archive`. Отдельный snapshot каждого года и тура содержит URL, raw object key, SHA-256, parser version, HTTP status и нормализованное число матчей. Успешный год и подтверждённый 404 передвигают cursor; timeout, 429 или ошибка нормализации оставляют его на том же partition и записывают retry state. Между запросами выдерживается минимум две секунды. Повторные source player/match keys в batch CSV схлопываются до INSERT; последняя запись провайдера для ключа имеет приоритет, наблюдения дедуплицируются до одной строки на match ID в рамках одного fetched-at timestamp.

Начальные границы обхода ATP 1967, WTA 1990 и Challenger 1978 выбраны по доступным HTTP-пробам каталога, но не утверждают непрерывность каждого файла. Исторические CSV — retrospective: `available_at` равен фактическому получению файла, а не дате турнира. Год считается подтверждённым только после сохранённого raw, успешной нормализации и checkpoint; единичный HTTP 200 не подтверждает полноту сезона.

Upcoming каталог Live Tennis API имеет приоритет перед объёмным архивным импортом и отдельную долю общего лимита 80 вызовов/сутки: 24 для каталога, 40 для профилей (поиск и detail суммарно) и 16 для подтверждённых рейтингов. Лимит 24 вызова/минуту остаётся общим. При исчерпании доли или общего лимита worker прекращает соответствующий запрос; квоты не сбрасываются вручную. Каталог и профиль становятся PIT-доказательствами только с реального времени получения и подтверждённой identity.

Начальный production checkpoint после исправления batch uniqueness (2026-10-24 07:23 UTC): для 2025 года импортированы ATP 2,717, WTA 2,622 и Challenger 6,399 строк; cursor `5/143` продолжает обход с 2024 Challenger. Наличие season rows само по себе не создаёт player coverage: canonical identity, projection, result facts и свежесть capability остаются отдельными условиями маршрутизации.

В следующем контрольном срезе 2026-10-24 07:24 UTC источник показывал `running`, cursor `7/143`, следующая секция `2023_wta`. Внутреннее поле `last_error` ещё содержало ошибку более ранней попытки, хотя последующие partition прошли успешно; API прогресса отдаёт статус/cursor, но не использует эту старую ошибку как состояние текущего файла.

Офлайн replay сохранённых API-Tennis observations выполняется последовательно двумя независимыми cursor jobs, без provider HTTP и без увеличения квоты: максимум пять 100-строчных транзакций на cursor за тик (`API_TENNIS_OFFLINE_BATCHES_PER_TICK`, hard cap 5). Каждый batch атомарно сохраняет данные и checkpoint; завершённый cursor больше не сканируется. После повышения лимита runtime 2026-10-24 13:40 UTC показал PBP cursor v2 на 45,700 строках / 38,334 документах и canonical cursor v2 на 40,200 строках (7,507 projected, 12,476 merged, 3,247 ambiguous, 2,261 unlinked). Source worker потреблял 105.5 MiB из 512 MiB и оставался healthy. Неоднозначные/unlinked записи не подтверждаются автоматически; все API-Tennis PBP документы сохраняют `partial` и `retrospective`.

Production reconciliation API-Tennis serve-statistics 2026-10-24: пять профилей с независимой partial coverage содержат 149 уникальных per-player матчевых фактов (36, 25, 50, 24 и 14). Каждый факт ссылается на существующий raw API-Tennis match ID. Агрегаты текущих метрик `serve.points`, `serve.points_won` и `serve.unknown_volume_matches` для всех пяти профилей в точности совпадают с суммами актуальных fact versions; выборка фактов ограничена `available_at <= now()` и выбирает последнюю версию на матч. Это подтверждает фактическое использование API-Tennis подачи в production-метриках, но не полную карьеру и не покрытие фиксированной 20-матчевой когорты. Результаты остаются retrospective, а PBP источника — partial.


## Локальное восстановление доступа Flashscore

По запросу пользователя от 2026-10-25 включён бесплатный локальный транспорт FlareSolverr: `FLASHSCORE_RECOVERY_ENABLED=true`. Сервис запускается обычным Compose, Research и Flashscore worker зависят от его healthcheck. Порт не публикуется; образ закреплён: `ghcr.io/flaresolverr/flaresolverr@sha256:c80ae007ce2ccdcd217a12426e4f039ef763ff90738c808d38810c3e59323767`. Платных solver API и ручного UI нет. Общий `SandboxedFetcher` сохраняет прежние ограничения.

HTTP остаётся первым запросом при отсутствии действующей solver-сессии. Общий классификатор различает данные, явную браузерную проверку, интерактивную CAPTCHA, обычный 403 и 429; упоминания CAPTCHA в скриптах/JSON не блокируют полезный ответ. CAPTCHA и HTTP 403 запускают локальное восстановление с `maxTimeout=60000`; 429 передаётся в обычный retry задачи. После восстановления связанные профильные, поисковые и PBP-запросы идут через ту же браузерную сессию и proxy. Cookies не переносятся в другой клиент как доказательство доступа.

Bootstrap закреплённого образа выставляет штатные `x-fsign`/Referer только для `https://global.flashscore.ninja/2/x/feed/`, очищая их после операции. Upstream игнорирует пользовательские request headers и подставляет `solution.status=200`; bootstrap заменяет HTTP-статус фактическим `PerformanceNavigationTiming.responseStatus`, сохраняя API envelope `status="ok"`. Неизвестный HTTP-статус не считается успехом.

Singleton `flashscore_browser_recovery` (миграция 055) хранит owner, 150-секундную lease с heartbeat-продлением, идентификатор/срок сессии, fingerprint egress и обезличенный результат. SQL-транзакции не удерживаются во время сетевого I/O. Истёкший владелец не публикует результат и не удаляет браузер нового владельца. Одна операция использует общую сессию; конкуренты ожидают lease. Срок пригодности сессии — 15 минут, при следующем использовании просроченная сессия удаляется. При рестарте sidecar браузер создаётся с прежним proxy заново. Cookies/токены в БД и application logs не сохраняются.

Sidecar резервирует один существующий browser file-lock slot на всё время работы, включая простой. При текущем лимите 2 один слот остаётся обычному Chromium. Дополнительного браузерного бюджета нет; у sidecar лимиты 1 CPU/1 GiB. Стартовая браузерная самопроверка тоже входит в этот слот.

**Общий cooldown отключён по прямому указанию пользователя:** `FLASHSCORE_SOURCE_COOLDOWN_ENABLED=false`. Ни обычный throttle handler, ни FlareSolverr failure handler больше не устанавливают общую паузу. Dispatcher, network-slot regulator и recovery lease игнорируют старое значение cooldown при выключенном флаге; при выпуске оно очищено в БД. Неудачная CAPTCHA-задача сохраняет checkpoint и автоматически повторяется через `FLASHSCORE_CAPTCHA_RETRY_SECONDS=60`; архивы/профили не паркуются в `blocked` из-за CAPTCHA. Обычный 429 сохраняет backoff конкретной задачи. Общий двухсекундный интервал старта запросов, lease и лимит браузеров действуют. Старое поведение с общей паузой доступно только при явном `FLASHSCORE_SOURCE_COOLDOWN_ENABLED=true`.

`fetch_transport`, `challenge_type`, `recovery_result` сохраняются в диагностике и архивах без смены публичных REST-контрактов. Включение транспорта не означает доказанного решения любой CAPTCHA: upstream предупреждает о неработающих CAPTCHA solver adapters.

`scripts/research/verify_flashscore_recovery.py --output /reports/flashscore_recovery_acceptance_2026-10-25.json` проверяет один ранее заблокированный профиль и source-only PBP задачу, архивирует документы и проверяет повторное использование сессии. После отмены cooldown эта проверка запускается сразу, без ожидания прежней даты. Она не изменяет job statuses, модели, Fonbet links или глобальные feature flags. `verified=true` требует пригодной архивированной истории, повторного запроса через ту же solver-сессию и сохранённых подтверждённых PBP очков. Отрицательный результат не объявляется успешным обходом.

Профильный архив с подтверждённой пустой последней страницей, но несовпадением `allEventsCount` и числа уникальных одиночных матчей, сохраняет страницу/checkpoint и получает до трёх попыток. После этого job переводится в `blocked` до изменения источника или явного retry; повторная загрузка того же набора страниц не занимает фонового исполнителя. Это не влияет на live match lookup: очередь Flashscore выполняет его в отдельной current lane с сетевым приоритетом `live`. Строки `match_lookup` с приоритетом `999` — зависимые `waiting_match` для Fonbet-событий, которые перестали быть свежими live (старше 90 секунд); это отображаемый deferred-приоритет. Если такое событие завершено в Fonbet, job переводится в `skipped`, поскольку свежим live оно больше не станет; незавершённое событие может возобновиться, если вновь получит свежий live snapshot.
#### Контракт первого odds-free эксперимента — 2026-10-26

Для первого исследовательского эксперимента сохраняется существующий упорядоченный контракт `tennis_odds_free_v1`; его признаки, версии и ранее сохранённые прогнозы не меняются. Это решение фиксирует только представление неизвестных surface/serve входов и не означает допуска к обучению.

Поверхность включается только при наличии собственного `surface_available_at <= forecast cutoff` и подтверждённого значения. В остальных случаях используется категория `unknown`; турнир, пол, уровень соревнования и текущие metadata не служат заменой источнику.

Подача включается только из валидных point-opportunity числителя и знаменателя, связанных с подтверждённой личностью и доступных к cutoff. Если таких данных нет, vector содержит нейтральный prior `0.62` и `serve_sample_weight=0`. Поздние или ретроспективные serve rows игнорируются. Priors и маски missingness являются частью входного контракта, но не считаются наблюдённым покрытием и не могут удовлетворять порогам admission.

`event_format` остаётся обязательным PIT-источником: без явного `best_of` и `best_of_available_at <= cutoff` пример не сертифицируется; матчевый исход и обучение остаются закрытыми. Dataset builder требует отдельной проверки на копии БД, включая соответствие фактического вектора provenance, целочисленное whole-match разбиение, классы, coverage и temporal precedence. Никакие production scan, fit, holdout evaluation, registry или SHADOW действия этим решением не разрешаются.

#### Неизменяемые версии формата и покрытия — 2026-10-26

Таблица `tennis_event_attribute_observations` (миграция 056) хранит append-only версии `best_of` и `surface`: значение, источник, `available_at`, время подтверждения identity, raw object key/content hash, parser version и evidence hash. Миграция 057 добавляет `raw_object_key` в event-state snapshots. Collector сохраняет оригинальный Fonbet feed в MinIO, а worker передаёт hash/key в snapshot и PIT attribute observation; late replay пишет версию по исходному `collected_at` и не изменяет текущую проекцию. `events.metadata_json` остаётся проекцией текущего значения. Исторический audit, live forecast и replay выбирают последнюю версию не позже своего cutoff через общий resolver; mutable metadata не может задним числом заполнить старый срез. Fonbet допускает причинный вывод BO5 только когда live score доказывает минимум четыре сета либо в текущем третьем сете один игрок уже выиграл первые два; `1:1` не определяет формат. Legacy projection сохраняет исходный timestamp и отдельно пишет `reconstructed_at`; поздняя identity передвигает доступность вперёд. Backfill dry-run по умолчанию, commit ограничен батчами, cursor checkpoint атомарный, вставки идемпотентны.

Feature builder сохраняет provenance и требует отдельные source evidence для каждой группы `tennis_odds_free_v1`. Отсутствующая или поздняя evidence не заменяется текущей проекцией либо default. Для event-state, format и surface обязательна ссылка на сохранённый raw object; `evidence_hash` конверта реконструкции не доказывает исходный payload — требуется `raw_hash`, `content_hash` либо immutable `history_digest`. Эти проверки не меняют ordered feature allowlist, thresholds или статус допуска к обучению.

Raw hash для event-state и format должен поступать от collector вместе с ключом сохранённого upstream объекта. Ключ content-addressed объекта обязан заканчиваться тем же SHA-256, что и evidence; несовпадение отклоняется. Хэш нормализованного JSON после разбора не используется как доказательство байтов сохранённого объекта; при отсутствии upstream digest observation остаётся непригодным для PIT.

Формат ключа учитывает реальное хранение: Fonbet использует `<sha>.json`, внешние raw responses — `<sha>.json.gz`; digest относится к исходным распакованным bytes. `replay_tennis_catalog_evidence.py` проверяет SHA-256 bytes из MinIO, использует исходный catalog observation time и максимум всех времён identity. Replay может добавить прежнюю immutable версию без отката более поздних event metadata. Тот же offline проход выполняется ежечасно после profile refresh, включая отказ сети, без дополнительного расхода provider quota.

При повторном наблюдении того же `best_of`/`surface` merge сохраняет timestamp, hash и object key исходной версии как связанный tuple; изменение значения без новой подтверждённой пары очищает старые hash/key. Это предотвращает прикрепление прежнего digest к новому raw object.

Evidence должна включать hash исходного снимка, payload или детерминированной истории метрик. Legacy `ext_tennis_serve_logs` без сохранённого source player ID и времени identity не используются для исторического PIT join по имени; валидные числитель и знаменатель допустимы из participant-keyed immutable metric snapshot либо после расширения identity provenance в записи serve log.

Приёмочный срез 2026-10-26: migration 057 применена, worker передаёт source key/hash, а shared validator и builder отклоняют evidence без исходного объекта. Повторная строгая проверка последнего завершённого same-day набора приняла 0/7,795; исходная полная база не пересканировалась в этой проверке из-за длительного чтения hypertable. Сводка и точные причины отклонения сохранены в `docs/research/tennis_pit_recovery_2026-10-26.md`. Инженерная поддержка provenance не означает, что старые observations получили заднее PIT-время.

Последующая перепроверка `run_tennis_label_audit.py --snapshot-index <examples.jsonl>` читает сохранённую когорту по точным `(id, observed_at, event_id)` и заново разрешает признаки из БД. Индекс не является source evidence; подмена event ID и отсутствующие snapshots диагностируются. Для match выбирается live-срез до доступности результата с наибольшим числом проверенных групп, а терминальный счёт исключается. Глобальный census PBP не нужен для этого режима и не запускается. Найдены 6,710/6,710 исходных snapshots; новый набор 7,792 примера, принят 0. Восстановлены 6 каталожных format/surface observations для одной пары, но identity доступна после её последнего snapshot. Подробности: `docs/research/tennis_pit_rehydrated_2026-10-26.md`.

#### PIT readiness новых forecast snapshots — 2026-10-27

Live Tennis API catalog reader обходит `live` и ближайшие 48 часов `upcoming` страницами `limit=200`, `offset` и `meta.has_more`, с `draw=singles`, checkpoint, исходными bytes/SHA-256, request params и временем получения для каждой страницы. Только законченный стабильный проход получает `complete=true`; provider total или изменение набора между страницами контролируется при обходе. Расписание — live раз в час, upcoming раз в шесть часов. Persistent quota не сбрасывается при restart: всего 80/день и 24/минуту; allocation текущего worker: catalog 48, profiles/identity 28, rankings 4. Неполный проход продолжается с checkpoint. Match overlap с Fonbet сохраняет confirmed, ambiguous и unresolved пары раздельно.

Для каждого создаваемого Neural odds-free forecast в `forecast_json.data_quality_detail.prelabel_pit_readiness` сохраняются результат shared PIT validator и evidence для шести групп `tennis_odds_free_v1`: `player_metrics`, `serve_metrics_a`, `serve_metrics_b`, `event_state`, `event_format`, `event_surface`. As-of cutoff равен `TennisForecastSnapshot.observed_at`, а не текущему времени процесса. Требуются подтверждённая identity с её собственным `available_at`, immutable metric/history digest, ненулевой реальный знаменатель подачи, своевременная явная версия формата/покрытия и сохранённый Fonbet state snapshot с ID и временем наблюдения. Вывод best-of из live продолжения не используется как источник format evidence. Отсутствие или поздняя запись оставляет `status=incomplete` с причинами; defaults не сертифицируются.

`prelabel_pit_readiness.certified` означает только готовность признаков на момент игрового среза. `label_status` остаётся `pending` до результата; это поле не заменяет strict dataset builder, source-time метки, whole-match chronology или admission gates. В fingerprint forecast snapshot включён результат/provenance readiness, поэтому новое identity/evidence создаёт неизменяемую новую forecast observation даже при неизменном score state. Ordered feature allowlist, числовой vector и `tennis_odds_free_v1` не меняются.

Research rolling report раз в шесть часов читает forecast snapshots за 48 часов, считает все срезы в знаменателе, включая старые записи без readiness payload, и сохраняет per-example JSONL/hash в MinIO и агрегат в `external_tennis_source_state`. Отдельно показываются ready/incomplete snapshots, события готовые до scheduled start, причины и задержки групп. Pre-label coverage не выдаётся за число принятых обучающих примеров.

Production probe 2026-10-27 нашёл один реальный live срез, прошедший все шесть групп при cutoff `2026-10-27T07:17:19.688909Z`; доступность event format/surface — 07:15:41Z, player metrics — 05:16:27/05:16:37Z, serving evidence — 06:55:30Z, Fonbet state raw — 07:17:19Z. Прогнозный snapshot повторно сохранён из существующего реального события, без создания match identity, ставки или ledger-записи. Label остаётся pending. Историческая когорта этого не подтверждает: audit `tennis_label_audit_2026-10-27_reaudit.json` по 7,792 примерам принял 0; новые observation times не переносятся назад.

Перепроверка 2026-10-27 после завершения этого матча использовала сохранённый индекс 7,792 примеров, загрузила 6,429 уникальных snapshot keys без пропусков и подтвердила PIT для 0/7,792. Отдельный snapshot события `69276687` при cutoff 07:17:19Z, до result availability 07:25:29Z, прошёл strict audit и builder 1/1. Audit identity resolver выбирает последнюю append-only identity версию, доступную к cutoff; более позднее подтверждение/revoke не переписывает ранний статус. Артефакты и причины: `docs/research/tennis_pit_history_and_new_slices_2026-10-27.md`. Один отдельный прошедший пример не меняет старую когорту и не выполняет training gates.

Natural readiness E2E подтверждён для потока новых прогнозов: probe за 15 минут до 07:54:37Z нашёл 144 forecast snapshots в 10 матчах, все с per-snapshot readiness, но 0 ready и 0 до scheduled start. Главные пробелы — timely format/surface и обе serve denominators; raw Fonbet object одного события не содержит полей format/court/surface, а полный provider catalog не нашёл Fonbet-пары. Отсутствующие источники остаются отказами PIT; вывод значений из tournament label, default или счёта запрещён. См. `docs/research/tennis_pit_natural_snapshot_probe_2026-10-27_0754.json`.

При автоматическом подтверждении Flashscore identity append-only link сохраняет hash-addressed raw ответы поиска, query, `fetched_at`, parser version и ключ MinIO. Подтверждение запрещено, если исходный ответ не удалось архивировать. Триггеры общего dirty-generation счётчика независимых теннисных метрик работают на уровне SQL statement, а не каждой строки: одна транзакция получает сигнал об изменении таблицы без повторных блокировок для каждой строки. Миграция 059 применена; production-повтор после неё импортировал Flashscore-профиль с 411 матчами и `metrics_version=2`.


#### PIT: состояние Fonbet из БД — 2026-10-27

По указанию пользователя политика `tennis_pit_db_state_v2` принимает сохранённый `event_state_snapshots` как первичное свидетельство состояния. Для `event_state` с source `fonbet_event_state_snapshot` или `fonbet_archived_live_snapshot` и непустым `snapshot_id` отсутствие raw hash/object key и их несовпадение не блокируют PIT. Время источника и evidence обязаны быть не позже cutoff; отсутствующий/неразбираемый state и отсутствующие числовые признаки продолжают отклоняться. Требования raw provenance остальных пяти групп не меняются. Архивирование и существующие immutable raw links сохраняются как дополнительная диагностика. Общий validator используется audit, builder и live readiness; builder записывает policy version в каждую строку и summary, validator — в результат проверки. Старые reports не переписываются: их результаты относятся к предыдущей политике.

#### Odds-free v2: optional format, no surface, separate label chronology — 2026-10-27

New PIT examples use the versioned `tennis_odds_free_v2` contract. The original `tennis_odds_free_v1` vector remains available to reproduce saved examples. V2 preserves the first 25 feature positions, removes the five `surface_*` features, and appends `match_format_known` after `sets_to_win`. Player and serve metrics are surface agnostic; `event_surface` is not a v2 feature source or PIT requirement.

Match format is optional. A timely explicit best-of produces its corresponding `sets_to_win` and mask `1`; a missing or late format produces `0` and mask `0`. Score does not infer format. Live match-win probability and match-length scenarios remain absent when format is unknown; local point/game/current-set calculations remain available. PIT feature certification is separate from label validity and per-window chronology. A confirmed binary label without a receipt timestamp may remain an evaluation/PIT candidate. Each training fold admits a label only when its own known availability time is no later than that fold's first validation forecast; unknown-time labels are purged from training. Whole-match splits are ordered by first forecast snapshot time, without substituting a result timestamp.

These contract changes do not train or assign models. They do not change the existing admission thresholds.

#### Unknown player history policy — 2026-10-27

By explicit user instruction, v2 treats unavailable history and unresolved external identity as a new-player input. Shared `resolve_unknown_player_history` independently replaces an unverifiable side with Elo 1500, form 0.5, match count 0 and missingness 1, then recomputes pair differences. Timely verifiable history of the other side remains usable. Source evidence records `unknown_player_history_v1`, `observation_kind=contract_prior`, the reason and discarded evidence. This is an explicit missing-data prior, not a source observation or confirmation of a real debut. Late history is discarded rather than incorporated into earlier features. The same resolution is applied by audit, builder and live feature generation; serving observations remain separately required. V1 processing, identity records and feature order are unchanged. Acceptance evidence: `docs/research/tennis_unknown_player_history_2026-10-27.md`.

#### Optional serving history policy — 2026-10-27

Subsequent user instruction also permits unavailable serving history in v2. `resolve_unknown_serve_history` replaces an unverifiable side with probability 0.62 and sample weight 0. The existing weight is the missingness representation; no feature position is added. Audit, builder and live readiness use the shared resolver, retain discarded evidence and reasons, and identify priors as `unknown_serve_history_v1`, `observation_kind=contract_prior`. Late source observations are not used at an earlier cutoff; the corresponding fixed prior is used instead. No observed point counts are fabricated. Serving data collection continues and coverage reports distinguish allowed priors from source-observed history. V1 and the existing analytic baseline retain their original computations. On the same saved input the updated builder accepts 7,742/7,792 examples; 50 lack state fields. See `docs/research/tennis_optional_serve_pit_2026-10-27.md`.

#### Bounded tennis label audit and evidence-based recovery — 2026-10-27

The label audit has a resumable full-census mode in `scripts/research/run_tennis_label_audit.py` and `scripts/research/tennis_label_audit_resumable.py`. A run fixes one cutoff, scans up to 100 Fonbet tennis events per batch, reads exact snapshot keys in pages no larger than 5,000, applies a 30-second per-query timeout, and stops at 15 minutes. The checkpoint stores its cutoff, page settings, cursor, artifact hashes, and pending batch. A partial report is always `incomplete` with a blocked gate. Each batch writes examples and per-match/per-target primary and secondary exclusion reasons. Chronological folds are created only after all batches have completed, from the merged whole-match population.

Full-census audit format 6 / checkpoint 9 freezes the complete Fonbet tennis event ID list and its digest. `run_tennis_full_census.py` repeats bounded attempts until that list is exhausted. For slow storage, `tennis_snapshot_cache.py` reads the complete frozen source in chronological daily ranges and pages into a local SQLite archive, commits each page and range transition with its cursor, then indexes by event; resumed exports retain the same cutoff and frozen event digest. When indexed random access is too slow, `tennis_event_archive.py` derives event-specific sequential files from every cached record, checks counts and frozen membership, and verifies each original key and timestamp on read. Only a complete archive is published; it does not replace the raw evidence. Only the linked event histories and fields needed by the audit are loaded. Non-numeric IDs and doubles remain in per-event diagnostics. Candidate examples with missing, invalid, uncertified, or post-label features are retained separately with rejection reasons; only usable examples enter the merged dataset. The full archive must be complete before it is used, and chronological folds are generated only after every frozen event has been processed. The streaming Neural builder validates large datasets without fitting a model. A running or interrupted census remains incomplete and its training gate stays closed. Completed full-database census at `2026-10-28T09:53:30.390353Z` covered 5,859 events and 3,242,773 snapshots; it produced dataset digest `1a55d38b1f08c72d65c4bb4024f6d1fafda0c79a46336cf90701dcce22d87004`. Neural independently accepted 470,898/470,898 examples. Point/game chronology and window coverage do not satisfy admission, which remains blocked. Details and exclusion counters are in `docs/research/tennis_full_census_2026-10-28/summary.md` and `report.json`.

The census predicate is explicit: events must have `created_at <= cutoff`; snapshots must have `event.first_seen_at <= observed_at <= cutoff`. Result labels whose proven receipt time is after the cutoff are excluded. Raw documents and JSONB point arrays are not loaded corpus-wide; document/version counts are separate count queries, while linked authoritative versions are read in each bounded shard. The global confirmed-outcome JSONB count remains deferred and is called out in the report.

Set winners may be derived from a validated official Fonbet final result, independently of external PBP. They attach only to Fonbet snapshots in the matching set before result availability. PBP set outcomes are accepted only with known side orientation and agreement with the official set score. Point and game outcomes still require authoritative, side-oriented history and an exact observed state; missing points are never inferred.

Missing side order is recovered only from archived scoreboard DOM positions for two confirmed Flashscore player IDs. Repairs append a new match-link version with the archived document hash, identity-link IDs, evidence time, and repair time; old links are retained. The 2026-10-27 recovery appended 41 orientations available at 17:38:18 UTC. A census cutoff earlier than that time correctly excludes them.

The 2026-10-28 alignment repair uses `confirmed_pre_game_score_v1` (audit format 3, census checkpoint 6). Flashscore's regular point rows store the score after the game. A point may be aligned to the preceding game score only when the same source version contains an unambiguous confirmed game-result marker. Missing or conflicting markers leave that game start unknown; the next game's equal point score is never substituted. Raw source versions remain unchanged. Ordinary completed games are checked against the bounds of the official set score; only a set-ending game must equal that final score. Game-label alignment requires a known set and game score independently of point fields, with complete feature validation performed afterwards. Earlier version-5 census shards used the previous alignment and cannot be resumed into the repaired dataset.

`scripts/research/tennis_history_coverage.py` measures a separate, source-linked recovery cohort against complete saved live tapes. It reads source-version primary keys first, loads only linked histories and paged event snapshots, records every matching snapshot and its label/link/version evidence, and checkpoints after each completed event. It compares the same repaired alignment on the old snapshot index and the full tape. Its small witness index is for independent feature-PIT revalidation; it does not replace or truncate the full candidate tape. This coverage scan never opens training admission or claims a full-database census.

History JSONB is loaded in primary-key batches of at most 50 after a separate metadata-only key selection, preserving the requested source availability order. Snapshot payload pages start at no more than 500 rows and shrink after a statement timeout; the cutoff and key cursor stay unchanged. Query failures produce an explicit incomplete report and non-zero exit status. A reduced page payload does not drop records from the candidate tape.


#### API-Tennis PBP связь с Fonbet — 2026-10-28

Архивный API-Tennis point-by-point может участвовать в аудитах point/game только через отдельную immutable `TennisPointHistoryVersion`, созданную с подтверждёнными обеими canonical identity и provider player IDs, согласованными winner/final score и raw hash. Версия связи имеет собственный `available_at`; повторное применение того же semantic digest идемпотентно, прежние версии сохраняются. API-Tennis события имеют source-scoped namespace и объединяются с Flashscore только по точному target state: совпавшие источники дают один пример с provenance обоих источников, конфликтующая метка исключается.

Нормализация API истории сохраняет отдельные point transitions и подтверждённые game outcomes. Она не создаёт выдуманный terminal point, прерывает continuity на пропусках point numbers, и не подставляет сервер тай-брейка без явных свидетельств. История остаётся partial (`complete=false`); HTTP/наличие матча не является свидетельством наличия полной ленты. Срезы Fonbet выбираются только до доказанного времени доступности метки. Проверенный архивный пример Fonbet `68911373` ↔ API-Tennis `12170521` добавил coverage одному point- и одному game-матчу; аудит и ограничения записаны в `docs/research/tennis_api_linked_point_game_recovery_2026-10-28.md`. Конфликтующие player aliases автоматически не сливаются по похожему имени.

#### Подтверждение конфликтующих API-Tennis player IDs — 2026-10-28

Dry-run reconciliation использует тот же `resolve_api_tennis_player_identity`, что и canonical projection. Provider alias разрешается только если результат resolver совпадает с участником подтверждённой Fonbet-связи и mapping стабилен по всем проверенным событиям. Независимый established canonical peer и совпадающая проверенная source pair усиливают доказательство; имя/счёт/позиция события отдельно недостаточны. Решения append-only и содержат prior owner, evidence, raw hash и `decided_at`. `confirmed_player_alias_as_of` воспроизводит предыдущего владельца до этого времени, поэтому новая identity не сдвигает PIT-доступность назад. ID без независимого peer остаются conflict/unresolved и не получают match link.

#### Восстановление времени меток по сохранённым Fonbet-снимкам — 2026-10-28

`recover_tennis_result_witnesses.py` читает полные ленты только для событий сохранённой когорты и сохраняет точные `(event_id, snapshot_id, observed_at)` свидетелей полного финального счёта. Требуются проверенный официальный winner/score, совпадающие native Fonbet IDs и время снимка внутри фиксированного cutoff. Даже при наличии позднего времени импорта результата исходный снимок может подтвердить более раннее получение счёта. `recovered_at` хранится отдельно и не становится временем источника. Задание read-only, пакет до 100 событий, query timeout до 30 секунд, запуск до 15 минут, checkpoint после законченного пакета. Метаданные результата, identity и snapshots не переписываются.

Audit format 5 / checkpoint 8 принимает `--result-evidence-index` отдельно от feature index. Каждый свидетель заново загружается по точному DB key и сверяется с текущим проверенным полным счётом; будущие/неподходящие состояния исключаются. Время метки — самое раннее из доказанных сохранённых наблюдений и исходного timestamp результата. Свидетель результата не добавляет feature snapshot. Point/game label time по-прежнему ограничено доступностью PBP и подтверждённой версии связи. Прежние checkpoint 7 нельзя смешивать с новой политикой result witnesses.

`prepare_tennis_recovered_cohort.py` исключает исходные состояния с неполными числовыми полями и может выбрать другой уже сохранённый полный срез того же события строго до доступности результата. Он сохраняет реальное время нового среза, исходные индекс и payloads и отдельный журнал решений. Неисправимые события остаются в перечне для диагностик. Значения не копируются в прошлый snapshot; такие операции не являются восстановлением пропущенных розыгрышей.

Миграция `060_point_history_source_idx` создаёт concurrently индекс `tennis_point_history_versions(source_match_id, available_at, id)`. Метаданные связанных версий читаются по source-key без последовательного прохода по всей таблице PBP; JSONB затем загружается только по отобранным primary keys. Неуспешно созданный invalid индекс при повторной миграции удаляется concurrently и строится заново. Подтверждён production `Index Only Scan`; обычные writes во время построения разрешены.

Для новых событий Fonbet worker регистрирует идемпотентные match/PBP jobs при обработке снимка; отдельная минутная сверка Research восстанавливает пропуски страницами по 100 и сохраняет курсор до завершения каждого пакета. Начальная сверка охватывает семь суток, последующие — сутки. Неподдерживаемые события получают явный `skipped`. Регистрация и подтверждённая связь не означают, что источник выдал пригодную историю: частичная альтернативная PBP не прекращает поиск, а точки и геймы по-прежнему проходят отдельный аудит доказательств и времени. Сохранённые идентификаторы двух участников будят следующий этап; завершённые недавние события имеют отдельный канал выше старого архива и повторяются с отступами от времени окончания. `GET /api/tennis-history/enrollment` показывает недавнюю когорту и стадии, оставляя target eligibility в состоянии `requires_label_audit`; `/metrics/tennis-enrollment` отдельно считает отсутствующие задания и просроченные готовые задания. Приёмка реального потока и суточного наблюдения остаётся открытой до сохранения результатов.

Для новых автоматических подтверждений Flashscore URL доказывает только наличие двух ID в ссылке: порядок сторон определяется по сохранённому scoreboard DOM с обоими подтверждёнными ID. Live-страница и DOM архивируются с hash и фактическим временем; при отсутствии архива или неясном положении сторон назначение сторон не подтверждается. Описанное ранее разрешение порядка по последовательности slug в URL более не применяется.
#### Парные архивные связи и независимая диагностика меток — 2026-10-29

Для парных событий поиск завершённого Flashscore матча выполняется только после подтверждения четырёх provider IDs. Архивный кандидат допускается к проверке, если один и тот же `source_match_id` присутствует в сохранённых матчах всех четырёх профилей в допустимом временном и турнирном контексте. Кандидат не является связью до проверки scoreboard DOM: в нём должны находиться ровно ожидаемые два участника на каждой стороне. Подтверждённые стороны, DOM raw hash/object key и фактическое `available_at` сохраняются в новой версии связи. Сохранение связи не зависит от публикации PBP; отсутствующая история остаётся отдельным состоянием и может быть запрошена повторно после завершения события или появления новых profile facts.

Полный архив doubles событий получает отдельный durable point-history проход с keyset страницами до 100, checkpoint после каждой страницы и максимумом 15 минут на запуск; worker автоматически продолжает проход и повторяет его ежедневно. Очередь пропускает событие только после уже имеющейся полной истории либо сохраняет конкретную причину ожидания, например неподтверждённые IDs. Очередь связи и очередь получения PBP остаются раздельными.

Label audit принимает `discipline_scope=doubles`, формирует отдельный doubles manifest/digest и показывает `mens_doubles`, `womens_doubles`, `mixed_doubles` и неизвестную дисциплину отдельно. Полный архивный аудит завершён для frozen когорты из 1,213 событий на cutoff `2026-10-30T07:38:22Z`; полный отчёт и digest записаны в `docs/research/tennis_doubles_full_census_2026-11-01/`. Он подтверждает PIT-срез и диагностическое покрытие, но не открывает обучение: match 1,203 и set 1,201 уникальных размеченных матчей, point/game 0; четыре validation-окна для match/set имеют 96/96/97/96 матчей при минимуме 100. Дополнительно остаются два результата без доказанного времени доступности и незавершённая сертификация doubles feature/manifest. Admission остаётся закрыт. Известный 10+ deciding match-tiebreak не превращается в обычную игру/сет; его point labels могут оставаться отдельной целью.

#### Независимый offline-эксперимент на двух целях — 2026-11-01

По прямому указанию пользователя создан отдельный исследовательский запуск `scripts/research/train_independent_singles.py` для одиночного тенниса. Он читает ранее сохранённый dataset `tennis_odds_free_v2`, исключает строки без временной метки результата, строит префиксы реально сохранённых состояний и отдельные метки победителя матча и открытого сета. Исходное значение метки 0 обозначает сторону A; вероятность на выходе относится к стороне A. Длинные ленты ограничиваются равномерно выбранными состояниями на матч, при построении префикса доступны только предыдущие состояния. Фиксируются digest исходного файла, конфигурация и число сохранённых строк.

Сравниваются LR, градиентный бустинг и GRU с хронологическими окнами по целым матчам, отбором обучающих меток по времени доступности до начала проверочного окна и весами матчей. Калибровочный и holdout блоки отделены от выбора модели. Эксперимент не меняет формальный admission, реестр моделей или баланс. Сохранённые задним числом источники меток и выборка снимков являются ограничением интерпретации отчёта; это не подтверждение качества на будущих live-матчах.

В карточке существующая история независимого прогноза может загружаться полностью страницами и отображается отдельными графиками для матча и каждого сета. Графики показывают сохранённые прогнозы тех версий, которые указаны в карточке; сам offline-эксперимент не подключает свою модель к live inference.

Проверка сохранённого checkpoint выявила несогласованные прогнозы при решающем сете. Загрузчик независимого checkpoint применяет явные границы: когда игроку A достаточно текущего сета для победы в матче, `P(match A) >= P(set A)`; когда текущий сет решающий для B — обратная граница; в решающем сете для обоих вероятности совпадают. При неизвестном формате корректировка не применяется. Исходный holdout и последующая исследовательская оценка этой корректировки сохраняются раздельно; последняя требует подтверждения на новом периоде.

## Приоритет свежих live-снимков и восстановление очереди

`fonbet.raw` ограничен последними 10 000 сообщениями (`StreamPublisher` использует приблизительный `MAXLEN`). Каждый нормализованный raw snapshot до публикации сохраняется в MinIO. У `worker` есть две группы для этого потока: `cg.live_fresh` создаётся с позиции `$` и обрабатывает только новые live-снимки не старше 90 секунд; `cg.event_processor` независимо сохраняет накопившуюся историю. Есть отдельный recovery stream `fonbet.raw.recovery`; утраченный диапазон можно перенести туда из MinIO. `scripts/recover_fonbet_raw_from_minio.py` по умолчанию только проверяет/предварительно показывает восстановление и публикует архивы лишь с `--apply`.

Устаревшие наблюдения записываются в хронологические state/odds snapshots и не берут блокировку текущей проекции. Более свежий snapshot блокирует строку события и повторно сравнивает watermark перед обновлением счёта, статуса и линии. Пакетная запись изолирует ошибку отдельного события savepoint-ом, фиксирует успешно сохранённые матчи одной транзакцией, а исследовательская постановка выполняется после сохранения снимка отдельным шагом. Идемпотентность отдельна для consumer group; одинаковый `(event_id, observed_at)` не создаёт дубликат state snapshot.

Периодические execution, settlement, ML-dispatch и research вызовы выполняются отдельной фоновой задачей. Worker экспортирует `/metrics` на порту 9108: длину и lag очередей, возраст старейшего ожидающего сообщения, время DB-записи и end-to-end от source timestamp до БД/прогноза, число обработанных и пропущенных просроченных сообщений, максимум задержки процесса. Prometheus опрашивает endpoint каждые 5 секунд. API события возвращает `last_seen_at` и `snapshot_age_seconds`; карточка помечает состояние старше 90 секунд как устаревшее вместо «В игре».

## Provenance live-прогнозов и аудит tennis journal — 2026-11-01

`tennis_odds_free_v3_candidate` — отдельный research-only контракт для измерения возможного вклада подтверждённых canonical player metrics: Elo по покрытию, форма за 90 дней и по покрытию, serve/return rates вместе с объёмом наблюдений, рейтинг и маски отсутствия. Его материализатор проверяет PIT timestamp canonical snapshot, подтверждённой identity link, ranking snapshot и подтверждённого surface observation. Неизвестные значения остаются явными priors с missingness; счёт, имена и неподтверждённая поверхность не используются для заполнения. Live provenance может сохранить кандидатный вектор внутри существующего `data_quality_detail`, но `tennis_v1.0.0` продолжает получать только `tennis_odds_free_v2`. Кандидат нельзя обучать или выпускать до общего admission gate.

Формальный `tennis_independent_match_set` имеет собственный контур admission и не ждёт point/game меток. Его вход `tennis_independent_match_set_v1` объединяет 12 значений текущего состояния из v2 с 47 PIT player-признаками v3; v2 checkpoint и его порядок признаков остаются неизменными. Обучение разрешается после 500 train-матчей, четырёх validation окон по 100 матчей, обоих классов и отдельной PIT-сертификации, плюс исторический calibration block 100 матчей на цель. Неиспользованный будущий holdout на 200 матчей на цель набирается уже после фиксации версии в SHADOW и открывается один раз; он же является когортой SHADOW. Эффективное начало набора — время первой успешной загрузки кандидата neural, сохранённое в `match_set_collection.runtime_loaded_at`; оно переживает рестарты. Матч включается только если первое live-наблюдение позже checkpoint freeze, регистрации и runtime load. Так active-снимки, полученные до загрузки кандидата, не создают невосполнимые пробелы покрытия. В технические ошибки SHADOW записываются только сбои обработки событий этой когорты; ошибки active-пути для более ранних матчей не загрязняют кандидатский аудит. Выпуск требует роста accuracy обеих целей, статистически подтверждённого улучшения Brier, log loss без ухудшения и штатных SHADOW гейтов. Point/game сохраняют отдельный общий admission. Forecast/API shape и UI не меняются; checkpoint выбирает контракт явно.

Возраст выпуска ≥7 суток считается от сохранённого `runtime_loaded_at`. Если реестр не подтвердил timestamp первого успешного load, candidate не загружается в SHADOW и никакие live-события не входят в будущую когорту; registration time не используется как fallback. Development сравнивает отдельные группы core Elo/form, availability/missingness и объёмов наблюдений, покрытия, подачи/приёма, рейтинга и full contract. Source manifest связывает evaluator и runtime boundary с frozen checkpoint.

Новые tennis live decisions сохраняют точный feature vector и `feature_cutoff_timestamp` вместе с версиями feature/model contracts, именем и версией модели, SHA-256 загруженного checkpoint и ссылками на использованные score/player/event-attribute observations. Для odds-free tennis forecast provenance записывается в существующий `TennisForecastSnapshot.forecast_json.data_quality_detail`; решение о ставке также сохраняет доступные поля в `ml_predictions.outcomes_detail` и `model_bet_journal.detail`. Формат API не меняется. Общий versioned список признаков находится в `packages/contracts`, а общий материализатор используется live, replay и trainer; порядок и значения активного контракта `tennis_odds_free_v2` сохранены. Для активного live inference cutoff равен `observed_at` score snapshot: вектор содержит ровно 26 контрактных признаков, без дополнительных generic legacy features. Отдельные odds references ограничиваются временем решения и служат только проверкам ставки, не входят во вход модели и не расширяют feature cutoff. Источники после feature cutoff запрещены. Неизвестная история игрока и неизвестный формат хранятся как явное отсутствие с причиной. Прежние решения остаются неизменными; отсутствие старого provenance отражается в аудитах как неполная воспроизводимость.

Tennis model journal пересчитывается только по доказуемым timestamped Fonbet closed-set snapshots или официальному Fonbet result с `available_at`. Строки без таких данных остаются `pending`, прежние статусы и основания сохраняются в `detail.settlement_audit_history`. Этот аудит не изменяет `bets` или `ledger_entries` и повторно применяется идемпотентно.

Официальный результат привязывается к событию по точному source-scoped Fonbet event ID. При fallback, когда ID из results feed отличается от live ID, разрешение допускается только при однозначном совпадении порядка игроков, турнира и даты; fuzzy совпадение пары имён само по себе не выбирает событие. Текущий `CanonicalMatchResult` не несёт отдельного match-start timestamp, поэтому такой fallback пока закрыт и несовпавшие ID остаются неразрешёнными. Из истории наблюдений выбирается только версия с тем же event ID, корректным порядком сторон и `available_at`. Результат другой встречи той же пары или версия с неразрешённой ориентацией не рассчитывает журнал.

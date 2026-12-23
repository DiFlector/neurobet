# Live ingest latency repair — 2026-11-01

## Observed baseline

- The two collector containers had the same Compose service/image and were polling the same Fonbet feed. The extra instance was stopped; the Compose-managed collector remains.
- `fonbet.raw` uses approximate `MAXLEN=10,000`. The active history group had a pending message and its oldest queued message was 1,266 seconds old. The separate `cg.collector` group had no consumer and was not the group writing match history.
- The latest stored live forecast was 911 seconds behind its source snapshot at the first post-restart scrape.
- A feed contained 24–28 tennis events. The old serial per-event transaction path took 30–86 seconds for several snapshots while the worker also ran execution, settlement, ML-dispatch, and research API calls.
- The first source-to-DB histogram samples after deploying the split path were above 60 seconds while both consumers contended on the same match rows and the history group worked through the old backlog.

## Implemented

- Added `cg.live_fresh`, starting at the current stream tail. It handles only live snapshots whose source timestamp is within 90 seconds. The original `cg.event_processor` continues consuming retained history.
- Made idempotency group-scoped. A row lock plus transaction advisory lock protects current match state; an older source timestamp only appends historical state/odds and does not block or rewind the current score.
- Batched successful event writes in one transaction per feed, isolated individual bad events with savepoints, cached market/selection lookups per feed, and avoided repeated participant lookups.
- Removed per-snapshot research enrollment from the ingest transaction. Existing checkpointed research reconciliation and the background queue synchronizer continue to handle that work. Execution, settlement, ML dispatch, and queue sync run outside the live reader loop.
- Added a small worker `/metrics` endpoint and a five-second Prometheus scrape for stream length, per-group lag/pending/oldest queued age, snapshot-to-DB latency, database write latency, snapshot-to-forecast latency, counts, and process maximums.
- The event API now returns `last_seen_at` and `snapshot_age_seconds`; cards show “Данные устарели” when the last source snapshot exceeds 90 seconds.
- Added a MinIO gap recovery preview/apply script and a persistent `fonbet.raw.recovery` stream. Recovery preview on the active history group returned `no_gap`; no stream entries were discarded for this repair.
- Traced multi-minute database writes to the latest-odds lookup by `market_id`: the large odds hypertable had no matching index. Added `(market_id, observed_at DESC)` in migration `063_odds_market_latest`; this reduced fresh-feed database time to single-digit seconds.
- Bound independent forecast snapshots to the source observation timestamp. A changed input snapshot now gets a new forecast even when the visible score and feature values are unchanged, keeping the live forecast age tied to current input.

## Early live evidence (not the final soak)

- After the first cache optimization, a real 25-event snapshot was written in 7.21 seconds, but its queue wait was still 78.9 seconds.
- After historical observations stopped taking the current-row lock, real 27-event snapshots completed in 1.96–4.21 seconds with source-to-handler age under 15 seconds. One concurrent write took 37.60 seconds, so the p95 target still needs a full window.
- At one API read, 32 live rows were returned, 12 had forecasts from `tennis_independent_boosting`, all 32 snapshot ages were below 90 seconds, and a sample active-model forecast was 21–32 seconds behind its source observation.
- The same read-only `cg.event_processor` queue check showed lag 236. The 30-minute acceptance requires showing this backlog decreases steadily after the final deployment; the early observations above are not sufficient.

## Final acceptance window

Window: `2026-11-01T16:17:07Z`–`2026-11-01T16:47:07Z`, 30 minutes, sampled every 15 seconds (120 samples). No worker or neural restart occurred during this window.

- Persisted fresh live feeds: 192. Source-to-DB latency p50 **5.08 s**, p95 **8.81 s**, max **12.49 s**; p95 is below the 30-second target.
- Forecast rows tied to an input snapshot: 1,461. Snapshot-to-forecast p50 **10.36 s**, p95 **17.09 s**, max **75.94 s**; every measured row is within the 90-second freshness limit.
- `cg.live_fresh`: lag and oldest queued age were **0** in all 120 samples. Seven expired/non-live entries were skipped on the priority lane; retained-history processing remains enabled.
- `cg.event_processor`: unread backlog decreased from **242** to **144** messages (minimum 144 at the last sample); there was one pending message at the end. The stream was not cleared. Its configured approximate retention remains 10,000 entries, and the MinIO recovery preview found no gap.
- Consumer errors during the window: **0**. The history consumer persisted 314 feeds during the window.
- Final API read: **15/15** live cards carried a forecast from active `tennis_independent_boosting / tennis_v1.0.0`; max forecast age **22.44 s**, max card snapshot age **16.75 s**, no stale cards in that read.

Acceptance criteria passed for this measured operating window. The earlier 244-second sample occurred before the new index and is excluded from this final window; it is preserved above as the incident that exposed the missing index.

import asyncio
import logging
import os
import signal
import time
from datetime import datetime, timezone

import redis.asyncio as aioredis

from streams import (
    AsyncStreamConsumerGroup,
    MessageEnvelope,
    STREAM_BET_VALIDATED,
    STREAM_FONBET_RAW,
    STREAM_FONBET_RECOVERY,
    CG_WORKER,
    CG_EVENT_PROCESSOR,
)
from .telemetry import WorkerTelemetry, serve_metrics

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s UTC [%(levelname)s] [worker] %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%S",
)
logger = logging.getLogger("worker")
RUNNING = True
CG_LIVE_FRESH = "cg.live_fresh"
LIVE_FRESH_SECONDS = 90


def handle_shutdown(signum, frame):
    global RUNNING
    logger.info("Shutdown signal received (%s). Exiting gracefully...", signum)
    RUNNING = False


signal.signal(signal.SIGINT, handle_shutdown)
signal.signal(signal.SIGTERM, handle_shutdown)


async def process_validated_bet(envelope: MessageEnvelope):
    logger.info("Processing validated bet notification: %s", envelope.message_id)


def process_fonbet_raw(envelope: MessageEnvelope, telemetry: WorkerTelemetry, *, live_fast: bool) -> None:
    """Persist a source snapshot, optionally on the freshness-priority path."""
    from .ingest import persist_fonbet_snapshot, source_payload_provenance

    payload = envelope.payload or {}
    raw_observed_at = payload.get("collected_at")
    try:
        observed_at = datetime.fromisoformat(raw_observed_at.replace("Z", "+00:00")) \
            if isinstance(raw_observed_at, str) else envelope.timestamp
    except ValueError:
        observed_at = envelope.timestamp
    if observed_at.tzinfo is None:
        observed_at = observed_at.replace(tzinfo=timezone.utc)
    observed_at = observed_at.astimezone(timezone.utc)
    age = max(0.0, (datetime.now(timezone.utc) - observed_at).total_seconds())
    if live_fast and (age > LIVE_FRESH_SECONDS or payload.get("page_type", "live") != "live"):
        telemetry.inc("neurobet_live_fastlane_stale_skipped")
        logger.info("Fresh lane skipped expired/non-live snapshot %s (age %.1fs).", envelope.message_id, age)
        return

    source_payload_hash, source_payload_raw_key = source_payload_provenance(payload)
    started = time.perf_counter()
    count = persist_fonbet_snapshot(
        payload, observed_at=observed_at,
        source_payload_hash=source_payload_hash,
        source_payload_raw_key=source_payload_raw_key,
        batch_commit=live_fast,
        # The checkpointed research reconciler enrolls newly discovered events
        # separately; do not repeat queue lookups for every historical poll.
        enroll_research=False,
    )
    elapsed = time.perf_counter() - started
    telemetry.observe("neurobet_live_database_write_seconds" if live_fast else "neurobet_history_database_write_seconds", elapsed)
    telemetry.observe("neurobet_live_snapshot_to_db_seconds" if live_fast else "neurobet_history_snapshot_to_db_seconds", age + elapsed)
    telemetry.inc("neurobet_live_snapshots_persisted" if live_fast else "neurobet_history_snapshots_persisted")
    logger.info(
        "%s snapshot stored %d events (message %s, source age %.1fs, DB %.2fs).",
        "Fresh live" if live_fast else "Historical", count, envelope.message_id, age, elapsed,
    )


def _forecast_latency_seconds():
    try:
        from db.connection import SessionLocal
        from db.models.predictions import TennisForecastSnapshot

        with SessionLocal() as session:
            row = session.query(
                TennisForecastSnapshot.created_at, TennisForecastSnapshot.observed_at,
                TennisForecastSnapshot.id,
            ).order_by(TennisForecastSnapshot.created_at.desc()).first()
            if not row or not row[0] or not row[1]:
                return None
            return (str(row[2]), max(0.0, (row[0] - row[1]).total_seconds()),
                    max(0.0, (datetime.now(timezone.utc) - row[1]).total_seconds()))
    except Exception:
        logger.debug("Could not refresh forecast latency metric", exc_info=True)
        return None


async def metrics_refresh_loop(redis_client, telemetry: WorkerTelemetry):
    groups = (CG_EVENT_PROCESSOR, CG_LIVE_FRESH)
    last_forecast_id = None
    while RUNNING:
        try:
            records = await redis_client.xinfo_groups(STREAM_FONBET_RAW)
            by_name = {str(item.get("name")): item for item in records}
            for group_name in groups:
                record = by_name.get(group_name, {})
                telemetry.set(f"neurobet_fonbet_{group_name.replace('.', '_')}_lag", record.get("lag") or 0)
                telemetry.set(f"neurobet_fonbet_{group_name.replace('.', '_')}_pending", record.get("pending") or 0)
                last_delivered = str(record.get("last-delivered-id") or "0-0")
                waiting = await redis_client.xrange(STREAM_FONBET_RAW, min=f"({last_delivered}", max="+", count=1)
                if waiting:
                    queued_ms = int(str(waiting[0][0]).split("-", 1)[0])
                    queue_age = max(0.0, time.time() - queued_ms / 1000.0)
                else:
                    queue_age = 0.0
                telemetry.set(f"neurobet_fonbet_{group_name.replace('.', '_')}_oldest_queued_age_seconds", queue_age)
            telemetry.set("neurobet_fonbet_stream_length", await redis_client.xlen(STREAM_FONBET_RAW))
            telemetry.set("neurobet_fonbet_recovery_stream_length", await redis_client.xlen(STREAM_FONBET_RECOVERY))
            latency = await asyncio.to_thread(_forecast_latency_seconds)
            if latency is not None:
                forecast_id, compute_seconds, age_seconds = latency
                telemetry.set("neurobet_live_forecast_age_seconds", age_seconds)
                if forecast_id != last_forecast_id:
                    telemetry.observe("neurobet_live_snapshot_to_forecast_seconds", compute_seconds)
                    last_forecast_id = forecast_id
        except Exception:
            logger.warning("Worker telemetry refresh failed", exc_info=True)
        await asyncio.sleep(10)


async def _consume_forever(consumer, handler, *, count: int, block_ms: int, label: str):
    while RUNNING:
        try:
            await consumer.process_one(handler, count=count, block_ms=block_ms)
        except Exception:
            logger.exception("%s consumer loop failed", label)
            await asyncio.sleep(1)


async def _periodic_maintenance(backend_url: str):
    """Run slow housekeeping off the live ingest path."""
    while RUNNING:
        await asyncio.sleep(30)
        if not RUNNING:
            break
        tasks = (
            ("execution", f"{backend_url}/api/execution/sync?limit=10", 60.0),
            ("settlement", f"{backend_url}/api/settlement/sync", 30.0),
            ("ML dispatch", f"{backend_url}/api/scheduler/sync-ml-predictions?limit=10&dispatch=true", 90.0),
            ("research queue", f"{backend_url}/api/research/queue/sync?limit=3", 20.0),
        )
        for label, url, timeout in tasks:
            try:
                result = await asyncio.to_thread(_post_json, url, timeout)
                if label == "research queue":
                    logger.info("Research queue: started=%s queued=%s running=%s",
                                result.get("started"), result.get("queued"), result.get("running"))
            except Exception as exc:
                logger.warning("%s maintenance call failed: %s", label, exc)


def _post_json(url: str, timeout: float = 60.0) -> dict:
    """Synchronous POST helper used only in the background maintenance task."""
    import json
    from urllib.error import HTTPError, URLError
    from urllib.request import Request, urlopen

    req = Request(url, method="POST", data=b"")
    req.add_header("Content-Type", "application/json")
    try:
        with urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else {}
    except HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
        raise RuntimeError(f"HTTP {exc.code}: {body[:200]}") from exc
    except URLError as exc:
        raise RuntimeError(str(exc.reason)) from exc


async def main():
    redis_url = os.getenv("REDIS_URL") or "redis://:Nb_Rd_3vF8nK2pW7sY1tZ4mQ6bC9eH5jL@redis:6379/0"
    logger.info("Worker started. Connecting to Redis Streams...")
    r = aioredis.from_url(redis_url, decode_responses=True)
    await r.ping()
    logger.info("Connected to Redis successfully.")

    instance = f"worker-{os.getenv('HOSTNAME', 'local')}-{os.getpid()}"
    consumer_bets = AsyncStreamConsumerGroup(r, STREAM_BET_VALIDATED, CG_WORKER, f"{instance}-bets")
    history_consumer_count = max(1, min(4, int(os.getenv("WORKER_HISTORY_CONSUMERS", "1"))))
    consumers_history = [
        AsyncStreamConsumerGroup(
            r, STREAM_FONBET_RAW, CG_EVENT_PROCESSOR, f"{instance}-history-{index}",
            # A slow historical batch must not be reclaimed while its first
            # worker is still persisting the same source feed.
            pending_idle_ms=180_000,
        )
        for index in range(history_consumer_count)
    ]
    consumer_recovery = AsyncStreamConsumerGroup(r, STREAM_FONBET_RECOVERY, CG_EVENT_PROCESSOR, f"{instance}-recovery")
    consumer_live = AsyncStreamConsumerGroup(r, STREAM_FONBET_RAW, CG_LIVE_FRESH, f"{instance}-live")
    await consumer_bets.create_group()
    for consumer in consumers_history:
        await consumer.create_group()
    await consumer_recovery.create_group(start_id="0-0")
    # Start at the stream tail. The existing event-processor group is solely
    # responsible for the retained backlog; this group handles only new arrivals.
    await consumer_live.create_group(start_id="$" )

    telemetry = WorkerTelemetry()
    metrics_server = await serve_metrics(telemetry, port=int(os.getenv("WORKER_METRICS_PORT", "9108")))
    with open("/tmp/healthy", "w") as f:
        f.write(datetime.now(timezone.utc).isoformat())
    logger.info("Worker ready: backlog group=%s, fresh group=%s.", CG_EVENT_PROCESSOR, CG_LIVE_FRESH)

    async def handle_history(envelope):
        await asyncio.to_thread(process_fonbet_raw, envelope, telemetry, live_fast=False)

    async def handle_fresh(envelope):
        await asyncio.to_thread(process_fonbet_raw, envelope, telemetry, live_fast=True)

    tasks = [
        asyncio.create_task(_consume_forever(consumer_live, handle_fresh, count=1, block_ms=250, label="fresh-live")),
        *(
            asyncio.create_task(
                _consume_forever(consumer, handle_history, count=1, block_ms=100,
                                 label=f"history-{index}")
            )
            for index, consumer in enumerate(consumers_history)
        ),
        asyncio.create_task(_consume_forever(consumer_recovery, handle_history, count=1, block_ms=100, label="minio-recovery")),
        asyncio.create_task(_consume_forever(consumer_bets, process_validated_bet, count=5, block_ms=200, label="bets")),
        asyncio.create_task(metrics_refresh_loop(r, telemetry)),
        asyncio.create_task(_periodic_maintenance(os.getenv("BACKEND_INTERNAL_URL", "http://backend:8000"))),
    ]
    try:
        while RUNNING:
            with open("/tmp/healthy", "w") as f:
                f.write(datetime.now(timezone.utc).isoformat())
            await asyncio.sleep(10)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        metrics_server.close()
        await metrics_server.wait_closed()
        await r.aclose()
        logger.info("Worker stopped cleanly.")


if __name__ == "__main__":
    asyncio.run(main())

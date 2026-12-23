#!/usr/bin/env python3
"""Recover a trimmed Fonbet stream gap from immutable MinIO raw snapshots.

Run inside the collector container. Defaults to a read-only preview; pass
--apply to copy the missing archived envelopes into fonbet.raw.recovery.
"""

import argparse
import json
import os
from datetime import datetime, timedelta, timezone

import boto3
import redis

from streams import CG_EVENT_PROCESSOR, MessageEnvelope

STREAM_FONBET_RECOVERY = "fonbet.raw.recovery"


def stream_ms(stream_id: str) -> int:
    return int(str(stream_id).split("-", 1)[0])


def parse_time(value: str) -> datetime:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def list_gap_objects(s3, bucket: str, first_ms: int, last_done_ms: int):
    start = datetime.fromtimestamp(max(0, last_done_ms - 3000) / 1000, timezone.utc)
    end = datetime.fromtimestamp((first_ms + 3000) / 1000, timezone.utc)
    prefixes = set()
    day = start.date()
    while day <= end.date():
        prefixes.add(f"fonbet/tennis/{day.isoformat()}/")
        day += timedelta(days=1)

    candidates = []
    paginator = s3.get_paginator("list_objects_v2")
    for prefix in sorted(prefixes):
        for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
            for item in page.get("Contents", []):
                modified = item["LastModified"].astimezone(timezone.utc)
                if start - timedelta(seconds=2) <= modified <= end + timedelta(seconds=2):
                    candidates.append(item["Key"])

    recovered = []
    for key in candidates:
        response = s3.get_object(Bucket=bucket, Key=key)
        try:
            payload = json.loads(response["Body"].read())
        finally:
            response["Body"].close()
        if payload.get("page_type") != "live" or payload.get("sport_code") != "tennis":
            continue
        collected_at = parse_time(payload["collected_at"])
        collected_ms = int(collected_at.timestamp() * 1000)
        if last_done_ms < collected_ms < first_ms and payload.get("events"):
            payload["raw_s3_key"] = key
            digest = str(payload.get("content_hash") or "").removeprefix("sha256:")
            if not digest:
                continue
            envelope = MessageEnvelope(
                stream_name=STREAM_FONBET_RECOVERY,
                idempotency_key=f"snap_{digest[:16]}_{int(collected_at.timestamp())}",
                timestamp=collected_at,
                producer="minio-gap-recovery",
                payload=payload,
            )
            recovered.append((collected_ms, envelope))
    return [envelope for _, envelope in sorted(recovered, key=lambda item: item[0])]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="write missing archived messages to recovery stream")
    args = parser.parse_args()

    redis_client = redis.Redis.from_url(os.environ["REDIS_URL"], decode_responses=True)
    s3 = boto3.client(
        "s3",
        endpoint_url=os.getenv("MINIO_ENDPOINT", "http://minio:8000"),
        aws_access_key_id=os.environ["MINIO_ACCESS_KEY"],
        aws_secret_access_key=os.environ["MINIO_SECRET_KEY"],
        region_name="us-east-1",
    )
    bucket = os.getenv("MINIO_BUCKET_RAW", "raw-snapshots")

    stream_info = redis_client.xinfo_stream("fonbet.raw")
    first_entry = stream_info.get("first-entry")
    groups = {str(group["name"]): group for group in redis_client.xinfo_groups("fonbet.raw")}
    group = groups.get(CG_EVENT_PROCESSOR)
    if not first_entry or not group:
        raise SystemExit("Recovery not run: raw stream or durable history consumer group is missing.")

    first_id = str(first_entry[0])
    first_ms = stream_ms(first_id)
    last_done_ms = stream_ms(str(group.get("last-delivered-id") or "0-0"))
    pending = redis_client.xpending_range("fonbet.raw", CG_EVENT_PROCESSOR, min="-", max="+", count=1)
    if pending:
        pending_id = str(pending[0]["message_id"])
        last_done_ms = min(last_done_ms, stream_ms(pending_id))

    if last_done_ms == 0:
        raise SystemExit(
            "Recovery window is unbounded (consumer cursor is 0-0); set up a bounded archive replay before applying."
        )

    if last_done_ms >= first_ms:
        print(json.dumps({"status": "no_gap", "consumer_group": CG_EVENT_PROCESSOR,
                          "stream_length": stream_info.get("length"), "group_lag": group.get("lag") or 0}, indent=2))
        return

    envelopes = list_gap_objects(s3, bucket, first_ms, last_done_ms)
    report = {
        "status": "gap_found",
        "consumer_group": CG_EVENT_PROCESSOR,
        "stream_first_id": first_id,
        "consumer_last_id": group.get("last-delivered-id"),
        "candidate_archives": len(envelopes),
        "action": "published" if args.apply else "preview_only",
    }
    if args.apply:
        try:
            redis_client.xgroup_create(
                name=STREAM_FONBET_RECOVERY,
                groupname=CG_EVENT_PROCESSOR,
                id="0-0",
                mkstream=True,
            )
        except redis.ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise
        published = 0
        for envelope in envelopes:
            redis_client.xadd(STREAM_FONBET_RECOVERY, envelope.to_redis_dict())
            published += 1
        report["published"] = published
        report["recovery_stream_length"] = redis_client.xlen(STREAM_FONBET_RECOVERY)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()

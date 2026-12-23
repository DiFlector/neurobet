"""Small dependency-free Prometheus endpoint for live-ingest health."""

from __future__ import annotations

import asyncio
import threading
import time
from collections import defaultdict, deque


class WorkerTelemetry:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters = defaultdict(float)
        self._gauges = {}
        self._samples = defaultdict(lambda: deque(maxlen=20_000))
        self._maxima = defaultdict(float)
        self._started = time.time()

    def inc(self, name: str, amount: float = 1.0) -> None:
        with self._lock:
            self._counters[name] += amount

    def set(self, name: str, value: float) -> None:
        with self._lock:
            self._gauges[name] = float(value)

    def observe(self, name: str, seconds: float) -> None:
        with self._lock:
            value = max(0.0, float(seconds))
            self._samples[name].append(value)
            self._maxima[name] = max(self._maxima[name], value)

    @staticmethod
    def _histogram(name: str, values: list[float]) -> list[str]:
        if not values:
            return [f"{name}_count 0", f"{name}_sum 0"]
        lines = []
        for bound in (0.1, 0.25, 0.5, 1, 2, 5, 10, 30, 60, float("inf")):
            label = "+Inf" if bound == float("inf") else str(bound)
            count = len(values) if bound == float("inf") else sum(v <= bound for v in values)
            lines.append(f'{name}_bucket{{le="{label}"}} {count}')
        lines.extend((f"{name}_count {len(values)}", f"{name}_sum {sum(values):.6f}"))
        return lines

    def render(self) -> bytes:
        with self._lock:
            counters = dict(self._counters)
            gauges = dict(self._gauges)
            samples = {name: list(values) for name, values in self._samples.items()}
            maxima = dict(self._maxima)
        lines = [
            "# HELP neurobet_worker_uptime_seconds Worker process uptime.",
            "# TYPE neurobet_worker_uptime_seconds gauge",
            f"neurobet_worker_uptime_seconds {max(0.0, time.time() - self._started):.3f}",
        ]
        for name, value in sorted(counters.items()):
            lines.extend((f"# TYPE {name} counter", f"{name}_total {value:.0f}"))
        for name, value in sorted(gauges.items()):
            lines.extend((f"# TYPE {name} gauge", f"{name} {value:.6f}"))
        for name, value in sorted(maxima.items()):
            lines.extend((f"# TYPE {name}_max_seconds gauge", f"{name}_max_seconds {value:.6f}"))
        for name, values in sorted(samples.items()):
            lines.append(f"# TYPE {name} histogram")
            lines.extend(self._histogram(name, values))
        return ("\n".join(lines) + "\n").encode()


async def serve_metrics(telemetry: WorkerTelemetry, host: str = "0.0.0.0", port: int = 9108):
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            request = await asyncio.wait_for(reader.readline(), timeout=2)
            while await asyncio.wait_for(reader.readline(), timeout=2) not in (b"\r\n", b"\n", b""):
                pass
            if request.split(b" ")[1:2] == [b"/metrics"]:
                body = telemetry.render()
                status = b"200 OK"
                content_type = b"text/plain; version=0.0.4; charset=utf-8"
            else:
                body = b"not found\n"
                status = b"404 Not Found"
                content_type = b"text/plain; charset=utf-8"
            writer.write(b"HTTP/1.1 " + status + b"\r\nContent-Type: " + content_type +
                         b"\r\nContent-Length: " + str(len(body)).encode() +
                         b"\r\nConnection: close\r\n\r\n" + body)
            await writer.drain()
        except Exception:
            pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass

    return await asyncio.start_server(handle, host, port)

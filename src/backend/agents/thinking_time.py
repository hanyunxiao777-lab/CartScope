"""Meter only observed local reasoning deltas. Never log their content."""
import json
import time

import httpx


class ThinkingClock:
    def __init__(self, limit=300):
        self.limit = limit
        self.total = 0.0

    def start(self, request):
        self.started = time.monotonic()
        self.previous = None
        self.credit = 0.0
        self.normal = request.extensions["timeout"]["read"]
        self.ended = False

    def observe(self, delta, now):
        if delta.get("tool_calls") or delta.get("content"):
            self.ended = True
        if not self.ended and (delta.get("reasoning_content") or delta.get("reasoning")):
            if self.previous is not None:
                interval = now - self.previous
                if interval > self.normal:
                    raise httpx.ReadTimeout("Local reasoning stalled")
                extra = min(self.limit - self.credit, interval)
                self.credit += extra
                self.total += extra
            self.previous = now
        idle = now - (self.previous if self.previous is not None else self.started)
        if idle > self.normal or now - self.started - self.credit > self.normal:
            raise httpx.ReadTimeout("Local non-reasoning time exhausted")

    def wrap(self, response):
        if response.headers.get("content-type", "").startswith("text/event-stream"):
            response.stream = MeteredStream(response.stream, self)


class MeteredStream(httpx.SyncByteStream):
    def __init__(self, stream, clock):
        self.stream, self.clock = stream, clock

    def __iter__(self):
        pending = b""
        for chunk in self.stream:
            pending += chunk
            while b"\n" in pending:
                line, pending = pending.split(b"\n", 1)
                delta = {}
                if line.startswith(b"data:") and line[5:].strip() != b"[DONE]":
                    try:
                        delta = json.loads(line[5:])["choices"][0]["delta"] or {}
                    except (ValueError, KeyError, IndexError, TypeError):
                        pass
                self.clock.observe(delta, time.monotonic())
            yield chunk

    def close(self):
        self.stream.close()


def elapsed(model):
    client = getattr(model, "http_client", None)
    clock = getattr(client, "thinking_clock", None)
    return clock.total if isinstance(clock, ThinkingClock) else 0.0


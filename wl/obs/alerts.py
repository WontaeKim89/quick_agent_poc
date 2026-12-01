"""Error alerts. Port: Notifier.send(alert). Channels are added in yaml, one line each.

Sending never affects the user request: fire-and-forget, 3s timeout, failures only logged.
"""

from __future__ import annotations

import asyncio
import threading
import time
from dataclasses import dataclass, field
from typing import Protocol

from wl.obs.trace import make_http_client
from wl.pii import redact

LEVELS = {"WARNING": 30, "ERROR": 40, "CRITICAL": 50}


@dataclass(frozen=True)
class Alert:
    level: str
    title: str
    message: str
    env: str
    service: str
    trace_id: str | None = None
    fingerprint: str = ""
    trace_url: str | None = None
    repeats: int = 0

    def text(self) -> str:
        lines = [
            f"[{self.level}] {self.service} ({self.env}) {self.title}",
            self.message[:1500],
            f"trace_id: {self.trace_id or '-'}",
        ]
        if self.trace_url and self.trace_id:
            lines.append(self.trace_url.format(trace_id=self.trace_id))
        if self.repeats:
            lines.append(f"(+{self.repeats} more in dedup window)")
        return "\n".join(lines)


class Notifier(Protocol):
    min_level: str

    async def send(self, alert: Alert) -> None: ...


@dataclass
class SlackWebhook:
    webhook_url: str
    min_level: str = "ERROR"

    async def send(self, alert: Alert) -> None:
        async with make_http_client(timeout=3) as c:
            (await c.post(self.webhook_url, json={"text": alert.text()})).raise_for_status()


@dataclass
class TelegramBot:
    token: str
    chat_id: str
    min_level: str = "ERROR"
    api_base: str = "https://api.telegram.org"

    async def send(self, alert: Alert) -> None:
        async with make_http_client(timeout=3) as c:
            r = await c.post(
                f"{self.api_base}/bot{self.token}/sendMessage",
                json={"chat_id": self.chat_id, "text": alert.text()},
            )
            r.raise_for_status()


@dataclass
class ConsoleNotifier:
    min_level: str = "ERROR"
    sent: list[Alert] = field(default_factory=list)

    async def send(self, alert: Alert) -> None:
        self.sent.append(alert)
        print(alert.text(), flush=True)  # dev only: alerts must stay visible without a webhook


NOTIFIERS = {"slack": SlackWebhook, "telegram": TelegramBot, "console": ConsoleNotifier}


class AlertHub:
    def __init__(
        self,
        channels: list[Notifier],
        env: str,
        service: str,
        dedup_sec: int = 300,
        trace_url: str | None = None,
    ):
        self.channels, self.env, self.service = channels, env, service
        self.dedup_sec, self.trace_url = dedup_sec, trace_url
        self._last: dict[str, float] = {}
        self._suppressed: dict[str, int] = {}
        self._tasks: set[asyncio.Task] = set()

    @classmethod
    def from_config(cls, cfg: dict, env: str, service: str) -> "AlertHub":
        chans = []
        for c in cfg.get("channels") or []:
            c = dict(c)
            kind = c.pop("type")
            # A channel whose secret is not set in this env is skipped, not an error.
            if all(v not in ("", None) for v in c.values()):
                chans.append(NOTIFIERS[kind](**c))
        return cls(chans, env, service, cfg.get("dedup_window_sec", 300), cfg.get("trace_url"))

    def _admit(self, fp: str) -> int | None:
        now = time.monotonic()
        if fp and now - self._last.get(fp, -1e9) < self.dedup_sec:
            self._suppressed[fp] = self._suppressed.get(fp, 0) + 1
            return None
        self._last[fp] = now
        return self._suppressed.pop(fp, 0)

    def emit(self, level: str, title: str, message: str, trace_id: str | None, fingerprint: str):
        targets = [c for c in self.channels if LEVELS[level] >= LEVELS.get(c.min_level, 40)]
        if not targets or (repeats := self._admit(fingerprint)) is None:
            return
        alert = Alert(
            level,
            title,
            redact(message),
            self.env,
            self.service,
            trace_id,
            fingerprint,
            self.trace_url,
            repeats,
        )
        coro = self._send_all(targets, alert)
        try:
            task = asyncio.get_running_loop().create_task(coro)
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        except RuntimeError:
            threading.Thread(target=asyncio.run, args=(coro,), daemon=True).start()

    async def _send_all(self, targets: list[Notifier], alert: Alert) -> None:
        from wl.obs.log import get_logger

        for ch in targets:
            try:
                await asyncio.wait_for(ch.send(alert), timeout=3)
            except Exception as e:  # alert failure must never raise into the request
                get_logger(__name__).warning(
                    "alert.send_failed", channel=type(ch).__name__, error=repr(e), _no_alert=True
                )

    async def drain(self) -> None:
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)

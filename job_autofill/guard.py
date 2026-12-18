"""The loop guard: every application is guaranteed to end.

Recovery strategies, the navigator and hand-overs each have their own limits, but loops can still form
between them (the model keeps proposing the same click; you press Enter on the same hand-over again and
again; a page flips between two states). The guard watches the whole run and stops it – saving its state,
so the same command resumes later – when any of these happens:

  * time budget        the application has taken longer than ``max_minutes`` (time spent waiting for you
                       doesn't count)
  * repetition         the same action on the same page ``max_repeats`` times without progress
  * hand-overs         the same problem handed to you twice, or more than ``max_handovers`` in total
  * model budget       more than ``max_model_calls`` model requests (protects free quotas from runaway loops)
  * no reply           you didn't answer a hand-over / question within ``human_timeout`` seconds
  * stop requested     ``agent.stop()`` from your code, a STOP file in the runs folder, Telegram /stop, Ctrl+C
"""
from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable


class Stopped(BaseException):
    """Raised inside the run when the guard decides it must end. ``reason`` says why (shown to you).
    A BaseException on purpose: the many `except Exception` recovery paths must not swallow it."""

    def __init__(self, reason: str, status: str = "stopped"):
        super().__init__(reason)
        self.reason = reason
        self.status = status


@dataclass
class GuardLimits:
    max_minutes: float = 25.0
    max_repeats: int = 4
    max_handovers: int = 5
    max_model_calls: int = 60
    human_timeout: float = 30 * 60      # seconds to wait for you before pausing the application


@dataclass
class LoopGuard:
    limits: GuardLimits = field(default_factory=GuardLimits)
    stop_file: Path | None = None
    started: float = field(default_factory=time.monotonic)
    started_wall: float = field(default_factory=time.time)
    waiting: float = 0.0                 # seconds spent waiting for you (excluded from the time budget)
    actions: dict = field(default_factory=dict)       # (page signature, action) → count
    handovers: list = field(default_factory=list)     # normalised hand-over keys
    model_calls: int = 0
    _stop_reason: str | None = None
    _stop_event: asyncio.Event | None = None

    # ------------------------------------------------------------ stopping from outside
    def request_stop(self, reason: str = "stopped at your request") -> None:
        self._stop_reason = reason
        if self._stop_event is not None:
            self._stop_event.set()

    def stop_requested(self) -> str | None:
        if self._stop_reason:
            return self._stop_reason
        if self.stop_file is not None:
            try:
                if self.stop_file.exists() and self.stop_file.stat().st_mtime >= self.started_wall - 1:
                    return f"stopped: {self.stop_file.name} file found"
            except OSError:
                pass
        return None

    # ------------------------------------------------------------ checks
    def elapsed_minutes(self) -> float:
        return (time.monotonic() - self.started - self.waiting) / 60

    def check(self) -> None:
        """Called at every step. Raises Stopped when the run must end."""
        why = self.stop_requested()
        if why:
            raise Stopped(why)
        if self.elapsed_minutes() > self.limits.max_minutes:
            raise Stopped(f"time limit reached ({self.limits.max_minutes:g} min of work on this application)",
                          "needs_human")
        if self.model_calls > self.limits.max_model_calls:
            raise Stopped(f"model budget reached ({self.limits.max_model_calls} requests) – probably a loop",
                          "needs_human")

    def note_action(self, page_sig: Any, action: str) -> None:
        """Record an action (a click, a navigator decision). The same one repeating on an unchanged page is a loop."""
        key = (page_sig, _norm(action))
        n = self.actions.get(key, 0) + 1
        self.actions[key] = n
        if n > self.limits.max_repeats:
            raise Stopped(f"stuck in a loop: {action[:80]!r} tried {n - 1} times on the same page without progress",
                          "needs_human")

    def handover_key(self, reason: str, page_sig: Any = "") -> str:
        return f"{hash(page_sig) if page_sig else ''}|" + _norm(reason)[:120]

    def allow_handover(self, reason: str, page_sig: Any = "") -> None:
        """Raises Stopped when this exact problem was already handed to you, or too many were."""
        key = self.handover_key(reason, page_sig)
        here = key.split("|")[0]
        similar = [k for k in self.handovers if k == key or (k.split("|")[0] == here and
                                                              _similar(k.split("|", 1)[1], key.split("|", 1)[1]))]
        if similar:
            raise Stopped("this was already handed to you and it's still not resolved: " + reason[:150], "needs_human")
        if len(self.handovers) >= self.limits.max_handovers:
            raise Stopped(f"needed your help {len(self.handovers)} times already – stopping so you can look at it "
                          f"properly", "needs_human")
        self.handovers.append(key)

    # ------------------------------------------------------------ waiting for you
    async def wait_for_human(self, awaitable: Awaitable[Any], what: str = "your reply") -> Any:
        """Await your answer with a timeout; the time is excluded from the work-time budget.
        Also ends early if a stop is requested meanwhile."""
        t0 = time.monotonic()
        if self._stop_event is None:
            self._stop_event = asyncio.Event()
        task = asyncio.ensure_future(awaitable)

        async def stop_watch():
            while not self._stop_event.is_set():
                if self.stop_requested():           # also notices a STOP file created while waiting
                    return
                try:
                    await asyncio.wait_for(self._stop_event.wait(), 1.0)
                except asyncio.TimeoutError:
                    pass
        stopper = asyncio.ensure_future(stop_watch())
        try:
            done, _ = await asyncio.wait({task, stopper}, timeout=self.limits.human_timeout,
                                         return_when=asyncio.FIRST_COMPLETED)
            if task in done:
                return task.result()
            if stopper in done:
                raise Stopped(self.stop_requested() or "stopped at your request")
            raise Stopped(f"no reply within {self.limits.human_timeout / 60:g} min while waiting for {what} – "
                          f"paused; run the same command again to carry on", "needs_human")
        finally:
            for t in (task, stopper):
                if not t.done():
                    t.cancel()
            self.waiting += time.monotonic() - t0

    def summary(self) -> dict:
        return {"minutes": round(self.elapsed_minutes(), 1), "waiting_minutes": round(self.waiting / 60, 1),
                "handovers": len(self.handovers), "model_calls": self.model_calls,
                "max_repeat": max(self.actions.values(), default=0)}


def _norm(s: str) -> str:
    s = re.sub(r"\d+", "#", (s or "").lower())
    return re.sub(r"[^a-z# ]+", " ", s).strip()


def _similar(a: str, b: str) -> bool:
    wa, wb = set(a.split()), set(b.split())
    if not wa or not wb:
        return a == b
    return len(wa & wb) / max(len(wa | wb), 1) >= 0.6


def count_model_calls(engine: Any, guard_ref: list) -> None:
    """Count every model request the agent makes, whatever the engine (wraps the instance's complete_json once)."""
    if getattr(engine, "_guard_counted", False):
        return
    inner = engine.complete_json

    async def counted(*a, **kw):
        g = guard_ref[0]
        if g is not None:
            g.model_calls += 1
        return await inner(*a, **kw)

    try:
        engine.complete_json = counted
        engine._guard_counted = True
    except Exception:
        pass

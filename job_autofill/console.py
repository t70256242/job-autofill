"""One shared, cancellable terminal reader.

`input()` blocks the whole program (the browser freezes too), and a thread stuck in `input()` can't be
cancelled – if your phone answers a question first, that thread would swallow the next line you type.
So one daemon thread owns stdin and hands each line to whichever prompt is waiting; a new prompt drops
lines typed before it appeared; a prompt can be cancelled cleanly when another channel answers.
"""
from __future__ import annotations

import asyncio
import sys
import threading


class Console:
    def __init__(self) -> None:
        self._queue: asyncio.Queue[str | None] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._script = None            # scripted input (tests, or driving the agent from other code)

    def script(self, *lines: str) -> None:
        """Answer the next prompts with these lines instead of the keyboard (then '' = Enter)."""
        self._script = iter(lines)

    def _ensure(self) -> asyncio.Queue:
        loop = asyncio.get_running_loop()
        with self._lock:
            if self._queue is None or self._loop is not loop:
                self._loop, self._queue = loop, asyncio.Queue()
                if self._thread is None or not self._thread.is_alive():
                    self._thread = threading.Thread(target=self._pump, name="job-autofill-stdin", daemon=True)
                    self._thread.start()
        return self._queue

    def _pump(self) -> None:
        while True:
            try:
                line = sys.stdin.readline()
            except Exception:
                line = ""
            loop, q = self._loop, self._queue
            if loop is not None and q is not None and not loop.is_closed():
                try:
                    loop.call_soon_threadsafe(q.put_nowait, line.rstrip("\r\n") if line else None)
                except RuntimeError:
                    pass
            if not line:            # EOF (stdin closed / not a terminal): stop reading
                return

    async def readline(self, prompt: str = "", *, flush: bool = True) -> str:
        """Print ``prompt`` and wait for a line. Cancellable. Raises EOFError if stdin is closed."""
        if self._script is not None:
            if prompt:
                print(prompt, end="", flush=True)
            line = next(self._script, "")
            print(line)
            return line
        q = self._ensure()
        if flush:
            while not q.empty():     # lines typed before this question appeared don't answer it
                q.get_nowait()
        if prompt:
            print(prompt, end="", flush=True)
        line = await q.get()
        if line is None:
            raise EOFError("no terminal input available")
        return line


console = Console()


async def read(prompt: str = "") -> str:
    return (await console.readline(prompt)).strip()

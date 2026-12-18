"""Asking you for answers the agent can't work out itself – in the terminal by default.

Plug in your own (a GUI dialog, a Telegram/Slack bot, a web form…) by passing any function that takes a
``Question`` and returns the answer (or ``None`` to skip), sync or async:

    async def my_ask(q: Question):
        return await my_ui.prompt(q.text, choices=q.options)

    ApplicationAgent(profile, engine, ask=my_ask)
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

from .textmatch import is_placeholder


@dataclass
class Question:
    text: str                                 # the form's question
    kind: str                                 # text | textarea | select | radio | checkbox | checkbox_group | combobox | file | code | confirm
    options: list[str] = field(default_factory=list)
    required: bool = False
    note: str = ""                            # why the agent couldn't answer it itself
    can_save: bool = True                     # offer to reuse this answer on future forms
    multiple: bool = False


@dataclass
class Reply:
    value: Any                                # str | list[str] | bool | None
    save: bool = False                        # reuse automatically next time


CONTROL_HINT = "   (:skip = skip this job and move on · :pause = pause it, resume later)"


def control(text: str, where: str = "") -> None:
    """':skip' / ':pause' typed at any prompt end the current application (BaseException, never swallowed)."""
    from .guard import Stopped
    t = (text or "").strip().lower()
    if t in (":skip", ":skip-job", ":skipjob", ":next"):
        raise Stopped("skipped by you" + (f" ({where})" if where else "") + " – moving on", "skipped")
    if t in (":pause", ":stop", ":quit"):
        raise Stopped("paused by you – progress saved; run the same command again to carry on", "paused")


async def _read(prompt: str) -> str:
    # one shared, cancellable reader (console.py): the browser keeps running while you type, and a question
    # answered from your phone doesn't leave a reader behind that eats your next line
    from .console import read
    line = await read(prompt)        # EOFError = no terminal: the caller lets another channel (phone) answer
    control(line, "at a question")
    return line


async def terminal_ask(q: Question) -> Reply | None:
    """Ask in the terminal. Enter on its own skips the question."""
    opts = [o for o in q.options if o and not is_placeholder(o)]
    print("\n" + "─" * 70)
    print(f"❓ {q.text}" + ("   (required)" if q.required else ""))
    if q.note:
        print(f"   ({q.note[:300]})" if q.note.startswith(("English:", "in English")) else
              f"   (I couldn't answer this myself: {q.note[:150]})")
    print(CONTROL_HINT)

    if q.kind == "code":
        raw = await _read("   Type the code here (or press Enter to type it in the browser yourself): ")
        return Reply(raw.replace(" ", "")) if raw else None

    if q.kind == "confirm":                      # a yes/no decision, default No
        raw = (await _read("   [y/N]: ")).lower()
        return Reply(raw in ("y", "yes"))

    if q.kind == "file":
        raw = await _read("   Path of the file to upload (Enter to skip): ")
        return Reply(raw.strip('"').strip("'")) if raw else None

    if q.kind == "checkbox":
        raw = (await _read("   Tick it? [y/n, Enter to skip]: ")).lower()
        if raw not in ("y", "yes", "n", "no"):
            return None
        value: Any = raw in ("y", "yes")
    elif opts:
        for i, o in enumerate(opts, 1):
            print(f"   {i:>2}) {o}")
        many = q.kind == "checkbox_group" or q.multiple
        hint = "number(s), comma-separated" if many else "a number"
        raw = await _read(f"   Choose {hint}, or type your own answer (Enter to skip): ")
        if not raw:
            return None
        picks = [p.strip() for p in raw.split(",")]
        if all(p.isdigit() and 1 <= int(p) <= len(opts) for p in picks):
            chosen = [opts[int(p) - 1] for p in picks]
            value = chosen if many else chosen[0]
        else:
            value = [raw] if q.kind == "checkbox_group" else raw
    elif q.kind in ("textarea", "richtext"):
        print("   Type your answer. Finish with an empty line (or just press Enter now to skip):")
        lines = []
        while True:
            from .console import console
            line = await console.readline("   > ", flush=False)   # keep pasted multi-line text
            control(line, "at a question")
            if not line.strip():
                break
            lines.append(line.rstrip())
        if not lines:
            return None
        value = "\n".join(lines)
    else:
        raw = await _read("   > ")
        if not raw:
            return None
        value = raw

    save = False
    if q.can_save:
        save = (await _read("   Use this answer automatically next time? [y/N]: ")).lower() in ("y", "yes")
    return Reply(value, save)


async def call_ask(ask, q: Question) -> Reply | None:
    """Run any ask function (sync or async, returning a value or a Reply) and normalise the result."""
    if ask is None:
        return None
    r = ask(q)
    if asyncio.iscoroutine(r) or isinstance(r, asyncio.Future):
        r = await r
    if r is None or isinstance(r, Reply):
        return r if (r is None or r.value not in (None, "", [])) else None
    return Reply(r) if r not in ("", []) else None

"""The one-stop entry point for using job_autofill from other code.

    from job_autofill import AutoFill

    async with AutoFill("profile.yaml") as af:            # settings, model routing, notifications from the profile
        result = await af.apply("https://jobs.example.com/123")
        print(result.status, result.message)

    # synchronous code
    result = AutoFill("profile.yaml").apply_sync(url)

    # several jobs, with a callback for every event (progress bars, logging, a UI)
    af = AutoFill("profile.yaml", on_event=lambda e: print(e["phase"], e["what"]))
    results = await af.apply_many(urls)

Everything the command line does goes through this class, so your code and the CLI behave the same.
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any, Callable, Iterable

from .agent import ApplicationAgent, ApplicationResult
from .llm import AnswerEngine, ClaudeAnswerEngine, NoLLMEngine, OllamaEngine, OpenAICompatibleEngine
from .profile import Profile

TERMINAL_STATUSES = {"submitted", "submitted_unverified", "already_submitted", "already_applied", "job_closed"}


def load_env(profile_path: str | Path | None = None, extra: str | Path | None = None) -> list[str]:
    """Load .env from the working folder, the profile's folder and ``extra`` (existing variables win)."""
    from .routing import load_dotenv
    loaded: list[str] = []
    seen = set()
    for p in (Path(".env"), Path(profile_path).resolve().parent / ".env" if profile_path else None,
              Path(extra) if extra else None):
        if p is not None and p.resolve() not in seen:
            seen.add(p.resolve())
            loaded += load_dotenv(p)
    return loaded


def engine_from_settings(profile: Profile | None, *, engine: str | None = None, model: str | None = None,
                         fast: str | list | None = None, route: str | None = None, ollama_host: str | None = None,
                         vision_model: str | None = None, num_ctx: int | None = None, timeout: float | None = None,
                         base_url: str | None = None, runs_dir: str | Path = "runs",
                         log: Callable[[str], None] = print) -> tuple[AnswerEngine, list[str]]:
    """The answering engine described by `settings:` in profile.yaml, with any argument overriding it.
    Returns (engine, notes for you – e.g. a missing API key)."""
    st = (profile.get("settings") if profile else None) or {}
    kind = engine or st.get("engine") or "ollama"
    model = model or st.get("model") or os.environ.get("JOB_AUTOFILL_MODEL")
    notes: list[str] = []
    if kind == "claude":
        return ClaudeAnswerEngine(model=model or "claude-sonnet-5-5"), notes
    if kind == "openai":
        return OpenAICompatibleEngine(model=model, base_url=base_url or st.get("base_url"),
                                      api_key=os.environ.get("OPENAI_API_KEY")), notes
    local: AnswerEngine | None = None
    if kind == "ollama":
        local = OllamaEngine(model=model or "qwen2.5:7b", host=ollama_host or st.get("ollama_host"),
                             vision_model=vision_model or st.get("vision_model"),
                             num_ctx=num_ctx or int(st.get("num_ctx") or 8192),
                             first_token_timeout=timeout or float(st.get("timeout") or 300),
                             fallback_to_installed=not model, log=log)
    fast = fast if fast is not None else st.get("fast")
    if not fast:
        return local or NoLLMEngine(), notes
    from .routing import build_router
    eng, notes = build_router(local, fast=fast, route=route or st.get("route") or "fast_first", profile=profile,
                              status_path=Path(runs_dir) / "llm_status.json", fast_models=st.get("fast_models"),
                              log=log)
    return eng or NoLLMEngine(), notes


class AutoFill:
    """Apply to jobs from your own code. Reads everything it can from profile.yaml and .env; any keyword
    argument overrides it.

    profile      path to profile.yaml, or a Profile
    engine       an AnswerEngine (default: from settings – local Ollama, optionally Groq first)
    notify       True = channels from `notify:` in profile.yaml; a list like ["telegram"]; a Notifier; False = off
    interactive  ask in the terminal (default True when there is one); False for servers / scheduled jobs
    on_event     called with every event dict {job, t, phase, what, …}
    log          where progress lines go (default print; pass a logger's .info, or lambda m: None)
    **agent_options  anything ApplicationAgent accepts: headless, auto_submit, max_minutes, human_timeout, …
    """

    def __init__(self, profile: str | Path | Profile = "profile.yaml", *, engine: AnswerEngine | None = None,
                 notify: Any = True, interactive: bool | None = None, on_event: Callable[[dict], Any] | None = None,
                 log: Callable[[str], None] = print, env_file: str | Path | None = None, **agent_options: Any):
        prof_path = None if isinstance(profile, Profile) else Path(profile)
        load_env(prof_path or (profile.path if isinstance(profile, Profile) else None), env_file)
        self.profile = profile if isinstance(profile, Profile) else Profile.load(profile)
        self.log = log
        self.notes: list[str] = []
        st = self.profile.get("settings") or {}
        if engine is None:
            engine, notes = engine_from_settings(self.profile, runs_dir=agent_options.get("runs_dir", "runs"), log=log)
            self.notes += notes
        self.engine = engine
        self.notifier = self._make_notifier(notify)
        if interactive is None:
            import sys
            interactive = bool(getattr(sys.stdin, "isatty", lambda: False)())
        opts = dict(
            auto_submit=bool(st.get("auto_submit", False)),
            max_minutes=float(st.get("max_minutes", 25)),
            max_handovers=int(st.get("max_handovers", 5)),
            human_timeout=float(st.get("human_timeout", 30)) * 60,
        )
        opts.update(agent_options)
        if not interactive:
            opts.setdefault("ask_in_terminal", False)
            opts.setdefault("confirm_submit", None)
            opts.setdefault("on_human_needed", None)
        self.agent = ApplicationAgent(self.profile, self.engine, notifier=self.notifier, on_event=on_event, log=log,
                                      **opts)
        if not interactive:
            # no terminal: only your own ask function (if you passed one) and the phone answer questions
            user_ask = agent_options.get("ask")
            self.agent._ask_terminal = user_ask
            self.agent.ask = self.agent._ask_any if (user_ask is not None or self.notifier is not None) else None
            if "confirm_submit" not in agent_options:
                self.agent.confirm_submit = None
            if "on_human_needed" not in agent_options:
                self.agent.on_human_needed = None
        for n in self.notes:
            log(f"! {n}")

    def _make_notifier(self, notify: Any):
        if notify is False or notify is None:
            return None
        from .notify import Notifier, notifier_from_settings
        if isinstance(notify, Notifier):
            return notify
        settings = dict(self.profile.get("notify") or {})
        if isinstance(notify, (list, tuple, str)):
            settings["channels"] = list(notify) if not isinstance(notify, str) else [notify]
        if not settings.get("channels"):
            return None
        n, notes = notifier_from_settings(settings, log=self.log)
        self.notes += notes
        return n

    # ------------------------------------------------------------------ running
    async def __aenter__(self) -> "AutoFill":
        await self.agent.start()
        return self

    async def __aexit__(self, *exc) -> None:
        await self.close()

    async def apply(self, url: str, **kwargs: Any) -> ApplicationResult:
        """One application (cv=, cover_letter=, job_description=, company= override per job).
        On Windows the computer is kept awake meanwhile (settings.keep_awake: false to turn off)."""
        from .ops import keep_awake
        with keep_awake(bool((self.profile.get("settings") or {}).get("keep_awake", True))):
            return await self.agent.apply(url, **kwargs)

    async def apply_many(self, urls: Iterable[str], *, pause_between: float = 5.0,
                         stop_when: Callable[[ApplicationResult], bool] | None = None) -> list[ApplicationResult]:
        """Several jobs in turn. A job that fails doesn't stop the batch; ``stop_when(result)`` can.
        A stop request (STOP file, /stop, af.stop()) ends the batch after the current job."""
        out = []
        for i, url in enumerate(u.strip() for u in urls if u and u.strip() and not u.strip().startswith("#")):
            if i:
                await asyncio.sleep(pause_between)
            try:
                r = await self.apply(url)
            except Exception as e:
                from .llm import _describe
                r = ApplicationResult(url=url, status="failed", message=_describe(e))
            out.append(r)
            if r.status == "skipped":
                self.log(f"⏭ skipped {url} – on to the next job")
                continue
            if (stop_when and stop_when(r)) or r.status in ("paused", "stopped"):
                break                     # pause / Ctrl+C / STOP / /stop: the rest of the batch waits too
        return out

    def apply_sync(self, url: str, **kwargs: Any) -> ApplicationResult:
        async def run():
            async with self:
                return await self.apply(url, **kwargs)
        return asyncio.run(run())

    def apply_many_sync(self, urls: Iterable[str], **kwargs: Any) -> list[ApplicationResult]:
        async def run():
            async with self:
                return await self.apply_many(urls, **kwargs)
        return asyncio.run(run())

    def stop(self, reason: str = "stopped at your request") -> None:
        """Stop the running application at the next safe point (thread-safe to call from a signal handler)."""
        self.agent.stop(reason)

    async def check(self) -> dict:
        """Quick health check: model routes reachable, notifications working, profile issues."""
        report: dict = {"profile_issues": [str(i) for i in self.profile.validate()], "notes": list(self.notes)}
        try:
            data = await self.engine.complete_json("Reply in JSON.", 'Reply with {"ok": true}.',
                                                   {"type": "object", "properties": {"ok": {"type": "boolean"}},
                                                    "required": ["ok"]})
            report["model"] = {"ok": bool(data.get("ok")), "route": getattr(self.engine, "last_route", None)}
        except Exception as e:
            from .llm import _describe
            report["model"] = {"ok": False, "error": _describe(e)}
        if self.notifier is not None:
            sent = await self.notifier.send("✅ job_autofill test notification")
            report["notify"] = {"ok": sent is not None}
        return report

    async def close(self) -> None:
        await self.agent.close()
        for thing in (self.notifier, self.engine):
            closer = getattr(thing, "close", None) or getattr(thing, "aclose", None)
            if closer:
                try:
                    await closer()
                except Exception:
                    pass

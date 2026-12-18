"""Command line:  python -m job_autofill apply URL --profile profile.yaml"""
from __future__ import annotations

import argparse
import sys
import asyncio
import json
from pathlib import Path

from .profile import Profile


def build_engine(args, profile: Profile | None = None, quiet: bool = False):
    """Engine/model from: command-line flags → `settings:` in profile.yaml → environment → defaults
    (the same logic your own code gets from job_autofill.api.engine_from_settings)."""
    from .api import engine_from_settings, load_env
    load_env(getattr(args, "profile", None))
    eng, notes = engine_from_settings(
        profile, engine=getattr(args, "engine", None), model=getattr(args, "model", None),
        fast=getattr(args, "fast", None), route=getattr(args, "route", None),
        ollama_host=getattr(args, "ollama_host", None), vision_model=getattr(args, "vision_model", None),
        num_ctx=getattr(args, "num_ctx", None), timeout=getattr(args, "timeout", None),
        base_url=getattr(args, "base_url", None), runs_dir=getattr(args, "runs_dir", None) or "runs")
    if not quiet:
        for n in notes:
            print(f"! {n}")
    return eng


async def run_check(args) -> None:
    import time
    from .fields import Field
    from .llm import JobContext, _describe
    prof_for_settings = Profile.load(args.profile) if Path(args.profile).exists() else None
    args.engine, args.base_url = "ollama", None
    eng = build_engine(args, prof_for_settings)
    slow = False
    from . import __version__
    print(f"job_autofill {__version__}")
    check_setup(prof_for_settings)
    print()
    from .routing import RouterEngine
    router_used = isinstance(eng, RouterEngine)
    if router_used:
        await check_routes(eng, prof_for_settings)
        router, eng = eng, eng.local
        if eng is None:
            await router.aclose()
            return
    try:
        await eng.check()
        print(f"✓ Ollama reachable at {eng.host}; model(s) pulled")
        print(f"  model: {eng.model}")
        if "thinking" in await eng.capabilities(eng.model):
            print(f"  {eng.model} is a 'thinking' model – thinking is switched off for form answers")
        t0 = time.monotonic()
        data = await eng.complete_json("You answer in JSON.", 'Reply with {"ok": true, "city": "London"}.',
                                       {"type": "object", "properties": {"ok": {"type": "boolean"}, "city": {"type": "string"}},
                                        "required": ["ok", "city"]})
        st = eng.last_stats
        print(f"✓ tiny answer in {time.monotonic() - t0:.0f}s (loading the model {st.get('load_s')}s): {data}")
        for m in await eng.gpu_report():
            where = ("fully on the GPU" if m["gpu_pct"] >= 99 else
                     "entirely on the CPU (slow)" if m["gpu_pct"] == 0 else f"{m['gpu_pct']}% on the GPU, rest on the CPU (slow)")
            print(f"  {m['name']}: {m['size_gb']} GB in memory, {where}")
            slow |= m["gpu_pct"] < 90
        t0 = time.monotonic()
        await eng.complete_json("You answer in JSON.", 'Reply with {"ok": true, "city": "Leeds"}.',
                                {"type": "object", "properties": {"ok": {"type": "boolean"}, "city": {"type": "string"}},
                                 "required": ["ok", "city"]})
        print(f"✓ same answer with the model already loaded: {time.monotonic() - t0:.0f}s")

        if Path(args.profile).exists():
            prof = Profile.load(args.profile)
            ctx = JobContext(title="Data Scientist", description="Data Scientist role, London, hybrid. Python, ML, recommender systems.")
            tests = [("short question (lean prompt)", "text", "Are you available to work in Central London 3 days per week?"),
                     ("open question (full CV)", "textarea", "Why do you want to work at Beamery?")]
            for name, kind, q in tests:
                field = Field(id="q1", kind=kind, label=q, frame=None, raw={"id": "q1", "required": True, "type": kind})
                t0 = time.monotonic()
                ans = (await eng.answer([field], prof, ctx)).get("q1")
                st = eng.last_stats
                took = time.monotonic() - t0
                slow |= took > 90
                val = (ans.value if ans else None)
                print(f"✓ {name}: {took:.0f}s, {st.get('prompt_tokens')} prompt tokens → {str(val)[:90]!r}")
        if slow and router_used:
            print("\n· Your local model is slow, but it's only the fallback: answers come from the hosted route first.")
        elif slow:
            print("\n! Your model is too slow for comfortable use. Options, fastest first:\n"
                  "    --model qwen2.5:3b     (small, fast; fine for short answers)\n"
                  "    --model qwen2.5:7b     (good balance – usually fits a 6-8 GB GPU)\n"
                  "    --num-ctx 4096         (smaller memory use; long CVs get trimmed)\n"
                  "  and close other apps using the GPU. Re-run check to compare.")
        else:
            print("All good.")
    except Exception as e:
        print(f"✗ {_describe(e)}")
        for m in await eng.gpu_report():
            print(f"  {m['name']}: {m['size_gb']} GB in memory, {m['gpu_pct']}% on the GPU")
        raise SystemExit(1)
    finally:
        await eng.aclose()


async def check_routes(router, profile) -> None:
    """One tiny request to each hosted route: is the key accepted, how fast is it, how much quota is left."""
    import time
    from .llm import _describe
    from .routing import Redactor
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}, "city": {"type": "string"}},
              "required": ["ok", "city"]}
    print("Routes, in order: " + " → ".join(r.name for r in router.routes))
    for r in router.routes:
        if not r.remote:
            continue
        rest = router.book.resting(r.name)
        if rest:
            print(f"  {r.name}: resting until {rest.get('until_local')} – {rest.get('reason', '')[:100]}")
        t0 = time.monotonic()
        try:
            data = await r.engine.complete_json("You answer in JSON.", 'Reply with {"ok": true, "city": "London"}.', schema)
            left = await r.engine.requests_left()
            print(f"✓ {r.name} ({r.engine.last_model}): {time.monotonic() - t0:.1f}s → {data}" + (f"; {left}" if left else ""))
            router.book.clear(r.name)
        except Exception as e:
            print(f"✗ {r.name}: {_describe(e)}")
    if profile is not None and any(r.remote and not router.book.resting(r.name) for r in router.routes):
        from .fields import Field
        from .llm import JobContext
        ctx = JobContext(title="Data Scientist", description="Data Scientist role, London, hybrid. Python, ML.")
        for name, kind, q in (("short question", "text", "Are you available to work in Central London 3 days per week?"),
                              ("open question (full CV)", "textarea", "Why do you want to work at Beamery?")):
            f = Field(id="q1", kind=kind, label=q, frame=None, raw={"id": "q1", "required": True, "type": kind})
            t0 = time.monotonic()
            try:
                ans = (await router.answer([f], profile, ctx)).get("q1")
                print(f"✓ {name} via {getattr(router, 'last_route', '?')}: {time.monotonic() - t0:.1f}s → "
                      f"{str(ans.value if ans else None)[:90]!r}")
            except Exception as e:
                print(f"✗ {name}: {_describe(e)}")
    if profile is not None:
        red = Redactor(profile)
        sample = profile.document_text("cv")[:600] + "\n" + str(profile.get("personal.email") or "")
        hidden = sorted(red.values)
        print(f"  Kept on your computer (replaced by placeholders before sending): {', '.join(hidden) or 'nothing set'}")
        leaks = [k for k, v in red.values.items() if v and v.lower() in red.redact(sample).lower()]
        print("  ✓ check: none of them appear in a redacted sample of your CV" if not leaks else
              f"  ! still visible after redaction: {leaks} – please report this")


def check_setup(profile) -> None:
    """Profile problems and phone-notification status (shown by `check`)."""
    if profile is None:
        print("Profile: not found – create one with `python -m job_autofill config init`")
        return
    issues = profile.validate()
    print("\nProfile: " + ("✓ no problems found" if not issues else f"{len(issues)} thing(s) to look at"))
    for i in issues[:15]:
        print(f"  {i}")
    import os
    from .api import load_env
    load_env(getattr(profile, "path", None))
    chans = [c for c, ok in (("Telegram", os.environ.get("TELEGRAM_BOT_TOKEN") and os.environ.get("TELEGRAM_CHAT_ID")),
                             ("ntfy", os.environ.get("NTFY_TOPIC"))) if ok]
    print("Phone notifications: " + (", ".join(chans) + " set up (test: python -m job_autofill notify test)"
                                     if chans else "not set up (python -m job_autofill notify setup)"))


def main() -> None:
    from . import __version__
    ap = argparse.ArgumentParser(prog="job_autofill", description="Fill job application forms from your profile.")
    ap.add_argument("--version", action="version", version=f"job_autofill {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--profile", default="profile.yaml")
        p.add_argument("--engine", choices=["ollama", "claude", "openai", "none"], default=None,
                       help="default: settings.engine in profile.yaml, else ollama")
        p.add_argument("--model", help="model name (default: settings.model in profile.yaml, else qwen2.5:7b or any installed model)")
        p.add_argument("--vision-model", help="ollama vision model for reading unfamiliar pages, e.g. qwen2.5vl:7b")
        p.add_argument("--ollama-host", help="default http://localhost:11434 or $OLLAMA_HOST")
        p.add_argument("--num-ctx", type=int, default=None, help="ollama context window (default 8192; bigger = slower)")
        p.add_argument("--timeout", type=float, default=None, help="seconds to wait for the model to start answering (default 300)")
        p.add_argument("--base-url", help="for --engine openai (LM Studio, vLLM, ...)")
        p.add_argument("--fast", help="hosted models to try before the local one: groq, openrouter, or 'groq,openrouter' "
                                      "(default: settings.fast; keys from .env). 'none' = local only")
        p.add_argument("--route", choices=["fast_first", "local_first", "local_only"], default=None,
                       help="order of the routes (default: settings.route, else fast_first)")
        p.add_argument("--auto-submit", action="store_true", help="submit without asking (skips if required gaps)")
        p.add_argument("--force", action="store_true", help="apply even if this job is already recorded as submitted")
        p.add_argument("--no-ask", action="store_true",
                       help="don't ask in the terminal for missing answers / codes – just flag them")
        p.add_argument("--headless", action="store_true")
        p.add_argument("--chrome", action="store_true", help="use your installed Google Chrome")
        p.add_argument("--browser-profile", default="./.browser-profile", help="persistent browser data dir")
        p.add_argument("--memory-dir", default="site_memory", help="where per-site learning is stored")
        p.add_argument("--cv")
        p.add_argument("--cover-letter")
        p.add_argument("--notify", help="phone notifications: telegram, ntfy (default: notify.channels in profile.yaml)")
        p.add_argument("--no-notify", action="store_true", help="no phone notifications this time")
        p.add_argument("--max-minutes", type=float, default=None, help="work-time limit per application (default 25)")
        p.add_argument("--human-timeout", type=float, default=None,
                       help="minutes to wait for your reply before pausing (default 30)")

    a = sub.add_parser("apply", help="apply to one job URL")
    a.add_argument("url")
    common(a)
    b = sub.add_parser("batch", help="apply to every URL in a text file (one per line)")
    b.add_argument("file")
    common(b)
    i = sub.add_parser("init-profile", help="draft profile.yaml from the CV in your documents folder")
    i.add_argument("--out", default="profile.yaml")
    i.add_argument("--documents", default="documents")
    i.add_argument("--engine", choices=["ollama", "claude", "openai", "none"], default="ollama")
    i.add_argument("--model")
    i.add_argument("--ollama-host")
    i.add_argument("--base-url")
    i.add_argument("--vision-model")
    i.add_argument("--num-ctx", type=int, default=None)
    i.add_argument("--timeout", type=float, default=None)
    i.add_argument("--force", action="store_true", help="overwrite an existing profile.yaml")
    i.add_argument("--fast", help="hosted model to read the CV (groq / openrouter); contact details are blanked out")
    i.add_argument("--route", default=None)
    d = sub.add_parser("docs", help="show which documents are found and how much text was read")
    d.add_argument("--profile", default="profile.yaml")
    d.add_argument("--show-text", action="store_true")
    c = sub.add_parser("check", help="test Ollama end to end: reachable, models pulled, and real answers in time")
    c.add_argument("--model", default=None)
    c.add_argument("--vision-model")
    c.add_argument("--ollama-host")
    c.add_argument("--num-ctx", type=int, default=None)
    c.add_argument("--timeout", type=float, default=None)
    c.add_argument("--profile", default="profile.yaml", help="also time a realistic question with your profile + CV")
    c.add_argument("--fast", help="check these hosted routes too (default: settings.fast)")
    c.add_argument("--route", default=None)
    cf = sub.add_parser("config", help="read / change profile.yaml from the command line")
    cf.add_argument("action", choices=["show", "get", "set", "unset", "set-doc", "validate", "init", "keys", "secret"])
    cf.add_argument("key", nargs="?")
    cf.add_argument("value", nargs="?")
    cf.add_argument("--profile", default="profile.yaml")
    nt = sub.add_parser("notify", help="set up / test phone notifications")
    nt.add_argument("action", choices=["setup", "test"])
    nt.add_argument("--ntfy", action="store_true", help="set up ntfy instead of Telegram")
    nt.add_argument("--profile", default="profile.yaml")
    cl = sub.add_parser("cleanup", help="free disk space: delete screenshots/pages of old runs and old logs")
    cl.add_argument("--older-than", type=float, default=30, help="days (default 30)")
    cl.add_argument("--runs-dir", default="runs")
    cl.add_argument("--dry-run", action="store_true", help="only show what would be deleted")
    args = ap.parse_args()

    if args.cmd == "cleanup":
        from .ops import cleanup
        r = cleanup(args.runs_dir, args.older_than, dry_run=args.dry_run)
        verb = "would delete" if args.dry_run else "deleted"
        print(f"{verb} {len(r['removed'])} file(s), {r['bytes'] / 1e6:.1f} MB from runs older than "
              f"{args.older_than:g} days (your application records and saved progress are kept)")
        for f in r["removed"][:20]:
            print("  " + f)
        if len(r["removed"]) > 20:
            print(f"  … and {len(r['removed']) - 20} more")
        return

    if args.cmd == "check":
        asyncio.run(run_check(args))
        return

    if args.cmd == "init-profile":
        from .profile_builder import draft_profile, write_profile
        out_dir = Path(args.out).resolve().parent

        async def init():
            engine = build_engine(args)
            data, notes = await draft_profile(args.documents, engine, profile_dir=out_dir)
            if hasattr(engine, "aclose"):
                await engine.aclose()
            return data, notes
        data, notes = asyncio.run(init())
        path = write_profile(data, args.out, force=args.force)
        print(f"Wrote {path}")
        for k, v in data["documents"].items():
            print(f"  found {k:16} {v}")
        for n in notes:
            print(f"  ! {n}")
        if path.name != Path(args.out).name:
            print(f"  ({args.out} already exists, so I didn't overwrite it – compare and copy what you need,"
                  " or rerun with --force)")
        return

    if args.cmd == "docs":
        prof = Profile.load(args.profile)
        print(f"Documents folder: {prof.documents_dir}")
        print(prof.describe_documents())
        if args.show_text:
            for key in ("cv", "cover_letter"):
                t = prof.document_text(key)
                if t:
                    print(f"\n----- {key} -----\n{t[:3000]}{'...' if len(t) > 3000 else ''}")
        return

    if args.cmd == "config":
        from .cli_tools import run_config
        sys.exit(run_config(args))
    if args.cmd == "notify":
        from .cli_tools import run_notify
        sys.exit(asyncio.run(run_notify(args)))

    from .api import AutoFill
    from .config import ConfigError
    try:
        profile = Profile.load(args.profile)
    except ConfigError as e:
        print(f"✗ {e}")
        sys.exit(2)
    for issue in profile.validate():
        if issue.level == "error":
            print(f"  {issue}")
    engine = build_engine(args, profile)
    urls = [args.url] if args.cmd == "apply" else [
        u.strip() for u in Path(args.file).read_text().splitlines() if u.strip() and not u.startswith("#")]
    opts = dict(auto_submit=args.auto_submit or bool((profile.get("settings") or {}).get("auto_submit")),
                headless=args.headless, browser_channel="chrome" if args.chrome else None,
                user_data_dir=args.browser_profile, memory_dir=args.memory_dir,
                ask_in_terminal=not args.no_ask, allow_resubmit=args.force)
    if args.max_minutes:
        opts["max_minutes"] = args.max_minutes
    if args.human_timeout:
        opts["human_timeout"] = args.human_timeout * 60
    notify = False if args.no_notify else ([n.strip() for n in args.notify.split(",")] if args.notify else True)
    if (profile.get("settings") or {}).get("log_file", True):
        from .ops import DailyLog
        opts["log"] = DailyLog(Path("runs") / "logs")
        opts["log"](f"\n===== job_autofill {__import__('job_autofill').__version__} · {args.cmd} · "
                    f"{len(urls)} job(s) =====")
    af = AutoFill(profile, engine=engine, notify=notify, interactive=True, **opts)
    if af.notifier is not None:
        print("· notifications: " + ", ".join(c.name for c in getattr(af.notifier, "channels", [af.notifier])))

    async def run():
        out = []
        async with af:
            results = await af.apply_many(urls, pause_between=3) if len(urls) > 1 else \
                [await af.apply(urls[0], cv=args.cv, cover_letter=args.cover_letter)]
            for url, r in zip(urls, results):
                out.append({"url": url, "status": r.status, "ats": r.ats, "message": r.message,
                            "evidence": r.evidence, "fixed": sum(1 for x in r.recoveries if x["ok"]),
                            "human_interventions": r.human_interventions, "guard": r.guard,
                            "report": r.report_path, "needs_review": [x.question for x in r.needs_review]})
        print(json.dumps(out, indent=2, ensure_ascii=False))
        if len(out) > 1:
            icon = {"submitted": "✅", "skipped": "⏭", "paused": "⏸", "job_closed": "🚫", "already_applied": "↺",
                    "already_submitted": "↺", "failed": "✗", "stopped": "⏹"}
            print("\nSummary:")
            for o in out:
                print(f"  {icon.get(o['status'], '•')} {o['status']:<20} {o['url']}")
            print("  (run the same command again to carry on with paused / unfinished ones)")

    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        print("\n⏹ stopped (Ctrl+C). Progress is saved – run the same command again to carry on.")
        sys.exit(130)


if __name__ == "__main__":
    main()

"""`python -m job_autofill config …` and `python -m job_autofill notify …`."""
from __future__ import annotations

import asyncio
import secrets
from pathlib import Path

import yaml

from .config import KNOWN_KEYS, ConfigError, coerce, set_secret
from .profile import Profile


def run_config(args) -> int:
    path = Path(args.profile)
    if args.action == "keys":
        for k, v in KNOWN_KEYS.items():
            print(f"{k:38} {v}")
        return 0
    if args.action == "init":
        if path.exists():
            print(f"{path} already exists – `config validate` checks it; `init-profile` drafts one from your CV")
            return 1
        p = Profile.create(path)
        p.save(backup=False)
        print(f"✓ created {path}. Next: `config set personal.first_name …` (or edit it), then `config validate`.\n"
              f"  Tip: `python -m job_autofill init-profile --out {path.stem}.draft.yaml` drafts it from your CV.")
        return 0
    if args.action == "secret":
        if not args.key or args.value is None:
            print("usage: config secret NAME VALUE   e.g. config secret GROQ_API_KEY gsk_…")
            return 2
        env = set_secret(args.key, args.value, path.resolve().parent / ".env")
        print(f"✓ {args.key} saved in {env} (not in profile.yaml)")
        return 0
    try:
        p = Profile.load(path)
    except ConfigError as e:
        print(f"✗ {e}")
        return 2
    if args.action == "show":
        print(yaml.safe_dump(p.data, sort_keys=False, allow_unicode=True))
        return 0
    if args.action == "get":
        v = p.get(args.key) if args.key else None
        print(yaml.safe_dump(v, allow_unicode=True).strip() if not isinstance(v, str) else v)
        return 0 if v is not None else 1
    if args.action == "set":
        if not args.key or args.value is None:
            print("usage: config set KEY VALUE   e.g. config set eligibility.requires_sponsorship false")
            return 2
        if args.key.split(".")[0] not in {k.split(".")[0] for k in KNOWN_KEYS}:
            print(f"! {args.key.split('.')[0]!r} isn't a section the agent reads (see `config keys`) – saved anyway")
        if any(w in args.key.lower() for w in ("api_key", "token", "secret", "password")):
            print("✗ secrets go in .env: use `config secret NAME VALUE`")
            return 2
        p.set(args.key, coerce(args.value))
        p.save()
        print(f"✓ {args.key} = {p.get(args.key)!r}")
        return 0
    if args.action == "unset":
        ok = p.unset(args.key or "")
        if ok:
            p.save()
        print("✓ removed" if ok else "not set")
        return 0 if ok else 1
    if args.action == "set-doc":
        if not args.key or args.value is None:
            print("usage: config set-doc KIND PATH   (KIND: cv, cover_letter, transcript, portfolio, certificate, "
                  "references, signature_image; PATH 'none' unpins)")
            return 2
        try:
            full = p.set_document(args.key, None if args.value.lower() == "none" else args.value)
        except (FileNotFoundError, ValueError) as e:
            print(f"✗ {e}")
            return 2
        p.save()
        print(f"✓ {args.key}: {full}" if full else f"✓ {args.key} unpinned (found automatically in {p.documents_dir})")
        return 0
    if args.action == "validate":
        issues = p.validate()
        for i in issues:
            print(i)
        errors = [i for i in issues if i.level == "error"]
        print("✓ no problems" if not issues else f"{len(errors)} error(s), {len(issues) - len(errors)} other note(s)")
        return 1 if errors else 0
    return 2


async def _read(prompt: str) -> str:
    from .console import read
    return await read(prompt)


async def run_notify(args) -> int:
    from .api import load_env
    from .notify import NtfyNotifier, NotifySettings, TelegramNotifier, notifier_from_settings
    load_env(args.profile)
    env = Path(args.profile).resolve().parent / ".env"
    if args.action == "setup" and args.ntfy:
        topic = "job-autofill-" + secrets.token_urlsafe(18).replace("_", "").replace("-", "")[:22].lower()
        set_secret("NTFY_TOPIC", topic, env)
        n = NtfyNotifier(topic)
        await n.send("✅ job_autofill is connected\nYou'll get a notification here whenever it needs you.")
        await n._http.aclose()
        _enable_channel(args.profile, "ntfy")
        print(f"✓ ntfy topic saved in {env}: {topic}\n"
              f"  Install the ntfy app, tap +, and subscribe to that topic – a test message is waiting.\n"
              f"  Anyone who knows the topic can read it, so don't share it.")
        return 0
    if args.action == "setup":
        print("Telegram setup (free, about 2 minutes):\n"
              "  1. In Telegram, open @BotFather, send /newbot, pick any name and username.\n"
              "  2. BotFather replies with a token like 123456789:AA… – paste it here.")
        token = (await _read("Bot token: ")).strip()
        if not token:
            return 1
        tg = TelegramNotifier(token, 0, NotifySettings())
        try:
            me = await tg._call("getMe")
        except RuntimeError as e:
            print(f"✗ Telegram didn't accept that token ({e}) – copy it again from @BotFather")
            await tg.close()
            return 1
        except Exception as e:
            print(f"✗ couldn't reach Telegram ({type(e).__name__}: {e}). Check the internet connection, and any "
                  f"VPN, proxy or antivirus web filter, then run setup again.")
            await tg.close()
            return 1
        print(f"  3. Now open https://t.me/{me['username']} and press Start (or send it any message). Waiting…")
        try:
            chat = await tg.find_chat_id(wait=180)
        except RuntimeError as e:
            print(f"✗ Telegram refused ({e})")
            chat = None
        finally:
            await tg.close()
        if not chat:
            print("✗ no message arrived within 3 minutes – run setup again")
            return 1
        set_secret("TELEGRAM_BOT_TOKEN", token, env)
        set_secret("TELEGRAM_CHAT_ID", chat, env)
        remote = (await _read("Optional – your remote-desktop link, e.g. https://remotedesktop.google.com/access "
                              "(Enter to skip): ")).strip()
        _enable_channel(args.profile, "telegram", remote)
        print(f"✓ saved in {env} and enabled in {args.profile}. Sending a test – tap a button on your phone…")
        args.action = "test"
    if args.action == "test":
        prof = Profile.load(args.profile) if Path(args.profile).exists() else None
        n, notes = notifier_from_settings((prof.get("notify") if prof else None) or {"channels": ["telegram"]})
        for note in notes:
            print(f"! {note}")
        if n is None:
            return 1
        from .ask import Question
        if n.two_way:
            try:
                r = await asyncio.wait_for(n.ask(Question("Test: does this work?", "select", ["Yes 👍", "No"])), 120)
                print(f"✓ two-way works – you tapped {r.value if r else 'Skip'}")
            except asyncio.TimeoutError:
                print("! sent, but no tap within 2 minutes (the message should be on your phone)")
        else:
            await n.send("✅ job_autofill test notification")
            print("✓ sent – check your phone")
        await n.close()
        return 0
    return 2


def _enable_channel(profile_path: str, channel: str, remote_url: str = "") -> None:
    path = Path(profile_path)
    if not path.exists():
        print(f"  (no {path} yet – add `notify: {{channels: [{channel}]}}` to it later)")
        return
    p = Profile.load(path)
    chans = list((p.get("notify") or {}).get("channels") or [])
    if channel not in chans:
        chans.append(channel)
    p.set("notify.channels", chans)
    if remote_url:
        p.set("notify.remote_url", remote_url)
    p.save()

"""Phone notifications when the agent needs you – with a screenshot, the reason, links, and a way to answer.

Channels
  TelegramNotifier   two-way, free, private bot chat: screenshot + buttons (Done / Stop / options / Submit),
                     text replies answer questions and emailed codes. Recommended.
  NtfyNotifier       one-way push via ntfy.sh (no account): screenshot + "open job" / "remote desktop" links.
                     You still answer in the terminal (or over remote desktop).
  CallbackNotifier   your own function – e.g. send an SMS with Twilio, a Slack message, an email.
  MultiNotifier      several at once; the first channel to answer wins.

Any channel failing (no network, bad token) is logged once and never stops an application.

"Link to intervene": the browser runs on your computer, so the message carries (a) the job's address and
(b) your remote-desktop link if you set one (``notify.remote_url`` – e.g. Chrome Remote Desktop,
https://remotedesktop.google.com/access), which opens your computer's screen on the phone.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import secrets
import time
from dataclasses import dataclass
from typing import Any, Callable

from .ask import Question, Reply


@dataclass
class NotifySettings:
    remote_url: str = ""                 # your remote-desktop link, added as a button to hand-overs
    screenshots: bool = True             # attach a screenshot (it shows what's on the form – personal data)
    events: tuple = ("human", "question", "approve", "result")
    download_dir: str = "documents/received"   # files you send to the bot for upload questions land here


class Notifier:
    """Base class: every method is optional for a channel; failures never break the application."""
    two_way = False
    name = "notifier"

    def __init__(self, settings: NotifySettings | None = None, log: Callable[[str], None] = print):
        self.settings = settings or NotifySettings()
        self.log = log
        self._warned = False

    def _fail(self, e: Exception) -> None:
        if not self._warned:
            self._warned = True
            self.log(f"  ⚠ {self.name} notification failed ({type(e).__name__}: {str(e)[:120]}) – carrying on")

    async def send(self, text: str, *, photo: bytes | None = None, url: str = "", buttons: list | None = None) -> Any:
        return None

    async def human_needed(self, reason: str, url: str, shot: bytes | None) -> str:
        """Tell you; two-way channels return 'done' / 'stop' when you tap. One-way ones never return
        (the terminal, or the reply timeout, decides)."""
        if "human" in self.settings.events:
            await self.send(f"✋ Help needed\n{reason}", photo=shot if self.settings.screenshots else None, url=url)
        await asyncio.Event().wait()
        return "done"

    async def ask(self, q: Question, url: str = "") -> Reply | None:
        if "question" in self.settings.events:
            opts = "\n".join(f"{i}) {o}" for i, o in enumerate(q.options[:20], 1))
            await self.send(f"❓ {q.text}" + (f"\n{opts}" if opts else "") + "\n(answer in the terminal)", url=url)
        await asyncio.Event().wait()
        return None

    async def approve(self, summary: str, url: str, shot: bytes | None) -> bool:
        if "approve" in self.settings.events:
            await self.send(f"📝 Ready to submit\n{summary}\n(approve in the terminal)",
                            photo=shot if self.settings.screenshots else None, url=url)
        await asyncio.Event().wait()
        return False

    async def result(self, status: str, message: str, url: str = "", shot: bytes | None = None) -> None:
        if "result" in self.settings.events:
            icon = {"submitted": "✅", "submitted_unverified": "⚠️", "job_closed": "🚫", "already_submitted": "⏭",
                    "already_applied": "⏭"}.get(status, "ℹ️")
            await self.send(f"{icon} {status}\n{message[:600]}", url=url)

    async def close(self) -> None:
        return None


def _safe(coro_fn):
    """Decorator: channel errors are logged once, never raised."""
    async def wrapper(self, *a, **kw):
        try:
            return await coro_fn(self, *a, **kw)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            self._fail(e)
            return None
    return wrapper


# ============================================================================ Telegram (two-way)
class TelegramNotifier(Notifier):
    """A private chat with your own bot. Only messages from ``chat_id`` are accepted.

    Set up once: `python -m job_autofill notify setup` (creates TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID in .env).
    Commands you can send any time: /stop (end the current application, progress saved), /status."""
    two_way = True
    name = "Telegram"
    API = "https://api.telegram.org"

    def __init__(self, token: str, chat_id: str | int, settings: NotifySettings | None = None, *,
                 log: Callable[[str], None] = print, api_base: str | None = None, transport: Any = None,
                 on_stop: Callable[[], Any] | None = None, status: Callable[[], str] | None = None):
        super().__init__(settings, log)
        import httpx
        self.token = token
        self.chat_id = str(chat_id)
        self.base = f"{(api_base or self.API).rstrip('/')}/bot{token}"
        self._http = httpx.AsyncClient(timeout=httpx.Timeout(70, connect=15), transport=transport)
        self._offset: int | None = None
        self._waiters: dict[str, asyncio.Future] = {}      # nonce → future (button taps)
        self._text_waiter: tuple[str, asyncio.Future] | None = None   # the open question that takes text replies
        self._poller: asyncio.Task | None = None
        self.on_stop = on_stop
        self.status = status

    # ------------------------------------------------------------------ low level
    # reading calls are safe to repeat; a send is only repeated when it can't have reached Telegram
    _REPEATABLE = {"getUpdates", "getMe", "getFile", "answerCallbackQuery", "editMessageReplyMarkup"}

    async def _call(self, method: str, **params) -> Any:
        """One Bot API call. Dropped connections (common on Windows, VPNs, antivirus, flaky Wi-Fi: the server
        or something in between closes an idle connection) are retried with a short wait instead of failing."""
        import httpx
        delays = (1, 3, 8)
        for attempt in range(len(delays) + 1):
            try:
                r = await self._http.post(f"{self.base}/{method}", json=params)
                break
            except (httpx.ConnectError, httpx.ConnectTimeout) as e:      # never reached Telegram: always safe
                err = e
            except (httpx.ReadError, httpx.RemoteProtocolError, httpx.ReadTimeout, httpx.WriteError) as e:
                if method not in self._REPEATABLE:
                    raise
                err = e
            if attempt == len(delays):
                raise err
            await asyncio.sleep(delays[attempt])
        data = r.json()
        if not data.get("ok"):
            raise RuntimeError(f"{method}: {data.get('description', r.status_code)}")
        return data["result"]

    def _keyboard(self, buttons: list | None, url: str = "") -> dict | None:
        rows: list[list[dict]] = []
        for row in buttons or []:
            rows.append([{"text": t[:60], "callback_data": d[:64]} for t, d in row])
        links = []
        if url and url.startswith("http"):
            links.append({"text": "🔗 Job page", "url": url})
        if self.settings.remote_url:
            links.append({"text": "🖥 Remote desktop", "url": self.settings.remote_url})
        if links:
            rows.append(links)
        return {"inline_keyboard": rows} if rows else None

    @_safe
    async def send(self, text: str, *, photo: bytes | None = None, url: str = "", buttons: list | None = None):
        kb = self._keyboard(buttons, url)
        if photo:
            files = {"photo": ("screen.png", photo, "image/png")}
            data = {"chat_id": self.chat_id, "caption": text[:1000]}
            if kb:
                data["reply_markup"] = json.dumps(kb)
            r = await self._http.post(f"{self.base}/sendPhoto", data=data, files=files)
            res = r.json()
            if not res.get("ok"):          # e.g. photo too large: fall back to text
                photo = None
            else:
                return res["result"]
        params: dict = {"chat_id": self.chat_id, "text": text[:4000], "disable_web_page_preview": True}
        if kb:
            params["reply_markup"] = kb
        return await self._call("sendMessage", **params)

    def _start_polling(self) -> None:
        if self._poller is None or self._poller.done():
            self._poller = asyncio.ensure_future(self._poll())

    async def _poll(self) -> None:
        backoff = 2
        while True:
            try:
                params = {"timeout": 50, "allowed_updates": ["message", "callback_query"]}
                if self._offset is not None:
                    params["offset"] = self._offset
                updates = await self._call("getUpdates", **params)
                backoff = 2
                for u in updates:
                    self._offset = u["update_id"] + 1
                    await self._handle(u)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self._fail(e)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 60)

    async def _handle(self, u: dict) -> None:
        if "callback_query" in u:
            cq = u["callback_query"]
            if str(cq.get("message", {}).get("chat", {}).get("id")) != self.chat_id:
                return                                    # someone else found the bot: ignore
            data = cq.get("data", "")
            try:
                await self._call("answerCallbackQuery", callback_query_id=cq["id"], text="✓")
            except Exception:
                pass
            nonce, _, value = data.partition(":")
            fut = self._waiters.pop(nonce, None)
            if fut and not fut.done():
                try:                                     # remove the buttons so an old message can't be tapped again
                    await self._call("editMessageReplyMarkup", chat_id=self.chat_id,
                                     message_id=cq["message"]["message_id"], reply_markup={"inline_keyboard": []})
                except Exception:
                    pass
                if not fut.done():
                    fut.set_result(value)
            return
        msg = u.get("message") or {}
        if str(msg.get("chat", {}).get("id")) != self.chat_id:
            return
        text = (msg.get("text") or "").strip()
        if text.lower() in ("/stop", "stop"):
            if self.on_stop:
                self.on_stop()
            for fut in list(self._waiters.values()):
                if not fut.done():
                    fut.set_result("stop")
            if self._text_waiter and not self._text_waiter[1].done():
                self._text_waiter[1].set_result("/stop")
            await self.send("⏹ Stopping the current application (progress saved).")
            return
        if text.lower() == "/status":
            await self.send(self.status() if self.status else "running")
            return
        if self._text_waiter and not self._text_waiter[1].done():
            doc = msg.get("document")
            if doc:          # a file sent from the phone (transcript, certificate…) for an upload question
                self._text_waiter[1].set_result({"file_id": doc["file_id"], "name": doc.get("file_name") or "file"})
            elif text:
                self._text_waiter[1].set_result(text)

    async def _wait_button(self, nonce: str) -> str:
        fut = asyncio.get_running_loop().create_future()
        self._waiters[nonce] = fut
        self._start_polling()
        try:
            return await fut
        finally:
            self._waiters.pop(nonce, None)

    # ------------------------------------------------------------------ the three interactions
    async def human_needed(self, reason: str, url: str, shot: bytes | None) -> str:
        n = secrets.token_hex(3)
        sent = await self.send(f"✋ Help needed\n{reason}\n\nFix it in the browser (remote desktop link below), then tap Done.",
                               photo=shot if self.settings.screenshots else None, url=url,
                               buttons=[[("✅ Done", f"{n}:done")], self._control_row(n)])
        if sent is None:                      # channel down: let the terminal / timeout decide
            await asyncio.Event().wait()
        v = await self._wait_button(n)
        return {"skipjob": "skip", "pause": "pause", "stop": "pause"}.get(v, v)

    @staticmethod
    def _control_row(n: str) -> list:
        """On every message that needs you: skip this job (move on) or pause it (resume later)."""
        return [("⏭ Skip this job", f"{n}:skipjob"), ("⏸ Pause", f"{n}:pause")]

    async def ask(self, q: Question, url: str = "") -> Reply | None:
        n = secrets.token_hex(3)
        lines = [f"❓ {q.text}"]
        if q.note:
            lines.append(f"({q.note})")
        buttons: list = []
        opts = list(q.options or [])
        if q.kind == "confirm":
            buttons = [[("Yes", f"{n}:y"), ("No", f"{n}:n")]]
        elif opts and not q.multiple and len(opts) <= 12:
            buttons = [[(o[:40], f"{n}:{i}")] for i, o in enumerate(opts)]
        elif opts:
            lines += [f"{i}) {o}" for i, o in enumerate(opts[:40], 1)]
            lines.append("Reply with number(s), comma-separated.")
        if q.kind == "code":
            lines.append("Reply with the code from the email.")
        elif q.kind == "file":
            lines.append("Send the file here (📎 → File), reply with its path on your computer, or tap Skip.")
        elif not buttons or q.kind in ("text", "textarea"):
            lines.append("Reply with your answer.")
        buttons.append([("Skip question", f"{n}:__skip")])
        buttons.append(self._control_row(n))
        sent = await self.send("\n".join(lines), url=url, buttons=buttons)
        if sent is None:
            await asyncio.Event().wait()
        loop = asyncio.get_running_loop()
        text_fut = loop.create_future()
        self._text_waiter = (n, text_fut)
        button = asyncio.ensure_future(self._wait_button(n))
        try:
            done, _ = await asyncio.wait({button, text_fut}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            if not button.done():
                button.cancel()
            self._text_waiter = None
        if button in done:
            v = button.result()
            if v in ("skipjob", "pause", "stop"):
                return Reply("__skipjob" if v == "skipjob" else "__pause")    # the agent ends the application
            if v == "__skip":
                return None
            if q.kind == "confirm":
                return Reply(v == "y")
            return Reply(opts[int(v)] if v.isdigit() and int(v) < len(opts) else v)
        text = text_fut.result()
        if text == "/stop":
            return Reply("__pause")
        if isinstance(text, dict):                       # a document: download it next to your other documents
            path = await self._download(text["file_id"], text["name"])
            return Reply(str(path)) if path else None
        if text == "/stop":
            return None
        if opts and re.fullmatch(r"\s*\d+(\s*,\s*\d+)*\s*", text):
            picks = [opts[int(x) - 1] for x in re.findall(r"\d+", text) if 0 < int(x) <= len(opts)]
            if picks:
                return Reply(picks if q.multiple else picks[0])
        return Reply(text)

    async def approve(self, summary: str, url: str, shot: bytes | None) -> bool:
        n = secrets.token_hex(3)
        sent = await self.send(f"📝 Ready to submit\n{summary}",
                               photo=shot if self.settings.screenshots else None, url=url,
                               buttons=[[("🚀 Submit", f"{n}:yes"), ("✋ Don't submit", f"{n}:no")],
                                        self._control_row(n)])
        if sent is None:
            await asyncio.Event().wait()
        v = await self._wait_button(n)
        if v in ("skipjob", "pause", "stop"):
            return "skip" if v == "skipjob" else "pause"
        return v == "yes"

    async def _download(self, file_id: str, name: str):
        """Bot downloads are limited to 20 MB by Telegram."""
        from pathlib import Path
        try:
            info = await self._call("getFile", file_id=file_id)
            base = self.base.replace("/bot", "/file/bot", 1)
            r = await self._http.get(f"{base}/{info['file_path']}")
            r.raise_for_status()
            folder = Path(self.settings.download_dir)
            folder.mkdir(parents=True, exist_ok=True)
            safe = re.sub(r"[^\w.\- ]+", "_", name).strip() or "file"
            path = folder / safe
            path.write_bytes(r.content)
            await self.send(f"📎 received {safe} ({len(r.content) // 1024} KB) – uploading it")
            return path.resolve()
        except Exception as e:
            self._fail(e)
            await self.send(f"✗ couldn't download that file ({str(e)[:80]}) – reply with its path instead")
            return None

    async def close(self) -> None:
        """Stop polling and close the connection – bounded, so shutting down can never hang a batch."""
        if self._poller:
            self._poller.cancel()
            try:
                await asyncio.wait_for(asyncio.shield(self._poller), 5)
            except BaseException:
                pass
        try:
            await asyncio.wait_for(self._http.aclose(), 5)
        except BaseException:
            pass

    # ------------------------------------------------------------------ setup helpers
    async def find_chat_id(self, wait: float = 120) -> str | None:
        """After you send any message to the bot, return your chat id."""
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            try:
                ups = await self._call("getUpdates", timeout=10, allowed_updates=["message"],
                                       **({"offset": self._offset} if self._offset else {}))
            except RuntimeError:
                raise                       # Telegram said no (bad token, webhook set…) – retrying won't help
            except Exception as e:          # the network still failing after retries: keep waiting, don't crash
                self.log(f"  (connection to Telegram dropped: {type(e).__name__} – still waiting…)")
                await asyncio.sleep(3)
                continue
            for u in ups:
                self._offset = u["update_id"] + 1
                chat = (u.get("message") or {}).get("chat") or {}
                if chat.get("id"):
                    return str(chat["id"])
        return None


# ============================================================================ ntfy (one-way push)
class NtfyNotifier(Notifier):
    """Push notifications through ntfy (https://ntfy.sh, free, no account; install the ntfy app and subscribe to
    your topic). Anyone who knows the topic name can read it – use the long random one `notify setup` makes."""
    name = "ntfy"

    def __init__(self, topic: str, server: str = "https://ntfy.sh", settings: NotifySettings | None = None, *,
                 token: str | None = None, log: Callable[[str], None] = print, transport: Any = None):
        super().__init__(settings, log)
        import httpx
        self.url = f"{server.rstrip('/')}/{topic}"
        self.token = token
        self._http = httpx.AsyncClient(timeout=30, transport=transport)

    @staticmethod
    def _h(v: str) -> str:
        """Header values: ASCII as-is, anything else RFC 2047-encoded (as ntfy's docs describe)."""
        v = v.replace("\n", " ").strip()[:250]
        try:
            v.encode("ascii")
            return v
        except UnicodeEncodeError:
            return "=?UTF-8?B?" + base64.b64encode(v.encode()).decode() + "?="

    @_safe
    async def send(self, text: str, *, photo: bytes | None = None, url: str = "", buttons: list | None = None):
        title, _, body = text.partition("\n")
        headers = {"Title": self._h(title), "Priority": "high", "Tags": "briefcase"}
        if url:
            headers["Click"] = url
        actions = []
        if url:
            actions.append(f"view, Open job, {url}")
        if self.settings.remote_url:
            actions.append(f"view, Remote desktop, {self.settings.remote_url}")
        if actions:
            headers["Actions"] = "; ".join(actions[:3])
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if photo:
            headers.update({"Filename": "screen.png", "Message": self._h(body or title)})
            r = await self._http.put(self.url, content=photo, headers=headers)
        else:
            r = await self._http.post(self.url, content=(body or title).encode(), headers=headers)
        r.raise_for_status()
        return True


# ============================================================================ your own function
class CallbackNotifier(Notifier):
    """``fn(notice: dict)`` receives {"kind", "text", "url", "screenshot" (bytes or None)} – send it anywhere
    (Twilio SMS, Slack, email…). Optional ``ask_fn(notice) -> str | None`` makes it two-way."""
    name = "callback"

    def __init__(self, fn: Callable[[dict], Any], ask_fn: Callable[[dict], Any] | None = None,
                 settings: NotifySettings | None = None, log: Callable[[str], None] = print):
        super().__init__(settings, log)
        self.fn, self.ask_fn = fn, ask_fn
        self.two_way = ask_fn is not None

    async def _emit(self, kind: str, text: str, url: str = "", photo: bytes | None = None, **extra) -> Any:
        r = self.fn({"kind": kind, "text": text, "url": url, "screenshot": photo, **extra})
        return await r if asyncio.iscoroutine(r) else r

    @_safe
    async def send(self, text: str, *, photo: bytes | None = None, url: str = "", buttons: list | None = None):
        return await self._emit("message", text, url, photo)

    async def human_needed(self, reason: str, url: str, shot: bytes | None) -> str:
        await _quiet(self._emit("human", reason, url, shot if self.settings.screenshots else None), self)
        if self.ask_fn:
            r = await _quiet(_maybe(self.ask_fn({"kind": "human", "text": reason, "url": url})), self)
            return "stop" if str(r or "").lower() == "stop" else "done"
        await asyncio.Event().wait()
        return "done"

    async def ask(self, q: Question, url: str = "") -> Reply | None:
        if not self.ask_fn:
            return await super().ask(q, url)
        r = await _quiet(_maybe(self.ask_fn({"kind": "question", "text": q.text, "options": q.options,
                                             "question_kind": q.kind, "url": url})), self)
        return Reply(r) if r not in (None, "") else None

    async def approve(self, summary: str, url: str, shot: bytes | None) -> bool:
        if not self.ask_fn:
            return await super().approve(summary, url, shot)
        r = await _quiet(_maybe(self.ask_fn({"kind": "approve", "text": summary, "url": url, "screenshot": shot})), self)
        return str(r).lower() in ("y", "yes", "true", "submit")

    @_safe
    async def result(self, status: str, message: str, url: str = "", shot: bytes | None = None) -> None:
        await self._emit("result", message, url, None, status=status)


async def _maybe(x):
    return await x if asyncio.iscoroutine(x) else x


async def _quiet(coro, ch: Notifier):
    try:
        return await coro
    except asyncio.CancelledError:
        raise
    except Exception as e:
        ch._fail(e)
        return None


# ============================================================================ several channels
class MultiNotifier(Notifier):
    name = "notifications"

    def __init__(self, channels: list[Notifier]):
        super().__init__(channels[0].settings if channels else None, channels[0].log if channels else print)
        self.channels = channels
        self.two_way = any(c.two_way for c in channels)

    async def _first(self, calls):
        tasks = [asyncio.ensure_future(c) for c in calls]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            return next(iter(done)).result()
        finally:
            for t in tasks:
                if not t.done():
                    t.cancel()

    async def send(self, text, **kw):
        await asyncio.gather(*(c.send(text, **kw) for c in self.channels), return_exceptions=True)

    async def human_needed(self, reason, url, shot):
        return await self._first([c.human_needed(reason, url, shot) for c in self.channels])

    async def ask(self, q, url=""):
        return await self._first([c.ask(q, url) for c in self.channels])

    async def approve(self, summary, url, shot):
        return await self._first([c.approve(summary, url, shot) for c in self.channels])

    async def result(self, status, message, url="", shot=None):
        await asyncio.gather(*(c.result(status, message, url, shot) for c in self.channels), return_exceptions=True)

    async def close(self):
        for c in self.channels:
            await c.close()


# ============================================================================ from settings
def notifier_from_settings(settings: dict | None, *, log: Callable[[str], None] = print,
                           on_stop: Callable[[], Any] | None = None) -> tuple[Notifier | None, list[str]]:
    """Build the notifier from profile.yaml `notify:` + environment (.env). Returns (notifier, notes for you).

        notify:
          channels: [telegram]          # telegram, ntfy (or both)
          remote_url: https://remotedesktop.google.com/access
          screenshots: true
          events: [human, question, approve, result]
    Secrets come from the environment: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, NTFY_TOPIC, NTFY_TOKEN, NTFY_SERVER."""
    settings = settings or {}
    names = settings.get("channels") or []
    if isinstance(names, str):
        names = [n.strip() for n in names.split(",")]
    ns = NotifySettings(remote_url=settings.get("remote_url") or os.environ.get("REMOTE_DESKTOP_URL", ""),
                        screenshots=bool(settings.get("screenshots", True)),
                        events=tuple(settings.get("events") or NotifySettings.events),
                        download_dir=settings.get("download_dir") or NotifySettings.download_dir)
    chans: list[Notifier] = []
    notes: list[str] = []
    for n in names:
        n = n.lower().strip()
        if n == "telegram":
            tok, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
            if tok and chat:
                chans.append(TelegramNotifier(tok, chat, ns, log=log, on_stop=on_stop))
            else:
                notes.append("Telegram skipped: run `python -m job_autofill notify setup` (TELEGRAM_BOT_TOKEN / "
                             "TELEGRAM_CHAT_ID missing from .env)")
        elif n == "ntfy":
            topic = os.environ.get("NTFY_TOPIC")
            if topic:
                chans.append(NtfyNotifier(topic, os.environ.get("NTFY_SERVER", "https://ntfy.sh"), ns,
                                          token=os.environ.get("NTFY_TOKEN"), log=log))
            else:
                notes.append("ntfy skipped: NTFY_TOPIC missing from .env (`python -m job_autofill notify setup --ntfy`)")
        elif n:
            notes.append(f"unknown notification channel {n!r} (telegram, ntfy)")
    if not chans:
        return None, notes
    return (chans[0] if len(chans) == 1 else MultiNotifier(chans)), notes

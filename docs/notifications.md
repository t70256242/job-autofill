# Phone notifications

> Step-by-step setup for Telegram and Chrome Remote Desktop on Windows: [setup-guide.md](setup-guide.md)

When the agent needs you, it tells your phone. The message includes:
- **what's wrong**, in plain words
- **a screenshot** of the page
- a **link to the job**
- a **link to your computer's screen**, if you set up remote desktop
- **buttons** to answer

The terminal keeps working at the same time: whichever answers first wins.

| | Telegram (recommended) | ntfy | your own function |
|---|---|---|---|
| cost | free | free | whatever your service costs |
| account | Telegram account + a bot (2 min) | none | |
| screenshot | ✓ | ✓ (kept 3 h on ntfy.sh) | ✓ (bytes passed to you) |
| answer questions / codes from the phone | ✓ buttons + text replies | ✗ (terminal) | if you give `ask_fn` |
| approve submitting from the phone | ✓ | ✗ | if you give `ask_fn` |
| send a file (e.g. transcript) from the phone | ✓ | ✗ | |
| stop the run from the phone | ✓ `/stop` | ✗ | |
| privacy | private chat with your own bot; only your chat id is accepted | anyone who guesses the topic name can read it | yours |

Why not SMS? Texts cost money per message, can't carry a usable screenshot, and replying is awkward. If you
want SMS anyway, use [your own function](#your-own-channel) with Twilio.

## What you get, and when

| moment | message | what you can do |
|---|---|---|
| a question it can't answer | ❓ the question, with options as buttons | tap an option, reply with text or a code, send a file, **Skip question**, **⏭ Skip this job**, **⏸ Pause** |
| something to do in the browser (CAPTCHA, a stuck dropdown, missing upload) | ✋ reason + screenshot + links | do it (remote desktop link), then **Done**, or **⏭ Skip this job** / **⏸ Pause** |
| ready to submit | 📝 summary of what the model wrote and what's still empty + full-page screenshot | **Submit** / **Don't submit** / **⏭ Skip this job** / **⏸ Pause** |
| finished | ✅ submitted / 🚫 job closed / ℹ️ paused, and why | |

If you don't answer within `settings.human_timeout` (30 min by default), the application **pauses**. Nothing
is lost, and running the same command again carries on.

## Telegram setup

```bash
python -m job_autofill notify setup
```

The wizard walks you through it:
1. In Telegram, open **@BotFather**, send `/newbot`, choose a name and a username ending in `bot`.
2. Paste the token BotFather gives you.
3. Open the link to your new bot and press **Start**. The wizard detects your chat automatically.
4. Optionally paste your remote-desktop link (below).
5. A test question arrives. Tap a button to confirm it works both ways.

It saves `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` in `.env` and adds `notify: {channels: [telegram]}`
to `profile.yaml`. Test again any time with `python -m job_autofill notify test`.

Commands you can send the bot during a run:
- `/stop` pauses the current application (and the rest of a batch); progress is saved
- `/status` shows what it's doing, minutes so far, hand-overs and model calls

## ntfy setup

```bash
python -m job_autofill notify setup --ntfy
```

It creates a long random topic name, saves it as `NTFY_TOPIC` in `.env`, and sends a test message. Install
the ntfy app (Android/iOS) and subscribe to that topic. Treat the topic name like a password.

## Intervening from your phone: remote desktop

The browser runs on your computer. Some things can only be done in it: solving a CAPTCHA, signing in,
picking an option the page refuses to take from the agent. To do those from your phone, set up a remote
desktop once. **Chrome Remote Desktop** is free:

1. On the computer, go to https://remotedesktop.google.com/access, set up remote access and choose a PIN.
2. Install the Chrome Remote Desktop app on your phone, signed in to the same Google account.
3. `python -m job_autofill config set notify.remote_url https://remotedesktop.google.com/access`

Every hand-over then has a **🖥 Remote desktop** button. Tap it, fix the page, then tap **Done** in Telegram.

Keep the browser visible (don't use `--headless`) when you want to be able to step in. Also keep the computer
from sleeping during a batch.

## Settings

```yaml
notify:
  channels: [telegram]          # telegram, ntfy, or both
  remote_url: https://remotedesktop.google.com/access
  screenshots: true             # false = text only
  events: [human, question, approve, result]     # leave out what you don't want
  download_dir: documents/received   # files you send the bot for upload questions
```

Command line: `--notify telegram`, `--notify telegram,ntfy`, or `--no-notify` for a single run.

<a id="your-own-channel"></a>
## Your own channel (SMS, Slack, email…)

```python
from job_autofill import AutoFill, CallbackNotifier

def send(notice: dict):
    # notice = {"kind": "human"|"question"|"approve"|"result"|"message", "text": …, "url": …,
    #           "screenshot": bytes or None, ...}
    twilio.messages.create(to=MY_PHONE, from_=TWILIO_NUMBER, body=f"{notice['text'][:300]}\n{notice['url']}")

af = AutoFill("profile.yaml", notify=CallbackNotifier(send))
```

Two-way: give `ask_fn(notice) -> str | None` (async allowed). For `kind == "question"` return the answer,
for `"approve"` return `"yes"`/`"no"`, for `"human"` return `"done"`/`"stop"`. Combine channels with
`MultiNotifier([...])`.

## Privacy

Notifications contain what's on the screen: your name, contact details, answers. Telegram stores bot
messages on its servers. They aren't end-to-end encrypted, but they're visible only in your own chat. ntfy.sh
keeps attachments for about 3 hours, and anyone who knows the topic can read it. If that's too much, set
`notify.screenshots: false`. If a channel fails (no network, bad token), that's logged once and the
application carries on without it.

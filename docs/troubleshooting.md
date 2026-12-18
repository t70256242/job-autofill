# Troubleshooting

Start with these two commands. They catch most problems:

```bash
python -m job_autofill config validate      # profile: missing details, broken document paths, secrets in the wrong file
python -m job_autofill check                # models: reachable, speed, quota left; what stays on your computer
```

Every run writes `runs/<date>-<site>/report.json`, with screenshots of each step, and
`runs/state/<job>.events.jsonl`, the step-by-step log of what was detected and fixed. When something goes
wrong, those two files usually say why.

## Setup

| symptom | fix |
|---|---|
| `isn't valid YAML (line N…)` | open `profile.yaml` at that line: usually a tab (use spaces), or a value with `:` that needs quotes |
| `Executable doesn't exist … playwright install` | `playwright install chromium` (or use `--chrome` for your installed Chrome) |
| `no CV found` | put it in `documents/`, or `config set-doc cv PATH` |
| CV text empty | it's a scanned image: export a text PDF from Word/Docs |
| `the browser profile folder … is in use` | another job_autofill or a Chrome window with that profile is open: close it, or `--browser-profile other-folder` |
| an old version runs | `python -m job_autofill check` prints the version; reinstall or replace the folder |

## Models

| symptom | fix |
|---|---|
| answers take a minute or more | the model runs on your CPU. Use `settings.fast: groq` (free) or a smaller model (`qwen2.5:3b`) |
| `LLM error` / Ollama unreachable | start Ollama, then `ollama list` to check the model is pulled |
| `Groq skipped: no GROQ_API_KEY` | `config secret GROQ_API_KEY gsk_…` (saved in `.env`) |
| `⤳ groq: rate limited (daily limit)` | expected on the free tier: the local model takes over and Groq is retried after its limit resets |
| a wrong answer from the model | save the right one when asked, or add it under `answers:`. It wins next time |

## Forms

| symptom | fix |
|---|---|
| a field "couldn't pick …" | the report note says what each method saw. Pick it in the browser at the pre-submit list |
| School / Degree / dates not filled | use structured `education:` entries with `start`/`end` as YYYY-MM (`config validate` warns) |
| asked about something that's in your CV | it's probably a fact the agent won't guess (dates, salary, legal status). Add it to the profile once |
| "needs_human: this was already handed to you" | the loop guard stopped a repeat. Fix it in the browser and run again; it resumes |
| "stuck in a loop: 'Continue' tried 4 times" | the page doesn't move on and shows no error. Do that step yourself, then rerun |
| "job_closed" | the job is gone. Nothing to do |
| "submitted_unverified" | it was sent, but no confirmation appeared: **check your email before re-applying** |
| "already_submitted" | your record says you applied. `--force` to apply again |
| Workday asks you to sign in / create an account | that's left to you (it never types passwords). Sign in once; the browser profile remembers |

## Notifications

| symptom | fix |
|---|---|
| nothing arrives on Telegram | `notify test`; check `TELEGRAM_BOT_TOKEN`/`TELEGRAM_CHAT_ID` in `.env`; press Start in the bot chat |
| `Conflict: … webhook` | something else uses the bot. Make a separate bot for job_autofill |
| buttons don't respond | only one program can poll a bot: close other copies of job_autofill |
| ntfy shows `?` instead of emoji | update the app (titles are RFC 2047-encoded, which current apps support) |
| I tapped Done but it still waits | it re-checks the page. If the problem is still there, it says so and pauses rather than looping |

## Stopping and resuming

* Stop now: Ctrl+C, **Stop** on the phone, `/stop`, or create an empty file `runs/STOP`.
* Resume: run the same command. What you typed is reused, profile answers are recalculated, and nothing is
  submitted twice.
* Start an application from scratch: delete its file in `runs/state/` (the path is in the report).


## `httpx.ReadError` / "connection to Telegram dropped"
Something between your PC and Telegram closed the connection: Wi-Fi, a VPN, a proxy, or an antivirus web filter scanning HTTPS. Since 0.9.1 the agent retries on its own, and `notify setup` keeps waiting. If it happens constantly:
- check that https://api.telegram.org opens in your browser
- allow Python through the antivirus web shield, or pause the VPN
- run `python -m job_autofill notify test`.

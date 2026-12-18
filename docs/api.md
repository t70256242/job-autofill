# Using job_autofill from your code

Everything the command line does goes through one class, `AutoFill`, so your program and the CLI behave the same.
Python 3.10+. Each `AutoFill` runs one browser, and one application at a time.

## Contents
1. [AutoFill: apply to jobs](#autofill)
2. [Results and statuses](#results)
3. [Events: progress for your UI or logs](#events)
4. [Stopping a run](#stopping)
5. [Questions, approvals and hand-overs in your own UI](#your-ui)
6. [The config API: create and edit profile.yaml from code](#config-api)
7. [Models: engines and routing](#models)
8. [Lower-level pieces](#lower-level)
9. [Integration recipes](#recipes)

---

<a id="autofill"></a>
## 1. AutoFill

```python
from job_autofill import AutoFill

# async
async with AutoFill("profile.yaml") as af:
    result = await af.apply("https://jobs.example.com/123")
    results = await af.apply_many(["https://…/1", "https://…/2"])

# sync (scripts, notebooks without a running loop, Celery tasks)
result = AutoFill("profile.yaml").apply_sync(url)
results = AutoFill("profile.yaml").apply_many_sync(urls)
```

`AutoFill(profile, *, engine=None, notify=True, interactive=None, on_event=None, log=print, env_file=None, **agent_options)`

| argument | meaning |
|---|---|
| `profile` | path to `profile.yaml`, or a `Profile` object (see the [config API](#config-api)) |
| `engine` | an answer engine. Default: built from `settings:` (local Ollama, Groq first if `settings.fast` is set) |
| `notify` | `True` = channels from `notify:` in the profile · `["telegram"]` · a `Notifier` object · `False` = off |
| `interactive` | ask in the terminal. Default: only if there is one (`sys.stdin.isatty()`). Use `False` on servers |
| `on_event` | called with every [event](#events) |
| `log` | where progress lines go. Pass `logger.info`, or `lambda m: None` for silence |
| `env_file` | an extra `.env` to load. `.env` next to the profile and in the working folder are always read |

`agent_options` are passed through to `ApplicationAgent`. The ones you're most likely to use:

| option | default | |
|---|---|---|
| `headless` | `False` | no visible browser. You then can't fix anything by hand, so keep it `False` if you use hand-overs |
| `auto_submit` | `settings.auto_submit` or `False` | submit without asking. It still never submits with required items empty |
| `max_minutes` | 25 | work-time limit per application. Time spent waiting for you doesn't count |
| `human_timeout` | 1800 (seconds) | how long to wait for your reply before pausing |
| `max_handovers` | 5 | hand-overs per application before pausing |
| `max_model_calls` | 60 | model requests per application (catches runaway loops, protects free quotas) |
| `allow_resubmit` | `False` | apply even if the job is recorded as already submitted |
| `runs_dir` | `"runs"` | reports, screenshots, state for resuming, and the submitted-jobs record |
| `memory_dir` | `"site_memory"` | what worked on each site |
| `user_data_dir` | `"./.browser-profile"` | persistent browser profile (keeps site logins). `None` = a fresh one each time |
| `browser_channel` | `None` | `"chrome"` to use your installed Chrome |
| `stop_file` | `"runs/STOP"` | creating this file stops the run |

`apply(url, *, cv=None, cover_letter=None, job_description=None, company="")` overrides the documents for
one job. For example, pass a tailored cover letter per application.

`apply_many(urls, *, pause_between=5, stop_when=None)` runs the jobs in turn:
- a failing job doesn't stop the batch
- `stop_when(result) -> bool` can stop it
- a stop request (STOP file, `/stop`, `af.stop()`) ends the batch after the current job

`await af.check()` returns a health report: `{"profile_issues": [...], "model": {"ok": True, "route": "groq"}, "notify": {"ok": True}}`.

<a id="results"></a>
## 2. Results

`apply()` returns an `ApplicationResult`:

| field | |
|---|---|
| `status` | see below |
| `message` | why, in plain words |
| `evidence` | why it believes the form was submitted (confirmation text, reference, URL) |
| `actions` | every field: `question, kind, value, source, status, note, required, strategy`. `final_actions()` gives one entry per field |
| `needs_review` | fields left empty or failed |
| `form_errors` | the site's own error messages after a rejected submit |
| `recoveries` | problems found and what was tried: `{problem, action, ok, seconds}` |
| `human_interventions` | how often it needed you |
| `guard` | `{minutes, waiting_minutes, handovers, model_calls, max_repeat}` |
| `screenshots`, `report_path`, `state_path` | files on disk |

`result.to_dict()` is JSON-ready. That's exactly what `report.json` contains.

| status | meaning | retry? |
|---|---|---|
| `submitted` | confirmed with evidence | no (recorded; a second attempt is blocked) |
| `submitted_unverified` | submit was clicked, the site accepted it, no confirmation seen | **no**: check your email first |
| `already_submitted` / `already_applied` | in your record / the site says so | no |
| `job_closed` | the job is gone (closed, filled, 404) | no |
| `needs_human` | paused: missing answers, a CAPTCHA, no reply in time, a loop detected… | yes: same command resumes |
| `paused` | you chose **Pause** (`:pause`, `pause`, the ⏸ button, `/stop`) – progress saved; `apply_many` stops the batch | yes: same command resumes |
| `skipped` | you chose **Skip this job** (`:skip`, `skip`, the ⏭ button) – nothing submitted; `apply_many` goes on to the next job | yes, whenever you like: resumes |
| `stopped` | you stopped it (Ctrl+C, STOP, `stop()`, closed the browser) | yes: resumes |
| `ready_for_review` | filled, waiting for approval (no way to ask you) | yes |
| `not_submitted` | you declined to submit | yes |
| `failed` | an unexpected error | yes |

```python
from job_autofill.api import TERMINAL_STATUSES      # statuses never worth retrying
```

<a id="events"></a>
## 3. Events

Every step of the detect → diagnose → plan → correct → verify → resume cycle is an event. Each one is also
written to `runs/state/<job>.events.jsonl`.

```python
def on_event(e: dict):
    # {"job": url, "t": "2026-12-18T09:41:02", "phase": "correct", "what": "fixed: …", …details}
    print(e["phase"], e["what"])

AutoFill("profile.yaml", on_event=on_event)
```

| phase | examples |
|---|---|
| `detect` | verification code requested, new question appeared, stuck on the same step |
| `diagnose` / `plan` | what's wrong and which fixes will be tried |
| `correct` | what was done (reloaded, reformatted the phone number, re-uploaded) |
| `verify` | step looks complete, submission confirmed / rejected |
| `human` | asked you, you skipped, you completed it in the browser |
| `submit` | clicking Submit, final status with evidence |
| `resume` / `info` | resumed a previous attempt, stopped by the loop guard (with `guard` summary) |

A listener that raises doesn't affect the application.

<a id="stopping"></a>
## 4. Stopping a run

```python
af.stop("user pressed cancel")          # thread-safe, e.g. from a signal handler or a UI button
```

The run stops at the next safe point, within seconds, including while it's waiting for you. Its state is
saved with `stage: paused`. Calling `apply(url)` again resumes it:
- what you typed is reused
- profile answers are recalculated, so profile edits take effect
- model answers are reused
- nothing is submitted twice

Other ways to stop: Ctrl+C (`asyncio` cancellation), a `STOP` file in `runs/`, `/stop` in Telegram, closing
the browser window.

<a id="your-ui"></a>
## 5. Questions, approvals and hand-overs in your own UI

Three things need a person: **questions** (an answer that isn't in your profile, an emailed code), the
**submit approval**, and **hand-overs** (a CAPTCHA, picking something in the browser). By default they go to
the terminal and your phone channels. To route them through your own app, pass any of these (sync or async):

```python
from job_autofill import AutoFill, Question, Reply

async def ask(q: Question) -> Reply | None:
    # q.text, q.kind (text|textarea|select|radio|checkbox|checkbox_group|combobox|file|code|confirm),
    # q.options, q.required, q.note, q.multiple
    answer = await my_ui.prompt(q.text, q.options)
    return Reply(answer, save=True) if answer else None      # None = skip

async def approve(result, page) -> bool:
    return await my_ui.confirm(f"Submit {page.url}?", details=[a.question for a in result.needs_review])

async def human(reason: str, page) -> str:
    await my_ui.alert(reason)            # return when the person says they're done
    return "done"                        # or "stop"

af = AutoFill("profile.yaml", interactive=False, ask=ask, confirm_submit=approve, on_human_needed=human)
```

With `interactive=False` and none of these, nothing blocks: questions are flagged for review, and the run ends
as `ready_for_review` / `needs_human` instead of waiting. Each wait is capped by `human_timeout`.

For your own **notification** channel (SMS, Slack, email), see [notifications](notifications.md#your-own-channel).

<a id="config-api"></a>
## 6. The config API

`Profile` is the single object for reading and writing `profile.yaml`.

```python
from job_autofill import Profile, ConfigError

p = Profile.create("profile.yaml", first_name="Ayo", last_name="Doe",
                   email="ayo@example.com", phone="07700 900123")       # nothing written yet
p.set("personal.address.country", "United Kingdom")
p.set("eligibility.requires_sponsorship", False)
p.set("eligibility.authorized_to_work", {"UK": True, "default": False})
p.set("education.0", {"institution": "UCL", "degree": "MSc Data Science", "start": "2023-09", "end": "2024-09"})
p.update({"preferences": {"how_did_you_hear": ["LinkedIn", "Company website"]}})
p.set_document("cv", "documents/Ayo_Doe_CV.pdf")          # checked: exists, readable, type, size
p.set_document("transcript", "C:/Users/me/Downloads/transcript.pdf")   # outside the folder: absolute path kept
p.add_answer("Have you worked for us before?", "No", keywords=["worked", "before"])

for issue in p.validate():           # Issue(level="error"|"warning"|"info", key, message)
    print(issue)
p.save()                             # atomic write, previous version kept as profile.yaml.bak

try:
    p = Profile.load("profile.yaml")
except ConfigError as e:             # broken YAML: says which line and the likely cause
    print(e)
p.get("personal.email"); p.get("education.0.institution")
p.document("cv")                     # Path of the CV (pinned or discovered in documents/)
p.education()                        # degrees from profile + CV, most recent first
```

| method | |
|---|---|
| `Profile.load(path)` / `Profile.create(path, **personal)` / `Profile.from_dict(d, base_dir)` | |
| `get(dotted, default)` / `set(dotted, value)` / `unset(dotted)` / `update(dict)` | dotted keys, list indexes (`education.0.end`) |
| `set_document(kind, path)` | kinds: `cv, cover_letter, transcript, portfolio, certificate, references, signature_image`. `None` unpins |
| `add_answer(question, answer, keywords)` | fixed answers for questions asked in different words |
| `validate()` | missing contact details, broken documents, education typed as text, secrets in the file, … |
| `save(path=None)` / `to_dict()` | |

Secrets belong in `.env`, not in the profile:

```python
from job_autofill.config import set_secret
set_secret("GROQ_API_KEY", "gsk_…", ".env")
```

The same operations from the command line: `python -m job_autofill config get|set|unset|set-doc|validate|show|keys|init|secret`.

<a id="models"></a>
## 7. Models

```python
from job_autofill import engine_from_settings, OllamaEngine, RemoteEngine, RouterEngine, Route

engine, notes = engine_from_settings(profile)                      # what settings: describes
engine, notes = engine_from_settings(profile, fast="groq", model="qwen2.5:3b")
router = RouterEngine([Route("groq", RemoteEngine("groq"), remote=True),
                       Route("local", OllamaEngine("qwen2.5:3b"), remote=False)], profile=profile)
```

- **Hosted routes:** your name, email, phone, address and profile links are replaced with placeholders before a prompt leaves your machine, and screenshots stay local.
- **Fallbacks:** rate limits, outages and timeouts fall through to the next route.
- **Remembered limits:** spent quotas are recorded in `runs/llm_status.json`.

Any engine implementing `complete_json(system, prompt, schema, images=None) -> dict` works; see [extending](extending.md#model-provider).

<a id="lower-level"></a>
## 8. Lower-level pieces

| | |
|---|---|
| `ApplicationAgent` | what `AutoFill` wraps. Use it to pass a Playwright `page` you already control: `await agent.apply(url, page=page)` |
| `fill_current_page(page, profile, engine)` | fill whatever form is open, no navigation or submit |
| `snapshot(page)` | the fields, buttons, errors and overlays the agent sees |
| `resolve_answers(fields, profile, engine)` | the answers it would give, without touching the page |
| `rule_answer(field, profile)` | the profile/CV rule for one field (no model) |
| `parse_cv(text)` | degrees and jobs from CV text |
| `LoopGuard`, `GuardLimits` | the loop guard on its own |

<a id="recipes"></a>
## 9. Recipes

**A job queue (Celery / RQ / a cron script):** no terminal, phone approvals, give up rather than wait for ever.

```python
def apply_job(url: str) -> dict:
    af = AutoFill("profile.yaml", interactive=False, notify=["telegram"], human_timeout=20 * 60)
    return af.apply_sync(url).to_dict()
```

**A web app (FastAPI):** run applications in a background task, stream events.

```python
from fastapi import FastAPI, BackgroundTasks
from job_autofill import AutoFill

app = FastAPI()
af = AutoFill("profile.yaml", interactive=False, notify=["telegram"], on_event=lambda e: EVENTS.append(e))
EVENTS: list[dict] = []

@app.post("/apply")
async def apply(url: str, bg: BackgroundTasks):
    bg.add_task(af.apply, url)          # one at a time per AutoFill (one browser)
    return {"queued": url}

@app.post("/stop")
def stop():
    af.stop("stopped from the web app")
    return {"ok": True}
```

**Only the answers, no browser:** e.g. pre-check a form you scraped yourself.

```python
from job_autofill import Profile, resolve_answers, engine_from_settings
answers = await resolve_answers(fields, Profile.load("profile.yaml"), engine_from_settings(profile)[0])
```

**Skip jobs you've already applied to:**

```python
from job_autofill.state import Ledger
seen = Ledger("runs/applications.json")
todo = [u for u in urls if not seen.lookup(u)]
```

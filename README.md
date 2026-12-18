# job_autofill

A Python agent that fills in job application forms using your saved profile. It runs on a **local model through Ollama**, which answers any questions your profile doesn't cover. It types text, picks dropdown and radio options, ticks checkboxes, uploads your CV and cover letter, draws your signature, and works through multi-step forms. It **adjusts to each site** and remembers what worked there. By default it **stops before the final submit** so you can review the form first.

📚 **Full documentation is in [`docs/`](docs/README.md)**:
- [quick start](docs/quickstart.md)
- [using it from your code](docs/api.md)
- [every config key](docs/configuration.md)
- [phone notifications](docs/notifications.md)
- [**Telegram + Chrome Remote Desktop setup, step by step**](docs/setup-guide.md)
- [forms in other languages](docs/languages.md)
- [architecture](docs/architecture.md)
- [what can go wrong](docs/reliability.md)
- [troubleshooting](docs/troubleshooting.md)
- [extending it](docs/extending.md)

**New in 0.9**
- **Forms in other languages.** Spanish, French, German, Italian, Portuguese and Dutch forms (and others, via the model) are read in English behind the scenes and filled in the form's own language. The page itself is never machine-translated, because that breaks forms. See [docs/languages.md](docs/languages.md).
- **⏭ Skip this job / ⏸ Pause at every point it asks you something**: questions, hand-overs and "Submit now?", in the terminal and on your phone. Skip moves a batch on to the next job. Pause saves progress, and the same command carries on later.
- **Ready to run every day.**
  - `pip install -e .` gives you a `job-autofill` command.
  - A daily log goes to `runs/logs/`.
  - `cleanup` deletes old screenshots.
  - Windows is kept awake during a run.
  - `check` also reviews your profile and phone setup.
  - A batch ends with a summary.
  - `.gitignore` keeps your data out of git.

**New in 0.8**
- **Phone alerts (Telegram, free).** When it needs you, your phone gets a screenshot, the reason, a link to the job and a link to your computer. Answer questions, send a file, approve submitting, or stop it, all from there.
- **A loop guard.** Every run is guaranteed to end, with its progress saved: time limit, repeat detection, no repeated hand-overs, reply timeout, and stop from your phone, a `STOP` file or Ctrl+C.
- **`AutoFill`**, one class for using it from other code.
- **A config API and `config` commands** to edit `profile.yaml`, including document paths.
- **Closed or 404 jobs stop immediately.** Site menus (language pickers, headers) are no longer mistaken for questions.

## Setup

```bash
pip install -r requirements.txt
playwright install chromium            # or use --chrome to drive your installed Google Chrome

# local model (https://ollama.com)
ollama pull qwen2.5:7b                 # answers questions; use qwen2.5:14b if check shows it runs fully on your GPU
ollama pull qwen2.5vl:7b               # optional: vision model, lets it look at unfamiliar pages
python -m job_autofill check --model qwen2.5:7b --profile profile.yaml   # asks real questions and times them

mkdir documents                        # put your CV, cover letter, signature.png here
python -m job_autofill init-profile    # drafts profile.yaml from your CV – then check it and fill the gaps
python -m job_autofill docs            # shows which files were found and how much text was read
```

## Your documents

Put your files in a `documents/` folder next to `profile.yaml`. They're recognised by file name, so you don't need to list them in the profile:

| File name contains | Used as |
|---|---|
| `CV`, `Resume`, `Curriculum Vitae` | CV, uploaded to CV/résumé fields |
| `Cover Letter`, `Cover`, `Motivation` | cover letter |
| `signature` (PNG/JPG) | signature image |
| `Transcript`, `Portfolio` | transcript / portfolio uploads |

Files whose names don't say what they are (e.g. `JD_2026_final.pdf`) are recognised from their content: a CV by headings like Experience / Education / Skills, a cover letter by "Dear…" and "Kind regards". For example: `documents/Jane_Doe_CV.pdf`, `documents/Jane_Doe_Cover_Letter.docx`, `documents/signature.png`. PDF, DOCX, ODT, TXT and RTF all work. If there are several matches, the newest file wins. To force a particular file, pin it under `documents:` in the profile. A pinned path always takes priority over a file found by name.

**The CV and cover letter are also read, not just uploaded.** Their text goes to the model along with your profile, so answers can draw on your full work history. The model can also reuse your cover letter's wording for "why this role" questions, adapted to each new company and never mentioning the old one. If the profile and the CV disagree, the profile wins. For local models, about 7,000 characters of CV and 3,000 of cover letter are sent. Change this with `OllamaEngine(cv_chars=..., letter_chars=...)`.

A scanned PDF (an image with no text layer) can still be uploaded, but it can't be read. `docs` warns you about this. Export the CV from Word or Google Docs instead, or put a .docx copy alongside it.

`init-profile` reads the CV with your local model and fills in contact details, work history, education and skills. It deliberately leaves **right to work, sponsorship, salary, notice period and diversity answers** blank for you, because those are never guessed. It won't overwrite an existing `profile.yaml`; it writes `profile.draft.yaml` instead, unless you pass `--force`.

Any Ollama model will do. Pick one your machine can run comfortably: `check` shows how much of the model is on your GPU and how long real answers take. If the model sits partly on the CPU, a 14B model can take minutes per answer; `qwen2.5:7b` (or `qwen2.5:3b`) with `--num-ctx 8192` is much faster. Short factual questions get a small prompt, and only open questions ("Why this company?") get your full CV. The model is also loaded in the background while the first page opens.

"Thinking" models (Qwen3 / Qwen3.5, DeepSeek-R1 and similar) are detected automatically, and thinking is switched off. Otherwise they can spend minutes reasoning before writing a short answer. If your Ollama is too old to switch thinking off, the agent gives up after 90 seconds of thinking and says so. Plain instruct models such as `qwen2.5:7b` avoid the issue entirely. Instruct models from roughly 7B to 14B are a sensible range: larger models write better free-text answers, and smaller ones are faster.

## Choose your model once

Put it in `profile.yaml` so you don't need `--model` every time. Flags on the command line still win:

```yaml
settings:
  model: qwen2.5:3b
```

If the model named there isn't installed, an installed one is used and the log says which.

## Faster answers: Groq first, your local model as the safety net

On a machine without a strong GPU, each model answer can take a minute or more. You can send questions
to a free hosted model first and keep Ollama as the fallback:

1. Get a free key at https://console.groq.com/keys (no card needed). In Groq's console, go to
   **Settings → Data Controls** and switch on **Zero Data Retention**.
2. Copy `.env.example` to `.env` next to `profile.yaml` and put the key in it. Never share `.env` or
   commit it to git.
3. In `profile.yaml`:
   ```yaml
   settings:
     model: qwen2.5:3b     # local fallback
     fast: groq            # or [groq, openrouter]
   ```
4. Run `python -m job_autofill check`. It shows each route, its speed and how many free requests are left
   today, then times two realistic questions.

**How it routes.** Every request goes to Groq, then to OpenRouter if configured, then to your local model:
* A short rate limit (a few seconds) is waited out.
* A longer one moves the request on to the next Groq model. Groq's limits are per model, and three are tried.
* A spent daily quota, an outage, a refused key or a timeout moves the request on to the next route.
  Rate limits are remembered in `runs/llm_status.json`, so a used-up quota isn't retried on every
  question or every run.

`--route local_first` reverses the order, and `--fast none` uses only the local model.

**What leaves your computer.** Before any prompt is sent, your name, email, phone, street address,
postcode and profile links are swapped for placeholders such as `<<EMAIL>>`. The placeholders in the
answer are filled back in on your machine. Screenshots, which show what's typed into the form, are never
sent to a hosted model. Your CV's work history and skills *are* sent, because the answers depend on them.
`check` lists exactly what is kept back.

**Limits.** Groq's docs list its free plan as 100 requests a day and 8,000 tokens a minute *per model*
(check your account's Limits page). Most fields are answered from your profile and CV without any model,
so a typical application uses 1–3 requests.

## What happens when something only you can supply is missing

* **Each question is asked at most once per run.** Press Enter to skip it.
* **An answer the page won't accept isn't asked for again.** If you give a valid choice and the page refuses it, the field goes on the list below.
* **Before Submit, the form is checked for empty required items:** a missing transcript, a month that isn't in your CV, a choice that couldn't be selected. If anything is missing, you get **one list** and complete it in the browser window, then press Enter. If something still looks empty, you're asked "Submit anyway?" (default no). **Submit is never clicked on a form known to be incomplete**, so incomplete applications don't get rejected and resubmitted.
* **Dates such as start/end month and year or date of birth come from your profile or CV, or from you.** They are never left to the model, because it could only guess.

## Run

```bash
python -m job_autofill apply "https://jobs.example.com/apply/123"
python -m job_autofill apply URL --model llama3.1:8b --vision-model qwen2.5vl:7b
python -m job_autofill batch urls.txt --chrome
python -m job_autofill apply URL --cover-letter letters/acme.pdf    # per-job cover letter
python -m job_autofill apply URL --auto-submit                      # submits unless a required field is unresolved
python -m job_autofill apply URL --engine none                      # profile rules only, no model
python -m job_autofill apply URL --engine openai --base-url http://localhost:1234/v1 --model local-model  # LM Studio / vLLM
python -m job_autofill apply URL --engine claude                    # Anthropic API (pip install anthropic)
```

**If the model is slow or fails:** `check` reports how long a realistic answer takes. Answers are streamed and capped at 3,072 tokens. Endless blank output, a known Ollama quirk when JSON output is forced, is detected and retried. If the model hasn't started answering within `--timeout` seconds (default 300), the error says so and suggests a smaller model (`--model qwen2.5:7b`) or context window (`--num-ctx 8192`).

Ollama runs at `http://localhost:11434` by default. Use `--ollama-host` or `$OLLAMA_HOST` to point it at another machine, for example a GPU box on your network.

The browser profile is saved in `./.browser-profile`, so if you sign in to a job site once, that session is reused. Each run writes `runs/<time>-<site>/report.json` and a screenshot of every step.

## How it adapts to each site

1. **Recognises common applicant-tracking systems** (`sites.py`). It has presets for Greenhouse, Lever, Workday, Ashby, SmartRecruiters, Workable, BambooHR, Teamtailor, iCIMS, Taleo, SuccessFactors, LinkedIn and Indeed. They're detected from the URL, or from embedded iframes and scripts on company career pages. Each preset knows that system's button wording, where its dropdown options appear, how slow it is, and how its fields prefer to be filled. The presets are starting points; site memory refines them.
2. **Looks for fields everywhere.** It searches the main page, iframes, and web components (shadow DOM). It also waits for pages that load in pieces, retrying until the form stops changing, and learns how long each site takes.
3. **Checks every value it enters.** After typing, selecting or ticking, it reads the value back from the page. If the value didn't stick, it tries the next method: normal fill, then real keystrokes, then setting the value directly. Dropdowns, radios and custom widgets each have their own fallbacks. When a custom dropdown has no direct match, the model chooses from the options actually shown.
4. **Uses the model as a navigator.** When the rules can't find an Apply, Next or Submit button, the local model reads a summary of the page and picks the next step: open the form, go to the next step, wait, scroll, or ask you. If you set a vision model, it also gets a screenshot. A submit chosen by the model still goes through your approval.
5. **Keeps a memory per site** in `site_memory/<domain>.json`. It records which buttons worked, which fill method each field needed, the site's load time, and the ATS type. The next visit to that site uses no navigator calls at all. The files are plain JSON, so you can edit or delete them.

The order for buttons is: **site memory → ATS preset → generic patterns → the model**.

## When it needs you, it asks in the terminal

If the agent can't answer a required question itself, it asks you in the terminal and types your answer into the form. That includes the model failing, the profile not covering the question, no matching option, or a field that wouldn't fill. Choices are listed with numbers:

```
──────────────────────────────────────────────────────────────────────
❓ What best describes your legal work status in the United Kingdom?   (required)
    1) I'm a UK citizen
    2) I'm an EU citizen
    3) I have a work permit
   Choose a number, or type your own answer (Enter to skip): 1
   Use this answer automatically next time? [y/N]: y
```

* **Emailed security codes** (Greenhouse and others) are asked for the same way. The agent types the code into the boxes and clicks Submit.
* **Long answers:** type several lines and finish with an empty line.
* **Skipping:** press Enter to skip a question; it's then left for you to fill in the browser.
* **Skip the whole job or pause it:** type `:skip` (move on to the next job) or `:pause` (stop now, carry on later with the same command) at any question. At a hand-over or at "Submit now?" type `skip` or `pause`. On the phone, use the **⏭ Skip this job** and **⏸ Pause** buttons.
* **Reuse:** answers you choose to save go into `profile.learned.yaml` and are used automatically on later forms.
* `--no-ask` turns this off. In your own code, pass `ask=` any function that takes a `Question` and returns the answer: a GUI dialog, a chat bot and so on. See the docstring in `job_autofill/ask.py`.

## How it answers questions

Your CV and cover letter text are part of what the model sees (see *Your documents*).

1. **Profile rules:** name, contact details, address, links, current job, salary, notice period, right to work, sponsorship, diversity questions, consent boxes, and which file goes in which upload field.
   * **Education and jobs** are read from your CV as well as `profile.yaml`: each degree's institution, degree, subject and years, and each job's title, company and dates.
   * School, Degree, Discipline, start and end dates, most recent employer and similar fields are filled without the model.
   * "MSc Computer Science" is matched to options such as "Master's Degree".
   * If your CV only gives years, a "month" field is asked once and never guessed.
2. **Your saved answers** from the `answers:` section of the profile. Add `keywords:` to force a match.
3. **Learned answers** in `profile.learned.yaml`. These are answers the model wrote that would suit any employer, reused next time.
4. **The local model**, for whatever is still unanswered. Fields are sent in small batches, so 7B–14B models stay accurate, and answers come back in a fixed JSON format. Every answer is checked: a choice that isn't one of the field's real options is rejected. The model is told never to invent facts, so anything not covered by your profile is flagged `needs_review` for you to fill in.

## Use it from your code

```python
from job_autofill import AutoFill, Profile

result = AutoFill("profile.yaml").apply_sync(url)              # settings, models, notifications from the profile

async with AutoFill("profile.yaml", on_event=print) as af:     # async, with every event
    results = await af.apply_many(urls)

p = Profile.load("profile.yaml")                               # read / change / validate the config
p.set_document("transcript", "documents/transcript.pdf"); p.set("work.notice_period", "1 month"); p.save()
```

The complete guide, covering results, statuses, events, stopping, your own UI for questions and approvals,
models, and recipes for job queues and web apps, is in [docs/api.md](docs/api.md). More runnable examples are in
`examples/use_in_your_code.py`.

## Signatures

* **Canvas signature pad:** the agent redraws `documents.signature_image` with real mouse strokes. If no image is set, it writes your full name.
* **Upload field labelled signature:** the image file is uploaded.
* **"Type your full name" field:** your full name is typed in.

## How it works: detect → diagnose → plan → correct → verify → resume

The agent doesn't follow a fixed script. At every checkpoint (page loaded, step filled, Next/Submit clicked) it reads the page, works out what's wrong, fixes it, checks the fix worked, and carries on from where it was.

| Module | Job |
|---|---|
| `fields.py` | Reads the page. Fields, labels, options, buttons, iframes, web components, each field's **browser validity** and its own **error message**, **overlays** (cookie banners, pop-ups, modals) and whether they block the form |
| `diagnose.py` | Turns a snapshot into typed problems with a cause. **Page:** CAPTCHA, sign-in, emailed code, session expired, server error, network failure, unexpected page, overlay, "already applied", job closed. **Field:** invalid value, required field empty, selection not registered, upload missing. Plus unexplained error messages |
| `recovery.py` | An ordered list of fixes for each problem, each checked afterwards. Fixes include: **reformatting** values to match the site's message, placeholder or pattern (phone in international or national form, date formats, postcodes, emails, URLs, numbers); a slower fill method; asking the model to **correct the format, never the facts**; dismissing or removing overlays; reloading and **restoring entered answers**; waiting out server errors; going back to the form; re-uploading through the file chooser; and finally asking you, **once** |
| `verify.py` | Grades a submission on evidence: a new confirmation message, an application reference or a confirmation URL. Error banners mean rejected. Anything weaker is reported as **unverified**, never as submitted |
| `state.py` | Saves each application's progress (answers, uploads, problems, fixes, submit attempts) so it can **resume**. Keeps an event log (`runs/state/<job>.events.jsonl`) and a **ledger** (`runs/applications.json`) that blocks duplicate submissions |
| `agent.py` | The loop: open, then for each step fill, catch conditional questions, check and fix, move on; then submit, verify and record. One unexpected error in a step doesn't lose the application |

**Limits, so it never loops forever:** at most 3 attempts per problem and 40 recovery actions per application. You're asked about a problem once only. It resubmits only after something has changed, or after a temporary server or network failure, and never more than 3 times. Within a step, the same stuck screen is handed to you once, and then the agent stops.

**Statuses:** `submitted` (confirmed by evidence) · `submitted_unverified` (check your email; never retried automatically) · `already_applied` / `already_submitted` (site warning or ledger) · `job_closed` · `needs_human` · `not_submitted` (you declined) · `failed`.

Use `--force` to apply again to a job the ledger already lists. Run the same job again after an interruption and it **resumes**, reusing every answer it already worked out.

## Safety behaviour

* An application is reported **submitted** only when a confirmation appears that wasn't on the page before, or the form goes away. An error banner ("needs corrections", "missing entry", "is required") means it was **not** submitted, and you're shown the form's message.

* The agent never submits without your approval unless you pass `auto_submit=True`. Even then, it holds back if a required field couldn't be answered. A submit chosen by the navigator goes through the same gate.
* When a site emails you a security code after submitting (Greenhouse does this), the agent **pauses so you can type it in** and click Submit. It never guesses codes or reads your email.
* It **pauses for you** when it hits a CAPTCHA, a sign-in page, email verification, or a page it can't work out. Do that step in the browser window, then press Enter in the terminal. It doesn't try to bypass CAPTCHAs.
* It never uploads passports or ID documents. Marketing, job-alert and talent-pool boxes stay unticked unless you set `consents.marketing: true`.
* Buttons for signing in with a third-party account, withdrawing, deleting or cancelling are never clicked.

Respect each job site's terms of use. Some sites, including LinkedIn, restrict automated use.

## Tests (no GPU needed)

The tests live in the development copy only: `tests/` is in `.gitignore`, so a clone of the repository contains just what's needed to run the agent.

```bash
python tests/run_test.py       # standard two-step form, fake model
python tests/run_safety.py     # stops before submit; refuses to auto-submit with gaps
python tests/run_adaptive.py   # unfamiliar site through a mock Ollama server, run twice to show what it learned
python tests/run_documents.py  # documents folder: discovery, PDF/DOCX reading, CV-grounded answers, init-profile
python tests/run_ashby.py      # replica of a real Ashby form (Beamery): every field checked
python tests/run_ollama_failures.py  # runaway output, rejected schema, slow model, Ollama down → clear messages
python tests/run_prompt_size.py      # lean vs full prompts, model warm-up, no model reloads
python tests/run_thinking.py         # thinking models (Qwen3/3.5…): thinking off, wrapped JSON, slow thinking fails fast
python tests/run_greenhouse.py       # replica of a new Greenhouse board: React-Select dropdowns, 'How did you hear', work status, no submit loop
python tests/run_ask.py              # terminal prompts, your answers typed into the form, security code, saved answers reused
python tests/run_wayve.py            # Yes/No buttons, unnamed country, consent options, no false 'submitted'
python tests/run_databricks.py       # replica of the Databricks Greenhouse form: education from the CV, Country '+44', sponsorship, transcript upload, no re-asking
python tests/run_routing.py          # router: Groq-like API (rate limits, outages, bad key, schema fallback) → local; nothing personal sent
python tests/run_routing_e2e.py      # a whole application through the router, incl. the quota running out mid-way
python tests/run_guard.py            # loop guard: closed jobs, loops, repeated hand-overs, no reply, STOP, Ctrl+C, phone-only flow
python tests/run_notify.py           # Telegram (fake Bot API) two-way, ntfy, your own callback, channel failures
python tests/run_translate.py        # forms in other languages: detection, keywords, translator, a full Spanish application
python tests/run_controls.py         # Skip this job / Pause at questions, hand-overs and approval – terminal, phone, batches
python tests/run_cvfacts.py          # CV parsing: degrees and jobs in common layouts, education fields from the CV
python tests/run_chaos.py            # fault injection on an unfamiliar site (2 layouts): 19 scenarios + duplicate & resume tests
                                     # → tests/chaos/report.md with detection / recovery / completion / submission metrics
```
`run_adaptive.py` uses a site built to defeat the rules. Its buttons have unusual wording, the form is inside a web component and loads after two seconds, the phone field rejects pasted values, and the country picker is a custom dropdown.

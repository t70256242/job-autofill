# Architecture

## The loop

One application is one loop over the pages of the form. Each turn follows the same cycle:

```mermaid
flowchart TD
    G[loop guard check<br/>time · repeats · hand-overs · model budget · stop requests] --> S
    S[snapshot the page<br/>fields · buttons · errors · overlays<br/>in every frame & shadow root] --> D{page-level problem?<br/>closed job · CAPTCHA · login<br/>cookie wall · server error · session}
    D -- yes --> R[recovery: fix it, or stop, or hand to you] --> G
    D -- no --> E{form on the page?}
    E -- no --> N[open the form: known Apply button,<br/>else ask the navigator model] --> G
    E -- yes --> A[answer every field<br/>rules → saved answers → model → you]
    A --> F[fill with read-back verification<br/>several methods per widget]
    F --> C[checkpoint: re-read the step<br/>required empty? invalid? upload missing?]
    C -- problems --> R2[recovery strategies] --> C
    C -- clean --> X{Next or Submit?}
    X -- Next --> G
    X -- Submit --> P[pre-submit check: required items<br/>→ one list for you] --> AP[approval: terminal / phone] --> V[submit, then look for evidence]
    V -- confirmed --> OK[submitted + recorded]
    V -- rejected --> R2
```

Every decision and fix is written to `runs/state/<job>.events.jsonl` and passed to your `on_event`. The
application's state (answers, uploads, attempts, approval) is saved after each step, so any interruption
resumes rather than restarts.

## Modules

| module | responsibility |
|---|---|
| `api.py` | **`AutoFill`**: the public entry point. Builds the engine, notifier and agent from settings |
| `agent.py` | **`ApplicationAgent`**: the loop above. Navigation, submit, verification, hand-overs, approval |
| `guard.py` | **`LoopGuard`**: guarantees every run ends (see [reliability](reliability.md)) |
| `fields.py` | reads the page: one JS pass per frame finds fields, labels, sections, options, errors, overlays, CAPTCHAs. Skips site furniture (header, nav, language pickers) |
| `actions.py` | fills one field: strategy ladders per widget (text, select, radio, React-Select comboboxes, uploads, signatures), each verified by reading the value back |
| `rules.py` | answers from the profile without a model: contact details, eligibility, education, jobs, consents, diversity |
| `cvfacts.py` | parses degrees and jobs from CV text, and picks the CV lines relevant to a question |
| `llm.py` | prompt building and the local engines (Ollama, Claude, OpenAI-compatible) |
| `routing.py` | Groq → OpenRouter → local fallback chain, contact-detail redaction, rate-limit memory |
| `diagnose.py` | turns a snapshot into typed `Problem`s (required_empty, field_invalid, captcha, job_closed, …) |
| `recovery.py` | a plan of fix strategies per problem type, budgets, verification that the fix worked |
| `verify.py` | decides submitted / rejected / unverified from *new* evidence on the page |
| `state.py` | per-application state (resume), the event log, the ledger of submitted jobs (no duplicates) |
| `notify.py` | Telegram (two-way), ntfy, your own callback, several at once |
| `console.py` | one shared, cancellable terminal reader (so terminal and phone can race) |
| `ask.py` | `Question` / `Reply` and the terminal prompts |
| `profile.py`, `config.py` | `profile.yaml`: load, get/set, documents, validate, save |
| `documents.py`, `profile_builder.py` | find and read CV / cover letter, draft a profile from a CV |
| `sites.py`, `navigator.py` | ATS presets and per-site memory, the model that decides what to click on unfamiliar pages |
| `textmatch.py` | fuzzy option matching (`Prefs` = ordered fallback answers) |

## How an answer is chosen

For each field, in this order. The first one that gives an answer wins:

1. **What you typed earlier** for this application (when resuming)
2. **Profile rules** (`rules.py`), including education and jobs read from the CV. Recalculated on resume, so profile edits count
3. **The model's earlier answer** for this application (when resuming)
4. **Saved answers**: `answers:` in the profile and `profile.learned.yaml`
5. **Facts the model can't know** (dates, salary, legal status) → you, never the model
6. **The model**, batched per page. Short questions get the parsed CV facts plus related CV lines; open questions get the full CV and cover letter
7. **You**: once per field per run, in the terminal and on your phone

## How a value is entered

Each widget kind has a ladder of methods. After each one, the field is read back. The next is tried only if
the value didn't stick.

| widget | methods |
|---|---|
| text | fill → type → set by script |
| select | select option → set by script |
| radio / checkbox | check → click label → set by script |
| custom dropdown (React-Select etc.) | type + pick → open + pick → type + Enter on the highlighted option → arrow keys to the option → type + Enter |
| upload | set file → file chooser |

The method that works on a site is remembered for it (`site_memory/<domain>.json`) and tried first next time.
For fallback answers like "MSc Computer Science / Master's Degree", the list is read first, the best option
is picked, and then that exact label is entered.

## Data and files

| path | what |
|---|---|
| `profile.yaml`, `profile.learned.yaml`, `.env` | your configuration ([reference](configuration.md)) |
| `documents/` | CV, cover letter, transcript…, plus `documents/received/` for files sent from your phone |
| `runs/<date>-<site>/report.json` | the result of one run, with screenshots of each step |
| `runs/state/<job>.json` + `.events.jsonl` | resume state and event log per job |
| `runs/applications.json` | ledger of submitted jobs (duplicate guard) |
| `runs/llm_status.json` | rate limits being waited out |
| `runs/STOP` | create it to stop the current run |
| `site_memory/` | what worked per site |
| `.browser-profile/` | the browser's own profile (site logins persist) |

## Privacy boundaries

| data | goes to |
|---|---|
| everything | stays on your computer, except: |
| prompts (CV, questions, page text) | your local model; or Groq/OpenRouter **with name, email, phone, address, postcode and profile links replaced by placeholders** |
| screenshots | your local vision model only; never hosted models. Notifications include them unless `notify.screenshots: false` |
| notifications | your Telegram bot chat / ntfy topic / your function |

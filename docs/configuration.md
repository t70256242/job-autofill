# Configuration reference

Your configuration lives in two files next to each other:

| file | holds | share it? |
|---|---|---|
| `profile.yaml` | who you are, your answers, documents, settings | it's personal data. Keep it out of public repositories |
| `.env` | secrets: API keys, bot tokens | **never**. `config validate` flags secrets found in `profile.yaml` |

`profile.learned.yaml` holds answers you chose to save while being asked ("use this answer automatically
next time"). Edit or delete entries there freely.

## Editing

By hand, in any editor. From the command line:

```bash
python -m job_autofill config show                         # the whole profile
python -m job_autofill config get personal.email
python -m job_autofill config set work.notice_period "1 month"
python -m job_autofill config set eligibility.requires_sponsorship false     # true/false/numbers/lists understood
python -m job_autofill config set "preferences.how_did_you_hear" "[LinkedIn, Company website]"
python -m job_autofill config set education.0.end 2026-09  # list items by index
python -m job_autofill config unset work.current_salary
python -m job_autofill config set-doc cv documents/CV.pdf   # checked; 'none' unpins
python -m job_autofill config secret GROQ_API_KEY gsk_...   # goes to .env
python -m job_autofill config validate                      # errors / warnings / notes
python -m job_autofill config keys                          # every key below, with a description
```

Or from code, through `Profile.set / update / set_document / validate / save`. See [the API guide](api.md#config-api).
Every save keeps the previous version as `profile.yaml.bak`, and writes atomically: a crash can't leave half a file.

## How values are used

* **Rules first.** Contact details, links, eligibility, education, jobs, consent boxes and diversity
  questions are answered from the profile (and the CV) without a model.
* **Never guessed:** salary, right to work, sponsorship, dates (start/end months, birth). If they're missing,
  you're asked once, and can save the answer.
* **Documents:** files in `documents_dir` are found automatically (CV vs cover letter by content), and
  `documents:` pins override that. Upload fields are matched by their label: CV, cover letter, transcript,
  portfolio and so on.
* **Education** can be entries like `{institution, degree, field, start: 2023-09, end: 2024-09}`, or plain lines.
  Missing parts are filled from the CV. Months matter: forms often ask for "End date month".

## Keys

### settings – models, limits, submitting

| key | |
|---|---|
| `settings.engine` | ollama / claude / openai / none |
| `settings.keep_awake` | true (default): stop Windows sleeping while an application runs |
| `settings.log_file` | true (default): also write what you see to `runs/logs/<date>.log` |
| `settings.model` | local Ollama model, e.g. qwen2.5:3b |
| `settings.vision_model` | optional local vision model for unfamiliar pages |
| `settings.ollama_host` | Ollama address (default http://localhost:11434) |
| `settings.num_ctx` | model context window (default 8192) |
| `settings.timeout` | seconds to wait for the local model to start answering |
| `settings.fast` | hosted models tried first: groq, openrouter (keys in .env) |
| `settings.route` | fast_first / local_first / local_only |
| `settings.fast_models` | per provider model list override, e.g. {groq: [openai/gpt-oss-120b]} |
| `settings.max_minutes` | work-time limit per application (default 25) |
| `settings.max_handovers` | hand-overs to you per application before pausing (default 5) |
| `settings.human_timeout` | minutes to wait for your reply before pausing (default 30) |
| `settings.auto_submit` | submit without asking (default false) |

### notify – phone notifications

| key | |
|---|---|
| `notify.channels` | telegram and/or ntfy |
| `notify.remote_url` | your remote-desktop link (shown as a button) |
| `notify.screenshots` | attach screenshots to notifications (default true) |
| `notify.events` | human, question, approve, result |
| `notify.download_dir` | where files you send the Telegram bot are saved (default documents/received) |

### personal – who you are

| key | |
|---|---|
| `personal.first_name` |  |
| `personal.middle_name` |  |
| `personal.last_name` |  |
| `personal.preferred_name` |  |
| `personal.full_name` | only if it isn't first + last |
| `personal.pronouns` |  |
| `personal.email` |  |
| `personal.phone` |  |
| `personal.phone_country_code` | e.g. +44 |
| `personal.date_of_birth` | YYYY-MM-DD (only used if a form asks) |
| `personal.address.line1` |  |
| `personal.address.line2` |  |
| `personal.address.city` |  |
| `personal.address.region` |  |
| `personal.address.postcode` |  |
| `personal.address.country` |  |
| `personal.linkedin` |  |
| `personal.github` |  |
| `personal.website` |  |
| `personal.portfolio` |  |
| `personal.twitter` |  |

### work

| key | |
|---|---|
| `work.current_title` |  |
| `work.current_company` |  |
| `work.years_experience` |  |
| `work.notice_period` | e.g. 1 month |
| `work.available_from` | YYYY-MM-DD |
| `work.salary_expectation` | never guessed – the agent asks if this is empty |
| `work.current_salary` |  |
| `work.office_attendance` | e.g. hybrid, 3 days a week |
| `work.willing_to_relocate` | true/false |
| `work.willing_to_travel` |  |
| `work.remote` |  |

### education / experience / skills

| key | |
|---|---|
| `education` | list: {institution, degree, field, start: YYYY-MM, end: YYYY-MM, grade} |
| `experience` | list: {title, company, start, end, highlights: [...]} |
| `skills` | list |
| `languages` | list: {language, level} |
| `summary` | a few sentences |

### eligibility – never guessed

| key | |
|---|---|
| `eligibility.authorized_to_work` | {UK: true, default: false} – per country |
| `eligibility.requires_sponsorship` | true/false |
| `eligibility.work_status` | e.g. British citizen |
| `eligibility.nationality` |  |
| `eligibility.over_18` |  |
| `eligibility.driving_licence` |  |
| `eligibility.security_clearance` |  |
| `eligibility.criminal_record` |  |

### eeo – diversity questions

| key | |
|---|---|
| `eeo` | diversity answers (default: Prefer not to say) |

### consents

| key | |
|---|---|
| `consents.accept_terms` |  |
| `consents.accept_privacy` |  |
| `consents.marketing` | talent-pool / news (default false) |

### preferences

| key | |
|---|---|
| `preferences.how_did_you_hear` | string or list of fallbacks |

### documents

| key | |
|---|---|
| `documents_dir` | folder the CV / cover letter are discovered in (default documents/) |
| `documents` | pinned files: {cv, cover_letter, transcript, …} |

### answers – fixed answers

| key | |
|---|---|
| `answers` | list: {question, answer, keywords} |

### Example

```yaml
settings:
  model: qwen2.5:3b
  fast: groq
  max_minutes: 25
  human_timeout: 30
notify:
  channels: [telegram]
  remote_url: https://remotedesktop.google.com/access
personal:
  first_name: Ayo
  last_name: Doe
  email: ayo@example.com
  phone: "07700 900123"
  phone_country_code: "+44"
  address: {city: London, postcode: E1 6AN, country: United Kingdom}
  linkedin: https://linkedin.com/in/ayo-doe
work: {notice_period: 1 month, salary_expectation: "£55,000", office_attendance: hybrid}
education:
  - {institution: University of Hertfordshire, degree: MSc Computer Science, start: 2025-09, end: 2026-09}
eligibility:
  authorized_to_work: {UK: true, default: false}
  requires_sponsorship: false
consents: {accept_terms: true, accept_privacy: true, marketing: false}
preferences: {how_did_you_hear: [LinkedIn, Company website]}
documents_dir: documents
documents: {transcript: documents/transcript.pdf}
answers:
  - {question: Have you worked for us before?, answer: "No", keywords: [worked, before]}
```

### translate – forms in other languages

| key | |
|---|---|
| `translate.enabled` | `auto` (default): forms not in English are read in English behind the scenes. `false` turns this off |
| `translate.answer_language` | `english` (default) or `page`: the language of answers the model writes (e.g. "Why this job?") on such forms |

## .env

| variable | for |
|---|---|
| `GROQ_API_KEY`, `OPENROUTER_API_KEY` | hosted models (`settings.fast`) |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | Telegram notifications (`notify setup` writes them) |
| `NTFY_TOPIC`, `NTFY_SERVER`, `NTFY_TOKEN` | ntfy notifications |
| `REMOTE_DESKTOP_URL` | alternative to `notify.remote_url` |
| `ANTHROPIC_API_KEY`, `OPENAI_API_KEY` | `settings.engine: claude` / `openai` |
| `OLLAMA_HOST`, `JOB_AUTOFILL_MODEL` | defaults for the local model |

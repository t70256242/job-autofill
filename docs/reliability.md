# Reliability: what can go wrong and what happens

The design rules:
- **Fix what can be fixed**, and check every fix.
- **Hand over only what needs a person**, and only once.
- **Never submit blind or twice.**
- **Every run ends**, with its state saved so it can resume.

## Every run ends: the loop guard

Recovery strategies, the navigator and hand-overs each have their own limits. Loops can still form *between*
them: the model proposing the same click, or a page flipping between two states. `guard.py` watches the whole
run and stops it when any of these happens:

| trigger | default | result |
|---|---|---|
| work time (waiting for you doesn't count) | 25 min | `needs_human` |
| the same action on an unchanged page | 4 times | `needs_human` ("stuck in a loop: …") |
| the same problem handed to you again, even in different words | 2nd time | `needs_human` |
| hand-overs in one application | 5 | `needs_human` |
| model requests in one application | 60 | `needs_human` (protects free quotas) |
| no reply from you | 30 min | `needs_human` ("no reply within …"), paused |
| you stop it | Ctrl+C · phone **Stop** · `/stop` · `runs/STOP` · `af.stop()` · closing the browser | `stopped` |

All of these save the state as `paused`, and the same command resumes. Change the limits per run with
`--max-minutes` / `--human-timeout`, or in `settings:` / as `AutoFill(...)` arguments. The stop signal can't
be swallowed by the many `except Exception` recovery paths (`Stopped` is a `BaseException`). It's checked
at every step, after filling, before submitting, and every second while waiting for you.

## Failure catalogue

### The job and the site

| what happens | detected by | what the agent does |
|---|---|---|
| job closed / filled / expired / page doesn't exist / 404 | page text (many phrasings), HTTP 404/410, or the navigator model saying so | stops as `job_closed`. No questions, no hand-overs |
| already applied | site message or the ledger | stops as `already_applied` / `already_submitted` (override: `--force`) |
| cookie banner / pop-up over the form | overlay detection | declines non-essential cookies, closes the pop-up, or removes it |
| site menus (language, search, header, footer) | location and contents | ignored. Never asked as questions |
| login / account required (common on Workday) | password field, sign-in wording | hands over: you sign in, it carries on. It never types passwords |
| CAPTCHA | known widgets | hands over (phone: screenshot + remote-desktop link). Never solved automatically |
| emailed security code | code fields | asks you for the code (terminal or a phone reply) and types it |
| session expired | wording | reloads, restores your answers |
| server error / network failure | status, wording | waits with back-off, reloads, retries |
| the form opens in a new tab | new page in the browser | follows it |
| browser left the form by accident | URL / content | goes back or reopens the form |

### Fields

| what happens | what the agent does |
|---|---|
| required field still empty | answers again from rules/saved answers, tries another fill method, then asks you (once) |
| value rejected (format) | reformats it (phone, date, postcode, URL, numbers) to fit the site's message, fills slowly, asks the model to fix the *format* (never the facts) |
| dropdown won't take the choice | five methods, including keyboard-only. If you give a valid option the page still refuses, it goes on the pre-submit list for you to pick in the browser |
| new questions appear after an answer | filled as part of the same step |
| upload didn't stick | re-uploads, then uses the file chooser |
| required document you don't have (e.g. a transcript) | asks for it (path, or a file sent from your phone). If skipped, it's on the pre-submit list |
| a date / salary / legal fact that isn't in your profile | asks you. The model never guesses these |

### Submitting

| what happens | what the agent does |
|---|---|
| required items still empty | **doesn't submit**: one list for you, re-check, then "Submit anyway?" (default no) |
| you haven't approved | waits for terminal or phone approval (with the reply timeout). `auto_submit` skips this, but never with required items empty |
| site rejects the submission | reads its errors, fixes them, resubmits only if something changed (max 3 times) |
| "thank you" text that was already on the page | not counted: only *new* evidence is |
| no confirmation visible | `submitted_unverified`: never retried automatically, so check your email |

### Your setup

| what happens | what the agent does |
|---|---|
| `profile.yaml` has a syntax error | says which line and the likely cause (tab, unquoted colon…) before starting |
| missing contact details / documents / bad paths | `config validate` and the start of each run list them |
| document locked by another program, empty, huge | flagged by validation |
| Ollama not running / model not pulled / too slow | `check` explains. An installed model is used if the configured one isn't |
| Groq rate-limited / down / bad key | falls through to OpenRouter, then the local model. Remembered in `runs/llm_status.json` |
| no model at all | rules still answer most fields. The rest go to you |
| notification channel down | logged once. The terminal still works |
| no terminal (scheduled / server) | questions go to the phone, or are flagged. Nothing blocks for ever |
| computer goes to sleep mid-run | the browser stops and the run resumes next time (keep it awake for batches) |
| Ctrl+C / closing the browser | state saved, status `stopped` |

## Known limits

* Workday and some other systems need an account per employer. Account creation and passwords are left to you.
* A site can change its form at any time. Per-site memory adapts, but a redesign can cause a new failure. The
  report records what each fill method saw, so the cause can be found quickly.
* Notifications can't click in the browser for you. For in-browser fixes from your phone, set up remote desktop.
* Hosted-model routing has been tested against a simulation of Groq's documented behaviour. Run `check` to
  test the real service with your key.

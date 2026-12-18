# Changelog

## 0.9.1
- Telegram: dropped connections (`httpx.ReadError`, common on Windows) are retried instead of crashing. `notify setup` keeps waiting for your Start message, and reports a network problem differently from a bad token. A send that may already have arrived is never repeated, so you never get duplicate messages.

## 0.9.0
- **Forms in other languages.**
  - Page language detection.
  - Labels and options translated to English in memory (built-in word list, then the model, cached).
  - Answers mapped back to the form's own options.
  - Button, confirmation, closed-job, duplicate and field-error words in es/fr/de/it/pt/nl.
  - Accent-insensitive option matching.
  - Placeholder options ("Selecciona…", "Bitte wählen") recognised.
  - Settings `translate.enabled` and `translate.answer_language`.
- **Skip this job / Pause at every intervention.**
  - Terminal: `:skip` and `:pause` at questions; `skip` and `pause` at hand-overs and at "Submit now?".
  - Telegram: buttons on every question, hand-over and approval; `/stop` now pauses.
  - Batches move on after a skip and stop after a pause.
  - New result statuses: `skipped` and `paused`.
- **Production.**
  - `pyproject.toml` with a `job-autofill` command.
  - Daily log file (`settings.log_file`).
  - `cleanup` command, which keeps application records and saved progress.
  - Windows kept awake during runs (`settings.keep_awake`).
  - `check` reviews the profile and phone setup.
  - Batch summary.
  - `--version`.
  - `.gitignore` and `.env.example`.
- Docs:
  - `setup-guide.md` (Telegram + Chrome Remote Desktop on Windows)
  - `languages.md`
  - `operations.md`

## 0.8.0
- `AutoFill` facade, config API and `config` commands, phone notifications (Telegram two-way, ntfy, callback).
- Loop guard: time limit, repeat detection, hand-over limits, reply timeout, STOP file / `/stop` / Ctrl+C.
- Closed and 404 jobs stop at once; site menus are no longer treated as questions. Full `docs/` folder.

## 0.7.x
- Groq → OpenRouter → local routing with contact details removed; CV facts parser; Databricks fixes.

## 0.6.0
- Autonomous detect → diagnose → plan → correct → verify → resume, with metrics and chaos tests.

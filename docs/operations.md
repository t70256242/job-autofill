# Running it day to day

## Install as a command

From the project folder, with your venv active:

```powershell
pip install -e .
playwright install chromium
job-autofill --version
job-autofill apply "https://jobs.example.com/123"     # same as python -m job_autofill apply …
```

`-e` (editable) means changes to the code take effect without reinstalling. In another project, `pip install -e C:\path\to\job-autofill` makes `import job_autofill` work there too.

## Skip or pause, whenever it asks you something

| Where | Terminal | Phone (Telegram) |
|---|---|---|
| a question | `:skip` or `:pause` | **⏭ Skip this job**, **⏸ Pause** (and **Skip question** to skip just that one) |
| help needed (hand-over) | `skip` or `pause` (Enter = done) | **⏭ Skip this job**, **⏸ Pause**, **✅ Done** |
| Submit now? | `skip` or `pause` (`y` / `N` as before) | **⏭ Skip this job**, **⏸ Pause**, **Submit**, **Don't submit** |
| any time | Ctrl+C or create `runs/STOP` | send `/stop` |

- **Skip this job:** the application is left as it is and recorded as `skipped`. In a batch, the next job starts. Running the URL again later carries on from where it was.
- **Pause:** progress is saved (`paused`). A batch stops there. The same command carries on.
- Nothing is ever submitted when you skip or pause.

From your own code, `result.status` is `"skipped"` or `"paused"`, and `apply_many` already moves on after a skip and stops after a pause.

## Logs

Everything shown in the terminal is also appended to `runs/logs/YYYY-MM-DD.log`, one file per day with timestamps. Turn it off with `settings.log_file: false`. In your own code:

```python
from job_autofill import AutoFill, DailyLog
af = AutoFill("profile.yaml", log=DailyLog("runs/logs"))
```

Logs contain the values typed into forms, so they stay on your computer and are ignored by git.

## Disk space

Each run keeps screenshots and a report under `runs/`. To tidy up:

```powershell
job-autofill cleanup --dry-run          # show what would go
job-autofill cleanup --older-than 30    # delete screenshots/pages of runs older than 30 days, and old logs
```

Cleanup never touches `runs/applications.json`, the record that prevents applying twice. It also leaves `runs/state/`, which lets paused applications carry on, and each run's `report.json`.

## Keeping the PC awake

While an application runs, Windows is told not to sleep; it goes back to normal afterwards. Turn this off with `settings.keep_awake: false`. To reach the PC by remote desktop between runs, set Windows sleep to *Never* when plugged in.

## Health check

```powershell
job-autofill check
```

It shows:
- problems in `profile.yaml` (missing contact details, bad email, documents not found, secrets in the wrong file)
- whether phone notifications are set up
- whether each model route answers, and how fast.

## Git: what is and isn't committed

`.gitignore` keeps the repository to what any user needs to run the agent:

| Committed | Never committed |
|---|---|
| `job_autofill/`, `docs/`, `examples/` | `profile.yaml`, `profile.learned.yaml`, backups |
| `README.md`, `CHANGELOG.md`, `requirements.txt`, `pyproject.toml` | `.env` (keys and tokens) |
| `profile.example.yaml`, `.env.example` | `documents/` (CV, cover letter, signature) |
| `.gitignore` | `runs/`, `site_memory/`, `.browser-profile/`, logs |
| | test reports, `tests/`, `deliverables/`, zips |
| | `.venv/`, `__pycache__/`, `.idea/`, build output |

First-time setup:

```powershell
git init
git add .
git status        # check: no profile.yaml, .env or documents/ in the list
git commit -m "job_autofill 0.9.0"
```

If you committed personal files before this `.gitignore` existed, take them out of git while keeping them on disk: `git rm --cached profile.yaml .env` and `git rm -r --cached documents runs site_memory`. Then commit. Files already pushed to a remote stay in its history, so if a key or token was pushed, revoke it and create a new one.

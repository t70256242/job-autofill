# Quick start

## 1. Install

```bash
python -m venv .venv
.venv\Scripts\activate            # Windows   (macOS/Linux: source .venv/bin/activate)
pip install -r requirements.txt
playwright install chromium
```

For a local model, install [Ollama](https://ollama.com) and pull a small model:

```bash
ollama pull qwen2.5:3b
```

## 2. Your documents and profile

Put your CV and cover letter in `documents/`. The file names don't matter; the agent tells CV from cover
letter by their content. Then draft a profile from the CV:

```bash
python -m job_autofill init-profile          # writes profile.yaml (or profile.draft.yaml if one exists)
python -m job_autofill config validate       # lists anything missing or wrong
```

Fill in what the CV can't tell it. The agent never guesses these:

```bash
python -m job_autofill config set eligibility.requires_sponsorship false
python -m job_autofill config set "eligibility.authorized_to_work" "{UK: true, default: false}"
python -m job_autofill config set work.salary_expectation "£55,000"
python -m job_autofill config set-doc transcript documents/transcript.pdf
```

## 3. Faster answers (optional, free)

```bash
python -m job_autofill config secret GROQ_API_KEY gsk_...     # stored in .env, never in profile.yaml
python -m job_autofill config set settings.fast groq
python -m job_autofill check                                   # speed of each route, quota left, what stays private
```

## 4. Phone notifications (optional, free)

```bash
python -m job_autofill notify setup          # Telegram: about 2 minutes, guided
```

See [notifications](notifications.md) for ntfy and remote-desktop links.

## 5. Apply

```bash
python -m job_autofill apply "https://boards.greenhouse.io/company/jobs/123"
python -m job_autofill batch jobs.txt        # one link per line
```

How a run goes:

1. The browser opens and the agent fills each step. A question it can't answer comes to you in the terminal and on your phone. The first answer wins.
2. Before submitting, it lists anything still missing. You complete those items in the browser.
3. It asks **Submit now?** and waits for your yes.
4. It reports **submitted** only with evidence: a confirmation message, a reference number or a confirmation page.

To stop at any time, use any of these: **Ctrl+C**, the **Stop** button on your phone, `/stop` in Telegram, or an
empty file named `STOP` in `runs/`. Progress is saved, and running the same command again resumes where it left off.

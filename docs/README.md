# job_autofill documentation

job_autofill fills in job applications in a real browser from your profile and documents. It answers new
questions with a model, fixes what goes wrong, checks with you before submitting, and proves the submission
worked. It runs from the command line or inside your own Python code.

| Read this | When you want to |
|---|---|
| [Quick start](quickstart.md) | install it, set it up, and run your first application |
| [Using it from your code](api.md) | call it from another program: `AutoFill`, results, events, the config API |
| [Configuration reference](configuration.md) | know every key in `profile.yaml` and `.env`, and the `config` commands |
| [Phone notifications](notifications.md) | get alerts on your phone with a screenshot, and answer or approve from there |
| [Telegram + Chrome Remote Desktop setup](setup-guide.md) | set up your phone step by step (Windows) |
| [Forms in other languages](languages.md) | apply to jobs whose forms aren't in English |
| [Running it day to day](operations.md) | install it as a command, logs, cleanup, skip/pause, git |
| [Architecture](architecture.md) | understand how it works inside, module by module |
| [Reliability](reliability.md) | know what can go wrong, what the agent does about it, and how every run is guaranteed to end |
| [Troubleshooting](troubleshooting.md) | fix a specific problem |
| [Extending it](extending.md) | add a rule, a site adapter, a notification channel or a model provider |

## The 30-second version

```python
from job_autofill import AutoFill

result = AutoFill("profile.yaml").apply_sync("https://jobs.example.com/123")
print(result.status)      # submitted / needs_human / job_closed / …
print(result.message)     # why, in plain words
print(result.report_path) # everything it did, field by field
```

```bash
python -m job_autofill apply "https://jobs.example.com/123"
```

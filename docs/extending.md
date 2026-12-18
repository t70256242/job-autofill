# Extending job_autofill

Every extension point below has tests to copy from in `tests/`. Run the suite after a change (see the bottom).

## A new rule (answer a question from the profile, no model)

`rules.py` has two lists:
- `TEXT_RULES` for typed answers
- `CHOICE_RULES` for options: radio, select, toggle, combobox

Each entry is a label regex plus a function `(profile, field) -> value`.

```python
# CHOICE_RULES: "Are you willing to work night shifts?"  (add work.night_shifts to the profile)
(r"\bnight shifts?\b", lambda p, f: _yn(p.get("work.night_shifts"))),
```

Return `None` for "don't know": the field then goes to saved answers, the model or you. Return
`Prefs([...])` for ordered fallbacks matched against the options. Facts the model mustn't guess: return
`Answer(None, "profile", needs_review=True, note="…")` so the person is asked. Add the key to `KNOWN_KEYS`
in `config.py` so validation and the docs know about it.

## A site adapter (an applicant-tracking system that needs special handling)

First, check whether it needs one. Most sites work through the generic path plus per-site memory. Only when a
site has a genuinely different flow, add a `Preset` in `sites.py`:

```python
# already included: greenhouse, lever, workday, ashby, smartrecruiters, workable, bamboohr, teamtailor,
# icims, taleo, successfactors, linkedin, indeed. A new one looks like this:
Preset("pinpoint", hosts=("pinpointhq.com",), dom_markers=("pinpoint",),
       entry_texts=("Apply for this job",), next_texts=("Next",), submit_texts=("Submit application",),
       option_selectors=("[role=option]",), strategies={"combobox": "type_arrow_enter"})
```

Never hard-code selectors for one employer's page. Build a test page in `tests/site/` that imitates the
behaviour (see `databricks_like.html`, built from an inspection of the real form) and a runner like
`run_databricks.py`.

## A notification channel

Subclass `Notifier` (`notify.py`). `send` is enough for one-way. Implement `human_needed`, `ask` and
`approve` for two-way. Errors must never escape: wrap with `@_safe`.

```python
class SlackNotifier(Notifier):
    name = "Slack"
    async def send(self, text, *, photo=None, url="", buttons=None):
        await self.client.chat_postMessage(channel=self.channel, text=f"{text}\n{url}")
```

Or, without a class: `CallbackNotifier(fn, ask_fn=None)` ([notifications](notifications.md#your-own-channel)).

<a id="model-provider"></a>
## A model provider

Any OpenAI-compatible API works through `RemoteEngine`. Add a preset to `PROVIDERS` in `routing.py`:

```python
"cerebras": {"base_url": "https://api.cerebras.ai/v1", "key_env": "CEREBRAS_API_KEY",
             "models": ["llama-3.3-70b"], "label": "Cerebras"},
```

Then `settings.fast: [groq, cerebras]`. For anything else, subclass `AnswerEngine` and implement
`async complete_json(system, prompt, schema, images=None) -> dict`. Prompt building, batching and the
loop guard's model counter all work through that one method.

## Hooks without changing the package

| hook | how |
|---|---|
| progress / logging / metrics | `AutoFill(on_event=fn)` and `log=fn` |
| your own question / approval / hand-over UI | `ask=`, `confirm_submit=`, `on_human_needed=` ([API](api.md#your-ui)) |
| per-job documents | `apply(url, cv=…, cover_letter=…)` |
| pre-filtering jobs | `state.Ledger("runs/applications.json").lookup(url)` |

## Tests

No GPU or network needed: fake Ollama, Groq and Telegram servers and imitation job sites are included.

```bash
cd tests
python run_guard.py         # loop guard, closed jobs, STOP/Ctrl+C, phone-only flow
python run_notify.py        # Telegram / ntfy / callback notifications
python run_databricks.py    # a real-form replica: education from CV, dropdowns, pre-submit list
python run_routing.py       # Groq → local fallback, redaction
python run_chaos.py         # 21 fault-injection scenarios with metrics → chaos/report.md
```

The full list is in the README.

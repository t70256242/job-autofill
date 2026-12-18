"""LLM engines. Local Ollama is the default; Claude / OpenAI-compatible APIs are also supported.

Every engine only has to implement ``complete_json(system, prompt, schema, images)``.
The base class handles batching, prompt building and validating the model's answers.
"""
from __future__ import annotations

import base64
import datetime as _dt
import json
import os
import re
import time
from dataclasses import dataclass
from typing import Any

from .fields import Field
from .profile import Profile
from .rules import Answer
from .textmatch import decline_option, match_option


@dataclass
class JobContext:
    url: str = ""
    title: str = ""
    company: str = ""
    description: str = ""     # job ad / page text (trimmed)
    errors: list[str] | None = None  # validation errors shown after a failed attempt


SYSTEM_PROMPT = """You fill in job application forms on behalf of a candidate, using their profile.

Rules:
- Use only facts in the candidate profile, their CV text, their cover letter and previous answers.
  If the profile and CV disagree, the profile wins (it is newer). Never invent employers, dates, degrees,
  certifications, licences, salaries, legal/visa status, criminal history or any other fact.
- The cover letter was written for some employer; reuse its strengths and phrasing, but never carry over
  another company's name, role title or details that don't fit this job.
- If a factual question is not covered by the profile, return null and set needs_review=true. Do not guess.
- Choice questions (select, radio, combobox): value must be EXACTLY one of the given option strings.
  checkbox_group: value is a list of option strings. Single checkbox: value is true or false.
- Diversity/EEO questions not covered by the profile: choose the "prefer not to say"/"decline" style option.
- Open questions (motivation, "why this company", "tell us about..."): write in the first person as the
  candidate, specific to this job and company, grounded in the profile. Plain text, no markdown,
  no placeholders like [Company]. Keep under maxlength if given; default 80-180 words unless the question
  asks for more (cover letter fields: 200-300 words).
- Dates for input_type=date must be YYYY-MM-DD. Numbers for input_type=number must be digits only.
- reusable=true only if the same answer would be right for any employer (e.g. notice period),
  false if it mentions this company/role.
- Return one entry per field you were given, using the field's id."""

ANSWER_SCHEMA = {
    "type": "object",
    "properties": {
        "answers": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "value": {"type": ["string", "boolean", "array", "null"], "items": {"type": "string"}},
                    "needs_review": {"type": "boolean"},
                    "reusable": {"type": "boolean"},
                    "note": {"type": "string"},
                },
                "required": ["id", "value", "needs_review", "reusable"],
            },
        }
    },
    "required": ["answers"],
}


class EngineError(RuntimeError):
    pass


class _Runaway(Exception):
    pass


class _SchemaRejected(Exception):
    pass


class _ThinkUnsupported(Exception):
    pass


class _TooSlow(Exception):
    pass


def _describe(e: BaseException) -> str:
    """Exception text that is never empty (httpx timeouts often have no message)."""
    msg = str(e).strip()
    if isinstance(e, EngineError) and msg:
        return msg
    return f"{type(e).__name__}: {msg}" if msg else type(e).__name__


class AnswerEngine:
    """Base class. Subclasses implement ``complete_json``."""

    #: how many fields to send per request (small local models do better with fewer)
    batch_size: int = 25
    #: how much job/page text to include in prompts
    context_chars: int = 8000
    #: whether complete_json accepts screenshots
    supports_images: bool = False
    #: how much CV / cover-letter text to include (characters)
    cv_chars: int = 15000
    letter_chars: int = 6000

    async def complete_json(self, system: str, prompt: str, schema: dict,
                            images: list[bytes] | None = None) -> dict:  # pragma: no cover
        raise NotImplementedError

    async def answer(self, fields: list[Field], profile: Profile, ctx: JobContext) -> dict[str, Answer]:
        """Short factual questions get a lean prompt (no long CV/job text); open questions get the full one.
        Keeping prompts small matters a lot for local models running partly on the CPU."""
        out: dict[str, Answer] = {}
        open_q = [f for f in fields if is_open_question(f)]
        short_q = [f for f in fields if not is_open_question(f)]
        for group, lean in ((short_q, True), (open_q, False)):
            for i in range(0, len(group), self.batch_size):
                batch = group[i:i + self.batch_size]
                if lean:
                    prompt = build_prompt(batch, profile, ctx, min(self.context_chars, 1200),
                                          cv_chars=min(self.cv_chars, 1500), letter_chars=0, lean=True)
                else:
                    prompt = build_prompt(batch, profile, ctx, self.context_chars,
                                          cv_chars=self.cv_chars, letter_chars=self.letter_chars)
                data = await self.complete_json(SYSTEM_PROMPT, prompt, ANSWER_SCHEMA)
                by_id = {f.id: f for f in batch}
                for a in (data or {}).get("answers", []) or []:
                    fid = str(a.get("id"))
                    if fid in by_id:
                        out[fid] = _validated(by_id[fid], a)
        return out


OPEN_RE = re.compile(r"\b(why|tell us|describe|explain|cover letter|motivation|about (yourself|you)|example|"
                     r"introduc|summar|what (excites|interests|attracts)|how (did|would|have) you|approach|"
                     r"experience (with|in|of)|achievement|challenge|project|anything else)\b", re.I)


def is_open_question(f: Field) -> bool:
    """Needs the full CV/job text: free-text answers to open questions."""
    if f.kind not in ("text", "textarea", "richtext"):
        return False
    return f.kind in ("textarea", "richtext") and bool(OPEN_RE.search(f.question)) or \
        bool(OPEN_RE.search(f.question) and len(f.question) > 25)


def _validated(f: Field, a: dict) -> Answer:
    """Coerce/validate what the model returned so it fits the field."""
    value = a.get("value")
    needs_review = bool(a.get("needs_review"))
    note = a.get("note", "") or ""
    if isinstance(value, str) and value.strip().lower() in ("", "null", "none", "n/a", "unknown"):
        value = None
    if f.kind in ("select", "radio", "toggle") and value is not None and f.options:
        opt = match_option(value, f.options) or (
            decline_option(f.options) if re.search(r"prefer not|decline", str(value), re.I) else None)
        if opt is None:
            value, needs_review, note = None, True, f"model answer {a.get('value')!r} is not an option"
        else:
            value = opt["label"]
    elif f.kind == "checkbox_group" and value is not None:
        vals = value if isinstance(value, list) else [value]
        value = [o["label"] for v in vals if (o := match_option(v, f.options))]
    elif f.kind == "checkbox" and isinstance(value, str):
        value = value.strip().lower() in ("true", "yes", "1", "checked")
    if value is None and f.required:
        needs_review = True
    return Answer(value=value, source="llm", needs_review=needs_review,
                  reusable=bool(a.get("reusable")), note=note)


def build_prompt(fields: list[Field], profile: Profile, ctx: JobContext, context_chars: int = 8000, *,
                 cv_chars: int = 15000, letter_chars: int = 6000, lean: bool = False) -> str:
    parts = [f"Today's date: {_dt.date.today().isoformat()}",
             "## Candidate profile\n" + profile.for_prompt(lean=lean)]
    facts = cv_facts_for_prompt(profile)
    if facts:
        parts.append(facts)
    if lean:
        # short factual questions: the CV lines related to them, wherever they are in the CV
        # (the first 1,500 characters of a CV rarely contain the education section)
        from .cvfacts import relevant_chunks
        rel = relevant_chunks(profile.document_text("cv"),
                              [f.question + " " + " ".join(o.get("label", "") for o in f.options[:15])
                               for f in fields], budget=cv_chars)
        if rel:
            parts.append("## CV lines related to these questions\n" + rel)
    else:
        parts += documents_for_prompt(profile, cv_chars, letter_chars)
    job = "\n".join(x for x in (f"URL: {ctx.url}" if ctx.url else "",
                                f"Page title: {ctx.title}" if ctx.title else "",
                                f"Company: {ctx.company}" if ctx.company else "") if x)
    if ctx.description:
        job += "\n\nJob / page text:\n" + ctx.description[:context_chars]
    parts.append("## Job\n" + (job or "(unknown)"))
    if ctx.errors:
        parts.append("## Validation errors shown by the form last time\n" + "\n".join(ctx.errors))
    parts.append("## Fields to answer\n" + json.dumps([f.describe() for f in fields], ensure_ascii=False, indent=1))
    return "\n\n".join(parts)


def cv_facts_for_prompt(profile: Profile) -> str:
    """Degrees and jobs read from the CV, one per line (most recent first)."""
    try:
        lines = [f"Education: {e.describe()}" for e in profile.education()]
        f = profile.cv_facts()
        for j in sorted(f.jobs, key=lambda j: j.start, reverse=True)[:6]:
            lines.append(f"Job: {j.title} at {j.company} ({j.start} – {'present' if j.current else j.end})")
    except Exception:
        return ""
    return ("## Key facts from the CV\n" + "\n".join(lines)) if lines else ""


def documents_for_prompt(profile: Profile, cv_chars: int, letter_chars: int) -> list[str]:
    out = []
    for key, title, limit in (("cv", "Candidate CV (full text)", cv_chars),
                              ("cover_letter", "Candidate's existing cover letter", letter_chars)):
        text = profile.document_text(key) if limit else ""
        if text:
            cut = text[:limit] + ("\n[...truncated]" if len(text) > limit else "")
            out.append(f"## {title}\n{cut}")
    return out


def _parse_json(text: str) -> dict:
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S).strip()   # inline reasoning from some models
    text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.M).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, re.S)
        if m:
            return json.loads(m.group(0))
        raise


# ============================================================================ Ollama (local)
PREFERRED_MODELS = ["qwen2.5:7b", "qwen2.5:3b", "llama3.1:8b", "llama3.2:3b", "qwen3.5:4b", "qwen3:4b",
                    "gemma3:4b", "mistral:7b", "phi4-mini", "qwen2.5:14b"]


def pick_installed_model(installed: set[str]) -> str | None:
    """Best installed chat model for form answers (small, non-thinking first; never embedding/vision models)."""
    names = {n.removesuffix(":latest"): n for n in installed}
    for want in PREFERRED_MODELS:
        if want in names:
            return names[want]
    usable = [n for n in sorted(installed) if not re.search(r"embed|vision|\bvl\b|vl:|llava|whisper|bge|minilm", n)]
    return usable[0] if usable else None


class OllamaEngine(AnswerEngine):
    """Local models through Ollama (https://ollama.com). Uses JSON-schema structured output.

    Good starting points: a 7B–14B instruct model for answers (e.g. ``qwen2.5:14b``,
    ``llama3.1:8b``) and optionally a vision model (e.g. ``qwen2.5vl:7b``) so the navigator can
    look at screenshots of unfamiliar pages.
    """

    def __init__(self, model: str = "qwen2.5:7b", host: str | None = None, *,
                 vision_model: str | None = None, num_ctx: int = 8192, temperature: float = 0.2,
                 batch_size: int = 6, context_chars: int = 2500, cv_chars: int = 5000,
                 letter_chars: int = 2000, max_tokens: int = 2048, first_token_timeout: float = 300,
                 max_seconds: float = 300, max_think_seconds: float = 90, keep_alive: str = "15m",
                 think: bool | None = None, fallback_to_installed: bool = False,
                 log: Any = None):
        import httpx
        self._httpx = httpx
        self.model = model
        self.vision_model = vision_model
        self.host = (host or os.environ.get("OLLAMA_HOST") or "http://localhost:11434").rstrip("/")
        if not self.host.startswith("http"):
            self.host = "http://" + self.host
        if "://0.0.0.0" in self.host:          # OLLAMA_HOST=0.0.0.0 is a listen address, not one to connect to
            self.host = self.host.replace("0.0.0.0", "127.0.0.1")
        self.num_ctx = num_ctx
        self.temperature = temperature
        self.batch_size = batch_size
        self.context_chars = context_chars
        self.cv_chars = cv_chars
        self.letter_chars = letter_chars
        self.max_tokens = max_tokens            # hard cap on output: a model can't run on forever
        self.first_token_timeout = first_token_timeout  # covers loading the model + reading the prompt
        self.max_seconds = max_seconds
        self.max_think_seconds = max_think_seconds
        self.keep_alive = keep_alive
        self.think = think
        self.supports_images = bool(vision_model)
        self.log = log or (lambda m: None)
        self.fallback_to_installed = fallback_to_installed  # model not pulled → use an installed one instead
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(connect=10, read=first_token_timeout,
                                                               write=60, pool=30))
        self._checked = False
        self._json_mode_only = False            # set if this Ollama rejects JSON-schema formats
        self.last_stats: dict = {}

    async def check(self) -> None:
        """Fail early with a helpful message if Ollama isn't running or the model isn't pulled."""
        if self._checked:
            return
        try:
            r = await self._client.get(f"{self.host}/api/tags", timeout=10)
            r.raise_for_status()
        except Exception as e:
            raise EngineError(f"Can't reach Ollama at {self.host} ({_describe(e)}). Start it with `ollama serve`.") from e
        have = {m.get("name", "") for m in r.json().get("models", [])}
        missing = lambda m: m not in have and f"{m}:latest" not in have  # noqa: E731
        if missing(self.model) and self.fallback_to_installed:
            pick = pick_installed_model(have)
            if pick:
                self.log(f"· model '{self.model}' isn't installed – using '{pick}' (set settings.model in profile.yaml)")
                self.model = pick
        for m in filter(None, (self.model, self.vision_model)):
            if missing(m):
                hint = f" Installed: {', '.join(sorted(have))}." if have else ""
                raise EngineError(f"Ollama model '{m}' isn't pulled. Run: ollama pull {m}.{hint}")
        self._checked = True

    async def capabilities(self, model: str) -> set[str]:
        """Model capabilities from Ollama's /api/show (e.g. {'completion', 'thinking', 'vision'})."""
        cache = self.__dict__.setdefault("_caps", {})
        if model not in cache:
            try:
                r = await self._client.post(f"{self.host}/api/show", json={"model": model}, timeout=20)
                caps = set(r.json().get("capabilities") or [])
            except Exception:
                caps = set()
            if not caps and re.search(r"qwen3|deepseek-r1|qwq|magistral|gpt-oss|phi4-reasoning", model, re.I):
                caps = {"completion", "thinking"}   # older Ollama without capabilities: go by the name
            cache[model] = caps
        return cache[model]

    async def warmup(self) -> None:
        """Load the model into memory now (an empty chat request), so the first form question doesn't wait for it.
        Uses the same num_ctx as real requests – a different value would make Ollama reload the model."""
        try:
            await self.check()
            await self._client.post(f"{self.host}/api/chat", timeout=self.first_token_timeout,
                                    json={"model": self.model, "messages": [], "keep_alive": self.keep_alive,
                                          "options": {"num_ctx": self.num_ctx}})
        except Exception:
            pass  # a real request will report any problem properly

    async def gpu_report(self) -> list[dict]:
        """How much of each loaded model sits in GPU memory (from Ollama's /api/ps)."""
        try:
            r = await self._client.get(f"{self.host}/api/ps", timeout=10)
            out = []
            for m in r.json().get("models", []):
                size, vram = m.get("size") or 0, m.get("size_vram") or 0
                out.append({"name": m.get("name"), "size_gb": round(size / 1e9, 1), "gpu_pct": round(100 * vram / size) if size else 0})
            return out
        except Exception:
            return []

    async def complete_json(self, system: str, prompt: str, schema: dict,
                            images: list[bytes] | None = None) -> dict:
        await self.check()
        model = self.vision_model if images and self.vision_model else self.model
        user: dict[str, Any] = {"role": "user", "content": prompt}
        if images and self.vision_model:
            user["images"] = [base64.b64encode(b).decode() for b in images]
        body: dict[str, Any] = {
            "model": model, "stream": True, "keep_alive": self.keep_alive,
            "format": "json" if self._json_mode_only else schema,
            "messages": [{"role": "system", "content": system + "\nRespond only with JSON matching this schema: "
                          + json.dumps(schema)}, user],
            "options": {"num_ctx": self.num_ctx, "temperature": self.temperature, "num_predict": self.max_tokens},
        }
        if self.think is not None:
            body["think"] = self.think
        elif "thinking" in await self.capabilities(model):
            body["think"] = False   # "thinking" models (Qwen3/3.5, DeepSeek-R1…) can think for minutes before answering
        errors: list[str] = []
        for attempt in range(3):
            try:
                content = await self._stream(body)
                return _parse_json(content)
            except _ThinkUnsupported:               # this Ollama/model doesn't accept the think flag
                body.pop("think", None)
                errors.append("think flag not supported")
            except _TooSlow as e:                   # retrying a slow model just multiplies the wait
                raise EngineError(str(e)) from None
            except _SchemaRejected as e:          # older Ollama: no JSON-schema support → plain JSON mode
                self._json_mode_only = True
                body["format"] = "json"
                errors.append(str(e))
            except _Runaway as e:                 # endless whitespace/rambling → retry colder
                errors.append(str(e))
                body["options"]["temperature"] = 0
            except json.JSONDecodeError as e:
                errors.append(f"invalid JSON ({e.msg})")
                body["options"]["temperature"] = 0
                if body.get("think") is False and body.get("format") != "json":
                    body["format"] = "json"         # some models ignore a JSON schema with thinking off
            except self._httpx.TimeoutException as e:
                raise EngineError(
                    f"Ollama didn't respond within {self.first_token_timeout:.0f}s ({type(e).__name__}). The model may "
                    f"still be loading, or be too big for your GPU and running on the CPU. Try a smaller model "
                    f"(--model qwen2.5:7b), a smaller context (--num-ctx 8192), or close other GPU apps.") from e
            except self._httpx.HTTPError as e:
                raise EngineError(f"Ollama connection problem at {self.host}: {_describe(e)}") from e
        raise EngineError("Ollama gave no usable answer after 3 tries: " + "; ".join(errors))

    async def _stream(self, body: dict) -> str:
        """Stream the reply so a runaway generation is caught in seconds instead of hanging until a timeout."""
        t0 = time.monotonic()
        parts: list[str] = []
        size = chunks = thinking = 0
        stats: dict = {}
        async with self._client.stream("POST", f"{self.host}/api/chat", json=body) as r:
            if r.status_code >= 400:
                text = (await r.aread()).decode("utf-8", "ignore")[:400]
                if "think" in body and re.search(r"think", text, re.I):
                    raise _ThinkUnsupported(text)
                if body.get("format") != "json" and re.search(r"format|schema|grammar", text, re.I):
                    raise _SchemaRejected(f"Ollama rejected the JSON schema ({text[:120]})")
                if "not found" in text.lower():
                    raise EngineError(f"Ollama: model '{body['model']}' not found. Run: ollama pull {body['model']}")
                raise EngineError(f"Ollama error {r.status_code}: {text}")
            async for line in r.aiter_lines():
                if not line.strip():
                    continue
                chunk = json.loads(line)
                if chunk.get("error"):
                    raise EngineError(f"Ollama error: {chunk['error']}")
                msg = chunk.get("message") or {}
                if msg.get("thinking"):
                    thinking += len(msg["thinking"])
                    stats.setdefault("thinking_started_s", round(time.monotonic() - t0, 1))
                    if not parts and time.monotonic() - t0 > self.max_think_seconds:
                        raise _TooSlow(f"model '{body['model']}' spent over {self.max_think_seconds:.0f}s 'thinking' without "
                                       f"answering. Use a non-thinking model (e.g. --model qwen2.5:7b), or a newer Ollama "
                                       f"that can switch thinking off for it.")
                piece = msg.get("content", "")
                if piece:
                    if not parts:
                        stats["first_token_s"] = round(time.monotonic() - t0, 1)
                    parts.append(piece)
                    size += len(piece)
                if chunk.get("done"):
                    stats.update(eval_count=chunk.get("eval_count"), load_s=round((chunk.get("load_duration") or 0) / 1e9, 1),
                                 prompt_tokens=chunk.get("prompt_eval_count"), done_reason=chunk.get("done_reason"))
                    break
                chunks += 1
                if size > 300 and chunks % 25 == 0 and not "".join(parts)[-300:].strip():
                    raise _Runaway("model produced only blank output")
                if time.monotonic() - t0 > self.max_seconds:
                    raise _TooSlow(f"model was still writing after {self.max_seconds:.0f}s"
                                   + (f" (it spent the time 'thinking': {thinking:,} characters)" if thinking > size else "")
                                   + ". Try a smaller or non-thinking model, e.g. --model qwen2.5:7b.")
        stats["total_s"] = round(time.monotonic() - t0, 1)
        stats["thinking_chars"] = thinking
        self.last_stats = stats
        text = "".join(parts)
        if stats.get("done_reason") == "length":
            # hit max_tokens: usable only if the JSON happens to be complete
            try:
                _parse_json(text)
            except Exception:
                why = " – the model used them up 'thinking'" if thinking > size else ""
                raise _Runaway(f"answer was cut off at {self.max_tokens} tokens{why}") from None
        if not text.strip():
            raise _Runaway("model returned an empty answer")
        return text

    async def aclose(self):
        await self._client.aclose()


# ============================================================================ Claude (API)
class ClaudeAnswerEngine(AnswerEngine):
    """Anthropic API (set ANTHROPIC_API_KEY)."""
    supports_images = True

    def __init__(self, model: str = "claude-sonnet-5-5", api_key: str | None = None, max_tokens: int = 8000):
        from anthropic import AsyncAnthropic
        self.client = AsyncAnthropic(api_key=api_key or os.environ.get("ANTHROPIC_API_KEY"))
        self.model = model
        self.max_tokens = max_tokens

    async def complete_json(self, system: str, prompt: str, schema: dict,
                            images: list[bytes] | None = None) -> dict:
        content: list[dict] = [{"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                                           "data": base64.b64encode(b).decode()}}
                               for b in images or []]
        content.append({"type": "text", "text": prompt})
        msg = await self.client.messages.create(
            model=self.model, max_tokens=self.max_tokens, system=system,
            tools=[{"name": "respond", "description": "Return the result.", "input_schema": schema}],
            tool_choice={"type": "tool", "name": "respond"},
            messages=[{"role": "user", "content": content}])
        for block in msg.content:
            if block.type == "tool_use":
                return block.input
        return {}


# ============================================================================ OpenAI-compatible
class OpenAICompatibleEngine(AnswerEngine):
    """OpenAI, Azure, LM Studio, vLLM, OpenRouter... (pip install openai)."""

    def __init__(self, model: str, api_key: str | None = None, base_url: str | None = None):
        from openai import AsyncOpenAI
        self.client = AsyncOpenAI(api_key=api_key or "none", base_url=base_url)
        self.model = model

    async def complete_json(self, system, prompt, schema, images=None) -> dict:
        resp = await self.client.chat.completions.create(
            model=self.model, response_format={"type": "json_object"},
            messages=[{"role": "system", "content": system + "\nReply with JSON matching this schema: "
                       + json.dumps(schema)}, {"role": "user", "content": prompt}])
        return _parse_json(resp.choices[0].message.content or "{}")


class NoLLMEngine(AnswerEngine):
    """Profile/rules only: unknown questions are left for you."""

    async def answer(self, fields, profile, ctx):
        return {f.id: Answer(None, "none", needs_review=True, note="no LLM configured") for f in fields}

    async def complete_json(self, system, prompt, schema, images=None) -> dict:
        return {}

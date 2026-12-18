"""Fast hosted models first, your local model as the safety net – with your contact details kept at home.

    Groq (free tier)  →  OpenRouter free models  →  Ollama on your machine

Why a chain rather than one provider: free tiers are fast but capped (Groq's free plan currently lists
100 requests/day and 8,000 tokens/minute *per model*) and occasionally down; the local model is slow on a
CPU but always there. So every request goes to the first route that's available, and anything that fails –
rate limit, outage, timeout, bad JSON – falls through to the next. Rate limits are remembered in
``runs/llm_status.json`` so a spent daily quota isn't retried on every question (or every run).

Privacy: before a prompt leaves your computer, your name, email, phone, street address, postcode and profile
links are replaced by placeholders such as <<EMAIL>>; the placeholders in the answer are put back locally.
Screenshots (which show what's typed into the form) are never sent to a hosted model.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .llm import AnswerEngine, EngineError, _describe, _parse_json

# --------------------------------------------------------------------------- providers
PROVIDERS: dict[str, dict] = {
    # https://console.groq.com/docs – OpenAI-compatible. Limits are per model, so rotating models multiplies
    # the free allowance. All three support strict JSON-schema output.
    "groq": {
        "base_url": "https://api.groq.com/openai/v1",
        "key_env": "GROQ_API_KEY",
        "models": ["openai/gpt-oss-120b", "qwen/qwen3.8-27b", "openai/gpt-oss-20b"],
        "label": "Groq",
    },
    # https://openrouter.ai/docs – 'openrouter/free' routes to whichever free model is available.
    "openrouter": {
        "base_url": "https://openrouter.ai/api/v1",
        "key_env": "OPENROUTER_API_KEY",
        "models": ["openrouter/free"],
        "label": "OpenRouter",
    },
}


def model_params(model: str) -> dict:
    """Keep 'thinking' short: reasoning tokens are slow and count against the per-minute token limit."""
    m = model.lower()
    if "gpt-oss" in m:
        return {"reasoning_effort": "low", "include_reasoning": False}
    if "qwen3" in m:
        return {"reasoning_effort": "none"}
    return {}


# --------------------------------------------------------------------------- errors
class RateLimited(EngineError):
    def __init__(self, msg: str, retry_after: float, daily: bool = False):
        super().__init__(msg)
        self.retry_after = retry_after
        self.daily = daily


class ProviderUnavailable(EngineError):
    pass


class AuthFailed(EngineError):
    pass


def _seconds(v: str | None) -> float | None:
    """'7.66s' / '2m59.56s' / '1h2m' / '12' → seconds."""
    if not v:
        return None
    v = str(v).strip()
    try:
        return float(v)
    except ValueError:
        pass
    total, found = 0.0, False
    for num, unit in re.findall(r"([\d.]+)\s*(ms|h|m|s)", v):
        found = True
        total += float(num) * {"h": 3600, "m": 60, "s": 1, "ms": 0.001}[unit]
    return total if found else None


# --------------------------------------------------------------------------- strict schemas
def strict_schema(schema: Any) -> Any:
    """OpenAI-style strict mode: every property required (optional ones made nullable) and no extra keys."""
    if isinstance(schema, list):
        return [strict_schema(s) for s in schema]
    if not isinstance(schema, dict):
        return schema
    s = {k: strict_schema(v) for k, v in schema.items()}
    if s.get("type") == "object" or "properties" in s:
        props = s.get("properties") or {}
        req = set(schema.get("required") or [])
        for name, p in props.items():
            if name not in req and isinstance(p, dict):
                t = p.get("type")
                if isinstance(t, list) and "null" not in t:
                    p["type"] = t + ["null"]
                elif isinstance(t, str) and t != "null":
                    p["type"] = [t, "null"]
        s["required"] = list(props)
        s["additionalProperties"] = False
    return s


# --------------------------------------------------------------------------- the hosted engine
class RemoteEngine(AnswerEngine):
    """Any OpenAI-compatible chat-completions API (Groq, OpenRouter, OpenAI, LM Studio…), no SDK needed.

    Tries its models in order; a model that's rate-limited or unavailable is skipped until it recovers.
    JSON output: strict JSON schema → non-strict schema → plain JSON mode, downgraded per model on a 400."""

    supports_images = False
    batch_size = 8
    context_chars = 3000
    cv_chars = 6000
    letter_chars = 2500

    def __init__(self, provider: str = "groq", api_key: str | None = None, *, models: list[str] | None = None,
                 base_url: str | None = None, timeout: float = 30, max_tokens: int = 1500,
                 transport: Any = None):
        import httpx
        preset = PROVIDERS.get(provider, {})
        self.provider = provider
        self.label = preset.get("label", provider)
        self.base_url = (base_url or os.environ.get(f"{provider.upper()}_BASE_URL") or preset.get("base_url") or "").rstrip("/")
        self.api_key = api_key or os.environ.get(preset.get("key_env", ""), "")
        self.models = list(models or preset.get("models") or [])
        self.timeout = timeout
        self.max_tokens = max_tokens
        self._mode: dict[str, str] = {}         # model → strict | schema | json
        self._drop_params: set[str] = set()     # models that rejected the reasoning parameters
        self._cool: dict[str, float] = {}       # model → monotonic time it may be used again
        self._why: dict[str, str] = {}          # model → "rate" | "down" (why it's resting)
        self._dead: set[str] = set()            # models that don't exist / were retired
        self.last_model = ""
        self.last_limits: dict[str, str] = {}
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=10), transport=transport)
        self._httpx_timeout = httpx.TimeoutException

    @property
    def model(self) -> str:
        return self.last_model or (self.models[0] if self.models else "")

    def available_models(self) -> list[str]:
        now = time.monotonic()
        return [m for m in self.models if m not in self._dead and self._cool.get(m, 0) <= now]

    async def complete_json(self, system: str, prompt: str, schema: dict, images: list[bytes] | None = None) -> dict:
        if not self.api_key:
            raise AuthFailed(f"no API key for {self.label} (set {PROVIDERS.get(self.provider, {}).get('key_env', 'the key')})")
        limited: list[RateLimited] = []
        last_err: Exception | None = None
        for model in self.available_models():
            try:
                return await self._one_model(model, system, prompt, schema)
            except RateLimited as e:
                self._cool[model], self._why[model] = time.monotonic() + e.retry_after, "rate"
                limited.append(e)
            except AuthFailed:
                raise
            except _ModelGone as e:
                self._dead.add(model)
                last_err = e
            except _Unreachable as e:
                # timeout / connection failure: the whole service is in trouble – don't try its other models
                for m in self.models:
                    self._cool[m], self._why[m] = time.monotonic() + 60, "down"
                raise ProviderUnavailable(str(e)) from None
            except (ProviderUnavailable, EngineError) as e:
                last_err = e
                self._cool[model], self._why[model] = time.monotonic() + 60, "down"
        if limited and (last_err is None or isinstance(last_err, _ModelGone)):
            soonest = min(limited, key=lambda e: e.retry_after)
            raise RateLimited(f"{self.label}: all models rate-limited ({soonest})", soonest.retry_after,
                              all(e.daily for e in limited))
        if last_err:
            raise last_err
        if not self.models:
            raise EngineError(f"{self.label}: no models configured")
        now = time.monotonic()
        if all(self._why.get(m) == "down" for m in self.models if m not in self._dead and self._cool.get(m, 0) > now):
            raise ProviderUnavailable(f"{self.label}: unavailable a minute ago, not retried yet")
        raise RateLimited(f"{self.label}: every model is cooling down after a rate limit", self._cool_left(), False)

    def _cool_left(self) -> float:
        now = time.monotonic()
        left = [t - now for m, t in self._cool.items() if m not in self._dead and t > now]
        return min(left) if left else 60.0

    async def _one_model(self, model: str, system: str, prompt: str, schema: dict) -> dict:
        for attempt in range(4):                 # downgrades: schema mode / parameters / one transient retry
            mode = self._mode.get(model, "strict")
            body: dict = {"model": model, "temperature": 0.2, "max_completion_tokens": self.max_tokens,
                          "messages": [{"role": "system", "content": system if mode != "json" else
                                        system + "\nReply with one JSON object matching this JSON schema:\n"
                                        + json.dumps(schema)},
                                       {"role": "user", "content": prompt}]}
            if mode == "json":
                body["response_format"] = {"type": "json_object"}
            else:
                body["response_format"] = {"type": "json_schema", "json_schema": {
                    "name": "answer", "strict": mode == "strict",
                    "schema": strict_schema(schema) if mode == "strict" else schema}}
            if model not in self._drop_params:
                body.update(model_params(model))
            try:
                r = await self._client.post(f"{self.base_url}/chat/completions", json=body,
                                            headers={"Authorization": f"Bearer {self.api_key}"})
            except Exception as e:               # timeouts, connection refused, DNS…
                if attempt == 0 and not isinstance(e, self._httpx_timeout):
                    await asyncio.sleep(0.5)       # a dropped connection: one quick retry
                    continue
                raise _Unreachable(f"{self.label} {model}: {_describe(e)}") from None
            self.last_limits = {k: v for k, v in r.headers.items() if k.lower().startswith("x-ratelimit")}
            if r.status_code == 200:
                try:
                    data = r.json()
                    msg = data["choices"][0]["message"]
                    text = msg.get("content") or ""
                except Exception:
                    raise ProviderUnavailable(f"{self.label} {model}: unreadable response") from None
                try:
                    out = _parse_json(text)
                except Exception:
                    if mode != "json":
                        self._mode[model] = "json"
                        continue
                    raise EngineError(f"{self.label} {model}: answer wasn't JSON") from None
                self.last_model = model
                return out if isinstance(out, dict) else {}
            err = _error_text(r)
            low = err.lower()
            if r.status_code in (401, 403):
                raise AuthFailed(f"{self.label}: the API key was refused ({r.status_code}: {err[:120]})")
            if r.status_code == 429:
                ra = _seconds(r.headers.get("retry-after"))
                m = re.search(r"try again in ([\dhms.]+)", err)
                ra = ra or (_seconds(m.group(1)) if m else None) or 30.0
                daily = "per day" in low or "(rpd)" in low or "(tpd)" in low or \
                        str(r.headers.get("x-ratelimit-remaining-requests", "")).strip() == "0"
                raise RateLimited(f"{model}: rate limited, retry in {ra:.0f}s{' (daily limit)' if daily else ''}",
                                  max(ra, 3600.0) if daily and ra < 60 else ra, daily)
            if r.status_code == 413 or "too large" in low or "context_length" in low or "context length" in low:
                raise RateLimited(f"{model}: request too large for this model's limit ({err[:100]})", 60.0)
            if r.status_code == 404 or "decommission" in low or "does not exist" in low or "model_not_found" in low:
                raise _ModelGone(f"{model}: not available ({err[:100]})")
            if r.status_code == 400:
                if re.search(r"reasoning|include_reasoning", low) and model not in self._drop_params:
                    self._drop_params.add(model)
                    continue
                if re.search(r"json_schema|response_format|schema|strict|json_validate|does not match", low):
                    self._mode[model] = {"strict": "schema", "schema": "json"}.get(mode, "json")
                    if mode != "json":
                        continue
                raise EngineError(f"{self.label} {model}: request rejected ({err[:160]})")
            if r.status_code >= 500:
                if attempt == 0:
                    await asyncio.sleep(1.5)
                    continue
                raise ProviderUnavailable(f"{self.label} {model}: server error {r.status_code}")
            raise EngineError(f"{self.label} {model}: HTTP {r.status_code} {err[:160]}")
        raise EngineError(f"{self.label} {model}: gave up after retries")

    async def requests_left(self) -> str | None:
        """'97 of 100 requests left today' from the last response's headers, when the provider sends them."""
        rem = self.last_limits.get("x-ratelimit-remaining-requests")
        lim = self.last_limits.get("x-ratelimit-limit-requests")
        return f"{rem} of {lim} requests left today" if rem and lim else None

    async def aclose(self):
        await self._client.aclose()


class _ModelGone(EngineError):
    pass


class _Unreachable(EngineError):
    pass


def _error_text(r) -> str:
    try:
        d = r.json()
        e = d.get("error", d)
        return str(e.get("message") if isinstance(e, dict) else e)
    except Exception:
        return (r.text or "")[:300]


# --------------------------------------------------------------------------- privacy
PLACEHOLDER_NOTE = ("\nPersonal details in this request are replaced by placeholders like <<FULL_NAME>> or <<EMAIL>>. "
                    "If an answer needs one, write the placeholder exactly as shown; it is filled in afterwards.")


class Redactor:
    """Swaps your contact details for placeholders before text leaves your computer, and back afterwards."""

    def __init__(self, profile: Any):
        g = (lambda k: profile.get(k)) if profile is not None else (lambda k: None)
        self.values: dict[str, str] = {}
        self.patterns: list[tuple[re.Pattern, str]] = []
        add = self._add
        full = profile.full_name if profile is not None else ""
        add("EMAIL", g("personal.email"), literal=True)
        for key, token in (("personal.linkedin", "LINKEDIN_URL"), ("personal.github", "GITHUB_URL"),
                           ("personal.website", "WEBSITE_URL"), ("personal.portfolio", "PORTFOLIO_URL")):
            add(token, g(key), url=True)
        add("ADDRESS_LINE1", g("personal.address.line1"), literal=True)
        add("ADDRESS_LINE2", g("personal.address.line2"), literal=True)
        add("POSTCODE", g("personal.address.postcode"), literal=True, loose_space=True)
        self._add_phone(g("personal.phone"))
        add("FULL_NAME", full, name=True)
        for key, token in (("personal.first_name", "FIRST_NAME"), ("personal.middle_name", "MIDDLE_NAME"),
                           ("personal.last_name", "LAST_NAME"), ("personal.preferred_name", "PREFERRED_NAME")):
            v = g(key)
            if v and (token != "PREFERRED_NAME" or v != g("personal.first_name")):
                add(token, v, name=True)
        # any other email address (a referee's, an old one in the CV) – not restorable, just removed
        self.patterns.append((re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+"), "<<OTHER_EMAIL>>"))

    def _add(self, token: str, value: Any, *, literal=False, url=False, name=False, loose_space=False) -> None:
        if not value or not str(value).strip():
            return
        v = str(value).strip()
        if len(v) < 2:
            return
        self.values.setdefault(token, v)
        if url:
            core = re.sub(r"^https?://(www\.)?", "", v).rstrip("/")
            rx = r"(?:https?://)?(?:www\.)?" + re.escape(core) + r"/?"
            self.patterns.append((re.compile(rx, re.I), f"<<{token}>>"))
            return
        if name:
            # names: whole words, capitalised as written (so a name like "Will" doesn't hit the verb "will")
            self.patterns.append((re.compile(r"(?<![\w<])" + re.escape(v) + r"(?![\w>])"), f"<<{token}>>"))
            self.patterns.append((re.compile(r"(?<![\w<])" + re.escape(v.upper()) + r"(?![\w>])"), f"<<{token}>>"))
            # …and in any case inside file names / handles ("jane-doe-cv.pdf", "jdoe_2024"): next to - _ . / @ or a digit
            for part in v.split():
                if len(part) >= 3:
                    p = re.escape(part)
                    self.patterns.append((re.compile(rf"(?i)(?<=[-_./@\d]){p}(?![a-z])|(?<![a-z]){p}(?=[-_./@\d])"),
                                          "<<NAME>>"))
            return
        esc = re.escape(v)
        if loose_space:
            esc = r"\s*".join(re.escape(c) for c in v.replace(" ", ""))
        self.patterns.append((re.compile(esc, re.I), f"<<{token}>>"))

    def _add_phone(self, phone: Any) -> None:
        digits = re.sub(r"\D", "", str(phone or ""))
        if len(digits) < 7:
            return
        self.values.setdefault("PHONE", str(phone).strip())
        national = digits.lstrip("0")
        core = national[-9:] if len(national) >= 9 else national
        lead = national[: len(national) - len(core)]
        sep = r"[\s().-]*"
        rx = r"(?:\+\d{1,3}" + sep + r")?(?:\(?0\)?" + sep + r")?" + sep.join(lead) + (sep if lead else "") + \
             sep.join(core)
        self.patterns.append((re.compile(r"(?<!\d)" + rx + r"(?!\d)"), "<<PHONE>>"))

    def redact(self, text: str) -> str:
        for rx, tok in self.patterns:
            text = rx.sub(tok, text)
        return text

    def restore(self, obj: Any) -> Any:
        if isinstance(obj, str):
            def put(m):
                if m.group(1) == "NAME":
                    return self.values.get("FULL_NAME", "")
                return self.values.get(m.group(1), "" if m.group(1) == "OTHER_EMAIL" else m.group(0))
            return re.sub(r"<<([A-Z_0-9]+)>>", put, obj)
        if isinstance(obj, list):
            return [self.restore(x) for x in obj]
        if isinstance(obj, dict):
            return {k: self.restore(v) for k, v in obj.items()}
        return obj


# --------------------------------------------------------------------------- remembering rate limits
class CooldownBook:
    """Which routes are resting and until when – kept in a file so a spent daily quota isn't retried every run."""

    def __init__(self, path: str | Path | None):
        self.path = Path(path) if path else None
        self.data: dict[str, dict] = {}
        if self.path and self.path.exists():
            try:
                self.data = json.loads(self.path.read_text(encoding="utf-8"))
            except Exception:
                self.data = {}

    def resting(self, name: str) -> dict | None:
        rec = self.data.get(name)
        if rec and rec.get("until", 0) > time.time():
            return rec
        return None

    def rest(self, name: str, seconds: float, reason: str) -> None:
        self.data[name] = {"until": time.time() + seconds, "reason": reason[:200],
                           "until_local": time.strftime("%Y-%m-%d %H:%M", time.localtime(time.time() + seconds))}
        self._save()

    def clear(self, name: str) -> None:
        if self.data.pop(name, None) is not None:
            self._save()

    def _save(self) -> None:
        if self.path:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self.path.write_text(json.dumps(self.data, indent=1), encoding="utf-8")
            except Exception:
                pass


# --------------------------------------------------------------------------- the router
@dataclass
class Route:
    name: str                       # "groq", "openrouter", "local"
    engine: AnswerEngine
    remote: bool
    failures: int = 0


@dataclass
class RouteStats:
    calls: dict = field(default_factory=dict)       # route → answered requests
    fallbacks: list = field(default_factory=list)   # (from, reason)
    seconds: dict = field(default_factory=dict)     # route → total seconds


class RouterEngine(AnswerEngine):
    """Sends each request to the first available route; falls through on rate limits, outages and errors."""

    def __init__(self, routes: list[Route], *, profile: Any = None, status_path: str | Path | None = None,
                 log: Callable[[str], None] | None = None, short_wait: float = 20.0):
        if not routes:
            raise ValueError("RouterEngine needs at least one route")
        self.routes = routes
        self.book = CooldownBook(status_path)
        self.log = log or (lambda m: None)
        self.short_wait = short_wait               # a rate limit that clears within this many seconds is waited out
        self.redactor = Redactor(profile)
        self.stats = RouteStats()
        first = routes[0].engine
        self.batch_size = first.batch_size
        self.context_chars = first.context_chars
        self.cv_chars = min(r.engine.cv_chars for r in routes)
        self.letter_chars = min(r.engine.letter_chars for r in routes)
        self.supports_images = any(r.engine.supports_images and not r.remote for r in routes)

    # the agent calls this so prompts can be redacted with your details
    def set_profile(self, profile: Any) -> None:
        self.redactor = Redactor(profile)

    @property
    def model(self) -> str:
        return " → ".join(f"{r.name}:{getattr(r.engine, 'model', '')}" for r in self.routes)

    @property
    def local(self) -> AnswerEngine | None:
        return next((r.engine for r in self.routes if not r.remote), None)

    async def answer(self, fields, profile, ctx):
        if profile is not None:
            self.redactor = Redactor(profile)
        return await super().answer(fields, profile, ctx)

    async def complete_json(self, system: str, prompt: str, schema: dict, images: list[bytes] | None = None) -> dict:
        problems: list[str] = []
        for i, route in enumerate(self.routes):
            resting = self.book.resting(route.name)
            if resting:
                problems.append(f"{route.name}: resting until {resting.get('until_local')} ({resting.get('reason', '')[:60]})")
                continue
            if images and route.remote:
                imgs = None                      # screenshots show what's typed in the form: never sent out
            else:
                imgs = images if route.engine.supports_images else None
            if route.remote:
                s, p = self.redactor.redact(system) + PLACEHOLDER_NOTE, self.redactor.redact(prompt)
            else:
                s, p = system, prompt
            for attempt in range(2):
                t0 = time.monotonic()
                try:
                    data = await route.engine.complete_json(s, p, schema, imgs)
                except RateLimited as e:
                    if e.retry_after <= self.short_wait and attempt == 0 and not e.daily:
                        self.log(f"  ⏳ {route.name}: rate limited – waiting {e.retry_after:.0f}s")
                        await asyncio.sleep(e.retry_after + 0.5)
                        continue
                    self.book.rest(route.name, e.retry_after, str(e))
                    problems.append(f"{route.name}: {e}")
                    self._fell_back(route, i, f"rate limited ({'daily limit' if e.daily else f'{e.retry_after:.0f}s'})")
                    break
                except AuthFailed as e:
                    self.book.rest(route.name, 3600, str(e))
                    problems.append(f"{route.name}: {e}")
                    self._fell_back(route, i, str(e))
                    break
                except Exception as e:
                    route.failures += 1
                    if route.failures >= 2:
                        self.book.rest(route.name, 120, _describe(e))   # failing repeatedly: rest it for 2 minutes
                    problems.append(f"{route.name}: {_describe(e)}")
                    self._fell_back(route, i, _describe(e)[:100])
                    break
                route.failures = 0
                took = time.monotonic() - t0
                self.stats.calls[route.name] = self.stats.calls.get(route.name, 0) + 1
                self.stats.seconds[route.name] = self.stats.seconds.get(route.name, 0) + took
                self.last_route = route.name
                return self.redactor.restore(data) if route.remote else data
        raise EngineError("no model could answer – " + "; ".join(problems))

    def _fell_back(self, route: Route, i: int, why: str) -> None:
        nxt = next((r.name for r in self.routes[i + 1:] if not self.book.resting(r.name)), None)
        self.stats.fallbacks.append((route.name, why))
        self.log(f"  ⤳ {route.name}: {why}" + (f" – using {nxt}" if nxt else ""))

    # pass-throughs used by the CLI for the local model
    async def warmup(self) -> None:
        """Only warm the local model up when it's the first choice – otherwise it loads if it's needed."""
        first = next((r for r in self.routes if not self.book.resting(r.name)), None)
        if first is not None and not first.remote and hasattr(first.engine, "warmup"):
            await first.engine.warmup()

    async def aclose(self):
        for r in self.routes:
            close = getattr(r.engine, "aclose", None)
            if close:
                try:
                    await close()
                except Exception:
                    pass


# --------------------------------------------------------------------------- building it from settings
def load_dotenv(path: str | Path = ".env") -> list[str]:
    """Read KEY=value lines from .env into the environment (existing variables win). Returns keys loaded."""
    p = Path(path)
    loaded = []
    if not p.exists():
        return loaded
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip().removeprefix("export ").strip(), v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v
            loaded.append(k)
    return loaded


def build_router(local: AnswerEngine | None, *, fast: list[str] | str | None, route: str = "fast_first",
                 profile: Any = None, status_path: str | Path | None = "runs/llm_status.json",
                 fast_models: dict[str, list[str]] | None = None, log: Callable[[str], None] | None = None,
                 transports: dict[str, Any] | None = None) -> tuple[AnswerEngine, list[str]]:
    """The engine to use, plus notes for you (e.g. a missing key). ``route``: fast_first | local_first | local_only."""
    notes: list[str] = []
    names = [fast] if isinstance(fast, str) else list(fast or [])
    names = [n.strip().lower() for n in names if n and n.strip().lower() not in ("none", "off", "false", "")]
    remotes: list[Route] = []
    if route != "local_only":
        for n in names:
            if n not in PROVIDERS:
                notes.append(f"unknown fast provider {n!r} (choose from {', '.join(PROVIDERS)})")
                continue
            key = os.environ.get(PROVIDERS[n]["key_env"])
            if not key:
                notes.append(f"{PROVIDERS[n]['label']} skipped: no {PROVIDERS[n]['key_env']} "
                             f"(put it in a .env file next to profile.yaml)")
                continue
            remotes.append(Route(n, RemoteEngine(n, key, models=(fast_models or {}).get(n),
                                                 transport=(transports or {}).get(n)), remote=True))
    local_routes = [Route("local", local, remote=False)] if local is not None else []
    routes = (local_routes + remotes) if route == "local_first" else (remotes + local_routes)
    if not remotes:
        return (local, notes) if local is not None else (None, notes)       # nothing to route
    return RouterEngine(routes, profile=profile, status_path=status_path, log=log), notes

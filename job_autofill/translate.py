"""Filling forms written in another language – without translating the page itself.

Translating the page in the browser (Chrome's translate) rewrites the text inside the form, which breaks many
React forms and leaves the agent reading option names the form no longer recognises. Instead:

  1. the page's language is detected (i18n.detect_language);
  2. field labels and option names are translated to English **in memory** (model, cached per site; a built-in
     glossary covers Yes/No and the like with no model at all);
  3. the profile rules and the model answer the English version, exactly as on an English form;
  4. the chosen English option is mapped back to the **original** option, which is what gets clicked/typed;
     values that must be typed into an unopened dropdown (a country, Yes/No) are offered in the page's
     language first, then English;
  5. questions shown to you carry the English translation; free-text answers stay in English unless
     ``translate.answer_language: page``.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

from .i18n import NAMES, YES_NO_TO, glossary_english

_SCHEMA = {"type": "object", "properties": {"t": {"type": "array", "items": {
    "type": "object", "properties": {"i": {"type": "integer"}, "x": {"type": "string"}}, "required": ["i", "x"]}}},
    "required": ["t"]}


class Translator:
    def __init__(self, engine: Any, cache_path: str | Path | None = None, *, answer_language: str = "english",
                 log: Callable[[str], None] = lambda m: None):
        self.engine = engine
        self.cache_path = Path(cache_path) if cache_path else None
        self.answer_language = answer_language          # english | page
        self.log = log
        self.cache: dict[str, dict[str, str]] = {}      # "es>en" → {text: translation}
        if self.cache_path and self.cache_path.exists():
            try:
                self.cache = json.loads(self.cache_path.read_text(encoding="utf-8"))
            except Exception:
                self.cache = {}

    def _save(self) -> None:
        if self.cache_path:
            try:
                self.cache_path.parent.mkdir(parents=True, exist_ok=True)
                self.cache_path.write_text(json.dumps(self.cache, ensure_ascii=False, indent=0), encoding="utf-8")
            except Exception:
                pass

    async def translate(self, texts: list[str], src: str, dst: str) -> dict[str, str]:
        """{text: translation}. Untranslatable / failed texts map to themselves – filling never stops for this."""
        key = f"{src}>{dst}"
        memo = self.cache.setdefault(key, {})
        out: dict[str, str] = {}
        todo: list[str] = []
        for t in dict.fromkeys(x.strip() for x in texts if x and x.strip()):
            if t in memo:
                out[t] = memo[t]
            elif dst == "en" and glossary_english(t):
                out[t] = memo[t] = glossary_english(t)
            elif not any(c.isalpha() for c in t) or "@" in t or t.startswith("http"):
                out[t] = t
            else:
                todo.append(t)
        for i in range(0, len(todo), 40):
            batch = todo[i:i + 40]
            prompt = (f"Translate each {NAMES.get(src, src)} text from a job application form into "
                      f"{NAMES.get(dst, dst)}. Keep it short and literal; keep names of people, companies, "
                      f"schools and places as they would be written in {NAMES.get(dst, dst)}; keep '*'. "
                      f"Return every item.\n" + json.dumps([{"i": j, "text": t} for j, t in enumerate(batch)],
                                                           ensure_ascii=False))
            try:
                data = await self.engine.complete_json("You translate form labels precisely. Reply in JSON.",
                                                       prompt, _SCHEMA)
                got = {int(x["i"]): str(x["x"]).strip() for x in data.get("t", []) if "i" in x and x.get("x")}
            except Exception as e:
                self.log(f"  ⚠ couldn't translate the form ({str(e)[:80]}) – using the original text")
                got = {}
            for j, t in enumerate(batch):
                tr = got.get(j) or t
                out[t] = tr
                if j in got:
                    memo[t] = tr
        self._save()
        return out

    # ------------------------------------------------------------------ fields
    async def english_fields(self, fields: list, lang: str) -> dict[str, Any]:
        """Shadow copies of the fields with English labels/options (options keep 'orig'), keyed by field id."""
        from .fields import Field
        texts: list[str] = []
        for f in fields:
            texts += [f.label, f.raw.get("question") or "", f.raw.get("help") or "", f.raw.get("section") or ""]
            texts += [o.get("label", "") for o in f.options[:60]]
        tr = await self.translate(texts, lang, "en")
        g = lambda t: tr.get((t or "").strip(), t) if t else t   # noqa: E731
        shadows = {}
        for f in fields:
            raw = dict(f.raw)
            raw.update(label=g(f.label), question=g(raw.get("question") or ""), help=g(raw.get("help") or ""),
                       section=g(raw.get("section") or ""), lang=lang, orig_label=f.label,
                       options=[{**o, "label": g(o.get("label", "")), "orig": o.get("label", "")} for o in f.options])
            shadows[f.id] = Field(id=f.id, kind=f.kind, label=g(f.label), frame=f.frame, raw=raw)
        return shadows

    async def to_original(self, shadow: Any, value: Any, lang: str) -> Any:
        """An answer chosen in English → what to pick/type on the original form."""
        from .textmatch import Prefs, match_option
        if value is None or isinstance(value, bool):
            return value
        opts = shadow.options
        if opts:
            def back(v):
                m = match_option(v, opts, min_score=0.6)
                return m.get("orig") or m["label"] if m else v
            if isinstance(value, Prefs):
                return Prefs([back(v) for v in value])
            if isinstance(value, list):
                return [back(v) for v in value]
            return back(value)
        # no options known yet (a dropdown that loads when opened): offer the page's language first
        if shadow.kind in ("combobox", "select", "radio", "toggle") and isinstance(value, (str, Prefs)):
            vals = list(value) if isinstance(value, Prefs) else [value]
            out: list[str] = []
            yn = YES_NO_TO.get(lang, {})
            short = [v for v in vals if isinstance(v, str) and len(v) <= 60 and v not in yn]
            tr = await self.translate(short, "en", lang) if short else {}
            for v in vals:
                local = yn.get(v) or tr.get(v)
                for x in (local, v):
                    if x and x not in out:
                        out.append(x)
            return Prefs(out) if len(out) > 1 else (out[0] if out else value)
        return value

    async def answer_text(self, value: Any, lang: str) -> Any:
        """Free text the model wrote, in the page's language when you asked for that."""
        if self.answer_language != "page" or not isinstance(value, str) or len(value) < 2:
            return value
        return (await self.translate([value], "en", lang)).get(value.strip(), value)

"""Candidate profile: loading, lookups, custom answers and learned answers."""
from __future__ import annotations

import datetime as _dt
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .textmatch import similarity


@dataclass
class SavedAnswer:
    question: str
    answer: Any
    keywords: list[str] = field(default_factory=list)


class Profile:
    """Wraps the profile YAML/dict.

    Access nested values with dotted paths: ``profile.get("personal.email")``.
    Document paths are resolved relative to the profile file.
    """

    def __init__(self, data: dict, base_dir: str | Path | None = None,
                 learned_path: str | Path | None = None):
        self.data = data or {}
        self.path: Path | None = None          # the YAML file this came from (save() writes back here)
        self.base_dir = Path(base_dir or ".").resolve()
        self.learned_path = Path(learned_path) if learned_path else None
        self.custom_answers = [self._to_saved(a) for a in self.data.get("answers", []) or []]
        self.learned_answers: list[SavedAnswer] = []
        self.warnings: set[str] = set()
        self.runtime: dict = {}   # per-application facts set by the agent (e.g. the job board you came from)
        if self.learned_path and self.learned_path.exists():
            raw = yaml.safe_load(self.learned_path.read_text(encoding="utf-8")) or []
            self.learned_answers = [self._to_saved(a) for a in raw]

    # ------------------------------------------------------------------ loading
    @classmethod
    def load(cls, path: str | Path, learned_path: str | Path | None = None) -> "Profile":
        """Read profile.yaml. A broken file raises ConfigError saying which line and why."""
        from .config import load_yaml
        path = Path(path)
        data = load_yaml(path)
        if learned_path is None:
            learned_path = path.with_name(path.stem + ".learned.yaml")
        p = cls(data, base_dir=path.parent, learned_path=learned_path)
        p.path = path
        return p

    @classmethod
    def create(cls, path: str | Path, *, overwrite: bool = False, **personal: Any) -> "Profile":
        """A new profile.yaml with the sections the agent uses; keyword args go into ``personal``
        (first_name=…, email=…). Nothing is written until save()."""
        path = Path(path)
        if path.exists() and not overwrite:
            raise FileExistsError(f"{path} exists – load it with Profile.load, or pass overwrite=True")
        data = {"settings": {"engine": "ollama", "model": "qwen2.5:3b"}, "personal": dict(personal),
                "work": {}, "education": [], "experience": [], "eligibility": {}, "consents":
                {"accept_terms": True, "accept_privacy": True, "marketing": False},
                "preferences": {}, "documents_dir": "documents", "documents": {}, "answers": []}
        p = cls(data, base_dir=path.parent, learned_path=path.with_name(path.stem + ".learned.yaml"))
        p.path = path
        return p

    # ------------------------------------------------------------------ editing (see config.py)
    def set(self, dotted: str, value: Any) -> "Profile":
        """profile.set("eligibility.requires_sponsorship", False); lists by index: "education.0.end"."""
        from .config import set_path
        set_path(self.data, dotted, value)
        self._changed()
        return self

    def unset(self, dotted: str) -> bool:
        from .config import unset_path
        ok = unset_path(self.data, dotted)
        self._changed()
        return ok

    def update(self, values: dict) -> "Profile":
        """Deep-merge a dict: profile.update({"personal": {"phone": "07700 900123"}})."""
        from .config import deep_merge
        deep_merge(self.data, values)
        self._changed()
        return self

    def set_document(self, kind: str, path: str | Path | None, *, check: bool = True) -> Path | None:
        """Pin a document (cv, cover_letter, transcript, …). The file is checked (exists, readable, sensible
        type and size) and stored relative to profile.yaml when it's inside that folder. ``None`` unpins."""
        from .config import DOCUMENT_KINDS, check_document, relative_to
        if kind not in DOCUMENT_KINDS:
            raise ValueError(f"unknown document kind {kind!r} – one of {', '.join(DOCUMENT_KINDS)}")
        docs = self.data.setdefault("documents", {}) or {}
        self.data["documents"] = docs
        if path is None:
            docs.pop(kind, None)
            self._changed()
            return None
        full, issues = check_document(path, self.base_dir)
        errors = [i for i in issues if i.level == "error"]
        if check and errors:
            raise FileNotFoundError("; ".join(i.message for i in errors))
        docs[kind] = relative_to(full, self.base_dir)
        self._changed()
        return full

    def add_answer(self, question: str, answer: Any, keywords: list[str] | None = None) -> "Profile":
        """A fixed answer for a question forms ask in different words (matched by similarity + keywords)."""
        answers = self.data.setdefault("answers", []) or []
        self.data["answers"] = [a for a in answers if str(a.get("question", "")).lower() != question.lower()]
        self.data["answers"].append({"question": question, "answer": answer,
                                     **({"keywords": keywords} if keywords else {})})
        self.custom_answers = [self._to_saved(a) for a in self.data["answers"]]
        return self

    def validate(self) -> list:
        """Problems that would make applications go wrong (list of config.Issue: level, key, message)."""
        from .config import validate
        return validate(self)

    def to_dict(self) -> dict:
        import copy
        return copy.deepcopy(self.data)

    def save(self, path: str | Path | None = None, *, backup: bool = True) -> Path:
        """Write profile.yaml (a .bak of the previous version is kept). Comments in the file aren't preserved."""
        from .config import backup as _backup
        path = Path(path) if path else self.path
        if path is None:
            raise ValueError("no path: pass save(path) or create the profile with Profile.create(path)")
        if backup:
            _backup(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        text = yaml.safe_dump(self.data, sort_keys=False, allow_unicode=True, width=110)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text("# job_autofill profile – edit by hand or with `python -m job_autofill config`\n" + text,
                       encoding="utf-8")
        tmp.replace(path)                      # atomic: a crash mid-write can't leave half a file
        self.path = path
        return path

    def _changed(self) -> None:
        self.__dict__.pop("_discovered_cache", None)     # document discovery may change

    @classmethod
    def from_dict(cls, data: dict, base_dir: str | Path | None = None,
                  learned_path: str | Path | None = None) -> "Profile":
        return cls(data, base_dir=base_dir, learned_path=learned_path)

    @staticmethod
    def _to_saved(a: dict) -> SavedAnswer:
        return SavedAnswer(question=str(a.get("question") or a.get("q") or ""),
                           answer=a.get("answer", a.get("a")),
                           keywords=[str(k).lower() for k in a.get("keywords", []) or []])

    # ------------------------------------------------------------------ lookups
    def get(self, dotted: str, default: Any = None) -> Any:
        cur: Any = self.data
        for part in dotted.split("."):
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
                cur = cur[int(part)]
            else:
                return default
        return default if cur in (None, "") else cur

    @property
    def full_name(self) -> str:
        explicit = self.get("personal.full_name")
        if explicit:
            return explicit
        parts = [self.get("personal.first_name"), self.get("personal.middle_name"),
                 self.get("personal.last_name")]
        return " ".join(p for p in parts if p)

    # ------------------------------------------------------------- documents
    @property
    def documents_dir(self) -> Path:
        """Folder scanned for documents: ``documents_dir`` in the profile, else ./documents next to it."""
        d = Path(self.get("documents_dir", "documents")).expanduser()
        return d if d.is_absolute() else self.base_dir / d

    def _discovered(self) -> dict[str, Path]:
        if not hasattr(self, "_discovered_cache"):
            from .documents import discover
            self._discovered_cache = discover(self.documents_dir)
        return self._discovered_cache

    def document(self, key: str) -> Path | None:
        """File for cv / cover_letter / signature_image / transcript / portfolio.

        A path in ``documents:`` wins; otherwise the file found by name in the documents folder.
        """
        p = self.get(f"documents.{key}")
        if p:
            path = Path(p).expanduser()
            if not path.is_absolute():
                path = self.base_dir / path
            if path.exists():
                return path
            if not (self.documents_dir / Path(p).name).exists():
                self.warnings.add(f"documents.{key}: {p} not found – using the documents folder instead")
            else:
                return self.documents_dir / Path(p).name
        return self._discovered().get(key)

    def all_documents(self) -> dict[str, Path]:
        keys = set(self._discovered()) | set((self.get("documents") or {}).keys())
        return {k: d for k in sorted(keys) if (d := self.document(k))}

    def document_text(self, key: str) -> str:
        """Plain text of the CV / cover letter ('' if missing or unreadable)."""
        from .documents import ExtractError, extract_text
        d = self.document(key)
        if not d:
            return ""
        try:
            return extract_text(d)
        except ExtractError as e:
            self.warnings.add(str(e))
        except Exception as e:  # corrupt file etc.
            self.warnings.add(f"couldn't read {d.name}: {e}")
        return ""

    def describe_documents(self) -> str:
        lines = []
        for key, path in self.all_documents().items():
            txt = f", {len(self.document_text(key)):,} characters of text read" if key in ("cv", "cover_letter") else ""
            lines.append(f"  {key:16} {path.name}{txt}")
        if not lines:
            lines.append(f"  (no documents found in {self.documents_dir})")
        lines += [f"  ! {w}" for w in sorted(self.warnings)]
        return "\n".join(lines)

    # ------------------------------------------------------------- facts from the CV
    def cv_facts(self):
        """Degrees and jobs parsed from the CV text (cached per CV)."""
        from .cvfacts import parse_cv
        return parse_cv(self.document_text("cv"))

    def education(self) -> list:
        """Education entries, most recent first: profile.yaml (dicts or plain lines) completed by the CV."""
        from .cvfacts import education_from_profile, merge_education, CVFacts
        merged = merge_education(education_from_profile(self.get("education")), self.cv_facts().education)
        return CVFacts(education=merged).degrees()

    def latest_job(self, current_only: bool = False):
        """Most recent job from the CV ('' company/title in profile.yaml are filled from here)."""
        f = self.cv_facts()
        return f.current_job() if current_only else f.latest_job()

    # ------------------------------------------------------------- saved answers
    def find_saved_answer(self, question: str, threshold: float = 0.78) -> tuple[Any, str] | None:
        """Look a question up in custom answers first, then learned answers."""
        q = (question or "").lower()
        if not q.strip():
            return None
        for source, pool in (("custom", self.custom_answers), ("learned", self.learned_answers)):
            best, best_score = None, 0.0
            for sa in pool:
                if sa.keywords and all(k in q for k in sa.keywords):
                    return sa.answer, source
                s = similarity(q, sa.question)
                if s > best_score:
                    best, best_score = sa, s
            if best and best_score >= threshold:
                return best.answer, source
        return None

    def learn(self, question: str, answer: Any, force: bool = False) -> None:
        """Remember an answer (from the model, or one you typed) so it is reused – stored in profile.learned.yaml.
        ``force`` replaces an earlier saved answer to the same question."""
        if not self.learned_path or answer in (None, "", []):
            return
        if force:
            self.learned_answers = [a for a in self.learned_answers if similarity(a.question, question) < 0.9]
        elif self.find_saved_answer(question, threshold=0.9):
            return
        self.learned_answers.append(SavedAnswer(question=question, answer=answer))
        out = [{"question": a.question, "answer": a.answer,
                "learned_on": _dt.date.today().isoformat()} for a in self.learned_answers]
        self.learned_path.write_text(yaml.safe_dump(out, sort_keys=False, allow_unicode=True),
                                     encoding="utf-8")

    def for_prompt(self, lean: bool = False) -> str:
        """Profile as YAML for the LLM (document paths reduced to file names).
        ``lean`` drops long free text (job highlights, summary) – short factual questions don't need it
        and every token costs seconds on a CPU-bound local model."""
        data = dict(self.data)
        if lean:
            data.pop("summary", None)
            if isinstance(data.get("experience"), list):
                data["experience"] = [{k: v for k, v in e.items() if k != "highlights"} if isinstance(e, dict) else e
                                      for e in data["experience"]]
        data["documents"] = {k: p.name for k, p in self.all_documents().items()}
        data.pop("answers", None)
        data.pop("settings", None)
        data.pop("documents_dir", None)
        qa = [{"question": a.question, "answer": a.answer}
              for a in self.custom_answers + self.learned_answers]
        if qa:
            data["previous_answers"] = qa
        return yaml.safe_dump(data, sort_keys=False, allow_unicode=True)

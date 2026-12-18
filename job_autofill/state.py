"""Application state, event log and the ledger of submitted applications.

* ``ApplicationState`` – everything the agent knows about one application in progress: stage, answers given,
  uploads, problems seen, recovery attempts, submission attempts. Saved after every change, so a crash, reload,
  session timeout or a human pause never loses progress, and a later run resumes instead of starting over.
* ``events.jsonl`` – one line per detect / diagnose / plan / correct / verify / resume event: the audit trail.
* ``Ledger`` – one file listing every application that was submitted, so the same job is never submitted twice.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from .textmatch import norm

TRACKING = re.compile(r"^(utm_|ref$|source$|src$|gh_src$|lever-|trk|fbclid|gclid|mc_|_hs|referrer|origin$)", re.I)


def canonical_job_url(url: str) -> str:
    """Same job → same key: drop tracking parameters, fragments and trailing /application or /apply."""
    if not url:
        return ""
    u = urlparse(url)
    q = [(k, v) for k, v in parse_qsl(u.query) if not TRACKING.search(k)]
    path = re.sub(r"/(application|apply|applications/new)/?$", "", u.path.rstrip("/")) or "/"
    return urlunparse((u.scheme.lower(), u.netloc.lower(), path, "", urlencode(q), ""))


def job_key(url: str) -> str:
    return hashlib.sha1(canonical_job_url(url).encode()).hexdigest()[:16]


def field_key(question: str, kind: str) -> str:
    return f"{kind}:{norm(question)[:120]}"


@dataclass
class ApplicationState:
    key: str
    start_url: str
    url: str = ""
    site: str = ""
    ats: str = ""
    stage: str = "opening"         # opening | filling | reviewing | submitting | verifying | done | paused
    step: int = 0
    answers: dict = field(default_factory=dict)       # field_key → {"question", "kind", "value", "source"}
    uploads: dict = field(default_factory=dict)       # field_key → file name
    problems: list = field(default_factory=list)      # problems detected (latest last)
    recoveries: list = field(default_factory=list)    # {"problem", "action", "ok", "seconds"}
    attempts: dict = field(default_factory=dict)      # problem signature → attempts so far
    last_good_action: str = ""
    submit_clicks: int = 0
    submission: dict = field(default_factory=dict)    # {"status", "evidence", "when"}
    human_interventions: int = 0
    version: int = 0                                  # bumps whenever an answer changes (used to avoid pointless resubmits)
    submitted_at_version: int = -1
    given_up: list = field(default_factory=list)      # problem signatures already handed to you / out of budget
    skipped: list = field(default_factory=list)       # field keys you chose to skip (this run): never re-asked
    model_declined: list = field(default_factory=list)  # field keys the model had no answer for (this run)
    asked: list = field(default_factory=list)         # field keys you were already asked about (this run)
    listeners: list = field(default_factory=list, repr=False, compare=False)   # event callbacks (not saved)
    created: str = ""
    updated: str = ""
    path: Path | None = None
    events_path: Path | None = None

    # ------------------------------------------------------------------ persistence
    @classmethod
    def open(cls, start_url: str, directory: str | Path) -> "ApplicationState":
        """Load the unfinished state for this job, or start a new one."""
        directory = Path(directory)
        key = job_key(start_url)
        path = directory / f"{key}.json"
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            st = cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__ and k not in ("path", "events_path")})
        else:
            st = cls(key=key, start_url=start_url, created=_now())
        st.skipped, st.model_declined, st.asked = [], [], []    # per run: a new run may ask again
        st.path = path
        st.events_path = directory / f"{key}.events.jsonl"
        return st

    def save(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.updated = _now()
        data = asdict(self)
        data.pop("path")
        data.pop("events_path")
        data.pop("listeners", None)
        self.path.write_text(json.dumps(data, indent=1, default=str, ensure_ascii=False), encoding="utf-8")

    @property
    def resumed(self) -> bool:
        return bool(self.answers or self.submit_clicks)

    # ------------------------------------------------------------------ events
    def event(self, phase: str, what: str, **data: Any) -> None:
        """phase: detect | diagnose | plan | correct | verify | resume | info | human | submit"""
        rec = {"t": _now(), "phase": phase, "what": what, **{k: v for k, v in data.items() if v is not None}}
        if self.events_path:
            self.events_path.parent.mkdir(parents=True, exist_ok=True)
            with self.events_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, default=str, ensure_ascii=False) + "\n")
        for listener in list(self.listeners):       # your own code (AutoFill on_event / a UI)
            try:
                listener({"job": self.start_url, **rec})
            except Exception:
                pass

    def events(self) -> list[dict]:
        if not self.events_path or not self.events_path.exists():
            return []
        return [json.loads(line) for line in self.events_path.read_text(encoding="utf-8").splitlines() if line.strip()]

    # ------------------------------------------------------------------ progress
    def remember_answer(self, question: str, kind: str, value: Any, source: str) -> None:
        if value in (None, "", []):
            return
        prev_rec = self.answers.get(field_key(question, kind), {})
        prev = prev_rec.get("value")
        if source == "resumed" and prev_rec.get("source"):
            source = prev_rec["source"]          # keep where the answer originally came from
        if prev != value:
            self.version += 1
        self.answers[field_key(question, kind)] = {"question": question, "kind": kind,
                                                   "value": value if not isinstance(value, Path) else str(value),
                                                   "source": source}
        self.last_good_action = f"filled {question[:60]!r}"

    def mark_skipped(self, question: str, kind: str) -> None:
        k = field_key(question, kind)
        if k not in self.skipped:
            self.skipped.append(k)

    def was_skipped(self, question: str, kind: str) -> bool:
        return field_key(question, kind) in self.skipped

    def mark_model_declined(self, question: str, kind: str) -> None:
        k = field_key(question, kind)
        if k not in self.model_declined:
            self.model_declined.append(k)

    def model_had_no_answer(self, question: str, kind: str) -> bool:
        return field_key(question, kind) in self.model_declined

    def answer_for(self, question: str, kind: str, sources: tuple[str, ...] | None = None) -> Any:
        """The answer given earlier in this application; with ``sources``, only if it came from one of them."""
        a = self.answers.get(field_key(question, kind))
        if not a or (sources is not None and a.get("source") not in sources):
            return None
        return a["value"]

    def mark_asked(self, question: str, kind: str) -> None:
        k = field_key(question, kind)
        if k not in self.asked:
            self.asked.append(k)

    def was_asked(self, question: str, kind: str) -> bool:
        return field_key(question, kind) in self.asked

    def remember_upload(self, question: str, filename: str) -> None:
        self.uploads[field_key(question, "file")] = filename
        self.last_good_action = f"uploaded {filename}"

    def attempt(self, signature: str) -> int:
        """Count one more recovery attempt for this problem; returns the new count."""
        self.attempts[signature] = self.attempts.get(signature, 0) + 1
        return self.attempts[signature]

    def record_recovery(self, problem: str, action: str, ok: bool, seconds: float) -> None:
        self.recoveries.append({"problem": problem, "action": action, "ok": ok, "seconds": round(seconds, 2)})


# ---------------------------------------------------------------------------- ledger
class Ledger:
    """Every submitted application (and 'already applied' notices from sites), keyed by job URL."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.data: dict = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}

    def lookup(self, *urls: str) -> dict | None:
        for u in urls:
            if u and (rec := self.data.get(job_key(u))):
                return rec
        return None

    def record(self, urls: list[str], status: str, **info: Any) -> None:
        rec = {"status": status, "when": _now(), "urls": [canonical_job_url(u) for u in urls if u], **info}
        for u in urls:
            if u:
                self.data[job_key(u)] = rec
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.data, indent=1, default=str, ensure_ascii=False), encoding="utf-8")


def _now() -> str:
    return _dt.datetime.now().isoformat(timespec="seconds")


class Stopwatch:
    def __init__(self):
        self.t0 = time.monotonic()

    @property
    def seconds(self) -> float:
        return time.monotonic() - self.t0

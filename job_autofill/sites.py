"""Site adaptation: known applicant-tracking-system presets + per-site memory that learns.

Memory lives in ``site_memory/<domain>.json`` and records what worked on that site:
which buttons move the form forward, which fill strategy each kind of field needs,
how long the site takes to render, etc. It is plain JSON – edit or delete it freely.
"""
from __future__ import annotations

import datetime as _dt
import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from .textmatch import norm


# --------------------------------------------------------------------------- ATS presets
@dataclass(frozen=True)
class Preset:
    name: str
    hosts: tuple[str, ...] = ()                 # substrings of the hostname
    dom_markers: tuple[str, ...] = ()           # substrings of page HTML (for embedded boards)
    next_texts: tuple[str, ...] = ()
    submit_texts: tuple[str, ...] = ()
    entry_texts: tuple[str, ...] = ()
    option_selectors: tuple[str, ...] = ()      # where dropdown options appear
    settle: float = 0.8
    strategies: dict = field(default_factory=dict)  # kind -> preferred fill strategy
    notes: str = ""


PRESETS: list[Preset] = [
    Preset("greenhouse", ("greenhouse.io",), ("boards.greenhouse.io", "grnhse_iframe", "greenhouse"),
           submit_texts=("Submit application", "Submit Application"),
           option_selectors=(".select__option", "[role=option]"), strategies={"combobox": "type_then_pick"}),
    Preset("lever", ("lever.co",), ("lever-jobs", "jobs.lever.co"),
           submit_texts=("Submit application",), entry_texts=("Apply for this job",)),
    Preset("workday", ("myworkdayjobs.com", "workday.com"), ("data-automation-id",),
           next_texts=("Save and Continue", "Next", "Continue"), submit_texts=("Submit",),
           entry_texts=("Apply", "Apply Manually", "Autofill with Resume"),
           option_selectors=("[data-automation-id=promptOption]", "[role=option]"), settle=2.0,
           strategies={"text": "type", "combobox": "type_then_pick"},
           notes="Needs an account per employer; the agent pauses at sign-in."),
    Preset("ashby", ("ashbyhq.com",), ("ashby",), submit_texts=("Submit Application",)),
    Preset("smartrecruiters", ("smartrecruiters.com",), ("smartrecruiters",),
           next_texts=("Next",), submit_texts=("Submit", "Send"), entry_texts=("I'm interested",), settle=1.5),
    Preset("workable", ("workable.com",), ("workable",), submit_texts=("Submit application",),
           entry_texts=("Apply for this job",)),
    Preset("bamboohr", ("bamboohr.com",), (), submit_texts=("Submit Application",)),
    Preset("teamtailor", ("teamtailor.com",), ("teamtailor",), submit_texts=("Send application",),
           entry_texts=("Apply for this job",)),
    Preset("icims", ("icims.com",), ("icims",), next_texts=("Next", "Continue"), submit_texts=("Submit",), settle=2.0),
    Preset("taleo", ("taleo.net",), ("taleo",), next_texts=("Save and Continue", "Next"), submit_texts=("Submit",), settle=2.0),
    Preset("successfactors", ("successfactors", "sapsf"), (), next_texts=("Next", "Continue"),
           submit_texts=("Apply", "Submit"), settle=2.0),
    Preset("linkedin", ("linkedin.com",), (), next_texts=("Next", "Review"), submit_texts=("Submit application",),
           entry_texts=("Easy Apply",), notes="LinkedIn restricts automation in its user agreement."),
    Preset("indeed", ("indeed.com",), (), next_texts=("Continue",), submit_texts=("Submit your application",),
           entry_texts=("Apply now",)),
]
GENERIC = Preset("generic")


def detect_preset(url: str, html_sample: str = "") -> Preset:
    host = urlparse(url).netloc.lower()
    for p in PRESETS:
        if any(h in host for h in p.hosts):
            return p
    low = html_sample.lower()
    for p in PRESETS:
        if p.dom_markers and any(m.lower() in low for m in p.dom_markers):
            return p
    return GENERIC


# --------------------------------------------------------------------------- memory
@dataclass
class SiteMemory:
    domain: str
    ats: str = "generic"
    visits: int = 0
    submits: int = 0
    settle: float = 0.8
    buttons: dict = field(default_factory=lambda: {"entry": [], "next": [], "submit": []})
    avoid_buttons: list = field(default_factory=list)
    strategies: dict = field(default_factory=dict)        # kind -> strategy that worked
    field_strategies: dict = field(default_factory=dict)  # normalised label -> strategy
    notes: list = field(default_factory=list)
    updated: str = ""
    path: Path | None = None

    # ---- persistence
    @classmethod
    def load(cls, url: str, directory: str | Path = "site_memory") -> "SiteMemory":
        domain = registrable_domain(url)
        path = Path(directory) / f"{domain or 'local'}.json"
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            data.pop("path", None)
            mem = cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})
        else:
            mem = cls(domain=domain)
        mem.path = path
        return mem

    def save(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.updated = _dt.datetime.now().isoformat(timespec="seconds")
        data = asdict(self)
        data.pop("path")
        self.path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

    # ---- learning
    def remember_button(self, role: str, text: str) -> None:
        text = text.strip()
        lst = self.buttons.setdefault(role, [])
        if text and text not in lst:
            lst.insert(0, text)
            del lst[8:]

    def remember_strategy(self, kind: str, label: str, strategy: str, default: str) -> None:
        if strategy == default:
            return
        self.field_strategies[norm(label)[:80]] = strategy
        # if the same non-default strategy keeps winning for a kind, make it the site default
        same = [s for s in self.field_strategies.values() if s == strategy]
        if len(same) >= 2:
            self.strategies[kind] = strategy

    def strategy_for(self, kind: str, label: str, preset: Preset) -> str | None:
        return (self.field_strategies.get(norm(label)[:80]) or self.strategies.get(kind)
                or preset.strategies.get(kind))

    def note_settle(self, seconds: float) -> None:
        # slowly track how long the site needs before the form is stable
        self.settle = round(min(6.0, max(0.5, 0.7 * self.settle + 0.3 * seconds)), 2)

    def add_note(self, text: str) -> None:
        if text not in self.notes:
            self.notes.append(text)
            del self.notes[:-20]


def registrable_domain(url: str) -> str:
    host = urlparse(url).netloc.lower().split(":")[0]
    if not host:
        return "local"
    if host == "localhost" or re.fullmatch(r"[\d.]+|\[?[0-9a-f:]+\]?", host):
        return host.replace(":", "_")
    parts = host.split(".")
    # keep company subdomain for multi-tenant ATS hosts (acme.wd3.myworkdayjobs.com → acme...)
    if len(parts) > 2 and re.search(r"myworkdayjobs|greenhouse|lever|ashbyhq|workable|bamboohr|"
                                    r"teamtailor|icims|taleo|smartrecruiters", host):
        return host
    if len(parts) >= 3 and parts[-2] in ("co", "com", "org", "ac", "gov", "net") and len(parts[-1]) == 2:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])

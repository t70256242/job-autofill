"""Reading, writing and validating profile.yaml from code (and from `python -m job_autofill config …`).

    from job_autofill import Profile
    p = Profile.create("profile.yaml", first_name="Ayo", last_name="Doe", email="ayo@example.com")
    p.set("eligibility.requires_sponsorship", False)
    p.set_document("cv", "documents/Ayo_Doe_CV.pdf")          # checked, stored relative to profile.yaml
    p.update({"preferences": {"how_did_you_hear": "LinkedIn"}})
    for issue in p.validate():
        print(issue)
    p.save()                                                  # keeps a .bak of the previous version

Secrets (API keys, bot tokens) never go in profile.yaml – they live in .env (see `set_secret`).
"""
from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

DOCUMENT_KINDS = ("cv", "cover_letter", "transcript", "portfolio", "certificate", "references", "signature_image")
SUPPORTED_DOC_TYPES = (".pdf", ".docx", ".doc", ".odt", ".rtf", ".txt", ".png", ".jpg", ".jpeg")

# every key the agent reads, with what it is – used by validate(), `config keys` and the docs
KNOWN_KEYS: dict[str, str] = {
    "settings.engine": "ollama | claude | openai | none",
    "settings.model": "local Ollama model, e.g. qwen2.5:3b",
    "settings.vision_model": "optional local vision model for unfamiliar pages",
    "settings.ollama_host": "Ollama address (default http://localhost:11434)",
    "settings.num_ctx": "model context window (default 8192)",
    "settings.timeout": "seconds to wait for the local model to start answering",
    "settings.fast": "hosted models tried first: groq, openrouter (keys in .env)",
    "settings.route": "fast_first | local_first | local_only",
    "settings.fast_models": "per provider model list override, e.g. {groq: [openai/gpt-oss-120b]}",
    "settings.max_minutes": "work-time limit per application (default 25)",
    "settings.max_handovers": "hand-overs to you per application before pausing (default 5)",
    "settings.human_timeout": "minutes to wait for your reply before pausing (default 30)",
    "settings.auto_submit": "submit without asking (default false)",
    "notify.channels": "telegram and/or ntfy",
    "notify.remote_url": "your remote-desktop link (shown as a button)",
    "notify.screenshots": "attach screenshots to notifications (default true)",
    "notify.events": "human, question, approve, result",
    "notify.download_dir": "where files you send the Telegram bot are saved (default documents/received)",
    "settings.keep_awake": "true (default) – stop Windows sleeping while an application runs",
    "settings.log_file": "true (default) – also write what you see to runs/logs/<date>.log",
    "translate.enabled": "auto (default) | false – fill forms in other languages by reading them in English",
    "translate.answer_language": "english (default) | page – language for answers the model writes on such forms",
    "personal.first_name": "", "personal.middle_name": "", "personal.last_name": "", "personal.preferred_name": "",
    "personal.full_name": "only if it isn't first + last", "personal.pronouns": "",
    "personal.email": "", "personal.phone": "", "personal.phone_country_code": "e.g. +44",
    "personal.date_of_birth": "YYYY-MM-DD (only used if a form asks)",
    "personal.address.line1": "", "personal.address.line2": "", "personal.address.city": "",
    "personal.address.region": "", "personal.address.postcode": "", "personal.address.country": "",
    "personal.linkedin": "", "personal.github": "", "personal.website": "", "personal.portfolio": "",
    "personal.twitter": "",
    "work.current_title": "", "work.current_company": "", "work.years_experience": "",
    "work.notice_period": "e.g. 1 month", "work.available_from": "YYYY-MM-DD",
    "work.salary_expectation": "never guessed – the agent asks if this is empty",
    "work.current_salary": "", "work.office_attendance": "e.g. hybrid, 3 days a week",
    "work.willing_to_relocate": "true/false", "work.willing_to_travel": "", "work.remote": "",
    "education": "list: {institution, degree, field, start: YYYY-MM, end: YYYY-MM, grade}",
    "experience": "list: {title, company, start, end, highlights: [...]}",
    "skills": "list", "languages": "list: {language, level}", "summary": "a few sentences",
    "eligibility.authorized_to_work": "{UK: true, default: false} – per country",
    "eligibility.requires_sponsorship": "true/false", "eligibility.work_status": "e.g. British citizen",
    "eligibility.nationality": "", "eligibility.over_18": "", "eligibility.driving_licence": "",
    "eligibility.security_clearance": "", "eligibility.criminal_record": "",
    "eeo": "diversity answers (default: Prefer not to say)",
    "consents.accept_terms": "", "consents.accept_privacy": "", "consents.marketing": "talent-pool / news (default false)",
    "preferences.how_did_you_hear": "string or list of fallbacks",
    "documents_dir": "folder the CV / cover letter are discovered in (default documents/)",
    "documents": "pinned files: {cv, cover_letter, transcript, …}",
    "answers": "list: {question, answer, keywords}",
}
TOP_LEVEL = {k.split(".")[0] for k in KNOWN_KEYS}
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class ConfigError(ValueError):
    """profile.yaml can't be read; the message says where and why."""


@dataclass
class Issue:
    level: str          # error | warning | info
    key: str
    message: str

    def __str__(self) -> str:
        icon = {"error": "✗", "warning": "!", "info": "·"}.get(self.level, "·")
        return f"{icon} {self.key}: {self.message}"


def load_yaml(path: Path) -> dict:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except FileNotFoundError:
        raise ConfigError(f"{path} not found – create one with `python -m job_autofill config init` "
                          f"or `init-profile`") from None
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        where = f" (line {mark.line + 1}, column {mark.column + 1})" if mark else ""
        raise ConfigError(f"{path} isn't valid YAML{where}: {getattr(e, 'problem', e)}. "
                          f"Common causes: a tab instead of spaces, a ':' inside an unquoted value, "
                          f"or a list item without '- '.") from None
    if not isinstance(data, dict):
        raise ConfigError(f"{path} should contain sections like 'personal:' – found a {type(data).__name__}")
    return data


def coerce(value: str) -> Any:
    """Command-line values: 'true' → True, '3' → 3, '[a, b]' → list, 'null' → None, else the string."""
    if not isinstance(value, str):
        return value
    try:
        v = yaml.safe_load(value)
    except yaml.YAMLError:
        return value
    return value if isinstance(v, (dict,)) and ":" not in value else v


def set_path(data: dict, dotted: str, value: Any) -> None:
    """data['a']['b'][0]['c'] = value for 'a.b.0.c', creating dicts/lists as needed."""
    parts = dotted.split(".")
    cur: Any = data
    for i, part in enumerate(parts):
        last = i == len(parts) - 1
        nxt_is_index = not last and parts[i + 1].isdigit()
        if isinstance(cur, list):
            idx = int(part)
            while len(cur) <= idx:
                cur.append({} if not last else None)
            if last:
                cur[idx] = value
            else:
                if not isinstance(cur[idx], (dict, list)):
                    cur[idx] = [] if nxt_is_index else {}
                cur = cur[idx]
        else:
            if last:
                cur[part] = value
            else:
                if not isinstance(cur.get(part), (dict, list)):
                    cur[part] = [] if nxt_is_index else {}
                cur = cur[part]


def unset_path(data: dict, dotted: str) -> bool:
    parts = dotted.split(".")
    cur: Any = data
    for part in parts[:-1]:
        cur = cur[int(part)] if isinstance(cur, list) and part.isdigit() else (cur or {}).get(part)
        if cur is None:
            return False
    if isinstance(cur, dict) and parts[-1] in cur:
        del cur[parts[-1]]
        return True
    return False


def deep_merge(base: dict, extra: dict) -> dict:
    for k, v in (extra or {}).items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            deep_merge(base[k], v)
        else:
            base[k] = v
    return base


def check_document(path: str | Path, base_dir: Path) -> tuple[Path, list[Issue]]:
    p = Path(os.path.expandvars(os.path.expanduser(str(path))))
    full = p if p.is_absolute() else (base_dir / p)
    issues = []
    if not full.exists():
        issues.append(Issue("error", "documents", f"{full} doesn't exist"))
    elif full.is_dir():
        issues.append(Issue("error", "documents", f"{full} is a folder, not a file"))
    else:
        if full.suffix.lower() not in SUPPORTED_DOC_TYPES:
            issues.append(Issue("warning", "documents", f"{full.name}: {full.suffix} files may not be accepted by "
                                                        f"application forms (PDF or Word is safest)"))
        size = full.stat().st_size
        if size == 0:
            issues.append(Issue("error", "documents", f"{full.name} is empty"))
        elif size > 10 * 1024 * 1024:
            issues.append(Issue("warning", "documents", f"{full.name} is {size // (1024 * 1024)} MB – many forms "
                                                        f"limit uploads to 5–10 MB"))
        try:
            with full.open("rb"):
                pass
        except OSError as e:
            issues.append(Issue("error", "documents", f"{full.name} can't be opened ({e.strerror}) – is it open in "
                                                      f"another program?"))
    return full, issues


def relative_to(path: Path, base: Path) -> str:
    try:
        return path.resolve().relative_to(base.resolve()).as_posix()
    except ValueError:
        return str(path.resolve())


def validate(profile) -> list[Issue]:
    """Everything that would make applications go wrong, before you start one."""
    d = profile.data
    out: list[Issue] = []
    for top in d:
        if top not in TOP_LEVEL:
            close = [t for t in TOP_LEVEL if t[:4] == str(top)[:4]]
            out.append(Issue("warning", str(top), "unknown section – it's ignored" +
                             (f" (did you mean {close[0]!r}?)" if close else "")))
    for key in ("personal.first_name", "personal.last_name", "personal.email", "personal.phone"):
        if not profile.get(key):
            out.append(Issue("error", key, "missing – almost every form asks for it"))
    email = profile.get("personal.email")
    if email and not EMAIL_RE.match(str(email)):
        out.append(Issue("error", "personal.email", f"{email!r} doesn't look like an email address"))
    phone = str(profile.get("personal.phone") or "")
    if phone and len(re.sub(r"\D", "", phone)) < 7:
        out.append(Issue("error", "personal.phone", f"{phone!r} has too few digits"))
    if not profile.get("personal.address.country"):
        out.append(Issue("warning", "personal.address.country", "missing – used for right-to-work and phone questions"))
    if profile.get("eligibility.requires_sponsorship") is None:
        out.append(Issue("warning", "eligibility.requires_sponsorship", "not set – you'll be asked on most forms"))
    if not profile.get("eligibility.authorized_to_work"):
        out.append(Issue("warning", "eligibility.authorized_to_work", "not set – e.g. {UK: true, default: false}"))
    if not profile.get("work.salary_expectation"):
        out.append(Issue("info", "work.salary_expectation", "empty – the agent will ask you when a form wants it"))
    for i, e in enumerate(d.get("education") or []):
        if isinstance(e, str):
            out.append(Issue("warning", f"education.{i}", "a plain line – use {institution, degree, field, start, end} "
                                                          "so School / Degree / dates fill reliably"))
        elif isinstance(e, dict) and not (e.get("institution") and e.get("degree")):
            out.append(Issue("warning", f"education.{i}", "needs at least institution and degree"))
    for i, e in enumerate(d.get("experience") or []):
        if isinstance(e, dict):
            for k in ("title", "company"):
                v = e.get(k)
                if v in (None, "") or (isinstance(v, str) and re.search(r"\bnull\b|\d{4}", v) and k == "company"):
                    out.append(Issue("warning", f"experience.{i}.{k}", f"looks wrong: {v!r}"))
    # documents
    docs = d.get("documents") or {}
    for kind, path in docs.items() if isinstance(docs, dict) else []:
        if path:
            _, iss = check_document(path, profile.base_dir)
            out += [Issue(i.level, f"documents.{kind}", i.message) for i in iss]
    if not profile.document("cv"):
        out.append(Issue("error", "documents.cv", f"no CV found – put it in {profile.documents_dir} or "
                                                  f"`config set-doc cv PATH`"))
    elif not profile.document_text("cv").strip():
        out.append(Issue("warning", "documents.cv", "no text could be read from the CV (scanned image?) – answers "
                                                    "from the CV won't work"))
    # secrets in the wrong place
    flat = yaml.safe_dump(d)
    if re.search(r"gsk_[A-Za-z0-9]{20,}|sk-[A-Za-z0-9]{20,}|\d{8,10}:[A-Za-z0-9_-]{30,}", flat):
        out.append(Issue("error", "settings", "an API key or bot token is in profile.yaml – move it to .env"))
    settings = d.get("settings") or {}
    if settings.get("route") not in (None, "fast_first", "local_first", "local_only"):
        out.append(Issue("error", "settings.route", "must be fast_first, local_first or local_only"))
    return out


def set_secret(name: str, value: str, env_path: str | Path = ".env") -> Path:
    """Add or replace NAME=value in .env (created if missing). Secrets live here, never in profile.yaml."""
    p = Path(env_path)
    lines = p.read_text(encoding="utf-8").splitlines() if p.exists() else []
    out, done = [], False
    for line in lines:
        if re.match(rf"\s*(export\s+)?{re.escape(name)}\s*=", line):
            out.append(f"{name}={value}")
            done = True
        else:
            out.append(line)
    if not done:
        out.append(f"{name}={value}")
    p.write_text("\n".join(out) + "\n", encoding="utf-8")
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass
    os.environ[name] = value
    return p


def backup(path: Path) -> Path | None:
    if path.exists():
        b = path.with_suffix(path.suffix + ".bak")
        shutil.copy2(path, b)
        return b
    return None

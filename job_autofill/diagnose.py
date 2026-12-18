"""Detect and diagnose: turn what's on the page into typed problems with a probable cause.

Used at every checkpoint (page loaded, before Next/Submit, after a click, after Submit). It only *reads* the
snapshot – fixing is recovery.py's job. Kinds are generic (nothing here is specific to one website):

  human-only      captcha, login, verification_code
  stop            duplicate (already applied), job_closed
  website         session_expired, server_error, network, overlay, unexpected_page
  field           field_invalid, required_empty, selection_missing, upload_missing
  page            page_errors (errors on the page not tied to any field)
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field as dc_field
from typing import Any

from .fields import Field, PageSnapshot

SESSION_RE = re.compile(r"session (has )?(expired|timed out|ended)|please (log|sign) in again|timed out due to inactivity|"
                        r"your (login|session) is no longer valid|page (has )?expired", re.I)
SERVER_RE = re.compile(r"\b(500|502|503|504)\b.{0,40}(error|server|gateway|unavailable)|internal server error|bad gateway|"
                       r"service (is )?(temporarily )?unavailable|something went wrong|an unexpected error (has )?occurred|"
                       r"oops[!,.]? (something|an error|we)|we.re having (some )?(technical )?(trouble|issues)", re.I)
NETWORK_RE = re.compile(r"this site can.?t be reached|err_(internet_disconnected|connection_\w+|name_not_resolved|timed_out|network\w*)|"
                        r"you are offline|no internet( connection)?|network error|failed to fetch|connection (was )?(lost|reset|refused)", re.I)
from . import i18n as _i18n  # noqa: E402
DUPLICATE_RE = re.compile(r"(you( have|.ve) )?already (applied|submitted)|you have (previously|recently) applied|duplicate application|"
                          r"application (for this (job|position|role) )?already exists|you.ve applied to this (job|role|position)|"
                          + _i18n.DUPLICATE_WORDS, re.I)
CLOSED_RE = re.compile(r"no longer accepting applications|(job|position|vacancy|role|posting) (has been|is) (closed|filled|removed)|"
                       r"this (job|position|role) (is )?(no longer|not) (available|open)|posting (has )?expired|job not found|"
                       # pages that don't exist any more (Workday: "The page you are looking for doesn't exist.")
                       r"page (you are|you're|you were) looking for (doesn'?t|does not|no longer|could not|can'?t|cannot)|"
                       r"\b(page|job|posting|requisition) (was )?not found\b|\b404\b.{0,40}(not found|error|page)|"
                       r"(job|position|posting|vacancy|requisition|role) (is )?no longer (available|active|open|posted|exists?)|"
                       r"(has|have) been (filled|removed|taken down|withdrawn)|no longer exists|this (job|position) has expired|"
                       r"applications? (are|is) (now )?closed|deadline (for applications )?has passed|" + _i18n.CLOSED_WORDS, re.I)
LOGIN_RE = re.compile(r"\b(sign in|log in|login)\b.{0,40}\b(to (continue|apply)|required)|create (an )?account to (apply|continue)", re.I)

HUMAN_KINDS = {"captcha", "login", "verification_code"}
STOP_KINDS = {"duplicate", "job_closed"}
FIELD_KINDS = {"field_invalid", "required_empty", "selection_missing", "upload_missing"}


@dataclass
class Problem:
    kind: str
    cause: str                 # website | interaction | logic | missing_info | wrong_data | human
    detail: str
    message: str = ""          # the website's own words, if any
    field: Field | None = None
    overlay: dict | None = None
    data: dict = dc_field(default_factory=dict)

    @property
    def signature(self) -> str:
        """Stable id for retry budgets: the same problem on the same thing."""
        target = (self.field.question[:80] if self.field else "") or (self.overlay or {}).get("text", "")[:60]
        return f"{self.kind}|{target}"

    def describe(self) -> dict[str, Any]:
        d = {"kind": self.kind, "cause": self.cause, "detail": self.detail}
        if self.message:
            d["message"] = self.message[:200]
        if self.field is not None:
            d["field"] = self.field.question[:100]
            d["value"] = str(self.field.value)[:80] if self.field.value not in (None, "", []) else ""
        if self.overlay:
            d["overlay"] = self.overlay.get("text", "")[:100]
        return d


def page_health(snap: PageSnapshot) -> list[Problem]:
    """Problems about the page as a whole. Checked first: they make field-level work pointless."""
    head = (snap.title + " " + snap.text[:3000])
    out: list[Problem] = []
    real_fields = [f for f in snap.fields if f.kind not in ("checkbox",)]
    if snap.url.startswith("chrome-error://") or NETWORK_RE.search(snap.title) or (NETWORK_RE.search(head) and not real_fields):
        out.append(Problem("network", "website", "the page couldn't be loaded (connection problem)", _quote(NETWORK_RE, head)))
    if SERVER_RE.search(head) and len(real_fields) < 3:
        out.append(Problem("server_error", "website", "the website reported a server error", _quote(SERVER_RE, head)))
    if SESSION_RE.search(head):
        out.append(Problem("session_expired", "website", "the website's session has expired", _quote(SESSION_RE, head)))
    if DUPLICATE_RE.search(head):
        out.append(Problem("duplicate", "website", "the website says you've already applied", _quote(DUPLICATE_RE, head)))
    if CLOSED_RE.search(head) and len(real_fields) < 2:
        out.append(Problem("job_closed", "website", "the job is no longer open", _quote(CLOSED_RE, head)))
    if snap.captcha:
        out.append(Problem("captcha", "human", "a CAPTCHA / human-verification challenge is shown"))
    if snap.has_password and len(snap.fields) <= 3:
        out.append(Problem("login", "human", "the site wants you to sign in or create an account", _quote(LOGIN_RE, head)))
    for ov in snap.overlays:
        if ov.get("blocking") or (ov.get("kind") == "cookie" and not ov.get("has_form")):
            out.append(Problem("overlay", "website", f"a {ov['kind']} {'banner' if ov['kind'] == 'cookie' else 'pop-up'} "
                               f"{'is covering the form' if ov.get('blocking') else 'is open'}", ov.get("text", "")[:150], overlay=ov))
    return out


def field_problems(snap: PageSnapshot, *, check_required: bool, ignore: set[str] | None = None) -> list[Problem]:
    """Problems with individual fields. check_required=False on first sight of a page (nothing filled yet)."""
    from .agent import is_verification_field
    ignore = ignore or set()
    out: list[Problem] = []
    for f in snap.fields:
        if f.id in ignore or is_verification_field(f) or f.kind == "signature":
            continue
        r = f.raw
        empty = f.is_empty()
        msg = r.get("error") or r.get("validation") or ""
        if f.kind == "file":
            uploaded = bool(r.get("files")) or bool(r.get("shown_file")) or bool(f.value)
            if check_required and f.required and not uploaded:
                out.append(Problem("upload_missing", "interaction", "a required document hasn't been uploaded", msg, field=f))
            elif msg and re.search(r"fail|error|too large|not supported|invalid|try again", msg, re.I):
                out.append(Problem("upload_missing", "interaction", "the upload was rejected", msg, field=f))
            continue
        if not empty and (msg or r.get("valid") is False or r.get("aria_invalid") or f.id in snap.invalid_ids):
            out.append(Problem("field_invalid", "wrong_data", "the site rejected this value", msg or "marked invalid", field=f))
        elif empty and check_required and (f.required or (msg and re.search(r"required|missing|please (select|choose|enter)", msg, re.I))):
            kind = "selection_missing" if f.kind in ("combobox", "select", "radio", "toggle", "checkbox_group") else "required_empty"
            out.append(Problem(kind, "missing_info" if kind == "required_empty" else "interaction",
                               "a required question is still unanswered", msg, field=f))
        elif empty and msg and check_required and f.kind == "checkbox" and re.search(r"required|must|agree|accept", msg, re.I):
            out.append(Problem("required_empty", "missing_info", "a required box isn't ticked", msg, field=f))
    return out


def page_errors(snap: PageSnapshot, before: PageSnapshot | None, field_issues: list[Problem]) -> list[Problem]:
    """Error messages on the page that aren't explained by a field problem we already found."""
    from .verify import ERROR_TEXT_RE
    old = set(before.errors) if before else set()
    questions = [p.field.question.lower()[:45] for p in field_issues if p.field is not None]
    messages = [(p.message or "").lower()[:60] for p in field_issues if p.message]
    out = []
    for e in snap.errors:
        low = e.lower()
        if e in old:
            continue
        if any(q and q in low for q in questions) or any(m and m in low for m in messages):
            continue                                   # it's about a field we already flagged
        if field_issues and len(e) < 80 and ERROR_TEXT_RE.search(e):
            continue                                   # a generic "please correct the form" banner
        out.append(Problem("page_errors", "logic", "the website shows an error message", e))
    return out[:5]


def diagnose(snap: PageSnapshot, *, phase: str, before: PageSnapshot | None = None,
             ignore: set[str] | None = None) -> list[Problem]:
    """phase: 'load' (just arrived), 'check' (filled, before Next/Submit), 'after' (after Next/Submit was clicked)."""
    problems = page_health(snap)
    if any(p.kind in HUMAN_KINDS | STOP_KINDS | {"network", "server_error", "session_expired"} for p in problems):
        return problems
    if phase != "load":
        fp = field_problems(snap, check_required=True, ignore=ignore)
        problems += fp
        if phase == "after":
            problems += page_errors(snap, before, fp)
    return problems


def _quote(rx: re.Pattern, text: str) -> str:
    """The sentence (or line) containing the match – what the site actually said, without surrounding menus."""
    m = rx.search(text)
    if not m:
        return ""
    starts = [text.rfind(c, 0, m.start()) for c in (".", "!", "?", "\n")]
    start = max(starts) + 1
    ends = [i for i in (text.find(c, m.end()) for c in (".", "!", "?", "\n")) if i != -1]
    end = (min(ends) + 1) if ends else len(text)
    if m.start() - start > 120:                 # no sentence break nearby: keep it short
        start = m.start() - 40
    if end - m.end() > 160:
        end = m.end() + 80
    return text[start:end].strip()

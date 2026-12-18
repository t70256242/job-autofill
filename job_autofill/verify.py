"""Submission verification: clicking Submit proves nothing – collect evidence that the site accepted it.

Verdicts:
  confirmed   strong evidence (new confirmation message, application reference, confirmation URL) and no errors
  rejected    the site shows errors, or the same form is still there
  unverified  something changed (e.g. the form disappeared) but nothing confirms acceptance
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import urlparse

from .fields import PageSnapshot

from . import i18n as _i18n  # noqa: E402
CONFIRM_RE = re.compile(
    r"thank(s| you) for (your )?(applying|application|submitting|submission)|"
    r"(your )?application (has been |was |is )?(successfully )?(submitted|received|sent|complete(d)?)|"
    r"we('| ha)ve received your (application|submission)|successfully (applied|submitted)|"
    r"application submitted|submission (received|successful)|you.ve (successfully )?applied|"
    r"we.ll be in touch|we will review your application|your application is (now )?(being reviewed|under review)" + "|" + _i18n.CONFIRM_WORDS, re.I)
REFERENCE_RE = re.compile(r"(application|reference|confirmation|candidate|submission)\s*(id|number|no\.?|#|ref(erence)?|code)"
                          r"\s*(is)?[:#\s]*([A-Z0-9][A-Z0-9-]{3,})", re.I)
CONFIRM_URL_RE = re.compile(r"(thank|thanks|confirm|confirmation|success|submitted|complete|applied)", re.I)
ERROR_TEXT_RE = re.compile(r"needs? corrections?|missing (entry|entries|information|required)|\b(is|are) required\b|"
                           r"please (fix|correct|complete|fill in|review the)|there (was|were) (an |some )?(errors?|problems?)|"
                           r"errors? (in|on) (the|your) (form|application)|could not be submitted|couldn.t be submitted|failed to submit" + "|" + _i18n.ERROR_WORDS, re.I)


@dataclass
class Verdict:
    status: str                       # confirmed | rejected | unverified
    evidence: list = field(default_factory=list)
    errors: list = field(default_factory=list)
    reference: str = ""

    @property
    def ok(self) -> bool:
        return self.status == "confirmed"


def _new(rx: re.Pattern, before: str, after: str) -> list[str]:
    """Matches in `after` that were not already on the page before (consent text etc. doesn't count)."""
    out = []
    low_before = before.lower()
    for m in rx.finditer(after):
        window = after[max(0, m.start() - 40): m.end() + 120].strip()
        if m.group(0).lower() not in low_before or window[:70].lower() not in low_before:
            out.append(window)
    return out


def verify_submission(before: PageSnapshot | None, after: PageSnapshot, *, url_before: str = "", moved: bool = False) -> Verdict:
    from .agent import is_verification_field
    b_text = before.text if before else ""
    old_errors = set(before.errors) if before else set()
    errors = [e for e in after.errors if e not in old_errors] or _new(ERROR_TEXT_RE, b_text, after.text[:8000])
    if errors:
        return Verdict("rejected", errors=errors[:10])

    evidence = []
    confirm = _new(CONFIRM_RE, b_text, after.text[:8000])
    if confirm:
        evidence.append(f"confirmation message: {confirm[0][:120]!r}")
    ref = ""
    for m in REFERENCE_RE.finditer(after.text[:8000]):
        if m.group(0).lower() not in b_text.lower():
            ref = m.group(4)
            evidence.append(f"application reference: {ref}")
            break
    path_after = urlparse(after.url or "").path
    if url_before and after.url != url_before and CONFIRM_URL_RE.search(path_after) and not CONFIRM_URL_RE.search(urlparse(url_before).path):
        evidence.append(f"confirmation page address: {path_after}")
    if evidence:
        return Verdict("confirmed", evidence=evidence, reference=ref)

    real = [f for f in after.fields if f.kind != "checkbox" and not is_verification_field(f)]
    same_form = before is not None and real and after.signature == before.signature
    if same_form or (real and not moved):
        return Verdict("rejected", errors=["the same form is still shown and nothing confirms the submission"])
    if any(is_verification_field(f) for f in after.fields):
        return Verdict("unverified", evidence=["the site now asks for a verification code"])
    if moved and not real:
        return Verdict("unverified", evidence=["the form went away, but no confirmation message or reference was shown"])
    return Verdict("unverified", evidence=["the page changed but no confirmation was found"])

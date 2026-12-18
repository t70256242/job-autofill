"""Small text-normalisation and fuzzy option-matching helpers."""
from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher
from typing import Any

YES = {"yes", "y", "true", "1", "i do", "i am", "i agree", "agree", "i have", "correct"}
NO = {"no", "n", "false", "0", "i do not", "i don t", "i am not", "none", "i have not"}
PLACEHOLDER_RE = re.compile(r"^(|select|choose|please select|select an option|select one|--+|\.\.\.|"
                            r"select\.\.\.|choose an option|please choose|none selected|"
                            # other languages (accents already removed by norm)
                            r"selecciona|seleccione|seleccionar|elige|elija|selectionnez|selectionner|choisir|"
                            r"choisissez|bitte (aus)?wahlen|auswahlen|wahlen|seleziona|scegli|selecione|escolha|"
                            r"selecteer|kies|maak een keuze)( (una|un|une|uma|een) (opcion|option|opcao|optie))?$")
DECLINE_RE = re.compile(r"prefer not|decline|don t wish|do not wish|not to (say|disclose|answer)|"
                        r"rather not|choose not")


BRANDS = {"linkedin", "indeed", "glassdoor", "reed", "totaljobs", "otta", "google", "bing", "facebook", "instagram",
          "twitter", "tiktok", "youtube", "monster", "adzuna", "wellfound", "angellist", "cwjobs", "guardian",
          "arbeitnow", "seek", "stepstone", "ziprecruiter", "dice", "hired", "jobsite", "cvlibrary", "xing",
          "meetup", "github", "stackoverflow", "reddit", "discord", "slack", "whatsapp", "telegram"}


def _words(s: Any) -> set[str]:
    """Plain lowercase words, without splitting 'LinkedIn' into 'linked in' (for brand names)."""
    return set(re.sub(r"[^a-z0-9]+", " ", str(s or "").lower()).split())


class Prefs(list):
    """An answer with fallbacks, best first: the first one that matches an option is used.
    e.g. Prefs(["Arbeitnow", "Google", "Job board", "Other"]) for 'How did you hear about us?'."""

    def __str__(self) -> str:
        return str(self[0]) if self else ""


def norm(s: Any) -> str:
    s = str(s if s is not None else "")
    s = re.sub(r"([a-z])([A-Z])", r"\1 \2", s)
    s = s.lower().replace("'", " ").replace("’", " ")
    # España → espana, Más → mas, Größe → grosse: forms in other languages match like English ones
    s = unicodedata.normalize("NFKD", s.replace("ß", "ss"))
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"[^\w+@]+|_", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def similarity(a: str, b: str) -> float:
    a, b = norm(a), norm(b)
    if not a or not b:
        return 0.0
    seq = SequenceMatcher(None, a, b).ratio()
    ta, tb = set(a.split()), set(b.split())
    jac = len(ta & tb) / max(1, len(ta | tb))
    return max(seq, jac)


def is_placeholder(text: str) -> bool:
    return bool(PLACEHOLDER_RE.match(norm(text).rstrip(".")))


def to_text(answer: Any) -> str:
    if isinstance(answer, Prefs):
        return str(answer)
    if isinstance(answer, bool):
        return "Yes" if answer else "No"
    if isinstance(answer, (list, tuple)):
        return ", ".join(map(str, answer))
    return "" if answer is None else str(answer)


def match_option(answer: Any, options: list[dict], min_score: float = 0.62) -> dict | None:
    """Pick the option (dict with 'label'/'value') that best matches an answer."""
    if answer is None or not options:
        return None
    if isinstance(answer, Prefs):
        for alt in answer:
            # a generic answer ("Job board") must not pick an option naming a specific other site
            # ("LinkedIn Job Board"): that would state something untrue
            own = _words(alt)
            fair = [o for o in options if not ((_words(o.get("label")) & BRANDS) - own)]
            hit = match_option(alt, fair, min_score=max(min_score, 0.75))
            if hit:
                return hit
        return None
    a = norm(to_text(answer))
    if not a:
        return None
    candidates = [o for o in options if not is_placeholder(o.get("label", "")) or o.get("value")]
    candidates = [o for o in candidates if not is_placeholder(o.get("label", ""))] or candidates

    # exact match on label or value
    for o in candidates:
        if a in (norm(o.get("label")), norm(o.get("value"))):
            return o
    # yes / no style answers
    first = lambda o: (norm(o.get("label")).split() or [""])[0]  # noqa: E731
    if a in YES or a.startswith("yes"):
        hit = [o for o in candidates if first(o) in ("yes", "true", "i")]
        hit = [o for o in hit if not first(o) == "i" or not any(w in norm(o["label"]) for w in ("not", "don t", "do not"))]
        if hit:
            return hit[0]
    if a in NO or a.startswith("no "):
        hit = [o for o in candidates if first(o) in ("no", "false")]
        if hit:
            return hit[0]
    if DECLINE_RE.search(a):
        hit = [o for o in candidates if DECLINE_RE.search(norm(o.get("label")))]
        if hit:
            return hit[0]

    best, best_score = None, 0.0
    for o in candidates:
        for text in (o.get("label"), o.get("value")):
            t = norm(text)
            if not t:
                continue
            ta, tt = set(a.split()), set(t.split())
            if ta and ta <= tt:
                # option contains every word of the answer ("London, United Kingdom" → "London, England, United Kingdom")
                score = 0.92 + 0.08 * (len(ta) / len(tt))
            elif len(min(a, t, key=len)) >= 3 and (a in t or t in a):
                # option is only part of the answer ("United Kingdom" for "London, United Kingdom"): weaker
                score = 0.6 + 0.25 * (min(len(a), len(t)) / max(len(a), len(t)))
            else:
                score = similarity(a, t)
            if score > best_score:
                best, best_score = o, score
    return best if best_score >= min_score else None


def decline_option(options: list[dict]) -> dict | None:
    for o in options:
        if DECLINE_RE.search(norm(o.get("label"))):
            return o
    return None

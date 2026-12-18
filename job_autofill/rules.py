"""Deterministic answers from the profile for the common fields (no LLM call needed)."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable

from .fields import Field
from .profile import Profile
from .textmatch import Prefs, norm


@dataclass
class Answer:
    value: Any                   # str | bool | list[str] | Path-like (files) | None
    source: str                  # profile | custom | learned | llm | default
    needs_review: bool = False
    note: str = ""
    reusable: bool = False


Getter = Callable[[Profile, Field], Any]


@dataclass
class Rule:
    rx: str                       # regex on the normalised label/name/id/placeholder
    get: Getter
    tokens: tuple = ()            # HTML autocomplete tokens that also trigger the rule
    short: bool = False           # only for short labels ("Job title"), never for sentences/questions
    no_llm: str = ""              # if the profile value is missing: flag for review, never let the model guess


def g(path: str) -> Getter:
    return lambda p, f: p.get(path)


def _yn(v: Any) -> Any:
    if isinstance(v, bool):
        return "Yes" if v else "No"
    return v


def _address(p: Profile) -> str:
    a = [p.get("personal.address.line1"), p.get("personal.address.line2"), p.get("personal.address.city"),
         p.get("personal.address.region"), p.get("personal.address.postcode"), p.get("personal.address.country")]
    return ", ".join(x for x in a if x)


def _location(p: Profile, f: Field | None = None) -> str:
    return ", ".join(x for x in (p.get("personal.address.city"), p.get("personal.address.country")) if x)


def is_short(label: str) -> bool:
    """'Job title', 'Company *' → True; 'What is your salary expectation for this role?' → False."""
    return "?" not in label and len(norm(label).split()) <= 6


def _office(p: Profile, f: Field) -> Any:
    """'Are you available to work in Central London 3 days per week?' and similar."""
    explicit = p.get("work.office_attendance")
    if explicit not in (None, ""):
        return _yn(explicit)
    remote = str(p.get("work.remote_preference") or "").lower()
    city = str(p.get("personal.address.city") or "").lower()
    q = norm(f.label + " " + f.raw.get("help", ""))
    if remote.startswith("remote") or not city or city not in q:
        return None  # not enough to go on → model or you
    if f.kind in ("text", "textarea", "richtext"):
        days = re.search(r"\b(\d)\s*days?\b", q)
        extra = f" {days.group(1)} days per week" if days else ""
        return f"Yes – I'm based in {p.get('personal.address.city')} and happy to work from the office{extra}."
    return "Yes"


# --------------------------------------------------------------------------- free-text style fields
# Checked in order; first match wins. Specific "sentence" questions (salary, notice, start date) come
# BEFORE the generic short-label rules (title, company...), which only apply to short labels.
TEXT_RULES: list[Rule] = [
    Rule(r"\be ?mail\b", g("personal.email"), ("email",)),
    Rule(r"\b(first|given|fore) ?name\b|\bfname\b", g("personal.first_name"), ("given-name",)),
    Rule(r"\b(last|family|sur) ?name\b|\bsurname\b|\blname\b", g("personal.last_name"), ("family-name",)),
    Rule(r"\bmiddle ?name\b", g("personal.middle_name"), ("additional-name",)),
    Rule(r"\bpreferred (first )?name\b|\bknown as\b|\bnickname\b",
         lambda p, f: p.get("personal.preferred_name") or p.get("personal.first_name")),
    Rule(r"\bpronoun", g("personal.pronouns")),
    Rule(r"\b(phone|dial(ing)?|country) ?code\b", g("personal.phone_country_code"), ("tel-country-code",)),
    Rule(r"\b(phone|mobile|telephone|cell|contact number)\b", g("personal.phone"), ("tel", "tel-national")),
    Rule(r"linked ?in", g("personal.linkedin")),
    Rule(r"git ?hub", g("personal.github")),
    Rule(r"twitter|\bx handle\b", g("personal.twitter")),
    Rule(r"\b(portfolio|personal (web)?site|website|blog|url)\b",
         lambda p, f: p.get("personal.website") or p.get("personal.portfolio") or p.get("personal.github")
         or p.get("personal.linkedin"), short=True),   # LinkedIn last: it usually has its own field
    # money: never guessed
    Rule(r"\b(salary|compensation|pay|remuneration|day rate|rate)\b.*\b(expect|desired|requirement|looking for|seeking)|"
         r"\b(expected|desired|target) (salary|compensation|pay|base)", g("work.salary_expectation"),
         no_llm="work.salary_expectation"),
    Rule(r"\bcurrent (salary|compensation|pay|base)\b", g("work.current_salary"), no_llm="work.current_salary"),
    Rule(r"\bnotice period\b|\bweeks? notice\b|\bhow much notice\b", g("work.notice_period")),
    Rule(r"\b(earliest )?start date\b|\bavailable to start\b|\bwhen (can|could|would) you start\b|"
         r"\bhoping to start\b|\bstart (your |a )?(next|new) (role|job|position)\b|\bavailability\b|"
         r"\bavailable (from|to begin|for work)\b|\bdate available\b|\bearliest (date|availability)\b",
         g("work.earliest_start_date")),
    Rule(r"\byears? (of )?(relevant |professional |total )?experience\b|\bhow many years\b", g("work.years_experience")),
    Rule(r"\bavailable to work (in|from)\b|\bdays (a|per) week\b.*\b(office|on ?site|in person|london|city)|"
         r"\b(work|be) (in|from) the office\b|\bcommut", _office),
    # address / location
    Rule(r"\b(address( line)? ?1|street( address)?|address)\b(?!.*(email|line 2))",
         lambda p, f: _address(p) if f.kind in ("textarea", "richtext") else p.get("personal.address.line1"),
         ("address-line1", "street-address"), short=True),
    Rule(r"\baddress( line)? ?2\b|\bapartment|\bsuite\b", g("personal.address.line2"), ("address-line2",), short=True),
    Rule(r"\b(city|town|suburb)\b", g("personal.address.city"), ("address-level2",), short=True),
    Rule(r"\b(state|county|province|region)\b", g("personal.address.region"), ("address-level1",), short=True),
    Rule(r"\b(post ?code|zip|postal)\b", g("personal.address.postcode"), ("postal-code",), short=True),
    Rule(r"\bcountry\b(?!.*(code|authori|eligib|work))", g("personal.address.country"), ("country", "country-name"), short=True),
    Rule(r"\blocation\b|\bwhere (are|do) you (currently )?(based|located|live|reside)\b|\bresid(e|ence)\b|"
         r"\bcity of residence\b|\bwhere you (currently )?(live|reside)\b", _location),
    # current job (short labels only – "role" in a sentence is NOT a job-title question)
    Rule(r"\b(current|most recent|present|latest|previous)? ?(company|employer|organi[sz]ation)\b",
         lambda p, f: _job(p, f, "company"), ("organization",), short=True),
    Rule(r"\b(current|most recent|present|latest|previous)? ?(job )?(title|position|role)\b",
         lambda p, f: _job(p, f, "title"), ("organization-title",), short=True),
    Rule(r"\bnationality|citizenship\b", g("eligibility.nationality")),
    Rule(r"\b(how did you (hear|find|learn|come across)|where did you (hear|find|see)|referr(al|ed) source|source)\b",
         lambda p, f: _heard(p, f)),
    Rule(r"\b(if|when) (you )?(selected|chose|picked|answered) .{0,20}other\b|\bother.{0,15}\bplease (specify|state|tell)|"
         r"^\s*please specify\b", lambda p, f: _specify_other(p, f)),
    Rule(r"\bsignature\b|\bsign (here|below)\b|\btype your (full )?name\b|\belectronic signature\b",
         lambda p, f: p.full_name),
    Rule(r"^\s*(full |legal |your )?name\s*\*?$|\bfull name\b|\blegal name\b|\bcandidate name\b",
         lambda p, f: p.full_name, ("name",)),
]


HEAR_RE = re.compile(r"how did you (hear|find|learn|come across)|where did you (hear|find|see)|referr(al|ed) source|\bsource\b")


def _heard(p: Profile, f: Field) -> Any:
    """'How did you hear about us?' – the site you actually came from first, then your profile's answer,
    then generic choices, then 'Other'. For a free-text box, just the best one."""
    site = (getattr(p, "runtime", {}) or {}).get("source_site")
    mine = p.get("preferences.how_did_you_hear")
    if f.kind in ("text", "textarea", "richtext"):
        return f"{site} (job board)" if site else (mine or "Job board")
    boards = ["Job board", "Job Board / Website", "Online job board", "Job site", "Job posting", "Job portal"]
    general = ["Internet", "Online", "Website", "Search engine", "Google"]
    # when we know which job board you came from, only say true things about it (no profile default);
    # otherwise your profile's answer first
    alts = ([site] + boards if site else ([mine] if mine else []) + boards + general)
    alts.append("Other")
    return Prefs(dict.fromkeys(alts))   # keeps order, drops duplicates


def _specify_other(p: Profile, f: Field) -> Any:
    """'If you selected Other above, please specify' – only when the question before it was 'how did you hear'."""
    if not HEAR_RE.search(norm(f.raw.get("prev_label", ""))):
        return None
    site = (getattr(p, "runtime", {}) or {}).get("source_site")
    return f"{site} (job board)" if site else p.get("preferences.how_did_you_hear")


def _job(p: Profile, f: Field, what: str) -> Any:
    """Current / most recent employer or job title: profile.yaml first, then the CV.
    'Current employer' is only taken from the CV when the CV shows a job running to the present."""
    explicit = p.get(f"work.current_{what}")
    if explicit:
        return explicit
    recent = bool(re.search(r"\b(most recent|latest|previous|last)\b", norm(f.label)))
    job = p.latest_job(current_only=not recent)
    return getattr(job, what) if job else None


# ---------------------------------------------------------------- education
EDU_SECTION_RE = re.compile(r"\b(education|school|universit\w*|college|degree|academic|qualifications?|studies)\b")
WORK_SECTION_RE = re.compile(r"\b(experience|employment|employer|work history|career)\b")
EDU_FIELDS = [   # (what, label pattern) – checked on the field's own label
    ("school", r"\b(school|university|college|institution|name of (school|university|institution))\b"),
    ("degree", r"\b(degree( type| level)?|qualification|level of (education|study)|highest (level of )?education)\b"),
    ("field", r"\b(discipline|major|field of study|area of study|subject|course( of study)?|programme|program of study)\b"),
    ("start_month", r"\b(start|from|began|commenc)\w*\b.*\bmonth\b|\bmonth\b.*\b(start|from)\b"),
    ("start_year", r"\b(start|from|began|commenc)\w*\b.*\byear\b|\byear\b.*\b(start|from)\b"),
    ("end_month", r"\b(end|to|finish|complet|graduat)\w*\b.*\bmonth\b|\bmonth\b.*\b(end|graduat)"),
    ("end_year", r"\b(end|to|finish|complet|graduat)\w*\b.*\byear\b|\byear\b.*\b(end|graduat)|\bclass of\b"),
    ("end_date", r"\b(graduation|completion) date\b|\b(expected )?graduation\b|\bdate of graduation\b"),
]


def _edu_index(f: Field) -> int:
    """Greenhouse etc. number repeated education blocks: school--0, degree--1, education[1][school]."""
    for s in (f.raw.get("html_id", ""), f.raw.get("name", "")):
        m = re.search(r"(?:--|_|\[|-)(\d{1,2})\]?(?:\[\w+\])?$", s or "")
        if m:
            return int(m.group(1))
    return 0


def education_answer(f: Field, p: Profile) -> Answer | None:
    """School / Degree / Discipline / start-end dates of an education entry, from profile.yaml + the CV."""
    label = norm(f.label)
    section = norm(f.raw.get("section", ""))
    ident = norm(f.raw.get("html_id", "") + " " + f.raw.get("name", ""))
    boxes = norm(f.raw.get("containers", ""))
    in_work = bool(WORK_SECTION_RE.search(section) or re.search(r"\b(work ?experience|employment|job ?history)", boxes))
    in_edu = bool(EDU_SECTION_RE.search(section) or re.search(r"school|degree|educat|universit|graduat", ident)
                  or (re.search(r"\beducation", boxes) and not in_work))
    if in_work and not in_edu:
        return None
    if not (is_short(f.label) or in_edu):
        return None
    what = next((w for w, rx in EDU_FIELDS if re.search(rx, label)), None)
    if what is None:
        return None
    if what in ("start_month", "start_year", "end_month", "end_year") and not in_edu:
        return None            # a bare "End date year" could be a job's dates
    entries = p.education()
    if not entries:
        return None
    idx = _edu_index(f)
    if idx >= len(entries):
        return None
    e = entries[idx]
    if what == "school":
        return Answer(e.institution, "profile") if e.institution else None
    if what == "degree":
        alts = [x for x in [e.degree, *e.level_options()] if x]
        if f.kind in ("text", "textarea"):
            return Answer(e.degree or (alts[0] if alts else None), "profile") if alts else None
        return Answer(Prefs(alts), "profile") if alts else None
    if what == "field":
        if not e.field:
            return None
        return Answer(e.field if f.kind in ("text", "textarea") else Prefs([e.field, "Other"]), "profile")
    if what == "end_date":
        if e.current and not e.end_year:
            return None
        v = " ".join(x for x in (e.end_month, e.end_year) if x)
        if f.input_type in ("date", "month") or not e.end_month and f.input_type == "number":
            v = e.end_year
        return Answer(v, "profile") if v else None
    v = getattr(e, what)
    if v:
        return Answer(v, "profile")
    if what.endswith("_month"):
        # the CV has years only: never guess a month – ask you once, then it's remembered
        return Answer(None, "profile", needs_review=True,
                      note=f"your CV gives only the year for {e.describe()} – the month isn't known")
    return None


def _work_status(p: Profile, f: Field) -> Any:
    """'What best describes your legal work status in the UK?' – needs a specific answer, never a guess.
    Uses eligibility.work_status (e.g. "UK citizen", "Graduate visa", "Skilled Worker visa", "settled status")."""
    status = p.get("eligibility.work_status")
    if status:
        if f.options:
            words = [w for w in norm(status).split() if len(w) > 2]
            for o in f.options:          # "UK citizen" → "I'm a UK citizen"
                if words and all(w in norm(o["label"]) for w in words):
                    return o["label"]
        return status
    nat = norm(p.get("eligibility.nationality") or "")
    if nat in ("british", "uk", "united kingdom") and re.search(r"\b(uk|united kingdom|britain)\b", norm(f.label)):
        return Prefs(["UK citizen", "British citizen", "citizen"])
    return None


def _has_notice(p: Profile) -> Any:
    n = p.get("work.notice_period")
    if n in (None, ""):
        return None
    return "No" if re.search(r"^\s*(0|none|no|n/?a|immediate(ly)?|available now)\b", str(n), re.I) else "Yes"


def _work_auth(p: Profile, f: Field) -> Any:
    auth = p.get("eligibility.authorized_to_work")
    if isinstance(auth, dict):  # {UK: true, US: false, ...}
        q = norm(f.haystack)
        aliases = {"uk": ("uk", "united kingdom", "britain", "england"), "us": ("us", "usa", "united states")}
        def find(text: str, short_ok: bool = True) -> list:
            hits = []
            for country, val in auth.items():
                names = aliases.get(norm(country), (norm(country),))
                names = [n for n in names if short_ok or len(n) > 2]   # "us" in page text is usually the word
                if norm(country) != "default" and any(re.search(rf"\b{re.escape(n)}\b", text) for n in names):
                    hits.append((country, val))
            return hits
        hits = find(q)
        if not hits:
            # "...the country where you're applying?" → the job's location (page text), preferring your own country
            page = norm((getattr(p, "runtime", {}) or {}).get("page_text", "")[:3000])
            hits = find(page, short_ok=False)
            home = norm(p.get("personal.address.country") or "")
            mine = [h for h in hits if norm(h[0]) in (home, "uk" if home == "united kingdom" else home)]
            hits = mine or hits
        if hits:
            return hits[0][1]
        return auth.get("default")
    return auth


def _rtw_combined(p: Profile, f: Field) -> Any:
    """'Do you have the right to work in the UK or do you require sponsorship?' – one answer from two facts."""
    auth = _work_auth(p, f)
    spons = p.get("eligibility.requires_sponsorship")
    if auth is None:
        return None
    eligible = bool(auth) and not bool(spons)
    if f.kind in ("text", "textarea", "richtext"):
        return ("Yes – I have the right to work here and don't need sponsorship." if eligible
                else "I would require visa sponsorship.")
    return "Yes" if eligible else "No"


EEO_DECLINE = "Prefer not to say"

# yes/no and choice style questions (radio, select, checkbox groups, or text)
CHOICE_RULES: list[tuple[str, Getter]] = [
    # sponsorship first: "...need sponsorship for employment visa status?" is a sponsorship question,
    # not a "what is your visa status" one
    (r"(right|authori[sz]|eligib|permit|legally).*\bsponsor|\bsponsor.*(right|authori[sz]|eligib|permit|legally)", _rtw_combined),
    (r"\b(require|need)s?\b.*\bsponsor|\bsponsorship\b|\bvisa sponsor", lambda p, f: _yn(p.get("eligibility.requires_sponsorship"))),
    (r"\b(legal|immigration|visa|residency|citizenship|work) (work )?status\b|\bwhat best describes your (legal|work|immigration)",
     _work_status),
    (r"\b(right|authori[sz]ed|authori[sz]ation|eligible|legally (able|permitted|entitled)|permission)\b.*\bwork\b|"
     r"\bwork (authori[sz]ation|permit|eligibility)", lambda p, f: _yn(_work_auth(p, f))),
    (r"\b(do|are) you (currently )?(have|on|serving|subject to) (a |any )?notice( period)?\b", lambda p, f: _has_notice(p)),
    (r"\b(over|at least) (the age of )?(16|18|21)\b|\b18 (years|or older)\b", lambda p, f: _yn(p.get("eligibility.over_18", True))),
    (r"\b(driv(ing|er s)? licen[cs]e)\b", lambda p, f: _yn(p.get("eligibility.driving_licence"))),
    (r"\brelocat", lambda p, f: _yn(p.get("work.willing_to_relocate"))),
    (r"\b(remote|hybrid|on ?site|in office|work arrangement|work model)\b", g("work.remote_preference")),
    (r"\bwilling to travel\b|\btravel (required|requirement|up to)\b", lambda p, f: _yn(p.get("work.willing_to_travel"))),
    (r"\bsecurity clearance\b", g("eligibility.security_clearance")),
    (r"\bcriminal|convict", lambda p, f: _yn(p.get("eligibility.criminal_convictions"))),
    # diversity questions → your eeo settings, default "prefer not to say"
    (r"\btrans(gender)?\b", lambda p, f: p.get("eeo.transgender", EEO_DECLINE)),
    (r"\bsexual orientation\b|\bsexuality\b", lambda p, f: p.get("eeo.sexual_orientation", EEO_DECLINE)),
    (r"\bgender\b|\bsex\b", lambda p, f: p.get("eeo.gender", EEO_DECLINE)),
    (r"\b(ethnic|race|racial)", lambda p, f: p.get("eeo.ethnicity", EEO_DECLINE)),
    (r"\bdisab", lambda p, f: p.get("eeo.disability", EEO_DECLINE)),
    (r"\bveteran|\bmilitary|armed forces", lambda p, f: p.get("eeo.veteran", EEO_DECLINE)),
    (r"\breligio|\bbelief\b", lambda p, f: p.get("eeo.religion", EEO_DECLINE)),
    (r"\b(what is your |your )?(current )?age\b(?!.*(birth|eligib|over|at least))|\bhow old\b|\bage (range|group|bracket)\b",
     lambda p, f: p.get("eeo.age_range", EEO_DECLINE)),
    (r"\bcommunit(y|ies)\b|\bneurodiver|\brefugee|\bimmigrant\b|\bcaring responsib|\bsocio ?economic|"
     r"\bfirst generation\b|\bsocial mobility\b|\btype of school\b|\bparental (occupation|education)\b",
     lambda p, f: p.get("eeo.communities", EEO_DECLINE)),
]

CONSENT_RE = re.compile(r"\b(agree|accept|consent|acknowledge|certify|confirm|declare|understand|"
                        r"terms|privacy|policy|gdpr|data protection|true and (complete|accurate))\b")
MARKETING_RE = re.compile(r"\b(marketing|newsletter|job alerts?|future (job |career )?(opportunities|roles|vacancies|positions|openings)|"
                          r"retain (my|your) (data|details|cv|information|application)|other (roles|positions|vacancies)|"
                          r"keep (me|my) (informed|details|data|cv)|talent (pool|community)|promotional|"
                          r"sms|text messages?|whats ?app)\b")


def consent_choice(p: Profile, f: Field) -> Any:
    """Consent asked as options ('I agree' / 'No, I do not agree') → the option matching your consent settings."""
    if not CONSENT_RE.search(norm(f.label + " " + f.raw.get("help", ""))):
        return None
    neg = re.compile(r"\b(not|don t|do not|disagree|decline|no)\b")
    pos_opts = [o for o in f.options if re.search(r"\b(agree|accept|consent|yes|confirm)\b", norm(o["label"]))
                and not neg.search(norm(o["label"]))]
    neg_opts = [o for o in f.options if neg.search(norm(o["label"]))]
    if not pos_opts:
        return None
    want = consent_answer(p, f)
    if want is None:
        want = bool(p.get("consents.accept_privacy", True))
    if want:
        return pos_opts[0]["label"]
    return neg_opts[0]["label"] if neg_opts else None


def consent_answer(p: Profile, f: Field) -> Any:
    hay = norm(f.label + " " + f.raw.get("question", ""))
    if MARKETING_RE.search(hay):
        return bool(p.get("consents.marketing", False))
    if not CONSENT_RE.search(hay):
        return None
    if re.search(r"\b(true|accurate|complete|correct|certify|declare)\b", hay):
        return bool(p.get("consents.certify_information_accurate", True))
    if re.search(r"\b(privacy|gdpr|data|process)", hay):
        return bool(p.get("consents.accept_privacy", True))
    return bool(p.get("consents.accept_terms", True))


FILE_RULES = [
    (r"cover ?letter|motivation(al)? letter|letter of (interest|motivation)", "cover_letter"),
    (r"\bsignature\b", "signature_image"),
    (r"transcript", "transcript"),
    (r"portfolio|work sample", "portfolio"),
    (r"right to work|passport|\bid\b|identification", None),  # never auto-upload IDs
    (r"resume|résumé|\bcv\b|curriculum", "cv"),
]


def classify_upload(f: Field) -> tuple[bool, str | None]:
    """Which document an upload field wants. Uses the field's own label first, then the text of its
    own container from the nearest outwards; within one piece of text the earliest mention wins."""
    texts = [f.haystack] + list(f.raw.get("contexts") or [])
    for text in texts:
        t = norm(text)
        hits = [(m.start(), key) for rx, key in FILE_RULES if (m := re.search(rx, t))]
        if hits:
            return True, min(hits, key=lambda h: h[0])[1]
    return False, None


def rule_answer(f: Field, p: Profile) -> Answer | None:
    hay = norm(f.haystack)
    hay_help = norm(f.haystack + " " + f.raw.get("help", ""))
    ac = (f.raw.get("autocomplete") or "").lower().split()

    if f.kind == "file":
        found, key = classify_upload(f)
        if not found:
            return None
        if key is None:
            return Answer(None, "default", needs_review=True, note="ID/right-to-work document: upload manually")
        doc = p.document(key)
        return Answer(str(doc) if doc else None, "profile", needs_review=doc is None,
                      note="" if doc else f"no {key.replace('_', ' ')} found in {p.documents_dir.name}/")

    if f.kind == "signature":
        return Answer("__signature__", "profile")

    if f.kind == "checkbox":
        v = consent_answer(p, f)
        if v is not None:
            return Answer(v, "profile")

    if f.kind in ("radio", "select", "toggle") and f.options:
        v = consent_choice(p, f)
        if v is not None:
            return Answer(v, "profile")

    if f.kind in ("radio", "toggle", "select", "checkbox_group", "combobox", "checkbox", "text", "textarea") and len(f.label) <= 250:
        for rx, getter in CHOICE_RULES:
            if re.search(rx, hay):
                v = getter(p, f)
                if v not in (None, ""):
                    return Answer(v, "profile")
                break

    if f.kind in ("text", "textarea", "select", "combobox", "radio") and len(f.label) <= 250:
        ea = education_answer(f, p)
        if ea is not None:
            return ea

    if f.kind in ("text", "textarea", "richtext", "select", "combobox") and len(f.label) <= 250:
        short = is_short(f.label)
        for r in TEXT_RULES:
            target = hay if r.short else hay_help
            if (r.tokens and any(t in ac for t in r.tokens)) or (re.search(r.rx, target) and (short or not r.short)):
                v = r.get(p, f)
                if v in (None, ""):
                    if r.no_llm:
                        return Answer(None, "profile", needs_review=True, note=f"add {r.no_llm} to profile.yaml")
                    return None
                if f.input_type == "number":
                    m = re.search(r"\d+(\.\d+)?", str(v).replace(",", ""))
                    v = m.group(0) if m else None
                if f.input_type == "date" and not re.match(r"\d{4}-\d{2}-\d{2}$", str(v)):
                    from .recovery import parse_date        # "4 weeks after offer" → a concrete date
                    d = parse_date(str(v))
                    if d is None:
                        return None
                    v = d.isoformat()
                return Answer(v, "profile") if v not in (None, "") else None
    return None

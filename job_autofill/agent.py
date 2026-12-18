"""High-level agent: fill one page, or walk a whole multi-step application, adapting to the site."""
from __future__ import annotations

import asyncio
import datetime as _dt
import inspect
import json
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable
from urllib.parse import urlparse

from playwright.async_api import BrowserContext, Page, async_playwright

from . import actions
from .fields import Button, Field, PageSnapshot, snapshot
from .llm import AnswerEngine, JobContext, NoLLMEngine, _describe, cv_facts_for_prompt
from .navigator import decide
from .profile import Profile
from .rules import Answer, rule_answer
from .sites import GENERIC, Preset, SiteMemory, detect_preset
from .textmatch import decline_option, match_option, norm

from . import i18n  # noqa: E402  (other languages' button / confirmation words)
NEXT_RE = re.compile(r"^(next|continue|save (and|&) continue|save (and|&) next|proceed|next step|"
                     r"continue to (next|step|review)|review( (and|&) submit| application)?|go to next|"
                     + i18n.NEXT_WORDS + r")\b", re.I)
SUBMIT_RE = re.compile(r"^(submit|send|finish|complete|apply|submit (my )?application|send application|"
                       r"apply now|submit & apply|confirm (and|&) submit|" + i18n.SUBMIT_WORDS + r")\b", re.I)
HARD_SUBMIT_RE = re.compile(r"\b(submit|send (my )?application|finish (and|&) apply|complete application|"
                            + i18n.HARD_SUBMIT_WORDS + r")\b", re.I)
ENTRY_RE = re.compile(r"^(apply( now| for this (job|role|position)| here| online| manually| again)?|start (your )?application|"
                      r"i m interested|i'm interested|easy apply|apply with (cv|resume)|" + i18n.ENTRY_WORDS + r")$", re.I)
SUCCESS_RE = re.compile(r"thank(s| you) for (your )?(applying|application|submitting|your interest)|"
                        r"application (has been |was )?(submitted|received|sent|complete)|"
                        r"we('| ha)ve received your application|successfully (applied|submitted)|" + i18n.CONFIRM_WORDS,
                        re.I)
VERIFY_RE = re.compile(r"security[ _-]?(code|input)|verification code|one[ -]?time (pass)?code|\botp\b|confirmation code|"
                       r"authentication code|enter (the )?code (we|that was) (sent|emailed)", re.I)


def is_verification_field(f: Field) -> bool:
    """Boxes for a code the site emailed/texted you (e.g. Greenhouse's 8-character security code)."""
    if f.kind not in ("text",):
        return False
    hay = " ".join((f.question, f.raw.get("name", ""), f.raw.get("html_id", ""), f.raw.get("help", "")))
    return bool(VERIFY_RE.search(hay)) or (f.raw.get("autocomplete") or "").lower() == "one-time-code"


ERROR_RE = re.compile(r"needs? corrections?|missing (entry|entries|information|required)|\b(is|are) required\b|"
                      r"required fields?\b|please (fix|correct|complete|fill in|review the)|"
                      r"there (was|were) (an |some )?(errors?|problems?)|errors? (in|on) (the|your) (form|application)|"
                      r"could not be submitted|couldn t be submitted|failed to submit", re.I)


def _new_matches(rx: re.Pattern, before: str, after: str) -> list[str]:
    """Matches of rx in `after` whose surrounding text was not already on the page in `before`."""
    out = []
    for m in rx.finditer(after):
        window = after[max(0, m.start() - 60): m.end() + 140].strip()
        if m.group(0).lower() not in before.lower() or window[:80].lower() not in before.lower():
            out.append(window)
    return out


def submit_outcome(before: PageSnapshot | None, after: PageSnapshot, moved: bool) -> tuple[bool, str, list[str]]:
    """Did the submission go through? (ok, message, errors). Never trusts text that was already on the form –
    e.g. a consent paragraph saying 'Thank you for your interest' is not a confirmation."""
    b_text = before.text if before else ""
    old_errors = set(before.errors) if before else set()
    errors = [e for e in after.errors if e not in old_errors]          # only messages that appeared now
    if not errors:
        errors = _new_matches(ERROR_RE, b_text, after.text[:8000])
    if errors:
        return False, "the form shows errors", errors[:10]
    real_fields = [f for f in after.fields if f.kind not in ("checkbox",) and not is_verification_field(f)]
    if _new_matches(SUCCESS_RE, b_text, after.text[:8000]):
        return True, "confirmation page detected", []
    if moved and not real_fields:
        return True, "the form closed after submitting (no confirmation text found – check your email)", []
    return False, "still on the form", []


AVOID_RE = re.compile(r"sign in with|log ?in with|with linkedin|with indeed|with google|with apple|with facebook|"
                      r"\bcancel\b|^back$|withdraw|delete|remove|clear|discard", re.I)


@dataclass
class FieldAction:
    question: str
    kind: str
    value: Any = None
    source: str = ""
    status: str = "filled"  # filled | skipped | prefilled | failed | needs_review
    note: str = ""
    required: bool = False
    strategy: str = ""


@dataclass
class ApplicationResult:
    url: str
    # submitted | submitted_unverified | ready_for_review | not_submitted | needs_human | job_closed |
    # already_submitted | already_applied | stopped | failed
    status: str = "started"
    steps: int = 0
    site: str = ""
    ats: str = ""
    actions: list[FieldAction] = field(default_factory=list)
    navigation: list[str] = field(default_factory=list)
    screenshots: list[str] = field(default_factory=list)
    form_errors: list[str] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list)       # why we believe it was submitted
    recoveries: list[dict] = field(default_factory=list)    # problems fixed / attempted
    human_interventions: int = 0
    state_path: str = ""
    message: str = ""
    report_path: str = ""
    guard: dict = field(default_factory=dict)               # minutes, hand-overs, model calls (loop guard)

    def final_actions(self) -> list[FieldAction]:
        """One entry per question, in its final state (a page re-read after a submit attempt doesn't hide how a
        field was filled; a field you completed in the browser shows as such)."""
        final: dict[str, FieldAction] = {}
        for a in self.actions:
            prev = final.get(a.question)
            if prev is not None and a.status == "prefilled":
                if prev.status == "filled":
                    continue
                if prev.status in ("failed", "needs_review") and a.value not in (None, "", []):
                    a = FieldAction(a.question, a.kind, a.value, "you (in the browser)", "filled",
                                    "", a.required, "manual")
            final[a.question] = a
        return list(final.values())

    @property
    def needs_review(self) -> list[FieldAction]:
        return [a for a in self.final_actions() if a.status in ("needs_review", "failed")]

    def to_dict(self) -> dict:
        d = asdict(self)
        d["actions"] = [asdict(a) for a in self.final_actions()]
        return d


@dataclass
class Site:
    """What the agent knows about the current site."""
    memory: SiteMemory
    preset: Preset = GENERIC


Callback = Callable[..., Any | Awaitable[Any]]


async def _call(cb: Callback | None, *args):
    if cb is None:
        return None
    r = cb(*args)
    return await r if inspect.isawaitable(r) else r


NAV_CLOSED_RE = re.compile(r"\b404\b|\b410\b|(doesn'?t|does not|no longer) exist|page not found|job not found|"
                           r"no longer (available|open|accepting|active)|(job|position|posting|vacancy|role) "
                           r"(is |has been )?(closed|expired|removed|filled)|job_closed|expired posting", re.I)


# =========================================================================== answering
FACT_DATE_RE = re.compile(r"\b(start|end|from|to|finish|complet\w*|graduat\w*|leav\w*|join\w*|award\w*)\b.{0,25}"
                          r"\b(month|year|date)\b|\b(month|year|date)\b.{0,20}\b(start|end|graduat\w*|complet\w*)\b|"
                          r"\bdate of (birth|graduation|completion)\b|\bbirth ?(date|day)\b|\bclass of\b")
AVAILABILITY_RE = re.compile(r"\b(available|availability|can you start|earliest|notice|join us|start work)", re.I)


def is_fact_date(f: Field) -> bool:
    """Is this a historical date the candidate must know (not 'when can you start')?"""
    if f.kind not in ("text", "select", "combobox", "radio") or f.raw.get("type") == "file":
        return False
    label = f.label.lower()
    return bool(FACT_DATE_RE.search(label)) and not AVAILABILITY_RE.search(label)
async def resolve_answers(fields: list[Field], profile: Profile, engine: AnswerEngine, ctx: JobContext,
                          log: Callable[[str], None] = lambda m: None, state=None) -> dict[str, Answer]:
    """Answers for these fields. On a form in another language (profile.runtime['lang'] set by the agent, with a
    Translator in profile.runtime['translator']) the fields are answered in English and mapped back to the
    form's own options – see translate.py."""
    lang = profile.runtime.get("lang") or "en"
    translator = profile.runtime.get("translator")
    if lang == "en" or translator is None or not fields:
        return await _resolve_answers(fields, profile, engine, ctx, log, state)
    shadows = await translator.english_fields(fields, lang)
    answers = await _resolve_answers([shadows[f.id] for f in fields], profile, engine, ctx, log, state)
    for f in fields:
        a = answers.get(f.id)
        sh = shadows[f.id]
        if a is None:
            continue
        if a.value is not None:
            if f.kind in ("text", "textarea", "richtext") and a.source == "llm":
                a.value = await translator.answer_text(a.value, lang)
            elif f.kind not in ("text", "textarea", "richtext", "file", "signature"):
                a.value = await translator.to_original(sh, a.value, lang)
        elif sh.label != f.label:
            # shown to you with the English beside it
            from .textmatch import is_placeholder
            opts = "; ".join(f"{o['orig']} = {o['label']}" for o in sh.options[:12]
                             if o.get("orig") != o["label"] and not is_placeholder(o["orig"]))
            a.note = f"English: {sh.question}" + (f" · options: {opts}" if opts else "")
    return answers


async def _resolve_answers(fields: list[Field], profile: Profile, engine: AnswerEngine, ctx: JobContext,
                           log: Callable[[str], None] = lambda m: None, state=None) -> dict[str, Answer]:
    """Answers given earlier in this application (resume) → profile rules → saved answers → LLM for what's left."""
    answers: dict[str, Answer] = {}
    pending: list[Field] = []
    for f in fields:
        # resume order: what you typed earlier → profile rules (recomputed, so profile edits count) →
        # what the model wrote earlier → saved answers → model
        if state is not None and f.kind != "signature":
            yours = state.answer_for(f.question, f.kind, sources=("you",))
            if yours not in (None, "", []):
                answers[f.id] = Answer(yours, "resumed")
                continue
        a = rule_answer(f, profile)
        if a is None and state is not None and f.kind != "signature":
            cached = state.answer_for(f.question, f.kind, sources=("llm", "custom", "saved", "learned", "chooser"))
            if cached not in (None, "", []):
                answers[f.id] = Answer(cached, "resumed")
                continue
        if a and f.kind in ("select", "radio", "toggle", "checkbox_group") and a.value is not None:
            if not (match_option(a.value, f.options) or
                    (re.search(r"prefer not|decline", str(a.value), re.I) and decline_option(f.options))):
                a = None  # profile value doesn't fit the options → let the LLM map it
        if a is None and f.kind not in ("file", "signature"):
            saved = profile.find_saved_answer(f.question)
            if saved is not None:
                a = Answer(saved[0], saved[1])
        if a is None and is_fact_date(f):
            # a date (education/job start or end, birth…) that isn't in your profile or CV: the model could
            # only guess, so it's asked of you instead
            a = Answer(None, "profile", needs_review=True,
                       note="a date that isn't in your profile or CV – the model would only be guessing")
        if a is None:
            if f.kind == "file":
                a = Answer(None, "default", needs_review=f.required, note="unrecognised upload field")
            else:
                pending.append(f)
                continue
        answers[f.id] = a
    if pending:
        t0 = time.monotonic()
        log(f"  🤖 asking the model {len(pending)} question(s)…")
        try:
            llm = await engine.answer(pending, profile, ctx)
            via = getattr(engine, "last_route", None)
            log(f"  🤖 answered in {time.monotonic() - t0:.0f}s" + (f" ({via})" if via else ""))
        except Exception as e:
            msg = _describe(e)
            log(f"  ⚠ model failed after {time.monotonic() - t0:.0f}s: {msg}")
            llm = {f.id: Answer(None, "llm", needs_review=True, note=f"LLM error: {msg}") for f in pending}
        for f in pending:
            a = llm.get(f.id) or Answer(None, "llm", needs_review=True, note="no answer returned")
            answers[f.id] = a
            if state is not None and a.value in (None, "", []) and "LLM error" not in (a.note or ""):
                state.mark_model_declined(f.question, f.kind)   # asking again with the same facts won't help
            if a.reusable and not a.needs_review and a.value not in (None, "", []):
                profile.learn(f.question, a.value)
    return answers


def make_chooser(engine: AnswerEngine, profile: Profile, ctx: JobContext):
    """Lets the model pick from a custom dropdown's options when nothing matches directly."""
    if isinstance(engine, NoLLMEngine):
        return None
    schema = {"type": "object", "properties": {"choice": {"type": ["string", "null"]}}, "required": ["choice"]}

    async def choose(f: Field, labels: list[str]) -> str | None:
        cv = profile.document_text("cv")[:2500]
        prompt = (f"Candidate profile:\n{profile.for_prompt(lean=True)[:3000]}\n\n{cv_facts_for_prompt(profile)}\n\n"
                  f"CV (start):\n{cv}\n\nJob: {ctx.title}\n\n"
                  f"Question: {f.question}\nOptions: {json.dumps(labels[:60], ensure_ascii=False)}\n"
                  "Return the single best option exactly as written, or null if none is truthful.")
        try:
            data = await engine.complete_json("You choose dropdown options for a job application. "
                                              "Never pick an option that isn't supported by the profile.",
                                              prompt, schema)
            return data.get("choice")
        except Exception:
            return None
    return choose


# =========================================================================== one page
async def fill_current_page(page: Page, profile: Profile, engine: AnswerEngine | None = None, *,
                            ctx: JobContext | None = None, snap: PageSnapshot | None = None,
                            site: Site | None = None, overwrite_prefilled: bool = False,
                            overrides: dict[str, str] | None = None,
                            log: Callable[[str], None] = print, ask: Callback | None = None,
                            state=None) -> list[FieldAction]:
    """Fill every field on the open page. Usable on its own from your code.

    ``site`` (optional) lets it use and update per-site memory; ``overrides`` maps document keys
    to files for this run, e.g. {"cover_letter": "acme.pdf"}. ``ask`` (optional) is called for every
    required question the agent couldn't answer and every field that failed – e.g. ``terminal_ask``.
    """
    engine = engine or NoLLMEngine()
    snap = snap or await snapshot(page)
    site = site or Site(SiteMemory.load(page.url, directory="site_memory"), detect_preset(page.url, snap.markers))
    ctx = ctx or JobContext(url=page.url, title=snap.title, description=snap.text)
    overrides = overrides or {}
    results: list[FieldAction] = []
    index_of: dict[str, int] = {}   # field id → its entry in results (so asked answers can replace it)

    def record(f: Field, action: FieldAction) -> None:
        index_of[f.id] = len(results)
        results.append(action)
        if state is not None and action.status in ("filled", "needs_review") and action.value not in (None, "", []):
            if f.kind == "file":
                state.remember_upload(f.question, str(action.value))
            else:
                state.remember_answer(f.question, f.kind, action.value, action.source)

    # 1) uploads first – many ATSs parse the CV and pre-fill the rest of the form
    files = [f for f in snap.fields if f.kind == "file"]
    if files:
        file_answers = await resolve_answers(files, profile, engine, ctx, log, state=state)
        uploaded = False
        for f in files:
            a = file_answers[f.id]
            key = _doc_key_for(a.value, profile)
            path = (overrides.get(key) if key else None) or a.value
            if f.value and not overwrite_prefilled:
                record(f, FieldAction(f.question, f.kind, f.value, "page", "prefilled", required=f.required))
                continue
            if not path:
                record(f, FieldAction(f.question, f.kind, None, a.source,
                                      "needs_review" if f.required else "skipped", a.note, f.required))
                continue
            try:
                name = await actions.upload_file(f, path)
                uploaded = True
                record(f, FieldAction(f.question, f.kind, name, a.source, required=f.required, strategy="upload"))
                log(f"  ⬆ {f.question[:60]!r} ← {name}")
            except Exception as e:
                record(f, FieldAction(f.question, f.kind, str(path), a.source, "failed", str(e), f.required))
        if uploaded:
            await asyncio.sleep(max(2.0, site.memory.settle))  # give CV parsers time to pre-fill
            snap = await snapshot(page)

    # 2) everything else
    todo = []
    for f in (f for f in snap.fields if f.kind != "file"):
        if is_verification_field(f):
            if f.is_empty():
                results.append(FieldAction(f.question, f.kind, None, "you", "needs_review",
                                           "enter the code the site emailed you", f.required))
            continue
        if not overwrite_prefilled and not f.is_empty() and f.kind not in ("checkbox", "signature") \
                and f.id not in snap.invalid_ids:
            results.append(FieldAction(f.question, f.kind, f.value, "page", "prefilled", required=f.required))
        else:
            todo.append(f)
    answers = await resolve_answers(todo, profile, engine, ctx, log, state=state)
    chooser = make_chooser(engine, profile, ctx)

    for f in todo:
        a = answers[f.id]
        if a.value is None or a.value == "" or a.value == []:
            status = "needs_review" if (f.required or a.needs_review) else "skipped"
            record(f, FieldAction(f.question, f.kind, None, a.source, status, a.note, f.required))
            continue
        preferred = site.memory.strategy_for(f.kind, f.label, site.preset)
        try:
            shown, used = await actions.perform(
                f, a.value, page, preferred=preferred, option_selectors=site.preset.option_selectors,
                chooser=chooser, signature=(profile.document("signature_image"), profile.full_name))
            default = actions.STRATEGIES.get(f.kind, ["default"])[0]
            site.memory.remember_strategy(f.kind, f.label, used, default)
            status = "needs_review" if a.needs_review else "filled"
            record(f, FieldAction(f.question, f.kind, shown, a.source, status, a.note, f.required, used))
            if state is not None and f.kind not in ("signature",):
                from .textmatch import Prefs
                state.remember_answer(f.question, f.kind, shown if isinstance(a.value, Prefs) else a.value, a.source)
            extra = f" via {used}" if used not in (default, "draw") else ""
            log(f"  ✎ {f.question[:60]!r} ← {str(shown)[:60]!r} [{a.source}{extra}]")
        except Exception as e:
            record(f, FieldAction(f.question, f.kind, a.value, a.source, "failed", str(e)[:300], f.required))
            log(f"  ✗ {f.question[:60]!r}: {str(e)[:120]}")

    # 3) ask you about whatever is still missing: required & unanswered, or failed to fill
    if ask is not None:
        for f in files + todo:
            i = index_of.get(f.id)
            if i is None:
                continue
            act = results[i]
            if not (act.status == "failed" or (act.status == "needs_review" and (f.required or act.value is None))):
                continue
            if act.status == "needs_review" and act.value is not None:
                continue   # filled, just flagged – shown in the review list instead
            if state is not None and state.was_skipped(f.question, f.kind):
                continue
            done = await _ask_and_fill(f, act, page, profile, site, chooser, ask, log, state=state)
            if done is not None:
                results[i] = done
                if state is not None:
                    state.remember_answer(f.question, f.kind, done.value, "you")
    return results


async def _ask_and_fill(f: Field, act: FieldAction, page: Page, profile: Profile, site: Site, chooser,
                        ask: Callback, log: Callable[[str], None], state=None) -> FieldAction | None:
    """Ask you for one field (up to twice if what you typed doesn't fit) and type it into the form."""
    from .ask import Question, call_ask
    from .textmatch import is_placeholder
    note = act.note
    if state is not None:
        if state.was_asked(f.question, f.kind):
            return None           # asked already this run: it's in the list handed to you before submitting
        state.mark_asked(f.question, f.kind)
    options = [o["label"] for o in f.options if not is_placeholder(o["label"])]
    if f.kind == "combobox" and not options:
        options = await actions.peek_options(f, page, site.preset.option_selectors)
    for _ in range(2):
        q = Question(text=f.question or f.label or "(unlabelled field)", kind=f.kind, options=options,
                     required=f.required, note=note, multiple=bool(f.raw.get("multiple")),
                     can_save=f.kind != "file")
        try:
            reply = await call_ask(ask, q)
        except Exception as e:          # a broken ask function must not stop the application
            log(f"  ⚠ asking failed: {e}")
            return None
        if reply is None or reply.value in (None, "", []):
            if state is not None:
                state.mark_skipped(f.question, f.kind)    # you skipped it: don't ask again this run
                state.event("human", "you skipped", field=f.question[:80])
            return None
        try:
            if f.kind == "file":
                shown, used = await actions.upload_file(f, reply.value), "upload"
            else:
                shown, used = await actions.perform(
                    f, reply.value, page, preferred=site.memory.strategy_for(f.kind, f.label, site.preset),
                    option_selectors=site.preset.option_selectors, chooser=chooser,
                    signature=(profile.document("signature_image"), profile.full_name))
        except Exception as e:
            note = f"that didn't fit: {str(e)[:120]}"
            log(f"  ✗ {note}")
            if state is not None:
                state.event("human", "your answer couldn't be entered", field=f.question[:80], error=str(e)[:200])
            if f.kind in ("combobox", "select", "radio", "toggle", "checkbox_group") and \
                    match_option(reply.value, [{"label": o} for o in options] if options else [], min_score=0.6):
                # a valid choice the page wouldn't take from us: asking again won't help – you'll pick it in the
                # browser at the pre-submit check
                log("  · it's one of the options, so the page is refusing the selection – I'll ask you to pick it "
                    "in the browser before submitting")
                return None
            continue
        if reply.save and f.kind != "file":
            profile.learn(f.question, reply.value, force=True)
        log(f"  ✎ {f.question[:60]!r} ← {str(shown)[:60]!r} [you]")
        return FieldAction(f.question, f.kind, shown, "you", "filled", "", f.required, used)
    return None


def _doc_key_for(path: Any, profile: Profile) -> str | None:
    if not path:
        return None
    for key, d in profile.all_documents().items():
        if str(d) == str(path):
            return key
    return None


# =========================================================================== buttons
def find_button(snap: PageSnapshot, role: str, site: Site) -> tuple[Button | None, str]:
    """Memory → ATS preset → generic patterns. Returns (button, where the knowledge came from)."""
    usable = [b for b in snap.buttons if not b.disabled and not AVOID_RE.search(b.text)
              and b.text not in site.memory.avoid_buttons]
    usable.sort(key=lambda b: (b.tag == "a" and role != "entry", b.type != "submit"))

    def exact(texts):
        want = [norm(t) for t in texts]
        for b in usable:
            if norm(b.text) in want:
                return b
        return None

    b = exact(site.memory.buttons.get(role, []))
    if b:
        return b, "memory"
    preset_texts = {"entry": site.preset.entry_texts, "next": site.preset.next_texts,
                    "submit": site.preset.submit_texts}[role]
    b = exact(preset_texts)
    if b:
        return b, site.preset.name
    rx = {"entry": ENTRY_RE, "next": NEXT_RE, "submit": SUBMIT_RE}[role]
    for b in usable:
        if rx.search(b.text.strip()):
            return b, "pattern"
    return None, ""


ATS_HOSTS = re.compile(r"greenhouse|lever\.co|ashbyhq|workday|myworkdayjobs|smartrecruiters|workable|bamboohr|"
                       r"teamtailor|icims|taleo|successfactors|recruitee|personio|jobvite|breezy|pinpoint")
BOARD_NAMES = {"linkedin": "LinkedIn", "indeed": "Indeed", "glassdoor": "Glassdoor", "reed": "Reed",
               "totaljobs": "Totaljobs", "cv-library": "CV-Library", "otta": "Otta", "welcometothejungle": "Welcome to the Jungle",
               "arbeitnow": "Arbeitnow", "adzuna": "Adzuna", "monster": "Monster", "wellfound": "Wellfound",
               "cwjobs": "CWJobs", "guardian": "Guardian Jobs", "google": "Google"}


def source_site(url: str) -> str | None:
    """The job board an application started from (for 'How did you hear about us?'), or None for
    the employer's own site / an applicant-tracking system."""
    host = urlparse(url or "").netloc.lower()
    if not host or ATS_HOSTS.search(host) or host in ("localhost", "127.0.0.1"):
        return None
    for key, name in BOARD_NAMES.items():
        if key in host:
            return name
    return None


async def default_confirm(result: ApplicationResult, page: Page) -> bool:
    print("\n" + "=" * 70)
    print(f"Ready to submit: {page.url}")
    written = {a.question: a for a in result.actions if a.source == "llm" and a.status == "filled"}
    if written:
        print("Written by the model – check these read well:")
        for a in written.values():
            text = str(a.value).replace("\n", " ")
            print(f"  ✎ {a.question[:70]}\n      {text[:300]}{'…' if len(text) > 300 else ''}")
    for e in result.form_errors:
        print(f"  ✗ form says: {e[:120]}")
    for a in result.needs_review:
        print(f"  ! {a.status.upper():12} {a.question[:70]}  {a.note[:80]}")
    print("Review the form in the browser window (you can edit anything).")
    from .console import read
    answer = (await read("Submit now? [y = submit · N = don't · skip = skip this job · pause] ")).lower().lstrip(":")
    if answer in ("skip", "pause", "stop"):
        return "skip" if answer == "skip" else "pause"
    return answer in ("y", "yes")


def _raise_control(value) -> None:
    """'skip' / 'pause' (or 'stop') from any channel end this application – skipped, or paused to resume."""
    from .guard import Stopped
    if value in ("skip", "__skipjob"):
        raise Stopped("skipped by you – moving on", "skipped")
    if value in ("pause", "stop", "__pause"):
        raise Stopped("paused by you – progress saved; run the same command again to carry on", "paused")


def _approval_summary(result: ApplicationResult) -> str:
    """Short text for the phone: what the model wrote, what still needs a look."""
    lines = []
    written = {a.question: a for a in result.actions if a.source == "llm" and a.status == "filled"}
    for a in list(written.values())[:4]:
        lines.append(f"✎ {a.question[:50]}: {str(a.value).replace(chr(10), ' ')[:140]}")
    for a in result.needs_review[:6]:
        lines.append(f"! {a.question[:60]} ({a.status})")
    return "\n".join(lines) or "All fields filled from your profile."


async def default_human(reason: str, page: Page) -> str:
    """Terminal hand-over: Enter = done, 'stop' = end this application (progress is saved)."""
    from .console import read
    print(f"\n>>> Your help is needed: {reason}\n    Do it in the browser window, then press Enter here.\n"
          f"    (skip = skip this job and move on · pause = pause it, resume later)")
    answer = (await read()).lower().lstrip(":")
    return {"skip": "skip", "skip-job": "skip", "next": "skip", "pause": "pause", "stop": "pause",
            "quit": "pause", "q": "pause"}.get(answer, "done")


# =========================================================================== the agent
class ApplicationAgent:
    """Opens a job application, fills every step and (optionally) submits it.

    Adapts to each site: detects common applicant-tracking systems, asks the model what to do on
    pages it doesn't understand, verifies every value it enters, and remembers what worked per site
    in ``memory_dir``. Stops before the final submit unless ``auto_submit=True`` or ``confirm_submit``
    approves.
    """

    def __init__(self, profile: Profile | str | Path, engine: AnswerEngine | None = None, *,
                 auto_submit: bool = False, submit_with_gaps: bool = False, headless: bool = False,
                 user_data_dir: str | Path | None = "./.browser-profile", browser_channel: str | None = None,
                 executable_path: str | None = None, slow_mo: int = 50, max_steps: int = 20,
                 overwrite_prefilled: bool = False, runs_dir: str | Path = "runs",
                 memory_dir: str | Path = "site_memory", use_navigator: bool = True,
                 confirm_submit: Callback | None = None, on_human_needed: Callback | None = None,
                 ask: Callback | None = None, ask_in_terminal: bool = True,
                 allow_resubmit: bool = False, max_submit_attempts: int = 3,
                 max_minutes: float = 25, max_handovers: int = 5, max_repeats: int = 4, max_model_calls: int = 60,
                 human_timeout: float = 30 * 60, stop_file: str | Path | None = "runs/STOP",
                 notifier: Any = None, on_event: Callable[[dict], Any] | None = None,
                 log: Callable[[str], None] = print):
        self.profile = profile if isinstance(profile, Profile) else Profile.load(profile)
        self.engine = engine or NoLLMEngine()
        if hasattr(self.engine, "set_profile"):
            self.engine.set_profile(self.profile)    # lets the router keep your contact details out of prompts
        self.auto_submit = auto_submit
        self.submit_with_gaps = submit_with_gaps
        self.headless = headless
        self.user_data_dir = user_data_dir
        self.browser_channel = browser_channel
        self.executable_path = executable_path
        self.slow_mo = slow_mo
        self.max_steps = max_steps
        self.overwrite_prefilled = overwrite_prefilled
        self.runs_dir = Path(runs_dir)
        self.memory_dir = Path(memory_dir)
        self.use_navigator = use_navigator and not isinstance(self.engine, NoLLMEngine)
        self.confirm_submit = confirm_submit or (None if headless else default_confirm)
        self.on_human_needed = on_human_needed or (None if headless else default_human)
        if ask is None and ask_in_terminal and not headless:
            from .ask import terminal_ask
            ask = terminal_ask
        self._ask_terminal = ask
        # asked for answers the agent can't work out (and emailed codes); None = flag them instead.
        # With a notifier, questions also go to your phone – the first answer wins.
        self.ask = self._ask_any if (ask is not None or notifier is not None) else None
        from .state import Ledger
        self.ledger = Ledger(self.runs_dir / "applications.json")   # every submitted job: blocks duplicates
        self.allow_resubmit = allow_resubmit
        self.max_submit_attempts = max_submit_attempts
        self._rec = None
        self.log = log
        from .guard import GuardLimits, count_model_calls
        self.limits = GuardLimits(max_minutes=max_minutes, max_repeats=max_repeats, max_handovers=max_handovers,
                                  max_model_calls=max_model_calls, human_timeout=human_timeout)
        self.stop_file = Path(stop_file) if stop_file else None
        self._guard_ref: list = [None]
        self.guard = None
        count_model_calls(self.engine, self._guard_ref)
        self.notifier = notifier              # phone notifications (notify.py); None = terminal only
        for ch in getattr(notifier, "channels", [notifier]) if notifier is not None else []:
            if hasattr(ch, "on_stop") and ch.on_stop is None:
                ch.on_stop = lambda: self.stop("stopped from your phone")
            if hasattr(ch, "status") and ch.status is None:
                ch.status = self._status_line
        self.on_event = on_event              # every state event as a dict, for your own code / UI
        self._last_sig = ""
        self._pw = None
        self._ctx: BrowserContext | None = None

    def _status_line(self) -> str:
        g = self.guard.summary() if self.guard is not None else {}
        return (f"working on {getattr(self, '_cur_url', '') or 'nothing'}" +
                (f" – {g.get('minutes', 0)} min, {g.get('handovers', 0)} hand-overs, {g.get('model_calls', 0)} model calls"
                 if g else ""))

    async def _ask_any(self, q):
        """Terminal and phone at once; the first answer wins; the loop guard's reply timeout applies."""
        from .ask import call_ask
        chans = []
        if self._ask_terminal is not None:
            chans.append(asyncio.ensure_future(call_ask(self._ask_terminal, q)))
        if self.notifier is not None:
            chans.append(asyncio.ensure_future(self.notifier.ask(q, getattr(self, "_cur_url", ""))))
        phone = chans[-1] if self.notifier is not None else None

        async def race():
            pending = set(chans)
            try:
                while pending:
                    done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
                    for t in done:
                        if t.exception() is not None:
                            if isinstance(t.exception(), EOFError):
                                continue                  # no terminal: wait for the phone
                            raise t.exception()
                        _raise_control(getattr(t.result(), "value", None))
                        if t is phone and len(chans) > 1:
                            print(f"   (answered from your phone: {str(getattr(t.result(), 'value', ''))[:80]})")
                        return t.result()
                return None
            finally:
                for t in chans:
                    if not t.done():
                        t.cancel()
        if self.guard is not None:
            return await self.guard.wait_for_human(race(), "your answer")
        return await race()

    @property
    def can_hand_over(self) -> bool:
        """Is there anyone to hand things to – a terminal / your own callback, or a phone channel?"""
        return self.on_human_needed is not None or self.notifier is not None

    def stop(self, reason: str = "stopped at your request") -> None:
        """Ask a running application to stop at the next safe point (state is saved; run again to resume)."""
        if self.guard is not None:
            self.guard.request_stop(reason)

    # ------------------------------------------------------------ browser lifecycle
    async def __aenter__(self):
        await self.start()
        return self

    async def __aexit__(self, *exc):
        await self.close()

    async def start(self) -> BrowserContext:
        if self._ctx:
            return self._ctx
        self._pw = await async_playwright().start()
        opts: dict[str, Any] = dict(headless=self.headless, slow_mo=self.slow_mo)
        if self.browser_channel:
            opts["channel"] = self.browser_channel
        if self.executable_path:
            opts["executable_path"] = self.executable_path
        viewport = {"width": 1366, "height": 900}
        try:
            if self.user_data_dir:  # persistent: keeps you logged in to job sites between runs
                self._ctx = await self._pw.chromium.launch_persistent_context(str(self.user_data_dir),
                                                                             viewport=viewport, **opts)
            else:
                browser = await self._pw.chromium.launch(**opts)
                self._ctx = await browser.new_context(viewport=viewport)
        except Exception as e:
            await self._pw.stop()
            self._pw = None
            msg = str(e)
            if re.search(r"executable doesn'?t exist|playwright install", msg, re.I):
                raise RuntimeError("the browser wasn't found: run `playwright install chromium` "
                                   "(or use --chrome to use your installed Google Chrome)" +
                                   (f"; executable_path {self.executable_path} doesn't exist"
                                    if self.executable_path else "")) from None
            if re.search(r"ProcessSingleton|already in use|user data dir|SingletonLock|lock", msg, re.I):
                raise RuntimeError(f"the browser profile folder {self.user_data_dir} is in use – another "
                                   f"job_autofill (or a Chrome window using it) is still open. Close it, or pass "
                                   f"--browser-profile with a different folder") from None
            raise
        return self._ctx

    async def close(self):
        if self._ctx:
            await self._ctx.close()
        if self._pw:
            await self._pw.stop()
        self._ctx = self._pw = None
        if hasattr(self.engine, "aclose"):
            try:
                await self.engine.aclose()
            except Exception:
                pass

    # ------------------------------------------------------------ main entry point
    async def apply(self, url: str | None = None, *, page: Page | None = None, cv: str | None = None,
                    cover_letter: str | None = None, job_description: str | None = None,
                    company: str = "") -> ApplicationResult:
        """Fill, check, correct, submit and verify one application. Resumes unfinished state for the same job.
        Pass ``page`` to drive a page you already control."""
        from .diagnose import FIELD_KINDS, Problem, diagnose
        from .recovery import Recovery
        from .state import ApplicationState

        own_page = page is None
        self._http_status = 0
        self._cur_url = url or ""
        if own_page:
            page = await (await self.start()).new_page()
        assert page is not None
        start_url = url or page.url
        result = ApplicationResult(url=start_url)

        # ---- never submit the same job twice
        prior = self.ledger.lookup(start_url)
        if prior and not self.allow_resubmit:
            result.status = "already_submitted"
            result.message = (f"this job is recorded as '{prior['status']}' on {prior['when'][:16]} – not applying again "
                              f"(use --force / allow_resubmit=True to override)")
            self.log(f"⏭ {result.message}")
            return result

        state = ApplicationState.open(start_url, self.runs_dir / "state")
        result.state_path = str(state.path)
        from .guard import LoopGuard, Stopped
        guard = LoopGuard(self.limits, stop_file=self.stop_file)
        self.guard = guard
        self._guard_ref[0] = guard
        if self.on_event is not None:
            state.listeners.append(self.on_event)
        if state.resumed:
            self.log(f"↻ resuming this application: {len(state.answers)} answers and {len(state.uploads)} uploads "
                     f"from last time will be reused")
            state.event("resume", "resuming a previous attempt", answers=len(state.answers), last_good=state.last_good_action)

        if not getattr(self, "_docs_shown", False):
            self.log("Documents:\n" + self.profile.describe_documents())
            self._docs_shown = True
        if hasattr(self.engine, "warmup") and not getattr(self, "_warming", None):
            self._warming = asyncio.create_task(self.engine.warmup())  # load the model while the page opens
        if url:
            await self._goto(page, url, state)

        memory = SiteMemory.load(page.url, self.memory_dir)
        memory.visits += 1
        site = Site(memory)
        result.site = memory.domain
        state.site = memory.domain
        run_dir = self.runs_dir / f"{_dt.datetime.now():%Y%m%d-%H%M%S}-{memory.domain}"
        run_dir.mkdir(parents=True, exist_ok=True)
        overrides = {k: v for k, v in (("cv", cv), ("cover_letter", cover_letter)) if v}
        history: list[str] = result.navigation
        retries, last_sig, entry_clicks, nav_calls = 0, None, 0, 0
        app_url_checked = False
        self.profile.runtime["source_site"] = source_site(start_url)
        ctx = JobContext(url=page.url, company=company, description=job_description or "")
        rec = Recovery(self, page, site, state, result, ctx)
        self._rec = rec

        try:
            if getattr(self, "_http_status", 0) in (404, 410):
                p = Problem("job_closed", "website", f"the job link returns HTTP {self._http_status} (page gone)",
                            f"HTTP {self._http_status}")
                await rec.handle([p], await snapshot(page))
                if result.status == "started":
                    result.status, result.message = "job_closed", p.detail
                raise Stopped(result.message, result.status)
            for step in range(self.max_steps):
                result.steps = step + 1
                state.step = step + 1
                guard.check()
                try:
                    snap, waited = await self._wait_stable(page, memory.settle)
                    self._last_sig = snap.signature
                    self._cur_url = page.url
                    rec.page = page
                    if snap.fields:
                        memory.note_settle(waited)
                    if site.preset is GENERIC:
                        site.preset = detect_preset(page.url, snap.markers)
                        if site.preset is not GENERIC:
                            memory.ats = site.preset.name
                            state.ats = site.preset.name
                            self.log(f"· recognised {site.preset.name}")
                    result.ats = site.preset.name
                    real_fields = [f for f in snap.fields if f.kind != "checkbox" and not is_verification_field(f)]

                    # ---- a confirmation that arrived late (after a code, a redirect, an async submit)
                    if state.submit_clicks and not real_fields and not snap.errors:
                        from .verify import CONFIRM_RE
                        if CONFIRM_RE.search(snap.text[:5000]):
                            await self._finish(result, state, page, run_dir, "confirmed", ["confirmation message on the page"])
                            break

                    # ---- emailed security code (you type it, the agent enters it)
                    codes = [f for f in snap.fields if is_verification_field(f)]
                    if codes and all(f.is_empty() for f in codes):
                        email = self.profile.get("personal.email") or "your email"
                        state.event("detect", "verification code requested", email=email)
                        entered = await self._enter_code(page, snap, codes, email, site, result)
                        if entered:
                            state.event("correct", f"security code entered ({entered})")
                            continue
                        if not await self._human(f"The site has sent a security / verification code (usually to {email}). "
                                                 f"Type it into the code box(es) and click Submit, then press Enter here",
                                                 page, result):
                            result.message = "waiting for the security code the site emailed you"
                            break
                        state.human_interventions += 1
                        continue

                    # ---- page-level problems: overlays, CAPTCHA, login, session, server/network, duplicates…
                    problems = diagnose(snap, phase="load")
                    if problems:
                        self.log("  🔎 " + "; ".join(p.detail for p in problems))
                        outcome = await rec.handle(problems, snap)
                        page = rec.page
                        if outcome == "stop":
                            break
                        if outcome == "unresolved" and state.attempt("page-stuck") > 6:
                            result.status, result.message = "needs_human", "; ".join(p.detail for p in problems)
                            break
                        continue

                    fillable = [f for f in snap.fields if f.kind != "checkbox" or len(snap.fields) > 2]
                    entry, src = find_button(snap, "entry", site) if entry_clicks < 3 else (None, "")
                    if entry and (not fillable or (entry.tag == "a" and len(fillable) < 3)):
                        self.log(f"→ opening application: {entry.text!r} [{src}]")
                        guard.note_action(snap.signature, "entry " + entry.text)
                        page, moved = await self._click_and_check(page, entry, snap)
                        entry_clicks += 1
                        history.append(f"clicked {entry.text!r} to open the form ({'page changed' if moved else 'no change'})")
                        if moved:
                            memory.remember_button("entry", entry.text)
                        continue
                    if not fillable:
                        if state.answers and state.url and not state.submit_clicks and page.url != state.url:
                            # we were part-way through the form and the browser ended up elsewhere
                            p = Problem("unexpected_page", "website", "the browser left the application form", page.url)
                            if await rec.handle([p], snap) == "stop":
                                break
                            page = rec.page
                            continue
                        page, outcome = await self._navigate(page, snap, site, result, history, nav_calls, state, run_dir,
                                                             goal="open the application form for this job")
                        nav_calls += 1
                        if outcome == "stop":
                            break
                        continue

                    # ---- duplicate check against the form's own address (job boards redirect to the ATS)
                    if not app_url_checked:
                        app_url_checked = True
                        prior = self.ledger.lookup(page.url)
                        if prior and not self.allow_resubmit:
                            result.status = "already_submitted"
                            result.message = f"this job was already {prior['status']} on {prior['when'][:16]}"
                            self.log(f"⏭ {result.message}")
                            break

                    state.url = page.url
                    state.stage = "filling"
                    same_step = snap.signature == last_sig
                    retries = retries + 1 if same_step else 0
                    last_sig = snap.signature
                    if retries > 3:
                        # the same step keeps coming back: hand it to you once; if it's still stuck after that, stop
                        result.status = "needs_human"
                        result.message = "this step keeps failing" + (": " + "; ".join(snap.errors[:5]) if snap.errors else
                                                                       " (the Next/Submit button doesn't take me further)")
                        state.event("detect", "stuck on the same step", step=step + 1, errors=snap.errors[:5])
                        if state.attempt(f"stuck|{snap.signature}") > 1 or not self.can_hand_over:
                            break
                        state.human_interventions += 1
                        await self._human(result.message + ". Please get it past this step in the browser, then press Enter",
                                          page, result)
                        result.status = "started"
                        retries = 0
                        continue

                    self.profile.runtime["page_text"] = snap.text[:4000]
                    self._set_language(snap.lang, state)
                    self.log(f"\n[step {step + 1}] {snap.title[:60]} — {len(snap.fields)} fields ({site.preset.name})")
                    ctx = JobContext(url=page.url, title=snap.title, company=company,
                                     description=job_description or snap.text, errors=snap.errors if same_step else None)
                    rec.ctx = ctx
                    acts = await fill_current_page(page, self.profile, self.engine, ctx=ctx, snap=snap, site=site,
                                                   overwrite_prefilled=self.overwrite_prefilled, overrides=overrides,
                                                   log=self.log, ask=self.ask, state=state)
                    result.actions += acts
                    state.save()
                    guard.check()
                    await self._shot(page, run_dir / f"step{step + 1}.png", result)

                    # ---- conditional questions: answering can reveal new fields; fill them as part of the step
                    seen = {f.id for f in snap.fields}
                    for _round in range(3):
                        snap_new = await snapshot(page)
                        new = [f for f in snap_new.fields if f.id not in seen and f.is_empty()]
                        if not new:
                            break
                        seen |= {f.id for f in snap_new.fields}
                        self.log("  ↳ new question(s) appeared: " + "; ".join(f.question[:50] for f in new))
                        state.event("detect", "new_field", fields=[f.question[:60] for f in new])
                        snap_new.fields = new
                        result.actions += await fill_current_page(
                            page, self.profile, self.engine, ctx=ctx, snap=snap_new, site=site,
                            overwrite_prefilled=self.overwrite_prefilled, overrides=overrides, log=self.log,
                            ask=self.ask, state=state)

                    # ---- checkpoint: verify the step before moving on; fix what's wrong
                    stop = False
                    for _round in range(3):
                        snap2 = await snapshot(page)
                        found = [p for p in diagnose(snap2, phase="check")
                                 if not (p.kind in FIELD_KINDS and p.field is not None and not p.field.required
                                         and p.kind != "field_invalid")]
                        open_now = [p for p in found if p.signature not in state.given_up]
                        if not open_now:
                            state.event("verify", "step looks complete" if not found else "only known gaps left",
                                        step=step + 1, gaps=[p.signature for p in found])
                            break
                        found = open_now
                        self.log("  🔎 before continuing: " + "; ".join(
                            f"{p.detail}" + (f" ({p.field.question[:40]!r})" if p.field else "") for p in found[:5]))
                        if await rec.handle(found, snap2) == "stop":
                            stop = True
                            break
                        page = rec.page
                    if stop:
                        break

                    snap = await snapshot(page)
                    nxt, nsrc = find_button(snap, "next", site)
                    sub, ssrc = find_button(snap, "submit", site)
                    if nxt and not (sub and HARD_SUBMIT_RE.search(sub.text)):
                        self.log(f"→ {nxt.text!r} [{nsrc}]")
                        guard.note_action(snap.signature, "next " + nxt.text)
                        page, moved = await self._click_and_check(page, nxt, snap)
                        if not moved:
                            page, moved = await self._unstick(page, nxt, snap, rec, state)
                        history.append(f"clicked {nxt.text!r} ({'moved on' if moved else 'stayed on same step'})")
                        if moved:
                            memory.remember_button("next", nxt.text)
                            state.last_good_action = f"moved past step {step + 1} with {nxt.text!r}"
                        continue
                    if sub:
                        outcome, page = await self._do_submit(page, sub, ssrc, snap, state, result, run_dir, rec)
                        if outcome in ("done", "stop"):
                            break
                        continue
                    page, outcome = await self._navigate(page, snap, site, result, history, nav_calls, state, run_dir,
                                                         goal="move to the next step of the application, "
                                                              "or submit it if this is the final step")
                    nav_calls += 1
                    if outcome == "stop":
                        break
                except Exception as e:
                    # one bad step must not lose the whole application: record, recover the page, carry on
                    if self._browser_gone(page):
                        raise Stopped("the browser window was closed – progress saved; run again to carry on")
                    n = state.attempt("exception")
                    state.event("detect", "unexpected error", error=_describe(e), attempt=n)
                    self.log(f"  ⚠ unexpected error ({_describe(e)[:120]}) – recovering")
                    if n > 4:
                        raise
                    if page.is_closed():
                        page = await (await self.start()).new_page()
                        rec.page = page
                        await self._goto(page, state.url or start_url, state)
                    await asyncio.sleep(1.5)
            else:
                result.status, result.message = "needs_human", "too many steps"
        except Stopped as e:
            if result.status in ("started", "not_confirmed") or e.status in ("stopped", "paused", "skipped"):
                result.status = e.status
            result.message = e.reason
            state.event("info", "stopped by the loop guard", reason=e.reason, guard=guard.summary())
            self.log(f"⏹ {e.reason}")
            if not self._browser_gone(page):
                await self._shot(page, run_dir / "stopped.png", result)
        except asyncio.CancelledError:
            result.status, result.message = "stopped", "interrupted (Ctrl+C) – progress saved; run again to carry on"
            state.event("info", "interrupted")
            raise
        except Exception as e:
            if self._browser_gone(page):
                result.status, result.message = "stopped", "the browser window was closed – progress saved"
            else:
                result.status, result.message = "failed", _describe(e)
                await self._shot(page, run_dir / "error.png", result)
            state.event("info", "gave up", error=_describe(e))
        finally:
            if state.submit_clicks and result.status == "started":
                result.status = "not_confirmed"
                result.message = "submit was clicked but no confirmation was detected – check the site"
            if result.status not in ("submitted", "submitted_unverified", "already_applied", "already_submitted"):
                state.stage = "skipped" if result.status == "skipped" else "paused"
            result.human_interventions = state.human_interventions
            result.recoveries = state.recoveries
            result.guard = guard.summary()
            self._guard_ref[0] = None
            state.save()
            memory.save()
            result.report_path = str(run_dir / "report.json")
            Path(result.report_path).write_text(json.dumps(result.to_dict(), indent=2, default=str), encoding="utf-8")
            if own_page and self.headless and not self._browser_gone(page):
                await page.close()
        self.log(f"\nResult: {result.status} {result.message}  (report: {result.report_path})")
        if self.notifier is not None and result.status not in ("started",):
            shot = None
            try:
                if result.screenshots and result.status in ("submitted", "submitted_unverified", "needs_human", "stopped"):
                    shot = Path(result.screenshots[-1]).read_bytes()
            except Exception:
                shot = None
            try:
                await asyncio.wait_for(self.notifier.result(result.status, result.message, start_url, shot), 20)
            except Exception:
                pass
        return result

    # ------------------------------------------------------------ submitting and verifying
    async def _do_submit(self, page: Page, sub: Button, src: str, snap: PageSnapshot, state, result, run_dir, rec):
        """Approve once, submit, verify with evidence; on rejection diagnose & fix so the loop can resubmit.
        Returns (outcome, page): 'done' | 'stop' | 'retry'."""
        from .diagnose import Problem, diagnose
        if (state.submit_clicks and state.version == state.submitted_at_version
                and state.submission.get("last_reject") == "validation"):
            gaps = [g.split("|", 1)[-1] for g in state.given_up if g.split("|")[0] in
                    ("required_empty", "selection_missing", "field_invalid", "upload_missing", "page_errors")]
            result.status = "needs_human"
            result.message = ("the form was rejected and nothing has changed since, so I won't submit again"
                              + (". Still missing: " + "; ".join(x[:60] for x in gaps if x) if gaps else ""))
            state.event("info", result.message)
            if self.on_human_needed is not None:
                state.human_interventions += 1
                await self._human(result.message + ". Fix it in the browser and submit it yourself, then press Enter here",
                                  page, result)
                await asyncio.sleep(1.5)
                after = await snapshot(page)
                from .verify import verify_submission
                v = verify_submission(snap, after, url_before=page.url, moved=after.signature != snap.signature)
                if v.status == "confirmed":
                    await self._finish(result, state, page, run_dir, "confirmed", v.evidence, v.reference)
                    return "done", page
            return "stop", page
        if state.submit_clicks >= self.max_submit_attempts:
            result.status = "needs_human"
            result.message = f"submitted {state.submit_clicks} times without success – stopping to avoid duplicates"
            state.event("info", result.message)
            return "stop", page
        if self.guard is not None:
            self.guard.check()                     # a stop requested meanwhile wins over submitting
        checked = await self._presubmit_check(page, state, result)
        if checked is None:
            return "stop", page
        snap = checked
        if not state.submission.get("approved"):
            if not await self._approve(result, page):
                return "stop", page
            state.submission["approved"] = True
        else:
            self.log("→ re-submitting after the fixes above (you already approved this application)")
        state.stage = "submitting"
        state.submit_clicks += 1
        state.submitted_at_version = state.version
        state.save()
        state.event("submit", f"clicking {sub.text!r}", attempt=state.submit_clicks)
        self.log(f"→ SUBMIT {sub.text!r} [{src}]")
        url_before = page.url
        page, moved = await self._click_and_check(page, sub, snap, extra=1.5)
        rec.page = page
        verdict = await self._await_verdict(page, snap, url_before, moved)
        state.event("verify", f"submission {verdict.status}", evidence=verdict.evidence, errors=verdict.errors)
        if verdict.status != "confirmed":
            # what kind of failure? the site's own page tells us: duplicate / server / network / session …
            from .diagnose import page_health, SERVER_RE, NETWORK_RE
            after = await snapshot(page)
            health = [p for p in page_health(after) if p.kind in ("duplicate", "server_error", "network", "session_expired")]
            transient_msg = [e for e in verdict.errors if SERVER_RE.search(e) or NETWORK_RE.search(e)
                             or re.search(r"try again|temporar", e, re.I)]
            if health or transient_msg:
                kinds = {p.kind for p in health}
                state.submission["last_reject"] = "duplicate" if "duplicate" in kinds else "transient"
                self.log("  ⚠ the submission didn't go through: " + "; ".join([p.detail for p in health] + transient_msg[:1]))
                if not health:
                    health = [Problem("server_error", "website", "the site reported a temporary failure", transient_msg[0])]
                outcome = await rec.handle(health, after)
                return ("stop" if outcome == "stop" else "retry"), rec.page
        if verdict.status == "confirmed":
            self.site_memory_submit(sub)
            await self._finish(result, state, page, run_dir, "confirmed", verdict.evidence, verdict.reference)
            return "done", page
        after = await snapshot(page)
        if verdict.status == "unverified":
            if any(is_verification_field(f) for f in after.fields):
                self.log("  ✉ the site accepted the form and now asks for an emailed security code")
                return "retry", page
            await self._finish(result, state, page, run_dir, "unverified", verdict.evidence)
            return "done", page
        # rejected → diagnose, fix, and let the loop check & resubmit
        state.submission["last_reject"] = "validation"
        result.form_errors = verdict.errors
        self.log("  ✗ the form didn't accept it" + (": " + " | ".join(e[:120] for e in verdict.errors[:4]) if verdict.errors else ""))
        problems = diagnose(after, phase="after", before=snap)
        if not problems:
            problems = [Problem("page_errors", "logic", "the submission was rejected", e) for e in verdict.errors[:3]] or \
                       [Problem("page_errors", "interaction", "Submit had no visible effect", "nothing changed after clicking Submit")]
        outcome = await rec.handle(problems, after)
        return ("stop" if outcome == "stop" else "retry"), rec.page

    def _set_language(self, lang: str, state=None) -> None:
        """Form in another language → answer it in English behind the scenes (translate.py)."""
        cfg = self.profile.data.get("translate") or {}
        enabled = cfg.get("enabled", "auto")
        if enabled is False or str(enabled).lower() in ("false", "off", "no") or lang == "en" or not self.engine:
            self.profile.runtime.pop("lang", None)
            return
        if self.profile.runtime.get("lang") != lang:
            from .i18n import NAMES
            from .translate import Translator
            self.log(f"  🌐 this form is in {NAMES.get(lang, lang)} – I'll read it in English and fill it in "
                     f"{NAMES.get(lang, lang)}")
            if state is not None:
                state.event("detect", f"form language: {lang}")
            if not isinstance(self.profile.runtime.get("translator"), Translator):
                self.profile.runtime["translator"] = Translator(
                    self.engine, Path(self.memory_dir) / "translations.json",
                    answer_language=str(cfg.get("answer_language", "english")).lower(), log=self.log)
        self.profile.runtime["lang"] = lang

    def site_memory_submit(self, sub: Button) -> None:
        pass  # kept for subclasses; site memory is updated in _finish

    async def _await_verdict(self, page: Page, before: PageSnapshot, url_before: str, moved: bool):
        """Sites often confirm asynchronously: keep looking for evidence for a few seconds."""
        from .verify import verify_submission
        verdict = None
        from .diagnose import page_health
        for i in range(8):
            after = await snapshot(page)
            verdict = verify_submission(before, after, url_before=url_before, moved=moved or page.url != url_before)
            if any(p.kind in ("duplicate", "server_error", "network", "session_expired") for p in page_health(after)):
                return verdict
            if verdict.status == "confirmed" or (verdict.status == "rejected" and verdict.errors and
                                                 not verdict.errors[0].startswith("the same form")):
                return verdict
            await asyncio.sleep(1.5)
        return verdict

    async def _finish(self, result, state, page, run_dir, verdict: str, evidence: list, reference: str = "") -> None:
        status = "submitted" if verdict == "confirmed" else "submitted_unverified"
        result.status = status
        result.evidence = evidence
        result.message = ("confirmed: " + "; ".join(evidence)) if verdict == "confirmed" else \
                         ("NOT confirmed – " + "; ".join(evidence) + ". Check your email before applying again.")
        state.submission.update({"status": status, "evidence": evidence, "reference": reference,
                                 "when": _dt.datetime.now().isoformat(timespec="seconds")})
        state.stage = "done"
        self.ledger.record([state.start_url, state.url or page.url], status, evidence=evidence, reference=reference,
                           title=(await page.title())[:120] if not page.is_closed() else "")
        state.event("submit", status, evidence=evidence, reference=reference)
        await self._shot(page, run_dir / "confirmation.png", result)

    async def _unstick(self, page: Page, btn: Button, before: PageSnapshot, rec, state):
        """Next didn't move: first find out why (errors, required fields), fix that; else click harder."""
        from .diagnose import diagnose
        after = await snapshot(page)
        problems = diagnose(after, phase="after", before=before)
        if problems:
            self.log("  🔎 Next didn't move: " + "; ".join(p.detail for p in problems[:4]))
            await rec.handle(problems, after)
            return rec.page, False          # the loop re-checks the step and clicks again
        state.event("detect", "button did not respond", button=btn.text)
        loc = btn.locator()
        for how in ("wait-enabled", "js-click", "enter"):
            try:
                if how == "wait-enabled":
                    for _ in range(6):
                        if await loc.is_enabled():
                            break
                        await asyncio.sleep(0.5)
                    await loc.scroll_into_view_if_needed(timeout=2000)
                    await loc.click(timeout=3000, force=True)
                elif how == "js-click":
                    await loc.evaluate("el => el.click()")
                else:
                    await loc.focus()
                    await page.keyboard.press("Enter")
                await asyncio.sleep(1.5)
                now = await snapshot(page)
                if page.url != before.url or now.signature != before.signature:
                    state.event("correct", f"button responded after {how}", button=btn.text)
                    return page, True
            except Exception:
                continue
        state.event("verify", "button still unresponsive", button=btn.text)
        return page, False

    async def _goto(self, page: Page, url: str, state) -> None:
        """Open a page, retrying network failures with back-off."""
        for attempt in range(3):
            try:
                resp = await page.goto(url, wait_until="domcontentloaded", timeout=45000)
                self._http_status = resp.status if resp is not None else 0
                return
            except Exception as e:
                state.event("detect", "page failed to load", error=_describe(e), attempt=attempt + 1)
                self.log(f"  ⚠ couldn't open the page ({_describe(e)[:80]}) – retrying")
                await asyncio.sleep(3 * (attempt + 1))
        await page.goto(url, wait_until="domcontentloaded", timeout=60000)

    # ------------------------------------------------------------ navigation by the model
    async def _navigate(self, page: Page, snap: PageSnapshot, site: Site, result: ApplicationResult,
                        history: list[str], nav_calls: int, state=None, run_dir=None, *, goal: str) -> tuple[Page, str]:
        """Returns (page, outcome) where outcome is 'continue' | 'submitted' | 'stop'."""
        if not self.use_navigator or nav_calls >= 8:
            reason = "I can't tell what to click next on this page"
            if not await self._human(reason, page, result):
                return page, "stop"
            return page, "continue"
        shot = await page.screenshot(type="png") if self.engine.supports_images else None
        try:
            d = await decide(self.engine, snap, page.url, goal=goal, history=history, screenshot=shot)
        except Exception as e:
            history.append(f"navigator error: {_describe(e)}")
            self.log(f"⚠ navigator failed: {_describe(e)}")
            return page, ("continue" if await self._human(f"navigator failed ({_describe(e)})", page, result) else "stop")
        target_text = d.target.text if d.target else ""
        self.log(f"🧭 {d.page_type}: {d.action} {target_text!r} — {d.reason[:100]}")
        if self.guard is not None and d.action in ("click", "scroll", "wait"):
            self.guard.note_action(snap.signature, f"navigator {d.action} {target_text}")

        if d.action == "click" and d.target is not None and HARD_SUBMIT_RE.search(target_text):
            d.action = "submit"  # never let a plain 'click' bypass submit approval
        if d.action == "click" and d.target is not None:
            page, moved = await self._click_and_check(page, d.target, snap)
            history.append(f"navigator clicked {target_text!r} ({'page changed' if moved else 'nothing changed'})")
            if moved and d.role in ("entry", "next"):
                site.memory.remember_button(d.role, target_text)
            elif not moved:
                site.memory.add_note(f"clicking {target_text!r} did nothing")
            return page, "continue"
        if d.action == "submit" and d.target is not None:
            history.append(f"navigator chose to submit via {target_text!r}")
            outcome, page = await self._do_submit(page, d.target, "navigator", snap, state, result, run_dir, self._rec)
            if outcome == "done" and result.status == "submitted":
                site.memory.remember_button("submit", target_text)
                site.memory.submits += 1
            return page, ("stop" if outcome in ("done", "stop") else "continue")
        if d.action == "wait":
            history.append("waited for the page")
            await asyncio.sleep(3)
            return page, "continue"
        if d.action == "scroll":
            history.append("scrolled down")
            await page.mouse.wheel(0, 1600)
            await asyncio.sleep(0.8)
            return page, "continue"
        if d.action == "done" and state is not None and state.submit_clicks:
            from .verify import CONFIRM_RE
            if CONFIRM_RE.search(snap.text[:6000]) and not snap.errors:
                await self._finish(result, state, page, run_dir, "confirmed", ["confirmation message on the page"])
                return page, "stop"
        reason = d.reason or "the agent is unsure what to do here"
        if NAV_CLOSED_RE.search(reason) or NAV_CLOSED_RE.search(d.page_type or ""):
            # the model can see the job is gone – that's an answer, not something for you to fix
            from .diagnose import Problem
            p = Problem("job_closed", "website", "the job is no longer open", reason[:200])
            if self._rec is not None:
                await self._rec.handle([p], snap)
            if result.status == "started":
                result.status, result.message = "job_closed", reason[:200]
            return page, "stop"
        history.append(f"asked for help: {reason}")
        return page, ("continue" if await self._human(reason, page, result) else "stop")

    # ------------------------------------------------------------ helpers
    async def _wait_stable(self, page: Page, base: float, max_wait: float = 15) -> tuple[PageSnapshot, float]:
        """Wait until the form stops changing (handles slow SPAs); returns (snapshot, seconds waited)."""
        t0 = time.monotonic()
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=15000)
            await page.wait_for_load_state("networkidle", timeout=min(6000, int(base * 4000) + 1000))
        except Exception:
            pass
        await asyncio.sleep(base * 0.5)
        prev = None
        while True:
            snap = await snapshot(page)
            elapsed = time.monotonic() - t0
            if prev is not None and snap.signature == prev.signature and (snap.fields or elapsed > base + 3):
                return snap, elapsed
            if elapsed > max_wait:
                return snap, elapsed
            prev = snap
            await asyncio.sleep(0.6)

    async def _click_and_check(self, page: Page, btn: Button, before: PageSnapshot,
                               extra: float = 0.0) -> tuple[Page, bool]:
        """Click, follow a new tab if one opens, and report whether anything changed."""
        ctx = page.context
        n_pages, url = len(ctx.pages), page.url
        loc = btn.locator()
        try:
            await loc.scroll_into_view_if_needed(timeout=3000)
            await loc.click(timeout=5000)
        except Exception:
            await loc.click(force=True, timeout=5000)
        await asyncio.sleep(1.0 + extra)
        if len(ctx.pages) > n_pages:
            page = ctx.pages[-1]
            await page.bring_to_front()
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=10000)
        except Exception:
            pass
        after = await snapshot(page)
        moved = (page.url != url or after.signature != before.signature
                 or len(after.text) and after.text[:300] != before.text[:300])
        return page, bool(moved)

    async def _enter_code(self, page: Page, snap: PageSnapshot, codes: list[Field], email: str,
                          site: Site, result: ApplicationResult) -> str:
        """Ask you for the emailed code (terminal by default), type it into the box(es) and submit.
        Returns 'submitted', 'entered' or '' (not entered here → falls back to doing it in the browser)."""
        from .ask import Question, call_ask
        if self.ask is None:
            return ""
        for attempt in range(3):
            note = "" if attempt == 0 else "the site didn't accept that code – check the email and try again"
            try:
                reply = await call_ask(self.ask, Question(
                    text=f"The site emailed a security code to {email}. What is it?", kind="code",
                    required=True, note=note, can_save=False))
            except Exception as e:
                self.log(f"  ⚠ asking for the code failed: {e}")
                return ""
            if reply is None:
                return ""
            code = str(reply.value).strip().replace(" ", "")
            boxes = codes   # already in page order
            if len(boxes) > 1:
                for f, ch in zip(boxes, code):     # one character per box (Greenhouse uses 8 boxes)
                    await f.locator().fill(ch)
            else:
                await boxes[0].locator().fill(code)
            self.log(f"  ✎ security code entered ({len(code)} characters)")
            sub, _ = find_button(await snapshot(page), "submit", site)
            if sub is None:
                return "entered"
            page_after, _ = await self._click_and_check(page, sub, snap, extra=2.0)
            after = await snapshot(page_after)
            if submit_outcome(snap, after, True)[0]:
                self.log(f"→ submitted with the code [{sub.text!r}]")
                return "submitted"
            codes = [f for f in after.fields if is_verification_field(f)]
            if not codes:
                return "submitted"
        return ""

    async def _approve(self, result: ApplicationResult, page: Page) -> bool:
        latest = {a.question: a for a in result.actions}
        gaps = [a for a in latest.values() if a.required and a.status in ("needs_review", "failed")]
        if self.auto_submit:
            if gaps and not self.submit_with_gaps:
                result.status = "ready_for_review"
                result.message = f"{len(gaps)} required field(s) need you: " + "; ".join(a.question[:50] for a in gaps)
                return False
            return True
        if self.confirm_submit is None and self.notifier is None:
            result.status, result.message = "ready_for_review", "filled; waiting for your review (not submitted)"
            return False
        ok = await self._approve_any(result, page)
        if not ok:
            result.status, result.message = "not_submitted", "you chose not to submit"
        return bool(ok)

    async def _presubmit_check(self, page: Page, state, result: ApplicationResult) -> PageSnapshot | None:
        """Never click Submit with a required item known to be empty: hand the whole list to you once, re-check,
        and only submit when it's complete (or you say so). Returns the fresh snapshot, or None to stop."""
        from .diagnose import diagnose

        def gaps_of(s: PageSnapshot) -> list[str]:
            out: list[str] = []
            for p in diagnose(s, phase="check"):
                if p.kind in ("required_empty", "selection_missing", "upload_missing") and p.field is not None:
                    q = (p.field.question or p.field.label or "").strip()
                    if q and q not in out:
                        out.append(q)
            return out

        fresh = await snapshot(page)
        gaps = gaps_of(fresh)
        if not gaps:
            return fresh
        state.event("check", "required items still empty before submitting", items=gaps)
        handed = set(state.submission.get("handed_over", []))
        new_gaps = [g for g in gaps if g[:80] not in handed]     # already given to you in the browser: not again
        listing = "\n".join(f"      • {g[:100]}" for g in new_gaps)
        handovers = state.submission.get("gap_handovers", 0)
        can_hand_over = self.on_human_needed is not None or self.notifier is not None
        if not new_gaps and can_hand_over:
            handovers = 99                         # everything left was already handed over: just ask / stop
        if not can_hand_over or handovers >= 2:
            if handovers == 99 and self.ask is not None:
                return await self._submit_anyway(fresh, gaps, state, result)
            result.status = "needs_human"
            result.message = "not submitted – required items still empty: " + "; ".join(g[:60] for g in gaps)
            self.log("⚠ " + result.message)
            return None
        state.submission["gap_handovers"] = handovers + 1
        state.human_interventions += 1
        self.log("⚠ not submitting yet – required items are still empty")
        await self._human("before submitting, these required items are still empty:\n" + listing +
                          "\n    Please complete them in the browser window (upload / pick / type)", page, result)
        await asyncio.sleep(1.0)
        fresh = await snapshot(page)
        self._credit_manual(fresh, state, result)
        gaps = gaps_of(fresh)
        if not gaps:
            state.version += 1                     # you changed the form: a resubmit is allowed
            return fresh
        return await self._submit_anyway(fresh, gaps, state, result)

    async def _submit_anyway(self, fresh: PageSnapshot, gaps: list[str], state, result: ApplicationResult):
        """Some required items still look empty to me: your call (default: don't submit)."""
        from .ask import Question, call_ask
        reply = None
        if self.ask is not None:
            try:
                reply = await call_ask(self.ask, Question(
                    text="These still look empty to me: " + "; ".join(g[:60] for g in gaps) +
                         ". Submit anyway? (the site will probably reject it)", kind="confirm", can_save=False))
            except Exception:
                reply = None
        if reply is not None and reply.value is True:
            state.version += 1
            return fresh
        result.status = "needs_human"
        result.message = "not submitted – still empty: " + "; ".join(g[:60] for g in gaps)
        return None

    def _credit_manual(self, snap: PageSnapshot, state, result: ApplicationResult) -> None:
        """Fields that were open and are now filled: you did them in the browser – record that (report + resume)."""
        by_q = {f.question: f for f in snap.fields}
        for a in result.final_actions():
            if a.status not in ("needs_review", "failed"):
                continue
            f = by_q.get(a.question)
            if f is None or f.is_empty():
                continue
            if f.kind == "file":
                shown = f.raw.get("shown_file") or f.value or "uploaded"
            else:
                shown = f.value
            result.actions.append(FieldAction(a.question, a.kind, shown, "you (in the browser)", "filled", "",
                                              a.required, "manual"))
            if f.kind != "file" and shown not in (None, "", []):
                state.remember_answer(a.question, a.kind, shown, "you")
            state.event("human", "you completed it in the browser", field=a.question[:80])

    async def _approve_any(self, result: ApplicationResult, page: Page) -> bool:
        """Terminal 'Submit now? [y/N]' and the phone's Submit button – first answer wins (with the reply timeout)."""
        waits = []
        if self.confirm_submit is not None:
            waits.append(asyncio.ensure_future(_call(self.confirm_submit, result, page)))
        if self.notifier is not None:
            try:
                shot = await page.screenshot(type="png", full_page=True)
            except Exception:
                shot = None
            waits.append(asyncio.ensure_future(self.notifier.approve(_approval_summary(result), page.url, shot)))

        async def race():
            pending = set(waits)
            try:
                while pending:
                    done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
                    for t in done:
                        if t.exception() is not None:
                            if isinstance(t.exception(), EOFError):
                                continue
                            raise t.exception()
                        _raise_control(t.result())
                        return bool(t.result())
                return False
            finally:
                for t in waits:
                    if not t.done():
                        t.cancel()
        if self.guard is not None:
            return await self.guard.wait_for_human(race(), "your approval to submit")
        return await race()

    async def _human(self, reason: str, page: Page, result: ApplicationResult) -> bool:
        """Hand something to you. The loop guard refuses repeats (raises Stopped) and applies the reply timeout."""
        if self.on_human_needed is None and self.notifier is None:
            result.status, result.message = "needs_human", reason
            return False
        if self.guard is not None:
            self.guard.allow_handover(reason, self._last_sig)
        shot = None
        if self.notifier is not None:
            try:
                shot = await page.screenshot(type="png")
            except Exception:
                shot = None
        waiter = self._wait_human_reply(reason, page, shot)
        if self.guard is not None:
            await self.guard.wait_for_human(waiter, "you to finish in the browser")
        else:
            await waiter
        return True

    async def _wait_human_reply(self, reason: str, page: Page, shot: bytes | None) -> None:
        """Terminal Enter and/or the phone's 'Done' button – whichever comes first."""
        waits = []
        if self.on_human_needed is not None:
            waits.append(asyncio.ensure_future(_call(self.on_human_needed, reason, page)))
        if self.notifier is not None:
            waits.append(asyncio.ensure_future(self.notifier.human_needed(reason, page.url, shot)))
        from .guard import Stopped
        try:
            pending = set(waits)
            while pending:
                done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
                for t in done:
                    if t.exception() is not None:
                        if isinstance(t.exception(), EOFError):
                            continue          # no terminal (run from other code): wait for the phone instead
                        raise t.exception()
                    _raise_control(t.result())
                    return
            raise Stopped("help needed but there's no terminal or phone to ask: " + reason[:150], "needs_human")
        finally:
            for t in waits:
                if not t.done():
                    t.cancel()

    @staticmethod
    def _browser_gone(page: Page | None) -> bool:
        try:
            return page is None or page.is_closed() and not page.context.pages
        except Exception:
            return True

    async def _shot(self, page: Page, path: Path, result: ApplicationResult) -> None:
        try:
            await page.screenshot(path=str(path), full_page=True)
            result.screenshots.append(str(path))
        except Exception:
            pass


# =========================================================================== sync helper
def apply_to_job(url: str, profile: str | Path | Profile, *, engine: AnswerEngine | None = None,
                 **kwargs) -> ApplicationResult:
    """One-liner for synchronous code: ``apply_to_job(url, "profile.yaml", engine=OllamaEngine())``."""
    apply_keys = {"cv", "cover_letter", "job_description", "company"}
    apply_kw = {k: kwargs.pop(k) for k in list(kwargs) if k in apply_keys}

    async def _run():
        async with ApplicationAgent(profile, engine, **kwargs) as agent:
            return await agent.apply(url, **apply_kw)
    return asyncio.run(_run())

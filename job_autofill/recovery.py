"""Recovery engine: Detect → Diagnose → Plan → Correct → Verify → Resume.

For each problem from diagnose.py it tries an ordered list of corrective strategies built from the tools the
agent already has (actions.perform, rules/LLM answers, the navigator, ask/human). After each attempt it
re-reads the page and checks that this specific problem is gone. Budgets stop endless loops:
  * at most MAX_PER_PROBLEM attempts on the same problem,
  * at most MAX_TOTAL recovery actions per application.
Everything is written to the application's event log and state, so progress is never lost.
"""
from __future__ import annotations

import asyncio
import datetime as _dt
import re
from typing import TYPE_CHECKING, Any

from . import actions
from .diagnose import FIELD_KINDS, Problem, diagnose
from .fields import Field, PageSnapshot, snapshot
from .llm import NoLLMEngine, _describe
from .rules import rule_answer
from .state import Stopwatch
from .textmatch import norm, to_text

if TYPE_CHECKING:  # pragma: no cover
    from .agent import ApplicationAgent

MAX_PER_PROBLEM = 3
MAX_TOTAL = 40


# =========================================================================== value reformatting
def _digits(s: str) -> str:
    return re.sub(r"\D", "", s or "")


def format_candidates(value: Any, f: Field, message: str, profile) -> list[str]:
    """Plausible re-formattings of a value the site rejected, best first. Deterministic – no guessing of facts."""
    v = to_text(value).strip()
    if not v:
        return []
    hint = " ".join([message or "", f.raw.get("placeholder", ""), f.raw.get("help", ""), f.question]).lower()
    itype = f.input_type
    cands: list[str] = []
    q = norm(f.question + " " + f.raw.get("name", ""))

    if itype == "email" or "email" in q:
        cands += [v.strip().lower().replace(" ", "")]
    elif itype == "tel" or re.search(r"\b(phone|mobile|telephone|contact number)\b", q):
        d = _digits(v)
        cc = _digits(profile.get("personal.phone_country_code") or "")
        if not cc:
            cc = {"united kingdom": "44", "uk": "44", "ireland": "353", "united states": "1", "usa": "1",
                  "canada": "1", "germany": "49", "france": "33", "netherlands": "31", "spain": "34",
                  "nigeria": "234", "india": "91"}.get(norm(profile.get("personal.address.country") or ""), "")
        national = d[len(cc):] if cc and d.startswith(cc) and not v.strip().startswith("0") else d.lstrip("0") if d.startswith("0") else d
        intl = f"+{cc}{national.lstrip('0')}" if cc else ""
        local = ("0" + national.lstrip("0")) if cc in ("44", "353", "49", "33", "31", "234", "91") else national
        wants_intl = re.search(r"international|country code|\+\d|e\.?164|include.{0,10}code", hint)
        wants_digits = re.search(r"digits only|numbers only|no spaces|without spaces|only numbers", hint)
        order = ([intl, f"+{cc} {national.lstrip('0')}" if cc else "", local] if wants_intl else
                 [local, local.replace(" ", ""), intl])
        if wants_digits:
            order = [_digits(x) for x in order]
        # placeholder pattern like 1-415-555-1234 or (555) 123-4567
        ph = f.raw.get("placeholder", "")
        if re.search(r"\d", ph):
            if re.match(r"^\+", ph.strip()) and intl:
                order.insert(0, intl)
        cands += order + [d]
    elif re.search(r"post ?code|zip|postal", q):
        s = v.upper().replace(" ", "")
        cands += [s[:-3] + " " + s[-3:] if len(s) > 4 and re.match(r"^[A-Z]", s) else s, s]
    elif itype == "date" or re.search(r"\bdate\b|dd|mm|yyyy|\bdob\b", hint):
        cands += date_candidates(v, hint, itype)
    elif itype == "number" or f.raw.get("inputmode") in ("numeric", "decimal") or re.search(r"numbers? only|numeric|digits", hint):
        n = re.sub(r"[^\d.]", "", v.replace(",", ""))
        k = re.match(r"^(\d+(?:\.\d+)?)\s*k\b", v.lower().replace("£", "").replace("$", "").replace("€", ""))
        if k:
            n = str(int(float(k.group(1)) * 1000))
        cands += [n, n.split(".")[0]]
    elif itype == "url" or re.search(r"\b(url|website|linkedin|github|portfolio|link)\b", q):
        u = v.strip()
        cands += [u if u.startswith("http") else "https://" + u.lstrip("/"), u.replace("http://", "https://")]
    else:
        cands += [v.strip(), re.sub(r"\s+", " ", v)]

    # length limits mentioned by the site / attributes
    maxlen = f.raw.get("maxlength") or _num(re.search(r"(max(imum)?|no more than|up to|at most) (of )?(\d+) (characters|chars)", hint), 3)
    if maxlen:
        cands = [c[: int(maxlen)] for c in cands]
    minlen = f.raw.get("minlength")
    if minlen:
        cands = [c for c in cands if len(c) >= int(minlen)] or cands
    pattern = f.raw.get("pattern")
    if pattern:
        try:
            rx = re.compile(f"^(?:{pattern})$")
            cands = sorted(cands, key=lambda c: not rx.match(c))
        except re.error:
            pass
    seen, out = set(), []
    for c in cands:
        if c and c not in seen and c != v:
            seen.add(c)
            out.append(c)
    return out


def _num(m, group):
    return int(m.group(group)) if m else None


MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def parse_date(v: str) -> _dt.date | None:
    v = v.strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%m/%d/%Y", "%Y/%m/%d", "%d %B %Y", "%d %b %Y", "%B %d, %Y", "%b %d, %Y"):
        try:
            return _dt.datetime.strptime(v, fmt).date()
        except ValueError:
            continue
    m = re.search(r"(\d+)\s*(day|week|month)s?", v.lower())
    if m:   # "4 weeks after offer" → a concrete date
        n, unit = int(m.group(1)), m.group(2)
        days = n * {"day": 1, "week": 7, "month": 30}[unit]
        return _dt.date.today() + _dt.timedelta(days=days)
    if re.search(r"immediate|asap|now", v.lower()):
        return _dt.date.today() + _dt.timedelta(days=7)
    return None


def date_candidates(v: str, hint: str, itype: str) -> list[str]:
    d = parse_date(v)
    if not d:
        return []
    if itype == "date":
        return [d.isoformat()]
    fmts = []
    if re.search(r"dd[/.-]mm[/.-]yyyy", hint):
        fmts.append(d.strftime("%d/%m/%Y").replace("/", re.search(r"dd([/.-])", hint).group(1)))
    if re.search(r"mm[/.-]dd[/.-]yyyy", hint):
        fmts.append(d.strftime("%m/%d/%Y").replace("/", re.search(r"mm([/.-])", hint).group(1)))
    if re.search(r"yyyy[/.-]mm[/.-]dd", hint):
        fmts.append(d.isoformat())
    if re.search(r"mm[/.-]yyyy", hint) and not fmts:
        fmts.append(d.strftime("%m/%Y"))
    fmts += [d.strftime("%d/%m/%Y"), d.isoformat(), d.strftime("%m/%d/%Y"), d.strftime("%d %B %Y")]
    return fmts


# =========================================================================== the engine
class Recovery:
    """Holds the per-application context; ``handle`` resolves a list of problems."""

    def __init__(self, agent: "ApplicationAgent", page, site, state, result, ctx):
        self.agent = agent
        self.page = page
        self.site = site
        self.state = state
        self.result = result
        self.ctx = ctx                      # JobContext for model calls
        self.total = 0
        self.log = agent.log

    # ------------------------------------------------------------------ entry point
    async def handle(self, problems: list[Problem], snap: PageSnapshot) -> str:
        """Try to resolve every problem. Returns 'resolved' | 'partial' | 'unresolved' | 'stop'."""
        if not problems:
            return "resolved"
        fixed = 0
        for p in problems:
            self.state.problems.append(p.describe())
            self.state.event("detect", p.kind, **p.describe())
            outcome = await self.resolve(p, snap)
            if outcome == "stop":
                self.state.save()
                return "stop"
            if outcome == "fixed":
                fixed += 1
                snap = await snapshot(self.page)        # later fixes work on the current page
        self.state.save()
        return "resolved" if fixed == len(problems) else ("partial" if fixed else "unresolved")

    def unresolved(self, problems: list[Problem]) -> list[Problem]:
        return [p for p in problems if p.signature in self.state.given_up]

    async def resolve(self, p: Problem, snap: PageSnapshot) -> str:
        """One problem: 'fixed' | 'failed' | 'stop'."""
        if p.signature in self.state.given_up:
            return "failed"                         # already handed to you / out of budget: don't nag
        n = self.state.attempt(p.signature)
        if n > MAX_PER_PROBLEM or self.total >= MAX_TOTAL:
            self.state.event("diagnose", "retry budget used up", problem=p.signature, attempts=n - 1)
            return await self._last_resort(p, snap, budget_exhausted=True)
        self.state.event("diagnose", p.detail, cause=p.cause, problem=p.signature, attempt=n)
        strategies = self.plan(p)
        self.state.event("plan", "strategies", problem=p.kind, steps=[s.__name__.lstrip("_") for s in strategies])
        for strat in strategies:
            self.total += 1
            sw = Stopwatch()
            name = strat.__name__.lstrip("_")
            try:
                out = await strat(p, snap)
            except Exception as e:
                out = "failed"
                self.state.event("correct", f"{name} raised {_describe(e)}", problem=p.kind)
            if out == "stop":
                self.state.record_recovery(p.kind, name, True, sw.seconds)
                return "stop"
            ok = out == "fixed" or (out == "done" and await self._verify_gone(p))
            self.state.record_recovery(p.kind, name, ok, sw.seconds)
            self.state.event("verify", "fixed" if ok else "still there", problem=p.kind, strategy=name,
                             seconds=round(sw.seconds, 2))
            if ok:
                self.state.version += 1
                self.log(f"  ✓ fixed: {p.detail}" + (f" – {p.field.question[:50]!r}" if p.field else "") + f" ({name})")
                self.state.event("resume", "continuing where it stopped", last_good=self.state.last_good_action)
                return "fixed"
            snap = await snapshot(self.page)
        return await self._last_resort(p, snap)

    def plan(self, p: Problem):
        """Ordered corrective strategies for each kind of problem."""
        k = p.kind
        if k == "overlay":
            return [self._dismiss_overlay, self._escape, self._remove_overlay]
        if k in ("captcha", "login"):
            return [self._human]
        if k == "verification_code":
            return [self._verification_code]
        if k in ("duplicate", "job_closed"):
            return [self._stop]
        if k == "session_expired":
            return [self._reload, self._reopen_application]
        if k in ("server_error", "network"):
            return [self._wait_and_reload, self._wait_and_reload, self._reopen_application]
        if k == "unexpected_page":
            return [self._go_back, self._reopen_application]
        if k == "field_invalid":
            plan = [self._reformat, self._refill_slowly, self._model_correct, self._ask_user]
        elif k in ("required_empty", "selection_missing"):
            plan = [self._answer_again, self._other_fill_method, self._model_correct, self._ask_user]
        elif k == "upload_missing":
            plan = [self._reupload, self._upload_via_chooser, self._ask_user]
        else:
            plan = None
        if plan is not None:
            f = p.field
            if f is not None and self.state.was_skipped(f.question, f.kind):
                # you chose to skip this field: no model calls, no asking again – it stays in the review list
                plan = [s for s in plan if s not in (self._model_correct, self._ask_user)]
            return plan
        if k == "page_errors":
            return [self._model_fix]
        return [self._model_fix]

    async def _last_resort(self, p: Problem, snap: PageSnapshot, budget_exhausted: bool = False) -> str:
        """Hand the problem to you – once. After that it's marked as given up and never retried or re-asked."""
        if p.signature not in self.state.given_up:
            self.state.given_up.append(p.signature)
        if p.kind in FIELD_KINDS and not p.field.required and p.kind != "field_invalid":
            return "failed"                   # optional field: leave it
        if p.kind in ("overlay",):
            return "failed"
        why = f"I couldn't fix this myself: {p.detail}" + (f" – {p.field.question[:80]!r}" if p.field else "") + \
              (f" (the site says: {p.message[:150]})" if p.message else "")
        if p.kind in FIELD_KINDS and self.agent.ask is not None:
            return "failed"                   # you were already asked as part of the strategies
        if not self.agent.can_hand_over:
            self.state.event("human", "needed but nobody to ask", problem=p.kind)
            return "failed"
        self.log(f"  ✋ {why}")
        self.state.human_interventions += 1
        self.state.event("human", why, problem=p.kind)
        if p.field is not None:
            self.state.submission.setdefault("handed_over", []).append(p.field.question[:80])
        await self.agent._human(why + ". Please sort it out in the browser, then press Enter here", self.page, self.result)
        self.state.event("resume", "after your help", problem=p.kind)
        if await self._verify_gone(p):
            self.state.version += 1
            return "fixed"
        return "failed"

    # ------------------------------------------------------------------ verification
    async def _verify_gone(self, p: Problem) -> bool:
        await asyncio.sleep(0.4)
        snap = await snapshot(self.page)
        now = diagnose(snap, phase="check" if p.kind in FIELD_KINDS else "load")
        if p.kind in FIELD_KINDS and p.field is not None:
            return not any(q.field is not None and _same(q.field, p.field) and q.kind in FIELD_KINDS for q in now)
        if p.kind == "overlay":
            return not any(q.kind == "overlay" and q.overlay and q.overlay.get("text", "")[:60] == p.overlay.get("text", "")[:60]
                           for q in now)
        return not any(q.kind == p.kind for q in now)

    # ------------------------------------------------------------------ website problems
    async def _dismiss_overlay(self, p: Problem, snap) -> str:
        ov = p.overlay or {}
        want_reject = not self.agent.profile.get("consents.marketing", False)
        prefer = ([r"reject( all)?|decline|necessary only|only (necessary|essential|required)|essential only|refuse|deny"]
                  if ov.get("kind") == "cookie" and want_reject else [])
        prefer += [r"accept( all)?|agree|allow( all)?|ok\b|got it|i understand|continue"] if ov.get("kind") == "cookie" else []
        prefer += [r"^(close|×|✕|x)$|close|dismiss|no,? thanks|not now|maybe later|skip|continue( to application)?|got it|^ok$"]
        buttons = ov.get("buttons") or []
        for rx in prefer:
            for b in buttons:
                if re.search(rx, b["text"], re.I) and not re.search(r"withdraw|delete|cancel application|sign ?up|subscribe", b["text"], re.I):
                    loc = ov["frame"].locator(f'[data-af-id="{b["id"]}"]')
                    await loc.click(timeout=3000)
                    self.state.event("correct", f"clicked {b['text']!r} on the {ov.get('kind')} overlay")
                    return "done"
        # icon-only close buttons
        loc = ov["frame"].locator(f'[data-af-id="{ov["id"]}"]').locator(
            "[aria-label*=close i], [title*=close i], button[class*=close i], [class*=close i][role=button]").first
        if await loc.count():
            await loc.click(timeout=3000)
            self.state.event("correct", "clicked the overlay's close icon")
            return "done"
        return "failed"

    async def _escape(self, p: Problem, snap) -> str:
        await self.page.keyboard.press("Escape")
        return "done"

    async def _remove_overlay(self, p: Problem, snap) -> str:
        ov = p.overlay or {}
        if ov.get("has_form"):
            return "failed"
        await ov["frame"].evaluate("""id => { const o = document.querySelector(`[data-af-id="${id}"]`); if (o) o.remove();
            document.documentElement.style.overflow = ''; document.body.style.overflow = '';
            document.querySelectorAll('[class*=backdrop i], [class*=overlay i]').forEach(b => {
              const s = getComputedStyle(b); if (s.position === 'fixed' && !b.querySelector('input,select,textarea')) b.remove(); }); }""",
                                   ov["id"])
        self.state.event("correct", "removed the overlay from the page (it had no close button)")
        return "done"

    async def _human(self, p: Problem, snap) -> str:
        self.state.human_interventions += 1
        what = {"captcha": "complete the CAPTCHA / 'are you human' check",
                "login": "sign in or create the account"}.get(p.kind, p.detail)
        self.state.event("human", what, problem=p.kind)
        if not self.agent.can_hand_over:
            self.result.status, self.result.message = "needs_human", what
            return "stop"
        await self.agent._human(f"Please {what} in the browser, then press Enter here (I'll carry on from this point)",
                                self.page, self.result)
        self.state.event("resume", "after your help", problem=p.kind)
        return "done"

    async def _verification_code(self, p: Problem, snap) -> str:
        return "done"   # handled by the agent's _enter_code flow

    async def _stop(self, p: Problem, snap) -> str:
        status = {"duplicate": "already_applied", "job_closed": "job_closed"}[p.kind]
        self.result.status = status
        self.result.message = p.detail + (f" – the site says: “{p.message[:200]}”" if p.message else "")
        self.state.submission.setdefault("status", status)
        self.state.event("info", f"stopping: {p.detail}", message=p.message)
        if p.kind == "duplicate":
            self.agent.ledger.record([self.state.start_url, self.page.url], "already_applied", note=p.message[:200])
        return "stop"

    async def _reload(self, p: Problem, snap) -> str:
        await self.page.reload(wait_until="domcontentloaded")
        await asyncio.sleep(1.5)
        self.state.event("correct", "reloaded the page")
        return "done"

    async def _wait_and_reload(self, p: Problem, snap) -> str:
        n = self.state.attempts.get(p.signature, 1)
        wait = min(20, 2 * (2 ** (n - 1)))
        self.log(f"  … {p.detail} – waiting {wait}s and reloading")
        await asyncio.sleep(wait)
        try:
            await self.page.reload(wait_until="domcontentloaded", timeout=30000)
        except Exception as e:
            self.state.event("correct", f"reload failed: {_describe(e)}")
            return "failed"
        await asyncio.sleep(1.5)
        return "done"

    async def _reopen_application(self, p: Problem, snap) -> str:
        target = self.state.url or self.state.start_url
        await self.page.goto(target, wait_until="domcontentloaded", timeout=45000)
        await asyncio.sleep(1.5)
        self.state.event("correct", f"re-opened the application at {target}; answers will be restored from saved state")
        return "done"

    async def _go_back(self, p: Problem, snap) -> str:
        await self.page.go_back(wait_until="domcontentloaded")
        await asyncio.sleep(1.0)
        now = await snapshot(self.page)
        return "fixed" if [f for f in now.fields if f.kind != "checkbox"] else "failed"

    # ------------------------------------------------------------------ field problems
    async def _fill(self, f: Field, value: Any, preferred: str | None = None) -> str:
        shown, used = await actions.perform(
            f, value, self.page, preferred=preferred, option_selectors=self.site.preset.option_selectors,
            chooser=None, signature=(self.agent.profile.document("signature_image"), self.agent.profile.full_name))
        return shown

    def _current(self, p: Problem) -> Any:
        f = p.field
        return self.state.answer_for(f.question, f.kind) or (f.value if f.value not in (None, "", []) else None)

    async def _reformat(self, p: Problem, snap) -> str:
        f = p.field
        value = self._current(p)
        cands = format_candidates(value, f, p.message, self.agent.profile)
        self.state.event("plan", "reformat candidates", field=f.question[:60], candidates=cands[:6])
        for c in cands[:6]:
            f2 = await self._fresh(f)
            if f2 is None:
                return "failed"
            try:
                await self._fill(f2, c)
            except Exception:
                continue
            if await self._verify_gone(Problem(p.kind, p.cause, p.detail, field=f2)):
                self.state.remember_answer(f.question, f.kind, c, "corrected")
                self.state.event("correct", "reformatted value", field=f.question[:60], value=c)
                return "fixed"
        return "failed"

    async def _refill_slowly(self, p: Problem, snap) -> str:
        f = await self._fresh(p.field)
        value = self._current(p)
        if f is None or value is None:
            return "failed"
        await self._fill(f, value, preferred="type")
        return "done"

    async def _answer_again(self, p: Problem, snap) -> str:
        """Required but empty: the value may never have stuck, or the field appeared after an earlier answer."""
        from .agent import resolve_answers
        f = await self._fresh(p.field)
        if f is None:
            return "failed"
        cached = self.state.answer_for(f.question, f.kind)
        if cached is not None:
            value = cached
        elif self.state.model_had_no_answer(f.question, f.kind) and \
                rule_answer(f, self.agent.profile) is None and \
                self.agent.profile.find_saved_answer(f.question) is None:
            return "failed"          # nothing new to go on: the model already said it doesn't know
        else:
            answers = await resolve_answers([f], self.agent.profile, self.agent.engine, self.ctx, self.log, state=self.state)
            a = answers.get(f.id)
            value = a.value if a else None
        if value in (None, "", []):
            return "failed"
        await self._fill(f, value)
        self.state.remember_answer(f.question, f.kind, value, "recovered")
        return "done"

    async def _other_fill_method(self, p: Problem, snap) -> str:
        f = await self._fresh(p.field)
        value = self._current(p)
        if f is None or value is None:
            return "failed"
        ladder = actions.STRATEGIES.get(f.kind, [])
        for alt in ladder[1:]:
            try:
                await self._fill(f, value, preferred=alt)
            except Exception:
                continue
            if await self._verify_gone(Problem(p.kind, p.cause, p.detail, field=f)):
                self.site.memory.remember_strategy(f.kind, f.label, alt, ladder[0])
                return "fixed"
        return "failed"

    async def _model_correct(self, p: Problem, snap) -> str:
        """Ask the model for a corrected value, given the site's error message (never inventing facts)."""
        eng = self.agent.engine
        if isinstance(eng, NoLLMEngine):
            return "failed"
        f = await self._fresh(p.field)
        if f is None:
            return "failed"
        if self.state.model_had_no_answer(f.question, f.kind) and (
                p.kind != "field_invalid" or GENERIC_REQUIRED_RE.search(p.message or p.detail or "")):
            # the model already had no answer, and "X is required" tells it nothing new – save the wait
            self.state.event("plan", "skipped model: it had no answer and the message adds nothing", field=f.question[:60])
            return "failed"
        schema = {"type": "object", "properties": {"value": {"type": ["string", "null"]}, "reason": {"type": "string"}},
                  "required": ["value", "reason"]}
        prompt = "\n".join([
            f"Question: {f.question}", f"Field type: {f.kind} / {f.input_type}",
            f"Placeholder: {f.raw.get('placeholder', '')}", f"Pattern: {f.raw.get('pattern', '')}",
            f"Options: {[o['label'] for o in f.options][:40]}" if f.options else "",
            f"Current value: {self._current(p)!r}", f"The website says: {p.message or p.detail}",
            "Candidate profile:\n" + _profile_text(self.agent.profile)])
        data = await eng.complete_json(
            "You fix a value that a job application form rejected. Return a corrected value that satisfies the "
            "site's message, using only facts from the profile. Change the FORMAT, never the facts. If the fact "
            "needed isn't in the profile, return null.", prompt, schema)
        value = (data or {}).get("value")
        self.state.event("plan", "model suggestion", field=f.question[:60], value=value, reason=(data or {}).get("reason"))
        if value in (None, ""):
            return "failed"
        await self._fill(f, value)
        if await self._verify_gone(Problem(p.kind, p.cause, p.detail, field=await self._fresh(f) or f)):
            self.state.remember_answer(f.question, f.kind, value, "model-corrected")
            return "fixed"
        return "failed"

    async def _ask_user(self, p: Problem, snap) -> str:
        if self.agent.ask is None:
            return "failed"
        from .agent import FieldAction, _ask_and_fill
        f = await self._fresh(p.field)
        if f is None or self.state.was_asked(f.question, f.kind):
            return "failed"       # one question per field per run; what's left goes into the pre-submit list
        self.state.human_interventions += 1
        self.state.event("human", "asked you", field=f.question[:80], message=p.message)
        act = FieldAction(f.question, f.kind, None, "", "needs_review", p.message or p.detail, f.required)
        done = await _ask_and_fill(f, act, self.page, self.agent.profile, self.site, None, self.agent.ask, self.log,
                                   state=self.state)
        if done is None:
            return "failed"
        self.state.remember_answer(f.question, f.kind, done.value, "you")
        return "done"

    async def _reupload(self, p: Problem, snap) -> str:
        f = await self._fresh(p.field)
        path = self._doc_for(f)
        if f is None or not path:
            return "failed"
        await actions.upload_file(f, path)
        await asyncio.sleep(2.0)
        self.state.remember_upload(f.question, path.name)
        return "done"

    async def _upload_via_chooser(self, p: Problem, snap) -> str:
        """Some widgets ignore files set on the hidden input; click their button and answer the file dialog."""
        f = await self._fresh(p.field)
        path = self._doc_for(f)
        if f is None or not path:
            return "failed"
        btn = f.frame.locator(f'[data-af-id="{f.dom_id}"]').locator(
            "xpath=ancestor::*[self::div or self::section or self::fieldset][1]").locator(
            "button, [role=button], label").first
        if not await btn.count():
            return "failed"
        async with self.page.expect_file_chooser(timeout=5000) as fc:
            await btn.click()
        chooser = await fc.value
        await chooser.set_files(str(path))
        await asyncio.sleep(2.0)
        self.state.remember_upload(f.question, path.name)
        return "done"

    def _doc_for(self, f: Field | None):
        if f is None:
            return None
        from .rules import classify_upload
        found, key = classify_upload(f)
        return self.agent.profile.document(key) if found and key else self.agent.profile.document("cv")

    # ------------------------------------------------------------------ the model as a general fixer
    async def _model_fix(self, p: Problem, snap) -> str:
        """For errors no strategy recognises: show the model the error, the fields and the buttons, and let it
        choose corrections. Submit buttons are excluded – submitting is never part of a fix."""
        from .agent import HARD_SUBMIT_RE
        eng = self.agent.engine
        if isinstance(eng, NoLLMEngine):
            return "failed"
        fields = [{"id": f.id, "question": f.question[:100], "kind": f.kind, "value": str(f.value)[:80],
                   "required": f.required, "error": f.raw.get("error", "") or f.raw.get("validation", ""),
                   "options": [o["label"] for o in f.options][:15]} for f in snap.fields][:40]
        buttons = [{"id": b.id, "text": b.text} for b in snap.buttons if not HARD_SUBMIT_RE.search(b.text)][:40]
        schema = {"type": "object", "properties": {
            "fixes": {"type": "array", "items": {"type": "object", "properties": {
                "field_id": {"type": "string"}, "value": {"type": ["string", "boolean", "array", "null"]}},
                "required": ["field_id", "value"]}},
            "click": {"type": ["string", "null"]}, "needs_user": {"type": ["string", "null"]}, "reason": {"type": "string"}},
            "required": ["fixes", "click", "needs_user", "reason"]}
        prompt = "\n".join([
            f"Problem: {p.detail}", f"The website says: {p.message}",
            "Fields (id, question, current value, error):\n" + _json(fields),
            "Buttons you may click (never submit):\n" + _json(buttons),
            "Candidate profile:\n" + _profile_text(self.agent.profile)])
        data = await eng.complete_json(
            "A job application form shows an error. Work out which fields cause it and give corrected values "
            "(format changes, picking a valid option, filling a missed required field) using only facts from the "
            "profile. If a button must be clicked first (e.g. 'Add', 'Save'), give its id in click. If only the "
            "candidate can answer, put the question in needs_user. Never invent facts.", prompt, schema) or {}
        self.state.event("plan", "model's fix plan", reason=data.get("reason"), fixes=data.get("fixes"), click=data.get("click"))
        by_id = {f.id: f for f in snap.fields}
        did = False
        for fx in data.get("fixes") or []:
            f = by_id.get(str(fx.get("field_id")))
            if f is not None and fx.get("value") not in (None, ""):
                try:
                    await self._fill(f, fx["value"])
                    self.state.remember_answer(f.question, f.kind, fx["value"], "model-fix")
                    did = True
                except Exception:
                    pass
        btn = next((b for b in snap.buttons if b.id == data.get("click")), None)
        if btn is not None and not HARD_SUBMIT_RE.search(btn.text):
            await btn.locator().click(timeout=3000)
            did = True
        if data.get("needs_user") and self.agent.ask is not None:
            from .ask import Question, call_ask
            r = await call_ask(self.agent.ask, Question(data["needs_user"], "text", note=p.message, can_save=False))
            self.state.human_interventions += 1
            if r is not None:
                self.state.event("human", "answered the model's question", question=data["needs_user"])
        return "done" if did else "failed"

    # ------------------------------------------------------------------ helpers
    async def _fresh(self, f: Field | None) -> Field | None:
        """The same field on the current page (elements get re-rendered; ids or labels identify them)."""
        if f is None:
            return None
        snap = await snapshot(self.page)
        for g in snap.fields:
            if g.id == f.id and g.kind == f.kind:
                return g
        for g in snap.fields:
            if _same(g, f):
                return g
        return None


def _same(a: Field, b: Field) -> bool:
    return a.id == b.id or (a.kind == b.kind and norm(a.question)[:80] == norm(b.question)[:80])


def _json(x) -> str:
    import json
    return json.dumps(x, ensure_ascii=False, default=str)


GENERIC_REQUIRED_RE = re.compile(r"\b(is|are) required\b|\brequired field\b|\bcan ?not be (blank|empty)\b|"
                                 r"\bplease (fill|complete|select|enter|choose)\b|\bmust not be empty\b|^required$", re.I)


def _profile_text(profile) -> str:
    """Profile (without long free text) + degrees/jobs read from the CV, for repair prompts."""
    from .llm import cv_facts_for_prompt
    return profile.for_prompt(lean=True)[:3000] + "\n" + cv_facts_for_prompt(profile)

"""LLM navigator: when the rules can't tell what to do on a page, ask the model.

It sees the page as a compact list of buttons/links (with ids), the form fields and their state,
any error messages, the recent history and (for vision models) a screenshot.
"""
from __future__ import annotations

import json
from dataclasses import dataclass

from .fields import Button, PageSnapshot
from .llm import AnswerEngine

NAV_SYSTEM = """You are the navigation brain of a job-application assistant controlling a web browser.
Decide the single next step that moves the candidate's application forward.

Actions:
- click: click the element with target_id (open the application form, go to the next step, accept a
  cookie banner that blocks the page, expand a hidden section, "apply manually" instead of via another site).
- submit: target_id is the button that finally sends the application (it will be confirmed by the user).
- wait: the page is still loading.
- scroll: content seems to be below the fold.
- need_human: login/account creation, CAPTCHA, email verification, payment, or anything you're unsure about.
- done: the application has been submitted (confirmation page).

Never choose buttons that sign in with third-party accounts, withdraw, delete, cancel or go back.
Prefer "apply manually"/"apply with CV" over "apply with LinkedIn/Indeed/Google".
Pick target_id only from the list of elements given."""

NAV_SCHEMA = {
    "type": "object",
    "properties": {
        "page_type": {"type": "string", "enum": ["job_ad", "form_step", "review", "login", "captcha",
                                                  "confirmation", "error", "other"]},
        "action": {"type": "string", "enum": ["click", "submit", "wait", "scroll", "need_human", "done"]},
        "target_id": {"type": ["string", "null"]},
        "role": {"type": "string", "enum": ["entry", "next", "submit", "other"],
                 "description": "what the clicked button does"},
        "reason": {"type": "string"},
    },
    "required": ["page_type", "action", "target_id", "role", "reason"],
}


@dataclass
class NavDecision:
    action: str
    target: Button | None
    role: str
    page_type: str
    reason: str


async def decide(engine: AnswerEngine, snap: PageSnapshot, url: str, *, goal: str,
                 history: list[str], screenshot: bytes | None = None) -> NavDecision:
    buttons = [b for b in snap.buttons if not b.disabled][:80]
    by_id = {b.id: b for b in buttons}
    elements = [{"id": b.id, "text": b.text, "tag": b.tag} for b in buttons]
    fields = [{"question": f.question[:90], "kind": f.kind, "required": f.required,
               "filled": not f.is_empty()} for f in snap.fields][:40]
    prompt = "\n\n".join([
        f"Goal: {goal}",
        f"URL: {url}\nTitle: {snap.title}",
        "Recent actions:\n" + ("\n".join(history[-6:]) or "(none)"),
        "Error messages on page:\n" + ("\n".join(snap.errors[:10]) or "(none)"),
        "Form fields:\n" + json.dumps(fields, ensure_ascii=False),
        "Clickable elements:\n" + json.dumps(elements, ensure_ascii=False),
        "Visible text (start):\n" + snap.text[:2500],
    ])
    images = [screenshot] if (screenshot and engine.supports_images) else None
    data = await engine.complete_json(NAV_SYSTEM, prompt, NAV_SCHEMA, images=images)
    action = str(data.get("action") or "need_human")
    target = by_id.get(str(data.get("target_id")))
    if action in ("click", "submit") and target is None:
        action = "need_human"
    return NavDecision(action, target, str(data.get("role") or "other"),
                       str(data.get("page_type") or "other"), str(data.get("reason") or ""))


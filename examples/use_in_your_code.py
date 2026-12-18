"""Ways to plug job_autofill into your own code. See docs/api.md for the full guide."""
import asyncio

from job_autofill import AutoFill, CallbackNotifier, Profile, Question, Reply


# 1) One line, synchronous -----------------------------------------------------------------
def simplest():
    result = AutoFill("profile.yaml").apply_sync("https://boards.greenhouse.io/acme/jobs/123")
    print(result.status, result.message, [a.question for a in result.needs_review])


# 2) A batch with progress events, stopping on the first confirmed submission -------------------
async def batch(urls: list[str]):
    def on_event(e: dict):
        if e["phase"] in ("submit", "human", "info"):
            print(f"{e['job'][:50]}  {e['phase']:7} {e['what']}")

    async with AutoFill("profile.yaml", on_event=on_event) as af:
        results = await af.apply_many(urls, stop_when=lambda r: r.status == "submitted")
    for r in results:
        print(r.url, r.status, r.report_path)


# 3) A server / scheduled job: no terminal, everything through the phone --------------------
def unattended(url: str) -> dict:
    af = AutoFill("profile.yaml", interactive=False, notify=["telegram"], human_timeout=20 * 60)
    return af.apply_sync(url).to_dict()            # pauses (needs_human) if you don't answer in 20 min


# 4) Your own UI for questions / approvals / hand-overs ---------------------------------------
async def my_ui(url: str):
    async def ask(q: Question) -> Reply | None:
        print(f"[my app] {q.text} {q.options[:5]}")
        return Reply("No") if q.options and "No" in q.options else None      # None = skip

    async def approve(result, page) -> bool:
        return not [a for a in result.needs_review if a.required]

    async def human(reason, page) -> str:
        print(f"[my app] please help: {reason}")
        await asyncio.sleep(60)          # e.g. wait for a button in your UI
        return "done"                    # or "stop"

    async with AutoFill("profile.yaml", interactive=False, ask=ask, confirm_submit=approve,
                        on_human_needed=human) as af:
        return await af.apply(url)


# 5) SMS (or Slack, email…) through your own function ---------------------------------------
def with_sms(url: str):
    def send(notice: dict):
        # e.g. twilio_client.messages.create(to=..., from_=..., body=f"{notice['text'][:300]} {notice['url']}")
        print("SMS:", notice["kind"], notice["text"][:80])
    return AutoFill("profile.yaml", notify=CallbackNotifier(send)).apply_sync(url)


# 6) Build or update the profile from code (e.g. from a sign-up form in your app) ------------
def build_profile():
    p = Profile.create("profile.yaml", first_name="Ayo", last_name="Doe", email="ayo@example.com",
                       phone="07700 900123", overwrite=True)
    p.set("personal.address.country", "United Kingdom")
    p.set("eligibility.authorized_to_work", {"UK": True, "default": False})
    p.set("eligibility.requires_sponsorship", False)
    p.set("education.0", {"institution": "UCL", "degree": "MSc Data Science", "start": "2023-09", "end": "2024-09"})
    p.set_document("cv", "documents/Ayo_Doe_CV.pdf")
    for issue in p.validate():
        print(issue)
    p.save()


# 7) Stop a running application from elsewhere (a button, a signal handler) ----------------
async def stoppable(url: str):
    af = AutoFill("profile.yaml")
    async with af:
        task = asyncio.create_task(af.apply(url))
        await asyncio.sleep(120)
        af.stop("taking too long")       # stops at the next safe point; state saved; apply(url) again resumes
        return await task


if __name__ == "__main__":
    simplest()

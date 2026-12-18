# Phone setup: Telegram + Chrome Remote Desktop (Windows)

With both set up, when the agent needs you it sends a Telegram message with a screenshot and buttons:

```
✋ Help needed – Data Engineer at Nimbus Robotics
The site shows a CAPTCHA. Please complete it in the browser.
[ ✅ Done ]
[ ⏭ Skip this job ] [ ⏸ Pause ]
[ Job page ] [ Remote desktop ]
```

**Remote desktop** opens your PC on the phone so you can fix it there, then tap **Done**. Allow about 10 minutes for the first setup.

---

## Part 1 – Telegram (about 3 minutes)

You need the Telegram app on your phone. Telegram Desktop on the PC makes copying the token easier, but it's optional.

1. **Create your bot.** In Telegram, search for **@BotFather**. Pick the one with the blue verified tick. Tap **Start** and send `/newbot`.
2. **Name it.** BotFather asks for a display name (anything, e.g. `My Job Agent`). Then it asks for a username, which must end in `bot` (e.g. `jane_jobs_2026_bot`). If the name is taken, add numbers.
3. **Copy the token.** BotFather replies with a token like `123456789:AAH…`. Treat it like a password: anyone who has it controls the bot. If it ever leaks, send `/revoke` to BotFather and run setup again.
4. **Run the wizard** on your PC. In PyCharm, open the Terminal tab (venv active) in the project folder and run:
   ```powershell
   python -m job_autofill notify setup
   ```
   - Paste the token when asked.
   - It shows a link to your bot. Open it on your phone and press **Start**. That is how it learns your chat ID.
   - It asks for your remote-desktop link. Paste `https://remotedesktop.google.com/access` (Part 2), or press Enter to skip for now.
   - It saves `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` and `REMOTE_DESKTOP_URL` to `.env`. It turns Telegram on in `profile.yaml` and sends a test message with buttons. Tap one to confirm two-way messaging works.
5. **Test it any time:** `python -m job_autofill notify test`

**Only you can control it.** The bot ignores messages from any chat except yours.

**What you can do from the phone:**

| You get | You can |
|---|---|
| ❓ a question | tap an option, reply with text, send a file (e.g. a transcript), or tap **Skip question** / **⏭ Skip this job** / **⏸ Pause** |
| ✋ help needed | fix it (in person or by remote desktop), then **✅ Done**, or **⏭ Skip this job** / **⏸ Pause** |
| 📨 ready to submit | **Submit** / **Don't submit** / **⏭ Skip this job** / **⏸ Pause** |
| any time | send `/status` (what it's doing) or `/stop` (pause the run) |

---

## Part 2 – Chrome Remote Desktop (about 5 minutes)

This lets you see and control your PC from your phone, for CAPTCHAs, sign-ins and anything else the agent hands over.

**On the PC that runs the agent:**

1. Open **Google Chrome** and sign in to your Google account.
2. Go to **remotedesktop.google.com/access**.
3. Under **Set up remote access**, click the download button. Follow the prompts to install the *Chrome Remote Desktop Host*. Click **Yes** if Windows asks for permission.
4. Back on the page, click **Turn on**. Give the PC a name (e.g. `Job PC`).
5. Choose a **PIN of at least 6 digits** and click **Start**. The PC now shows as **Online**.

**On your phone:**

6. Install **Chrome Remote Desktop** from the Play Store or App Store.
7. Sign in with the **same Google account**. Tap your PC and enter the PIN.

**Keep the PC reachable:**

- The PC must be on, awake and online. While an application runs, the agent stops Windows going to sleep (`settings.keep_awake`, on by default). To be able to connect between runs too, go to *Windows Settings → System → Power & battery → Screen and sleep* and set sleep to **Never** when plugged in.
- Locking the screen is fine. Chrome Remote Desktop shows the Windows sign-in screen and you can unlock it remotely.
- A company-managed Google account may block remote access. If so, use a personal account.

**Put the link in the messages** (if you skipped it in Part 1):
```powershell
python -m job_autofill config secret REMOTE_DESKTOP_URL https://remotedesktop.google.com/access
```

---

## A typical hand-over

1. 📱 *Help needed – the site shows a CAPTCHA* (with a screenshot).
2. Tap **Remote desktop**, choose your PC and enter the PIN.
3. Solve the CAPTCHA in the browser window the agent opened. Don't close the window.
4. Back in Telegram, tap **✅ Done**. The agent checks the page again and carries on.

If you can't deal with it now, tap **⏸ Pause**. Running the same command later continues where it stopped. In a batch, tap **⏭ Skip this job** to move on to the next job.

**Privacy:** screenshots of the form go to your Telegram chat. To send text only, set `notify.screenshots: false`.

# News Distribution Bot

A separate module that posts your website's published news to Telegram and prepares it for WhatsApp.
Open it from the sidebar: **News Distribution Bot**.

## What it does (and does not touch)

* **Reads** the website's existing `news` (and `categories`) table through the application's own database connection.
  It never changes a news row. Only news with `status = 'published'` and the chosen **rating** (default **B**) is eligible.
  Your database has no column called "category B": the A/B/C/D grade is `news.rating`, so "category B" means rating B.
  The rating can be changed in Settings.
* **Writes** only `dist_*` rows in the existing `scraper_settings` table (settings, publish records, activity log).
  No new tables, no schema change. Records are removed by deleting rows whose key starts with `dist_`.
* Runs on **its own scheduler thread**, separate from the news scraper. Stopping either one does not affect the other.
* Code: `backend/app/distribution/`, page: `frontend/static/js/distribution.js` and `css/distribution.css`.
  The only connections to the existing app are five lines in `app/api/__init__.py` (routes + start/stop with the app),
  one entry in the dashboard's page list, and the page's tag/script includes.

## WhatsApp: why posts are assisted

Meta's WhatsApp Business Platform (Cloud API) sends messages to individual opted-in phone numbers. Meta's documentation and
changelog list no way to post to a **Channel**; the only Channels API (Content Library) is read-only for researchers.
Unofficial automation risks the account, so the bot does not do it. Instead:

1. The bot prepares each WhatsApp post (headline, summary, link, image) and lists it in **WhatsApp queue**.
2. You press **Copy text** or **Open WhatsApp with this text**, send it from WhatsApp, then **Mark as posted** (or **Skip**).
3. WhatsApp has its own status and history, separate from Telegram.

## Set up Telegram (once)

1. In Telegram open **@BotFather**, send `/newbot`, copy the **bot token**.
2. Add the bot to your channel as an **administrator** with permission to **post messages**.
3. In the page: Settings → Telegram: paste the token (stored encrypted), enter the channel as `@name` or its numeric id.
4. **Test connection** (tick "also post a test message" if you want to see it in the channel). Save first.
5. Press **Start bot**, then switch on **Automatic publishing**.

## How it behaves

| Setting | Meaning |
|---|---|
| Run every / Most news per run | how often the bot looks, and how many news it handles each time (oldest first) |
| Publish only from / until | optional daily hours (server time, works over midnight) |
| Post automatically only news newer than | default 24 h, so old news is never posted in bulk; older news can still be published by hand |
| Retries / wait / pause between posts | temporary failures (network, Telegram rate limit) are retried a limited number of times with a growing wait |

* **Duplicates:** each news is posted to each platform at most once. A post is claimed and saved before it is sent, and a platform
  that is published or being sent is refused, whether the request comes from the schedule, a click or after a restart.
* **Restart:** if the bot was running it resumes by itself. A post that was being sent when the service stopped is marked
  *failed: check the channel first* and is never resent automatically.
* **Errors:** permission and token problems are not retried (they need you); network problems and rate limits are.
* **Pause / Resume, Start / Stop, Automatic publishing on/off, Run now** are all on the page. Run now ignores pause, the automatic
  switch and the daily hours.
* The page's numbers (eligible, pending, published, failed, per platform, last and next run) are computed from the database and
  the bot's records; nothing is static.

## Tests

`tests/test_distribution.py` (fake Telegram Bot API server, local database): eligibility, formatting limits, every error path,
duplicate prevention, retries, WhatsApp queue, controls and hours, restart recovery, the whole API, and a fingerprint check that
no `news` row was changed.

```
AUTOMATION_E2E=1 DB_HOST=127.0.0.1 DB_NAME=nseflow_e2e DB_USER=root DB_PASSWORD= python -m pytest tests/test_distribution.py -q
```

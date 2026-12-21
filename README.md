# NewsFlow — Stock Market News Automation

Collects news from the websites you list, skips what you already have, rewrites it as an original article, rates it A–D and publishes it to your website.

```
24/7 scheduler → poll websites → extract title, summary, article, image
  → headline filter → seen before? → website sitemap + news table (last 48 h) → approval (automatic by default)
  → [rewrite + score 0-100] ‖ [original image] → grade A-D
  → upload to `news` (draft) → update history → publish
Skipped and logged: duplicate · already uploaded · paywalled · unusable · low score · rejected · expired
```

The main steps, the paid AI calls and the tokens per news are in [docs/news-automation-flowchart.png](docs/news-automation-flowchart.png); every check and skip reason is in [the detailed version](docs/news-automation-flowchart-detailed.png).

Beyond the flow above: duplicates are found by the **meaning of the summary**, opinion and personal-analysis pieces are skipped, **each website has its own check interval**, and the website category is chosen from the article content (see [docs/IMPLEMENTATION_REPORT.md](docs/IMPLEMENTATION_REPORT.md) for details, live test results and API recommendations).

The database schema is unchanged: collected items live in `scraped_pdfs` with `wf1_*` statuses, the grade goes into `news.rating`, and settings are rows in `scraper_settings`. The older NSE filing pipeline has been removed; its stored records are left untouched.

## Run on your own computer

### Prerequisites

* **Python 3.10+** (tested on Python 3.12)
* **MySQL / MariaDB** running locally (for example, start **MySQL** in the XAMPP Control Panel)
* **Node.js 18+** (only required if you run the optional `whatsapp-service`)

### Install & run locally

`backend/.env` points at the **live** database, so do not use `python run.py` for local trials. If `backend/.env` does not exist yet, copy `backend/.env.example` to `backend/.env` and fill in your values.

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
.\.venv\Scripts\python -m playwright install chromium
.\.venv\Scripts\python run_local.py
```

It uses a separate local database `nseflow_local` (no stock list), keeps the scheduler off at first and serves http://127.0.0.1:8000/. On the first start it copies the active admin / editor logins (read-only, encrypted password only) from the `.env` database; run `run_local.py --copy-logins` after a password change. If you have an older local database (`LOCAL_DB_NAME`), its website categories are copied too. AI keys are still read from `.env`, so writing articles locally uses your real quota.

### Optional: WhatsApp service

```powershell
cd whatsapp-service
npm install
npm start
```

## Run against the live database

```powershell
cd backend
.\.venv\Scripts\python run.py
```

`run.py` uses `backend/.env`. Starting it changes nothing in an up-to-date database, and the scheduler stays off until you press **Start scheduler**. With the defaults (automatic approval, website status `published`) news then goes live **without review**; set approval to `manual` or the status to `draft` in Settings if you want to check first.

## Deploy on the VPS

First install: put the project in `/var/www/nse-news-automation`, run `bash deployment/scripts/setup.sh`, then edit `backend/.env`.

Update an existing install:

```bash
source /var/www/nse-news-automation/venv/bin/activate
pip install -r /var/www/nse-news-automation/backend/requirements.txt
PLAYWRIGHT_BROWSERS_PATH=/var/www/nse-news-automation/pw-browsers python -m playwright install --with-deps chromium
cp /var/www/nse-news-automation/deployment/supervisor/nse-automation.conf /etc/supervisor/conf.d/
supervisorctl reread && supervisorctl update && supervisorctl restart nse-automation
```

If you copy files over an older version, delete `backend/app/{scraper,downloader,extractor,scheduler}` there too. Run exactly one instance of the app. A cron alternative to the built-in scheduler is `python run.py --run-once`.

### Deploy with Docker Compose (`nseflow` + `scraper-service`)

`docker-compose.yml` runs two services for this project:
* `nseflow` on external port `8000` (Python FastAPI + scheduler + dashboard + WhatsApp service).
* `scraper-service` on internal port `3200` (Node.js + Playwright scraper exclusively for Business Standard and Moneycontrol). `nseflow` reaches it at `http://scraper-service:3200`.

Build and start **only** these two NSE services (leaving any separate `newswriter` project on port `8001` untouched):

```bash
docker compose up -d --build nseflow scraper-service
```

Verify health and logs:

```bash
docker compose ps
curl -fsS http://127.0.0.1:8000/health
docker compose exec nseflow curl -fsS http://scraper-service:3200/health
docker compose logs --tail=50 scraper-service nseflow
```

Troubleshooting:
* **Scraper service unreachable**: ensure `SCRAPER_SERVICE_URL=http://scraper-service:3200` and `SCRAPER_AUTO_START_SERVICE=false` are set on `nseflow`, and `docker compose ps` shows `scraper-service` as `healthy`.
* **401 Unauthorized between `nseflow` and `scraper-service`**: ensure `SCRAPER_SERVICE_SECRET` matches on both containers (or leave it unset in both when running on the isolated Docker network).
* **Publisher 403 / `robots_restricted`**: expected when a publisher blocks datacenter IPs or disallows a path in `robots.txt`; `nseflow` records `wf1_restricted` without bypassing restrictions.

## First-time setup (dashboard)

1. **Settings → AI configuration**: choose Groq, Gemini or OpenAI, add the key, press *Test connection*.
2. **Settings → Duplicate check with your website**: your own website's sitemap URL (see below).
3. **Settings → Publishing**: image folder (e.g. `/var/www/site/admin/uploads/news`, writable by `www-data`) and its public path (e.g. `admin/uploads/news`). If the website is on another server use `https://<automation-host>/media/generated`.
4. **Websites**: check which are on, and choose the website category for each group.
5. Press **Start scheduler**. Approval is automatic; choose `manual` if you want to approve each story.

### Why a sitemap?

Duplicates are checked against what this system collected before and your `news` table. A sitemap additionally lists what is actually on your website, including pages created by other tools, so the same story is not posted twice within 48 hours. Use your own site's sitemap (often `https://yourwebsite.com/sitemap.xml`; `robots.txt` usually names it), save it, then press **Test sitemap**. It is optional.

## Websites

The default list comes from your link document (`backend/app/config/news_sources.json`).

* **Add website**: paste the address and a category; it is checked before it is switched on.
* **Import from document**: upload a `.docx` (or paste a list). A line without an address is the category of the addresses below it.

| Publisher in the document | Status |
|---|---|
| Economic Times (corporate trends, Indian rupee) | collected |
| CNBC TV18 (market, world) | collected |
| Business Standard, Moneycontrol | refuse automated access (HTTP 403) — switched off |
| Bloomberg | article pages refuse access / subscription — switched off |

Economic Times and CNBC TV18 pages for economy and commodities are listed as substitutes, switched off until you enable them. To use a refusing publisher, ask them for permission or a licensed feed.

## Behaviour to know

* Rolling coverage and listicles (breaking news, top news, live blogs, stocks to watch …) are not collected; edit the phrases under **Settings → Only important news**, along with the minimum importance score.
* If the AI account fails (expired key, quota, rate limit, unknown model) the dashboard shows the reason and what to do; writing pauses and the news stays queued.
* `robots.txt`, access refusals and paywalls are respected; nothing is done to get around them. Restricted articles are never stored or rewritten.
* A rewrite is rejected if it copies the source wording or states figures the source does not. This lowers risk; it is not a legal guarantee, so check each publisher's terms.
* Publisher photos are never re-used; images are drawn locally, or generated with your OpenAI / Gemini key.

## API

Every `/api/v1` route needs `Authorization: Bearer <token>` except `/auth/login` and `/health`.

* `/api/v1`: `auth/login|logout|me` · `health` · `settings` · `settings/ai-key` · `settings/test-ai`
* `/api/v1/automation`: `overview` · `scheduler/start|stop` · `run` · `run/cancel` · `config` · `sitemap/test` · `sources` (`/check`, `/{id}/test`, `/reset`, `/import`, `/import/preview`) · `categories` · `items` (`/{id}/approve|reject|cancel|retry|override|publish`, `/{id}/mapping`) · `bulk/{action}` · `stocks` · `history` · `logs`

Generated images under `/media/generated/` are public because the website displays them. Run behind Nginx and set a strong `APP_SECRET_KEY`.

## Tests

```bash
cd backend
python -m pytest tests -q
# end-to-end, against a LOCAL copy of the schema only (it deletes data):
AUTOMATION_E2E=1 DB_HOST=127.0.0.1 DB_NAME=nseflow_e2e DB_USER=root DB_PASSWORD= python -m pytest tests/test_automation_e2e.py -q
```

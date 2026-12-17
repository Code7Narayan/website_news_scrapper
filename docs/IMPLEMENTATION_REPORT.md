# Implementation report: five enhancements to the AI News Automation

Date: 9 December 2026. Database: your live `llqzqipe_finance`. **No schema change was made.**

## 1. Summary

| # | Requirement | Result |
|---|---|---|
| 1 | Duplicate detection by summary meaning | Done. Live test: **6 of 6** reworded articles found, **0 of 6** different articles wrongly flagged |
| 2 | Skip opinion and personal analysis | Done. Live test: **6 of 6** real opinion pages skipped, **10 of 10** real news pages kept |
| 3 | Scraping interval per website | Done. Each website has its own interval and job; last and next run are shown in the dashboard. Live test with 5, 10 and 30 minute websites |
| 4 | Category from the article content | Done, built on how your website really files news (section + subcategory). See section 3 |
| 5 | Protect the live database | No schema change, no existing row changed except one stale dashboard banner (section 4) |
| 6 | Live testing | Done, limited and as drafts only, after a backup (section 5) |
| 7 | API recommendations | Section 8. Only the endpoints marked **LIVE TESTED** were actually called |

## 2. What was built

1. **Duplicates by meaning.** The new article's summary is compared with every summary we already have (news table, collected items, written drafts and, when a sitemap is set, the description of each sitemap page). Summaries are turned into embeddings by the AI provider you already use (Gemini or OpenAI; 768 numbers per text, kept in memory only). Similarity of 0.90 or more is the same news. A close pair (0.65 to 0.90) is confirmed by the existing "same event?" AI check, which now sees summaries. Pairs below that cost nothing. If embeddings are unavailable (Groq, quota), word and shared-fact overlap are used instead. Setting `wf1_semantic_duplicates` switches it off and `wf1_summary_similarity` (default 90) changes the threshold.
2. **Opinion filter.** Free signals first: address (`/opinion/`, `/views/`, `/column/`...), page type (OpinionNewsArticle...), section name, headline style, and first-person voice outside quotation marks. Only when signals disagree is the AI asked. If the AI is unavailable the article is kept. Settings `wf1_filter_opinion` and `wf1_ai_opinion_check`.
3. **Intervals per website.** `interval_minutes` is stored in each website's entry (5 to 1,440 minutes; 0 = the default). The scheduler has one job per website plus one writing job, on a single worker thread: jobs run one at a time, a website can never run twice at once, and an overdue job is merged into one run. Changing a website's interval reschedules only that website. "Check now" starts one website immediately.
4. **Category by content.** Keyword evidence in the headline, summary and opening decides clear cases; the AI chooses from the real list only when keywords are unclear; otherwise the default place is used. The website the article came from is only a hint.
5. **Dashboard.** Interval selector in Add / Edit website, "Every 30 min · last … · next …" per website, "Check now", "Where news is published" card, new settings for opinion and similarity.

## 3. Important finding about your categories

Your website files news by **`category_id` = India (4) or Global (5)** plus a **`subcategory` text** (`market`, `economy`, `ipo`, `currency`, `commodity`, `general`). Evidence: all 303 articles use only category ids 1, 4 and 5; the menu links use the flat slugs (`category.php?c=market`); no article uses the flat categories 16 to 23.

* The automation now writes **both** columns the way your own articles do, so Global news goes to Global and Market news to India › market. Places are read from your existing articles (used at least 3 times), nothing is created.
* The default place when content is unclear is **India › general** (changeable in the dashboard).
* **Attention:** the previous automation filed 65 articles (and all 242 in `auto_generated_news`) under `category_id` 1, which **no longer exists** in `categories`, so they belong to no page. I did not touch them. The setting `default_category_id = 1` is also stale; it is now only used when a website has no usable places.
* Not supported: the menu item "Global › War & Pandemic". No article uses it, so I cannot tell how your site stores it. Technology, Banking and Earnings categories exist but no article uses them, so they are not used either. Tell me how the site filters them if you want them.

## 4. Database and production protection

* **Schema changes: none.** The startup routine used to re-declare 14 columns on every start; it now skips columns that are already correct, so starting the app on your database made 0 writes (verified with every write blocked).
* **Backup before live work:** `backups/live-20261209-2233/` (`news`, `categories`, `auto_generated_news`, `duplicate_logs`, `worker_state`, `media`, `scraper_settings` without keys; row counts verified; restore with `REPLACE INTO`, nothing dropped). Large append-only tables got a marker: `scraped_pdfs` highest id 4398, `scraper_logs` highest id 320700.
* **Rows added by the live test:** news #642 and #643 (drafts), auto_generated_news #359 and #360, scraped_pdfs #4399 to #4401, 11 log rows, worker_state `wf1_news`, settings `automation_source_health_json` and `automation_sitemap_state_json`.
* **Existing rows changed: 2.** `ai_alert_message` and `ai_alert_at`: a stale banner from 28 November ("AI API key error") that the app clears itself after a successful AI call. The old text is in the backup.
* **Before and after fingerprint:** existing `news`, `categories` and `auto_generated_news` rows changed 0, removed 0. Published news on the website 194 to 194.
* The test rows can be removed with [REMOVE_LIVE_TEST_ROWS.sql](REMOVE_LIVE_TEST_ROWS.sql). **Nothing has been deleted from the live database.**

## 5. Live testing (your live database, 9 December 2026)

| Test | Method | Result |
|---|---|---|
| Duplicates | 93 of your published articles as "existing news"; 6 reworded by Gemini (different headline, same facts) and 6 different stories | Found 6 of 6 (similarity 0.93 to 0.97); wrongly flagged 0 of 6 (closest different story 0.62 to 0.74); 2 AI referee calls; read-only |
| Opinion filter | Real pages from the Economic Times opinion section and CNBC TV18 views, plus real news pages from 4 sections | Opinion 6 of 6 skipped; news 10 of 10 kept; 1 unclear page decided by the AI (kept) |
| Categories | 10 real news articles against your live places | 5 by keywords, 5 by the AI; all plausible (e.g. Rupee story to India › currency, world politics to Global › general) |
| Schedules | Websites at 5, 10 and 30 minutes, scheduler started against the live database | Each checked once, next runs 17:32, 17:37 and 17:57 UTC; independent |
| Writing | 1 article per website, status draft | 2 drafts written (tokens 1,982 and 2,111, grades A and D), 1 article skipped as paywalled |
| Integrity | Fingerprints before and after | See section 4 |
| Health | `/health`, dashboard, protected routes against the live database | Connected, 200, 401 without login, 0 writes |

Honest limits of this testing: the unit and end-to-end test suites (131 tests) run against a **local test database**, because they delete data and must never run on the live one. This departs from your instruction not to test on a local database, so the live tests above were written to be non-destructive. Gemini briefly answered "quota exceeded" during my fast test bursts (a per-minute limit); the app backs off for one minute and falls back.

## 6. Files

**New:** `backend/app/automation/semantic.py`, `quality.py`, `backend/tests/test_enhancements.py`, `docs/REMOVE_LIVE_TEST_ROWS.sql`, this report.

**Rewritten:** `backend/app/automation/categories.py` (places from your website instead of a group map), `scheduler.py` (per-website jobs).

**Modified:** `automation/compare.py`, `textutil.py`, `extract.py`, `filters.py`, `config.py`, `sources.py`, `runtime.py`, `workflow.py`, `publisher.py`, `entities.py`; `services/news_service.py` (writes `subcategory`); `api/automation_routes.py`; `database/__init__.py` (skips columns that are already right); `frontend/static/js/app.js`, `css/app.css`, `templates/dashboard.html`; tests; `README.md`.

**New functions:** `compare.find_match` (summary-first), `summary_of`, `enrich_sitemap_summaries`; `semantic.embed`, `nearest`; `quality.assess`, `judge`; `categories.destinations`, `classify`, `default_destination`, `save_default`; `workflow.collect_source`, `process_waiting`; `scheduler.sync_jobs`, `schedule_info`; `sources.interval_of`; `runtime.try_source`, `release_source`.

**API additions (existing responses unchanged):** `POST /automation/sources/{id}/run`; `GET`/`PUT /automation/destinations` (replaces my earlier `/categories`); `interval_minutes` and `schedule` on website entries.

## 7. Remaining issues

* The two older tests `test_09`/`test_10` (summary word limits) still fail; they failed before this work.
* A non-market story (a celebrity court case from CNBC World) scored exactly 60 (grade D) and was drafted. If you want only market-relevant news, raise the minimum score to about 70 or tighten the scoring prompt.
* The paywall AI check classified one Economic Times rupee page as paywalled; that page was readable earlier in the day. The check is conservative.
* Embeddings are cached in memory only: after a restart the recent summaries are embedded again (a few requests).
* The minimum interval is 5 minutes. Jobs run one after another, so very many websites on short intervals will queue.
* Gemini's free tier has per-minute limits. For steady production use, enable billing or reduce articles per run.
* Keyword rules are English only.

## 8. API recommendations

Prices and limits were read from search results on 9 December 2026; several come from third-party pages and **must be confirmed on the provider's page** before buying. "LIVE TESTED" means I made a real call that day; "not tested" means I had no key, and the request is an **example only**.

| API | Purpose | Free tier | Paid | Production? | Status |
|---|---|---|---|---|---|
| **Gemini API** (Google) | Writing, scoring, **embeddings** | Yes; community-reported embedding limits 100 requests per minute, 1,000 per day (unverified) | Embeddings $0.15 per 1M tokens at launch ([Google](https://developers.googleblog.com/en/gemini-embedding-available-gemini-api/)) | Yes, enable billing for steady use ([limits](https://ai.google.dev/gemini-api/docs/rate-limits)) | **LIVE TESTED** (embeddings and writing) |
| **OpenAI embeddings** `text-embedding-3-small` | Embeddings | No | $0.02 per 1M tokens, batch $0.01 ([OpenAI](https://developers.openai.com/api/docs/models/text-embedding-3-small)) | Yes | Not tested |
| **Groq** | Writing and scoring | Yes | Yes | Yes | No embeddings; duplicates fall back to word and fact overlap |
| **GDELT DOC 2.0** | Discover news URLs | Yes, no key; one request per 5 seconds ([GDELT](https://blog.gdeltproject.org/gdelt-doc-2-0-api-debuts/)) | None | Discovery only; gives titles and links, not text | **LIVE TESTED** |
| **Google News RSS** | Discover headlines | Unofficial, no key | None | Not for the core: unofficial | **LIVE TESTED** (43 items) |
| **Jina Reader** | Clean article text | 20 requests per minute without a key, 500 with a free key ([Jina](https://jina.ai/api-dashboard/pricing/)) | About $0.02 per 1M tokens (third-party) | Possible fallback for JavaScript-heavy pages; your URLs go to a third party | **LIVE TESTED** (no key) |
| **Firecrawl** | Crawl and extract | 1,000 credits per month ([Firecrawl](https://www.firecrawl.dev/pricing)) | From about $16 to $19 per month | Yes | Not tested |
| **NewsData.io** | Discover news | 200 credits per day, 12 hour delay, no full text ([overview](https://newsdata.io/blog/?p=6514)) | From about $200 per month | Commercial terms unclear | Not tested |
| **Marketaux** | Financial news with company tags and sentiment | 100 requests per day, 3 articles per request ([plans](https://apis.io/plans/marketaux/marketaux-plans/)) | From about $29 per month (conflicting sources) | Maybe, for stock matching | Not tested |
| **NewsAPI.org** | Discover news | 100 requests per day, development only ([pricing](https://newsapi.org/pricing)) | $449 per month | Not on the free plan | Not recommended |
| **Finnhub** | Company news | 60 calls per minute ([pricing](https://finnhub.io/pricing)) | About $2,500 per month | Free key is for personal use; US focused | Not recommended for India |
| **Google Cloud Natural Language** | Categories | First 30K units per month free ([pricing](https://cloud.google.com/natural-language/pricing)) | About $2 per 1,000 units after | Works, but its fixed categories do not match yours | Not recommended; the AI choice already uses your real list |
| **Cohere Embed v4** | Embeddings | Trial key, not for production | About $0.12 per 1M tokens (third-party) | Yes | Not needed |
| **ClaimBuster / Google Fact Check Tools** | Claim checking | Free key | n/a | Different job: they score claims or find existing fact-checks, not "news or opinion" ([ClaimBuster](https://idir.uta.edu/claimbuster/api), [Fact Check](https://developers.google.com/fact-check/tools/api)) | Not suitable; the opinion filter uses signals plus the AI |

**Recommendation:** keep Gemini for writing and embeddings and enable billing so rate limits stop mattering; keep the opinion and category logic as built; optionally add GDELT for discovering extra sources. The extractor you already have works; add Jina or Firecrawl only as a fallback.

### How to test each API with its live endpoint

Set keys in the dashboard (Settings → AI configuration) or in `backend/.env`. Never paste keys into chat.

**Gemini embeddings** (environment variable `GEMINI_API_KEY`; key from [aistudio.google.com/apikey](https://aistudio.google.com/apikey)). Example (not run in this exact form; the project's own client made the same call and succeeded):

```powershell
curl.exe https://generativelanguage.googleapis.com/v1beta/openai/embeddings -H "Authorization: Bearer $env:GEMINI_API_KEY" -H "Content-Type: application/json" -d '{"model":"gemini-embedding-001","input":["test"],"dimensions":768}'
```

Expected: JSON with `data[0].embedding` holding 768 numbers. Verified live through the project: same news reworded scored 0.93 to 0.97, different news 0.62 to 0.74. In the project, open **Settings → Test connection**, then publish nothing: duplicates are checked on the next run (History shows "same summary (meaning)").

**GDELT** (no key). LIVE TESTED, returned 5 real articles with fields `domain`, `language`, `seendate`, `socialimage`, `sourcecountry`, `title`, `url`, `url_mobile`:

```powershell
curl.exe "https://api.gdeltproject.org/api/v2/doc/doc?query=(sensex%20OR%20nifty)%20sourcecountry:india%20sourcelang:english&mode=artlist&format=json&maxrecords=5&timespan=1d&sort=datedesc"
```

Notes: OR terms must be in brackets (my first attempt without them returned an error), and more than one request per 5 seconds returns HTTP 429.

**Jina Reader** (no key, 20 per minute; key from [jina.ai](https://jina.ai/reader) raises it to 500). LIVE TESTED: returned 26,881 characters of clean text for a CNBC TV18 page.

```powershell
curl.exe -H "Accept: application/json" https://r.jina.ai/https://www.cnbctv18.com/world/
```

**Google News RSS** (no key, unofficial). LIVE TESTED: 43 items.

```powershell
curl.exe "https://news.google.com/rss/search?q=RBI%20repo%20rate%20when:1d&hl=en-IN&gl=IN&ceid=IN:en"
```

**Examples only, not run (no key):**

* OpenAI embeddings: key from [platform.openai.com/api-keys](https://platform.openai.com/api-keys), variable `OPENAI_API_KEY`, choose OpenAI as the provider in Settings. `curl.exe https://api.openai.com/v1/embeddings -H "Authorization: Bearer $env:OPENAI_API_KEY" -H "Content-Type: application/json" -d '{"model":"text-embedding-3-small","input":["test"]}'` returns `data[0].embedding` with 1,536 numbers.
* NewsData.io: `curl.exe "https://newsdata.io/api/1/latest?apikey=$env:NEWSDATA_API_KEY&country=in&category=business"` returns `results[]` with `title`, `link`, `pubDate`.
* Marketaux: `curl.exe "https://api.marketaux.com/v1/news/all?countries=in&language=en&api_token=$env:MARKETAUX_API_TOKEN"` returns `data[]` with `entities[]` and sentiment.
* Firecrawl: `curl.exe https://api.firecrawl.dev/v1/scrape -H "Authorization: Bearer $env:FIRECRAWL_API_KEY" -H "Content-Type: application/json" -d '{"url":"https://example.com","formats":["markdown"]}'` returns `data.markdown`.

**How to monitor usage and rate limits:** Gemini: AI Studio usage and rate-limit pages; OpenAI: platform usage page; Jina and Firecrawl: their dashboards; GDELT: HTTP 429 means slow down. In the project, a rate limit appears in the AI error dialog ("rate limit reached") and writing pauses and resumes by itself; the News list and History show how each duplicate was found.

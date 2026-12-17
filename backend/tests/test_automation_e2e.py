"""
End-to-end test of the news workflow against a REAL LOCAL database, a local
fake news site and a local OpenAI-compatible fake AI server. Nothing is mocked
inside the application.

It deletes and seeds data, so it runs only when explicitly enabled against a
local database whose name contains "e2e" (copy your schema into it first):

    AUTOMATION_E2E=1 DB_HOST=127.0.0.1 DB_NAME=nseflow_e2e DB_USER=root DB_PASSWORD= \
        python -m pytest tests/test_automation_e2e.py -q
"""

import json
import os
import re
import shutil
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ENABLED = (os.getenv("AUTOMATION_E2E") == "1" and os.getenv("DB_HOST") in ("127.0.0.1", "localhost")
           and "e2e" in os.getenv("DB_NAME", ""))
BROWSER_CHANNEL = os.getenv("AUTOMATION_E2E_BROWSER", "msedge" if os.name == "nt" else "")


def paragraphs(company: str, topic: str, extra: str = "") -> str:
    lines = [
        f"{company} said on Thursday that {topic}, according to a statement shared with the exchanges.",
        f"The management of {company} described {topic} as an important step for its long term plans.",
        f"People familiar with the matter noted that work related to {topic} has been under discussion for some time.",
        f"Analysts tracking {company} expect more detail about {topic} when the leadership next addresses investors.",
        f"The company added that {topic} will be carried out by existing teams along with selected partners.",
        f"Shareholders have been watching {company} closely as {topic} could influence its competitive position.",
        f"Officials declined to comment further on timelines connected with {topic} beyond what was disclosed.",
        f"Industry observers said {topic} reflects a wider shift that several peers of {company} are also exploring.",
    ]
    if extra:
        lines.insert(1, extra)
    return "".join(f"<p>{line}</p>" for line in lines)


def bag_of_words(text: str, size: int = 96) -> list:
    """Stand-in for an embeddings model: texts that share words point the same way."""
    vector = [0.0] * size
    for word in re.findall(r"[a-z0-9]{4,}", text.lower()):
        vector[sum(ord(c) * (i + 1) for i, c in enumerate(word)) % size] += 1.0
    return vector


class World:
    def __init__(self):
        self.embedding_calls = 0
        self.stories: dict[str, dict] = {}
        self.fail_rewrite = False
        self.expired_key = False
        self.copy_source = False
        self.flaky_hits = 0
        self.rewrite_calls = 0
        self.calls: dict = {}            # AI requests by prompt
        self.sitemap_titles = ["Infosys announces multi year cloud partnership with European retailer"]

    def add(self, key, title, company, topic, extra="", ld=None, short=False, path=None, flaky=False):
        body = f"<p>{company} issued a short note about {topic}.</p>" if short else paragraphs(company, topic, extra)
        self.stories[key] = {"title": title, "body": body, "ld": ld, "path": path or f"/news/{key}-story-from-the-exchange", "flaky": flaky}


WORLD = World()


def fake_ai(system: str, user: str) -> dict:
    if "full article to a non-subscriber" in system:
        return {"access": "free"}
    if "report the same event" in system:
        first, _, second = user.lower().partition("\n\nb: ")
        return {"same": all(word in first and word in second for word in ("solar", "reliance"))}
    if "assign listed Indian companies" in system:
        headline = user.split("\n")[0].lower()
        listed = re.findall(r"^([A-Z&]+) - (.+)$", user, re.M)
        named = [s for s, n in listed if n.lower().replace(" limited", "") in headline]
        return {"primary": named[0] if len(named) == 1 else None, "related": [s for s, _ in listed]}
    if "TASK 1 — ARTICLE WRITING" in system:
        WORLD.rewrite_calls += 1
        headline = user.split("News Title:\n")[1].split("\n")[0]
        source = re.split(r"\n\n(?:Listed companies detected|IMPORTANT CORRECTION)", user.split("Full News Article:\n")[1])[0]
        words = headline.split()
        company = " ".join(words[:2])
        topic = " ".join(words[-4:]).lower()
        title = f"What {company} plans: {topic}"[:60].rsplit(" ", 1)[0]
        summary = (f"{company} has outlined fresh plans around {topic}. Here is a plain reading of what was shared, "
                   "why it may matter for people who follow the stock, and which points are still open. The firm "
                   "presented the move as part of a broader direction, while further particulars are awaited from "
                   "its leadership in due course.")
        sentence = (f"For readers following {company}, the latest word on {topic} offers a clearer view of priorities, "
                    "though several practical questions remain open until the firm shares further particulars with the market.")
        body = " ".join([sentence.replace("latest", w) for w in
                         ("newest", "recent", "fresh", "current", "present", "updated", "revised", "public", "formal", "official")])
        figure = re.search(r"Rs (\d+) crore", source)
        if figure:
            body += f" The value mentioned in the disclosure is Rs {figure.group(1)} crore."
        if WORLD.copy_source:
            body = re.sub(r"<[^>]+>", " ", source) + " " + body
        lowered = user.lower()
        category = ("Currency" if "rupee" in lowered else "Indian IPO" if " ipo " in lowered else
                    "Indian Economics" if "inflation" in lowered else "Global" if "wall street" in lowered else "Indian Market")
        listed = re.search(r"Listed companies detected in the text \(for Task 4\): ([^\n]+)", user)
        return {"article_title": title, "article_summary": summary, "article_body": body,
                "score": 35 if "cafeteria" in lowered else 85, "category": category,
                "stock": listed.group(1).split(";")[0].strip() if listed and category == "Indian Market" else "",
                "sector": "", "article type": "Yes" if "investigative" in lowered else "No"}
    if "Financial Head" in system:
        return {"score": 35 if "cafeteria" in user.lower() else 85}
    return {}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, body: str, kind="text/html; charset=utf-8", code=200):
        data = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        base = f"http://127.0.0.1:{self.server.server_port}"
        now = datetime.now(timezone.utc)
        if self.path == "/robots.txt":
            return self.reply("User-agent: *\nDisallow: /private/\n", "text/plain")
        if self.path.split("?")[0] == "/feed.xml":
            items = "".join(
                f"<item><title>{s['title']}</title><link>{base}{s['path']}</link>"
                f"<pubDate>{format_datetime(now - timedelta(minutes=5))}</pubDate></item>" for s in WORLD.stories.values())
            return self.reply(f'<?xml version="1.0"?><rss version="2.0"><channel>{items}</channel></rss>', "application/rss+xml")
        if self.path == "/sitemap.xml":
            urls = "".join(
                f"<url><loc>{base}/live/{i}</loc><news:news><news:publication_date>{now.strftime('%Y-%m-%dT%H:%M:%SZ')}"
                f"</news:publication_date><news:title>{t}</news:title></news:news></url>"
                for i, t in enumerate(WORLD.sitemap_titles))
            return self.reply('<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" '
                              f'xmlns:news="http://www.google.com/schemas/sitemap-news/0.9">{urls}</urlset>', "application/xml")
        if self.path == "/js-listing":
            return self.reply("<html><body><div id='list'></div><script>document.getElementById('list').innerHTML="
                              "'<a href=\"/js/tata-motors-plans-new-battery-plant-1234567\">Tata Motors plans a new battery plant in Gujarat</a>';</script></body></html>")
        if self.path.startswith("/js/"):
            content = json.dumps(paragraphs("Tata Motors", "a new battery plant is planned in Gujarat"))
            return self.reply("<html><head><meta property='og:title' content='Tata Motors plans a new battery plant in Gujarat'></head>"
                              f"<body><article id='a'></article><script>document.getElementById('a').innerHTML={content};</script></body></html>")
        for story in WORLD.stories.values():
            if self.path == story["path"]:
                if story["flaky"]:
                    WORLD.flaky_hits += 1
                    if WORLD.flaky_hits == 1:
                        return self.reply("busy", code=503)
                ld = f"<script type='application/ld+json'>{json.dumps(story['ld'])}</script>" if story["ld"] else ""
                return self.reply(f"<html><head><meta property='og:title' content='{story['title']}'>"
                                  f"<meta property='og:description' content='{story['title']} - details inside.'>{ld}</head>"
                                  f"<body><article>{story['body']}</article></body></html>")
        self.reply("missing", code=404)

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if "/embeddings" in self.path:
            WORLD.embedding_calls += 1
            vectors = [{"object": "embedding", "index": None, "embedding": bag_of_words(t)} for t in payload["input"]]
            return self.reply(json.dumps({"object": "list", "data": vectors, "model": payload["model"],
                                          "usage": {"prompt_tokens": 1, "total_tokens": 1}}), "application/json")
        system = payload["messages"][0]["content"]
        kind = ("analysis" if "TASK 1 — ARTICLE WRITING" in system else "score" if "Financial Head" in system else
                "entity" if "assign listed Indian companies" in system else "other")
        WORLD.calls[kind] = WORLD.calls.get(kind, 0) + 1
        if WORLD.expired_key and "TASK 1 — ARTICLE WRITING" in system:
            return self.reply('{"error": {"message": "Invalid API Key", "code": "expired_api_key"}}', "application/json", 401)
        if WORLD.fail_rewrite and "TASK 1 — ARTICLE WRITING" in system:
            return self.reply('{"error": {"message": "upstream overloaded"}}', "application/json", 500)
        answer = fake_ai(system, payload["messages"][1]["content"])
        self.reply(json.dumps({
            "id": "x", "object": "chat.completion", "created": 0, "model": payload["model"],
            "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": json.dumps(answer)}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }), "application/json")


@unittest.skipUnless(ENABLED, "set AUTOMATION_E2E=1 with a local *e2e* database to run")
class WorkflowEndToEnd(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        os.environ["AUTOMATION_ALLOW_PRIVATE_HOSTS"] = "1"
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"
        cls.images = tempfile.mkdtemp(prefix="wf1-img-")

        from sqlalchemy import text
        from app.database import get_db_session, init_db
        from app.services.settings_service import settings_service
        init_db()
        import bcrypt
        with get_db_session() as s:
            for sql in ("DELETE FROM scraper_logs", "DELETE FROM auto_generated_news", "DELETE FROM scraped_pdfs",
                        "DELETE FROM duplicate_logs", "DELETE FROM news", "DELETE FROM media", "DELETE FROM stocks",
                        "DELETE FROM sectors", "DELETE FROM categories", "DELETE FROM worker_state",
                        "DELETE FROM admin_sessions", "DELETE FROM users WHERE email = 'e2e@example.test'",
                        "DELETE FROM scraper_settings WHERE `key` LIKE 'wf1%' OR `key` LIKE 'automation%' OR `key` = 'target_sitemap_url'"):
                s.execute(text(sql))
            for i, (name, slug) in enumerate([("Energy", "energy"), ("Information Technology", "it"), ("Automobile", "auto")], 1):
                s.execute(text("INSERT INTO sectors (id, name, slug) VALUES (:i, :n, :s)"), {"i": i, "n": name, "s": slug})
            for i, (sym, name, sector) in enumerate([
                    ("RELIANCE", "Reliance Industries Limited", "Energy"), ("INFY", "Infosys Limited", "Information Technology"),
                    ("TCS", "Tata Consultancy Services Limited", "Information Technology"),
                    ("TATAMOTORS", "Tata Motors Limited", "Automobile")], 1):
                s.execute(text("INSERT INTO stocks (id, name, Symbol, Sector) VALUES (:i, :n, :y, :c)"), {"i": i, "n": name, "y": sym, "c": sector})
            s.execute(text("INSERT INTO categories (id, name, slug) VALUES (1, 'Markets', 'markets'), (2, 'Stocks', 'stocks')"))
            s.execute(text("INSERT INTO users (first_name, last_name, username, email, password, role, status) "
                           "VALUES ('E2E', 'Admin', 'e2e-admin', 'e2e@example.test', :p, 'admin', 'active')"),
                      {"p": bcrypt.hashpw(b"local-e2e-password", bcrypt.gensalt()).decode()})
        cls.settings = settings_service
        import app.automation.workflow as workflow_module
        workflow_module._SITE_TTL = 0            # every run re-reads the website
        values = {
            "ai_provider": "openai", "openai_base_url": f"{cls.base}/v1", "openai_api_key_override": "sk-local-e2e-fake-key",
            "openai_model": "fake-model", "ai_generation_enabled": "true", "ai_batch_delay_seconds": "0",
            "wf1_request_delay_seconds": "0", "wf1_approval_mode": "manual", "wf1_browser_mode": "never",
            "wf1_min_source_chars": "900", "wf1_max_links_per_source": "50", "wf1_summary_similarity": "90",
            "wf1_max_new_per_source": "25", "wf1_max_process_per_run": "10", "target_sitemap_url": f"{cls.base}/sitemap.xml",
            "wf1_image_dir": cls.images, "wf1_image_public_prefix": "admin/uploads/news",
            "automation_sources_json": json.dumps([{"id": "local", "name": "Local test feed", "url": f"{cls.base}/feed.xml", "category": "Markets"}]),
            "final_scoring_failure_policy": "generate", "stock_sector_auto_assign": "true",
        }
        for key, value in values.items():
            assert settings_service.set(key, value)

        WORLD.add("alpha", "Reliance Industries wins large solar equipment supply contract", "Reliance Industries",
                  "it has won a large solar equipment supply contract",
                  extra="The contract is valued at Rs 500 crore and covers equipment for utility projects.")
        WORLD.add("bravo", "Tata Motors premium analysis of electric vehicle margins", "Tata Motors", "electric vehicle margins",
                  ld={"@type": "NewsArticle", "headline": "Tata Motors premium analysis", "isAccessibleForFree": False,
                      "articleBody": "SECRET-PAID-TEXT " * 300})
        WORLD.add("charlie", "Reliance Industries wins large solar equipment supply contract today", "Reliance Industries",
                  "it has won a large solar equipment supply contract",
                  extra="The contract is valued at Rs 500 crore and covers equipment for utility projects.")
        WORLD.add("delta", "Infosys announces multi year cloud partnership with European retailer", "Infosys",
                  "a multi year cloud partnership with a European retailer has been announced")
        WORLD.add("echo", "Tata Consultancy Services board meeting update for shareholders", "Tata Consultancy Services",
                  "a board meeting", short=True)
        WORLD.add("foxtrot", "Tata Motors reports higher commercial vehicle dispatches this month", "Tata Motors",
                  "commercial vehicle dispatches were higher this month", flaky=True)
        WORLD.add("golf", "Reliance Industries internal memo on retail pricing plans", "Reliance Industries", "retail pricing",
                  path="/private/golf-story-from-the-exchange")

    @classmethod
    def tearDownClass(cls):
        from app.automation import scheduler
        scheduler.shutdown()
        cls.server.shutdown()
        shutil.rmtree(cls.images, ignore_errors=True)

    # ── helpers ───────────────────────────────────────────

    def item(self, key):
        from app.automation import store
        found = store.known_keys([store.url_key(self.base + WORLD.stories[key]["path"])])
        self.assertTrue(found, f"no item stored for {key}")
        _, items = store.listing(limit=100)
        return next(i for i in items if i.url == self.base + WORLD.stories[key]["path"])

    def query(self, sql, **params):
        from sqlalchemy import text
        from app.database import get_db_session
        with get_db_session() as s:
            return s.execute(text(sql), params).fetchall()

    def run_workflow(self, collect=True):
        from app.automation import workflow
        summary = workflow.run("test", collect)
        self.assertNotIn("error", summary, summary)
        return summary

    def due_now(self, item_id):
        from app.automation import store
        store.save(item_id, next_retry_at=datetime.utcnow() - timedelta(seconds=5))

    def approve_new(self, key, title, company, topic, **kw):
        from app.automation import actions
        WORLD.add(key, title, company, topic, **kw)
        self.run_workflow()
        item = self.item(key)
        self.assertEqual(item.status, "wf1_pending", item.error)
        actions.approve(item.id, "tester")
        return item

    # ── scenarios (run in order) ──────────────────────────

    def test_01_collection_routes_every_story_to_the_right_branch(self):
        summary = self.run_workflow()
        expected = {"alpha": "wf1_pending", "bravo": "wf1_restricted", "charlie": "wf1_duplicate",
                    "delta": "wf1_already_uploaded", "echo": "wf1_invalid", "foxtrot": "wf1_extract_retry",
                    "golf": "wf1_restricted"}
        # alpha and charlie are the same story: whichever is read first is kept
        actual = {k: self.item(k).status for k in expected}
        if actual["charlie"] == "wf1_pending":
            expected.update(alpha="wf1_duplicate", charlie="wf1_pending")
            WORLD.stories["alpha"], WORLD.stories["charlie"] = WORLD.stories["charlie"], WORLD.stories["alpha"]
            actual = {k: self.item(k).status for k in expected}
            expected = {**expected, "alpha": "wf1_pending", "charlie": "wf1_duplicate"}
        self.assertEqual(actual, expected, summary)
        paid = self.item("bravo")
        self.assertEqual(paid.record["access"]["status"], "paywalled")
        self.assertEqual(paid.record["text"], "")
        self.assertNotIn("SECRET-PAID-TEXT", json.dumps(paid.record))
        self.assertEqual(self.item("golf").record["access"]["status"], "blocked")
        self.assertEqual(self.item("foxtrot").extract_attempts, 1)
        self.assertEqual(self.query("SELECT COUNT(*) FROM news")[0][0], 0, "nothing publishes without approval")
        self.assertEqual(WORLD.rewrite_calls, 0, "no rewrite tokens before approval")

    def test_02_api_approval_publishes_with_grade_image_and_mapping(self):
        from fastapi.testclient import TestClient
        from app.api import create_app
        from app.automation import runtime
        client = TestClient(create_app())
        self.assertEqual(client.get("/api/v1/automation/overview").status_code, 401)
        self.assertEqual(client.post("/api/v1/automation/scheduler/start").status_code, 401)
        token = client.post("/api/v1/auth/login", json={"email": "e2e@example.test", "password": "local-e2e-password"}).json()["token"]
        auth = {"Authorization": f"Bearer {token}"}

        pending = client.get("/api/v1/automation/items?group=approval", headers=auth).json()
        item = self.item("alpha")
        self.assertIn(item.id, [i["id"] for i in pending["items"]])
        for path in ("auth/me", "health", "settings"):
            self.assertEqual(client.get(f"/api/v1/{path}", headers=auth).status_code, 200, path)

        response = client.post(f"/api/v1/automation/items/{item.id}/approve", headers=auth)
        self.assertEqual(response.status_code, 200, response.text)
        for _ in range(240):
            if self.item("alpha").status == "wf1_published" and runtime.state()["status"] == "idle":
                break
            time.sleep(0.25)
        item = self.item("alpha")
        self.assertEqual(item.status, "wf1_published", item.error)
        self.assertEqual((item.score, item.grade), (85, "B"))

        row = self.query("SELECT status, rating, stock_symbol, stock_id, sector_id, thumbnail, category_id, content, slug "
                         "FROM news WHERE slug LIKE :s", s=f"%-w{item.id}")
        self.assertEqual(len(row), 1)
        status, rating, symbol, stock_id, sector_id, thumbnail, category_id, content, slug = row[0]
        self.assertEqual((status, rating, symbol, stock_id, sector_id, category_id), ("published", "B", "RELIANCE", 1, 1, 1))
        self.assertTrue(thumbnail.startswith("admin/uploads/news/news-"), thumbnail)
        self.assertIn("Stocks in focus: Reliance Industries Limited (RELIANCE)", content)
        self.assertIn("Rs 500 crore", content)
        image = Path(item.local_path)
        self.assertTrue(image.is_file())
        article = self.query("SELECT status, symbol FROM auto_generated_news WHERE pdf_id = :i", i=item.id)
        self.assertEqual([tuple(a) for a in article], [("published", "RELIANCE")])
        self.assertEqual({k: v["state"] for k, v in item.record["steps"].items()},
                         {k: "done" for k in ("mapping", "rewrite", "score", "category", "article_type", "image", "upload", "publish")})
        self.assertEqual(WORLD.calls.get("analysis"), 1, "tasks 1-5 were answered by one request for this story")
        self.assertEqual((WORLD.calls.get("score", 0), WORLD.calls.get("entity", 0)), (0, 0),
                         "no separate scoring or stock-confirmation requests")
        self.assertEqual(item.record["analysis"]["category"], "Indian Market")
        self.assertEqual(item.record["analysis"]["stock"], "Reliance Industries Limited")

        detail = client.get(f"/api/v1/automation/items/{item.id}", headers=auth).json()
        self.assertEqual(detail["upload"]["rating"], "B")
        self.assertEqual(client.get(f"/api/v1/automation/items/{item.id}/image", headers=auth).status_code, 200)
        self.assertEqual(client.get(f"/media/generated/{image.name}").status_code, 200)
        self.assertEqual(client.get("/media/generated/..%2F..%2F.env").status_code, 404)
        self.assertEqual(client.put("/api/v1/automation/config", headers=auth, json={"updates": {"wf1_interval_minutes": "0"}}).status_code, 400)
        for path in ("overview", "sources", "destinations", "history", "logs", "config", "stocks?q=tata"):
            self.assertEqual(client.get(f"/api/v1/automation/{path}", headers=auth).status_code, 200, path)
        tested = client.post("/api/v1/automation/sources/local/test", headers=auth).json()
        self.assertTrue(tested["usable"], tested)
        self.assertTrue(client.post("/api/v1/automation/sitemap/test", headers=auth).json()["success"])

    def test_03_history_prevents_repeats_and_extraction_retries(self):
        before = self.query("SELECT COUNT(*) FROM scraped_pdfs")[0][0]
        self.due_now(self.item("foxtrot").id)
        summary = self.run_workflow()
        self.assertEqual(summary["new"], 0, summary)
        self.assertEqual(self.query("SELECT COUNT(*) FROM scraped_pdfs")[0][0], before)
        self.assertEqual(self.item("foxtrot").status, "wf1_pending", self.item("foxtrot").error)

    def test_04_ai_failure_is_retried_and_finished_work_is_reused(self):
        item = self.approve_new("india", "Tata Motors opens electric bus assembly line in Pune", "Tata Motors",
                                "an electric bus assembly line has opened in Pune")
        WORLD.fail_rewrite = True
        try:
            summary = self.run_workflow(collect=False)
        finally:
            WORLD.fail_rewrite = False
        failed = self.item("india")
        self.assertEqual((failed.status, failed.ai_attempts), ("wf1_retry", 1), summary)
        self.assertIsNotNone(failed.next_retry_at)
        self.assertEqual(failed.record["steps"]["rewrite"]["state"], "failed")
        self.assertNotIn("image", failed.record["steps"], "no image is made before the article exists and is cleared")
        self.assertFalse(failed.local_path)
        self.assertEqual(self.query("SELECT COUNT(*) FROM news WHERE slug LIKE :s", s=f"%-w{item.id}")[0][0], 0)
        self.due_now(item.id)
        self.run_workflow(collect=False)
        done = self.item("india")
        self.assertEqual(done.status, "wf1_published", done.error)
        self.assertTrue(Path(done.local_path).is_file())

    def test_05_copied_wording_is_never_published(self):
        from app.automation import actions
        item = self.approve_new("juliet", "Infosys expands engineering centre with new design studio", "Infosys",
                                "an engineering centre is expanding with a new design studio")
        WORLD.copy_source = True
        try:
            self.run_workflow(collect=False)
        finally:
            WORLD.copy_source = False
        rejected = self.item("juliet")
        self.assertEqual(rejected.status, "wf1_retry", rejected.error)
        self.assertIn("copied", rejected.error)
        self.assertEqual(self.query("SELECT COUNT(*) FROM news WHERE slug LIKE :s", s=f"%-w{item.id}")[0][0], 0)
        actions.cancel(item.id, "tester")
        self.assertEqual(self.item("juliet").status, "wf1_cancelled")

    def test_06_low_score_is_a_draft_without_image_until_an_operator_sends_it_through(self):
        from app.automation import actions
        item = self.approve_new("hotel", "Infosys makes minor change to staff cafeteria timings", "Infosys",
                                "a minor change to staff cafeteria timings was made")
        self.run_workflow(collect=False)
        low = self.item("hotel")
        self.assertEqual((low.status, low.score), ("wf1_low_score", 35), low.error)
        slug = f"%-w{item.id}"
        row = self.query("SELECT status, rating, thumbnail FROM news WHERE slug LIKE :s", s=slug)
        self.assertEqual(len(row), 1, "a low score still creates the website draft")
        self.assertEqual((row[0][0], row[0][1]), ("draft", "D"))
        self.assertNotIn("/news-", row[0][2] or "", "no generated image on a low-score draft")
        self.assertFalse(low.local_path)
        self.assertNotIn("image", low.record)
        self.assertEqual(low.record["steps"]["image"]["state"], "skipped")
        self.assertTrue(low.record["upload"]["image_pending"])
        actions.override(item.id, "tester")
        actions.approve(item.id, "tester")
        self.run_workflow(collect=False)
        done = self.item("hotel")
        self.assertEqual(done.status, "wf1_published", done.error)
        row = self.query("SELECT status, rating, thumbnail FROM news WHERE slug LIKE :s", s=slug)
        self.assertEqual((len(row), row[0][0], row[0][1]), (1, "published", "D"), "the same row is published, not a second one")
        self.assertTrue(row[0][2].startswith("admin/uploads/news/news-"), "the image is made after the approval")
        self.assertTrue(Path(done.local_path).is_file())

    def test_06b_article_type_yes_is_a_draft_without_image_and_is_never_published_automatically(self):
        from app.automation import actions
        before = WORLD.calls.get("analysis", 0)
        item = self.approve_new("yankee", "Infosys investigative report finds unusual supplier payments", "Infosys",
                                "an investigative report found unusual supplier payments")
        self.run_workflow(collect=False)
        held = self.item("yankee")
        self.assertEqual(held.status, "wf1_legal_review", held.error)
        self.assertEqual(held.record["analysis"]["article_type"], "Yes")
        self.assertEqual(WORLD.calls.get("analysis", 0), before + 1)
        slug = f"%-w{item.id}"
        row = self.query("SELECT status, thumbnail FROM news WHERE slug LIKE :s", s=slug)
        self.assertEqual((len(row), row[0][0]), (1, "draft"))
        self.assertNotIn("/news-", row[0][1] or "")
        self.assertFalse(held.local_path)
        self.run_workflow(collect=False)             # nothing publishes it by itself
        self.assertEqual(self.item("yankee").status, "wf1_legal_review")
        self.assertEqual(WORLD.calls.get("analysis", 0), before + 1, "the finished analysis is not asked for again")
        actions.publish_draft(item.id, "tester")     # a person clears it: now the picture is made and it goes live
        done = self.item("yankee")
        self.assertEqual(done.status, "wf1_published")
        row = self.query("SELECT status, thumbnail FROM news WHERE slug LIKE :s", s=slug)
        self.assertEqual(row[0][0], "published")
        self.assertTrue(row[0][1].startswith("admin/uploads/news/news-"), row[0][1])
        self.assertTrue(Path(done.local_path).is_file())

    def test_07_crash_between_upload_and_publish_resumes_without_duplicates(self):
        from app.automation import publisher, store
        item = self.approve_new("kilo", "Tata Consultancy Services signs digital banking platform deal", "Tata Consultancy Services",
                                "a digital banking platform deal has been signed")
        original = publisher.publish

        def crash(info):
            raise publisher.PublishError("simulated database drop")

        publisher.publish = crash
        try:
            self.run_workflow(collect=False)
        finally:
            publisher.publish = original
        self.assertEqual(self.item("kilo").status, "wf1_retry")
        self.assertEqual(self.query("SELECT status FROM news WHERE slug LIKE :s", s=f"%-w{item.id}")[0][0], "draft")
        calls = WORLD.rewrite_calls
        store.save(item.id, status="wf1_processing")            # service killed mid-item
        self.run_workflow(collect=False)
        self.assertEqual(self.item("kilo").status, "wf1_retry")
        self.due_now(item.id)
        self.run_workflow(collect=False)
        self.assertEqual(self.item("kilo").status, "wf1_published", self.item("kilo").error)
        self.assertEqual(WORLD.rewrite_calls, calls, "no tokens spent twice")
        self.assertEqual([r[0] for r in self.query("SELECT status FROM news WHERE slug LIKE :s", s=f"%-w{item.id}")], ["published"])
        self.assertEqual(self.query("SELECT COUNT(*) FROM auto_generated_news WHERE pdf_id = :i", i=item.id)[0][0], 1)

    def test_08_operator_remap_and_stale_approval_expiry(self):
        from app.automation import actions
        item = self.item("alpha")
        result = actions.set_mapping(item.id, "TCS", ["INFY"], "", "tester")
        self.assertTrue(result["applied_to_website"])
        symbol, sector_id, content = self.query("SELECT stock_symbol, sector_id, content FROM news WHERE slug LIKE :s", s=f"%-w{item.id}")[0]
        self.assertEqual((symbol, sector_id), ("TCS", 2))
        self.assertEqual(content.count("Stocks in focus:"), 1)
        self.assertIn("(TCS)", content)
        with self.assertRaises(actions.ActionError):
            actions.set_mapping(item.id, "NOTREAL", [], "", "tester")
        waiting = self.item("foxtrot")
        from sqlalchemy import text
        from app.database import get_db_session
        with get_db_session() as s:
            s.execute(text("UPDATE scraped_pdfs SET discovered_at = :d WHERE id = :i"),
                      {"d": datetime.utcnow() - timedelta(days=5), "i": waiting.id})
        self.run_workflow(collect=False)
        self.assertEqual(self.item("foxtrot").status, "wf1_expired")

    def test_09_automatic_mode_and_single_runner_lock(self):
        from app.automation import runtime, scheduler, workflow
        self.settings.set("wf1_approval_mode", "auto")
        try:
            WORLD.add("lima", "Tata Consultancy Services launches artificial intelligence training programme",
                      "Tata Consultancy Services", "an artificial intelligence training programme has been launched")
            self.run_workflow()
            self.assertEqual(self.item("lima").status, "wf1_published", self.item("lima").error)
        finally:
            self.settings.set("wf1_approval_mode", "manual")
        self.assertTrue(runtime.acquire())
        try:
            self.assertEqual(workflow.run("test").get("reason"), "already_running")
        finally:
            runtime.release({"trigger": "test"})
        scheduler.init()
        self.assertTrue(scheduler.status()["scheduler_alive"])
        scheduler.stop()
        self.assertFalse(scheduler.status()["enabled"])
        self.assertGreater(len(runtime.history(100)), 5)

    def test_11_add_website_import_document_and_publish_a_draft(self):
        import base64
        from fastapi.testclient import TestClient
        from app.api import create_app
        from app.automation import actions, sources
        client = TestClient(create_app())
        token = client.post("/api/v1/auth/login", json={"email": "e2e@example.test", "password": "local-e2e-password"}).json()["token"]
        auth = {"Authorization": f"Bearer {token}"}
        url = f"{self.base}/feed.xml?from=document"

        checked = client.post("/api/v1/automation/sources/check", headers=auth, json={"url": url}).json()
        self.assertEqual((checked["usable"], checked["kind"]), (True, "rss"), checked)
        refused = client.post("/api/v1/automation/sources/check", headers=auth, json={"url": f"{self.base}/private/list"}).json()
        self.assertEqual((refused["usable"], refused["blocked"]), (False, True), refused)

        preview = client.post("/api/v1/automation/sources/import/preview", headers=auth, json={"text": f"Commodity:\n{url}"}).json()
        self.assertEqual(preview["items"][0]["category"], "Commodity", preview)
        done = client.post("/api/v1/automation/sources/import", headers=auth, json={"items": preview["items"]}).json()
        added = sources.get(done["added"][0])
        self.assertEqual((added.category, added.enabled), ("Commodity", False), done)
        junk = base64.b64encode(b"not a document").decode()
        self.assertEqual(client.post("/api/v1/automation/sources/import/preview", headers=auth,
                                     json={"file_base64": junk}).status_code, 400)
        body = {"url": f"{self.base}/feed.xml?second", "category": "Currency"}
        self.assertEqual(client.post("/api/v1/automation/sources", headers=auth, json=body).status_code, 200)
        self.assertEqual(client.post("/api/v1/automation/sources", headers=auth, json=body).status_code, 400)

        places = client.get("/api/v1/automation/destinations", headers=auth).json()
        self.assertEqual({d["label"] for d in places["destinations"]}, {"Markets", "Stocks"})
        self.assertEqual(client.put("/api/v1/automation/destinations", headers=auth, json={"default": "Stocks"}).status_code, 200)
        self.assertEqual(client.get("/api/v1/automation/destinations", headers=auth).json()["default"], "Stocks")
        self.assertEqual(client.put("/api/v1/automation/destinations", headers=auth, json={"default": "Sports"}).status_code, 400)
        client.put("/api/v1/automation/destinations", headers=auth, json={"default": ""})

        self.settings.set("wf1_publish_status", "draft")
        try:
            item = self.approve_new("mike", "Reliance Industries starts a new polymer recycling unit", "Reliance Industries",
                                    "a new polymer recycling unit has started operating")
            self.run_workflow(collect=False)
        finally:
            self.settings.set("wf1_publish_status", "published")
        slug = f"%-w{item.id}"
        self.assertEqual(self.query("SELECT status FROM news WHERE slug LIKE :s", s=slug)[0][0], "draft", self.item("mike").error)
        actions.publish_draft(item.id, "tester")
        self.assertEqual(self.query("SELECT status FROM news WHERE slug LIKE :s", s=slug)[0][0], "published")
        with self.assertRaises(actions.ActionError):
            actions.publish_draft(item.id, "tester")

    def test_12_expired_key_is_explained_and_nothing_is_lost(self):
        from fastapi.testclient import TestClient
        from app.api import create_app
        item = self.approve_new("november", "Infosys opens a new software delivery centre in Poland", "Infosys",
                                "a software delivery centre has opened in Poland")
        WORLD.expired_key = True
        try:
            summary = self.run_workflow(collect=False)
        finally:
            WORLD.expired_key = False
        held = self.item("november")
        self.assertEqual((held.status, held.ai_attempts), ("wf1_approved", 0), held.error)
        self.assertIn("ai_blocked", summary)
        client = TestClient(create_app())
        token = client.post("/api/v1/auth/login", json={"email": "e2e@example.test", "password": "local-e2e-password"}).json()["token"]
        auth = {"Authorization": f"Bearer {token}"}
        problem = client.get("/api/v1/automation/overview", headers=auth).json()["system"]["ai_error"]
        self.assertEqual((problem["code"], problem["blocking"]), ("key_expired", True), problem)
        tested = client.post("/api/v1/settings/test-ai", headers=auth, json={}).json()
        self.assertTrue(tested["success"], tested)
        self.assertIsNone(client.get("/api/v1/automation/overview", headers=auth).json()["system"]["ai_error"])
        self.run_workflow(collect=False)
        self.assertEqual(self.item("november").status, "wf1_published", self.item("november").error)

    def test_13_filtered_headlines_are_skipped_and_auto_mode_needs_no_approval(self):
        self.settings.set("wf1_approval_mode", "manual")
        WORLD.add("oscar", "Reliance Industries commissions a new green hydrogen pilot plant", "Reliance Industries",
                  "a green hydrogen pilot plant has been commissioned")
        WORLD.add("papa", "Stocks to watch today: Infosys and Tata Motors in focus", "Infosys", "shares to watch today")
        summary = self.run_workflow()
        self.assertGreaterEqual(summary["filtered"], 1, summary)
        skipped = self.item("papa")
        self.assertEqual(skipped.status, "wf1_invalid")
        self.assertIn("Filtered", skipped.error)
        self.assertNotIn("text", skipped.record, "a filtered page is not even fetched")
        self.assertEqual(self.item("oscar").status, "wf1_pending", self.item("oscar").error)
        self.settings.set("wf1_approval_mode", "auto")
        try:
            self.run_workflow(collect=False)
        finally:
            self.settings.set("wf1_approval_mode", "manual")
        self.assertEqual(self.item("oscar").status, "wf1_published", self.item("oscar").error)

    def test_14_same_news_under_another_headline_is_skipped_before_writing(self):
        from app.automation import workflow
        self.settings.set("automation_sources_json", json.dumps([{"id": "local", "name": "Local test feed", "url": f"{self.base}/feed.xml", "category": "Markets"}]))
        before = WORLD.rewrite_calls
        WORLD.add("zulu", "Solar equipment supply contract won by Reliance Industries", "Reliance Industries",
                  "a big contract to supply solar equipment has been landed", extra="The deal is worth Rs 500 crore and covers utility projects.")
        calls = WORLD.embedding_calls
        self.run_workflow()
        item = self.item("zulu")
        self.assertEqual(item.status, "wf1_duplicate", item.error)
        self.assertIn(item.record["duplicate"]["method"].split(" (")[0], ("same summary", "AI confirmed", "wording"), item.record["duplicate"])
        self.assertGreater(WORLD.embedding_calls, calls, "summaries were compared through the embeddings API")
        self.assertEqual(WORLD.rewrite_calls, before, "no writing tokens were spent on a duplicate")

    def test_15_each_website_has_its_own_schedule(self):
        from app.automation import runtime, scheduler, sources, workflow
        scheduler.shutdown()
        runtime.cancel_requested.clear()
        sites = [{"id": "alpha-site", "name": "Alpha", "url": f"{self.base}/feed.xml?a", "interval_minutes": 30},
                 {"id": "beta-site", "name": "Beta", "url": f"{self.base}/feed.xml?b", "interval_minutes": 60},
                 {"id": "gamma-site", "name": "Gamma", "url": f"{self.base}/feed.xml?c"}]
        self.settings.set("automation_sources_json", json.dumps(sites))
        self.settings.set("wf1_enabled", "false")           # jobs exist but do nothing while this test inspects them
        self.settings.set("wf1_interval_minutes", "15")
        scheduler.init()
        try:
            job = lambda sid: scheduler._scheduler.get_job(scheduler.SOURCE_PREFIX + sid)
            minutes = lambda sid: int(job(sid).trigger.interval.total_seconds() // 60)
            self.assertEqual((minutes("alpha-site"), minutes("beta-site"), minutes("gamma-site")), (30, 60, 15))
            beta_next, gamma_next = job("beta-site").next_run_time, job("gamma-site").next_run_time

            sites[0]["interval_minutes"] = 15                 # change one website only
            sources.save(sources.parse_list(sites))
            scheduler.sync_jobs()
            self.assertEqual(minutes("alpha-site"), 15)
            self.assertEqual((job("beta-site").next_run_time, job("gamma-site").next_run_time), (beta_next, gamma_next))
            self.assertEqual((minutes("beta-site"), minutes("gamma-site")), (60, 15))

            sites[1]["enabled"] = False                       # switched off: its job goes, the others stay
            sources.save(sources.parse_list(sites))
            scheduler.sync_jobs()
            self.assertIsNone(job("beta-site"))
            self.assertIsNotNone(job("alpha-site"))
            self.assertEqual(job("gamma-site").next_run_time, gamma_next)

            self.assertEqual(scheduler._scheduler.get_job(scheduler.SOURCE_PREFIX + "alpha-site").max_instances, 1)
            self.assertTrue(runtime.try_source("alpha-site"))   # the same website is never checked twice at once
            self.assertFalse(runtime.try_source("alpha-site"))
            self.assertEqual(workflow.collect_source("alpha-site")["reason"], "already_running")
            runtime.release_source("alpha-site")
            self.assertEqual(scheduler.schedule_info("alpha-site")["running"], False)
        finally:
            scheduler.shutdown()
            runtime.cancel_requested.clear()
            self.settings.set("automation_sources_json", json.dumps(
                [{"id": "local", "name": "Local test feed", "url": f"{self.base}/feed.xml", "category": "Markets"}]))

    def test_16_the_article_is_filed_by_its_content_under_the_websites_own_section_and_subcategory(self):
        from app.automation import categories
        self.query("SELECT 1")
        from sqlalchemy import text
        from app.database import get_db_session
        with get_db_session() as s:                              # a site that files news by section + subcategory
            for number, sub in enumerate(("market", "market", "market", "general", "general", "general")):
                s.execute(text("INSERT INTO news (category_id, title, slug, status, subcategory, created_at, updated_at) "
                               "VALUES (1, 'seed', :slug, 'published', :sub, NOW(), NOW())"),
                          {"slug": f"seed-{sub}-{number}-{time.time_ns()}", "sub": sub})
        categories._cache["at"] = 0
        try:
            self.assertEqual({d.label for d in categories.destinations(refresh=True)}, {"Markets › market", "Markets › general"})
            item = self.approve_new("quebec", "Sensex and Nifty rally as bank shares lead gains in Mumbai trade", "Infosys",
                                    "stock market indices rallied as shares of banks led the gains")
            self.run_workflow(collect=False)
            done = self.item("quebec")
            self.assertEqual(done.status, "wf1_published", done.error)
            row = self.query("SELECT category_id, subcategory FROM news WHERE slug LIKE :s", s=f"%-w{item.id}")[0]
            self.assertEqual(tuple(row), (1, "market"))
            upload = done.record["upload"]
            self.assertEqual((upload["category"], upload["subcategory"], upload["category_method"]), ("Markets › market", "market", "analysis"))
            self.assertEqual(self.query("SELECT category_id FROM auto_generated_news WHERE pdf_id = :i", i=item.id)[0][0], 1)
        finally:
            with get_db_session() as s:
                s.execute(text("DELETE FROM news WHERE title = 'seed'"))
            categories._cache["at"] = 0

    def test_17_delete_one_or_many_with_or_without_the_website_copy(self):
        from fastapi.testclient import TestClient
        from app.api import create_app
        from app.automation import store
        client = TestClient(create_app())
        token = client.post("/api/v1/auth/login", json={"email": "e2e@example.test", "password": "local-e2e-password"}).json()["token"]
        auth = {"Authorization": f"Bearer {token}"}
        first = self.approve_new("romeo", "Infosys expands cloud security practice with new hires", "Infosys", "a cloud security practice is expanding with new hires")
        second = self.approve_new("sierra", "Tata Motors begins export of compact electric hatchback", "Tata Motors", "exports of a compact electric hatchback have begun")
        self.run_workflow(collect=False)
        a, b = self.item("romeo"), self.item("sierra")
        self.assertEqual((a.status, b.status), ("wf1_published", "wf1_published"), (a.error, b.error))
        listed = {i["id"]: i for i in client.get("/api/v1/automation/items?limit=100", headers=auth).json()["items"]}
        self.assertTrue(listed[a.id]["image_file"].startswith("news-"), "the list carries the generated picture")
        self.assertTrue(listed[a.id]["rewritten_title"] and listed[a.id]["summary"] and listed[a.id]["ai_category"] and listed[a.id]["category"])
        picture_a, picture_b = Path(a.local_path), Path(b.local_path)
        slug_a, slug_b = f"%-w{a.id}", f"%-w{b.id}"
        self.assertTrue(self.query("SELECT 1 FROM media WHERE filename = :f", f=picture_a.name))

        # everything removed, website copy included
        done = client.post("/api/v1/automation/items/delete", headers=auth, json={"ids": [a.id], "remove_from_website": True}).json()
        self.assertEqual((done["deleted"], done["website_removed"], done["errors"]), (1, 1, []), done)
        self.assertEqual(self.query("SELECT COUNT(*) FROM news WHERE slug LIKE :s", s=slug_a)[0][0], 0)
        self.assertEqual(self.query("SELECT COUNT(*) FROM auto_generated_news WHERE pdf_id = :i", i=a.id)[0][0], 0)
        self.assertFalse(self.query("SELECT 1 FROM media WHERE filename = :f", f=picture_a.name))
        self.assertFalse(picture_a.exists(), "the image file is deleted")
        gone = store.get(a.id)
        self.assertEqual(gone.status, "wf1_deleted")
        self.assertNotIn("body", json.dumps(gone.record), "the article text is gone; only a small record stays")
        self.assertNotIn(a.id, [i["id"] for i in client.get("/api/v1/automation/items?limit=100", headers=auth).json()["items"]])
        self.assertEqual(client.post("/api/v1/automation/items/delete", headers=auth, json={"ids": [a.id]}).json()["deleted"], 0, "no second delete")

        # kept on the website when asked; many at once; unknown ids are reported, not fatal
        done = client.post("/api/v1/automation/items/delete", headers=auth,
                           json={"ids": [b.id, 999999], "remove_from_website": False}).json()
        self.assertEqual((done["deleted"], done["website_removed"], len(done["errors"])), (1, 0, 1), done)
        self.assertEqual(self.query("SELECT COUNT(*) FROM news WHERE slug LIKE :s", s=slug_b)[0][0], 1, "the website copy stays")
        self.assertTrue(picture_b.exists(), "an image the website still shows is kept")
        self.assertEqual(store.get(b.id).status, "wf1_deleted")

        # a deleted story is not collected again
        summary = self.run_workflow()
        self.assertEqual(summary["new"], 0, summary)
        self.assertEqual(store.get(a.id).status, "wf1_deleted")
        self.assertEqual(client.post("/api/v1/automation/items/delete", headers={}, json={"ids": [b.id]}).status_code, 401)

    def test_18_approved_articles_are_finished_with_image_even_when_the_scheduler_is_stopped(self):
        from app.automation import actions, scheduler
        self.settings.set("wf1_approval_mode", "manual")
        WORLD.add("tango", "Infosys signs a new agreement with a European airline group", "Infosys",
                  "a new agreement with a European airline group has been signed")
        WORLD.add("uniform", "Tata Motors opens a service centre network in three new cities", "Tata Motors",
                  "a service centre network has opened in three new cities")
        self.run_workflow()
        self.assertEqual((self.item("tango").status, self.item("uniform").status), ("wf1_pending", "wf1_pending"))
        actions.approve(self.item("tango").id, "tester")          # a person approved this one only
        self.settings.set("wf1_enabled", "false")                 # scheduler stopped
        self.settings.set("wf1_approval_mode", "auto")            # even in auto mode, a stopped scheduler approves nothing
        try:
            scheduler._tick()                                     # the writing job
        finally:
            self.settings.set("wf1_approval_mode", "manual")
        done = self.item("tango")
        self.assertEqual(done.status, "wf1_published", done.error)
        self.assertTrue(Path(done.local_path).is_file(), "the image is made for an approved article")
        self.assertEqual(done.record["steps"]["image"]["state"], "done")
        self.assertEqual(self.item("uniform").status, "wf1_pending", "nothing new is approved or collected while stopped")

    def test_10_javascript_rendered_site_through_playwright(self):
        try:
            import playwright  # noqa: F401
        except ImportError:
            self.skipTest("playwright is not installed")
        from app.automation import store
        self.settings.set("wf1_browser_mode", "auto")
        self.settings.set("wf1_browser_channel", BROWSER_CHANNEL)
        self.settings.set("automation_sources_json", json.dumps(
            [{"id": "js", "name": "Local JS site", "url": f"{self.base}/js-listing", "kind": "html"}]))
        summary = self.run_workflow()
        self.assertNotIn("browser", summary, summary)
        _, items = store.listing(source_id="js")
        self.assertEqual(len(items), 1, summary)
        self.assertEqual(items[0].record["via"], "browser")
        self.assertIn("battery plant", items[0].record["text"])
        self.assertEqual(items[0].status, "wf1_pending", items[0].error)


if __name__ == "__main__":
    unittest.main(verbosity=2)

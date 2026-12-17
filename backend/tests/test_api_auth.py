"""
Every API route needs a login except /auth/login and the bare /health probe.
No database or network is used: requests without a token are rejected first.

    cd backend && python -m pytest tests/test_api_auth.py -q
"""

import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.api import create_app, routes
from app.api.automation_routes import router as automation_router

PUBLIC = {"/api/v1/auth/login", "/api/v1/health"}


def _needs_login(dependant) -> bool:
    return any(d.call is routes.require_auth or _needs_login(d) for d in dependant.dependencies)


class ApiAuthTests(unittest.TestCase):
    def test_only_login_and_health_are_public(self):
        every = [r for router in (routes.router, automation_router) for r in router.routes]
        self.assertGreater(len(every), 30)
        self.assertEqual({r.path for r in every if not _needs_login(r.dependant)}, PUBLIC)

    def test_reads_reject_anonymous_requests(self):
        client = TestClient(create_app())     # no context manager: the scheduler is not started
        for path in ("/settings", "/auth/me", "/automation/overview", "/automation/items", "/automation/items/1",
                     "/automation/sources", "/automation/destinations", "/automation/config", "/automation/logs"):
            with self.subTest(path=path):
                self.assertEqual(client.get(f"/api/v1{path}").status_code, 401)

    def test_health_probe_reveals_nothing_about_the_workflow(self):
        client = TestClient(create_app())
        with patch.object(routes, "check_db_connection", return_value=True):
            body = client.get("/api/v1/health").json()
        self.assertEqual(set(body), {"status", "database", "timestamp"})

    def test_old_filing_pipeline_endpoints_are_gone(self):
        client = TestClient(create_app())
        for path in ("/pdfs", "/stats", "/scheduler/status", "/retry-queue", "/duplicates", "/articles", "/logs"):
            with self.subTest(path=path):
                self.assertEqual(client.get(f"/api/v1{path}").status_code, 404)


if __name__ == "__main__":
    unittest.main()

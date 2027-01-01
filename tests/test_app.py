"""Automated unit and integration tests for Code Doctor Phase 2."""

import json
import unittest
from unittest.mock import MagicMock, patch

from app import create_app
from models import db


class CodeDoctorTestCase(unittest.TestCase):
    def setUp(self):
        self.app = create_app(
            {
                "TESTING": True,
                "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
                "SECRET_KEY": "test-secret-key",
                "SESSION_COOKIE_SECURE": False,
                "GROQ_API_KEY": "",
                "DEMO_ENABLED": True,
            }
        )
        self.client = self.app.test_client()

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.drop_all()

    def register(self, name="Alice Dev", email="alice@example.com", password="Password#123"):
        return self.client.post(
            "/api/auth/register",
            json={"full_name": name, "email": email, "password": password},
        )

    def test_health_and_bootstrap(self):
        h = self.client.get("/api/health")
        self.assertEqual(h.status_code, 200)
        self.assertEqual(h.get_json()["db_backend"], "sqlite")
        b = self.client.get("/api/bootstrap")
        self.assertEqual(b.status_code, 200)
        data = b.get_json()
        self.assertIsNone(data["user"])
        self.assertEqual(len(data["languages"]), 6)

    def test_guest_analyze_python_ast_ignores_comments(self):
        code = '# x == None should not trigger AST warning\nvalue = "eval(1)"\nx = 10\nif x is None:\n    pass\n'
        r = self.client.post("/api/analyze", json={"code": code, "language": "Python"})
        self.assertEqual(r.status_code, 200)
        body = r.get_json()
        self.assertFalse(body["saved"])
        self.assertEqual(body["score"], 100)
        self.assertEqual(len(body["findings"]), 0)

    def test_python_ast_detects_real_issues(self):
        code = (
            "from math import *\n"
            "def average(scores=[]):\n"
            "    unused = 42\n"
            "    if scores == None:\n"
            "        return 0\n"
            "    return sum(scores) / len(scores)\n"
        )
        r = self.client.post("/api/analyze", json={"code": code, "language": "Python"})
        self.assertEqual(r.status_code, 200)
        codes = {f["rule_code"] for f in r.get_json()["findings"]}
        self.assertIn("PY_AST_WILDCARD_IMPORT", codes)
        self.assertIn("PY_AST_MUTABLE_DEFAULT", codes)
        self.assertIn("PY_AST_UNUSED_VAR", codes)
        self.assertIn("PY_AST_COMPARE_NONE", codes)
        # Note: scores is checked via `if scores == None:`, so len-guard sees `scores` inside `If`.
        self.assertLess(r.get_json()["score"], 100)

    def test_python_ast_syntax_error(self):
        r = self.client.post("/api/analyze", json={"code": "def broken(\n    pass", "language": "Python"})
        self.assertEqual(r.status_code, 200)
        body = r.get_json()
        self.assertEqual(body["error_count"], 1)
        self.assertEqual(body["findings"][0]["source"], "ast")
        self.assertEqual(body["score"], 85)

    def test_auth_and_demo_account(self):
        self.assertEqual(self.client.get("/api/snippets").status_code, 401)
        self.assertEqual(self.client.post("/api/auth/demo").status_code, 200)
        dash = self.client.get("/api/dashboard")
        self.assertEqual(dash.status_code, 200)
        self.assertGreaterEqual(dash.get_json()["total_snippets"], 4)
        self.client.post("/api/auth/logout")
        self.assertEqual(self.client.get("/api/dashboard").status_code, 401)

    def test_snippets_full_crud_and_ownership(self):
        self.assertEqual(self.register().status_code, 201)

        # Create
        created = self.client.post(
            "/api/snippets",
            json={
                "title": "Sum Helper",
                "language": "Python",
                "category": "Lab",
                "description": "Initial version",
                "source_code": "def add(a, b):\n    return a + b\n",
            },
        )
        self.assertEqual(created.status_code, 201)
        sid = created.get_json()["snippet"]["id"]

        # Read + search
        listed = self.client.get("/api/snippets?q=Sum")
        self.assertEqual(len(listed.get_json()["snippets"]), 1)

        # Update
        updated = self.client.put(
            f"/api/snippets/{sid}",
            json={"title": "Add Helper", "description": "Updated"},
        )
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(updated.get_json()["snippet"]["title"], "Add Helper")

        # Another user cannot read or delete Alice's snippet
        self.client.post("/api/auth/logout")
        self.register("Bob", "bob@example.com", "Password#456")
        self.assertEqual(self.client.get(f"/api/snippets/{sid}").status_code, 404)
        self.assertEqual(self.client.delete(f"/api/snippets/{sid}").status_code, 404)

        # Back to Alice -> Delete
        self.client.post("/api/auth/logout")
        self.client.post("/api/auth/login", json={"email": "alice@example.com", "password": "Password#123"})
        self.assertEqual(self.client.delete(f"/api/snippets/{sid}").status_code, 200)
        self.assertEqual(self.client.get(f"/api/snippets/{sid}").status_code, 404)

    def test_history_compare_findings_and_report(self):
        self.register()
        r1 = self.client.post(
            "/api/analyze",
            json={"code": "def avg(s):\n    return sum(s) / len(s)\n", "language": "Python", "title": "Run 1"},
        ).get_json()
        r2 = self.client.post(
            "/api/analyze",
            json={
                "code": "def avg(s):\n    if not s:\n        return 0\n    return sum(s) / len(s)\n",
                "language": "Python",
                "title": "Run 2",
            },
        ).get_json()
        self.assertEqual(r1["score"], 95)
        self.assertEqual(r2["score"], 100)

        # Update finding status
        fid = r1["findings"][0]["id"]
        patched = self.client.patch(f"/api/findings/{fid}", json={"status": "resolved"})
        self.assertEqual(patched.status_code, 200)
        self.assertEqual(patched.get_json()["finding"]["status"], "resolved")

        # Update analysis note
        note_res = self.client.patch(f"/api/analyses/{r1['id']}", json={"notes": "Fixed in Run 2"})
        self.assertEqual(note_res.status_code, 200)
        self.assertEqual(note_res.get_json()["analysis"]["notes"], "Fixed in Run 2")

        # Compare
        cmp_res = self.client.get(f"/api/analyses/compare?left={r1['id']}&right={r2['id']}")
        self.assertEqual(cmp_res.status_code, 200)
        cmp_data = cmp_res.get_json()
        self.assertEqual(cmp_data["score_delta"], 5)
        self.assertEqual(cmp_data["issue_delta"], -1)
        self.assertTrue(any(line.startswith("+    if not s:") for line in cmp_data["diff"]))

        # Printable white-background HTML report
        rep = self.client.get(f"/reports/{r1['id']}")
        self.assertEqual(rep.status_code, 200)
        self.assertIn(b"Code Doctor", rep.data)
        self.assertIn(b"Fixed in Run 2", rep.data)

        # Delete single run
        self.assertEqual(self.client.delete(f"/api/analyses/{r1['id']}").status_code, 200)
        self.assertEqual(len(self.client.get("/api/analyses").get_json()["analyses"]), 1)

    def test_custom_rules_crud_and_regex_safety(self):
        self.register()

        # Unsafe nested quantifier blocked
        bad = self.client.post(
            "/api/rules",
            json={
                "title": "Bad ReDoS",
                "language": "Python",
                "severity": "warning",
                "pattern": "(a+)+",
                "message": "Should be rejected by validator.",
            },
        )
        self.assertEqual(bad.status_code, 400)

        # Create valid custom rule
        ok = self.client.post(
            "/api/rules",
            json={
                "title": "Avoid print debug",
                "language": "Python",
                "severity": "idea",
                "penalty_points": 3,
                "pattern": r"\bprint\s*\(",
                "message": "Use logging instead of print().",
            },
        )
        self.assertEqual(ok.status_code, 201)
        rid = ok.get_json()["rule"]["id"]

        # Test pattern helper
        t = self.client.post("/api/rules/test", json={"pattern": r"\bprint\s*\(", "sample": "x=1\nprint(x)"})
        self.assertEqual(t.get_json()["matched_lines"], [2])

        # Verify custom rule fires during analyze
        res = self.client.post("/api/analyze", json={"code": "print('hi')\n", "language": "Python"}).get_json()
        self.assertEqual(res["score"], 97)

        # Disable -> no longer fires
        self.assertEqual(self.client.patch(f"/api/rules/{rid}/toggle").status_code, 200)
        res2 = self.client.post("/api/analyze", json={"code": "print('hi')\n", "language": "Python"}).get_json()
        self.assertEqual(res2["score"], 100)

        # Delete custom rule
        self.assertEqual(self.client.delete(f"/api/rules/{rid}").status_code, 200)

    def test_ai_review_graceful_fallback_without_key(self):
        self.register()
        res = self.client.post("/api/analyze-ai", json={"code": "x = 1\n", "language": "Python"})
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        self.assertTrue(body["saved"])
        self.assertEqual(body["engine"], "static")
        self.assertIn("GROQ_API_KEY", body["ai_error"])

    def test_ai_review_with_mocked_groq(self):
        self.app.config["GROQ_API_KEY"] = "gsk_mock_key_for_test"
        self.register()
        fake_resp = MagicMock()
        fake_resp.status_code = 200
        fake_resp.json.return_value = {
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "summary": "Overall clean snippet with one edge case.",
                                "issues": [
                                    {
                                        "line": 2,
                                        "severity": "warning",
                                        "title": "Check negative values",
                                        "message": "Negative inputs are not validated.",
                                        "suggestion": "Raise ValueError if n < 0.",
                                    }
                                ],
                            }
                        )
                    }
                }
            ]
        }
        with patch("analyzer.requests.post", return_value=fake_resp):
            res = self.client.post("/api/analyze-ai", json={"code": "def f(n):\n    return n * 2\n", "language": "Python"})
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        self.assertEqual(body["engine"], "hybrid")
        self.assertEqual(body["ai_issue_count"], 1)
        self.assertEqual(body["ai_summary"], "Overall clean snippet with one edge case.")
        self.assertEqual(body["findings"][0]["source"], "ai")
        self.assertEqual(body["score"], 95)


if __name__ == "__main__":
    unittest.main()

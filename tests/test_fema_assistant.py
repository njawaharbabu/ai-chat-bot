"""Automated integration tests for the NRI India Desk FEMA Assistant."""

import os
import tempfile
import unittest

# Configure isolated test DB before importing app modules
_TEST_DB_DIR = tempfile.mkdtemp(prefix="nri_desk_test_")
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(_TEST_DB_DIR, 'test_nri_desk.db')}"
os.environ["LLM_PROVIDER"] = "mock"

from fastapi.testclient import TestClient  # noqa: E402

from app.db import init_db  # noqa: E402
from app.main import create_app  # noqa: E402


class TestFemaAssistant(unittest.TestCase):
    """End-to-end verification of FEMA rules, guardrails, allowance, and UI endpoints."""

    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(create_app())

    def test_health_and_ui_endpoints(self):
        health = self.client.get("/health")
        self.assertEqual(health.status_code, 200)
        body = health.json()
        self.assertEqual(body["status"], "ok")
        self.assertIn("rule_version", body)

        ui = self.client.get("/")
        self.assertEqual(ui.status_code, 200)
        self.assertIn("NRI India Desk", ui.text)

        widget = self.client.get("/widget.js")
        self.assertEqual(widget.status_code, 200)
        self.assertIn("FEMA Assistant", widget.text)

    def test_consent_guardrail_blocks_unconsented_session(self):
        sess = self.client.post(
            "/api/v1/sessions",
            json={"user_name": "Test User", "consent_granted": False},
        ).json()
        sid = sess["session_id"]

        chat_resp = self.client.post(
            "/api/v1/chat",
            json={"session_id": sid, "message": "Check my NRO repatriation limit"},
        )
        self.assertEqual(chat_resp.status_code, 200)
        data = chat_resp.json()
        self.assertEqual(data["intent"], "guardrail_block")
        self.assertIn("consent_required", data["guardrail_flags"])

        esc_resp = self.client.post(
            "/api/v1/fema/escalate",
            json={"session_id": sid, "question_or_summary": "Need advocate advice"},
        )
        self.assertEqual(esc_resp.status_code, 403)

    def test_pii_masking_and_efiling_password_block(self):
        sess = self.client.post("/api/v1/sessions", json={"consent_granted": True}).json()
        sid = sess["session_id"]

        # Mask PAN & Aadhaar in persisted chat history
        resp = self.client.post(
            "/api/v1/chat",
            json={
                "session_id": sid,
                "message": "My PAN is ABCDE1234F and Aadhaar 1234 5678 9012, check my NRO account",
            },
        )
        self.assertEqual(resp.status_code, 200)
        self.assertIn("masked_pan", resp.json()["guardrail_flags"])
        self.assertIn("masked_aadhaar", resp.json()["guardrail_flags"])

        history = self.client.get(f"/api/v1/sessions/{sid}").json()["messages"]
        user_msg = history[0]["content"]
        self.assertNotIn("ABCDE1234F", user_msg)
        self.assertNotIn("1234 5678 9012", user_msg)

        # Block Income Tax e-filing password
        pw_resp = self.client.post(
            "/api/v1/chat",
            json={"session_id": sid, "message": "Here is my income tax e-filing password: secret123"},
        ).json()
        self.assertEqual(pw_resp["intent"], "guardrail_block")
        self.assertIn("blocked_efiling_password", pw_resp["guardrail_flags"])

    def test_fema_health_check_and_repatriation_planner(self):
        sess = self.client.post("/api/v1/sessions", json={"consent_granted": True}).json()
        sid = sess["session_id"]

        # Structured D2 health check
        hc = self.client.post(
            "/api/v1/fema/health-check",
            json={
                "session_id": sid,
                "has_resident_savings": True,
                "has_india_property": True,
                "india_days_current_fy": 130,
            },
        )
        self.assertEqual(hc.status_code, 200)
        hc_data = hc.json()
        self.assertEqual(hc_data["preliminary_status"], "needs_attention")
        self.assertTrue(hc_data["requires_advocate_review"])
        self.assertTrue(any("redesignate" in f.lower() for f in hc_data["findings"]))

        # Chat repatriation check (D4-D5)
        rep_chat = self.client.post(
            "/api/v1/chat",
            json={
                "session_id": sid,
                "message": "I want to repatriate INR 50 lakhs from sale of property to UAE",
            },
        )
        self.assertEqual(rep_chat.status_code, 200)
        rep_data = rep_chat.json()
        self.assertEqual(rep_data["intent"], "repatriation_planner")
        self.assertGreaterEqual(len(rep_data["checklist"]), 4)
        self.assertIn("never holds", rep_data["reply"].lower())

    def test_investment_precheck_guardrail(self):
        sess = self.client.post("/api/v1/sessions", json={"consent_granted": True}).json()
        sid = sess["session_id"]

        resp = self.client.post(
            "/api/v1/chat",
            json={"session_id": sid, "message": "Which stock should I buy in India?"},
        ).json()
        self.assertIn("blocked_investment_advice", resp["guardrail_flags"])
        self.assertIn("not recommend specific", resp["reply"].lower())

        agri = self.client.post(
            "/api/v1/fema/investment-precheck",
            json={"session_id": sid, "asset_category": "agricultural_plantation_farmhouse"},
        ).json()
        self.assertEqual(agri["eligibility_signal"], "restricted_or_requires_rbi_approval")

    def test_advocate_escalation_and_allowance_limit(self):
        sess = self.client.post(
            "/api/v1/sessions",
            json={"consent_granted": True, "annual_query_limit": 2},
        ).json()
        sid = sess["session_id"]
        self.assertEqual(sess["allowance"]["remaining"], 2)

        r1 = self.client.post(
            "/api/v1/fema/escalate",
            json={"session_id": sid, "question_or_summary": "Need review of property sale repatriation pack"},
        )
        self.assertEqual(r1.status_code, 200)
        self.assertTrue(r1.json()["case_id"].startswith("FEMA-"))
        self.assertEqual(r1.json()["allowance"]["remaining"], 1)

        r2 = self.client.post(
            "/api/v1/fema/escalate",
            json={"session_id": sid, "question_or_summary": "Urgent bank query on Form 15CB", "urgency": "urgent"},
        )
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.json()["allowance"]["remaining"], 0)

        # Third escalation exceeds allowance -> HTTP 402
        r3 = self.client.post(
            "/api/v1/fema/escalate",
            json={"session_id": sid, "question_or_summary": "One more question"},
        )
        self.assertEqual(r3.status_code, 402)


if __name__ == "__main__":
    unittest.main()

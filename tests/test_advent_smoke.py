from unittest.mock import Mock, patch
from datetime import datetime
import unittest

import autoadvent.organizers.smoke as smoke
from autoadvent.explore import BERLIN


class RealSmokeTest(unittest.TestCase):
    def route(self, body):
        route = Mock()
        req = route.request
        req.url = smoke.ENDPOINT
        req.method = "POST"
        req.post_data = body
        req.is_navigation_request.return_value = True
        response = route.fetch.return_value
        response.status = 200
        response.headers = {"content-type": "text/html"}
        response.body.return_value = b"Vielen Dank f\xc3\xbcr Ihre Teilnahme"
        return route

    @patch("autoadvent.organizers.smoke.now", return_value=datetime(2026, 12, 1, 12, tzinfo=BERLIN))
    def test_one_post_with_exact_payload(self, clock):
        guard = smoke.SinglePost()
        guard.expected = {"email": "fixture@example.invalid"}
        guard.private = True
        guard.claim_key = Mock(return_value=True)
        changed = self.route("email=fixture%40example.invalid&newsletter=1")
        guard(changed)
        changed.fetch.assert_not_called()
        guard.claim_key.assert_not_called()
        route = self.route("email=fixture%40example.invalid")
        guard(route)
        guard(route)
        guard.claim_key.assert_called_once()
        route.fetch.assert_called_once_with(max_redirects=0, max_retries=0, timeout=20000)
        self.assertTrue(guard.sent)
        self.assertTrue(guard.confirmed)

    @patch("autoadvent.organizers.smoke.now", return_value=datetime(2026, 12, 1, 12, tzinfo=BERLIN))
    def test_receipt_requiring_email_keeps_duplicate_lock(self, clock):
        guard = smoke.SinglePost()
        guard.private = True
        guard.expected = {"answer": "b"}
        guard.claim_key = lambda: True
        route = self.route("answer=b")
        route.fetch.return_value.body.return_value = ("Vielen Dank für Ihre Teilnahme. "
            "Bitte bestätigen Sie Ihre Teilnahme per E-Mail.").encode()
        guard(route)
        self.assertTrue(guard.sent)
        self.assertTrue(guard.email_required)
        self.assertFalse(guard.confirmed)

    @patch("autoadvent.organizers.smoke.now", return_value=datetime(2026, 12, 1, 12, tzinfo=BERLIN))
    def test_receipt_redirect_never_forwards_post(self, clock):
        guard = smoke.SinglePost()
        guard.private = True
        guard.expected = {"answer": "b"}
        guard.claim_key = lambda: True
        route = self.route("answer=b")
        route.fetch.return_value.status = 307
        route.fetch.return_value.headers = {"location": "https://other.invalid/post"}
        guard(route)
        self.assertTrue(guard.sent)
        self.assertFalse(guard.confirmed)
        route.request.frame.page.context.request.get.assert_not_called()
        with self.assertRaises(smoke.SmokeHold):
            smoke.receipt_destination("https://other.invalid/fragen")

    def test_unknown_permission_does_not_veto_supported_method(self):
        from autoadvent.main import classify
        fields = ("conditions", "entry_frequency", "entry_mode", "deadline_at")
        row = dict(verdict="worth_entering", prize="Prize", entry_url="https://example.org/form",
                   deadline_at="2026-12-01T22:00:00+01:00", entry_key="demo", entry_mode="web_form",
                   entry_effort="low", evidence=[{"field": k, "quote": "Fixture"} for k in fields],
                   automation_permission="unknown")
        at = datetime(2026, 12, 1, 9, tzinfo=BERLIN)
        self.assertEqual(classify(row, "2026-12-01", False, at, object())[0], "candidate")
        row["automation_permission"] = "prohibited"
        self.assertEqual(classify(row, "2026-12-01", False, at, object())[0], "candidate")

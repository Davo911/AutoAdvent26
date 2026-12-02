from contextlib import closing, nullcontext
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

import autoadvent.organizers.aida as aida
from autoadvent.main import DEFAULT_PROFILE, ledger_states, store


class AidaWorkflowTest(unittest.TestCase):
    def test_window_and_door_identity(self):
        at = datetime(2026, 12, 4, 14, tzinfo=aida.BERLIN)
        row = dict(giveaway_id=aida.ID, source_url=aida.CAMPAIGN, entry_url=aida.PAGE, verdict="needs_review",
                   entry_key=None, automation_permission="unknown")
        report = dict(run_date="2026-12-04", entries=[row])
        self.assertTrue(aida.inventory_ok(report, set(), at))
        self.assertFalse(aida.inventory_ok(report, {aida.ID}, at))
        self.assertFalse(aida.inventory_ok(report, set(), aida.END))
        self.assertEqual(aida.approval(DEFAULT_PROFILE)["entry_key"], aida.ID + ":2026-12-01")

    def test_real_request_guard_and_durable_outcomes(self):
        for redirected, receipt, outcome in ((False, "Vielen Dank für Ihre Teilnahme!", "confirmed"),
                                             (False, "Startseite", "uncertain"), (True, "Startseite", "uncertain")):
            with self.subTest(redirected=redirected, outcome=outcome), TemporaryDirectory() as d:
                path = Path(d) / "ledger"
                gate = aida.AidaRequests()
                gate.private = True
                route = Mock()
                req = route.request
                req.method, req.url = "POST", aida.ENDPOINT
                req.frame.url, req.frame.parent_frame = aida.PAGE, None
                route.fetch.return_value.status = 307 if redirected else 200
                gate(route)
                route.abort.assert_called_once()
                route.fetch.assert_not_called()
                page, form = Mock(), Mock()
                page.url = aida.PAGE
                page.expect_response.return_value = nullcontext()
                page.locator.return_value.inner_text.side_effect = ["Gewinnspielfrage", receipt]
                form.get_by_role.return_value.click.side_effect = lambda **kw: gate(route)
                with closing(store(path)) as db:
                    aida.submit_once(page, form, gate, db, DEFAULT_PROFILE, lambda: True)
                    gate(route)
                    self.assertEqual(ledger_states(path, DEFAULT_PROFILE)[aida.KEY], outcome)
                    second = aida.AidaRequests()
                    second.private = True
                    second.claim = lambda: aida.claim(db, DEFAULT_PROFILE, aida.KEY)
                    second(route)
                    self.assertFalse(second.sent)
                route.fetch.assert_called_once_with(max_redirects=0, max_retries=0, timeout=25000)

    def test_unapproved_or_changed_recipient_never_sends(self):
        guard = aida.AidaRequests()
        guard.private = True
        guard.claim = Mock(return_value=True)
        route = Mock()
        route.request.method, route.request.url = "POST", "https://different.invalid/entry"
        guard(route)
        route.abort.assert_called_once()
        guard.claim.assert_not_called()
        route.fetch.assert_not_called()

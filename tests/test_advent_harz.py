from datetime import date, datetime
import unittest
from unittest.mock import Mock, patch

import autoadvent.organizers.harz as harz

DAY = "2026-12-01"
TERMS = harz.CAMPAIGN + "teilnahmebedingungen"
from autoadvent.main import current_workflows


class HarzTest(unittest.TestCase):
    def setUp(self):
        self.row = dict(giveaway_id=harz.IDENT, organizer="Harz", source_url=harz.CAMPAIGN,
                        entry_url=TERMS, entry_key=None, deadline_at=None, verdict="needs_review",
                        automation_permission="unknown")
        self.report = dict(entries=[self.row], run_date=DAY)
        steps = [dict(kind=k, instruction="Public step", source_url=TERMS, quote="evidence")
                 for k in ("open_door", "answer_question", "submit_entry")]
        self.doc = dict(giveaway_id=harz.IDENT, organizer="Harz", campaign_url=harz.CAMPAIGN,
                        entry_url=TERMS, status="documented", steps=steps)
        self.book = dict(schema_version=1, run_date=DAY, workflows={harz.IDENT: self.doc})
        clock = patch.object(harz, "now", return_value=datetime.fromisoformat("2026-12-01T10:00:00+01:00"))
        clock.start()
        self.addCleanup(clock.stop)

    def test_only_matching_current_docs_join(self):
        self.assertIn(harz.IDENT, current_workflows(self.book, self.report, set()))
        self.assertFalse(current_workflows(self.book, self.report, {harz.IDENT}))
        self.assertFalse(current_workflows(dict(self.book, run_date="2026-12-02"), self.report, set()))
        self.doc["campaign_url"] = "https://example.org"
        self.assertFalse(current_workflows(self.book, self.report, set()))

    def test_duplicate_campaign_and_daily_keys_block(self):
        for key in (harz.IDENT, harz.IDENT + ":" + DAY):
            with self.assertRaises(harz.SmokeHold):
                harz.check_document(self.report, self.doc, "profile", {key: "uncertain"})

    def test_one_native_submission_matching_payload_and_recipient(self):
        guard = harz.OneEntry(harz.CAMPAIGN, date.fromisoformat(DAY))
        guard.private = True
        guard.expected = dict(doorSlug="01", acceptTerms=True, termsVersion="2026", optionId="choice", email="fixture@example.invalid")
        guard.reserve = Mock(return_value=True)
        route = Mock()
        req = route.request
        req.method, req.frame.url, req.url = "POST", guard.door, guard.endpoint
        req.post_data_json = dict(guard.expected, acceptTerms=False)
        guard(route)
        req.post_data_json = guard.expected
        req.url = harz.CAMPAIGN
        guard(route)
        guard.reserve.assert_not_called()
        req.url = guard.endpoint
        response = route.fetch.return_value
        response.status, response.headers = 200, {}
        guard(route)
        guard(route)
        guard.reserve.assert_called_once_with()
        route.fetch.assert_called_once_with(max_redirects=0, max_retries=0, timeout=20000)
        route.fulfill.assert_called_once_with(response=response)
        self.assertEqual(route.abort.call_count, 3)

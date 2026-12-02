import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from autoadvent.workflow import document_workflows, steps_from


class WorkflowDocumentationTest(unittest.TestCase):
    def test_only_cited_actions_survive_and_widget_is_always_a_handoff(self):
        ev = [dict(url="https://example.org/form", text="reCAPTCHA"), dict(url="https://example.org/form", text="Absenden")]
        steps = steps_from(ev, [dict(kind="submit_entry", source=0, quote="reCAPTCHA"),
                                dict(kind="submit_entry", source=1, quote="Absenden"),
                                dict(kind="click_everywhere", source=1, quote="Absenden"),
                                dict(kind="confirm_email", source=0, quote="Made up")])
        self.assertEqual([s["browser_action"] for s in steps], ["human_handoff", "click_button"])
        self.assertEqual(steps_from(ev, [])[0]["kind"], "human_verification")

    def test_site_selection_pending_and_fixture_never_uses_network(self):
        rows = [dict(giveaway_id=k, organizer=k, source_url="https://example.org", entry_url=None,
                     verdict="needs_review", evidence=[dict(url="https://example.org", quote="Kontaktformular Absenden")])
                for k in ("one", "two", "three")]
        report = dict(entries=rows, run_date="2026-12-01", reassessment_queue=[{"giveaway_id":"two"}], fixture_run=True)
        with TemporaryDirectory() as d:
            path = Path(d) / "workflows.json"
            args = SimpleNamespace(workflows=path, fixture=None, collect_only=False, site=["one"])
            with patch("autoadvent.workflow.call_model", side_effect=AssertionError), patch("autoadvent.workflow.fetch", side_effect=AssertionError):
                document_workflows(report, args)
                docs = json.loads(path.read_text())["workflows"]
                self.assertEqual(docs["two"]["status"], "needs_reassessment")
                self.assertEqual(docs["three"]["status"], "not_inspected")
                args.site = ["three"]
                document_workflows(report, args)
                self.assertEqual(docs["one"], json.loads(path.read_text())["workflows"]["one"])

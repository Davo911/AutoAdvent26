from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta
import json
from pathlib import Path
import tempfile
from threading import Barrier
import unittest
from unittest.mock import Mock, patch

import autoadvent.explore as explore
import autoadvent.main as main
from autoadvent.entry import (Checkbox, ChoiceQuiz, MissingFields, email_step_on_receipt, new_profile_field,
                          quiz_choice, require_profile)


class FixtureOrganizer:
    """An in-memory organizer with a fixed, independently registered recipient."""
    campaign_url = "https://example.org/current"
    form_url = "https://example.org/current"
    endpoint = "https://example.org/fixture/submit"
    fields = ("email",)

    def __init__(self, door):
        self.door = door

    def inspect(self):
        return self.door

    def prepare(self, profile, door):
        if profile["country_code"] != "DE":
            raise ValueError("Ineligible")
        return {"email": profile["email"]}

    def still_current(self, door):
        return self.door == door

    def valid_receipt(self, status, body, door):
        return status == 201 and json.loads(body) == {"received": door.entry_key}


class WorkflowTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ledger = self.root / "ledger.sqlite3"
        dataset = json.loads(Path("tests/fixtures/screening.json").read_text())
        self.at = datetime.fromisoformat(dataset["as_of"])
        case = dataset["cases"][0]
        self.row = explore.screen((case["name"], case["url"]), self.at, {}, {}, case, self.root)[0]
        self.row["automation_permission"] = "allowed"
        self.row["evidence"].append({"field": "automation_permission", "url": case["url"],
                                     "quote": "Automated entries are explicitly permitted through the fixture endpoint."})
        self.day = self.at.date().isoformat()
        self.report = dict(entries=[self.row], schema_version=1, timezone="Europe/Berlin",
                           generated_at=self.at.isoformat(), run_date=self.day)
        deadline = datetime.fromisoformat(self.row["deadline_at"])
        self.adapter = FixtureOrganizer(main.VerifiedDoor(
            self.row["entry_key"], case["url"], FixtureOrganizer.endpoint, FixtureOrganizer.fields,
            self.row["prize"], tuple(self.row["requirements"]), self.at.replace(hour=0, minute=0),
            deadline, True, True, b"fixture blank-form image"))
        self.profile = main.DEFAULT_PROFILE
        self.approval = dict(profile_id=self.profile, entry_key=self.row["entry_key"],
                             endpoint=self.adapter.endpoint, fields=["email"])
        self.transport = Mock(return_value=(201, json.dumps({"received": self.row["entry_key"]}).encode()))
        self.profile_loader = Mock(return_value={"email": "test@example.invalid", "country_code": "DE"})
        self.review = Mock(return_value=True)

    def run_entry(self, **kw):
        with closing(main.store(self.ledger)) as db:
            return main.execute(self.row, self.day, False, self.profile, self.approval, self.adapter, db,
                                self.profile_loader, self.review, clock=lambda: self.at,
                                transport=self.transport, **kw)

    def test_plan_contract_and_manual_priority(self):
        def outcome():
            return main.make_plan(self.report, self.profile, {}, self.at)["entries"][0]
        self.assertEqual(outcome()["manual_action"], "open_entry_page")
        self.report["reassessment_queue"] = [{"giveaway_id": self.row["giveaway_id"]}]
        self.assertEqual(outcome()["manual_action"], "reassess_source")
        self.report["run_date"] = "2026-11-30"
        self.assertEqual(outcome()["outcome"], "skipped")
        self.report["run_date"] = self.day
        self.row["deadline_at"] = (self.at - timedelta(seconds=1)).isoformat()
        self.assertEqual(outcome()["outcome"], "expired")
        self.report["entries"].append(dict(self.row))
        with self.assertRaises(ValueError):
            outcome()
        self.report["entries"].pop()
        self.row["entry_key"] = "wrong-key"
        with self.assertRaises(ValueError):
            outcome()
        self.report["schema_version"] = 2
        with self.assertRaises(ValueError):
            outcome()

    def test_success_and_durable_duplicate_prevention(self):
        self.assertEqual(self.run_entry(), "confirmed")
        self.assertEqual(self.run_entry(), "confirmed")
        self.transport.assert_called_once_with(self.adapter.endpoint, {"email": "test@example.invalid"})
        self.review.assert_called_once_with(self.adapter.door.blank_form_png)
        self.assertEqual(main.ledger_states(self.ledger, self.profile), {self.row["entry_key"]: "confirmed"})
        self.assertFalse(main.ledger_states(self.ledger, "different-profile"))
        self.assertNotIn(b"test@example.invalid", self.ledger.read_bytes())

    def test_uncertain_never_retried(self):
        self.transport.side_effect = TimeoutError()
        self.assertEqual(self.run_entry(), "uncertain")
        self.assertEqual(self.run_entry(), "uncertain")
        self.transport.assert_called_once()
        with closing(main.store(self.ledger)) as db:
            self.assertTrue(main.confirm(db, self.profile, self.row["entry_key"]))
        self.assertEqual(self.run_entry(), "confirmed")
        self.transport.assert_called_once()

    def test_wrong_receipt_is_uncertain(self):
        self.transport.return_value = (200, b'<html>Thank you</html>')
        self.assertEqual(self.run_entry(), "uncertain")

    def test_changed_recipient_fields_or_permission(self):
        original = self.adapter.door
        for changes in ({"endpoint": "https://other.invalid/post"}, {"fields": ("email", "newsletter")},
                        {"free_and_permitted": False}, {"gates_clear": False}, {"form_url": "https://example.org/login"}):
            with self.subTest(changes=changes):
                self.adapter.door = replace(original, **changes)
                self.assertEqual(self.run_entry(), "manual")
        self.adapter.door = original
        self.approval["fields"] = ["email", "newsletter"]
        self.assertEqual(self.run_entry(), "manual")
        self.review.assert_not_called()
        self.profile_loader.assert_not_called()
        self.transport.assert_not_called()

    def test_visual_rejection_and_changed_report(self):
        self.review.return_value = False
        self.assertEqual(self.run_entry(), "manual")
        self.profile_loader.assert_not_called()
        self.review.return_value = True
        self.assertEqual(self.run_entry(report_current=lambda: False), "manual")
        self.transport.assert_not_called()
        self.assertFalse(main.ledger_states(self.ledger, self.profile))

    def test_concurrent_claim(self):
        barrier = Barrier(2)
        def attempt(_):
            with closing(main.store(self.ledger)) as db:
                barrier.wait(timeout=3)
                return main.claim(db, self.profile, self.row["entry_key"])
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(attempt, range(2))), [False, True])

    def test_default_cli_needs_only_report(self):
        source, out = self.root / "screen.json", self.root / "plan.json"
        explore.write_json(source, self.report)
        with patch("sys.argv", ["main", "--report", str(source), "--output", str(out), "--ledger", str(self.ledger),
                                "--entrant", str(self.root / "nonexistent-profile"), "--config", str(self.root / "no-config")]), patch(
                                "autoadvent.main.review_image", side_effect=AssertionError), patch("autoadvent.main.now", return_value=self.at):
            main.main()
        self.assertFalse(self.ledger.exists())
        self.assertEqual(main.read_json(out)["summary"]["manual"], 1)

    def test_quiz_draft_needs_sourced_question_and_respects_character_limit(self):
        self.row["evidence"] = [{"field": "entry_mode", "url": self.row["source_url"],
                                 "quote": "Welche Farbe mögen Sie? Maximal 10 Zeichen."}]
        reply = dict(kind="preference", source=0, question="Welche Farbe mögen Sie?", answer="Blau")
        with patch.object(main, "call_model", return_value=reply):
            draft = main.draft_answer(self.row, lambda: {"model": "mock"})
            self.assertEqual(draft["answer"], "Blau")
            self.assertTrue(draft["needs_personal_approval"])
            reply["answer"] = "Dunkelblau und Grün"
            self.assertIsNone(main.draft_answer(self.row, lambda: {"model": "mock"})["answer"])
            reply.update(answer="Blau", kind="factual", support="Blau")
            self.assertIsNone(main.draft_answer(self.row, lambda: {"model": "mock"})["answer"])

    def test_manual_record_and_reconciliation_cli(self):
        source, out = self.root / "screen.json", self.root / "plan.json"
        explore.write_json(source, self.report)
        common = ["main", "--ledger", str(self.ledger), "--report", str(source), "--output", str(out)]
        key = self.row["entry_key"]
        with patch("sys.argv", common + ["--record-manual", key, "--outcome", "uncertain"]):
            main.main()
        with patch("sys.argv", common + ["--record-manual", key, "--outcome", "confirmed"]):
            main.main()
        self.assertEqual(main.read_json(out)["summary"]["uncertain"], 1)
        with patch("sys.argv", common + ["--reconcile-confirmed", key]):
            main.main()
        self.assertEqual(main.ledger_states(self.ledger, self.profile)[key], "confirmed")

    def test_confirm_email_only_at_end_and_across_restarts(self):
        self.adapter.requires_email_confirmation = lambda status, body, door: status == 201
        self.assertEqual(self.run_entry(), "uncertain")
        key = self.row["entry_key"]
        self.row.update(entry_key=None, entry_frequency="unknown")
        states = main.ledger_states(self.ledger, self.profile)
        plan = main.make_plan(self.report, self.profile, states, self.at, emails=main.email_keys(self.ledger, self.profile))
        self.assertEqual(plan["entries"][0]["entry_key"], key)
        self.assertEqual(plan["entries"][0]["outcome"], "uncertain")
        self.assertEqual(plan["attention"]["confirm_email"], [dict(entry_key=key, organizer=self.row["organizer"])])
        self.assertFalse(main.email_keys(self.ledger, "other-entrant"))
        self.assertIsNone(main.recorded_key(self.row, "2026-12-02", states))
        self.assertEqual(self.run_entry(), "uncertain")
        self.transport.assert_called_once()
        with closing(main.store(self.ledger)) as db:
            main.confirm(db, self.profile, key)
        self.assertFalse(main.email_keys(self.ledger, self.profile))

    def test_only_required_consents_and_verified_quiz_go_to_organizer(self):
        quiz = ChoiceQuiz("answer", "Which color?", (("Red", "R"), ("Blue", "B")), ("The answer is red.",))
        for required in (False, True):
            with self.subTest(required_newsletter=required):
                self.ledger = self.root / str(required)
                boxes = (Checkbox("legal", "yes", True), Checkbox("newsletter", "subscribe", required))
                expected = dict(email="test@example.invalid", answer="R", legal="yes")
                if required:
                    expected["newsletter"] = "subscribe"
                self.adapter.fields = tuple(expected)
                self.approval["fields"] = sorted(expected)
                self.adapter.door = replace(self.adapter.door, fields=tuple(expected), quiz=quiz, checkboxes=boxes)
                self.assertEqual(self.run_entry(solve_quiz=lambda _: None), "manual")
                with patch("autoadvent.entry.call_model", return_value={"source": 0, "support": quiz.sources[0], "choice": "Red"}) as model:
                    self.assertEqual(self.run_entry(solve_quiz=lambda q: quiz_choice(q, {"model": "mock"})), "confirmed")
                    self.assertNotIn("test@example.invalid", str(model.call_args))
                self.transport.assert_called_with(self.adapter.endpoint, expected)

    def test_missing_profile_fields_added_once_without_overwriting_values(self):
        path = self.root / "private.json"
        explore.write_json(path, {"entrant": {"first_name": "Fixture", "address": {"city": "Example"}}, "other": 1})
        paths = ["first_name", "address.region", "additional_fields.fixture.shirt_size"]
        def prepare(_):
            with self.assertRaises(MissingFields) as exc:
                require_profile(path, paths)
            return exc.exception.fields
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(list(pool.map(prepare, range(2))), [tuple(sorted(paths[1:]))] * 2)
        doc = main.read_json(path)
        self.assertEqual(doc["entrant"]["address"], {"city": "Example", "region": ""})
        self.assertEqual(doc["other"], 1)
        self.assertEqual(doc["entrant"]["first_name"], "Fixture")
        self.assertEqual(doc["entrant"]["additional_fields"]["fixture"]["shirt_size"], "")
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(new_profile_field("tShirtSize", "", "fixture"), paths[-1].replace("shirt_size", "t_shirt_size"))
        self.assertIsNone(new_profile_field("password", "", "fixture"))
        self.assertEqual(new_profile_field("region", "address-level1", "fixture"), "address.region")

    def test_required_field_from_public_instructions(self):
        req = "Für die Teilnahme ist die Schuhgröße erforderlich."
        self.row["requirements"] = [req]
        self.row["evidence"] = [dict(field="requirements", url=self.row["source_url"], quote=req)]
        plan = main.make_plan(self.report, self.profile, {}, self.at)
        plan["entries"][0]["assistance"] = {"kind": "unresolved"}
        profile_path = self.root / "entrant.json"
        main.collect_profile_requests(plan, self.report, profile_path)
        self.assertEqual(main.read_json(profile_path)["entrant"], {"shoe_size": ""})
        self.assertEqual(plan["attention"]["fill_profile"][0]["fields"], ["shoe_size"])

    def test_detects_receipt_instructions_but_excludes_optional_marketing(self):
        self.assertTrue(email_step_on_receipt("Bitte bestätigen Sie Ihre Teilnahme per E-Mail."))
        self.assertTrue(email_step_on_receipt("Click the confirmation link in your email."))
        self.assertTrue(email_step_on_receipt("We've sent you a verification link."))
        self.assertFalse(email_step_on_receipt("Winners will be notified by email."))
        self.assertFalse(email_step_on_receipt("Für den Newsletter klicken Sie auf den Bestätigungslink."))

    def test_assist_uses_public_form_before_human_review(self):
        self.row.update(evidence=[], requirements=[])
        public = dict(field="public_form", quote="Klicke zum Mitmachen auf Türchen 1.", url=self.row["source_url"])
        reply = dict(kind="unresolved", steps=[dict(source=0, quote=public["quote"], action="open_current_door"),
                                               dict(source=0, quote="invented", action="required_newsletter")])
        plan = main.make_plan(self.report, self.profile, {}, self.at)
        with patch.object(main, "now", return_value=self.at), patch.object(main, "public_form_excerpts", return_value=[public]), patch.object(main, "call_model", return_value=reply) as model:
            main.assist_plan(plan, self.report, set(), lambda: {"model": "mock"})
            model.assert_called_once()
        self.assertEqual([s["action"] for s in plan["entries"][0]["assistance"]["steps"]], ["open_current_door"])

    def test_only_required_personal_controls_on_giveaway_form_extend_profile(self):
        from bs4 import BeautifulSoup
        url = self.row["entry_url"]
        html = """<main><form><p>Am Gewinnspiel teilnehmen</p>
        <label for="size">Schuhgröße *</label><select required id="size"></select>
        <label>Telefonnummer<input type="tel"></label></form>
        <form><label>Geschlecht<input required></label></form></main>"""
        with patch.object(main, "fetch", return_value=(url, BeautifulSoup(html, "html.parser"))):
            found = main.public_form_excerpts(self.row)
        self.assertEqual([e["profile_field"] for e in found if "profile_field" in e], ["shoe_size"])

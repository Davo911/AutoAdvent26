import copy
from datetime import datetime
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import autoadvent.explore as app


class ScreeningTest(unittest.TestCase):
    def setUp(self):
        data = json.loads(Path(__file__).with_name("fixtures").joinpath("screening.json").read_text())
        self.now = datetime.fromisoformat(data["as_of"])
        self.cases = data["cases"]

    def test_fixture_contract(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "report.json"
            with patch("sys.argv", ["explore", "--fixture", "tests/fixtures/screening.json", "--output", str(out)]):
                app.main()
            report = json.loads(out.read_text())
        app.validate_report(report)
        rows = report["entries"]
        self.assertEqual(len(rows), 7)
        self.assertEqual([r["verdict"] for r in rows], ["worth_entering"] + ["needs_review"] * 6)
        self.assertTrue(rows[0]["entry_key"].endswith(":2026-12-01"))
        self.assertTrue(rows[1]["entry_key"].endswith(":2026-11-30"))
        self.assertIsNone(rows[2]["deadline_at"])
        self.assertEqual(rows[5]["entry_mode"], "unknown")
        self.assertEqual(rows[5]["prize"], rows[0]["prize"])
        for row in [rows[3], rows[4], rows[6]]:
            self.assertIsNone(row["prize"])
        report.update(future_field=True)
        app.validate_report(report)
        report["schema_version"] = 2
        with self.assertRaises(ValueError):
            app.validate_report(report)

    def test_cache_and_preferences(self):
        c = self.cases[0]
        cfg = {"endpoint_url":"https://model.example.org/chat/completions", "model":"mock"}
        with tempfile.TemporaryDirectory() as tmp, patch.object(app, "collect", return_value=(c["pages"], False)), patch.object(
                app, "call_model", return_value=json.loads(c["response"])) as model:
            def run():
                return app.screen((c["name"], c["url"]), self.now, cfg, {"prize_keywords":["bicycle"]},
                                  None, Path(tmp))[0]
            self.assertEqual(run()["verdict"], "needs_review")
            self.assertEqual(run()["prize"], "A set of watercolor pencils")
            model.assert_called_once()
            cfg["model"] = "mock2"
            run()
            self.assertEqual(model.call_count, 2)

    def test_required_access_filters_before_missing_door_evidence(self):
        c = copy.deepcopy(self.cases[0])
        facts = json.loads(c["response"])
        facts["window_date"] = None
        for mode, quote in [("account", "A user account is required to enter."),
                            ("app", "Enter in our app."), ("social", "Enter via Instagram.")]:
            c["pages"][0]["text"] += " " + quote
            facts["entry_mode"] = dict(value=mode, page=0, quote=quote)
            row = app.assess(app.blank(c["name"], c["url"], self.now.date()), facts, c["pages"], self.now, True, {})
            self.assertEqual(row["verdict"], "skip")
        for quote in ("Login", "Kein Kundenkonto erforderlich", "Jetzt registrieren"):
            self.assertIsNone(app.access_exclusion(dict(entry_mode="web_form", requirements=[quote])))
        quote = "Jetzt registrieren"
        c["pages"][0]["text"] += " " + quote
        facts["entry_mode"] = dict(value="account", page=0, quote=quote)
        row = app.assess(app.blank(c["name"], c["url"], self.now.date()), facts, c["pages"], self.now, True, {})
        self.assertNotEqual(row["verdict"], "skip")
        self.assertTrue(app.access_exclusion(dict(entry_mode="web_form", requirements=["Ein Kundenkonto ist erforderlich."])))

    def test_uncited_date_and_permission(self):
        c = copy.deepcopy(self.cases[0])
        r = json.loads(c["response"])
        r["automation_permission"] = dict(r["entry_mode"], value="allowed")
        r["deadline_at"]["value"] = "2026-12-22T23:59:00+01:00"
        base = app.blank(c["name"], c["url"], self.now.date())
        row = app.assess(base, r, c["pages"], self.now, False, {})
        self.assertEqual(row["automation_permission"], "unknown")
        self.assertIsNone(row["deadline_at"])
        self.assertEqual(row["verdict"], "needs_review")

    def test_messages_endpoint(self):
        from io import BytesIO

        envelope = {"content": [{"type": "thinking", "thinking": "unused"},
                                {"type": "text", "text": '{"ok": true}'}]}
        settings = {"endpoint_url": "https://example.org/v1/messages", "api_key": "test-key"}
        payload = {"model": "mock", "temperature": 0, "messages": [
            {"role": "system", "content": "Extract JSON"},
            {"role": "user", "content": "Public text"}]}
        with patch.object(app, "build_opener") as opener:
            opener.return_value.open.return_value = BytesIO(json.dumps(envelope).encode())
            self.assertEqual(app.call_model(settings, payload), {"ok": True})
            request = opener.return_value.open.call_args.args[0]
            sent = json.loads(request.data)
            self.assertEqual(sent["system"], "Extract JSON")
            self.assertEqual(sent["messages"], payload["messages"][1:])
            self.assertEqual(request.get_header("X-api-key"), "test-key")

    def test_change_check_and_reassessment(self):
        c = self.cases[0]
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "screening.json"
            def run(args):
                with patch("sys.argv", ["explore", "--output", str(output), *args]):
                    app.main()
                return json.loads(output.read_text())
            baseline = run(["--fixture", "tests/fixtures/screening.json", "--limit", "1"])
            key = baseline["entries"][0]["giveaway_id"]
            tomorrow = self.now.replace(day=2)
            with patch.object(app, "datetime", wraps=app.datetime) as clock, patch.object(
                    app, "collect", return_value=(c["pages"], False)) as collect, patch.object(
                    app, "call_model", return_value=json.loads(c["response"])) as model, patch.dict(
                    "os.environ", {"DEEPSEEK_ENDPOINT_URL": "https://example.org/v1/messages",
                                   "DEEPSEEK_API_KEY": "test", "DEEPSEEK_MODEL": "test"}):
                clock.now.return_value = self.now
                same = run(["--check-changes"])
                self.assertEqual(same["entries"], baseline["entries"])
                self.assertFalse(same["reassessment_queue"])
                clock.now.return_value = tomorrow
                stale = run(["--reassess", "--cache", tmp])
                self.assertEqual(stale["reassessment_queue"][0]["reasons"], ["new_door_date"])
                self.assertIsNone(stale["entries"][0]["prize"])
                self.assertIsNone(stale["entries"][0]["entry_key"])
                model.assert_not_called()
                pages = copy.deepcopy(c["pages"])
                pages[0]["text"] += " Updated organizer terms."
                collect.return_value = (pages, False)
                changed = run(["--check-changes"])
                self.assertIn("source_changed", changed["reassessment_queue"][0]["reasons"])
                self.assertEqual(changed["reassessment_queue"][0]["changed_urls"], [c["url"]])
                rerun = run(["--reassess", "--cache", tmp])
                model.assert_called_once()
                self.assertFalse(rerun["reassessment_queue"])
                self.assertEqual(rerun["entries"][0]["verdict"], "needs_review")
                run(["--reassess", "--site", key, "--cache", tmp])
                self.assertEqual(model.call_count, 2)

    def test_completion_progress_and_heartbeat_preserve_inventory_order(self):
        from threading import Event

        release = Event()
        messages = []

        def worker(name):
            if name == "slow" and not release.wait(5):
                raise AssertionError("Missing heartbeat")
            return ({"organizer": name, "verdict": "needs_review"},)

        def capture(message):
            messages.append(message)
            if "Still working" in message and any("fast" in m for m in messages):
                release.set()

        with app.ThreadPoolExecutor(max_workers=2) as pool, patch.object(app, "progress", capture):
            results = app.run_with_progress(pool, worker, ["slow", "fast"], app.time.monotonic(), heartbeat=0.01)
        self.assertEqual([r[0]["organizer"] for r in results], ["slow", "fast"])
        self.assertTrue(any("[1/2] fast" in m for m in messages))
        self.assertTrue(any("[1/2] Still working" in m for m in messages))
        self.assertIn("[2/2] slow", messages[-1])

    def test_smoke_only_uses_saved_report_and_fixture_never_opens_public_site(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "report.json"
            with patch("sys.argv", ["explore", "--fixture", "tests/fixtures/screening.json", "--output", str(out)]):
                app.main()
            original = out.read_bytes()
            with (patch("sys.argv", ["explore", "--smoke-only", "--output", str(out)]),
                  patch.object(app, "browser") as browser, patch.object(app, "inspect_public_site") as inspect,
                  patch.object(app, "exercise_local_form") as exercise, patch.object(app, "call_model") as model):
                app.main()
                browser.assert_called_once()
                exercise.assert_called_once()
                inspect.assert_not_called()
                model.assert_not_called()
            self.assertEqual(out.read_bytes(), original)

    def test_public_daily_question_route(self):
        base = "https://example.org/advent"
        self.assertEqual(app.public_url(base, "/fragen?view=question"), "https://example.org/fragen?view=question")
        self.assertIsNone(app.public_url(base, "/fragen?view=question&token=secret"))
        self.assertIsNone(app.public_url(base, "/fragen?view=personal"))

    def test_collector_follows_daily_question_in_navigation(self):
        base = "https://example.org/advent"
        question = "https://example.org/fragen?view=question"
        def fetch(url):
            menu = '<nav><a href="/fragen?view=question">Tagesfrage</a></nav>' if url == base else ''
            return url, app.BeautifulSoup(menu + '<main>' + 'Public text. ' * 20 + '</main>', "html.parser")
        with patch.object(app, "fetch", side_effect=fetch):
            pages, incomplete = app.collect(base, self.now.date())
        self.assertEqual([p["url"] for p in pages], [base, question])
        self.assertFalse(incomplete)

    def test_browser_excerpts_after_failed_fetch_expire_with_the_door(self):
        day = self.now.date()
        listing = ("Organizer", "https://example.org/advent")
        url = listing[1]
        with tempfile.TemporaryDirectory() as tmp, patch.object(app, "browser"), patch.object(app, "collect", return_value=([], True)):
            folder = Path(tmp)
            key = app.blank(*listing, day)["giveaway_id"]
            path = folder / day.isoformat() / (key + ".json")
            path.parent.mkdir()
            data = {"source_url": url, "run_date": day.isoformat(), "pages": [
                {"url": url + "#tuerchen1", "text": "Türchen 1: Gewinnspielfrage"}]}
            app.write_json(path, data)
            pages, partial = app.collect_with_browser_evidence(listing, day, folder)
            self.assertTrue(partial)
            self.assertEqual(pages[0]["collection_method"], "desktop_browser_excerpt")
            self.assertEqual(app.collect_with_browser_evidence(listing, day.replace(day=2), folder), ([], True))
            live = [{"url": url, "text": "Updated live page"}]
            with patch.object(app, "collect", return_value=(live, False)):
                self.assertEqual(app.collect_with_browser_evidence(listing, day, folder), (live, False))
            data["pages"][0]["url"] = "https://other.example.org/advent"
            app.write_json(path, data)
            with self.assertRaises(ValueError):
                app.collect_with_browser_evidence(listing, day, folder)

    def test_live_desktop_fallback(self):
        day = self.now.date()
        listing = ("Organizer", "https://example.org/advent")
        live = ([{"url": listing[1], "text": "Today's prize", "collection_method": "desktop_browser"}], False)
        with patch.object(app, "browser") as browser, patch.object(app, "collect", side_effect=[([], True), live]) as collect:
            self.assertEqual(app.collect_with_browser_evidence(listing, day, Path("/unused")), live)
            browser.assert_called_once_with(visible=True)
            self.assertEqual(collect.call_args.kwargs["desktop_page"], browser.return_value.__enter__.return_value)

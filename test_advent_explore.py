import copy
from datetime import datetime
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import advent_explore as app


class ScreeningTest(unittest.TestCase):
    def setUp(self):
        data = json.loads(Path(__file__).with_name("fixtures").joinpath("screening.json").read_text())
        self.now = datetime.fromisoformat(data["as_of"])
        self.cases = data["cases"]

    def test_fixture_contract(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "report.json"
            with patch("sys.argv", ["explore", "--fixture", "fixtures/screening.json", "--output", str(out)]):
                app.main()
            report = json.loads(out.read_text())
        app.validate_report(report)
        rows = report["entries"]
        self.assertEqual(len(rows), 7)
        self.assertEqual([r["verdict"] for r in rows], ["worth_entering"] + ["needs_review"] * 6)
        self.assertTrue(rows[0]["entry_key"].endswith(":2026-12-01"))
        self.assertTrue(rows[1]["entry_key"].endswith(":2026-11-30"))
        self.assertIsNone(rows[2]["deadline_at"])
        for row in rows[3:]:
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

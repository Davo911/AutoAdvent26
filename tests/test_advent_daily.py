from contextlib import closing, contextmanager
from datetime import date, datetime
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from autoadvent.daily import prior_record, run_daily
from autoadvent.entry import country_aliases
from autoadvent.explore import BERLIN, browser, public_url
from autoadvent.main import claim, ledger_states, store
from autoadvent.organizers.native import native_entry, ordinary_form


class DailyTest(unittest.TestCase):
    def test_campaign_and_daily_claims_are_mutually_exclusive(self):
        with TemporaryDirectory() as d, closing(store(Path(d) / "ledger")) as db:
            self.assertTrue(claim(db, "p", "one:2026-12-01"))
            self.assertFalse(claim(db, "p", "one"))
            self.assertTrue(claim(db, "p", "two"))
            self.assertFalse(claim(db, "p", "two:2026-12-01"))
            self.assertTrue(
                claim(db, "p", "publisher-a:2026-12-01", recipient="https://fixture.invalid/form")
            )
            self.assertFalse(
                claim(db, "p", "publisher-b:2026-12-01", recipient="https://fixture.invalid/form")
            )
            self.assertEqual(prior_record({"one:2026-12-01": "uncertain"}, "one", "one"), "one:2026-12-01")

    def test_country_and_public_article_paths(self):
        self.assertIn("de", country_aliases("Deutschland"))
        self.assertEqual(country_aliases(" Germany "), country_aliases("DE"))
        self.assertNotIn("de", country_aliases("Denmark"))
        url = "https://example.org/impressum/verlosungen-teilnahme-und-datenschutzbedingungen/"
        self.assertEqual(public_url("", url), url)
        self.assertIsNone(public_url("", "https://example.org/" + "a" * 50))

    def test_pinned_day_stops_before_model_and_profile(self):
        args = SimpleNamespace(door=1)
        with patch("autoadvent.daily.now", return_value=datetime(2026, 12, 3, 11, tzinfo=BERLIN)):
            with self.assertRaisesRegex(ValueError, "Door 1 requested"):
                run_daily(
                    args,
                    dict(run_date="2026-12-01"),
                    dict(schema_version=1, workflows={}, run_date="2026-12-01"),
                    "p",
                    set(),
                )


@unittest.skipUnless(os.getenv("ADVENT_BROWSER_TEST") == "1", "requires local Chromium")
class NativeBrowserTest(unittest.TestCase):
    def test_cookie_accept_all_leaves_newsletter_and_entry_controls_alone(self):
        with browser(interactive=True, request_guard=lambda r: r.abort()) as page:
            page.set_content("""<div role="dialog">Wir verwenden Cookies.
              <button onclick="window.choice='essential'">Nur notwendige Cookies akzeptieren</button>
              <button onclick="window.choice='all';this.parentElement.remove()">Alle akzeptieren</button></div>
              <form id="newsletter"><input type="email"><button>Akzeptieren</button></form>
              <button onclick="window.entered=true">Jetzt teilnehmen</button>
              <button onclick="window.opened=true">Tür anschauen</button>""")
            page.get_by_role("button", name="Tür anschauen").click()
            self.assertEqual(
                page.evaluate("[window.choice, !!window.opened, !!window.entered]"), ["all", True, False]
            )
            self.assertEqual(page.locator("#newsletter input").input_value(), "")

    def test_delayed_cookie_frame_and_shadow_root(self):
        with browser(interactive=True, request_guard=lambda r: r.abort()) as page:
            page.set_content("""<iframe name="consent" style="position:fixed;inset:0;width:100%;height:100%"></iframe>
              <button onclick="window.opened=true">Open door</button>""")
            frame = page.frame(name="consent")
            frame.set_content("""<div id="usercentrics-root"></div><script>
              setTimeout(() => {
                const root = document.querySelector('div').attachShadow({mode:'open'});
                root.innerHTML = '<button>Accept all</button>';
                root.querySelector('button').onclick = () => {
                  parent.cookieChoice = 'all'; window.frameElement.remove();
                };
              }, 150);</script>""")
            page.get_by_role("button", name="Open door").click(timeout=5000)
            self.assertEqual(page.evaluate("[window.cookieChoice, window.opened]"), ["all", True])

    def test_organizer_receipt_with_one_local_request(self):
        self.exercise_form(False)

    def test_jquery_style_form_with_plaintext_receipt(self):
        self.exercise_form(True)

    def exercise_form(self, ajax):
        target = "https://fixture.invalid/current"
        html = """<p>December book</p><form method="post" action="/receive">
          <label>Email <input type="email" name="email" autocomplete="email" required></label>
          <label><input type="checkbox" name="terms" required>Teilnahmebedingungen</label>
          <label><input type="checkbox" name="newsletter" checked>Newsletter</label>
          <button type="submit">Jetzt teilnehmen</button></form>"""
        sent = []
        if ajax:
            html = html.replace('action="/receive"', 'action=""').replace(
                'type="submit"', 'type="submit" name="button"'
            )
            html += """<script>document.querySelector('form').onsubmit = async function(event) {
              event.preventDefault();
              await fetch('/receive', {method:'POST', body:new URLSearchParams(new FormData(this))});
            }</script>"""

        @contextmanager
        def local(*, request_guard, **kwargs):
            def intercept(route):
                req = route.request

                class Local:
                    request = req

                    def continue_(self):
                        return route.fulfill(status=200, content_type="text/html; charset=utf-8", body=html)

                    def abort(self):
                        return route.abort()

                    def fetch(self, **kw):
                        sent.append((req.url, req.post_data, kw))
                        return SimpleNamespace(status=200, body=lambda: b"success")

                    def fulfill(self, **kw):
                        return route.fulfill(
                            status=200,
                            content_type="text/html; charset=utf-8",
                            body="success" if ajax else "<main>Vielen Dank für Ihre Teilnahme!</main>",
                        )

                return request_guard(Local())

            with browser(request_guard=intercept, interactive=True) as page:
                yield page

        with TemporaryDirectory() as d:
            base = Path(d)
            args = SimpleNamespace(entrant=base / "entrant.json", ledger=base / "ledger.sqlite3")
            args.entrant.write_text(json.dumps(dict(entrant=dict(email="fixture@example.invalid"))))
            row = dict(
                source_url=target,
                entry_url=target,
                prize="December book",
                giveaway_id="x",
                entry_key="x:2026-12-01",
                deadline_at="2026-12-01T23:59:59+01:00",
                organizer="Fixture",
            )

            def ajax_form(page, day):
                form, fields, consents = ordinary_form(page)
                return form, row["prize"], fields, consents

            with (
                patch("autoadvent.organizers.native.browser", local),
                patch("autoadvent.organizers.native.reachable_public"),
                patch("autoadvent.organizers.native.REGENSBURG", target if ajax else "https://other.invalid"),
                patch("autoadvent.organizers.native.REG_POST", "https://fixture.invalid/receive"),
                patch("autoadvent.organizers.native.regensburg_form", ajax_form),
                patch("autoadvent.organizers.native.visual_review"),
                patch("autoadvent.organizers.native.now", return_value=datetime(2026, 12, 1, 11, tzinfo=BERLIN)),
            ):
                self.assertEqual(
                    native_entry(args, row, date(2026, 12, 1), "p", {}, True, lambda: True)[0], "confirmed"
                )
            self.assertEqual(ledger_states(args.ledger, "p"), {row["entry_key"]: "confirmed"})
            self.assertEqual(len(sent), 1)
            self.assertEqual(sent[0][0], "https://fixture.invalid/receive")
            self.assertNotIn("newsletter", sent[0][1])
            self.assertEqual(sent[0][2]["max_retries"], 0)

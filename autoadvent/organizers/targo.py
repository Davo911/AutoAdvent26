"""Door 1 at TARGOBANK. The entrant completes the visual code and presses Absenden."""

from contextlib import closing
from datetime import date
import re
from urllib.parse import urlsplit

from playwright.sync_api import Error as BrowserError, TimeoutError as BrowserTimeout

from autoadvent.entry import email_step_on_receipt, require_profile
from autoadvent.explore import browser, digest, fetch
from autoadvent.organizers.harz import visual_review
from autoadvent.main import claim, confirm, flag_email, now, store
from autoadvent.organizers.smoke import SmokeHold

CAMPAIGN = "https://geschaeftskunden.targobank.de/adventskalender/"
PAGE = "https://marke.targobank.de/adventskalender/"
TERMS = PAGE + "teilnahmebedingungen/"
ENDPOINT = PAGE + "register"
PRIZE = "Zalando Gutschein im Wert von 100 €"


def targo_entry(args, row, day, profile, settings, live, current):
    if day != date(2026, 12, 1):
        raise SmokeHold("The reviewed Targobank workflow covers door 1.")
    actual, terms = fetch(TERMS)
    main = terms.select_one("main")
    if (
        actual != TERMS
        or not main
        or digest(" ".join(main.stripped_strings))
        != "57386914384d2ff7f69f765c8e98714c063b066fdf0b448c941aeb0ed123b687"
    ):
        raise SmokeHold("Targobank's participation terms changed.")
    private = sent = received = False
    reserve = None

    def guard(route):
        nonlocal sent, received
        req = route.request
        url = urlsplit(req.url)
        if not private and req.method == "GET" and url.scheme == "https":
            return route.continue_()
        if (
            req.url != ENDPOINT
            or req.method != "POST"
            or req.frame.parent_frame is not None
            or req.frame.url != PAGE
            or sent
            or not reserve
            or now().date() != day
            or not reserve()
        ):
            return route.abort()
        sent = True
        try:
            response = route.fetch(max_redirects=0, max_retries=0, timeout=25000)
            received = 200 <= response.status < 300
            if 300 <= response.status < 400:
                return route.fulfill(status=502, body="Review the organizer receipt.")
            return route.fulfill(response=response)
        except BrowserError:
            return route.abort()

    key = f"{row['giveaway_id']}:{day}"
    with browser(background=live, interactive=True, request_guard=guard) as page:
        res = page.goto(PAGE, wait_until="load", timeout=35000)
        if not res or not res.ok or page.url != PAGE:
            raise SmokeHold("The Targobank calendar did not open.")
        door = page.get_by_role("button", name=re.compile(r"^Tür Nummer\s+1$"))
        door.click()
        prize_panel = " ".join(page.locator("#advent-prize").text_content().split())
        if "Der heutige Gewinn hinter Türchen Nr. 1" not in prize_panel or PRIZE not in prize_panel:
            raise SmokeHold("The published Targobank door number or prize changed.")
        form = page.locator("main form").filter(has=page.get_by_role("button", name="Absenden", exact=True))
        captcha = form.locator('input[id^="captcha-"]').locator(
            "xpath=ancestor::div[contains(concat(' ',normalize-space(@class),' '),' form-group ')][1]"
        )
        if (
            form.count() != 1
            or captcha.count() != 1
            or form.get_by_role("checkbox").count() != 2
            or form.locator("input[type=email]").count() != 2
            or form.get_by_role("radio").count() != 3
            or not form.get_by_role("link", name="Teilnahmebedingungen", exact=True).count()
            or "Erteilung dieser Einwilligung ist freiwillig" not in form.inner_text()
            or form.get_by_role("checkbox").nth(1).is_checked()
        ):
            raise SmokeHold("The Targobank form or financial marketing consent changed.")
        visual_review(form, settings, gate=True, private_regions=[captcha])
        if not live:
            return "ready_captcha", PRIZE
        private = True
        entrant = require_profile(args.entrant, ("first_name", "last_name", "salutation", "email"))
        salut = {"mr": "Herr", "herr": "Herr", "ms": "Frau", "mrs": "Frau", "frau": "Frau"}.get(
            entrant["salutation"].strip().lower().rstrip(".")
        )
        if not salut:
            raise SmokeHold("Cannot map salutation to an offered choice.")
        form.get_by_label(salut, exact=True).check()
        for label, field in (
            ("Vorname", "first_name"),
            ("Nachname", "last_name"),
            ("E-Mail-Adresse", "email"),
            ("E-Mail-Adresse wiederholen", "email"),
        ):
            form.get_by_label(label, exact=True).fill(entrant[field])
        terms_box = form.get_by_role("checkbox").first
        terms_box.check()
        if not terms_box.is_checked() or form.get_by_role("checkbox").nth(1).is_checked():
            raise SmokeHold("Check the Targobank consent selections.")
        success = page.locator("#success-box")
        if success.is_visible():
            raise SmokeHold("There is already a receipt on the open page.")
        with closing(store(args.ledger)) as db:
            reserve = lambda: current() and claim(db, profile, key)
            page.bring_to_front()
            captcha.scroll_into_view_if_needed()
            print(
                "Targobank · Enter the CAPTCHA yourself, then press Absenden once. The financial marketing box is off.",
                flush=True,
            )
            try:
                page.wait_for_event(
                    "response",
                    predicate=lambda r: r.url == ENDPOINT and r.request.method == "POST",
                    timeout=600000,
                )
                success.wait_for(state="visible", timeout=7000)
            except BrowserTimeout:
                pass
            if not sent:
                raise SmokeHold("No Targobank entry was sent.")
            if received and success.is_visible():
                if email_step_on_receipt(success.inner_text()):
                    flag_email(db, profile, key)
                    return "confirm_email", PRIZE
                confirm(db, profile, key)
                return "confirmed", PRIZE
            return "uncertain", PRIZE

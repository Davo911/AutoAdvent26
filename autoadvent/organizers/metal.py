"""Time For Metal's December 1 draw, via the organizer's embedded contact form."""

from contextlib import closing
from datetime import date
import re
from urllib.parse import urlsplit

from playwright.sync_api import Error as BrowserError

from autoadvent.entry import country_aliases, email_step_on_receipt, require_profile
from autoadvent.explore import browser, digest, fetch
from autoadvent.organizers.harz import visual_review
from autoadvent.main import claim, confirm, flag_email, now, store
from autoadvent.organizers.smoke import SmokeHold

CAMPAIGN = "https://time-for-metal.eu/adventskalender-2026/"
DOOR = "https://time-for-metal.eu/adventskalender-2026-tuere-1/"
TERMS = "https://time-for-metal.eu/impressum/verlosungen-teilnahme-und-datenschutzbedingungen/"
ENDPOINT = "https://time-for-metal.eu/wp-json/elfsight-contact-form/api"
PERSONAL = (
    "dein-name-br-vor-und-zuname-0",
    "strae--hausnummer-1",
    "postleitzahl-2",
    "ort-3",
    "emailadresse-4",
)
PATHS = (
    "first_name",
    "last_name",
    "address.street",
    "address.house_number",
    "address.postal_code",
    "address.city",
    "email",
    "address.country_code",
)
SUCCESS = re.compile(
    r"(?:erfolgreich (?:gesendet|übermittelt|versendet)|successfully sent|thank you for (?:your submission|participating)|vielen dank für (?:deine|die) teilnahme)",
    re.I,
)


def metal_entry(args, row, day, profile, settings, live, current):
    if day != date(2026, 12, 1):
        raise SmokeHold("This Time for Metal workflow covers door 1.")
    target, soup = fetch(TERMS)
    rules = soup.select_one(".entry-content") or soup.select_one("article")
    if (
        target != TERMS
        or not rules
        or digest(" ".join(rules.stripped_strings))
        != "e7458e93b0a0bb64be9144c8c9005a5cefa8e5f0dc676e42b014e46e6118f195"
    ):
        raise SmokeHold("Time for Metal's terms changed.")
    public = True
    sent = ok = accepted = False
    reserve = None

    def guard(route):
        nonlocal sent, ok, accepted
        req = route.request
        u = urlsplit(req.url)
        if public and u.scheme == "https" and req.method == "GET":
            return route.continue_()
        if (
            not reserve
            or sent
            or req.url != ENDPOINT
            or req.method != "POST"
            or req.frame.url != DOOR
            or req.frame.parent_frame is not None
            or not req.headers.get("content-type", "").startswith("multipart/form-data;")
            or now().date() != day
            or not reserve()
        ):
            return route.abort()
        sent = True
        try:
            response = route.fetch(max_redirects=0, max_retries=0, timeout=25000)
            ok = 200 <= response.status < 300
            if 300 <= response.status < 400:
                return route.fulfill(status=502, body="Receipt requires review.")
            if ok:
                try:
                    data = response.json()
                    accepted = isinstance(data, dict) and (
                        data.get("success") is True or data.get("status") == "success"
                    )
                except ValueError:
                    pass
            return route.fulfill(response=response)
        except BrowserError:
            return route.abort()

    key = f"{row['giveaway_id']}:{day}"
    with browser(background=live, interactive=True, request_guard=guard) as page:
        res = page.goto(DOOR, wait_until="domcontentloaded", timeout=35000)
        if not res or not res.ok or page.url != DOOR:
            raise SmokeHold("Time for Metal's published door is unavailable.")
        form = page.locator("form.eapps-form-form")
        form.wait_for()
        article = page.locator("article").filter(has=form)
        article_text = " ".join(
            (article.first.inner_text() if article.count() else page.locator("body").inner_text()).split()
        )
        if not all(
            t in article_text
            for t in ("Adventskalender 2026 – Türe 1", "Savatage", "Poets & Madmen", "06.12.2026")
        ):
            raise SmokeHold("Time for Metal's door, prize or closing date changed.")
        fields = form.locator("input:not([type=radio]),select,textarea")
        if (
            tuple(fields.evaluate_all("els=>els.map(e=>e.name)")) != PERSONAL
            or form.get_by_role("radio").count() != 4
            or form.locator("iframe").count()
            or not all(c.input_value() == "" for c in fields.all())
            or form.get_by_role(
                "link", name="Teilnahme- und Datenschutzbedingungen", exact=True
            ).get_attribute("href")
            != TERMS.replace("https://", "https://www.")
            or "Eine Teilnahme am Newsletter ist rein optional" not in form.inner_text()
        ):
            raise SmokeHold("Time for Metal's contact fields, terms or marketing choice changed.")
        form.get_by_text("Nein, danke!", exact=True).click()
        form.get_by_text("Ja", exact=True).click()

        def consent_ok():
            return (
                form.get_by_label("Nein, danke!", exact=True).is_checked()
                and form.get_by_label("Ja", exact=True).is_checked()
                and not form.get_by_label("Ja, gern!", exact=True).is_checked()
            )

        if not consent_ok():
            raise SmokeHold("Review the newsletter and participation selections.")
        visual_review(form, settings)
        prize = "Tür 1 · Metal-Paket mit Savatage-Shirt, CDs und Buch"
        if not live:
            return "ready", prize
        public = False
        entrant = require_profile(args.entrant, PATHS)
        addr = entrant["address"]
        if "de" not in country_aliases(addr["country_code"]):
            raise SmokeHold("This giveaway requires German residence.")
        values = (
            " ".join((entrant["first_name"], entrant["last_name"])),
            " ".join((addr["street"], addr["house_number"])),
            addr["postal_code"],
            addr["city"],
            entrant["email"],
        )
        for control, value in zip(fields.all(), values, strict=True):
            control.fill(value)
        before = set(form.inner_text().splitlines())
        with closing(store(args.ledger)) as db:
            if page.url != DOOR or not consent_ok():
                raise SmokeHold("The Time for Metal form changed.")
            reserve = lambda: current() and claim(db, profile, key)
            button = form.locator(".eapps-form-actions-button").filter(
                has_text=re.compile(r"^\s*Teilnehmen\s*$")
            )
            if button.count() != 1 or not button.is_visible():
                raise SmokeHold("The Time for Metal submit control is unavailable.")
            if any(c.input_value() != v for c, v in zip(fields.all(), values, strict=True)):
                raise SmokeHold("Check the entered contact field formats.")
            try:
                with page.expect_response(
                    lambda r: r.url == ENDPOINT and r.request.method == "POST", timeout=25000
                ):
                    button.click()
                try:
                    fields.first.wait_for(state="hidden", timeout=5000)
                except BrowserError:
                    pass
                after = page.locator(".eapps-form-container").first.inner_text(timeout=3000)
            except BrowserError:
                after = ""
            if not sent:
                raise SmokeHold("Time for Metal's browser did not send the approved entry.")
            receipt = " ".join(t for t in after.splitlines() if t not in before)
            if ok and email_step_on_receipt(receipt):
                flag_email(db, profile, key)
                return "confirm_email", prize
            if ok and (accepted or SUCCESS.search(receipt)):
                confirm(db, profile, key)
                return "confirmed", prize
            return "uncertain", prize

"""VEDES door 1. Continue only within the same organizer form session."""

from contextlib import closing
from datetime import date
import re
from urllib.parse import urldefrag, urljoin, urlsplit

from playwright.sync_api import Error as BrowserError

from autoadvent.entry import email_step_on_receipt, require_profile
from autoadvent.explore import browser, digest, fetch
from autoadvent.organizers.harz import visual_review
from autoadvent.main import claim, confirm, flag_email, now, store
from autoadvent.organizers.native import NativeRequests, set_contact
from autoadvent.organizers.smoke import RECEIPT, SmokeHold

CAMPAIGN = "https://adventskalender.vedes.com/"
DOOR = CAMPAIGN + "tag1"
TERMS = CAMPAIGN + "teilnahmebedingungen-datenschutz"
PRIZE = "LEGO® City Klassischer Dampfzug"
REQUIRED_NEWSLETTER = "Die Gewinnspielteilnahme erfolgt durch das kostenlose Abonnement des VEDES Newsletters"


def vedes_entry(args, row, day, profile, settings, live, current):
    if day != date(2026, 12, 1):
        raise SmokeHold("The reviewed VEDES workflow covers door 1.")
    url, doc = fetch(TERMS)
    text = " ".join(" ".join(doc.stripped_strings).split()).replace("\xad", "")
    start, end = text.find("A. Teilnahmebedingungen"), text.find("B. Datenschutzerklärung")
    if (
        url != TERMS
        or start < 0
        or end <= start
        or REQUIRED_NEWSLETTER not in text[start:end]
        or digest(text[start:end]) != "4acd77082cb58c0fcea9bee3b49faa2963135b7cf60767d05cad50355cd7e963"
    ):
        raise SmokeHold("VEDES participation or mandatory newsletter terms changed.")
    guard = NativeRequests(DOOR)
    key = f"{row['giveaway_id']}:{day}"
    with browser(background=live, interactive=True, request_guard=guard) as page:
        res = page.goto(DOOR, wait_until="domcontentloaded")
        if (
            not res
            or not res.ok
            or page.url != DOOR
            or "1. Türchen" not in page.title()
            or PRIZE.casefold() not in page.locator("body").inner_text().casefold()
        ):
            raise SmokeHold("VEDES door 1 or its advertised daily prize changed.")
        form = page.locator("form[method=post i]").filter(has=page.locator("input[type=email][required]"))
        email = form.locator("input[type=email][required]")
        if (
            form.count() != 1
            or email.count() != 1
            or email.input_value()
            or form.locator(
                "input:not([type=hidden]):visible,button:visible,select:visible,textarea:visible"
            ).count()
            != 2
        ):
            raise SmokeHold("The VEDES email step changed.")
        before = set(page.locator("body").inner_text().splitlines())
        visual_review(form, settings)
        if not live:
            return "ready", PRIZE
        if not current():
            raise SmokeHold("The VEDES day or inventory changed.")
        entrant = require_profile(args.entrant, ("email",))
        guard.private = True
        email.fill(entrant["email"])
        with closing(store(args.ledger)) as db:
            for step in (1, 2):
                guard.sent = False
                guard.status = None
                guard.page_url = page.url
                guard.endpoint = urldefrag(urljoin(page.url, form.get_attribute("action") or page.url)).url
                if guard.endpoint != DOOR:
                    if step == 1:
                        raise SmokeHold("VEDES form recipient changed.")
                    return "uncertain", PRIZE
                button = (
                    form.get_by_role("button", name="Weiter", exact=True)
                    if step == 1
                    else form.get_by_role("button", name=re.compile(r"teilnehmen|absenden|anmelden", re.I))
                )
                if button.count() != 1 or not button.is_visible():
                    if step == 1:
                        raise SmokeHold("VEDES email continuation is unavailable.")
                    return "uncertain", PRIZE
                guard.expected = [tuple(pair) for pair in form.evaluate("f=>[...new FormData(f).entries()]")]
                name = button.get_attribute("name")
                if name:
                    guard.expected.append((name, button.get_attribute("value") or ""))
                guard.reserve = lambda: (
                    now().date() == day and current() and (step == 2 or claim(db, profile, key))
                )
                original = page.evaluate("performance.timeOrigin")
                try:
                    with page.expect_response(
                        lambda r: r.url == DOOR and r.request.method == "POST", timeout=20000
                    ):
                        button.click()
                    page.wait_for_function(
                        "old=>performance.timeOrigin!==old && document.readyState!=='loading'",
                        arg=original,
                        timeout=8000,
                    )
                except BrowserError:
                    pass
                guard.reserve = None
                if not guard.sent and step == 1:
                    raise SmokeHold("No VEDES request was sent.")
                if not guard.status or not 200 <= guard.status < 300:
                    return "uncertain", PRIZE
                shown = page.locator("body").inner_text()
                updated = " ".join(t for t in shown.splitlines() if t not in before)
                if (
                    email_step_on_receipt(updated)
                    or re.search(
                        r"(?:bestätigungslink|bestätigungs.?mail|bestätigungs.?e-mail)", updated, re.I
                    )
                    or re.search(
                        r"(?:bestätige|bestätigen).{0,95}(?:newsletter|anmeldung|e-mail)", updated, re.I
                    )
                ):
                    flag_email(db, profile, key)
                    return "confirm_email", PRIZE
                if RECEIPT.search(updated):
                    confirm(db, profile, key)
                    return "confirmed", PRIZE
                if step != 1:
                    break
                form = page.locator("form[method=post i]").filter(
                    has=page.get_by_role("button", name=re.compile(r"teilnehmen|absenden|anmelden", re.I))
                )
                if form.count() != 1 or urlsplit(page.url).netloc != urlsplit(DOOR).netloc:
                    break
                # Personal data may already be rendered on this second page. Keep it entirely local.
                fields = {}
                for c in form.locator("input:visible,select:visible,textarea:visible").all():
                    typ = c.evaluate("e=>e.type")
                    label = " ".join(
                        c.evaluate("e=>[...(e.labels||[])].map(l=>l.innerText).join(' ')").lower().split()
                    ).strip(" *:")
                    if typ in ("submit", "button"):
                        continue
                    if typ == "checkbox":
                        if re.search(r"teilnahmebeding|datenschutz|vedes.newsletter", label):
                            c.check()
                        elif c.is_checked():
                            return "uncertain", PRIZE
                        continue
                    field = {
                        "vorname": "first_name",
                        "nachname": "last_name",
                        "anrede": "salutation",
                        "e-mail": "email",
                        "e-mail-adresse": "email",
                    }.get(label)
                    if not field or not c.get_attribute("name"):
                        return "uncertain", PRIZE
                    fields[c.get_attribute("name")] = field
                set_contact(form, fields, require_profile(args.entrant, fields.values()))
                before = set(shown.splitlines())
            return "uncertain", PRIZE

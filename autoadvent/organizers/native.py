"""Submit an identified first-party HTML entry form through its own submit button."""

from collections import Counter
from contextlib import closing
from datetime import datetime
import re
from urllib.parse import parse_qsl, urljoin, urlsplit

from playwright.sync_api import Error as BrowserError

from autoadvent.organizers.aida import wait_for_human
from autoadvent.entry import (
    AUTOCOMPLETE_FIELDS,
    FIELD_LABELS,
    country_aliases,
    email_step_on_receipt,
    require_profile,
)
from autoadvent.explore import browser, digest, public_url, reachable_public
from autoadvent.organizers.harz import visual_review
from autoadvent.main import claim, confirm, flag_email, now, store
from autoadvent.organizers.smoke import RECEIPT, SmokeHold

REGENSBURG = "https://www.regensburger-nachrichten.de/adventskalender"
REG_POST = urljoin(
    REGENSBURG,
    "components/com_codedesign_adventskalender/assets/ajax/processing/adventskalender_process_data.php",
)
REG_RULES = "e122265c338e309dc8040dede18e44fca050f46964f25e773311b57fd1439196"
REG_FIELDS = {
    "firstname": "first_name",
    "surname": "last_name",
    "street": "street_and_number",
    "postalcode": "address.postal_code",
    "city": "address.city",
    "email": "email",
}
SUBMIT = re.compile(
    r"^(?:(?:jetzt |am gewinnspiel )?teilnehmen|teilnahme senden!?|abschicken|absenden|submit entry|enter giveaway)$",
    re.I,
)


def verification_traffic(req):
    u = urlsplit(req.url)
    return (
        u.scheme == "https"
        and u.hostname in ("www.google.com", "www.recaptcha.net", "www.gstatic.com", "recaptcha.google.com")
        and u.path.startswith("/recaptcha/")
    )


class NativeRequests:
    def __init__(self, source):
        self.origin = urlsplit(source).netloc
        self.private = False
        self.reserve = None
        self.sent = False
        self.status = None
        self.page_url = self.endpoint = None
        self.expected = None
        self.has_widget = False
        self.ajax = False
        self.accepted = False

    def __call__(self, route):
        req = route.request
        u = urlsplit(req.url)
        if verification_traffic(req):
            return route.continue_()
        if u.scheme != "https" or u.netloc != self.origin:
            return route.abort()
        if not self.private and req.method == "GET":
            return route.continue_()
        if (
            not self.reserve
            or self.sent
            or req.url != self.endpoint
            or req.method != "POST"
            or req.frame.parent_frame is not None
            or req.frame.url != self.page_url
            or (req.resource_type not in ("xhr", "fetch") if self.ajax else not req.is_navigation_request())
            or not req.headers.get("content-type", "").startswith("application/x-www-form-urlencoded")
        ):
            return route.abort()
        try:
            fields = parse_qsl(req.post_data or "", strict_parsing=True, keep_blank_values=True)
            regular = [(k, v) for k, v in fields if k != "g-recaptcha-response"]
            if (
                self.has_widget != (len(fields) == len(regular) + 1)
                or len(fields) - len(regular) > 1
                or Counter(regular) != Counter(self.expected)
                or not self.reserve()
            ):
                return route.abort()
            self.sent = True
            response = route.fetch(max_redirects=0, max_retries=0, timeout=25000)
            self.status = response.status
            if self.ajax and 200 <= response.status < 300:
                self.accepted = response.body() == b"success"
            if 300 <= self.status < 400:
                dest = urljoin(req.url, response.headers.get("location", ""))
                if (
                    self.status in (302, 303)
                    and response.headers.get("location")
                    and public_url("", dest) == dest
                    and urlsplit(dest).scheme == "https"
                    and urlsplit(dest).netloc == self.origin
                    and not urlsplit(dest).query
                ):
                    response = req.frame.page.context.request.get(dest, max_redirects=0, timeout=12000)
                    self.status = response.status
                if 300 <= self.status < 400:
                    return route.fulfill(status=502, body="Receipt requires review.")
            return route.fulfill(response=response)
        except (ValueError, BrowserError):
            return route.abort()


def regensburg_form(page, day):
    area = page.locator(".layout_adventskalender")
    rules = area.locator(".layout_adventskalender_teilnahmebedingungen_inner")
    if digest(" ".join(rules.text_content().split())) != REG_RULES:
        raise SmokeHold("The Regensburg participation instructions changed.")
    door = area.locator(".adventskalender_day_current a.href_day")
    if door.count() != 1 or door.inner_text().strip() != str(day.day):
        raise SmokeHold("Today's Regensburg door is closed.")
    door.click()
    heading = area.get_by_role(
        "heading", name=f"Tagespreise für den {day.day:02}. Dezember {day.year}", exact=True
    )
    heading.wait_for(state="visible")
    form = area.locator("form#adventskalender_form")
    radios = form.locator("input[type=radio][name=item_id]")
    if not radios.count():
        raise SmokeHold("No current prize choice.")
    first = radios.first
    prize = first.evaluate("e=>e.labels[0].innerText.trim()")
    if not prize or not any(
        title.strip() in prize for title in area.locator("h2").all_inner_texts() if title.strip()
    ):
        raise SmokeHold("The current prize and form choice do not match.")
    names = set(
        form.locator("input[name],button[name],textarea[name],select[name]").evaluate_all(
            "els=>els.map(e=>e.name)"
        )
    )
    expected = {
        *REG_FIELDS,
        "item_id",
        "description",
        "datenschutz",
        "check_hauptgewinn",
        "country_id",
        "country_state_id",
        "teilnahme_senden",
    }
    if (
        names - {"g-recaptcha-response"} != expected
        or form.locator("[name=country_id]").input_value() != "1"
        or form.locator("[name=country_state_id]").input_value() != "2"
        or form.get_by_role("link", name="Datenschutz", exact=True).get_attribute("href") != "/datenschutz"
    ):
        raise SmokeHold("Regensburg's form fields changed.")
    form.locator("[name=check_hauptgewinn]").uncheck()
    first.check()
    return form, prize, REG_FIELDS, [form.locator("[name=datenschutz]")]


def ordinary_form(page):
    candidates = [
        f
        for f in page.locator("form[method=post i]").all()
        if f.get_by_role("button", name=SUBMIT).count() == 1 and f.is_visible()
    ]
    if len(candidates) != 1:
        raise SmokeHold("No unique standard entry form and submit button.")
    form = candidates[0]
    fields, consents = {}, []
    for c in form.locator("input,textarea,select,button").all():
        meta = c.evaluate("""e=>({name:e.name,type:e.type, required:e.required || e.getAttribute('aria-required')==='true',
           auto:e.autocomplete || '', label:[...(e.labels||[])].map(x=>x.innerText).join(' ').trim(),
           visible:!!e.getClientRects().length, disabled:e.disabled})""")
        name, typ = meta["name"], meta["type"]
        label = " ".join(meta["label"].lower().strip(" *").split())
        if meta["disabled"] or typ in ("submit", "button", "reset"):
            continue
        if typ == "hidden":
            if not re.fullmatch(r"(?:_?(?:csrf|token|nonce)(?:_token)?|[a-f0-9]{32})", name, re.I):
                raise SmokeHold("The form has an unreviewed hidden field.")
            continue
        if name == "g-recaptcha-response" and not meta["visible"]:
            continue
        if not name or not meta["visible"] or typ in ("password", "file", "radio"):
            raise SmokeHold("This form needs a custom field, quiz or sign-in workflow.")
        if typ == "checkbox":
            if re.search(r"newsletter|werbung|marketing", label) and not meta["required"]:
                c.uncheck()
            elif (
                meta["required"]
                and re.search(r"teilnahmebedingungen|datenschutz|participation terms", label)
                and not re.search(r"newsletter|werbung|marketing", label)
            ):
                consents.append(c)
            elif c.is_checked() or meta["required"]:
                raise SmokeHold("An additional consent needs review.")
            continue
        if c.input_value() and typ != "select-one":
            raise SmokeHold("The contact form is not blank.")
        if not meta["required"]:
            continue
        field = AUTOCOMPLETE_FIELDS.get(meta["auto"]) or FIELD_LABELS.get(label)
        if not field or name in fields or typ not in ("text", "tel", "email", "select-one", "date"):
            raise SmokeHold("A required field has no verified profile mapping.")
        fields[name] = field
    if "email" not in fields.values():
        raise SmokeHold("No required entrant email in the identified form.")
    return form, fields, consents


def set_contact(form, fields, entrant):
    for name, field in fields.items():
        # Names come from the form. Match DOM properties without interpolating a CSS selector.
        if not re.fullmatch(r"[a-zA-Z0-9_.\[\]-]{1,100}", name):
            raise SmokeHold("Unsupported field name.")
        control = form.locator(f'[name="{name}"]')
        if control.count() != 1:
            raise SmokeHold("Ambiguous contact field.")
        if field == "street_and_number":
            value = entrant["address"]["street"].strip() + " " + entrant["address"]["house_number"].strip()
        else:
            value = entrant
            for part in field.split("."):
                value = value[part]
        if control.evaluate("e=>e.tagName") == "SELECT":
            aliases = {str(value).casefold().rstrip(".")}
            if field == "address.country_code":
                aliases = country_aliases(value)
            if field == "salutation":
                if aliases & {"mr", "herr"}:
                    aliases.update(["mr", "herr"])
                if aliases & {"ms", "mrs", "frau"}:
                    aliases.add("frau")
            matches = [
                o["value"]
                for o in control.locator("option").evaluate_all(
                    "els=>els.map(e=>({label:e.text,value:e.value}))"
                )
                if o["value"]
                and (o["label"].strip().casefold().rstrip(".") in aliases or o["value"].casefold() in aliases)
            ]
            if len(matches) != 1:
                raise SmokeHold("A required select option needs review.")
            control.select_option(value=matches[0])
        else:
            control.fill(str(value))


def native_entry(args, row, day, profile, settings, live, current):
    specific = row["source_url"] == REGENSBURG
    target = REGENSBURG if specific else row["entry_url"]
    if (
        not target
        or public_url("", target) != target
        or urlsplit(target).scheme != "https"
        or urlsplit(target).netloc != urlsplit(row["source_url"]).netloc
    ):
        raise SmokeHold("No verified first-party entry URL.")
    reachable_public(target)
    guard = NativeRequests(target)
    with browser(background=live, interactive=True, request_guard=guard) as page:
        response = page.goto(target, wait_until="domcontentloaded", timeout=25000)
        if not response or not response.ok or page.url != target:
            raise SmokeHold("The current public form could not be reached.")
        if specific:
            form, prize, fields, consents = regensburg_form(page, day)
        else:
            prize = row["prize"]
            if prize not in page.locator("body").inner_text():
                raise SmokeHold("The screened prize is missing from the entry page.")
            form, fields, consents = ordinary_form(page)
        guard.page_url = page.url
        guard.endpoint = urljoin(page.url, form.get_attribute("action") or page.url)
        if specific:
            if guard.endpoint != REGENSBURG:
                raise SmokeHold("The organizer changed the Regensburg form action.")
            guard.ajax = True
            guard.endpoint = REG_POST
        if (
            urlsplit(guard.endpoint).netloc != guard.origin
            or urlsplit(guard.endpoint).scheme != "https"
            or public_url("", guard.endpoint) != guard.endpoint
            or (form.get_attribute("method") or "").upper() != "POST"
        ):
            raise SmokeHold("The form recipient needs review.")
        widget = form.locator('iframe[title="reCAPTCHA"]')
        if form.locator(".g-recaptcha").count():
            widget.wait_for(state="attached", timeout=10000)
        guard.has_widget = widget.count() == 1
        other_frames = form.locator('iframe:not([title="reCAPTCHA"])').evaluate_all(
            "els=>els.some(e=>e.offsetWidth || e.offsetHeight || (e.getAttribute('src') && e.getAttribute('src')!=='about:blank'))"
        )
        if (
            other_frames
            or not guard.has_widget
            and re.search(r"captcha|kein roboter|turnstile", form.inner_text(), re.I)
        ):
            raise SmokeHold("This verification widget needs a different browser handoff.")
        visual_review(form, settings, gate=guard.has_widget)
        if not live:
            return ("ready_captcha" if guard.has_widget else "ready"), prize
        guard.private = True
        paths = set(fields.values())
        if "street_and_number" in paths:
            paths.remove("street_and_number")
            paths.update(("address.street", "address.house_number"))
        set_contact(form, fields, require_profile(args.entrant, paths))
        for consent in consents:
            consent.check()

        def form_values():
            return [
                tuple(x)
                for x in form.evaluate("""f=>[...new FormData(f).entries()]
                    .filter(([name])=>name!=='g-recaptcha-response')""")
            ]

        ordinary_fields = form_values()
        if guard.has_widget:
            wait_for_human(page, form, row["organizer"])
        button = form.get_by_role("button", name=SUBMIT)
        if (
            button.count() != 1
            or page.url != guard.page_url
            or not form.evaluate("e=>e.checkValidity()")
            or any(not c.is_checked() for c in consents)
            or form_values() != ordinary_fields
        ):
            raise SmokeHold("The current entry form needs attention.")
        key = row["giveaway_id"] + ":" + day.isoformat() if specific else row["entry_key"]
        before = set(page.locator("body").inner_text().splitlines())
        original_document = page.evaluate("performance.timeOrigin")
        # Compare the native request with ordinary successful form controls. The organizer's
        # verification field stays opaque and is sent only through the browser's own submission.
        guard.expected = ordinary_fields
        submit_name = button.get_attribute("name")
        if submit_name and not guard.ajax:
            guard.expected.append((submit_name, button.get_attribute("value") or ""))
        with closing(store(args.ledger)) as db:

            def reserve():
                return (
                    now().date() == day
                    and current()
                    and (specific or datetime.fromisoformat(row["deadline_at"]) > now())
                    and claim(db, profile, key, recipient=guard.page_url)
                )

            guard.reserve = reserve
            try:
                with page.expect_response(
                    lambda r: r.url == guard.endpoint and r.request.method == "POST", timeout=20000
                ):
                    button.click()
                if not guard.ajax:
                    page.wait_for_function(
                        "previous => performance.timeOrigin !== previous && document.readyState !== 'loading'",
                        arg=original_document,
                        timeout=8000,
                    )
            except BrowserError:
                pass
            if not guard.sent:
                raise SmokeHold("The native form did not send an approved request.")
            try:
                after = page.locator("body").inner_text(timeout=5000)
            except BrowserError:
                after = ""
            receipt = " ".join(t for t in after.splitlines() if t not in before)
            if guard.status and 200 <= guard.status < 300:
                if email_step_on_receipt(receipt):
                    flag_email(db, profile, key)
                    return "confirm_email", prize
                confirmed = guard.accepted if guard.ajax else bool(RECEIPT.search(receipt))
                if confirmed:
                    confirm(db, profile, key)
                    return "confirmed", prize
            return "uncertain", prize

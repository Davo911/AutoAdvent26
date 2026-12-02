"""AIDA's 2026 door 1, using the visible organizer form and human verification."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
from hashlib import sha256
import re
from urllib.parse import urljoin, urlsplit

from playwright.sync_api import Error as BrowserError, TimeoutError as BrowserTimeout, expect

from autoadvent.entry import email_step_on_receipt, require_profile
from autoadvent.explore import BERLIN, browser, write_json
from autoadvent.main import claim, confirm, draft_answer, flag_email, ledger_states, now, read_json, store
from autoadvent.organizers.smoke import RECEIPT, SmokeHold
from autoadvent.vision import blank_form_image, load_settings, review_image

ORIGIN = "https://aida.de"
CAMPAIGN = ORIGIN + "/buchung/aktionen/adventskalender"
PAGE = ORIGIN + "/buchung/angebote#tuerchen1"
ENDPOINT = ORIGIN + "/content/aida/deutschland/de.html/leadGenerationForm.html"
TERMS = ORIGIN + "/content/dam/aida/de/medien/kreuzfahrt/campaign/adventskalender/TNB_Adventskalender2026.pdf"
TERMS_HASH = "1d802ff0cb5f589a5602148e05b29bb083380bf4d74ef71e12018993c4a9d20c"
ID = "2026-59881802ce6a15b37b65"
KEY = ID + ":2026-12-01"  # One entry per door, even if entered on a later date.
START = datetime(2026, 12, 1, 0, 1, tzinfo=BERLIN)
END = datetime(2026, 12, 30, 23, 59, tzinfo=BERLIN)
FIELDS = sorted(("answer1", "title", "firstName", "lastName", "email", "birthDate", "conditionsAccept"))
PERSONAL = {"firstName": "first_name", "lastName": "last_name", "email": "email",
            "title": "salutation", "birthDate": "date_of_birth"}


def approval(profile):
    return dict(profile_id=profile, entry_key=KEY, endpoint=ENDPOINT, fields=FIELDS)


def inventory_ok(report, pending, at):
    return (not report.get("fixture_run") and ID not in pending and START <= at < END
            and report["run_date"] == at.date().isoformat()
            and any(r["giveaway_id"] == ID and r["source_url"] == CAMPAIGN and r["entry_url"] == PAGE
                    and not r.get("pending_reassessment") and r["verdict"] != "skip"
                    and r["entry_key"] in (None, KEY)
                    for r in report["entries"]))


class AidaRequests:
    """Keep the contact form within its approved recipient and allow a single transmission."""
    def __init__(self, form_page=PAGE):
        self.form_page = form_page
        self.private = False
        self.claim = None
        self.sent = False
        self.received = False

    def __call__(self, route):
        req = route.request
        url = urlsplit(req.url)
        if url.scheme != "https":
            return route.abort()
        if req.url == ENDPOINT and req.method == "POST":
            if (self.sent or not self.claim or req.frame.parent_frame is not None
                    or req.frame.url != self.form_page or not self.claim()):
                return route.abort()
            self.sent = True
            try:
                # Forward the browser's own submission. Do not follow a redirect with the contact payload.
                response = route.fetch(max_redirects=0, max_retries=0, timeout=25000)
                self.received = 200 <= response.status < 300
                if 300 <= response.status < 400:
                    return route.fulfill(status=502, body="Receipt requires manual verification.")
                return route.fulfill(response=response)
            except BrowserError:
                return route.abort()
        if not self.private:
            if req.method == "GET" or url.hostname in ("www.google.com", "www.recaptcha.net"):
                return route.continue_()
        # Leave the widget's normal browser traffic alone during the user's verification.
        elif url.netloc in ("www.google.com", "www.recaptcha.net", "www.gstatic.com", "recaptcha.google.com") and url.path.startswith("/recaptcha/"):
            return route.continue_()
        return route.abort()


def inspect_door(page):
    response = page.goto(PAGE, wait_until="load", timeout=35000)
    if not response or not response.ok or page.url != PAGE:
        raise SmokeHold("AIDA's door did not load.")
    if not page.get_by_role("link", name=re.compile(r"1\.000 € AIDA Gutschein gewinnen Adventskalender Türchen 1\b")).count():
        raise SmokeHold("Door 1 or its advertised prize changed.")
    page.get_by_role("heading", name="Welcher Knutschmoment ist Ihr Favorit?", exact=True).wait_for()
    if not page.get_by_text("Knutschmoment 1", exact=True).count():
        raise SmokeHold("The previewed photo is no longer offered.")
    page.get_by_role("textbox", name="Bitte nicht mehr als 100 Zeichen verwenden:").fill("Knutschmoment 1")
    page.get_by_role("button", name="Weiter", exact=True).click()
    return inspect_contact(page, page, PAGE)


def inspect_contact(page, scope, form_page):
    form = scope.locator("form").filter(has=page.get_by_role("button", name="Abschicken", exact=True))
    form.wait_for()
    if (urljoin(page.url, form.get_attribute("action") or "") != ENDPOINT
            or (form.get_attribute("method") or "").upper() != "POST"):
        raise SmokeHold("AIDA's form recipient or method changed.")
    required = form.locator("[name][required]").evaluate_all("els => els.map(e=>e.name).sort()")
    controls = form.locator("input[name], select[name], textarea[name]").evaluate_all("els => els.map(e=>e.name).sort()")
    if (required != sorted((*PERSONAL, "conditionsAccept"))
            or [n for n in controls if n != "g-recaptcha-response"] != sorted((*required, ":formstart", "_charset_", "nlSubscription"))):
        raise SmokeHold("AIDA's required contact fields changed.")
    optional = form.locator('input[type=checkbox][name=nlSubscription]')
    if optional.count() != 1 or optional.is_checked():
        raise SmokeHold("AIDA's optional newsletter selection needs review.")
    href = form.get_by_role("link", name="Teilnahmebedingungen", exact=True).get_attribute("href")
    if urljoin(form_page, href or "") != TERMS:
        raise SmokeHold("AIDA's participation terms moved.")
    terms = page.context.request.get(TERMS, max_redirects=0, timeout=12000)
    if not terms.ok or sha256(terms.body()).hexdigest() != TERMS_HASH:
        raise SmokeHold("AIDA's participation terms could not be verified.")
    form.locator('iframe[title="reCAPTCHA"]').wait_for()
    return form


def fill_form(form, entrant):
    salutation = entrant["salutation"].strip().lower().rstrip(".")
    title = {"mr": "Herr", "herr": "Herr", "mrs": "Frau", "ms": "Frau", "frau": "Frau"}.get(salutation)
    if not title:
        raise SmokeHold("The profile salutation does not match an offered option.")
    for fmt in ("%d.%m.%Y", "%Y-%m-%d"):
        try:
            birthday = datetime.strptime(entrant["date_of_birth"].strip(), fmt).strftime("%d.%m.%Y")
            break
        except ValueError:
            continue
    else:
        raise SmokeHold("Check the date of birth in the local profile.")
    form.locator('[name=title]').select_option(label=title)
    for name in ("email", "firstName", "lastName", "birthDate"):
        value = birthday if name == "birthDate" else entrant[PERSONAL[name]].strip()
        form.locator(f'[name="{name}"]').fill(value)
    box = form.locator('input[name=conditionsAccept]')
    if not box.is_checked():
        form.locator("label:has(input[name=conditionsAccept])").click(position={"x": 8, "y": 10})
    if not box.is_checked() or form.locator('[name=nlSubscription]').is_checked():
        raise SmokeHold("Check AIDA's consent selections.")


def submit_once(page, form, gate, db, profile, current, key=KEY):
    button = form.get_by_role("button", name="Abschicken", exact=True)
    before = page.locator("body").inner_text()
    if page.url != gate.form_page or RECEIPT.search(before) or not current():
        raise SmokeHold("AIDA's page or approval changed before submission.")
    def reserve():
        return current() and claim(db, profile, key)
    gate.claim = reserve
    try:
        try:
            with page.expect_response(lambda r: r.url == ENDPOINT and r.request.method == "POST", timeout=35000):
                button.click(timeout=10000)
        except BrowserTimeout:
            pass
        if not gate.sent:
            raise SmokeHold("No approved AIDA submission left the browser. Check the form and ledger.")
        if gate.received:
            try:
                page.get_by_text(RECEIPT).first.wait_for(state="visible", timeout=7000)
            except BrowserTimeout:
                pass
            if urlsplit(page.url).netloc == "aida.de":
                after = page.locator("body").inner_text()
                if email_step_on_receipt(after) and not email_step_on_receipt(before):
                    flag_email(db, profile, key)
                    return "Check your email to confirm the AIDA entry."
                if RECEIPT.search(after):
                    confirm(db, profile, key)
                    return "AIDA confirmed the entry."
    except BrowserError:
        if not gate.sent:
            raise SmokeHold("The AIDA window closed before the script sent an entry.")
    finally:
        gate.claim = None
    return "AIDA entry uncertain. Check for an organizer receipt. Duplicate protection is active."


def run_aida(args, report, profile, pending):
    def available():
        return inventory_ok(report, pending, now()) and read_json(args.report) == report
    if not available():
        raise SmokeHold("AIDA door 1 requires a current, non-pending screening and an open entry window.")
    records = ledger_states(args.ledger, profile)
    if KEY in records or ID in records:
        raise SmokeHold("This AIDA entry is already recorded: " + (records.get(KEY) or records[ID]))
    expected = approval(profile)
    def authorized():
        try:
            return available() and read_json(args.approvals) == [expected]
        except (OSError, ValueError):
            return False
    if args.aida_live and not authorized():
        raise SmokeHold("Use --aida-prepare to generate the exact approval for this profile and door.")
    gate = AidaRequests()
    with browser(visible=True, request_guard=gate, interactive=True) as page:
        form = inspect_door(page)
        # Review only the blank public form. Omit third-party frames from the image.
        png = blank_form_image(form, mask_frames=True)
        with ThreadPoolExecutor(max_workers=1) as worker:
            if not worker.submit(review_image, load_settings(args.config), png, human_verification=True).result():
                raise SmokeHold("DeepSeek held the public AIDA form for review.")
        if args.aida_prepare:
            write_json(args.output, [expected])
            print(f"AIDA door 1 verified. Approval saved to {args.output}.")
            return
        if page.url != PAGE or urljoin(page.url, form.get_attribute("action") or "") != ENDPOINT or not authorized():
            raise SmokeHold("The AIDA page or approval changed before the profile was loaded.")
        gate.private = True
        fill_form(form, require_profile(args.entrant, PERSONAL.values()))
        print("AIDA is filled. Complete reCAPTCHA in this Chrome window. The script will press Abschicken once.", flush=True)
        checkbox = form.frame_locator('iframe[title="reCAPTCHA"]').get_by_role("checkbox")
        try:
            expect(checkbox).to_be_checked(timeout=10 * 60 * 1000)
        except (AssertionError, BrowserError):
            raise SmokeHold("Human verification did not finish. No entry was sent.")
        if (form.locator('[name=nlSubscription]').is_checked()
                or not form.locator('[name=conditionsAccept]').is_checked()
                or not checkbox.is_checked() or urljoin(page.url, form.get_attribute("action") or "") != ENDPOINT):
            raise SmokeHold("AIDA's verification, consent or recipient changed before submission.")
        with closing(store(args.ledger)) as db:
            print(submit_once(page, form, gate, db, profile, authorized), flush=True)


def daily_aida(args, row, day, profile, settings, live, current):
    """Follow today's published AIDA door. Only use the quiz and contact form inside that door."""
    from autoadvent.organizers.harz import visual_review
    guard = AidaRequests()
    key = f"{ID}:{day}"
    with browser(background=True, interactive=True, request_guard=guard) as page:
        if day.isoformat() == "2026-12-01":
            form = inspect_door(page)
            prize = "1.000 € AIDA Gutschein"
        else:
            response = page.goto(CAMPAIGN, wait_until="domcontentloaded", timeout=35000)
            if not response or not response.ok or page.url != CAMPAIGN:
                raise SmokeHold("AIDA calendar unavailable.")
            anchor = f"tuerchen{day.day}"
            links = page.locator(f'a[href$="#{anchor}"]')
            links.first.wait_for(state="attached")
            targets = {urljoin(CAMPAIGN, href) for href in links.evaluate_all("els=>els.map(e=>e.getAttribute('href'))")}
            if len(targets) != 1:
                raise SmokeHold("AIDA has no unique published link for today's door.")
            target = targets.pop()
            if urlsplit(target).scheme != "https" or urlsplit(target).netloc != "aida.de":
                raise SmokeHold("AIDA's door recipient changed.")
            response = page.goto(target, wait_until="load", timeout=35000)
            if not response or not response.ok or page.url != target:
                raise SmokeHold("AIDA's published door did not load.")
            guard.form_page = target
            # A page may contain several doors. Bind the quiz and contact form to the same section.
            marker = page.locator(f'[id="{anchor}"]')
            if marker.count() != 1:
                raise SmokeHold("AIDA's current door section needs reassessment.")
            scope = marker.locator("xpath=ancestor-or-self::*[.//form and .//button[normalize-space(.)='Weiter']][1]")
            if scope.count() != 1 or scope.locator('[id^="tuerchen"]').count() > 1:
                raise SmokeHold("AIDA's quiz is not uniquely bound to today's door.")
            sources = [s for s in scope.locator("h1,h2,h3,h4,p,legend").all_inner_texts() if s.strip()]
            prizes = [s for s in sources if re.search(r"gewinnen|gewinne[n]? sie", s, re.I) and re.search(r"gutschein|reise|€|euro", s, re.I)]
            if not prizes:
                raise SmokeHold("AIDA's current prize needs evidence.")
            prize = prizes[0][:240]
            evidence = [dict(quote=s[:1200], url=target) for s in sources[:65]]
            answer = draft_answer(dict(giveaway_id=ID, evidence=evidence), lambda: settings)
            if answer["kind"] != "factual" or not answer["answer"]:
                raise SmokeHold("AIDA's quiz needs a sourced answer or a personal preference.")
            field = scope.get_by_role("textbox")
            if field.count() != 1 or not field.is_visible():
                raise SmokeHold("AIDA's quiz controls changed.")
            field.fill(answer["answer"])
            scope.get_by_role("button", name="Weiter", exact=True).click()
            form = inspect_contact(page, scope, target)
        visual_review(form, settings, gate=True)
        if not live:
            return "ready_captcha", prize
        guard.private = True
        fill_form(form, require_profile(args.entrant, PERSONAL.values()))
        wait_for_human(page, form, "AIDA")
        if (form.locator('[name=nlSubscription]').is_checked() or not form.locator('[name=conditionsAccept]').is_checked()
                or urljoin(page.url, form.get_attribute("action") or "") != ENDPOINT):
            raise SmokeHold("AIDA's consent or recipient changed.")
        with closing(store(args.ledger)) as db:
            submit_once(page, form, guard, db, profile, current, key)
        from autoadvent.main import email_keys
        status = ledger_states(args.ledger, profile).get(key, "uncertain")
        return ("confirm_email" if key in email_keys(args.ledger, profile) else status), prize


def wait_for_human(page, form, organizer):
    frame = form.locator('iframe[title="reCAPTCHA"]')
    if frame.count() != 1:
        raise SmokeHold("The human verification widget changed.")
    page.bring_to_front()
    frame.scroll_into_view_if_needed()
    print(f"{organizer} · Complete the CAPTCHA in Chrome. The script will submit once.", flush=True)
    box = form.frame_locator('iframe[title="reCAPTCHA"]').get_by_role("checkbox")
    try:
        expect(box).to_be_checked(timeout=10 * 60 * 1000)
    except (AssertionError, BrowserError):
        raise SmokeHold("Human verification did not finish.")

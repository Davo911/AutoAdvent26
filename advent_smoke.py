"""One reviewed real browser workflow. No submission takes place during preparation."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
import json
import re
import secrets
from urllib.parse import parse_qsl, urljoin, urlsplit

from bs4 import BeautifulSoup
from playwright.sync_api import Error as BrowserError

from advent_entry import (Checkbox, ChoiceQuiz, email_step_on_receipt, new_profile_field,
                          quiz_choice, require_profile, required_consents)
from advent_explore import BERLIN, blank, browser, digest, fetch
from advent_main import claim, confirm, flag_email, ledger_states, now, read_json, store
from advent_vision import blank_form_image, load_settings, review_image

ORIGIN = "https://www.trassenheide.de"
CAMPAIGN = ORIGIN + "/de/jetzt-mitmachen"
FORM = ORIGIN + "/fragen?view=question"
ENDPOINT = ORIGIN + "/component/advent?view=question"
TERMS = ORIGIN + "/weihnachtsgewinnspiel/teilnahmebedingungen"
REFERENCE = ORIGIN + "/erleben/ausfluege-erlebnisse/freizeitanbieter-in-trassenheide"
RULES_DIGEST = "a9791510b98d31d0dc5ba20b7a14c8157adbb95e00d9efbacb34f1108e565285"
DAY = "2026-12-01"
QUESTION = "Welche dieser Freizeiteinrichtungen kann man im Ostseebad Trassenheide besuchen?"
ANSWER = "Eine Sandskulpturenausstellung"
PRIZE = 'Wertgutschein 100 € - Campingplatz "Ostseeblick" Trassenheide'
PERSONAL_FIELDS = ("firstname", "name", "email", "zip", "city")
PROFILE_PATHS = ("first_name", "last_name", "email", "address.postal_code", "address.city", "date_of_birth")
CHECKBOXES = (Checkbox("legal", "1", True), Checkbox("newsletter", "1", False))
FIELDS = sorted((*PERSONAL_FIELDS, "answer", "legal"))
RECEIPT = re.compile(r"(?:(?:vielen dank|danke) für (?:ihre|deine) teilnahme|(?:ihre|deine) teilnahme (?:wurde|war) erfolgreich|(?:ihre|deine) antwort wurde (?:erfolgreich )?(?:gespeichert|übermittelt|registriert)|du hast (?:erfolgreich )?teilgenommen|sie haben (?:erfolgreich )?teilgenommen)", re.I)


class SmokeHold(Exception):
    """A fixed diagnostic containing no entrant values."""


class PublicHurdle(SmokeHold):
    """The public form or organizer instructions need another look."""


def public_text(url):
    actual, doc = fetch(url)
    if actual != url:
        raise PublicHurdle("Organizer URL changed")
    return " ".join(doc.stripped_strings)


def check_rules():
    text = public_text(TERMS)
    start = text.find("§ 1 Gewinnspiel")
    end = text.find("Ostseebad Trassenheide, 09.11.2026", start)
    if start < 0 or end <= start or digest(text[start:end]) != RULES_DIGEST:
        raise PublicHurdle("Organizer rules changed; review them before entry")
    support = 'Sandskulpturen-Ausstellung "Die Welt aus Sand"'
    if support not in public_text(REFERENCE):
        raise PublicHurdle("The sourced quiz answer needs review")
    return support


def profile_fields(profile, day):
    birth = None
    for fmt in ("%Y-%m-%d", "%d.%m.%Y"):
        try:
            birth = datetime.strptime(profile["date_of_birth"], fmt).date()
            break
        except ValueError:
            continue
    if birth is None or day.year - birth.year - ((day.month, day.day) < (birth.month, birth.day)) < 18:
        raise SmokeHold("Adult eligibility could not be established")
    fields = dict(firstname=profile["first_name"], name=profile["last_name"], email=profile["email"],
                  zip=profile["address"]["postal_code"], city=profile["address"]["city"])
    if not all(isinstance(v, str) and v.strip() for v in fields.values()):
        raise SmokeHold("A required entrant field is missing")
    return fields


def choose_row(report, pending, profile, records, approvals):
    day = now().date()
    if report.get("fixture_run") or report["run_date"] != day.isoformat() or day.isoformat() != DAY:
        raise SmokeHold("No reviewed smoke workflow for this report date")
    ident = blank("", CAMPAIGN, day)["giveaway_id"]
    key = f"{ident}:{DAY}"
    candidates = [r for r in report["entries"] if r["source_url"] == CAMPAIGN and r["giveaway_id"] == ident
                  and ident not in pending and not r.get("pending_reassessment") and r["verdict"] != "skip"
                  and r["automation_permission"] != "prohibited" and r["entry_key"] in (None, key)
                  and (not r["deadline_at"] or datetime.fromisoformat(r["deadline_at"]) > now())]
    if records.get(key) or records.get(ident):
        raise SmokeHold("This entrant and door are already recorded: " + (records.get(key) or records[ident]))
    approval = dict(profile_id=profile, entry_key=key, endpoint=ENDPOINT, fields=FIELDS)
    if approvals is not None and (not isinstance(approvals, list) or approvals.count(approval) != 1):
        raise SmokeHold("Missing exact approval. Use --smoke-prepare to inspect the requested entry")
    if not candidates:
        raise SmokeHold("No eligible reviewed smoke target in the current inventory")
    return secrets.choice(candidates), approval


def inspect_form(page, profile_path=None):
    response = page.goto(FORM, wait_until="domcontentloaded")
    if not response or response.status != 200 or page.url != FORM:
        raise PublicHurdle("The expected public door did not load")
    form = page.locator("form[method=post]")
    if form.count() != 1 or urljoin(page.url, form.get_attribute("action")) != ENDPOINT:
        raise PublicHurdle("Entry form recipient changed")
    text = " ".join(form.inner_text().split())
    if not all(t in text for t in (QUESTION, "01.12.2026", ANSWER)) or PRIZE not in " ".join(page.locator("body").inner_text().split()):
        raise PublicHurdle("The door, question or prize changed")
    if form.get_by_text("Hinweis zu den Teilnahmebedingungen und Datenschutz!", exact=True).get_attribute("href") != urlsplit(TERMS).path:
        raise PublicHurdle("Legal notice changed")
    names = form.locator("[name]").evaluate_all("els => els.map(e=>e.name)")
    tokens = [name for name in names if re.fullmatch(r"[a-f0-9]{32}", name)]
    known = {*PERSONAL_FIELDS, "answer", "street", "legal", "newsletter", "quest", "task", *tokens}
    if set(names) - known and profile_path:
        controls = form.locator("input[required], input[aria-required=true], select[required], select[aria-required=true]").evaluate_all(
            "els => els.filter(e => ['text','tel','email','select-one'].includes(e.type) && e.getClientRects().length)"
            ".map(e => [e.name,e.autocomplete || ''])")
        additional = [new_profile_field(n, a, "trassenheide") for n, a in controls if n and n not in known]
        if any(additional):
            require_profile(profile_path, [p for p in additional if p])
    if len(tokens) != 1 or sorted(names) != sorted([*PERSONAL_FIELDS, "answer", "answer", "answer", "street",
                                                     "legal", "newsletter", "quest", "task", tokens[0]]):
        raise PublicHurdle("Documented entry fields changed")
    for field in (*PERSONAL_FIELDS, "street"):
        if form.locator(f'[name="{field}"]').input_value():
            raise SmokeHold("The public form is not blank")
    if form.locator('[name="newsletter"]').get_attribute("required") is not None:
        raise PublicHurdle("Optional consent changed")
    form.locator('[name="newsletter"]').uncheck()
    if form.locator('[name="task"]').input_value() != "question.save" or form.locator('[name="quest"]').input_value() != "2":
        raise PublicHurdle("Round identity changed")
    if form.get_by_label(ANSWER, exact=True).get_attribute("value") != "b":
        raise PublicHurdle("Answer mapping changed")
    return form, tokens[0]


def receipt_destination(location):
    dest = urlsplit(urljoin(ENDPOINT, location))
    if (dest.scheme != "https" or dest.netloc != urlsplit(ORIGIN).netloc or dest.fragment
            or not re.fullmatch(r"/(?:de/)?(?:fragen|jetzt-mitmachen|component/advent)/?", dest.path)
            or any(k not in ("view", "layout", "Itemid") or not re.fullmatch(r"[a-zA-Z0-9_-]{1,24}", v)
                   for k,v in parse_qsl(dest.query, keep_blank_values=True, strict_parsing=True))):
        raise SmokeHold("Unrecognized receipt location")
    return dest.geturl()


class SinglePost:
    """Intercept the native form submission, claim the key, fetch exactly once, and show its response."""
    def __init__(self):
        self.private = False
        self.expected = None
        self.claim_key = None
        self.sent = False
        self.confirmed = False
        self.email_required = False
        self.detail = "No organizer acknowledgment was verified."

    def __call__(self, route):
        req = route.request
        u = urlsplit(req.url)
        if not self.private:
            if req.method == "GET" and u.scheme == "https" and u.netloc == urlsplit(ORIGIN).netloc:
                return route.continue_()
            return route.abort()
        if (self.sent or not self.expected or req.method != "POST" or req.url != ENDPOINT
                or not req.is_navigation_request() or now().date().isoformat() != DAY):
            return route.abort()
        try:
            pairs = parse_qsl(req.post_data or "", keep_blank_values=True, strict_parsing=True)
            if sorted(pairs) != sorted(self.expected.items()) or not self.claim_key():
                return route.abort()
            self.sent = True
            response = route.fetch(max_redirects=0, max_retries=0, timeout=20000)
            # Follow only an explicit POST-to-GET receipt redirect. Never repeat the POST.
            if response.status in (301, 302, 303) and response.headers.get("location"):
                dest = receipt_destination(response.headers["location"])
                response = req.frame.page.context.request.get(dest, max_redirects=0, max_retries=0, timeout=15000)
            if response.status != 200 or "text/html" not in response.headers.get("content-type", ""):
                raise SmokeHold(f"Organizer receipt unavailable (HTTP {response.status}).")
            body = response.body()
            if len(body) > 2_000_000:
                raise SmokeHold("Unexpected organizer response")
            charset = re.search(r"charset=([\w-]+)", response.headers.get("content-type", ""), re.I)
            doc = BeautifulSoup(body, "html.parser", from_encoding=charset[1] if charset else "utf-8")
            for tag in doc.select('script,style,template,noscript,[hidden]'):
                tag.decompose()
            receipt = " ".join(doc.stripped_strings)
            self.email_required = email_step_on_receipt(receipt)
            self.confirmed = bool(RECEIPT.search(receipt)) and not self.email_required
            return route.fulfill(status=200, content_type="text/html; charset=utf-8", body=str(doc))
        except Exception as exc:
            if isinstance(exc, SmokeHold):
                self.detail = str(exc)
            return route.fulfill(status=502, content_type="text/plain", body=self.detail)


def run_smoke(args, report, profile, pending):
    approvals = read_json(args.approvals) if args.smoke_live else None
    row, approval = choose_row(report, pending, profile, ledger_states(args.ledger, profile), approvals)
    print(f"Selected {row['organizer']} · December 1 · €100 Campingplatz Ostseeblick voucher", flush=True)
    support = check_rules()
    gate = SinglePost()
    with browser(background=True, request_guard=gate) as page:
        form, token = inspect_form(page, args.entrant if args.smoke_live else None)
        form.scroll_into_view_if_needed()
        print("Verified the daily question, prize, form fields, recipient and organizer rules.", flush=True)
        if args.smoke_prepare:
            print("Approval for an eligible first entry:\n" + json.dumps([approval], indent=2))
            return
        # Image stamping uses its own headless Playwright session. Keep all live page
        # operations on this thread; only the masked PNG crosses to the reviewer.
        choices = form.locator('input[name="answer"]').evaluate_all(
            "els => els.map(e => [e.labels[0].textContent.trim(), e.value])")
        quiz = ChoiceQuiz("answer", QUESTION, tuple(choices), (support,))
        settings = load_settings(args.config)
        if quiz_choice(quiz, settings) != "b":
            raise SmokeHold("DeepSeek could not verify the sourced quiz answer.")
        png = blank_form_image(form)
        with ThreadPoolExecutor(max_workers=1) as worker:
            clear = worker.submit(review_image, settings, png).result()
        if not clear:
            raise SmokeHold("Visual review held this entry; no submission attempted")
        gate.private = True
        fields = profile_fields(require_profile(args.entrant, PROFILE_PATHS), now().date())
        for name, value in fields.items():
            form.locator(f'[name="{name}"]').fill(value)
        form.get_by_label(ANSWER, exact=True).check()
        for box in CHECKBOXES:
            form.locator(f'[name="{box.name}"]').set_checked(box.required)
        gate.expected = dict(fields, **required_consents(CHECKBOXES), answer="b", street="", quest="2", task="question.save")
        gate.expected[token] = form.locator(f'[name="{token}"]').input_value()
        if read_json(args.report) != report:
            raise SmokeHold("The screening report changed during preparation")
        print("Blank-form visual check passed. Submitting once; newsletter unchecked.", flush=True)
        with closing(store(args.ledger)) as db:
            key = approval["entry_key"]
            gate.claim_key = lambda: claim(db, profile, key)
            try:
                with page.expect_navigation(wait_until="domcontentloaded", timeout=35000):
                    form.get_by_role("button", name="Abschicken").click(timeout=10000)
            except BrowserError:
                pass
            if not gate.sent:
                raise SmokeHold("No authorized POST was sent. Check the organizer form and ledger")
            try:
                gate.confirmed = gate.confirmed and bool(RECEIPT.search(page.locator("body").inner_text(timeout=3000)))
            except BrowserError:
                gate.confirmed = False
            if gate.email_required:
                flag_email(db, profile, key)
            elif gate.confirmed:
                confirm(db, profile, key)
            print("Organizer receipt confirmed." if gate.confirmed else
                  f"Entry uncertain. {gate.detail} Duplicate protection is active.", flush=True)
            print("Receipt window stays open for 60 seconds or until you close it.", flush=True)
            try:
                page.wait_for_event("close", timeout=60000)
            except BrowserError:
                pass

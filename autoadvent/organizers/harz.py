"""Daily browser workflow for the public Harz and Büsum calendar forms."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, datetime
import re
from urllib.parse import urlsplit

from playwright.sync_api import Error as BrowserError

from autoadvent.entry import ChoiceQuiz, email_step_on_receipt, quiz_choice, require_profile
from autoadvent.explore import BERLIN, browser, digest, fetch, write_json
from autoadvent.main import claim, confirm, flag_email, ledger_states, now, read_json, store
from autoadvent.organizers.smoke import SmokeHold
from autoadvent.vision import blank_form_image, load_settings, review_image
from autoadvent.workflow import CAPTCHA


IDENT = "2026-613cdce5c84d51cb3cc4"
CAMPAIGN = "https://adventskalender.harzinfo.de/"
CALENDARS = {
    CAMPAIGN: ("2026", "03dc7abb15a2881a44359259e0c4749b08466c53b2338379d94bd2358f8adbf6"),
    "https://adventskalender.buesum.de/": ("2026-01", "5f120791746aa0ab706b51b9ea13198516bdfdb1e472706ef030590ed3dc90be"),
}
FIELDS = {"given-name": ("first_name", "firstName"), "family-name": ("last_name", "lastName"),
          "email": ("email", "email")}
RECEIPT = re.compile(
    r"(?:danke|vielen dank) für (?:deine|die) (?:teilnahme|antwort)|"
    r"du (?:hast (?:bereits |erfolgreich )?teilgenommen|bist (?:jetzt |erfolgreich )?(?:dabei|im lostopf))|"
    r"(?:antwort|teilnahme) (?:wurde |ist |war )?(?:erfolgreich |bereits )?(?:gespeichert|eingegangen|registriert|erfolgreich)",
    re.I)


def supports_document(doc, day):
    kinds = {s["kind"] for s in doc["steps"]}
    return ("2026-12-01" <= day <= "2026-12-24" and doc["campaign_url"] in CALENDARS
            and doc["giveaway_id"] == "2026-" + digest(doc["campaign_url"])[:20]
            and {"open_door", "answer_question", "submit_entry"} <= kinds)


def check_document(report, doc, profile, records):
    day = now().date().isoformat()
    if not supports_document(doc, day):
        raise SmokeHold("No matching calendar adapter for this organizer and date.")
    row = next(r for r in report["entries"] if r["giveaway_id"] == doc["giveaway_id"])
    key = f"{doc['giveaway_id']}:{day}"
    if (report.get("fixture_run") or report["run_date"] != day or row.get("verdict") == "skip"
            or row["entry_key"] not in (None, key) or row["deadline_at"] and datetime.fromisoformat(row["deadline_at"]) <= now()):
        raise SmokeHold("The calendar is unavailable for this screening or date.")
    if doc["giveaway_id"] in records or key in records:
        raise SmokeHold("This door is already recorded for the entrant.")
    return dict(profile_id=profile, entry_key=key, endpoint=doc["campaign_url"] + "api/v3/participation-submissions",
                fields=sorted(["doorSlug", "optionId", "acceptTerms", "termsVersion", *(w for _, w in FIELDS.values())]))


class OneEntry:
    """Let the site's submit handler send its one native, checked request."""
    def __init__(self, campaign, day):
        self.campaign = campaign
        self.day = day
        self.door = campaign + f"tuerchen/{day.day:02}"
        self.endpoint = campaign + "api/v3/participation-submissions"
        self.private = False
        self.expected = None
        self.reserve = None
        self.sent = False
        self.status = None
        self.challenge_seen = False

    def __call__(self, route):
        req = route.request
        url = urlsplit(req.url)
        if CAPTCHA.search(url.netloc + url.path):
            self.challenge_seen = True
            return route.abort()
        if not self.private:
            if req.method == "GET" and url.scheme == "https" and url.netloc == urlsplit(self.campaign).netloc:
                return route.continue_()
            return route.abort()
        if (self.sent or self.challenge_seen or not self.expected or req.method != "POST" or req.url != self.endpoint
                or req.frame.url != self.door or now().date() != self.day):
            return route.abort()
        try:
            if req.post_data_json != self.expected or not self.reserve():
                return route.abort()
            self.sent = True
            response = route.fetch(max_redirects=0, max_retries=0, timeout=20000)
            self.status = response.status
            if 300 <= self.status < 400:
                return route.fulfill(status=502, body="Check the organizer receipt.")
            route.fulfill(response=response)
        except (ValueError, BrowserError):
            route.abort()


def visual_review(form, settings, gate=False, private_regions=()):
    png = blank_form_image(form, mask_frames=gate, private_regions=private_regions)
    with ThreadPoolExecutor(max_workers=1) as pool:
        if not pool.submit(review_image, settings, png, human_verification=gate).result():
            raise SmokeHold("DeepSeek requested review of the public blank form.")


def inspect(page, settings, guard):
    campaign, day = guard.campaign, guard.day
    terms = campaign + "teilnahmebedingungen"
    url, rules = fetch(terms)
    main = rules.select_one("main")
    if url != terms or not main or digest(" ".join(main.stripped_strings)) != CALENDARS[campaign][1]:
        raise SmokeHold("Organizer participation terms changed.")
    response = page.goto(campaign, wait_until="domcontentloaded")
    if not response or response.status != 200 or page.url != campaign:
        raise SmokeHold("Calendar unavailable.")
    slug = f"{day.day:02}"
    door_link = page.locator(f'a[href="/tuerchen/{slug}"]')
    if not door_link.count():
        raise SmokeHold("Today's door is not published as an open link.")
    if not any(a.is_visible() and a.get_attribute("aria-disabled") != "true" for a in door_link.all()):
        raise SmokeHold("Today's door is not available in the calendar.")
    response = page.goto(guard.door, wait_until="domcontentloaded")
    if not response or not response.ok:
        raise SmokeHold("Today's published door could not be opened.")
    form = page.locator("form")
    form.get_by_role("button", name="Jetzt teilnehmen", exact=True).wait_for()
    stamp = page.locator("time.prize-calendar").get_attribute("datetime") or ""
    if (datetime.fromisoformat(stamp).astimezone(BERLIN).date() != day or page.url != guard.door
            or len(page.frames) != 1 or CAPTCHA.search(form.inner_text()) or guard.challenge_seen):
        raise SmokeHold("The live date or verification step changed.")
    prize = " / ".join(page.locator("article.prize-item h3").all_inner_texts())
    question = form.locator("legend").inner_text()
    radios = form.get_by_role("radio")
    choices = [(r.evaluate("e=>e.labels[0].innerText.trim()"), r.input_value()) for r in radios.all()]
    if (not prize.strip() or not question.strip() or not 2 <= len(choices) <= 12
            or len({label for label, _ in choices}) != len(choices) or len({v for _, v in choices}) != len(choices)
            or form.locator("input,textarea,select,button").count() != len(choices) + 5
            or form.get_by_role("checkbox").count() != 1 or form.get_by_role("checkbox").is_checked()
            or form.get_by_label("Ich stimme den Teilnahmebedingungen zu.", exact=True).count() != 1
            or form.get_by_role("link", name="Teilnahmebedingungen").get_attribute("href") != "/teilnahmebedingungen"):
        raise SmokeHold("Review the current prize, choices or consent fields.")
    for auto in FIELDS:
        field = form.locator(f'input[autocomplete="{auto}"][required]')
        if field.count() != 1 or not field.is_visible() or field.input_value():
            raise SmokeHold("The contact fields changed.")
    for toggle in page.locator("main details:not([open]) > summary").all():
        if toggle.is_visible():
            toggle.click()
    # Read public story material only; the offered labels alone cannot substantiate an answer.
    sources = page.locator("main details, main article:not(:has(form)), main .story-text-scene, main .story-image-text-scene").all_inner_texts()
    if (campaign == "https://adventskalender.buesum.de/" and day == date(2026, 12, 1)
            and question == "An welcher dieser Stationen kommt der Zug nicht vorbei?"):
        # Nordbahn's published 2026 RB 63 timetable, Heide–Büsum station list, page 1.
        sources.append("https://www.nordbahn.de/media/nordbahn_jahresfahrplan_2026_linie_rb_63_stand_17.12.2025.pdf"
                       " · RB 63: Heide (Holst), Tiebensee, Jarrenwisch, Wesselburen, Süderdeich, Reinsbüttel, Büsum.")
    quiz = ChoiceQuiz("answer", question, tuple(choices), tuple(dict.fromkeys(t[:7000] for t in sources if t.strip()))[:20])
    option = quiz_choice(quiz, settings) if quiz.sources else None
    if (campaign == "https://adventskalender.buesum.de/" and day == date(2026, 12, 1)
            and question == "An welcher dieser Stationen kommt der Zug nicht vorbei?"
            and option != dict(choices).get("Meldorf")):
        raise SmokeHold("The quiz answer disagrees with the published railway timetable.")
    if option is None:
        raise SmokeHold("The quiz answer needs a supporting public source.")
    visual_review(form, settings)
    return form, prize, dict(doorSlug=slug, optionId=option, acceptTerms=True, termsVersion=CALENDARS[campaign][0])


def calendar_entry(args, row, day, profile, settings, live, current):
    campaign = row["source_url"]
    guard = OneEntry(campaign, day)
    key = f"{row['giveaway_id']}:{day}"
    with browser(background=True, interactive=True, request_guard=guard) as page:
        form, prize, payload = inspect(page, settings, guard)
        if not live:
            return "ready", prize
        guard.private = True
        entrant = require_profile(args.entrant, [key for key, _ in FIELDS.values()])
        for auto, (field, wire) in FIELDS.items():
            payload[wire] = entrant[field]
            form.locator(f'input[autocomplete="{auto}"]').fill(entrant[field])
        choice = next(r for r in form.get_by_role("radio").all() if r.input_value() == payload["optionId"])
        choice.check()
        form.get_by_role("checkbox").check()
        before = set(page.locator("main").inner_text().splitlines())
        with closing(store(args.ledger)) as db:
            guard.reserve = lambda: current() and claim(db, profile, key)
            guard.expected = payload
            try:
                form.get_by_role("button", name="Jetzt teilnehmen", exact=True).click()
                page.wait_for_function(
                    """() => ![...document.querySelectorAll('button[type=submit]')]
                       .some(b => b.offsetWidth && b.textContent.includes('Jetzt teilnehmen'))""", timeout=8000)
            except BrowserError:
                pass
            if not guard.sent:
                raise SmokeHold("Entry held before transmission.")
            try:
                visible = page.locator("main").inner_text(timeout=4000)
            except BrowserError:
                visible = ""
            receipt = " ".join(line for line in visible.splitlines() if line not in before)
            if guard.status and 200 <= guard.status < 300:
                if email_step_on_receipt(receipt):
                    flag_email(db, profile, key)
                    return "confirm_email", prize
                if RECEIPT.search(receipt):
                    confirm(db, profile, key)
                    return "confirmed", prize
            return "uncertain", prize


def run_harz(args, report, doc, profile):
    approval = check_document(report, doc, profile, ledger_states(args.ledger, profile))
    live = bool(args.workflow_live)
    def current():
        return read_json(args.report) == report and (not live or read_json(args.approvals) == [approval])
    if not current():
        raise SmokeHold("The calendar requires its exact prepared approval.")
    row = next(r for r in report["entries"] if r["giveaway_id"] == doc["giveaway_id"])
    status, prize = calendar_entry(args, row, date.fromisoformat(report["run_date"]), profile, load_settings(args.config), live, current)
    if not live:
        write_json(args.output, [approval])
    print(f"{row['organizer']} · {prize} · {status}", flush=True)

"""Run this season's documented campaigns against today's public doors."""

from collections import Counter
from datetime import date, datetime
from http.client import HTTPException
from pathlib import Path
from secrets import SystemRandom
import re
import sqlite3

from playwright.sync_api import Error as BrowserError, TimeoutError as BrowserTimeout

from advent_aida import CAMPAIGN as AIDA, daily_aida
from advent_entry import MissingFields
from advent_explore import blank, browser, collect, screen, write_json
from advent_harz import CALENDARS, calendar_entry
from advent_main import email_keys, ledger_states, now, read_json
from advent_native import REGENSBURG, native_entry
from advent_metal import CAMPAIGN as METAL, metal_entry
from advent_targo import CAMPAIGN as TARGO, targo_entry
from advent_vedes import CAMPAIGN as VEDES, vedes_entry
from advent_smoke import SmokeHold
from advent_vision import load_settings


def prior_record(records, ident, key):
    for candidate in (ident, key):
        if candidate in records:
            return candidate
    if key == ident:
        return next((k for k in records if k.startswith(ident + ":")), None)
    return None


def rule_exclusion(row):
    if row["automation_permission"] == "prohibited":
        return "Organizer rules prohibit scripted entry."
    for evidence in row.get("evidence", []):
        quote = " ".join(evidence["quote"].replace("\xad", "").split())
        if re.search(
            r"maschinelle Eintragung|automatisierte[nsr]? (?:Teilnahm\w*|Eintrag\w*)", quote, re.I
        ) and re.search(r"untersagt|ausgeschlossen|nicht (?:gestattet|erlaubt|zulässig)", quote, re.I):
            return "Organizer rules prohibit scripted entry. " + evidence["url"]


def barrier(row):
    if row.get("entry_mode") in ("social", "app"):
        channel = "social media" if row["entry_mode"] == "social" else "the organizer's app"
        return "The organizer requires participation through " + channel + "."
    if any("ausschließlich Geschäftskunden" in requirement for requirement in row.get("requirements", [])):
        return "The draw is restricted to business customers."
    return row.get("reason") or "Verify the current public form."


def run_daily(args, report, book, profile, pending):
    day = now().date()
    if (
        report.get("fixture_run")
        or book.get("schema_version") != 1
        or not isinstance(book.get("workflows"), dict)
        or not date(2026, 12, 1) <= day <= date(2026, 12, 24)
        or not all(
            date(day.year, 1, 1) <= date.fromisoformat(d) <= day
            for d in (book["run_date"], report["run_date"])
        )
    ):
        raise ValueError("Daily entry requires a real inventory from this season and an active Advent day")
    if args.door is not None and day.day != args.door:
        raise ValueError(f"Door {args.door} requested but today's Berlin date is {day}.")
    rows = list(report["entries"])
    SystemRandom().shuffle(rows)
    if args.site:
        rows = [r for r in rows if r["giveaway_id"] == args.site]
        if not rows:
            raise ValueError("Unknown giveaway ID")
    live = args.daily
    workflow_path = args.workflows or Path("workflows.json")

    def current():
        return now().date() == day and read_json(args.report) == report and read_json(workflow_path) == book

    settings = load_settings(args.config)
    prefs = read_json(args.config).get("preferences", {}) if args.config.exists() else {}
    entries = []
    result = dict(
        schema_version=1,
        run_date=day.isoformat(),
        mode="live" if live else "preview",
        profile_id=profile,
        entries=entries,
    )
    for n, row in enumerate(rows, 1):
        ident, name, url = row["giveaway_id"], row["organizer"], row["source_url"]
        doc = book["workflows"].get(ident, {})
        key = f"{ident}:{day}"
        item = dict(giveaway_id=ident, organizer=name, source_url=url, entry_key=None)
        entries.append(item)
        print(f"[{n}/{len(rows)}] {name} · checking door {day.day}", flush=True)
        records = ledger_states(args.ledger, profile)
        previous = prior_record(records, ident, key)
        if previous:
            item.update(
                status=records[previous], entry_key=previous, reason="Already recorded for this profile."
            )
        elif exclusion := rule_exclusion(row):
            item.update(status="excluded", reason=exclusion)
        elif not url:
            item.update(status="reassess", reason="No public campaign URL in the inventory.")
        elif (ident in pending or row.get("pending_reassessment")) and not args.door:
            item.update(status="reassess", reason="Source awaiting reassessment.")
        elif doc.get("status") != "documented" and not args.door:
            item.update(status="undocumented", reason="Workflow documentation incomplete.")
        elif (
            blank(name, url, day)["giveaway_id"] != ident
            or doc.get("status") == "documented"
            and (
                doc.get("giveaway_id") != ident
                or doc.get("campaign_url") != url
                or doc.get("organizer") != name
                or not doc.get("steps")
                or book["run_date"] != day.isoformat()
                and not doc.get("reusable")
            )
        ):
            item.update(status="reassess", reason="Workflow identity or season evidence changed.")
        elif report["run_date"] == day.isoformat() and (
            row["verdict"] == "skip"
            or row.get("deadline_at")
            and datetime.fromisoformat(row["deadline_at"]) <= now()
        ):
            item.update(status="skipped", reason="Current screening excludes this door.")
        else:
            try:
                if not current():
                    raise SmokeHold("Date or input inventory changed during the run.")
                handler = {
                    AIDA: daily_aida,
                    REGENSBURG: native_entry,
                    METAL: metal_entry,
                    TARGO: targo_entry,
                    VEDES: vedes_entry,
                }.get(url)
                if url in CALENDARS:
                    handler = calendar_entry
                duplicate = None
                if handler is None:
                    row, _, _, _ = screen((name, url), now(), settings, prefs, None, Path(".screening-cache"))
                    if (row["reason"] == "Today's open door could not be established."
                            and row.get("collection_method") != "desktop_browser" and not rule_exclusion(row)):
                        print(f"  {name} · checking browser-rendered evidence for DeepSeek", flush=True)
                        with browser() as page:
                            capture = collect(url, day, desktop_page=page)
                        if capture[0]:
                            row, _, _, _ = screen((name, url), now(), settings, prefs, None,
                                                  Path(".screening-cache"), capture=capture)
                    if exclusion := rule_exclusion(row):
                        item.update(status="excluded", reason=exclusion)
                    elif row["verdict"] != "worth_entering" or row["entry_mode"] != "web_form":
                        item.update(status="reassess", reason=barrier(row))
                    else:
                        key = row["entry_key"]
                        duplicate = prior_record(records, ident, key)
                if duplicate:
                    item.update(
                        entry_key=duplicate,
                        status=records[duplicate],
                        reason="Previously recorded; no repeat submission.",
                    )
                elif "status" not in item:
                    item["entry_key"] = key
                    handler = handler or native_entry
                    state, prize = handler(args, row, day, profile, settings, live, current)
                    item.update(status=state, prize=prize)
            except MissingFields as exc:
                item.update(
                    status="fill_profile",
                    fields=list(exc.fields),
                    reason="Missing required entrant information.",
                )
            except SmokeHold as exc:
                item.update(status="review", reason=str(exc))
            except BrowserTimeout:
                item.update(
                    status="review", reason="The expected public door or form control did not appear."
                )
            except (OSError, ValueError, HTTPException, BrowserError, sqlite3.Error):
                item.update(status="review", reason="Organizer, browser, model or local store unavailable.")
            # Recover a durable claim even if the browser closed after transmission.
            recorded = ledger_states(args.ledger, profile).get(item.get("entry_key"))
            if recorded and item.get("status") not in ("confirmed", "confirm_email", "uncertain"):
                item.update(
                    status=recorded, reason="Check the recorded organizer outcome before any further attempt."
                )
        if url == VEDES and item["status"] == "uncertain":
            item["email_note"] = (
                "Check your inbox for the required VEDES newsletter confirmation. A completed entry remains unverified."
            )
        print(f"  {name} · {item['status']} · {item.get('reason') or item.get('prize', '')}", flush=True)
        result["summary"] = dict(Counter(e["status"] for e in entries))
        result["completed"] = n == len(rows)
        write_json(args.output, result)
    names = {row["giveaway_id"]: row["organizer"] for row in report["entries"]}
    followups = email_keys(args.ledger, profile)
    result["attention"] = {
        "confirm_email": [
            dict(entry_key=k, organizer=names.get(k.partition(":")[0], k)) for k in sorted(followups)
        ],
        "check_inbox": [
            dict(organizer=e["organizer"], reason=e["email_note"]) for e in entries if e.get("email_note")
        ],
        "fill_profile": [
            dict(organizer=e["organizer"], fields=e["fields"]) for e in entries if "fields" in e
        ],
        "check_receipt": [
            e["organizer"]
            for e in entries
            if e["status"] == "uncertain" and e.get("entry_key") not in followups
        ],
        "review": [
            dict(organizer=e["organizer"], reason=e["reason"])
            for e in entries
            if e["status"] in ("review", "reassess")
        ],
    }
    write_json(args.output, result)
    print(" · ".join(f"{n} {s}" for s, n in result["summary"].items()), flush=True)
    for e in result["attention"]["confirm_email"]:
        print(f"Confirm by email · {e['organizer']}")
    for e in result["attention"]["check_inbox"]:
        print(e["reason"])
    for e in result["attention"]["fill_profile"]:
        print(f"Fill {args.entrant} · {e['organizer']} · {', '.join(e['fields'])}")
    if result["attention"]["check_receipt"]:
        print("Check receipt · " + ", ".join(result["attention"]["check_receipt"]))
    print(f"Daily report · {args.output}")
    return result

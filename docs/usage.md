# Operator guide

Run from the project directory with Python 3.10+ and a current time zone database.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m playwright install chromium
```

On macOS the script uses Google Chrome if installed in /Applications. In that case the Chromium download is optional.

## Desktop run

Set deepseek.endpoint_url, deepseek.model and deepseek.api_key in the local advent-config.json, or override them with DEEPSEEK_ENDPOINT_URL, DEEPSEEK_MODEL and DEEPSEEK_API_KEY. The adapter supports Messages endpoints ending in /messages with API-key authentication and OpenAI-compatible chat completions with bearer authentication. Use HTTPS or loopback HTTP. There is no default provider endpoint. No entrant fields are needed.

```sh
source .venv/bin/activate
python advent_explore.py --config advent-config.json --limit 10 --output screening.json
python advent_explore.py --config advent-config.json --urls local/urls.txt --output screening.json
python advent_explore.py --fixture tests/fixtures/screening.json --output /tmp/advent-fixture-report.json
python -m unittest -v
```

The first command after activation uses the first ten live giveaway listings. For the second, create your own list in `local/urls.txt`. A URL file has one observed public campaign URL per line. An optional preceding line starting with # supplies the organizer name. Omit both --limit and --urls for the full live index. Use --collect-only to test live collection without a model. These rows require review. --output replaces its destination atomically. Keep fixture output separate from the live report.

## Reading the report

The report uses schema version 1. Import validate_report(report) to check its envelope and field types. A campaign ID uses the calendar year and a hash of the supplied campaign URL. Reuse the same campaign landing URL across runs. When discovery cannot resolve a URL, the organizer name gives the review row a provisional ID. Daily keys require an evidenced organizer window date. A shortlist verdict records screening only.

Set preferences.prize_keywords to case-insensitive prize substrings and preferences.max_effort to low, medium or high. Empty keywords accept any identifiable prize. A mismatch goes to review. Special eligibility, incomplete terms and unclear commitments also go to review. A sourced deadline without a verified offset retains its original wording. Even clear web entries default to unknown automation permission unless organizer wording supports a different conclusion.

The browser resolves the index's Öffnen controls. Collection prefers ordinary HTML, follows observed door and terms links, and attempts browser rendering for brief pages and embedded calendars. Each organizer has a six-page budget, with at most 16,000 characters per page sent to the model. Embedded interactive doors, query-bearing URLs, unsupported document formats and incomplete captures can require manual inspection. Organizer requests use GET and never fill forms. Source quotes are checked against the exact normalized text sent to the model. Their meaning still needs human spot-checking.

Model results are cached under .screening-cache (override with --cache). Keys include the date, page text and URLs, prompt, endpoint and model settings. Verdicts are recomputed from cached facts using the current time and preferences. The console lists review reasons with up to five organizer names per reason. The report’s summary.review_groups contains every affected organizer. Diagnostics on stderr distinguish elapsed wall time from cumulative collection and model times across three workers.

Before a full run, compare a small sample with the visible organizer pages, including an embedded calendar. Verify the door date, prize, deadline and offset, participation requirements, and cited source. Repeat affected cases after changes to extraction or the prompt.

## Local signup profile

Fill in `entrant.local.json` for the entry script. On a new checkout, create it from `examples/entrant.example.json` with `(umask 077 && cp -n examples/entrant.example.json entrant.local.json)`. Leave unused fields empty. Use YYYY-MM-DD for date of birth and a two-letter country code such as DE. Exploration never loads this profile.

Use one canonical value per profile field, for example DE and Mr. Each organizer adapter owns its mapping to labels such as Germany, Deutschland, Mr or Herr. If a reviewed form or cited requirement needs another field, live preparation or assisted review adds an empty slot and prints its exact JSON path. Fill in the value locally. A new form control also needs a verified mapping and a matching approval before it can be transmitted.

## Reusing a campaign throughout Advent

An initial exploration saves the organizer inventory in `screening.json`. Its `campaigns` section holds landing URLs, the last screening date, last observed entry mode and frequency, and fingerprints of the collected public text. The last observed values are historical hints. The entry script should consume only today's `entries`, check the deadline, and exclude every queued ID.

```sh
python advent_explore.py --check-changes
python advent_explore.py --reassess
python advent_explore.py --reassess --site GIVEAWAY_ID
```

Both modes read and atomically update the report specified by --output (default screening.json). Both reuse the saved inventory. Use the ordinary exploration command if you want to rebuild it, for example to add new organizers. Run these commands sequentially when sharing a report with another script.

* **Check changes** revisits saved organizer URLs without model calls. Changed captured text, a different set of source URLs, incomplete collection, and the next Berlin date can affect the queue. Each queue item names a campaign, its reasons and the changed public URLs when known. Pending rows have a review verdict.
* **Reassess** performs that check and assesses updated sources. An unchanged page on a new date stays queued until new evidence appears. Yesterday’s prize, deadline, entry key and permission are cleared from the current row. A completed assessment can still need human review.
* **Target one site** with --site and its giveaway_id to retry the model even for unchanged text, for example if the organizer published a multi-day schedule or the entry script spotted a different form. Repeat --site for more IDs. Other campaigns are retained and prior-day entries marked stale. Older version-1 reports without fingerprints acquire a baseline on reassessment.

Fingerprints cover the captured text and public URLs. A rotating banner can trigger a check, and a form-only change or an inaccessible frame can escape detection. The entry script should separately check the live form and selected door before using any saved information.

## Terminal progress and post-run smoke test

Each completed organizer prints a flushed progress line with its verdict and elapsed time. After 15 seconds without a completion, a heartbeat shows how many have finished. The JSON retains inventory order. The terminal groups evidence issues together; the JSON summary retains the specific fields and organizer names.

```sh
# Full exploration followed by a smoke test
.venv/bin/python advent_explore.py --smoke-test

# Smoke-test the report you already have, without another exploration or model call
.venv/bin/python advent_explore.py --smoke-only --output screening.json
```

The optional test selects a random non-skipped site with a public URL. A read-only browser checks the page, an identifiable current-door link, visible date text, and recognizable entry-form controls. The terminal reports gates and unresolved findings for manual inspection. Seeing today's date somewhere on a page alone does not verify that today's giveaway is open. In a separate offline browser context, the test fills a local form with random synthetic values and verifies its receipt. Fixture runs exercise only the local form. Both checks run after the screening report has been saved. A public page needing manual attention does not invalidate the report.

### Public doors accessible only in a desktop browser

When standard collection yields no readable pages, the CLI automatically retries the organizer in a visible Chrome window (or Playwright Chromium). It opens a temporary isolated session, collects public pages with read-only requests, and closes the window afterward. The terminal announces each retry. A site may still deny access to this browser while working in your usual session. For these cases the collector can use a dated local record under `.browser-evidence/YYYY-MM-DD/GIVEAWAY_ID.json`. Its keys are `run_date`, the campaign's exact `source_url`, and `pages`, an array of objects with the observed public `url` and a short `text` excerpt. Copy only public organizer text, before entering any personal details. Door links can include a numbered fragment such as `#tuerchen1`.

Run targeted reassessment after recording the excerpts. The collector tries the live site first. If both automatic attempts return no pages, it can read matching same-day, same-origin excerpts. The report labels the collection method and treats the excerpt set as incomplete. A new day needs fresh evidence. Interactive access to later entry steps and organizer permission remain separate checks.

## Entry planning

### Run door 1 manually

From the project directory on December 1, 2026, run the following command.

```sh
.venv/bin/python advent_main.py --daily --door 1
```

The script shuffles all listings in `screening.json`, prints progress for every organizer and uses the existing profile, workflow inventory and ledger. It checks the current door before sending a supported entry, skips entries already recorded for that profile, and writes each result to `daily-entries-2026-12-01.json`. You can interrupt it with Ctrl+C and run the same command again. The date check uses Europe/Berlin.

The browser chooses **Accept all** on recognized cookie banners. Optional giveaway newsletters stay unchecked. A supported CAPTCHA opens in a visible browser for you to complete. TARGOBANK asks you to enter its displayed code and press **Absenden**. Other unsupported forms and unclear doors appear in the report. At the end, `attention` lists email follow-ups, missing profile fields and entries with an unverified receipt. Use `--daily-preview --door 1` for a read-only check.

Run the planner after exploration finishes writing its report.

```sh
.venv/bin/python advent_main.py --report screening.json --plan --output entry-plan.json
```

Planning reads the report and, if present, the selected entrant's ledger. It needs no credentials, entrant values or network access. The plan retains the organizer, prize, observed URL, original deadline wording, requirements and a manual checklist. It sorts current manual leads with evidenced prizes, entry pages and requirements first (`open_entry_page`), then lists rows needing investigation and sites awaiting reassessment. These are leads for a person to verify. Review unknown eligibility, deadline and repeat-entry rules at the organizer before entering.

### Quiz and visual review

```sh
.venv/bin/python advent_main.py --draft-answer GIVEAWAY_ID
.venv/bin/python advent_main.py --assist
.venv/bin/python advent_main.py --assist --site GIVEAWAY_ID
.venv/bin/python advent_main.py --check-vision
```

Use `--assist` for read-only review of the current inventory with DeepSeek. It sends public excerpts and can look up public form text if the question or excerpts are missing. It skips sites queued for reassessment. Each reviewed row in `entry-plan.json` includes the sourced quiz answer or personal draft, and any cited next steps. A missing source, ambiguous answer or personal preference stays open for review. Batch live mode performs the same review before printing its manual queue. Use `--draft-answer` for a single quiz from the screening report and a separate `answer-draft.json`.

The vision probe sends a synthetic blank-form screenshot to the configured model. A supported live adapter must capture the verified public form in a fresh anonymous browser, with input values masked, before loading the entrant profile. The model must correctly read a random image-only code and return a clear decision. Screenshots are held in memory. An unclear or failed review holds the entry for manual inspection.

### Documenting site workflows

```sh
.venv/bin/python advent_explore.py --workflow-creation
.venv/bin/python advent_explore.py --workflow-creation --site GIVEAWAY_ID
```

Open `workflows.json` for the step order, public source quotes, browser actions and evidence gaps for each organizer. Use `--workflows PATH` for a different destination. Add `--workflow-creation` to an initial exploration or reassessment to generate the document after screening. A targeted run refreshes the selected campaign and retains other current records. The command can reuse records with matching evidence and campaign fingerprints. Pending sites remain queued. Use `--collect-only` for extraction from saved evidence without model calls.

DeepSeek receives public excerpts and a list of supported actions such as clicking a visible button or filling a labeled field. The model describes steps. A reviewed local adapter owns browser input and submission. A documented workflow can still need an adapter or human verification. Live CAPTCHA widgets stay in the browser. The `--check-vision` benchmark compares two synthetic screenshots and requires an explicit model decision for each.

The main script includes the steps and evidence of matching documented workflows in `entry-plan.json`. Use `--plan --workflows PATH` to choose another inventory. Live support depends on the organizer and the door. The Harz adapter supports its December 1, 2026 Brockenbande draw. It verifies the current door, rules, quiz and blank form before opening the submission path for the approved profile.

```sh
.venv/bin/python advent_main.py --workflow-prepare 2026-613cdce5c84d51cb3cc4
.venv/bin/python advent_main.py --workflow-live 2026-613cdce5c84d51cb3cc4 --approvals .workflow-approval.local.json
```

The second command submits one real entry. A ledger record for the same profile and door blocks further attempts. A successful response must contain evidence of receipt to mark the entry confirmed.

### Recording and resuming

```sh
.venv/bin/python advent_main.py --record-manual ENTRY_KEY --outcome confirmed
.venv/bin/python advent_main.py --record-manual ENTRY_KEY --outcome uncertain
.venv/bin/python advent_main.py --reconcile-confirmed ENTRY_KEY
```

Use the exact entry_key once its recurrence and entry window are verified. Rows with a null key need that information before the ledger can track them. The third command is for an existing uncertain entry after verifying its receipt. A claimed entry stays uncertain across interruptions. A subsequent run never automatically resends it. The default `entry-ledger.sqlite3` stores a stable profile UUID, entry key, status and timestamp. Use one stable `--profile-id UUID` per entrant and the same ledger on subsequent runs. Keep the ledger when regenerating plans.

The final terminal summary and the plan's `attention` section list missing profile fields and outstanding email confirmations. A receipt asking you to confirm entry by email creates a reminder that survives restarts and later doors. After you follow the link and verify the entry, use `--reconcile-confirmed ENTRY_KEY` to clear it. A reference to a future winner email does not create a reminder.

### Organizer support

The Trassenheide smoke workflow supports December 1, 2026. It opens an isolated, visible Chrome window in the background. Preparation verifies the prize, public form, rules and quiz reference and prints the exact approval JSON. Save that array in `.smoke-approval.local.json` only for an eligible first entry.

```sh
.venv/bin/python advent_main.py --smoke-prepare
.venv/bin/python advent_main.py --smoke-live --approvals .smoke-approval.local.json
```

`--smoke-live` attempts a real entry and records it in the regular ledger. Random selection is limited to reviewed, eligible workflows. Here that pool contains one door. The adapter verifies the sourced multiple-choice answer with DeepSeek and sends a masked public form image for review. It checks the required participation box and leaves the optional newsletter off.

**AIDA door 1** has a separate command for the €1,000 voucher. Preparation checks the real public form, the rules PDF and the masked contact form, then saves an approval for this door and profile. Run live once for a first entry.

```sh
.venv/bin/python advent_main.py --aida-prepare
.venv/bin/python advent_main.py --aida-live --approvals .aida-approval.local.json
```

Live mode opens fresh Chrome, enters the previewed choice “Knutschmoment 1”, fills the five required fields from the local profile, accepts the participation terms and leaves optional marketing unchecked. Complete reCAPTCHA in that window within ten minutes. The script observes the checked widget, clicks **Abschicken** once and records the outcome. It keeps an uncertain ledger entry if it cannot verify an organizer receipt. The approval and ledger key stay tied to door 1 if you participate on a later day while it is open. The mode requires a current screening report.

The general batch registry has no production adapters yet. Each adapter must bind exact campaign, form and submission URLs, verify the open window, terms and eligibility, and map each required field. The automation-permission field records organizer wording for reference. Exploration skips draws that require an app, an account login or social media participation and keeps the reason in the inventory. Required boxes, including a newsletter genuinely required for entry, must match the approved field list. Optional boxes are omitted.

Execution is explicitly selected with `--live --approvals entry-approvals.json`. Approvals are a local JSON array with one object per entry, containing only `profile_id`, `entry_key`, `endpoint` and `fields` (an array of exact field names). The planner prints its profile UUID in the JSON output. Only a code-registered adapter can use an approval. The ledger commits an atomic claim before transmission, and the sender uses one POST to the fixed endpoint without redirects or retries.

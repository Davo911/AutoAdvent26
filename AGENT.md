# AutoAdvent26 handover

AutoAdvent26 has two entry points. `advent_explore.py` screens public Advent giveaways with DeepSeek and writes `screening.json`. Its workflow-creation mode writes `workflows.json`. `advent_main.py` plans entries and runs supported organizer forms using the local entrant profile. See [the README](README.md) for setup, configuration and operator commands.

## Door 1 status on December 1, 2026

The inventory contained 112 listings. The daily report was partial when this handover was written. It records progress through one invocation. The SQLite ledger tracks attempts across invocations and is the source to check before resuming.

- The ledger recorded confirmed entries for Büsum, Harz, Regensburger Nachrichten and Time for Metal.
- AIDA, Ostseebad Trasseheide and VEDES had uncertain outcomes. Keep their duplicate locks. Reconcile only after verifying an organizer receipt. VEDES requires newsletter confirmation, so check the inbox.
- End-to-end coverage across the inventory remains incomplete. A documented workflow or a successful preview alone establishes no submission.

## Investigating a missed door

Start with one affected organizer and its `giveaway_id`. Keep the investigation pinned to door 1. The user runs the live batch manually.

```sh
.venv/bin/python advent_main.py --daily-preview --door 1 --site GIVEAWAY_ID --output /tmp/door1-site-preview.json
```

“Today's open door could not be established” means the screener lacks a verified December 1 date, evidence that the door is accepting entries, or both. Inspect the row's source quotes and compare them with the public page a visitor sees after opening **1**.

In `advent_explore.py`, check whether collection reached the door and whether assessment accepted its evidence. In `advent_daily.py`, the generic flow can retry an unclear result with browser-rendered pages and submit that evidence to DeepSeek. A calendar that opens a modal through JavaScript can still leave the collector on the landing page. For that case, reproduce the ordinary door click in preview and capture the resulting prize, question, entry window and form. Verify the organizer's actual receipt separately when testing a live adapter.

## Entry behavior to preserve

- Accept recognized cookie banners. Leave optional newsletters unchecked, select required participation boxes and report required email confirmations at the end.
- Keep profile values, API credentials and verification challenges out of model requests and logs. DeepSeek can assess public quiz evidence and masked form images. Present live CAPTCHAs to the user in the browser.
- Map required fields to `entrant.local.json`. Add an empty field and report its path when information is missing. Preserve organizer-specific country and salutation mappings.
- Use the organizer's supported entry method. Respect explicit exclusions. Claim the entry in the ledger before transmission and preserve uncertain claims across interruptions.

## Validation and handoff

Run `.venv/bin/python -m unittest -q` for the standard suite. Use `ADVENT_BROWSER_TEST=1 .venv/bin/python -m unittest -q` to include local Chromium fixtures. Report fixture results, public preview results and verified live receipts separately.

Leave changes uncommitted. The user handles commits, pushes, pull requests and all GitHub writes. Provide suggested commit and PR text, validation results and remaining limitations at handoff.

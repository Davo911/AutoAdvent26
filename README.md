# AutoAdvent26

Two Python scripts screen public Advent giveaways and plan entries. Exploration follows published door links and asks DeepSeek to extract the prize, deadline and entry requirements. The entry script checks supported forms, hands human verification to the entrant, and records attempts in a local SQLite ledger. Organizer support varies by door.

## Try it offline

From the repository root, create a Python 3.10+ environment and screen the bundled synthetic giveaways.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python advent_explore.py --fixture tests/fixtures/screening.json --output /tmp/advent-fixture-report.json
python -m unittest -q
```

## Screen live giveaways

Install Chromium with `python -m playwright install chromium`, or use the existing Google Chrome installation on macOS. Create the local configuration from the blank template and fill in the DeepSeek endpoint, model and API key. The entry profile is needed only when entering giveaways.

```sh
(umask 077 && cp -n examples/advent-config.example.json advent-config.json)
(umask 077 && cp -n examples/entrant.example.json entrant.local.json)
```

```sh
python advent_explore.py
python advent_explore.py --workflow-creation
python advent_main.py --plan
```

The commands produce `screening.json`, `workflows.json` and `entry-plan.json` in the working directory. Keep using the same directory and ledger across runs to preserve duplicate protection. The [operator guide](docs/usage.md) covers daily previews, live submissions, reassessment and email follow-ups.

## Repository layout

- `advent_explore.py` and `advent_main.py` are the command-line entry points.
- `autoadvent/` contains screening, planning and ledger code. Site-specific browser flows live in `autoadvent/organizers/`.
- `tests/` contains the test suite and synthetic fixtures.
- `examples/` contains blank configuration and entrant templates.
- `local/` is an ignored directory for personal URL lists and run notes. The local profile, credentials, reports, browser evidence and ledger are also Git-ignored. Share the version-controlled project files rather than an archive of the entire working directory.

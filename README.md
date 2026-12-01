# AutoAdvent26 exploration

Run from the project directory with Python 3.10+ and a current time zone database.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m playwright install chromium
cp advent-config.example.json advent-config.json
```

On macOS the script uses Google Chrome if installed in /Applications. In that case the Chromium download is optional. This workspace already has the virtual environment.

## Desktop run

Set the full chat-completions URL, model identifier and key in the local config, or override them with DEEPSEEK_ENDPOINT_URL, DEEPSEEK_MODEL and DEEPSEEK_API_KEY. The adapter expects OpenAI-compatible chat completions with bearer authentication, JSON object output and choices[0].message.content. Use HTTPS or loopback HTTP. There is no default provider endpoint. No entrant fields are needed.

```sh
source .venv/bin/activate
python advent_explore.py --config advent-config.json --limit 10 --output screening.json
python advent_explore.py --config advent-config.json --urls pilot-urls.txt --output screening.json
python advent_explore.py --fixture fixtures/screening.json --output /tmp/advent-fixture-report.json
python -m unittest -v
```

The first command after activation uses the first ten live giveaway listings. The second uses a fixed mix of organizers. A URL file has one observed public campaign URL per line. An optional preceding line starting with # supplies the organizer name. Omit both --limit and --urls for the full live index. Use --collect-only to test live collection without a model. These rows require review. --output replaces its destination atomically. Keep fixture output separate from the live report.

## Reading the report

The report uses schema version 1. Import validate_report(report) to check its envelope and field types. A campaign ID uses the calendar year and a hash of the supplied campaign URL. Reuse the same campaign landing URL across runs. When discovery cannot resolve a URL, the organizer name gives the review row a provisional ID. Daily keys require an evidenced organizer window date. A shortlist verdict records screening only.

Set preferences.prize_keywords to case-insensitive prize substrings and preferences.max_effort to low, medium or high. Empty keywords accept any identifiable prize. A mismatch goes to review. Special eligibility, incomplete terms and unclear commitments also go to review. A sourced deadline without a verified offset retains its original wording. Even clear web entries default to unknown automation permission unless organizer wording supports a different conclusion.

The browser resolves the index's Öffnen controls. Collection prefers ordinary HTML, follows observed door and terms links, and attempts browser rendering for brief pages and embedded calendars. Each organizer has a six-page budget, with at most 16,000 characters per page sent to the model. Embedded interactive doors, query-bearing URLs, unsupported document formats and incomplete captures can require manual inspection. Organizer requests use GET and never fill forms. Source quotes are checked against the exact normalized text sent to the model. Their meaning still needs human spot-checking.

Model results are cached under .screening-cache (override with --cache). Keys include the date, page text and URLs, prompt, endpoint and model settings. Verdicts are recomputed from cached facts using the current time and preferences. Diagnostics on stderr distinguish elapsed wall time from cumulative collection and model times across three workers.

Before a full run, compare the pilot rows with the visible organizer pages, including an embedded calendar. Verify the door date, prize, deadline and offset, participation requirements, and cited source. Repeat affected cases after changes to extraction or the prompt.

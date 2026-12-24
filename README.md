# BotPilot

BotPilot syncs OptiSigns Help Center articles to a Gemini File Search Store.
It converts HTML to Markdown, compares content hashes and verifies each new
document before cleaning up older versions. A missing source article is
reported and retained.

## Local setup · Python 3.12

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m pytest -q
cp -n .env.sample .env
```

Tests use mocks. For a preview, set `GEMINI_API_KEY` (or `API_KEY`) and
`FILE_SEARCH_STORE_NAME` in your local `.env`. Use the existing
`fileSearchStores/...` resource name. Keep credentials out of Git.

```sh
docker build -t bot-pilot:local .
docker run --rm --env-file .env bot-pilot:local --dry-run
```

The Python equivalent is `python main.py --dry-run`. Omit `--dry-run` to
apply changes. See [Docker and configuration](docs/operations.md#docker).

## Daily synchronization

[GitHub Actions](.github/workflows/daily-sync.yml) schedules a **real sync**
daily at 00:15 UTC (07:15 Vietnam time), with 30 upload attempts by default.

1. Under **Settings → Secrets and variables → Actions**, add repository secrets
   `GEMINI_API_KEY` and `FILE_SEARCH_STORE_NAME`.
2. Open **Actions → Daily BotPilot sync → Run workflow** on the default branch.
   Leave the preview box checked for a dry run or clear it to sync.
3. Open a manual or scheduled run for the summary, **sync** job logs and
   downloadable JSON under **Artifacts**. See [operating instructions](docs/operations.md).

## Verification

The [initial 32 articles](docs/2026-12-23/indexed-articles.csv) include a
manually selected batch run with a temporary execution copy. See the
[selection details](docs/operations.md#live-verification-on-2026-12-23)
and [historical reports](docs/2026-12-23/execution-reports.json).

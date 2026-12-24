# BotPilot

BotPilot synchronizes OptiSigns Help Center articles with a Gemini File Search
Store for customer support.

## Live verification on 2026-12-23

The [article list](docs/2026-12-23/indexed-articles.csv) records the 32 distinct
article IDs and locales verified as active. The [execution summaries](docs/2026-12-23/execution-reports.json)
cover five runs, including the final dry run that matched all 32 articles
against 399 Zendesk articles. The summaries retain the original report
checksums, run counters and IDs added or unchanged. Full reports stay in
the Git-ignored `reports/` directory. Each checksum covers the original
`sync-<run_id>.json` file.

The first two articles were YouTube (initial integration check) and Facebook
Recommendations (single-upload pilot). We reviewed Zendesk sections and titles
and manually chose 30 more articles for a broader sample. We selected five
each for screen setup and content management, and four each for playlists,
scheduling, applications, troubleshooting and account management. The CSV
records the upload order and our topic labels.

For that batch only, a temporary copy prioritized the selected IDs in rotation
across topics, blocked deletions and would have stopped on the first upload
error. All 30 uploads succeeded. The original repository entry point then
verified all 32 as unchanged with `--dry-run`. Recovery after a failed
replacement or deletion has only been tested with mocks.

Use the repository's `main.py` for all subsequent runs. Preview with
`python main.py --dry-run` before running `python main.py` to apply changes.
The CSV documents the historical sample. The program reads current Zendesk
content and store metadata and rotates the starting position daily. A fresh
store with the same upload budget can therefore receive different articles.

## Local setup

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp -n .env.sample .env
python -m pytest -q
```

Tests use temporary settings and require no credentials.

## Configuration

Set `GEMINI_API_KEY` and `FILE_SEARCH_STORE_NAME` before calling
`load_config()` from `src.config`. Docker can supply `API_KEY`.
Process variables take priority over the project root `.env`. Within each
source, the first nonblank key wins, starting with `GEMINI_API_KEY`.

The remaining settings default to the values in `.env.sample`.
`REQUEST_TIMEOUT` is a positive whole number of seconds. Set
`MAX_RETRIES` to zero to disable retries. Model and store availability
are not checked by the configuration loader.

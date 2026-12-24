# BotPilot operations

Run local commands from the repository root.

## GitHub Actions

The [Daily BotPilot sync workflow](../.github/workflows/daily-sync.yml) runs on the
default branch. Its daily schedule requests a **real sync** at 00:15 UTC
(07:15 Vietnam time). GitHub may start the run later. A push or pull request
does not start a sync. Manual and scheduled jobs share one concurrency group,
so a new run leaves any running job in progress. The job timeout is 30 minutes.

1. In **Settings → Secrets and variables → Actions → Secrets**, create repository
   secrets `GEMINI_API_KEY` and `FILE_SEARCH_STORE_NAME`. Use the full resource
   name of the dedicated BotPilot store. Never put secret values in workflow
   inputs or repository variables.
2. Optionally set `MAX_UPLOADS_PER_RUN` under **Variables**. The default is 30
   attempts, including unsuccessful attempts. Zero removes the upload limit.
   Other non-sensitive settings use the application defaults.
3. Once the workflow and application files are on the default branch and Actions
   is enabled, open **Actions → Daily BotPilot sync → Run workflow**. Select
   the default branch and leave **Preview changes without uploads or deletions**
   checked for a dry run. Clear it only to apply changes. A scheduled run
   does not depend on the last manual selection.
4. In the workflow's run list, filter by the **schedule** event for daily runs.
   Open a run for its summary, then the **sync** job for step logs. Under
   **Artifacts**, download `bot-pilot-sync-<run-id>-<attempt>` and extract
   `sync-report.json`. Check `dry_run`, `success`, `upload_attempts` and
   `active_remote_after`. A preview should show zero attempts and zero
   cleaned documents. Use the run URL and downloaded JSON as hosted evidence.

The runner builds the image locally. Only the execution step receives the
secrets. The container writes reports as UID 1000 to a private bind mount.
The public report keeps counts and per-article statuses and omits remote
resource names, operation IDs and error text. A missing measurement is null
in JSON and unavailable in the summary. If the job fails before a report is
written, check the failed step's logs. No artifact can be recovered in that case.

## Docker

Build from the repository root. Docker selects the native Linux architecture.
The image runs `python main.py` once as UID/GID 1000 and returns its exit code.

```sh
docker build -t bot-pilot:local .
docker run --rm --env-file .env bot-pilot:local --dry-run
```

The preview reads Zendesk and the existing Gemini store. To keep its JSON
report after the container exits, mount a writable host directory.

```sh
mkdir -p reports
docker run --rm --env-file .env \
  -v "$PWD/reports:/app/reports" \
  bot-pilot:local --dry-run
```

On Linux, if the host directory belongs to a different non-root user, add
`--user "$(id -u):$(id -g)"` before the image name to run as its owner.

Use plain `NAME=value` lines in the local `.env` file. Alternatively, with
`API_KEY` and `FILE_SEARCH_STORE_NAME` already exported in your shell, pass
both by name. The store value must be the existing `fileSearchStores/...`
resource name. No credentials are needed at build time.

```sh
docker run --rm -e API_KEY -e FILE_SEARCH_STORE_NAME bot-pilot:local --dry-run
```

Omitting `--dry-run` applies changes, including uploads and cleanup of
superseded managed documents. `MAX_UPLOADS_PER_RUN` defaults to 30 attempts.
Setting it to 0 removes the application limit.

```sh
docker run --rm --env-file .env bot-pilot:local
```

## Configuration

Set `GEMINI_API_KEY` and `FILE_SEARCH_STORE_NAME` before calling
`load_config()` from `src.config`. Docker can supply `API_KEY`.
Process variables take priority over the project root `.env`. Within each
source, the first nonblank key wins, starting with `GEMINI_API_KEY`.

The remaining settings default to the values in `.env.sample`.
`REQUEST_TIMEOUT` is a positive whole number of seconds. Set
`MAX_RETRIES` to zero to disable retries. Model and store availability
are not checked by the configuration loader.

## Live verification on 2026-12-23

The [article list](2026-12-23/indexed-articles.csv) records the 32 distinct
article IDs and locales verified as active. The [execution summaries](2026-12-23/execution-reports.json)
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

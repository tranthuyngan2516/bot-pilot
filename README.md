# BotPilot

BotPilot converts OptiSigns Help Center articles to Markdown and syncs changes
to Gemini File Search. It compares SHA-256 hashes by article ID and locale,
verifies replacements before cleanup and retains articles missing from the source.

## Docker · one synchronization per run

Export your Gemini key as `API_KEY` in the shell. The second command runs a
**real sync** with up to 30 upload attempts. Docker treats `main.py` as the image tag.

```sh
docker build -t main.py .
docker run --rm -e API_KEY main.py
```

With only `API_KEY`, BotPilot reuses the unique `bot-pilot-knowledge-base`
store or creates it if absent. Multiple matches stop the run. Run initial
setup serially to avoid concurrent creation. An explicit store takes precedence.

## Local setup · Python 3.12

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m pytest -q
cp -n .env.sample .env
```

Set `GEMINI_API_KEY` in `.env` or keep `API_KEY` exported. For a fresh project,
`python -m src.verify_store setup` finds or creates the store and saves its name
in `.env`. Alternatively set `FILE_SEARCH_STORE_NAME=fileSearchStores/...` yourself.
Previews require a configured store. For Docker with an exported key, also pass `-e API_KEY`.

```sh
docker run --rm --env-file .env main.py --dry-run
python main.py --dry-run
python main.py
python -m src.chatbot "How do I add a YouTube video?"
```

## Daily job and evidence

[Actions logs](https://github.com/tranthuyngan2516/bot-pilot/actions/workflows/daily-sync.yml)
· [Successful manual preview](https://github.com/tranthuyngan2516/bot-pilot/actions/runs/51541770935)
· [Setup and artifacts](docs/operations.md)

The daily real sync at 00:15 UTC (07:15 Vietnam) requires both repository secrets
`GEMINI_API_KEY` and `FILE_SEARCH_STORE_NAME`. The linked preview verifies manual execution only.

Gemini splits Markdown on whitespace into chunks of up to 512 tokens with
up to 64 overlapping tokens to retain context across steps. The SDK reports
document counts but exposes no exact indexed chunk count.

[API/CLI evaluation](evaluation/README.md) uses a fixed 32-document sample.
Fresh runs may index different articles. AI Studio screenshot pending.
### Assistant Demo

![BotPilot answering a YouTube support question with a verified citation](docs/screenshots/01-chatbot-youtube-sanity-check.png)
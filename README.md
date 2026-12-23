# BotPilot

BotPilot will sync OptiSigns Help Center documentation to a Gemini File Search
Store for customer support. This phase provides configuration and tests only.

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

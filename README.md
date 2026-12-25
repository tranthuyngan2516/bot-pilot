
# BotPilot

An automated knowledge synchronization pipeline and RAG assistant for the OptiSigns Help Center, powered by Gemini File Search.

## Features

- Collects Zendesk articles and converts HTML to Markdown.
- Uses SHA-256 hashes to detect content changes and skip unchanged articles.
- Verifies new document versions before removing old versions.
- Answers support questions with verified source citations.
- Supports scheduled daily synchronization through GitHub Actions.

## Getting Started

Requires Python 3.12 and a Gemini API key.

```bash
git clone https://github.com/tranthuyngan2516/bot-pilot.git
cd bot-pilot
```

### macOS / Linux

```bash
python3.12 -m venv .venv
source .venv/bin/activate
cp -n .env.sample .env
```

### Windows (CMD)

```cmd
py -3.12 -m venv .venv
.venv\Scripts\activate.bat
copy .env.sample .env
```

### Configuration

```bash
python -m pip install -r requirements.txt
```

Set `GEMINI_API_KEY` in `.env`, then initialize the knowledge base:

```bash
python -m src.verify_store setup
python -m src.verify_store verify
```

The second command ensures the YouTube sample article is indexed.


## Run Locally

```bash
# Preview synchronization
python main.py --dry-run

# Synchronize articles
python main.py

# Ask the assistant
python -m src.chatbot "How do I add a YouTube video?"
```

Synchronization allows up to 30 upload attempts per run. Subsequent runs continue indexing remaining articles. Answers depend on the available indexed content.

## Docker

Set and export `API_KEY` in your shell before running:

```bash
docker build -t main.py .
docker run --rm -e API_KEY main.py
```

The container creates or reuses the BotPilot knowledge base, performs one synchronization and exits. Docker execution was verified in dry-run mode with exit code `0`.

## Daily Synchronization

Scheduled at **07:15 AM (UTC+7)** through GitHub Actions.

- [Daily job logs](https://github.com/tranthuyngan2516/bot-pilot/actions/workflows/daily-sync.yml)
- [Verified manual dry run](https://github.com/tranthuyngan2516/bot-pilot/actions/runs/51541770935)
- [Configuration and operations](docs/operations.md)

Automatic scheduled execution has not yet been verified.

## Indexing & Chunking

The demonstration uses 32 indexed articles. Documents are split into chunks
of up to 512 tokens, with up to 64 overlapping tokens to preserve context
between adjacent chunks.

Successful chunk processing is verified through the
[`STATE_ACTIVE`](https://ai.google.dev/api/file-search/documents)
document status. The exact indexed chunk count is not exposed by the
File Search API.

## Assistant Demo

The assistant was successfully tested in Google AI Studio (Build mode) using the existing Gemini File Search Store.

![Assistant answering a YouTube question with verified citations](docs/screenshots/13b-ai-studio-youtube-citation.png)

See the [evaluation report](evaluation/README.md) for results and limitations.

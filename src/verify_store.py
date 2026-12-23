"""Run python -m src.verify_store setup or python -m src.verify_store verify."""

import argparse
import os
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

import requests
from dotenv import set_key

from src.config import ENV_FILE, load_config
from src.file_store import CHUNK_SIZE, OVERLAP, FileStore, setup_store
from src.gemini_client import GeminiError, create_client
from src.processor import process_article, write_article
from src.scraper import _article

ARTICLE_ID = "360051014713"


def sample(config):
    url = f"https://support.optisigns.com/api/v2/help_center/en-us/articles/{ARTICLE_ID}.json"
    response = requests.get(url, timeout=config.request_timeout, allow_redirects=False)
    response.raise_for_status()
    article = process_article(_article(response.json()["article"]))
    if article.article_id != ARTICLE_ID or article.locale != "en-us":
        raise GeminiError("Unexpected Zendesk article")
    return article


def verify(store: FileStore, article):
    if article.article_id != ARTICLE_ID or article.locale != "en-us":
        raise GeminiError("Only the approved sample is allowed")
    docs = store.list_documents()
    matches = [d for d in docs if d.content_hash == article.content_hash]
    if len(matches) == 1:
        name = matches[0].name
        print("Existing hash found, skipped upload")
    elif matches or any(not d.is_managed or d.state != "STATE_ACTIVE" for d in docs):
        raise GeminiError("Ambiguous existing documents; inspect before uploading")
    else:
        with TemporaryDirectory() as directory:
            path = write_article(article, Path(directory))
            name = store.upload_document(article, path).name
        docs = store.list_documents()
        print("Upload operation completed")
    counts = Counter(d.state for d in docs)
    for state in ("STATE_ACTIVE", "STATE_PENDING", "STATE_FAILED"):
        print(state, counts[state])
    print("Chunk tokens", CHUNK_SIZE, "overlap", OVERLAP, "indexed chunks unavailable")
    doc = store.get_document(name)
    if (doc not in docs or not doc.is_managed or doc.state != "STATE_ACTIVE"
            or doc.article_id != ARTICLE_ID or doc.locale != article.locale
            or doc.content_hash != article.content_hash or doc.source_url != article.source_url):
        raise GeminiError("Document listing or metadata verification failed")
    print(doc.name, doc.article_id, doc.locale, doc.content_hash, doc.source_url,
          "bytes", doc.size_bytes if doc.size_bytes is not None else "unavailable")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("setup", "verify"))
    setup = parser.parse_args().action == "setup"
    config = load_config(setup=setup)
    with create_client(config) as client:
        name = config.file_search_store_name
        if setup and not name:
            name = setup_store(client)
        store = FileStore(client, name)
        print("Verified store", store.name)
        if setup:
            if "FILE_SEARCH_STORE_NAME" in os.environ and not config.file_search_store_name:
                raise GeminiError("An empty environment override masks the .env store")
            if not set_key(str(ENV_FILE), "FILE_SEARCH_STORE_NAME", name, quote_mode="never")[0]:
                raise GeminiError("Could not save store configuration")
        else:
            verify(store, sample(config))


if __name__ == "__main__":
    try:
        main()
    except GeminiError as exc:
        raise SystemExit(str(exc)) from None
    except Exception:
        raise SystemExit("Verification stopped; check local configuration and connectivity") from None

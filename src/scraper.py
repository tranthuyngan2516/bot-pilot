"""Collect public Zendesk articles without modifying their HTML."""

import re
import time
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qsl, urlsplit

import requests

from src.config import Config
from src.models import RawArticle, ScrapeResult

RETRYABLE = {429, 500, 502, 503, 504}


class ScrapeError(RuntimeError):
    """A request failed or Zendesk returned invalid collection data."""


def _retry_delay(header: str, attempt: int) -> float:
    backoff = 2 ** min(attempt, 5)
    try:
        seconds = int(header) if header.isdigit() else (
            parsedate_to_datetime(header).timestamp() - time.time()
        )
        return max(backoff, seconds)
    except (ValueError, OverflowError, TypeError, OSError):
        return backoff


def _fetch(session: requests.Session, url: str, config: Config) -> dict:
    for attempt in range(config.max_retries + 1):
        retry_after = ""
        try:
            response = session.get(url, timeout=config.request_timeout, allow_redirects=False)
        except (requests.Timeout, requests.ConnectionError, requests.exceptions.ChunkedEncodingError):
            error = "Zendesk connection failed"
        except requests.RequestException:
            raise ScrapeError("Zendesk request failed") from None
        else:
            if response.status_code == 200:
                try:
                    return response.json()
                except ValueError:
                    raise ScrapeError("Invalid Zendesk JSON") from None
            error = f"Zendesk returned HTTP {response.status_code}"
            if response.status_code not in RETRYABLE:
                raise ScrapeError(error)
            retry_after = response.headers.get("Retry-After", "")

        if attempt == config.max_retries:
            raise ScrapeError(error)
        time.sleep(_retry_delay(retry_after, attempt))


def _article(record: dict) -> RawArticle:
    if not isinstance(record, dict):
        raise ScrapeError("Invalid article record")
    for name in ("id", "section_id"):
        if type(record.get(name)) is not int or record[name] <= 0:
            raise ScrapeError(f"Invalid article {name}")
    for name in ("title", "html_url", "locale", "created_at", "updated_at", "body"):
        value = record.get(name)
        if not isinstance(value, str) or (name != "body" and not value.strip()):
            raise ScrapeError(f"Invalid article {name}")
    labels = record.get("label_names")
    if not isinstance(labels, list) or not all(isinstance(label, str) for label in labels):
        raise ScrapeError("Invalid article label_names")
    return RawArticle(
        article_id=str(record["id"]),
        title=record["title"],
        body=record["body"],
        source_url=record["html_url"],
        section_id=record["section_id"],
        locale=record["locale"],
        created_at=record["created_at"],
        updated_at=record["updated_at"],
        labels=labels,
    )


def _endpoint(config: Config) -> str:
    base = config.zendesk_base_url.rstrip("/")
    locale = config.zendesk_locale
    if not re.fullmatch(r"https://[a-zA-Z0-9.-]+(?::[0-9]+)?", base):
        raise ScrapeError("Expected a Zendesk HTTPS origin")
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", locale):
        raise ScrapeError("Invalid Zendesk locale")
    return f"{base}/api/v2/help_center/{locale}/articles.json"


def scrape_articles(config: Config) -> ScrapeResult:
    """Raise on invalid pages. A terminal count mismatch returns an incomplete result."""
    endpoint = _endpoint(config)
    url = endpoint
    seen = set()
    articles: dict[tuple[str, str], RawArticle] = {}
    expected = None

    with requests.Session() as session:
        while True:
            # Only the query may vary. Redirects are disabled on every request.
            if (not isinstance(url, str) or url.partition("?")[0] != endpoint
                    or "#" in url or any(c.isspace() for c in url)):
                raise ScrapeError("Unexpected pagination URL")
            page_key = tuple(sorted(parse_qsl(urlsplit(url).query, keep_blank_values=True)))
            if page_key in seen:
                raise ScrapeError("Repeated pagination URL")
            seen.add(page_key)

            page = _fetch(session, url, config)
            if not isinstance(page, dict) or "next_page" not in page:
                raise ScrapeError("Invalid Zendesk page")
            count = page.get("count")
            records = page.get("articles")
            if type(count) is not int or count < 0 or not isinstance(records, list):
                raise ScrapeError("Invalid Zendesk count or articles")
            if expected is None:
                expected = count
            elif count != expected:
                raise ScrapeError("Zendesk count changed during pagination")

            for record in records:
                article = _article(record)
                key = (article.article_id, article.locale)
                if key in articles and articles[key] != article:
                    raise ScrapeError("Conflicting duplicate article")
                articles[key] = article

            url = page["next_page"]
            if url is None:
                return ScrapeResult(list(articles.values()), expected, len(seen),
                                    len(articles) == expected)
            if not records:
                raise ScrapeError("Empty nonterminal page")

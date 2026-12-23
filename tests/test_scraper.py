from unittest.mock import Mock, patch

import pytest
import requests

from src.config import Config
from src.models import RawArticle
from src.scraper import ScrapeError, scrape_articles

BASE = "https://help.example.org"
URL = BASE + "/api/v2/help_center/fr/articles.json"
NEXT = URL + "?page=2"
CONFIG = Config("", "", "", BASE, "fr", 12, 2)
ARTICLE = {
    "id": 123, "title": "Bienvenue", "body": "<p>Hello</p>",
    "url": URL, "html_url": BASE + "/hc/fr/articles/123",
    "section_id": 45, "locale": "fr", "label_names": ["intro"],
    "created_at": "2025-01-01T00:00:00Z", "updated_at": "2026-01-01T00:00:00Z",
}


def response(status=200, **headers):
    return Mock(status_code=status, headers=headers)


def page(records, count=1, next_page=None):
    result = response()
    result.json.return_value = dict(articles=records, count=count, next_page=next_page)
    return result


@pytest.fixture
def http():
    with patch("requests.Session.get") as get, patch("src.scraper.time.sleep") as sleep:
        yield get, sleep


def test_single_page_metadata(http):
    get, _ = http
    get.return_value = page([ARTICLE])
    result = scrape_articles(CONFIG)
    get.assert_called_once_with(URL, timeout=12, allow_redirects=False)
    assert result.is_complete and result.pages_fetched == 1
    assert result.fetched_count == result.expected_count == 1
    assert result.articles == [RawArticle(
        "123", "Bienvenue", "<p>Hello</p>", ARTICLE["html_url"], 45, "fr",
        ARTICLE["created_at"], ARTICLE["updated_at"], ["intro"],
    )]


def test_multiple_pages_with_overlap(http):
    get, _ = http
    records = [dict(ARTICLE, id=i) for i in range(1, 62)]
    get.side_effect = [page(records[:30], 61, NEXT), page(records[29:], 61)]
    result = scrape_articles(CONFIG)
    assert result.is_complete and result.fetched_count == 61
    assert result.pages_fetched == 2
    get.assert_called_with(NEXT, timeout=12, allow_redirects=False)


def test_locale_is_part_of_identity(http):
    http[0].return_value = page([ARTICLE, dict(ARTICLE, locale="en-us")], 2)
    assert scrape_articles(CONFIG).fetched_count == 2


@pytest.mark.parametrize("expected", [0, 2])
def test_empty_or_incomplete(http, expected):
    http[0].return_value = page([], expected)
    result = scrape_articles(CONFIG)
    assert result.fetched_count == 0
    assert result.is_complete == (expected == 0)


@pytest.mark.parametrize("payload", [
    None, [], {}, {"articles": [], "count": 0},
    {"articles": {}, "count": 0, "next_page": None},
    {"articles": [], "count": True, "next_page": None},
])
def test_invalid_page(http, payload):
    http[0].return_value = response()
    http[0].return_value.json.return_value = payload
    with pytest.raises(ScrapeError):
        scrape_articles(CONFIG)


@pytest.mark.parametrize("record", [None, {}, dict(ARTICLE, body=None),
                                    dict(ARTICLE, label_names=[1]), dict(ARTICLE, title="Changed")])
def test_malformed_or_conflicting_article(http, record):
    http[0].return_value = page([ARTICLE, record])
    with pytest.raises(ScrapeError):
        scrape_articles(CONFIG)


@pytest.mark.parametrize("failure", [requests.Timeout(), requests.ConnectionError(), response(503)])
def test_retry_exhaustion(http, failure):
    get, sleep = http
    get.side_effect = [failure] * 3
    with pytest.raises(ScrapeError):
        scrape_articles(CONFIG)
    assert get.call_count == 3
    assert [call.args[0] for call in sleep.call_args_list] == [1, 2]


def test_rate_limit(http):
    get, sleep = http
    get.side_effect = [response(429, **{"Retry-After": "7"}), page([ARTICLE])]
    assert scrape_articles(CONFIG).is_complete
    sleep.assert_called_once_with(7)


@pytest.mark.parametrize("status", [302, 400, 401, 403, 404])
def test_failure_during_pagination(http, status):
    get, sleep = http
    get.side_effect = [page([ARTICLE], 2, NEXT), response(status)]
    with pytest.raises(ScrapeError, match=str(status)):
        scrape_articles(CONFIG)
    assert get.call_count == 2
    sleep.assert_not_called()


@pytest.mark.parametrize("link", [
    URL, NEXT.replace("https:", "http:"), NEXT.replace(BASE, BASE + ".example"),
    NEXT.replace(BASE, BASE + "@example.org"), NEXT.replace("/fr/", "/de/"),
    NEXT.replace(BASE, BASE + ":8443"), "", 42,
])
def test_loop_or_unexpected_url(http, link):
    get, _ = http
    get.return_value = page([ARTICLE], 2, link)
    with pytest.raises(ScrapeError, match="pagination URL"):
        scrape_articles(CONFIG)
    assert get.call_count == 1


def test_changing_count(http):
    http[0].side_effect = [page([ARTICLE], 2, NEXT), page([], 3)]
    with pytest.raises(ScrapeError, match="count changed"):
        scrape_articles(CONFIG)


@pytest.mark.parametrize("actual,complete", [(398, False), (399, True), (400, False)])
def test_unique_count_against_initial_total(http, actual, complete):
    records = [dict(ARTICLE, id=i + 1) for i in range(actual)]
    http[0].side_effect = [page(records[:200], 399, NEXT), page(records[200:], 399)]
    result = scrape_articles(CONFIG)
    assert result.expected_count == 399
    assert result.fetched_count == actual
    assert result.is_complete is complete

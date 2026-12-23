from dataclasses import dataclass


@dataclass(frozen=True)
class RawArticle:
    article_id: str
    title: str
    body: str
    source_url: str
    section_id: int
    locale: str
    created_at: str
    updated_at: str
    labels: list[str]


@dataclass(frozen=True)
class ScrapeResult:
    articles: list[RawArticle]
    expected_count: int
    pages_fetched: int
    is_complete: bool

    @property
    def fetched_count(self) -> int:
        return len(self.articles)

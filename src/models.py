from dataclasses import dataclass
from datetime import datetime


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


@dataclass(frozen=True)
class ProcessedArticle:
    article_id: str
    title: str
    source_url: str
    locale: str
    section_id: int
    created_at: str
    updated_at: str
    labels: list[str]
    filename: str
    markdown_content: str
    content_hash: str


@dataclass(frozen=True)
class RemoteDocument:
    name: str
    display_name: str | None
    article_id: str | None
    locale: str | None
    content_hash: str | None
    source_url: str | None
    updated_at: str | None
    state: str
    create_time: datetime | None
    size_bytes: int | None
    managed_by: str | None

    @property
    def is_managed(self) -> bool:
        return self.managed_by == "bot-pilot" and all((
            self.article_id, self.locale, self.content_hash, self.source_url, self.updated_at,
        ))


@dataclass
class ArticleOutcome:
    article_id: str
    locale: str
    status: str
    error: str | None = None
    operation_name: str | None = None
    document_name: str | None = None


@dataclass(frozen=True)
class ChatResponse:
    question: str
    answer: str
    citations: tuple[str, ...]
    grounded: bool
    duration_seconds: float
    token_usage: dict[str, int] | None
    file_references: tuple[dict[str, str], ...]
    inventory_seconds: float
    generation_seconds: float
    validation_seconds: float

"""One-shot reconciliation. Only Zendesk and Gemini supply article state."""

import json
import re
import time
from collections import Counter, defaultdict
from contextlib import ExitStack
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from src.config import Config
from src.file_store import FileStore, UploadError, setup_store
from src.gemini_client import create_client
from src.models import ArticleOutcome, ProcessedArticle, RemoteDocument
from src.processor import process_article, write_article
from src.scraper import scrape_articles

ACTIVE = "STATE_ACTIVE"
FAILED = "STATE_FAILED"
STATUSES = ("added", "updated", "unchanged", "failed", "deferred", "pending",
            "uncertain", "source_missing", "version_conflict", "planned")


def identity(article):
    return article.article_id, article.locale


def timestamp(value: str) -> datetime:
    result = datetime.fromisoformat(value)
    if result.tzinfo is None:
        raise ValueError("Missing time zone")
    return result


def current(doc: RemoteDocument, article: ProcessedArticle) -> bool:
    return (doc.is_managed and identity(doc) == identity(article)
            and doc.state == ACTIVE and doc.content_hash == article.content_hash
            and doc.source_url == article.source_url)


def resource(value):
    # Never include arbitrary transport error text in a report.
    return value if value and re.fullmatch(r"[A-Za-z0-9_./-]+", value) else None


class Reconciler:
    def __init__(self, store: FileStore, limit: int, dry_run: bool):
        self.store = store
        self.limit = limit
        self.dry_run = dry_run
        self.attempts = 0
        self.planned = 0
        self.cleaned = []
        self.cleanup_errors = []

    def reconcile(self, article: ProcessedArticle, docs: list[RemoteDocument]) -> ArticleOutcome:
        key = identity(article)
        source_time = timestamp(article.updated_at)
        versions = []
        for doc in sorted(docs, key=lambda d: d.name):
            if doc.state != ACTIVE:
                try:
                    doc = self.store.get_document(doc.name)
                except Exception:
                    return ArticleOutcome(*key, "uncertain", "State lookup failed", document_name=doc.name)
                if not doc.is_managed or identity(doc) != key:
                    return ArticleOutcome(*key, "uncertain", "Identity changed", document_name=doc.name)
            if doc.state not in (ACTIVE, FAILED):
                status = "pending" if doc.state == "STATE_PENDING" else "uncertain"
                return ArticleOutcome(*key, status, document_name=doc.name)
            if doc.content_hash == article.content_hash and doc.source_url != article.source_url:
                return ArticleOutcome(*key, "version_conflict", "Inconsistent citation metadata",
                                      document_name=doc.name)
            if timestamp(doc.updated_at) > source_time and not current(doc, article):
                return ArticleOutcome(*key, "version_conflict", "Newer remote version",
                                      document_name=doc.name)
            versions.append(doc)

        matches = [d for d in versions if current(d, article)]
        if matches:
            # Prefer the newest source timestamp, breaking ties by resource name.
            keep = max(matches, key=lambda d: timestamp(d.updated_at))
            if any(d.name != keep.name and timestamp(d.updated_at) > source_time for d in matches):
                return ArticleOutcome(*key, "version_conflict", "Newer duplicate versions",
                                      document_name=keep.name)
            status = "unchanged"
        else:
            if self.limit and self.attempts + self.planned >= self.limit:
                return ArticleOutcome(*key, "deferred")
            if self.dry_run:
                self.planned += 1
                return ArticleOutcome(*key, "planned")
            result = self.upload(article)
            if isinstance(result, ArticleOutcome):
                return result
            keep = result
            status = "updated" if any(d.state == ACTIVE for d in versions) else "added"

        if not self.dry_run:
            for old in versions:
                if old.name != keep.name:
                    self.cleanup(article, keep, old)
        return ArticleOutcome(*key, status, document_name=keep.name)

    def upload(self, article: ProcessedArticle) -> RemoteDocument | ArticleOutcome:
        key = identity(article)
        with TemporaryDirectory() as directory:
            path = write_article(article, Path(directory))
            self.attempts += 1
            try:
                keep = self.store.upload_document(article, path)
            except UploadError as exc:
                status = "failed" if exc.confirmed_failure else "uncertain"
                return ArticleOutcome(*key, status, "Indexing failed" if exc.confirmed_failure
                                      else "Upload not confirmed", resource(exc.operation_name),
                                      resource(exc.document_name))
            except Exception:
                return ArticleOutcome(*key, "uncertain", "Upload not confirmed")
        if not current(keep, article) or keep.updated_at != article.updated_at:
            status = "failed" if keep.state == FAILED else "uncertain"
            return ArticleOutcome(*key, status, "Replacement not verified", document_name=keep.name)
        return keep

    def cleanup(self, article, keep, old):
        try:
            retained = self.store.get_document(keep.name)
            candidate = self.store.get_document(old.name)
            if (retained.name != keep.name or not current(retained, article)
                    or candidate != old or timestamp(candidate.updated_at) > timestamp(article.updated_at)):
                raise ValueError("Document changed")
            self.store.delete_document(old.name, confirm=True)
            self.cleaned.append(old.name)
        except Exception:
            self.cleanup_errors.append({"name": old.name, "retained": keep.name,
                                        "error": "Revalidation or deletion failed"})


def sync(config: Config, *, store: FileStore | None = None, dry_run=False) -> dict:
    started = datetime.now(UTC)
    start = time.monotonic()
    report = dict(run_id=uuid4().hex, started_at=started.isoformat(), dry_run=dry_run,
                  source_complete=False, source_count=None, remote_before=None, remote_after=None,
                  active_remote_after=None, upload_limit=config.max_uploads_per_run, error=None)
    outcomes = []
    worker = None
    stage = "source collection"
    try:
        source = scrape_articles(config)
        keys = {identity(raw) for raw in source.articles}
        report.update(source_count=source.fetched_count, expected_count=source.expected_count)
        if not source.is_complete or len(keys) != source.fetched_count or len(keys) != source.expected_count:
            raise ValueError("Incomplete collection")
        report["source_complete"] = True
        articles = []
        for raw in source.articles:
            try:
                articles.append(process_article(raw))
            except Exception:
                outcomes.append(ArticleOutcome(*identity(raw), "failed", "Processing failed"))

        stage = "remote inventory"
        with ExitStack() as stack:
            if store is None:
                client = stack.enter_context(create_client(config))
                name = config.file_search_store_name
                if not name and not dry_run:
                    name = setup_store(client)
                store = FileStore(client, name)
            docs = store.inventory()
            report["remote_before"] = len(docs)
            groups = defaultdict(list)
            for doc in docs:
                if doc.is_managed:
                    groups[identity(doc)].append(doc)
            for key in sorted(groups.keys() - keys):
                outcomes.append(ArticleOutcome(*key, "source_missing"))

            stage = "reconciliation"
            worker = Reconciler(store, config.max_uploads_per_run, dry_run)
            # Rotate the stable ordering daily so persistent failures cannot
            # indefinitely consume a small budget on stateless runners.
            articles.sort(key=identity)
            offset = started.toordinal() % max(1, len(articles))
            for article in articles[offset:] + articles[:offset]:
                try:
                    outcome = worker.reconcile(article, groups[identity(article)])
                except Exception:
                    outcome = ArticleOutcome(*identity(article), "failed", "Reconciliation failed")
                outcomes.append(outcome)

            stage = "final inventory"
            if worker.attempts or worker.cleaned or worker.cleanup_errors:
                docs = store.inventory()
            report["remote_after"] = len(docs)
            report["active_remote_after"] = sum(doc.state == ACTIVE for doc in docs)
    except Exception:
        report["error"] = f"Failed during {stage}"

    counts = Counter(o.status for o in outcomes)
    cleaned = worker.cleaned if worker else []
    errors = worker.cleanup_errors if worker else []
    report.update(
        completed_at=datetime.now(UTC).isoformat(), duration_seconds=round(time.monotonic() - start, 3),
        upload_attempts=worker.attempts if worker else 0,
        counts={status: counts[status] for status in STATUSES},
        outcomes=[asdict(o) for o in outcomes],
        cleaned_documents=cleaned, cleanup_failures=errors,
        cleaned_count=len(cleaned), cleanup_failure_count=len(errors),
        success=not (report["error"] or errors or counts["failed"] or counts["pending"]
                     or counts["uncertain"] or counts["version_conflict"]),
    )
    return report


def write_report(report: dict, directory: Path = Path("reports")) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"sync-{report['run_id']}.json"
    path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return path

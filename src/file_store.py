"""Explicit, single-document Gemini File Search operations."""

import hashlib
import io
import math
import re
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

from google import genai
from google.genai import types

from src.gemini_client import GeminiError, sdk_call
from src.models import ProcessedArticle, RemoteDocument

DISPLAY_NAME = "bot-pilot-knowledge-base"
MODEL = "models/gemini-embedding-001"
CHUNK_SIZE = 512
OVERLAP = 64
STORE_PATTERN = r"fileSearchStores/[a-zA-Z0-9_-]+"
FIELDS = ("article_id", "locale", "content_hash", "source_url", "updated_at")


class UploadError(GeminiError):
    def __init__(self, reason, operation_name=None, document_name=None):
        self.confirmed_failure = reason in {"Operation failed", "STATE_FAILED"}
        self.operation_name = operation_name
        self.document_name = document_name
        super().__init__(f"{reason} (operation={operation_name}, document={document_name})")


def setup_store(client: genai.Client) -> str:
    """Reuse the unique BotPilot store or create it once if absent."""
    stores = client.file_search_stores
    with sdk_call("store discovery"):
        matches = [s for s in stores.list() if s.display_name == DISPLAY_NAME]
    if len(matches) > 1:
        raise GeminiError("Multiple BotPilot stores found")
    if matches:
        return matches[0].name
    with sdk_call("store creation; check store list before retrying"):
        return stores.create(config=types.CreateFileSearchStoreConfig(
            display_name=DISPLAY_NAME, embedding_model=MODEL,
        )).name


def _metadata(document: types.Document) -> dict:
    values = {}
    for item in document.custom_metadata or []:
        key = item.key
        value = item.string_value
        if key in values or item.numeric_value is not None or item.string_list_value is not None:
            value = None
        values[key] = value if value and value.strip() == value else None
    for key, pattern in (
        ("article_id", r"[0-9]+"), ("locale", r"[a-zA-Z0-9_-]+"),
        ("content_hash", r"[a-f0-9]{64}"), ("source_url", r"https?://[^/\s]+/\S+"),
    ):
        if not re.fullmatch(pattern, values.get(key) or ""):
            values[key] = None
    try:
        datetime.fromisoformat(values.get("updated_at") or "")
    except ValueError:
        values["updated_at"] = None
    return values


class FileStore:
    def __init__(self, client: genai.Client, name: str):
        if not re.fullmatch(STORE_PATTERN, name or "") or "knowledge-sync-test" in name:
            raise GeminiError("Invalid BotPilot store resource")
        self.client = client
        self.name = name
        self.stores = client.file_search_stores
        with sdk_call("store retrieval"):
            store = self.stores.get(name=name)
        if (store.name != name or store.display_name != DISPLAY_NAME
                or store.embedding_model != MODEL):
            raise GeminiError("Unexpected store identity or embedding model")
        self.documents = self.stores.documents

    def _validate(self, name: str):
        if not re.fullmatch(re.escape(self.name) + r"/documents/[a-zA-Z0-9_-]+", name or ""):
            raise GeminiError("Invalid document resource for configured store")

    def _remote(self, doc: types.Document) -> RemoteDocument:
        self._validate(doc.name)
        values = _metadata(doc)
        return RemoteDocument(
            name=doc.name, display_name=doc.display_name,
            state=doc.state.value if doc.state else "STATE_UNSPECIFIED",
            create_time=doc.create_time, size_bytes=doc.size_bytes,
            managed_by=values.get("managed_by"),
            **{key: values.get(key) for key in FIELDS},
        )

    def list_documents(self) -> list[RemoteDocument]:
        with sdk_call("document listing"):
            # SDK Pager iteration fetches subsequent pages automatically.
            return [self._remote(doc) for doc in self.documents.list(parent=self.name)]

    def inventory(self) -> list[RemoteDocument]:
        """Cross-check the fully consumed pager against the store totals."""
        docs = self.list_documents()
        with sdk_call("inventory verification"):
            store = self.stores.get(name=self.name)
            counts = Counter(doc.state for doc in docs)
            if (store.name != self.name or store.display_name != DISPLAY_NAME
                    or store.embedding_model != MODEL
                    or len({doc.name for doc in docs}) != len(docs)
                    or counts["STATE_ACTIVE"] != (store.active_documents_count or 0)
                    or counts["STATE_PENDING"] != (store.pending_documents_count or 0)
                    or counts["STATE_FAILED"] != (store.failed_documents_count or 0)):
                raise GeminiError("Inconsistent remote inventory")
        return docs

    def get_document(self, name: str) -> RemoteDocument:
        self._validate(name)
        with sdk_call("document retrieval"):
            doc = self._remote(self.documents.get(name=name))
            if doc.name != name:
                raise GeminiError("Mismatched document resource")
            return doc

    def delete_document(self, name: str, *, confirm: bool = False):
        if confirm is not True or not self.get_document(name).is_managed:
            raise GeminiError("Deletion requires explicit confirmation and BotPilot ownership")
        with sdk_call("document deletion"):
            self.documents.delete(name=name, config=types.DeleteDocumentConfig(force=True))

    def upload_document(self, article: ProcessedArticle, path: Path, *,
                        timeout: float = 180, interval: float = 3) -> RemoteDocument:
        if not all(math.isfinite(v) and v > 0 for v in (timeout, interval)):
            raise ValueError("Invalid polling limits")
        data = path.read_bytes()
        if (path.name != article.filename or data != article.markdown_content.encode()
                or hashlib.sha256(data).hexdigest() != article.content_hash):
            raise ValueError("Markdown file does not match processed article")
        metadata = {key: getattr(article, key) for key in FIELDS}
        metadata["managed_by"] = "bot-pilot"
        config = types.UploadToFileSearchStoreConfig(
            display_name=article.filename, mime_type="text/markdown",
            custom_metadata=[types.CustomMetadata(key=k, string_value=v)
                             for k, v in metadata.items()],
            chunking_config={"white_space_config": {
                "max_tokens_per_chunk": CHUNK_SIZE, "max_overlap_tokens": OVERLAP,
            }},
        )
        op_name = doc_name = None
        phase = "upload"
        try:
            op = self.stores.upload_to_file_search_store(
                file_search_store_name=self.name, file=io.BytesIO(data), config=config,
            )
            deadline = time.monotonic() + timeout
            while True:
                op_name = op.name or op_name
                if op.response and op.response.document_name:
                    self._validate(op.response.document_name)
                    doc_name = op.response.document_name
                if op.error is not None:
                    raise UploadError("Operation failed", op_name, doc_name)
                if op.done:
                    if not doc_name:
                        raise UploadError("Missing document resource", op_name)
                    phase = "document verification"
                    doc = self.get_document(doc_name)
                    if doc.state == "STATE_ACTIVE":
                        if any(getattr(doc, k) != v for k, v in metadata.items()):
                            raise UploadError("Metadata mismatch", op_name, doc_name)
                        return doc
                    if doc.state != "STATE_PENDING":
                        raise UploadError(doc.state, op_name, doc_name)
                    phase = "STATE_PENDING"
                else:
                    phase = "operation polling"
                remaining = deadline - time.monotonic()
                if remaining > 0:
                    time.sleep(min(interval, remaining))
                if time.monotonic() >= deadline:
                    raise UploadError(f"Timeout during {phase}", op_name, doc_name)
                if not op.done:
                    op = self.client.operations.get(op)
        except UploadError:
            raise
        except Exception:
            raise UploadError(f"Uncertain {phase}; inspect before retrying", op_name, doc_name) from None

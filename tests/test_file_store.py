from unittest.mock import Mock, patch

import pytest
from google.genai import types as t
from google.genai.pagers import Pager

from src.config import load_config
from src.file_store import DISPLAY_NAME, MODEL, FileStore, UploadError, setup_store
from src.gemini_client import GeminiError, create_client
from src.models import RawArticle
from src.processor import process_article, write_article
from src.verify_store import ARTICLE_ID, verify

STORE = "fileSearchStores/bot-pilot-knowledge-base-123"
NAME = STORE + "/documents/test"
ARTICLE = process_article(RawArticle(
    ARTICLE_ID, "Sample", "hello", "https://example.org/abc", 1, "en-us",
    "2025-01-01T00:00:00Z", "2026-01-01T00:00:00Z", [],
))
META = dict(article_id=ARTICLE_ID, locale="en-us", updated_at=ARTICLE.updated_at,
            source_url=ARTICLE.source_url, content_hash=ARTICLE.content_hash,
            managed_by="bot-pilot")
DONE = t.UploadToFileSearchStoreOperation(
    name="operations/123", done=True, response={"document_name": NAME})
WAIT = t.UploadToFileSearchStoreOperation(name="operations/123", done=False)


def document(state="STATE_ACTIVE", metadata=None, name=NAME):
    values = META if metadata is None else metadata
    return t.Document(name=name, state=state, size_bytes=50, custom_metadata=[
        t.CustomMetadata(key=k, string_value=v) for k, v in values.items()
    ])


@pytest.fixture
def client():
    sdk = Mock()
    stores = sdk.file_search_stores
    stores.get.return_value = t.FileSearchStore(
        name=STORE, display_name=DISPLAY_NAME, embedding_model=MODEL)
    stores.documents.get.return_value = document()
    stores.upload_to_file_search_store.return_value = DONE
    return sdk


@pytest.fixture
def store(client):
    return FileStore(client, STORE)


@pytest.fixture
def path(tmp_path):
    return write_article(ARTICLE, tmp_path)


def test_client(tmp_path):
    with patch.dict("os.environ", {"API_KEY": "test-value"}, clear=True):
        config = load_config(tmp_path / ".env", setup=True)
    with patch("src.gemini_client.genai.Client") as constructor:
        create_client(config)
        args = constructor.call_args.kwargs
        assert args["api_key"] == "test-value"
        assert args["http_options"].timeout == 30000
        assert args["http_options"].retry_options.attempts == 1


def test_setup(client):
    stores = client.file_search_stores
    stores.list.return_value = [t.FileSearchStore(display_name="knowledge-sync-test")]
    stores.create.return_value = stores.get.return_value
    assert setup_store(client) == STORE
    config = stores.create.call_args.kwargs["config"]
    assert (config.display_name, config.embedding_model) == (DISPLAY_NAME, MODEL)
    stores.list.return_value = [stores.get.return_value]
    assert setup_store(client) == STORE
    stores.create.assert_called_once()


def test_retrieval(client, store):
    stores = client.file_search_stores
    stores.get.assert_called_once_with(name=STORE)
    stores.create.assert_not_called()
    stores.get.return_value.display_name = "knowledge-sync-test"
    with pytest.raises(GeminiError):
        FileStore(client, STORE)


def test_upload(store, path):
    upload = store.stores.upload_to_file_search_store
    upload.return_value = WAIT
    store.client.operations.get.return_value = DONE
    store.documents.get.side_effect = [document("STATE_PENDING"), document()]
    with patch("src.file_store.time.sleep"):
        doc = store.upload_document(ARTICLE, path)
    assert doc.name == NAME and doc.size_bytes == 50 and doc.is_managed
    store.client.operations.get.assert_called_once_with(WAIT)
    config = upload.call_args.kwargs["config"]
    assert config.mime_type == "text/markdown" and config.display_name == ARTICLE.filename
    assert {m.key: m.string_value for m in config.custom_metadata} == META
    chunk = config.chunking_config.white_space_config
    assert (chunk.max_tokens_per_chunk, chunk.max_overlap_tokens) == (512, 64)
    store.documents.delete.assert_not_called()


@pytest.mark.parametrize("state", ["STATE_FAILED", "STATE_UNSPECIFIED"])
def test_state(store, path, state):
    store.documents.get.return_value = document(state)
    with pytest.raises(UploadError, match=state) as error:
        store.upload_document(ARTICLE, path)
    assert error.value.document_name == NAME


@pytest.mark.parametrize("op", [WAIT, DONE])
def test_timeout(store, path, op):
    store.stores.upload_to_file_search_store.return_value = op
    store.documents.get.return_value = document("STATE_PENDING")
    with patch("src.file_store.time.monotonic", side_effect=[0, 2, 2]):
        with pytest.raises(UploadError, match="Timeout") as error:
            store.upload_document(ARTICLE, path, timeout=1)
    assert error.value.operation_name == WAIT.name
    assert error.value.document_name == (NAME if op.done else None)


def test_operation_error(store, path):
    store.stores.upload_to_file_search_store.return_value = t.UploadToFileSearchStoreOperation(
        done=True, error={"message": "sensitive"})
    with pytest.raises(UploadError, match="Operation failed") as error:
        store.upload_document(ARTICLE, path)
    assert "sensitive" not in str(error.value)


def test_ambiguous(store, path):
    upload = store.stores.upload_to_file_search_store
    upload.side_effect = TimeoutError("sensitive")
    with pytest.raises(UploadError, match="Uncertain") as error:
        store.upload_document(ARTICLE, path)
    assert "sensitive" not in str(error.value)
    upload.assert_called_once()


def test_pages(store):
    first = t.ListDocumentsResponse(documents=[document()], next_page_token="next")
    request = Mock(return_value=t.ListDocumentsResponse(documents=[document(name=NAME+"2")]))
    store.documents.list.return_value = Pager("documents", request, first, {})
    assert [d.name for d in store.list_documents()] == [NAME, NAME+"2"]
    request.assert_called_once()


@pytest.mark.parametrize("metadata", [{}, dict(META, managed_by="other"),
                                      dict(META, content_hash="invalid"), dict(META, article_id="")])
def test_unmanaged(store, metadata):
    store.documents.get.return_value = document(metadata=metadata)
    assert not store.get_document(NAME).is_managed
    with pytest.raises(GeminiError):
        store.delete_document(NAME, confirm=True)
    store.documents.delete.assert_not_called()


@pytest.mark.parametrize("name", [STORE, NAME+"/extra", "fileSearchStores/other/documents/test"])
def test_wrong_resource(store, name):
    with pytest.raises(GeminiError):
        store.delete_document(name, confirm=True)
    store.documents.get.assert_not_called()


def test_delete(store):
    with pytest.raises(GeminiError):
        store.delete_document(NAME)
    store.delete_document(NAME, confirm=True)
    store.documents.delete.assert_called_once_with(name=NAME, config=t.DeleteDocumentConfig(force=True))


def test_existing_hash(store):
    store.documents.list.return_value = [document()]
    verify(store, ARTICLE)
    store.stores.upload_to_file_search_store.assert_not_called()


def test_incomplete_inventory(store):
    store.stores.get.return_value.active_documents_count = 2
    store.documents.list.return_value = [document()]
    with pytest.raises(GeminiError, match="inventory"):
        store.inventory()


def test_duplicate_inventory_resource(store):
    store.stores.get.return_value.active_documents_count = 2
    store.documents.list.return_value = [document(), document()]
    with pytest.raises(GeminiError, match="inventory"):
        store.inventory()


def test_ambiguous_store_never_creates(client):
    stores = client.file_search_stores
    stores.list.return_value = [stores.get.return_value, stores.get.return_value]
    with pytest.raises(GeminiError, match="Multiple"):
        setup_store(client)
    stores.create.assert_not_called()

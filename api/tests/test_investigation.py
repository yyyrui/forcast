"""調查流程的測試：報告快取的 key 要跟著知識庫版本變。"""

from app.config import settings
from app.investigation import report_cache_key
from app.rag.retriever import RunbookRetriever


def test_cache_key_depends_on_knowledge_version(tmp_path):
    incident = {"fingerprint": "abc123"}
    retriever = RunbookRetriever(settings.runbook_dir)

    with_rag = report_cache_key(incident, retriever)
    without_rag = report_cache_key(incident, None)
    assert with_rag.startswith("abc123:")
    # RAG 開或關、知識庫改版，都不能共用同一份快取的報告
    assert with_rag != without_rag
    assert report_cache_key(incident, RunbookRetriever(tmp_path)) != with_rag

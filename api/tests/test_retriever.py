"""runbook 檢索（RAG）的測試，包含一個小型的檢索評估。"""

import pytest

from app.config import settings
from app.rag.retriever import RunbookRetriever, parse_runbook, tokenize


@pytest.fixture(scope="module")
def retriever() -> RunbookRetriever:
    return RunbookRetriever(settings.runbook_dir)


# ---------- 斷詞與解析 ----------


def test_tokenize_english_words_and_chinese_bigrams():
    assert tokenize("連線池耗盡 Timeout acquiring") == ["timeout", "acquiring", "連線", "線池", "池耗", "耗盡"]


def test_tokenize_drops_numbers_and_splits_metric_names():
    # 數字每次都不同，對檢索沒幫助；指標名稱拆開，查詢只寫 latency 也對得到
    assert tokenize("latency_p95_ms 916 pool_size=10") == ["latency", "p95", "ms", "pool", "size"]


def test_parse_runbook_reads_front_matter_and_sections():
    raw = "---\ntitle: 測試\nkeywords: a, b\n---\n\n## 症狀\n\n- 很慢\n\n## 處理方式\n\n- 重開\n"
    meta, chunks = parse_runbook("rb-test", raw)

    assert meta == {"title": "測試", "keywords": "a, b"}
    assert [(c.section, c.text) for c in chunks] == [("症狀", "- 很慢"), ("處理方式", "- 重開")]
    assert all(c.doc_id == "rb-test" and c.title == "測試" for c in chunks)


def test_template_is_not_loaded(retriever):
    assert "_TEMPLATE" not in retriever.doc_ids()
    assert len(retriever.doc_ids()) >= 7


def test_every_runbook_follows_the_template(retriever):
    # 固定模板：每份 runbook 都要有標題與四個段落，檢索結果才一致
    sections = {}
    for chunk in retriever.chunks:
        sections.setdefault(chunk.doc_id, []).append(chunk.section)
    for doc_id in retriever.doc_ids():
        assert retriever.titles[doc_id] != doc_id, f"{doc_id} 沒有 title"
        assert sections[doc_id] == ["症狀", "常見原因", "確認步驟", "處理方式"], doc_id


# ---------- 檢索評估：查詢 → 正確的 runbook 要排在前 3 名 ----------
# 模擬資料裡三個事件（見 scripts/generate_simulated_data.py），agent 可能會用的查詢。
# 改 runbook 時跑這組測試，確認檢索品質沒有變差。

EVAL_CASES = [
    # 事件 A：部署後連線池耗盡
    ("Timeout acquiring connection from pool calling payment-service", "rb-conn-pool-exhaustion"),
    ("POST /checkout 503 upstream timeout", "rb-conn-pool-exhaustion"),
    ("連線池 逾時", "rb-conn-pool-exhaustion"),
    ("部署後 錯誤率 升高 回滾", "rb-deploy-regression"),
    # 事件 B：凌晨批次作業吃 CPU
    ("GC pause during report-export", "rb-batch-job-cpu"),
    ("CPU throttling detected on node pool", "rb-batch-job-cpu"),
    ("CPU 飆高 但流量正常", "rb-batch-job-cpu"),
    # 事件 C：行銷推播流量
    ("Scaling api replicas cpu target exceeded", "rb-traffic-surge"),
    ("流量暴增 行銷推播", "rb-traffic-surge"),
    ("push campaign request_rate spike", "rb-traffic-surge"),
    # 干擾用的 runbook 也要找得到
    ("No space left on device", "rb-disk-full"),
    ("Slow query on products table", "rb-slow-query"),
]


@pytest.mark.parametrize(("query", "expected"), EVAL_CASES)
def test_retrieval_hit_at_3(retriever, query, expected):
    top3 = [hit.chunk.doc_id for hit in retriever.search(query, top_k=3)]
    assert expected in top3, f"{query!r} 的前 3 名是 {top3}"


def test_retrieval_top1_accuracy(retriever):
    # 整體門檻：至少 90% 的查詢第 1 名就是正確的 runbook
    correct = sum(retriever.search(q, top_k=1)[0].chunk.doc_id == expected for q, expected in EVAL_CASES)
    assert correct / len(EVAL_CASES) >= 0.9


# ---------- 邊界情況 ----------


def test_unrelated_query_returns_nothing(retriever):
    assert retriever.search("量子力學") == []
    assert retriever.search("") == []


def test_empty_or_missing_folder(tmp_path):
    empty = RunbookRetriever(tmp_path / "does-not-exist")
    assert empty.doc_ids() == []
    assert empty.search("timeout") == []


def test_version_changes_when_a_runbook_changes(tmp_path):
    path = tmp_path / "rb-a.md"
    path.write_text("---\ntitle: A\n---\n\n## 症狀\n\n- 第一版\n", encoding="utf-8")
    v1 = RunbookRetriever(tmp_path).version
    assert RunbookRetriever(tmp_path).version == v1  # 內容不變，版本不變

    path.write_text("---\ntitle: A\n---\n\n## 症狀\n\n- 第二版\n", encoding="utf-8")
    assert RunbookRetriever(tmp_path).version != v1

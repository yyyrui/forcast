"""Runbook 檢索：RAG 的 R（Retrieval）。

知識來源是 data/knowledge/runbooks/*.md（團隊的維運手冊，用固定模板寫），流程：
1. 載入：讀每個 Markdown 檔，檔名就是 runbook id；開頭 --- 之間是標題、關鍵字等欄位
2. 切段：依「## 」標題切成段落（症狀、常見原因、確認步驟、處理方式），每段是一個檢索單位
3. 建索引：每段斷詞後交給 BM25
4. 搜尋：查詢用同樣的方式斷詞，回傳分數最高的幾段

為什麼用 BM25（關鍵字檢索），不用向量資料庫：
- 知識庫只有十幾份文件，不值得為它多架一個資料庫服務
- SRE 的查詢多半是精確字詞（錯誤訊息、服務名稱、指標名稱），關鍵字比對就很準
- 不需要 embedding 的 API key，結果固定，CI 和 mock LLM 照樣能跑
之後要換成向量檢索，只要換掉這個檔案；search() 的輸入輸出不變，agent 那邊不用改。
"""

import hashlib
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from rank_bm25 import BM25Okapi

from app.config import settings

_WORD = re.compile(r"[a-z][a-z0-9]*")  # 英文單字：字母開頭，所以純數字不算
_CJK = re.compile(r"[一-鿿]+")  # 連續的中文字
_FRONT_MATTER = re.compile(r"\A---\n(.*?)\n---\n", re.S)
_COMMENT = re.compile(r"<!--.*?-->", re.S)
_HEADING = re.compile(r"^## +(.+)$", re.M)

# 標題與關鍵字欄位會加進「每一段」的索引：
# 搜尋「連線池」時，連線池 runbook 的處理方式段落也找得到，不會只找到提到這個詞的那一段
_HEADER_FIELDS = ("title", "keywords", "services", "metrics")


def tokenize(text: str) -> list[str]:
    """斷詞：英文取單字並轉小寫，中文每兩個字切一段（bigram）。

    例：「連線池耗盡 Timeout acquiring」→ timeout, acquiring, 連線, 線池, 池耗, 耗盡
    - 中文不用 jieba 之類的斷詞套件：二字切法不需要詞典，對「連線池」「回滾」這種短詞已經夠用
    - 純數字不收：log 裡的數字（毫秒、筆數）每次都不同，對檢索沒有幫助
    - latency_p95_ms 會切成 latency, p95, ms：查詢只寫 latency 也對得到
    """
    text = text.lower()
    tokens = _WORD.findall(text)
    for run in _CJK.findall(text):
        if len(run) == 1:
            tokens.append(run)
        else:
            tokens.extend(run[i : i + 2] for i in range(len(run) - 1))
    return tokens


@dataclass(frozen=True)
class Chunk:
    """一段 runbook，也就是一個檢索單位。"""

    doc_id: str
    title: str
    section: str
    text: str


@dataclass(frozen=True)
class Hit:
    chunk: Chunk
    score: float


def parse_runbook(doc_id: str, raw: str) -> tuple[dict[str, str], list[Chunk]]:
    """把一份 runbook 拆成「開頭欄位」與「段落」。"""
    raw = raw.replace("\r\n", "\n")  # Windows 上編輯過的檔案可能是 CRLF

    meta: dict[str, str] = {}
    match = _FRONT_MATTER.match(raw)
    if match:
        # 開頭欄位一行一個「key: value」，自己解析，不為了這幾行多裝 YAML 套件
        for line in match.group(1).splitlines():
            key, sep, value = line.partition(":")
            if sep:
                meta[key.strip()] = value.strip()
        raw = raw[match.end() :]
    raw = _COMMENT.sub("", raw)
    title = meta.get("title", doc_id)

    # re.split 遇到有括號的 pattern，會把標題也留在結果裡：
    # ["第一個 ## 之前的文字", "症狀", "症狀的內容", "常見原因", "常見原因的內容", ...]
    parts = _HEADING.split(raw)
    chunks = []
    intro = parts[0].strip()
    if intro:
        chunks.append(Chunk(doc_id, title, "概要", intro))
    for heading, body in zip(parts[1::2], parts[2::2], strict=True):
        if body.strip():
            chunks.append(Chunk(doc_id, title, heading.strip(), body.strip()))
    return meta, chunks


class RunbookRetriever:
    """啟動時把整個資料夾讀進記憶體建索引（十幾份文件只要幾毫秒），之後每次搜尋都在記憶體裡算。"""

    def __init__(self, runbook_dir: Path) -> None:
        self.titles: dict[str, str] = {}  # runbook id → 標題
        self.chunks: list[Chunk] = []
        corpus: list[list[str]] = []
        digest = hashlib.sha256()

        paths = sorted(runbook_dir.glob("*.md")) if runbook_dir.is_dir() else []
        for path in paths:
            if path.name.startswith("_"):  # _TEMPLATE.md 這類檔案不是 runbook
                continue
            raw = path.read_text(encoding="utf-8")
            digest.update(path.name.encode())
            digest.update(raw.encode())

            meta, chunks = parse_runbook(path.stem, raw)
            self.titles[path.stem] = meta.get("title", path.stem)
            header = " ".join(meta.get(field, "") for field in _HEADER_FIELDS)
            for chunk in chunks:
                self.chunks.append(chunk)
                corpus.append(tokenize(f"{header}\n{chunk.section}\n{chunk.text}"))

        # 知識庫版本：任何一份 runbook 改了，版本就會變。worker 用它當報告快取 key 的一部分，
        # runbook 更新後不會拿到用舊知識庫寫的報告
        self.version = digest.hexdigest()[:12]
        # BM25Okapi 收到空的 corpus 會除以零，所以沒有 runbook 時不建索引
        self._bm25 = BM25Okapi(corpus) if corpus else None

    def doc_ids(self) -> list[str]:
        return list(self.titles)

    def search(self, query: str, top_k: int = 3) -> list[Hit]:
        """回傳分數最高的 top_k 段。分數 0 表示查詢的字一個都沒出現，這種結果不回傳。"""
        tokens = tokenize(query)
        if self._bm25 is None or not tokens:
            return []
        scores = self._bm25.get_scores(tokens)
        ranked = sorted(range(len(scores)), key=lambda i: scores[i], reverse=True)
        return [Hit(self.chunks[i], round(float(scores[i]), 3)) for i in ranked[:top_k] if scores[i] > 0]


@lru_cache
def get_retriever() -> RunbookRetriever:
    return RunbookRetriever(settings.runbook_dir)

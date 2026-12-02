"""Discord 推播：偵測到新事件時，把重點送到團隊的 Discord 頻道。

訊息內容：異常指標、時段、峰值與正常值、規則找到的相關部署、建議先看的 runbook、前端報告連結。
不等 agent 調查完才送：值班的人越早知道越好，報告完成後點連結就能看。

設計：
- 只用標準庫 urllib：一個 POST 不值得多裝 requests / httpx
- webhook 網址等同密碼（拿到就能往頻道發訊息），放 .env / K8s Secret，log 裡不印出來
- 推播失敗只記 log，不影響調查：通知是附加功能，不能讓它把主流程弄壞
- allowed_mentions 設成空的：指標名稱來自使用者上傳的 CSV，
  如果有人把指標取名為 @everyone，Discord 也不會真的通知全頻道
"""

import json
import logging
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import datetime

from app.rag.retriever import RunbookRetriever

logger = logging.getLogger(__name__)

# Discord 會擋掉 Python 預設的 User-Agent（Python-urllib/3.x），回 403，所以要自己設
USER_AGENT = "aiops-incident-bot/1.0"
TIMEOUT_SECONDS = 10
MAX_RETRY_WAIT_SECONDS = 10  # 被限流（429）時最多等這麼久再重試一次，避免卡住 worker
SUGGESTED_RUNBOOKS = 2

COLOR_SPIKE = 0xDC2626  # 紅：指標升高
COLOR_DROP = 0xD97706  # 橘：指標下降

# 寄送函式：(url, body bytes) → (HTTP 狀態碼, 回應內容)。測試時換成假的，不用真的連網
Sender = Callable[[str, bytes], tuple[int, bytes]]


class NotifyError(Exception):
    pass


def _post(url: str, body: bytes) -> tuple[int, bytes]:
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as res:
            return res.status, res.read()
    except urllib.error.HTTPError as exc:  # 4xx / 5xx 也當成正常回應，交給呼叫端判斷
        return exc.code, exc.read()


def suggest_runbooks(retriever: RunbookRetriever | None, incident: dict, limit: int = SUGGESTED_RUNBOOKS) -> list[dict]:
    """用指標名稱、變化方向、相關部署當關鍵字搜尋 runbook，回傳最相關的幾份（不重複）。

    這是關鍵字比對的建議，不是 agent 的結論：讓值班的人在報告出來前，先知道可以翻哪份手冊。
    """
    if retriever is None:
        return []
    words = [incident["metric"], "升高" if incident["direction"] == "spike" else "下降"]
    deployment = incident.get("related_deployment")
    if deployment:
        words += [deployment["service"], "deployment 部署 回滾"]

    suggestions: list[dict] = []
    for hit in retriever.search(" ".join(words), top_k=10):
        if all(s["doc_id"] != hit.chunk.doc_id for s in suggestions):
            suggestions.append({"doc_id": hit.chunk.doc_id, "title": hit.chunk.title})
        if len(suggestions) == limit:
            break
    return suggestions


def _fmt(ts: datetime) -> str:
    return ts.strftime("%Y-%m-%d %H:%M")


def build_payload(incident: dict, runbooks: list[dict], report_url: str) -> dict:
    """組 Discord webhook 的 JSON（一則 embed）。格式見 Discord 文件的 Execute Webhook。"""
    spike = incident["direction"] == "spike"
    deployment = incident.get("related_deployment")
    if deployment:
        deploy_text = (
            f"{deployment['service']} {deployment['version']}，部署後 {deployment['minutes_after_deploy']} 分鐘開始異常\n"
            "（規則：事件前 15 分鐘內有部署。只代表時間吻合，不代表因果）"
        )
    else:
        deploy_text = "事件前 15 分鐘內沒有部署"
    runbook_text = "\n".join(f"• {r['title']}（{r['doc_id']}）" for r in runbooks) or "沒有找到相關的 runbook"

    return {
        "username": "AIOps",
        "allowed_mentions": {"parse": []},
        "embeds": [
            {
                # Discord 的 embed 標題上限 256 字；指標名稱來自使用者，截斷避免整則被拒
                "title": f"異常事件：{incident['metric']} {'升高' if spike else '下降'}"[:256],
                "url": report_url,
                "color": COLOR_SPIKE if spike else COLOR_DROP,
                "description": f"agent 已開始調查，報告完成後可在這裡查看：{report_url}",
                "fields": [
                    {
                        "name": "時段（UTC）",
                        "value": f"{_fmt(incident['start'])} ~ {_fmt(incident['end'])}",
                        "inline": True,
                    },
                    {
                        "name": "峰值 / 正常值",
                        "value": f"{incident['peak_value']:.2f} / {incident['expected']:.2f}（分數 {incident['score']:.1f}）",
                        "inline": True,
                    },
                    {"name": "相關部署", "value": deploy_text},
                    {"name": "建議先看的 runbook（關鍵字比對）", "value": runbook_text},
                ],
                "timestamp": incident["peak_time"].isoformat(),
                "footer": {"text": f"事件 {incident['_id']}"},
            }
        ],
    }


class DiscordNotifier:
    def __init__(
        self,
        webhook_url: str,
        public_base_url: str,
        retriever: RunbookRetriever | None,
        sender: Sender = _post,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.webhook_url = webhook_url
        self.public_base_url = public_base_url.rstrip("/")
        self.retriever = retriever
        self._send = sender
        self._sleep = sleep

    def report_url(self, incident_id: str) -> str:
        # 前端讀網址的 #incident=<id>，直接打開這個事件的報告
        return f"{self.public_base_url}/#incident={incident_id}"

    def notify(self, incident: dict) -> None:
        """送出通知；失敗時拋出 NotifyError（呼叫端決定怎麼記錄）。"""
        payload = build_payload(incident, suggest_runbooks(self.retriever, incident), self.report_url(incident["_id"]))
        body = json.dumps(payload, ensure_ascii=False).encode()

        try:
            status, content = self._send(self.webhook_url, body)
            if status == 429:
                # 被限流：Discord 會告訴我們要等幾秒（retry_after），等一下再試一次
                wait = _retry_after(content)
                logger.warning("Discord 限流，%.1f 秒後重試", wait)
                self._sleep(wait)
                status, content = self._send(self.webhook_url, body)
        except OSError as exc:  # 連線失敗、逾時（URLError 也是 OSError）
            raise NotifyError(f"無法連線到 Discord：{exc}") from exc

        if not 200 <= status < 300:
            # 只記狀態碼與 Discord 的錯誤訊息，不記網址（網址就是密碼）
            raise NotifyError(f"Discord 回應 HTTP {status}：{content[:200].decode(errors='replace')}")


def _retry_after(content: bytes) -> float:
    try:
        wait = float(json.loads(content).get("retry_after", 1))
    except (ValueError, AttributeError):
        wait = 1.0
    return min(max(wait, 0.0), MAX_RETRY_WAIT_SECONDS)

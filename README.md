# AIOps 事件調查平台（AIOps Incident Investigator）

在 K8s 上監控一個服務：部署壞版本後幾十秒內偵測到錯誤率升高，用規則標出是哪一次部署、推播到 Discord 並附上處理手冊，人確認後在前端一鍵回滾。上傳的監控資料（CSV）則由 AI agent 自動查詢同時段的其他指標、錯誤 log 與部署紀錄，並搜尋團隊的維運手冊（runbook），寫出一份「可能原因、證據、建議處理」的事件報告，取代工程師半夜爬 log 的第一輪調查。

後端以 FastAPI 撰寫，偵測用統計方法（STL 分解 + robust z-score），調查用 Claude API 的 tool use，runbook 檢索（RAG）用 BM25，偵測完在背景（FastAPI BackgroundTasks）調查，報告用 Redis 快取。即時指標來自 Prometheus，部署紀錄讀 K8s 的版本歷史，回滾用 K8s Python client。全部用 Docker 容器化，透過 GitHub Actions 自動測試與掃描，部署到 Kubernetes（kind）。

> 這個專案一開始是需求預測服務（ETS 預測 + 80% 區間），之後重構成 AIOps。因為模型、API、基礎設施從一開始就分開，重構時只換掉偵測與調查的部分，Docker、MongoDB、部署方式都沿用。過程見 Git 紀錄。

---

## 範圍

這是實習求職用的作品。原則：**每個用到的技術都要能講清楚為什麼用、怎麼運作，比功能多更重要。** 所以一度砍成最小版，後來把示範主線（壞版本 → 偵測 → 部署關聯 → 通知 → 回滾）補回來，選做的仍然不做。

**已完成**

- [x] 統計異常偵測（STL + robust z-score），相鄰異常點合併成事件
- [x] 偵測評估：NAB 與模擬資料上的 recall、precision、誤報率
- [x] AI agent 調查：Claude tool use，查指標、log、部署紀錄，寫出事件報告；沒有 API key 時用 mock LLM
- [x] runbook 知識庫（RAG，BM25 檢索）：agent 調查時搜尋，Discord 通知附上建議的 runbook
- [x] 規則式部署關聯：事件前 15 分鐘內有部署就標出版本
- [x] Discord 推播：異常指標、時段、相關部署、建議的 runbook、報告連結
- [x] 測試：125 個，覆蓋率 93%；API 測試用假的 MongoDB、Redis、LLM、Prometheus、K8s API，不需要任何外部服務
- [x] CI（GitHub Actions）：ruff → pytest + 覆蓋率 → 建 image → Trivy 漏洞掃描
- [x] Kubernetes（kind）：api、frontend、MongoDB（PVC）、Redis；API key、webhook 網址、資料庫密碼放 Secret；API 有 readiness / liveness probe
- [x] 簡化架構：拿掉 worker 與 Redis 佇列，調查改用 FastAPI 的 BackgroundTasks；Redis 只留報告快取
- [x] 被監控的示範服務 demo-app：提供 `/metrics`，`FAULT_RATE` 環境變數模擬壞版本
- [x] Prometheus 收集 demo-app 的錯誤率與回應時間；偵測器多一個資料來源，K8s CronJob 每 5 分鐘偵測一次
- [x] 部署紀錄改讀 K8s 的版本歷史（ReplicaSet）
- [x] 一鍵回滾：前端按鈕（先跳確認）→ API 用 K8s Python client 回滾；ServiceAccount 只能動 demo-app

**接下來**

- [ ] main 設 branch protection：CI 沒過的 PR 合併不進去
- [ ] README 收尾、3 分鐘示範影片、面試準備筆記

**刻意不做**（理由：超出實習作品需要的範圍，做了也很難在面試時講透）

- 推 image 到 GHCR、ArgoCD：kind 跑在本機，直接把 image 載入叢集就好
- 預測式警示（ETS）、conformal 門檻
- agent 改查 Prometheus 指標與真實 log：agent 的指標、log 工具只讀模擬資料，**只有部署紀錄**在 K8s 上改讀 demo-app 的真實版本歷史（見設計決策「agent 的折衷」）。所以即時事件的 agent 報告只能說「事件前剛部署了某版本，時間吻合」，信心 low
- RAG 擴充（向量資料庫、事件記憶）、Helm、Istio、公有雲

這個東西有什麼用：一個真實場景

半夜 3 點，公司剛上線新版本，結果每 3 筆訂單就有 1 筆失敗。

沒有這套系統時：

等客人抱怨、或某個監控響了，值班工程師被叫醒
他打開好幾個畫面，一邊看圖一邊翻 log
他再問同事「剛剛誰部署了什麼？」，查手冊看怎麼處理，最後才手動回滾
前後 30 分鐘到 1 小時，這段時間訂單一直在失敗
有這套系統時：

每 5 分鐘自動檢查錯誤率，壞版本上線約 20 秒後判定異常
自動標出「事件前 0.4 分鐘部署了 demo-app v1.1」
Discord 跳出通知，附上「部署後出問題該怎麼處理」的手冊
工程師點開網頁看完，按「回滾」，錯誤率回到 0%
這些都是你叢集上實際跑出來的紀錄。業界把它叫 AIOps：把值班工程師前 5 分鐘的苦工自動化。衡量指標是 MTTR（平均修復時間）。
---

## 功能

- 上傳指標 CSV（`timestamp`、`value`），或一鍵載入內建的模擬監控資料
- 統計方法偵測異常，圖上標出異常點與「正常該有的值」
- 規則式部署關聯：事件開始前 15 分鐘內有部署，就標出那個版本與「部署後幾分鐘開始異常」（只代表時間吻合，不代表因果）
- 每個異常事件自動交給 AI agent 調查，前端即時顯示調查狀態
- agent 的報告包含：摘要、可能原因、證據（具體時間與數值）、建議處理、信心程度、參考的 runbook，以及它呼叫了哪些工具
- agent 可以搜尋 runbook 知識庫（RAG），用團隊的確認步驟與處理方式寫建議；`RAG_ENABLED=false` 可關掉來比較
- 同一個事件的報告存在 Redis，重新上傳同樣的資料不會重複呼叫 LLM
- 沒有 API key 時自動改用 mock LLM，照樣能跑完整個流程
- 新事件推播到 Discord：指標、時段、相關部署、建議的 runbook，點連結直接打開報告

## 設計原則：偵測交給統計，agent 只負責調查

| | 統計方法 | LLM agent |
| --- | --- | --- |
| 負責 | 判斷「是不是異常」 | 找出「為什麼異常」 |
| 原因 | 結果可重現、門檻說得清楚、速度快、不花錢 | 擅長把多個線索（指標、log、部署）串起來，寫成人看得懂的報告 |
| 不讓另一方做的理由 | 統計方法無法讀 log、理解部署說明 | LLM 判斷異常不穩定，也講不出依據 |

## 系統架構

```
瀏覽器 ──> 前端（Nginx） ──> API（FastAPI）──┬──> MongoDB（資料集、事件、報告）
                                  │           └──> Redis（報告快取）
                                  │
                                  └─ 背景調查（BackgroundTasks，回應送出後才執行）
                                       ├──> 新事件推播到 Discord（調查前先送）
                                       ├──> agent ──> Claude API（tool use）
                                       │      ├──> 工具：查指標、搜尋 log、查部署紀錄
                                       │      └──> 工具：搜尋 runbook（RAG，BM25 索引在 API 記憶體裡）
                                       └──> 報告寫回 MongoDB 與 Redis

K8s 上的即時監控：
traffic ──> demo-app（/metrics）<── Prometheus（每 15 秒）<── API 查錯誤率 <── CronJob（每 5 分鐘）
                 ▲                                              │
                 └──── 回滾（K8s Python client）◄── 前端按鈕 ◄───┘ 標出相關部署（讀 ReplicaSet）、推播 Discord

PR ──> GitHub Actions（ruff、pytest、覆蓋率、建 image、Trivy）──> 綠燈才能合併進 main
```

一次偵測與調查的流程：

1. 前端送出 `POST /api/detections`，Nginx 轉給 API
2. API 從 MongoDB 讀資料，用 STL + robust z-score 偵測異常（約 1 秒，同步完成）
3. 每個事件用規則標出相關部署，寫進 MongoDB（狀態 `queued`），API 立刻回應
4. 回應送出後，背景逐一調查新事件：先推播到 Discord，再查 Redis 有沒有同一事件的報告；沒有就啟動 agent
5. agent 呼叫 Claude，Claude 決定要查哪些工具；我們執行工具、把結果送回去，直到它呼叫 `submit_report`。通常先查指標、log、部署紀錄，再用錯誤 log 的內容搜尋 runbook
6. 報告寫回 MongoDB 與 Redis，前端輪詢 `GET /api/incidents` 看到狀態變成「完成」

為什麼要在背景跑：agent 呼叫 LLM 一次要幾秒到幾十秒，一次偵測可能有好幾個事件，不能讓 API 卡著等。

## 技術選擇

| 元件 | 技術 |
| --- | --- |
| 後端 API | FastAPI、Pydantic |
| 異常偵測 | statsmodels STL + robust z-score |
| AI agent | Anthropic Python SDK（tool use，自己寫迴圈），預設模型 `claude-haiku-5-5` |
| RAG 知識庫 | Markdown runbook（固定模板）+ rank-bm25 關鍵字檢索 |
| 背景任務 | FastAPI BackgroundTasks |
| 前端 | HTML、JavaScript、Chart.js、Nginx |
| 資料庫 | MongoDB |
| 報告快取 | Redis |
| 容器 | Docker、Docker Compose |
| 通知 | Discord webhook（標準庫 urllib） |
| 部署 | Kubernetes（kind） |
| CI | GitHub Actions、ruff、pytest、pytest-cov、Trivy |

## 專案結構

```
forcast/
├── api/
│   ├── app/
│   │   ├── main.py             # FastAPI 入口，註冊路由與 /health、/ready
│   │   ├── demo_app.py         # 被監控的示範服務（/metrics、FAULT_RATE 壞版本）
│   │   ├── investigation.py    # 背景調查：推播 → 查快取 → agent → 寫回報告
│   │   ├── config.py           # 從環境變數讀取設定
│   │   ├── db.py               # MongoDB 連線
│   │   ├── cache.py            # Redis 報告快取
│   │   ├── schemas.py          # API 輸入輸出格式（Pydantic）
│   │   ├── routers/
│   │   │   ├── datasets.py     # POST /datasets、範例資料
│   │   │   ├── detections.py   # POST /detections：偵測，並在背景調查新事件
│   │   │   └── incidents.py    # 查詢事件與報告、重新調查
│   │   ├── services/
│   │   │   ├── csv_loader.py   # CSV 讀取與格式檢查
│   │   │   ├── detector.py     # 異常偵測（STL + robust z-score）
│   │   │   ├── deployments.py  # 部署紀錄與規則式部署關聯
│   │   │   ├── notifier.py     # Discord 推播
│   │   │   ├── prometheus.py   # 從 Prometheus 查即時指標（PromQL）
│   │   │   ├── k8s.py          # 讀 K8s 部署紀錄、回滾
│   │   │   └── evaluation.py   # 對照已知異常算 recall、precision、誤報
│   │   ├── agent/
│   │   │   ├── runner.py       # agent 主迴圈：呼叫 LLM、執行工具
│   │   │   ├── tools.py        # 查指標、搜尋 log、查部署紀錄、搜尋 runbook
│   │   │   ├── prompts.py      # 系統提示詞
│   │   │   └── mock_llm.py     # 假的 LLM（測試與沒有 API key 時使用）
│   │   └── rag/
│   │       └── retriever.py    # runbook 載入、切段、BM25 檢索
│   ├── tests/                  # pytest：偵測器、評估、CSV、agent、檢索、推播、API 整合測試
│   ├── requirements.txt
│   ├── requirements-dev.txt
│   └── Dockerfile
├── frontend/
│   ├── index.html
│   ├── app.js                  # 選資料、偵測、畫圖、輪詢報告
│   ├── default.conf.template   # Nginx 設定範本（靜態檔 + 把 /api 轉給後端）
│   └── Dockerfile
├── data/
│   ├── knowledge/runbooks/     # RAG 知識庫：_TEMPLATE.md + 8 份 runbook
│   ├── simulated/              # 模擬監控資料：4 個指標、app.log、deployments.json、labels.json
│   └── nab/                    # NAB 資料集（不進 Git，用腳本下載）
├── docs/
│   └── evaluation.md           # 偵測評估結果（由 scripts/evaluate.py 產生）
├── scripts/
│   ├── generate_simulated_data.py
│   ├── download_nab.py
│   └── evaluate.py             # 在 NAB 與模擬資料上評估偵測器
├── k8s/                        # kind 部署設定（見「部署到 Kubernetes」）
├── .github/workflows/ci.yml    # CI：ruff、pytest、覆蓋率、建 image、Trivy
├── ruff.toml                   # lint 與排版規則
├── docker-compose.yml
├── .env.example
└── README.md
```

## 快速開始（Docker Compose）

需要先安裝 Docker。

```bash
git clone https://github.com/yyyrui/forcast.git
cd forcast
cp .env.example .env
docker compose up --build
```

- 前端：http://localhost:8080
- API 文件（Swagger）：http://localhost:8000/docs

在前端選 `latency_p95_ms` → 載入範例 → 開始偵測，幾秒後事件狀態變成「完成」，點「查看報告」。

刪掉所有容器再重新啟動（`docker compose down` → `docker compose up`），資料仍會保留，因為 MongoDB 的資料放在具名 volume。要連資料一起清掉用 `docker compose down -v`。

### 使用真正的 LLM

預設沒有 API key，會使用 mock LLM：它照固定規則產生報告（標示「模擬模式」），但一樣經過完整的 agent 迴圈與工具。要讓 Claude 真正調查：

```bash
# .env
ANTHROPIC_API_KEY=sk-ant-...
LLM_MODEL=claude-haiku-5-5     # 開發用便宜的小模型；要更好的推理可改 claude-sonnet-5-5
```

然後 `docker compose up -d` 重新啟動。每份報告都會記錄 token 用量，方便估算費用。

### Discord 推播

1. 自己建一個 Discord 伺服器與頻道（例如 `#aiops-alerts`）
2. 頻道設定 → 整合 → Webhook → 新 Webhook → 複製網址
3. 貼到 `.env` 的 `DISCORD_WEBHOOK_URL=`，然後 `docker compose up -d`

webhook 網址等同密碼（拿到的人都能往頻道發訊息），只放 `.env`，不進 Git。每個事件只推播一次，按「重新調查」不會重送；推播失敗只記在事件上，不影響調查。

## 模擬資料

`data/simulated/` 是 14 天、每 5 分鐘一筆的監控資料（由 `scripts/generate_simulated_data.py` 用固定亂數種子產生），裡面埋了三個不同原因的事件，指標、log、部署紀錄的時間互相對得上：

| 時間（UTC） | 現象 | 真正原因 |
| --- | --- | --- |
| 10-05 12:00 | 流量暴增、CPU 跟著升高 | 行銷推播，不是故障 |
| 10-06 06:05 | 延遲與錯誤率飆升 | 06:00 部署 api v2.3.0，連線池 50 → 10 |
| 10-07 03:10 | 只有 CPU 飆高，流量正常 | 凌晨報表匯出，資料量是平常的 30 倍 |

部署紀錄裡也有兩筆「部署後沒有出事」的正常部署：agent 不能看到部署就認定是原因。

## 知識庫（RAG）

agent 調查時可以呼叫 `search_runbooks`，搜尋 `data/knowledge/runbooks/` 的 8 份維運手冊（固定模板：症狀、常見原因、確認步驟、處理方式），用 BM25 回傳最相關的 3 段。runbook 只提供處理建議，不當作證據；報告的 `references` 只會列出這次實際查到的 runbook。`tests/test_retriever.py` 用 12 個查詢確認正確的 runbook 都排在前 3 名。新增 runbook：複製 `_TEMPLATE.md`，檔名就是 id。

## 偵測方法與評估

1. 資料整理成等間隔，缺漏內插補上
2. STL 把序列拆成趨勢 + 季節性（每日週期）+ 殘差，趨勢 + 季節性 = 正常值
3. 殘差用中位數與 MAD 標準化（robust z-score），不會被異常值本身拉偏
4. 第二輪：挖掉第一輪的異常點再估一次正常值，避免尖峰滲進季節性
5. |分數| > 4 的點為異常，相鄰的異常點合併成事件，至少 2 個點才成立

STL 的參數（seasonal=31 + jump、至少 2 點）是調參時比較選定的：預設參數在模擬資料上有 34 個誤報、每條序列 11.5 秒，調整後 0 個誤報、約 1 秒。

### 評估結果

`python scripts/evaluate.py` 在兩個有標註的資料集上評估，完整表格（門檻 3～6、三種方法）在 [docs/evaluation.md](docs/evaluation.md)：

- **NAB**（Numenta Anomaly Benchmark）：5 條 AWS 指標，8 個人工標註的異常，共 70 天
- **模擬資料**：4 條指標，6 個埋入的事件，共 56 天

| 資料集（門檻 4） | recall | precision | 誤報（每條指標每天） |
| --- | --- | --- | --- |
| NAB | 8/8（100%） | 28% | 0.66 |
| 模擬資料 | 6/6（100%） | 100% | 0 |

- **門檻為什麼是 4**：這是兩個資料集都還能 100% 抓到的最高門檻。提高到 5，NAB 的誤報降到每天 0.2 次，但兩個資料集各漏 1 個異常。
- **NAB 的誤報偏多**：照常態假設，|z| > 4 只有約 0.006% 的點會超過，NAB 實際有 4% 的正常點被標成異常。AWS 指標的殘差是厚尾分布，固定的 z 門檻換了資料就不準；用資料本身校準門檻（conformal）是之後的改進方向。
- **STL 不是在每種資料都比較好**：模擬資料有明顯的每日週期，STL 6/6 全抓到，滾動中位數漏 1 個；NAB 的 AWS 指標週期性弱，滾動中位數的誤報反而較少（每天 0.26 次），但也漏 1 個。
- **兩輪偵測**：NAB 的誤報從 52 個降到 46 個，模擬資料的正常點誤標率從 0.22% 降到 0.09%。

評分是簡化版：已知異常的時間窗和偵測事件有重疊就算抓到，不是 NAB 官方計分。NAB 資料是 AGPL 授權，不放進 Git，需要時執行 `python scripts/download_nab.py`。

## API

| 方法 | 路徑 | 說明 |
| --- | --- | --- |
| GET | `/health` | liveness：行程活著就回 200 |
| GET | `/ready` | readiness：連得到 MongoDB 才回 200，否則 503 |
| GET | `/samples` | 內建範例指標清單 |
| POST | `/datasets` | 上傳 CSV，回傳 `dataset_id` |
| POST | `/datasets/samples/{name}` | 載入內建範例 |
| POST | `/detections` | 偵測上傳的資料，新事件在背景調查 |
| POST | `/detections/prometheus` | 從 Prometheus 查 demo-app 最近 3 小時的錯誤率或延遲再偵測（K8s 才有） |
| GET | `/incidents` | 列出事件與規則找到的相關部署（可用 `dataset_id` 篩選） |
| GET | `/incidents/{id}` | 單一事件與完整報告 |
| POST | `/incidents/{id}/investigate` | 重新調查（略過報告快取） |
| POST | `/incidents/{id}/rollback` | 把事件相關的部署回滾到前一版（K8s 才有） |

## 部署到 Kubernetes（kind）

kind 用 Docker 容器當 K8s 的節點，在筆電上就能跑一個真的 K8s 叢集。需要先安裝 Docker、[kind](https://kind.sigs.k8s.io/)、kubectl。

```bash
# 1. 建叢集（只要一次）：主機的 30080 會接到叢集裡的前端
kind create cluster --name aiops --config k8s/kind/cluster.yaml

# 2. 建 image，載入叢集（kind 的節點看不到本機的 image，要手動載入）
docker compose build
kind load docker-image aiops-api:local aiops-frontend:local --name aiops

# 3. namespace 與 Secret：Secret 直接從 .env 建立，密碼、API key、webhook 網址都不寫進 YAML
kubectl apply -f k8s/namespace.yaml
kubectl create secret generic aiops-secrets -n aiops --from-env-file=.env

# 4. 部署，等全部 Running
kubectl apply -f k8s/
kubectl -n aiops get pods
```

打開 http://localhost:30080 。改了程式碼之後：重做第 2 步，再 `kubectl -n aiops rollout restart deployment/api`。整個刪掉：`kind delete cluster --name aiops`。

| 檔案 | 內容 |
| --- | --- |
| `k8s/kind/cluster.yaml` | kind 叢集設定：把主機的 30080 接到節點 |
| `k8s/namespace.yaml` | 專案的 namespace `aiops` |
| `k8s/configmap.yaml` | 不是秘密的設定（資料庫名稱、模型、Redis 與 Prometheus 位址、要監控的 Deployment） |
| `k8s/api.yaml` | API：readiness / liveness probe、從 Secret 讀密碼 |
| `k8s/frontend.yaml` | 前端：NodePort 30080 對外 |
| `k8s/mongo.yaml` | MongoDB：PVC 存資料，Pod 重建資料不會掉 |
| `k8s/redis.yaml` | Redis：報告快取，資料可以丟，不掛 PVC |
| `k8s/demo-app.yaml` | 被監控的示範服務（和 API 同一個 image，換啟動指令） |
| `k8s/traffic.yaml` | 模擬使用者，每秒約 5 個請求打 demo-app |
| `k8s/prometheus.yaml` | Prometheus：每 15 秒抓 demo-app 的 `/metrics` |
| `k8s/cronjob.yaml` | 每 5 分鐘叫 API 偵測即時指標 |
| `k8s/rbac.yaml` | API 的 ServiceAccount：只能讀 ReplicaSet、讀和修改 demo-app |

**readiness 與 liveness 的差別**（實際測過）：

| | 打哪裡 | 失敗時 K8s 會 | 把 MongoDB 停掉時 |
| --- | --- | --- | --- |
| readiness | `/ready`（會 ping MongoDB） | 暫時不把流量送給這個 Pod | api 變成 `0/1`，前端回 502 |
| liveness | `/health`（只看行程活著） | 重啟 Pod | 仍然正常，`RESTARTS` 維持 0 |

MongoDB 恢復後 api 自動回到 `1/1`，不用人處理。如果 liveness 也檢查資料庫，MongoDB 一斷線 API 就會被一直重啟，重啟也修不好資料庫，只會讓情況更亂。

### 示範情境：壞版本 → 偵測 → 通知 → 回滾

```bash
# 1. 部署壞版本：30% 的請求回 500（set env 改到 Pod 範本，K8s 視為新的一版）
kubectl -n aiops annotate deployment/demo-app kubernetes.io/change-cause="v1.1 新的訂單查詢" --overwrite
kubectl -n aiops set env deployment/demo-app APP_VERSION=v1.1 FAULT_RATE=0.3

# 2. 等 2～3 分鐘，手動觸發偵測（或等 CronJob 每 5 分鐘自動跑）
kubectl -n aiops create job --from=cronjob/detect detect-now
```

3. Discord 收到通知；或在前端按「偵測即時指標」，事件列表會出現 `demo_app_error_rate`，相關部署是 `demo-app v1.1 revision N`
4. 打開報告，按「回滾 demo-app 到上一版」→ 確認
5. 1 分鐘內錯誤率降回 0（前端再按一次「偵測即時指標」看圖）

實測紀錄：

| 時間（UTC） | 發生什麼事 |
| --- | --- |
| 13:41:41 | 部署壞版本 v1.1 |
| 13:42:02 | 錯誤率開始升高，就是事件的開始時間 |
| 偵測後 | 標出「demo-app v1.1 revision 3，部署後 0.4 分鐘」，Discord 通知第一個建議的 runbook 是「部署後服務異常與回滾流程」 |
| 13:47:31 | 按回滾，revision 3 → 2 |
| 13:48 | 錯誤率 30% → 0%；CronJob 再偵測沒有產生新事件、沒有重複通知 |

## CI 流程

[`.github/workflows/ci.yml`](.github/workflows/ci.yml)，每個 PR 與合併進 main 時自動執行：

1. **ruff**：程式碼風格與常見錯誤（沒用到的 import、可變的預設參數等），規則在 `ruff.toml`
2. **pytest + 覆蓋率**：LLM 一律用 mock，MongoDB 與 Redis 用記憶體裡的假版本（mongomock、fakeredis），不需要啟動任何服務；覆蓋率低於 80% 即失敗（目前 93%）
3. **建 image**：api 與 frontend，tag 用 commit SHA
4. **Trivy**：掃描 image 裡的已知漏洞，有「已經有修補版本」的 CRITICAL 即失敗

第三方 action 都固定在 commit SHA，不用 `@v7` 這種 tag：tag 可以被改指到別的程式碼，SHA 不行。

## 在本機跑測試

```bash
cd api
pip install -r requirements-dev.txt
ruff check .. && ruff format --check ..   # 和 CI 一樣的 lint
pytest --cov=app                          # 測試與覆蓋率
```

## 設計決策

- **為什麼偵測不交給 LLM**：見上面「設計原則」。統計方法結果可重現、可以用已知異常評估；LLM 每次回答可能不同，也說不出門檻在哪。
- **為什麼部署關聯用規則，不交給 agent**：「事件前 15 分鐘內有部署」結果可重現、說得出依據，也不花 LLM 費用。限制是它只代表時間吻合，不代表因果：部署剛好和流量活動同時發生，規則一樣會標上，所以前端寫明「只代表時間吻合」，判斷因果交給人或 agent 報告。
- **agent 的折衷：只有部署紀錄讀 K8s**：`list_deployments` 和規則式部署關聯用同一個來源（`get_deployments()`），在 K8s 裡讀 demo-app 的 ReplicaSet 歷史，docker compose 時讀模擬資料；兩邊看到的部署一定一致。指標與 log 工具還是只有模擬資料，所以即時事件的第一則訊息會告訴 LLM「get_metrics、search_logs 查不到這個時段，list_deployments 是真的」，免得它把「查不到」當成證據。實測時踩到一個坑：回滾後 K8s 沿用舊的 ReplicaSet、把它的 revision 改成最新，但建立時間不變，依 revision 排序時回滾那筆排在最後，agent 誤把 v1.0 當成最近的部署；改成依時間排序，和規則式關聯的判斷一致。
- **為什麼 agent 自己寫迴圈，不用 LangChain**：只有 3 個工具，官方 SDK 的 tool use 就夠用。迴圈約 60 行，每一步都看得到，出問題時好查。
- **為什麼 RAG 用 BM25，不用向量資料庫**：runbook 只有十幾份，查詢多半是錯誤訊息這種精確字詞，關鍵字檢索就夠準，也不需要另外的服務或 embedding API key；知識庫打包進 image，改 runbook 和改程式碼一樣要過 CI。
- **為什麼用 BackgroundTasks，不用 worker + Redis 佇列**：原本的版本有獨立的 worker 從 Redis 佇列取任務，後來簡化掉了。這個作品一次只有一個使用者、幾個事件，BackgroundTasks 就夠用，少一個服務、少一套佇列程式。代價是 API 重新啟動時，做到一半的調查會中斷，所以 API 啟動時會把停在「等待中／調查中」的事件標成失敗，使用者按「重新調查」即可。事件量變大、或要開多個 API 副本時，再拆回 worker + 佇列。
- **為什麼還留著 Redis**：報告快取。同一個事件（同指標、同時段、同一版知識庫）調查過就直接用，不重複花 LLM 費用；設了 7 天 TTL 會自己過期。Redis 掛掉時只是沒有快取，調查照常進行。
- **為什麼要有 mock LLM**：CI 每次跑都呼叫真的 API 會花錢，結果也不固定；沒有 API key 的人也能照 README 跑起來看到完整流程。mock 走同樣的迴圈與工具，測試才有意義。
- **為什麼工具回傳要壓縮**：工具結果會整段送進 LLM，每個 token 都要錢。log 依樣式分組計數（100 筆同樣的錯誤只佔一行），指標降採樣成 36 段並附上前一天同時段當基準。
- **為什麼每次偵測最多 10 個事件、每次調查最多 8 回合**：每個事件、每個回合都是 LLM 費用，要有上限。
- **為什麼用 kind 而不是雲端 K8s**：免費、可在筆電上重現，任何人都能照 README 跑起來。
- **為什麼砍成最小版**：見上面「範圍」。功能越多，每個都講不透；寧可少做，每一個都說得出取捨。
- **為什麼另外做一個 demo-app 給系統監控，不直接監控 API 自己**：監控系統不能和被監控的服務綁在一起。如果讓 API 自己變成壞版本，偵測、通知、回滾按鈕也會跟著壞，示範不了，真實環境也是同樣的道理。
- **為什麼即時資料改用「過去 10 分鐘」當基準**：Prometheus 只有幾小時、沒有每日週期，不能用 STL。壞版本之後錯誤率會一直維持在高點，如果正常值用前後各取一段的中位數，高點佔一半以上，中位數被拉高，就偵測不到了。所以正常值與波動幅度都只看過去 10 分鐘。錯誤率平常是 0、波動也是 0，另外設一個「最小有意義的變化」（1 個百分點）當分母的下限。
- **為什麼回滾要人確認、而且只退「事件相關的那一版」**：部署關聯只代表時間吻合，不代表因果，要不要回滾由人判斷。回滾前檢查目前跑的還是不是那一版，如果已經有人回滾過或部署了新版本，就拒絕執行，避免連按兩次退到錯的版本。
- **為什麼 API 的權限這麼小**：ServiceAccount 只能讀 ReplicaSet、讀和修改 demo-app 這一個 Deployment（`kubectl auth can-i` 驗證過），就算 API 被攻破，能做的也只有回滾 demo-app。
- **為什麼推播在調查之前送**：值班的人越早知道越好，不用等 LLM 跑完；報告完成後點通知裡的連結就能看。用 MongoDB 的原子更新搶 `notified_at`，同一個事件只會送一次。
- **為什麼 CI 的 Trivy 只擋「已有修補」的 CRITICAL**：還沒有修補版本的漏洞，升級也解決不了，擋下來只會讓所有 PR 卡住；有修補的就要升級 base image。

## 踩坑紀錄

| 問題 | 原因 | 解法 |
| --- | --- | --- |
| 前端顯示的時間比實際早 8 小時 | MongoDB 讀回的 datetime 預設不帶時區，前端把它當成本地時間 | `MongoClient(..., tz_aware=True)`，API 回傳的時間會帶時區 |
| Windows 上 commit 的檔案變成 CRLF 換行 | Git for Windows 預設 `core.autocrlf=true`，進到 Linux 容器的設定檔或腳本可能出錯 | 加 `.gitattributes`（`* text=auto eol=lf`）統一用 LF |
| 3 天的資料偵測出整天都是異常 | 5 分鐘資料的每日週期是 288 點，3 天時每個時段只有 3 個點估季節性，STL 過度擬合，殘差幾乎都是 0，MAD 極小，一點偏差就被放大 | 模擬資料延長到 14 天；少於 4 個週期就不用 STL，改用滾動中位數 |
| API 容器重建後，前端回 502 Bad Gateway | Nginx 的 `proxy_pass` 寫死主機名稱時只在啟動時查一次 IP，API 換 IP 後還打舊的 | 改用 `resolver` + 變數動態解析；DNS 伺服器由官方 image 從 `resolv.conf` 讀出，Docker 與 K8s 都適用 |
| 覆蓋率只有 68%，API 路由完全沒測到 | 路由要連 MongoDB 與 Redis，原本的測試只測得到純函式 | 用 FastAPI 的 `dependency_overrides` 換成 mongomock 與 fakeredis，路由程式本身不用改，覆蓋率到 90% |
| Prometheus 查錯誤率回傳空的 | 還沒有任何 500 時，`status="5xx"` 這條時間序列不存在，空集合除以任何數還是空集合 | 分子加上 `or vector(0)` |
| 新版 kubernetes 套件的 `V1Deployment` 建不起來 | 37 版改用 pydantic 驗證，`spec` 是必填 | 測試的假物件只需要 metadata，改用 `SimpleNamespace` |
| Trivy 掃出 frontend 有 3 個 CRITICAL 漏洞 | `nginx:1.27-alpine` 的 OpenSSL、brotli 是舊版 | 換成 `nginx:1.30-alpine` |

## 未來工作

見上面「範圍」的「刻意不做」。另外：

- prompt caching 降低多回合調查的輸入 token 費用
- agent 的 get_metrics 改查 Prometheus、search_logs 接 Loki，即時事件的報告才有指標與 log 可以佐證

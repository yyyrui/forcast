# 需求預測服務平台（Demand Forecast Platform）

上傳銷售資料 CSV，取得未來 N 天的預測值與 80% 預測區間。後端以 FastAPI 撰寫，用 Docker 容器化，透過 GitHub Actions 自動測試與掃描，最後部署到 Kubernetes。

> TODO：應用確定後，用一兩句話改寫上面的描述（這個服務幫誰解決什麼問題）。

---

## 功能

- 上傳 CSV（兩欄：`date`、`value`），系統檢查格式後存入資料庫
- 指定預測天數，取得預測值與 80% 預測區間
- 前端以折線圖顯示歷史資料、預測線與區間陰影
- 查詢過去的預測紀錄
- 相同的資料與天數會直接回傳 Redis 快取，不重新計算

## 系統架構

```
瀏覽器 ──> 前端（Nginx） ──> API（FastAPI）──┬──> Redis（快取）
                                            └──> MongoDB（資料集與預測紀錄）

GitHub repo ──> GitHub Actions ──> GHCR ──> Kubernetes（kind）
              （lint、測試、掃描）  （image）   （ArgoCD 自動同步，選做）
```

一次預測請求的流程：

1. 前端把請求送到 `/api/forecast`，Nginx 轉給 API
2. API 用「資料集 ID + 天數」查 Redis，有快取就直接回傳
3. 沒有快取時，從 MongoDB 讀資料、用模型計算，結果寫回 MongoDB 與 Redis

## 技術選擇

| 元件 | 技術 |
| --- | --- |
| 後端 API | FastAPI、Pydantic |
| 模型 | statsmodels（ETS） |
| 前端 | HTML、JavaScript、Chart.js、Nginx |
| 資料庫 | MongoDB |
| 快取 | Redis |
| 容器 | Docker、Docker Compose |
| 部署 | Kubernetes（kind）、ArgoCD（選做） |
| CI/CD | GitHub Actions、pytest、ruff、Trivy、GHCR |

## 專案結構

```
demand-forecast-platform/
├── api/                        # 後端服務
│   ├── app/
│   │   ├── __init__.py
│   │   ├── main.py             # FastAPI 入口，註冊路由與 /health
│   │   ├── config.py           # 從環境變數讀取設定
│   │   ├── db.py               # MongoDB 連線
│   │   ├── cache.py            # Redis 連線與快取讀寫
│   │   ├── schemas.py          # API 輸入輸出格式（Pydantic）
│   │   ├── routers/
│   │   │   ├── __init__.py
│   │   │   ├── datasets.py     # POST /datasets
│   │   │   └── forecasts.py    # POST /forecast、GET /forecasts
│   │   └── services/
│   │       ├── __init__.py
│   │       ├── csv_loader.py   # CSV 讀取與格式檢查
│   │       └── model.py        # 預測模型（換應用時主要改這裡）
│   ├── tests/
│   │   ├── conftest.py         # 測試共用設定
│   │   ├── test_model.py       # 模型輸出檢查
│   │   └── test_api.py         # API 端點測試
│   ├── requirements.txt
│   ├── requirements-dev.txt    # pytest、ruff 等開發工具
│   └── Dockerfile
├── frontend/
│   ├── index.html
│   ├── app.js                  # 上傳、呼叫 API、畫圖
│   ├── nginx.conf              # 靜態檔案 + 把 /api 轉給後端
│   └── Dockerfile
├── k8s/
│   ├── namespace.yaml
│   ├── configmap.yaml          # 連線位址等設定
│   ├── secret.example.yaml     # 密碼範本（真正的 secret 不進 Git）
│   ├── api.yaml                # Deployment + Service
│   ├── frontend.yaml
│   ├── mongo.yaml              # Deployment + Service + PVC
│   ├── redis.yaml
│   └── argocd-app.yaml         # 選做
├── .github/
│   └── workflows/
│       └── ci.yml              # lint → 測試 → 建 image → 掃描 → 推送
├── data/
│   └── sample_sales.csv        # 範例資料
├── docs/
│   └── architecture.png
├── docker-compose.yml
├── .env.example
├── .gitignore
├── ruff.toml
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

刪掉所有容器再重新啟動（`docker compose down` → `docker compose up`），之前上傳的資料集與預測紀錄仍會保留，因為 MongoDB 的資料放在具名 volume `mongo-data`。要連資料一起清掉用 `docker compose down -v`。

- 前端：http://localhost:8080
- API 文件（Swagger）：http://localhost:8000/docs

上傳 `data/sample_sales.csv` 即可試用。

## 部署到 Kubernetes（kind）

需要先安裝 kind 與 kubectl。

```bash
kind create cluster --name forecast
kubectl apply -f k8s/namespace.yaml
kubectl apply -f k8s/
kubectl -n forecast get pods
kubectl -n forecast port-forward svc/frontend 8080:80
```

打開 http://localhost:8080。

image 從 GHCR 拉取。若 GHCR 上的 package 設為私有，需要另外建立 imagePullSecret，或把 package 改成公開。

## API

| 方法 | 路徑 | 說明 |
| --- | --- | --- |
| GET | `/health` | 健康檢查，K8s probe 使用 |
| POST | `/datasets` | 上傳 CSV，回傳 `dataset_id` |
| POST | `/forecast` | 輸入 `dataset_id` 與 `horizon`，回傳預測值與區間 |
| GET | `/forecasts` | 列出過去的預測紀錄 |

## CI/CD 流程

每次開 PR 或推送到 `main`：

1. **lint**：ruff 檢查程式碼風格
2. **測試**：pytest，啟動 MongoDB 與 Redis 作為測試服務，覆蓋率低於 70% 即失敗
3. **建置與掃描**：建 Docker image，Trivy 掃描，有 CRITICAL 弱點即失敗
4. **推送**（僅限 `main`）：image 推到 GHCR，tag 為 commit SHA

`main` 設有 branch protection，必須透過 PR 合併且 CI 通過。

## 在本機跑測試

```bash
cd api
pip install -r requirements-dev.txt
pytest --cov=app
ruff check .
```

## 設計決策

> TODO：以下是起頭，請改成你自己的理由與實際觀察。

- **為什麼用 Redis 快取**：同一份資料、同樣天數的預測結果不會變，重複計算是浪費。
- **為什麼用 kind 而不是雲端 K8s**：免費、可在筆電上重現，任何人都能照 README 跑起來。
- **為什麼這次不做 Istio**：設定與資源需求都高，一個月的時程內優先把 CI/CD 與 K8s 做完整。
- **為什麼把模型放在 `services/model.py`**：模型與 API 分開，換應用時只需要改這個檔案和對應的路由。

## 踩坑紀錄

> TODO：每次卡關超過 30 分鐘就記一筆。

| 問題 | 原因 | 解法 |
| --- | --- | --- |
| 前端顯示的預測時間比實際早 8 小時 | MongoDB 讀回的 datetime 預設不帶時區，前端把它當成本地時間 | `MongoClient(..., tz_aware=True)`，API 回傳的時間會帶 `Z`（UTC），瀏覽器再換成台灣時間 |
| Windows 上 commit 的檔案變成 CRLF 換行 | Git for Windows 預設 `core.autocrlf=true`，進到 Linux 容器的設定檔或腳本可能出錯 | 加 `.gitattributes`（`* text=auto eol=lf`）統一用 LF |
| | | |

## 未來工作

- 用 Istio 做金絲雀發布，新版模型先接 10% 流量
- 改用 Helm 管理 K8s 設定
- 部署到公有雲（GKE 或 EKS）
- 加入 Prometheus 與 Grafana 監控

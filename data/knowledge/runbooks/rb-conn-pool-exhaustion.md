---
title: 下游服務連線池耗盡（Timeout acquiring connection from pool）
services: api
metrics: latency_p95_ms, error_rate
keywords: connection pool, pool_size, timeout acquiring connection, upstream timeout, 503, payment-service, 連線池, 逾時
---

## 症狀

- latency_p95_ms 突然升高好幾倍，error_rate 同時升高
- request_rate 通常沒有明顯變化：不是流量變大，而是每個請求都在排隊等連線
- ERROR log 大量出現 `Timeout acquiring connection from pool (pool_size=N, waiting=N)`，以及呼叫端的 `503 ... upstream timeout`
- log 裡的 waiting（等待中的請求數）遠大於 pool_size

## 常見原因

- 部署調整了連線池設定（pool_size 調小），或換了 HTTP / 資料庫 client 套件，預設值不同
- 下游服務（payment-service、資料庫等）變慢，每條連線被佔用更久，連線池很快用完
- 程式沒有歸還連線（connection leak），通常是例外處理的路徑漏了 close
- 流量暴增超過連線池容量（這時 request_rate 也會明顯升高）

## 確認步驟

1. 比對事件開始時間與部署紀錄：事件前 30 分鐘內是否有部署，變更說明是否提到 connection pool、client、timeout
2. 看 log 裡的 pool_size 數值是否和平常不同
3. 看 request_rate：流量正常時，原因多半在設定或下游；流量也暴增時，改看「流量暴增」runbook
4. 確認下游服務本身的延遲與錯誤率是否也升高

## 處理方式

- 由部署造成：先回滾到前一版恢復服務，再檢查新版的連線池設定（流程見「部署後異常」runbook）
- 連線池太小：調大 pool_size，並設定合理的 acquire timeout，讓請求快速失敗而不是一直排隊
- 下游變慢：聯絡下游服務負責人；必要時加上 circuit breaker，避免拖垮整個 api
- 事後在監控加上連線池使用率（使用中連線數 / pool_size）的告警

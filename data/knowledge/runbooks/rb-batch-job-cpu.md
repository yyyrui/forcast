---
title: 排程批次作業吃滿 CPU（報表匯出、對帳）
services: worker
metrics: cpu_utilization
keywords: scheduled job, cron, report-export, batch, GC pause, CPU throttling, 排程, 批次作業
---

## 症狀

- cpu_utilization 突然飆高、接近 100%，但 request_rate 正常
- 常發生在凌晨等固定時段（cron 排程）
- WARN log 出現 `GC pause ...ms during <job>`、`CPU throttling detected on node pool`
- latency_p95_ms 可能小幅上升，因為批次作業和 api 在同一批節點上搶 CPU

## 常見原因

- 批次作業這次處理的資料量比平常大很多（例如開啟全量匯出、月底對帳）
- 新版作業沒有分批處理，一次把所有資料讀進記憶體，GC 頻繁
- 多個排程剛好在同一時間啟動

## 確認步驟

1. 搜尋事件時段的 log，找排程作業的 started / finished 紀錄，記下作業名稱與耗時
2. 比較這次和前幾天同一個作業處理的筆數與耗時：差了好幾倍就是主因
3. 確認流量沒有同時升高（流量也升高時，改看「流量暴增」runbook）
4. 查部署紀錄：作業最近是否改版或改設定

## 處理方式

- 短期：作業跑完 CPU 會自己恢復；若影響線上服務，可以暫停作業，改到離峰時段重跑
- 作業改成分批處理（每批固定筆數），並限制同時執行的數量
- 把批次作業和 api 分到不同的節點群組，或設定 CPU limit，避免互相影響
- 大量資料的匯出改成增量匯出，不要每次全量

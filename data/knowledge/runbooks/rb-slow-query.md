---
title: 資料庫慢查詢（Slow query）
services: api
metrics: latency_p95_ms
keywords: slow query, database, index, full table scan, 慢查詢, 資料庫, 索引
---

## 症狀

- WARN log 出現 `Slow query on <table>: Nms`
- 偶發的慢查詢是常態；同一張表的慢查詢在短時間內大量增加，才需要處理
- latency_p95_ms 緩慢上升，而不是突然跳升

## 常見原因

- 新功能的查詢沒有建立索引，造成全表掃描
- 資料量長期成長，原本的索引不夠用
- 批次作業或報表在同一時間大量讀取資料庫

## 確認步驟

1. 比較事件期間與前一天同時段的慢查詢次數：沒有明顯增加，就不是主因
2. 找出最常出現的資料表與查詢
3. 確認最近是否有部署新增了查詢條件或篩選功能

## 處理方式

- 為常用的查詢條件建立索引
- 把重的查詢移到唯讀副本
- 設定查詢 timeout，避免單一慢查詢一直佔著連線

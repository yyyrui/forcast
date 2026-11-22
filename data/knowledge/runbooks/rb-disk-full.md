---
title: 磁碟空間不足（No space left on device）
services: api, worker, mongo
metrics: error_rate
keywords: disk full, no space left on device, ENOSPC, log rotation, volume, evicted, 磁碟空間
---

## 症狀

- log 出現 `No space left on device`、`ENOSPC`
- 寫入檔案或資料庫失敗，error_rate 升高；Pod 可能被驅逐（Evicted）

## 常見原因

- log 沒有輪替（log rotation），檔案越寫越大
- 資料庫 volume 的容量規劃不足
- 暫存檔、core dump 沒有清理

## 確認步驟

1. 用 `df -h` 看哪個掛載點滿了
2. 用 `du -sh` 找出最大的資料夾
3. 看磁碟用量的成長曲線：是緩慢累積，還是突然暴增

## 處理方式

- 先清理可以刪除的 log 與暫存檔，恢復服務
- 設定 log rotation 與保留天數
- 擴充 volume，並加上磁碟用量超過 80% 的告警

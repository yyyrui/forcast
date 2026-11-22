---
title: Redis 記憶體不足（OOM command not allowed）
services: api, worker
metrics: latency_p95_ms, error_rate
keywords: redis, OOM, maxmemory, eviction, cache, queue, 記憶體不足, 快取
---

## 症狀

- log 出現 `OOM command not allowed when used memory > 'maxmemory'`
- 寫入快取或佇列失敗，error_rate 升高；讀取通常仍正常
- 快取命中率下降，資料庫負載跟著升高

## 常見原因

- 快取的 key 沒有設定過期時間，記憶體只增不減
- 佇列沒有 worker 在消化，任務一直堆積
- maxmemory 設定太小，或 eviction policy 設成 noeviction

## 確認步驟

1. 用 `redis-cli info memory` 看 used_memory 和 maxmemory
2. 用 `redis-cli --bigkeys` 找出佔最多空間的 key
3. 檢查佇列長度（LLEN）與 worker 是否還活著

## 處理方式

- 為快取的 key 加上 TTL，eviction policy 改成 allkeys-lru
- 佇列堆積時先擴充 worker，再查 worker 為什麼停止消化
- 調高 maxmemory 只是暫時解法，要找出持續成長的 key

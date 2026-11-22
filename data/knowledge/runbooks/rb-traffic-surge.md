---
title: 流量暴增（行銷活動、推播通知、爬蟲）
services: api, autoscaler, notifier
metrics: request_rate, cpu_utilization
keywords: traffic spike, campaign, push notification, autoscaler, scaling replicas, cpu target exceeded, 流量, 推播, 行銷活動
---

## 症狀

- request_rate 在短時間內升高到平常的 1.5 倍以上
- cpu_utilization 跟著流量一起升高，兩條曲線的形狀相似
- latency_p95_ms 與 error_rate 通常只小幅上升，甚至沒有變化
- autoscaler 出現 `Scaling api from N to M replicas (cpu target exceeded)`

## 常見原因

- 行銷活動或推播通知（notifier 發送 push campaign），把大量使用者同時帶回網站
- 媒體報導、社群擴散等外部事件
- 爬蟲或異常客戶端：流量集中在少數 IP 或單一端點

## 確認步驟

1. 看 CPU 和流量是否同步升高：CPU 升高的比例和流量差不多，表示 CPU 只是跟著流量走
2. 搜尋事件前後的 log：notifier 是否發送 campaign，請求是否帶有 campaign 參數
3. 確認 autoscaler 有沒有自動擴容，以及擴容後延遲是否回到正常
4. 看錯誤率：錯誤率沒有明顯升高時，通常不是故障

## 處理方式

- 錯誤率與延遲正常時：不需要處置，事件報告標註為「預期內的流量」，並請行銷團隊下次活動前先通知值班
- 延遲升高時：手動調高 autoscaler 的最小副本數，或預先擴容
- 疑似爬蟲：在 API gateway 依 IP 限流
- 和行銷團隊建立活動日曆，大型推播前先預熱擴容

---
title: TLS 憑證過期（certificate has expired）
services: api, frontend, payment-service
metrics: error_rate
keywords: TLS, SSL, certificate expired, x509, handshake failed, cert-manager, 憑證過期
---

## 症狀

- log 出現 `x509: certificate has expired`、`SSL handshake failed`
- 錯誤率在某個時間點突然升高，而且不會自己恢復
- 只有呼叫特定網域的請求失敗

## 常見原因

- 憑證自動更新（cert-manager、Let's Encrypt）失敗，沒有人發現
- 呼叫的外部服務憑證過期

## 確認步驟

1. 用 `openssl s_client -connect <host>:443` 查看憑證的到期時間
2. 檢查 cert-manager 的 Certificate 狀態與事件

## 處理方式

- 手動更新憑證，並重新載入服務
- 加上「憑證到期前 14 天」的告警

"""產生模擬的監控資料：指標 CSV、應用程式 log、部署紀錄。

為什麼要自己產生：agent 調查時要「交叉比對」指標、log、部署紀錄，
三者的時間必須對得上，公開資料集通常只有指標。所以這裡用固定的亂數種子，
在 14 天的資料裡（09-24 ~ 10-07）埋三個不同原因的事件，讓 agent 有線索可以查：

  A. 10-06 06:00 部署 api v2.3.0（連線池 50 → 10）→ 延遲與錯誤率飆升，06:50 回滾
  B. 10-07 03:10 凌晨排程的報表匯出 → 只有 CPU 飆高，流量正常
  C. 10-05 12:00 行銷推播 → 流量暴增，CPU 跟著升高（不是故障）

所有時間都是 UTC。執行：python scripts/generate_simulated_data.py

每個指標受哪些事件影響（評估用的標準答案）寫在 data/simulated/labels.json：
A 影響延遲與錯誤率；B 只影響 CPU；C 影響流量、CPU，延遲也跟著流量小幅上升（latency = 120 + 0.1 × rps）。
改了下面 INCIDENT_A / B / C 的時段，要一起改 labels.json。
"""

import csv
import json
import math
import random
from datetime import datetime, timedelta
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "data" / "simulated"
START = datetime(2026, 9, 24)
STEP = timedelta(minutes=5)
POINTS = 14 * 24 * 12  # 14 天，每 5 分鐘一點（和 NAB 的長度相近，STL 才估得準每日週期）

rng = random.Random(20261005)


def t(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 10, day, hour, minute)


def within(ts: datetime, start: datetime, end: datetime) -> bool:
    return start <= ts < end


# 事件時段
INCIDENT_A = (t(6, 6, 5), t(6, 6, 50))  # 部署造成延遲與錯誤
INCIDENT_B = (t(7, 3, 10), t(7, 3, 35))  # 批次作業吃 CPU
INCIDENT_C = (t(5, 12, 0), t(5, 12, 40))  # 行銷推播流量


def generate_metrics() -> dict[str, list[tuple[datetime, float]]]:
    series: dict[str, list[tuple[datetime, float]]] = {
        "request_rate": [],
        "cpu_utilization": [],
        "latency_p95_ms": [],
        "error_rate": [],
    }
    for i in range(POINTS):
        ts = START + i * STEP
        hours = ts.hour + ts.minute / 60
        # 每日週期：UTC 06:00（台灣下午 2 點）最忙
        daily = math.cos(2 * math.pi * (hours - 6) / 24)
        rps = 200 + 120 * daily + rng.gauss(0, 8)
        if within(ts, *INCIDENT_C):
            rps *= 1.8
        cpu = 20 + 0.12 * rps + rng.gauss(0, 1.5)
        if within(ts, *INCIDENT_B):
            cpu = 93 + rng.gauss(0, 1.5)
        latency = 120 + 0.1 * rps + rng.gauss(0, 6)
        errors = max(0.0, 0.3 + rng.gauss(0, 0.08))
        if within(ts, *INCIDENT_A):
            latency = 900 + rng.gauss(0, 60)
            errors = 7 + rng.gauss(0, 1)

        series["request_rate"].append((ts, round(rps, 1)))
        series["cpu_utilization"].append((ts, round(min(cpu, 100), 1)))
        series["latency_p95_ms"].append((ts, round(latency, 1)))
        series["error_rate"].append((ts, round(errors, 2)))
    return series


def log(ts: datetime, level: str, service: str, message: str) -> dict:
    return {
        "timestamp": ts.strftime("%Y-%m-%d %H:%M:%S"),
        "level": level,
        "service": service,
        "message": message,
    }


def generate_logs() -> list[dict]:
    logs = []
    endpoints = ["GET /products", "GET /cart", "POST /checkout", "GET /search"]
    for i in range(POINTS):
        slot = START + i * STEP
        # 平常：每 5 分鐘 1~2 筆 INFO，偶爾一筆 WARN
        for _ in range(rng.randint(1, 2)):
            ts = slot + timedelta(seconds=rng.randint(0, 299))
            ep = rng.choice(endpoints)
            logs.append(log(ts, "INFO", "api", f"{ep} 200 in {rng.randint(40, 180)}ms"))
        if rng.random() < 0.04:
            ts = slot + timedelta(seconds=rng.randint(0, 299))
            logs.append(log(ts, "WARN", "api", f"Slow query on products table: {rng.randint(800, 1500)}ms"))

        # 事件 A：連線池耗盡
        if within(slot, *INCIDENT_A):
            for _ in range(rng.randint(6, 10)):
                ts = slot + timedelta(seconds=rng.randint(0, 299))
                logs.append(
                    log(
                        ts,
                        "ERROR",
                        "api",
                        "Timeout acquiring connection from pool (pool_size=10, waiting=37) calling payment-service",
                    )
                )
            for _ in range(rng.randint(3, 5)):
                ts = slot + timedelta(seconds=rng.randint(0, 299))
                logs.append(log(ts, "ERROR", "api", "POST /checkout 503 in 5002ms: upstream timeout"))

        # 事件 B：批次作業
        if within(slot, *INCIDENT_B):
            ts = slot + timedelta(seconds=rng.randint(0, 299))
            logs.append(log(ts, "WARN", "worker", f"GC pause {rng.randint(700, 1200)}ms during report-export"))
            ts = slot + timedelta(seconds=rng.randint(0, 299))
            logs.append(log(ts, "WARN", "api", "CPU throttling detected on node pool default"))

        # 事件 C：流量暴增
        if within(slot, *INCIDENT_C):
            ts = slot + timedelta(seconds=rng.randint(0, 299))
            logs.append(log(ts, "INFO", "api", "GET /products 200 in 95ms (campaign=double-11-preview)"))

    # 事件前後的關鍵單筆 log
    logs += [
        log(t(6, 6, 0) + timedelta(seconds=40), "INFO", "api", "Starting api v2.3.0 (payment client pool_size=10)"),
        log(t(6, 6, 52), "INFO", "api", "Starting api v2.2.1 (payment client pool_size=50)"),
        log(t(7, 3, 5), "INFO", "worker", "Scheduled job report-export started (cron: 5 3 * * *)"),
        log(t(7, 3, 38), "INFO", "worker", "Scheduled job report-export finished: 1,204,331 rows in 33m"),
        log(t(5, 11, 58), "INFO", "notifier", "Push campaign 'double-11-preview' sent to 2.1M users"),
        log(t(5, 12, 3), "WARN", "autoscaler", "Scaling api from 4 to 8 replicas (cpu target exceeded)"),
        log(t(5, 12, 45), "INFO", "autoscaler", "Scaling api from 8 to 4 replicas"),
        log(t(7, 3, 6), "INFO", "worker", "report-export: monthly reconciliation enabled, exporting full history"),
    ]

    # report-export 從 10-01 起每天 03:05 執行；平常資料量小、2 分鐘內跑完，CPU 沒有異常
    # 只有 10-07 那次資料量是平常的 30 倍 → agent 可以比對出這個差異
    for day in range(1, 7):
        ts = datetime(2026, 10, day, 3, 5)
        rows = rng.randint(35_000, 45_000)
        logs.append(log(ts, "INFO", "worker", "Scheduled job report-export started (cron: 5 3 * * *)"))
        logs.append(
            log(
                ts + timedelta(minutes=2),
                "INFO",
                "worker",
                f"Scheduled job report-export finished: {rows:,} rows in 2m",
            )
        )

    logs.sort(key=lambda r: r["timestamp"])
    return logs


DEPLOYMENTS = [
    # 前兩筆是「正常」的部署，之後沒有發生事件：agent 不能看到部署就認定是原因
    {
        "timestamp": "2026-09-28 03:00:00",
        "service": "api",
        "version": "v2.1.0",
        "author": "alice",
        "commit": "47e2a90",
        "description": "Upgrade FastAPI and pydantic",
    },
    {
        "timestamp": "2026-10-01 08:15:00",
        "service": "worker",
        "version": "v0.9.0",
        "author": "dave",
        "commit": "b3f81c6",
        "description": "Add report-export scheduled job (cron: 5 3 * * *)",
    },
    {
        "timestamp": "2026-10-05 02:00:00",
        "service": "api",
        "version": "v2.2.0",
        "author": "alice",
        "commit": "8f3a1c2",
        "description": "Add product search filters",
    },
    {
        "timestamp": "2026-10-05 09:30:00",
        "service": "frontend",
        "version": "v1.8.0",
        "author": "bob",
        "commit": "c41d9e0",
        "description": "New checkout page layout",
    },
    {
        "timestamp": "2026-10-06 06:00:00",
        "service": "api",
        "version": "v2.3.0",
        "author": "carol",
        "commit": "e72b5f9",
        "description": "Switch to new payment-service client; reduce connection pool size 50 -> 10",
    },
    {
        "timestamp": "2026-10-06 06:50:00",
        "service": "api",
        "version": "v2.2.1",
        "author": "carol",
        "commit": "1a9c3d4",
        "description": "Rollback to v2.2.x payment client",
    },
    {
        "timestamp": "2026-10-07 10:00:00",
        "service": "worker",
        "version": "v0.9.1",
        "author": "dave",
        "commit": "5be0f71",
        "description": "Batch report-export in chunks of 50k rows",
    },
]


def main() -> None:
    (OUT / "metrics").mkdir(parents=True, exist_ok=True)
    (OUT / "logs").mkdir(parents=True, exist_ok=True)

    for name, rows in generate_metrics().items():
        with open(OUT / "metrics" / f"{name}.csv", "w", newline="") as f:
            writer = csv.writer(f, lineterminator="\n")
            writer.writerow(["timestamp", "value"])
            for ts, value in rows:
                writer.writerow([ts.strftime("%Y-%m-%d %H:%M:%S"), value])

    with open(OUT / "logs" / "app.log", "w", newline="\n") as f:
        for row in generate_logs():
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    with open(OUT / "deployments.json", "w", newline="\n") as f:
        json.dump(DEPLOYMENTS, f, indent=2, ensure_ascii=False)
        f.write("\n")

    print(f"已寫入 {OUT}")


if __name__ == "__main__":
    main()

// 前端邏輯：選資料 → 偵測異常（畫圖、標出異常點）→ 列出事件 → 輪詢 agent 的調查報告
//
// 所有請求都打 /api/...，由 Nginx 轉給後端（見 nginx.conf），
// 所以瀏覽器只跟同一個網址溝通，不需要處理 CORS。

const API = "/api";
const POLL_MS = 3000;

const $ = (id) => document.getElementById(id);
let currentDatasetId = null;
let selectedIncidentId = null;
let chart = null;
let pollTimer = null;
let waitingIncidentId = null; // 報告面板打開了、但還在調查中的事件

const STATUS_TEXT = { queued: "等待中", investigating: "調查中", done: "完成", failed: "失敗" };
const CONFIDENCE_TEXT = { high: "高", medium: "中", low: "低" };

// 統一處理 API 回應：失敗時把後端的 detail 訊息拿出來顯示
async function request(path, options = {}) {
  const res = await fetch(API + path, options);
  const body = await res.json().catch(() => ({}));
  if (!res.ok) {
    let msg = body.detail ?? `HTTP ${res.status}`;
    // Pydantic 驗證失敗（422）時 detail 是陣列
    if (Array.isArray(msg)) msg = msg.map((d) => d.msg).join("；");
    throw new Error(msg);
  }
  return body;
}

function setStatus(el, text, kind = "") {
  el.textContent = text;
  el.className = "status " + kind;
}

// 一律顯示 UTC，和 log、報告裡的時間對得上
function fmtUTC(iso) {
  return new Date(iso).toISOString().slice(0, 16).replace("T", " ");
}

// 用 textContent 建元素，避免資料裡的 HTML 被瀏覽器執行（XSS）
function el(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

// ---------- 1. 選擇資料 ----------
async function loadSamples() {
  const select = $("sample-select");
  try {
    const names = await request("/samples");
    select.innerHTML = "";
    for (const name of names) select.append(new Option(name, name));
    // 預設選延遲：這個指標的事件最明顯
    if (names.includes("latency_p95_ms")) select.value = "latency_p95_ms";
  } catch (err) {
    select.innerHTML = '<option value="">無法載入範例</option>';
  }
}

function onDatasetReady(ds) {
  currentDatasetId = ds.dataset_id;
  $("detect-btn").disabled = false;
  setStatus(
    $("upload-status"),
    `已載入 ${ds.filename}（指標 ${ds.metric}）：${ds.rows} 筆，${fmtUTC(ds.start)} ~ ${fmtUTC(ds.end)} UTC`,
    "ok",
  );
}

$("sample-btn").addEventListener("click", async () => {
  const name = $("sample-select").value;
  if (!name) return;
  setStatus($("upload-status"), "載入中…");
  try {
    onDatasetReady(await request(`/datasets/samples/${encodeURIComponent(name)}`, { method: "POST" }));
  } catch (err) {
    setStatus($("upload-status"), "載入失敗：" + err.message, "error");
  }
});

$("upload-btn").addEventListener("click", async () => {
  const file = $("file-input").files[0];
  if (!file) return setStatus($("upload-status"), "請先選擇檔案", "error");
  const form = new FormData();
  form.append("file", file);
  const metric = $("metric-input").value.trim();
  if (metric) form.append("metric", metric);

  setStatus($("upload-status"), "上傳中…");
  try {
    onDatasetReady(await request("/datasets", { method: "POST", body: form }));
  } catch (err) {
    setStatus($("upload-status"), "上傳失敗：" + err.message, "error");
  }
});

// ---------- 2. 偵測 ----------
// 兩個資料來源共用：上傳的 CSV（/detections）、Prometheus 的即時指標（/detections/prometheus）
async function runDetection(path, body) {
  const status = $("detect-status");
  setStatus(status, "偵測中…");
  const t0 = performance.now();
  try {
    const result = await request(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...body, threshold: Number($("threshold").value) }),
    });
    const sec = ((performance.now() - t0) / 1000).toFixed(1);
    const n = result.incidents.length;
    currentDatasetId = result.dataset_id; // 事件列表跟著切到這份資料
    setStatus(
      status,
      `${result.metric}：${result.points.length} 個點，找到 ${n} 個事件（${result.method}，門檻 ${result.threshold}，${sec} 秒）` +
        (n ? "，已交給 agent 調查" : ""),
      "ok",
    );
    drawChart(result);
    renderIncidents(result.incidents);
    schedulePoll();
  } catch (err) {
    setStatus(status, "偵測失敗：" + err.message, "error");
  }
}

$("detect-btn").addEventListener("click", () => runDetection("/detections", { dataset_id: currentDatasetId }));

// 即時指標：只有部署在 K8s（有 Prometheus）時才能用；docker compose 會回 503 並顯示原因
$("live-btn").addEventListener("click", () =>
  runDetection("/detections/prometheus", { metric: $("live-metric").value }),
);

function drawChart(result) {
  const labels = result.points.map((p) => fmtUTC(p.timestamp));
  const values = result.points.map((p) => p.value);
  const expected = result.points.map((p) => p.expected);
  // 只標出「屬於事件」的異常點；零星的單點超標已被偵測器當成雜訊濾掉，畫出來反而誤導
  // 其他位置填 null → Chart.js 只畫出這些點
  const windows = result.incidents.map((i) => [Date.parse(i.start), Date.parse(i.end)]);
  const inIncident = (ts) => windows.some(([a, b]) => ts >= a && ts <= b);
  const anomalies = result.points.map((p) =>
    p.is_anomaly && inIncident(Date.parse(p.timestamp)) ? p.value : null,
  );

  if (chart) chart.destroy();
  chart = new Chart($("chart"), {
    type: "line",
    data: {
      labels,
      datasets: [
        { label: "實際值", data: values, borderColor: "#6b7280", borderWidth: 1, pointRadius: 0 },
        {
          label: "正常值（趨勢 + 季節性）", data: expected, borderColor: "#2563eb",
          borderWidth: 1.5, borderDash: [4, 3], pointRadius: 0,
        },
        {
          label: "異常點", data: anomalies, showLine: false, pointRadius: 3,
          pointBackgroundColor: "#dc2626", pointBorderColor: "#dc2626",
        },
      ],
    },
    options: {
      maintainAspectRatio: false,
      animation: false,
      interaction: { mode: "index", intersect: false },
      scales: { x: { ticks: { maxTicksLimit: 10 } } },
      plugins: {
        tooltip: {
          callbacks: {
            label: (ctx) => (ctx.parsed.y == null ? null : `${ctx.dataset.label}：${ctx.parsed.y.toFixed(2)}`),
          },
        },
      },
    },
  });
}

// ---------- 3. 事件列表 ----------
async function loadIncidents() {
  const query = currentDatasetId ? `?dataset_id=${currentDatasetId}` : "?limit=20";
  try {
    const items = await request("/incidents" + query);
    // 列表依時間排序比較好讀
    items.sort((a, b) => a.start.localeCompare(b.start));
    renderIncidents(items);
    return items;
  } catch (err) {
    const body = $("incident-body");
    body.innerHTML = "";
    const tr = document.createElement("tr");
    const td = el("td", "無法載入事件：" + err.message, "status error");
    td.colSpan = 6;
    tr.append(td);
    body.append(tr);
    return [];
  }
}

// 規則找到的相關部署（事件前 15 分鐘內）：只代表時間吻合，不代表因果
function deploymentText(d) {
  if (!d) return "—";
  const rev = d.revision ? ` revision ${d.revision}` : "";
  return `${d.service} ${d.version}${rev}（部署後 ${d.minutes_after_deploy} 分鐘）`;
}

function renderIncidents(items) {
  const body = $("incident-body");
  body.innerHTML = "";
  if (items.length === 0) {
    body.innerHTML = '<tr><td colspan="7" class="hint">沒有事件</td></tr>';
    return;
  }
  for (const item of items) {
    const tr = document.createElement("tr");
    if (item.incident_id === selectedIncidentId) tr.className = "selected";
    tr.append(
      el("td", `${fmtUTC(item.start)} ~ ${fmtUTC(item.end).slice(11)}`),
      el("td", item.metric),
      el("td", `${item.direction === "spike" ? "↑ 升高" : "↓ 下降"}  ${item.peak_value.toFixed(1)}（正常 ${item.expected.toFixed(1)}）`),
      el("td", item.score.toFixed(1)),
      el("td", deploymentText(item.related_deployment)),
    );
    const statusTd = document.createElement("td");
    statusTd.append(el("span", STATUS_TEXT[item.status] ?? item.status, "badge " + item.status));
    tr.append(statusTd);

    const actionTd = document.createElement("td");
    const btn = el("button", "查看報告", "secondary");
    btn.disabled = item.status !== "done" && item.status !== "failed";
    btn.addEventListener("click", () => showReport(item.incident_id));
    actionTd.append(btn);
    tr.append(actionTd);
    body.append(tr);
  }
}

// 還有事件在排隊或調查中，就每 3 秒更新一次；全部完成就停止
function schedulePoll() {
  clearTimeout(pollTimer);
  pollTimer = setTimeout(async () => {
    const items = await loadIncidents();
    // 推播連結打開的報告還在調查中：完成後自動刷新報告面板
    const opened = items.find((i) => i.incident_id === waitingIncidentId);
    if (opened && (opened.status === "done" || opened.status === "failed")) showReport(opened.incident_id);
    if (items.some((i) => i.status === "queued" || i.status === "investigating")) schedulePoll();
  }, POLL_MS);
}

$("refresh-btn").addEventListener("click", async () => {
  await loadIncidents();
  schedulePoll();
});

// ---------- 報告 ----------
async function showReport(incidentId) {
  selectedIncidentId = incidentId;
  waitingIncidentId = null;
  const inc = await request(`/incidents/${incidentId}`);
  const section = $("report");
  const body = $("report-body");
  section.style.display = "block";
  body.innerHTML = "";
  $("report-title").textContent = `調查報告：${inc.metric} ${fmtUTC(inc.start)} UTC`;

  if (inc.status === "failed") {
    body.append(el("p", "調查失敗：" + (inc.error ?? "未知錯誤"), "status error"));
  } else if (inc.status === "queued" || inc.status === "investigating") {
    // 從推播連結進來時，agent 可能還在調查
    body.append(el("p", `agent ${STATUS_TEXT[inc.status]}，完成後這裡會自動顯示報告。`, "status"));
    if (inc.related_deployment) {
      body.append(el("p", `相關部署（規則：事件前 15 分鐘內）：${deploymentText(inc.related_deployment)}`, "meta"));
    }
    waitingIncidentId = incidentId;
    schedulePoll();
  } else if (inc.report) {
    const r = inc.report;
    body.append(el("p", r.summary));

    if (inc.related_deployment) {
      const d = inc.related_deployment;
      body.append(
        el("p", `相關部署（規則：事件前 15 分鐘內）：${deploymentText(d)}，${d.description}。只代表時間吻合，不代表因果。`, "meta"),
      );
      body.append(rollbackSection(inc));
    }

    body.append(el("h3", "可能原因"));
    const cause = el("p", r.probable_cause + " ");
    cause.append(el("span", `信心：${CONFIDENCE_TEXT[r.confidence] ?? r.confidence}`, "badge info"));
    body.append(cause);

    body.append(el("h3", "證據"));
    const ev = document.createElement("ul");
    for (const e of r.evidence) ev.append(el("li", e));
    body.append(ev);

    body.append(el("h3", "建議處理"));
    const rec = document.createElement("ul");
    for (const e of r.recommendations) rec.append(el("li", e));
    body.append(rec);

    // RAG：agent 參考了哪些 runbook（加上知識庫之前的舊報告沒有這個欄位）
    if (r.references?.length) {
      body.append(el("h3", "參考的 Runbook"));
      const refs = document.createElement("ul");
      for (const ref of r.references) refs.append(el("li", `${ref.title}（${ref.doc_id}）`));
      body.append(refs);
    }

    const meta = [
      `模型：${r.model}`,
      `工具呼叫 ${r.tool_calls.length} 次`,
      `tokens：輸入 ${r.input_tokens} / 輸出 ${r.output_tokens}`,
      `產生時間：${fmtUTC(r.generated_at)} UTC`,
    ];
    if (r.from_cache) meta.push("來自 Redis 報告快取");
    body.append(el("p", meta.join(" · "), "meta"));

    // 顯示 agent 查了哪些東西：方便檢查它的結論有沒有根據
    const details = document.createElement("details");
    details.append(el("summary", "agent 的調查步驟（工具呼叫）"));
    details.append(el("pre", r.tool_calls.map((c) => `${c.name} ${JSON.stringify(c.input)}`).join("\n")));
    body.append(details);
  }
  loadIncidents();
  section.scrollIntoView({ behavior: "smooth" });
}

// 一鍵回滾：只有 K8s 上的部署（有 revision）才能回滾；按下去先請人確認，系統不會自己回滾
function rollbackSection(inc) {
  const box = document.createElement("div");
  const d = inc.related_deployment;
  if (inc.rollback) {
    box.append(el("p", `已回滾：${inc.rollback.note}`, "status ok"));
    return box;
  }
  if (!d.revision) return box; // 模擬的部署紀錄，沒有東西可以回滾

  const btn = el("button", `回滾 ${d.service} 到上一版`, "danger");
  const status = el("span", "", "status");
  btn.addEventListener("click", async () => {
    const ok = confirm(
      `確定要把 ${d.service} 從 ${d.version}（revision ${d.revision}）回滾到上一版嗎？

` +
        "部署關聯只代表時間吻合，不代表因果，請先看過報告與指標再決定。",
    );
    if (!ok) return;
    btn.disabled = true;
    try {
      const updated = await request(`/incidents/${inc.incident_id}/rollback`, { method: "POST" });
      status.textContent = `已送出回滾：${updated.rollback.note}。約 1 分鐘後錯誤率應該會降回來。`;
      status.className = "status ok";
    } catch (err) {
      status.textContent = "回滾失敗：" + err.message;
      status.className = "status error";
      btn.disabled = false;
    }
  });
  box.append(btn, " ", status);
  return box;
}

$("reinvestigate-btn").addEventListener("click", async () => {
  if (!selectedIncidentId) return;
  try {
    await request(`/incidents/${selectedIncidentId}/investigate`, { method: "POST" });
    $("report").style.display = "none";
    await loadIncidents();
    schedulePoll();
  } catch (err) {
    alert("無法重新調查：" + err.message);
  }
});

// ---------- 推播連結：網址 #incident=<id> 直接打開該事件的報告 ----------
async function openIncidentFromHash() {
  const match = location.hash.match(/^#incident=([0-9a-f]+)$/);
  if (!match) return false;
  try {
    const inc = await request(`/incidents/${match[1]}`);
    currentDatasetId = inc.dataset_id; // 事件列表只顯示同一份資料的事件
    await showReport(inc.incident_id);
  } catch (err) {
    setStatus($("detect-status"), "無法打開推播連結的事件：" + err.message, "error");
  }
  return true;
}

window.addEventListener("hashchange", openIncidentFromHash);

loadSamples();
openIncidentFromHash().then((opened) => {
  if (!opened) loadIncidents();
});

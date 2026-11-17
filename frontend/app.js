// 前端邏輯：上傳 CSV → 呼叫預測 API → 用 Chart.js 畫圖 → 顯示預測紀錄
//
// 所有請求都打 /api/...，由 Nginx 轉給後端（見 nginx.conf），
// 所以瀏覽器只跟同一個網址溝通，不需要處理 CORS。

const API = "/api";

const $ = (id) => document.getElementById(id);
let currentDatasetId = null;
let chart = null;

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

// ---------- 1. 上傳 ----------
$("upload-btn").addEventListener("click", async () => {
  const file = $("file-input").files[0];
  const status = $("upload-status");
  if (!file) return setStatus(status, "請先選擇檔案", "error");

  const form = new FormData();
  form.append("file", file);

  setStatus(status, "上傳中…");
  try {
    const ds = await request("/datasets", { method: "POST", body: form });
    currentDatasetId = ds.dataset_id;
    $("forecast-btn").disabled = false;
    setStatus(status, `已上傳 ${ds.filename}：${ds.rows} 筆，${ds.start_date} ~ ${ds.end_date}`, "ok");
  } catch (err) {
    setStatus(status, "上傳失敗：" + err.message, "error");
  }
});

// ---------- 2. 預測 ----------
async function runForecast(datasetId, horizon) {
  const status = $("forecast-status");
  setStatus(status, "計算中…");
  const t0 = performance.now();
  try {
    const result = await request("/forecast", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ dataset_id: datasetId, horizon }),
    });
    const ms = Math.round(performance.now() - t0);
    status.innerHTML = "";
    status.className = "status ok";
    status.append(`${result.filename}：預測 ${result.horizon} 天，耗時 ${ms} ms `);
    if (result.cached) {
      const badge = document.createElement("span");
      badge.className = "badge";
      badge.textContent = "來自 Redis 快取";
      status.append(badge);
    }
    drawChart(result);
    loadHistory();
  } catch (err) {
    setStatus(status, "預測失敗：" + err.message, "error");
  }
}

$("forecast-btn").addEventListener("click", () => {
  const horizon = Number($("horizon").value);
  runForecast(currentDatasetId, horizon);
});

// ---------- 圖表 ----------
function drawChart(result) {
  const hist = result.history;
  const fc = result.forecast;

  // x 軸：歷史日期接著預測日期
  const labels = [...hist.map((p) => p.date), ...fc.map((p) => p.date)];

  // 每條線長度都要跟 labels 一樣，沒有值的地方填 null（Chart.js 會留空）
  const pad = (n) => Array(n).fill(null);
  // 預測線從最後一筆歷史資料開始畫，兩條線才會接起來
  const last = hist[hist.length - 1].value;
  const histData = [...hist.map((p) => p.value), ...pad(fc.length)];
  const meanData = [...pad(hist.length - 1), last, ...fc.map((p) => p.mean)];
  const upperData = [...pad(hist.length - 1), last, ...fc.map((p) => p.upper)];
  const lowerData = [...pad(hist.length - 1), last, ...fc.map((p) => p.lower)];

  const pct = Math.round(result.level * 100);
  const datasets = [
    { label: "歷史資料", data: histData, borderColor: "#6b7280", borderWidth: 1.5 },
    { label: "預測值", data: meanData, borderColor: "#2563eb", borderWidth: 2 },
    // fill: "+1" → 把這條線和「下一條」（區間下界）之間塗色，就是陰影帶
    {
      label: `${pct}% 預測區間`, data: upperData, borderColor: "transparent",
      backgroundColor: "rgba(37, 99, 235, 0.18)", fill: "+1",
    },
    { label: `${pct}% 區間下界`, data: lowerData, borderColor: "transparent" },
  ];

  if (chart) chart.destroy();
  chart = new Chart($("chart"), {
    type: "line",
    data: { labels, datasets },
    options: {
      maintainAspectRatio: false,
      animation: false,
      elements: { point: { radius: 0 } },
      interaction: { mode: "index", intersect: false },
      scales: { x: { ticks: { maxTicksLimit: 12 } } },
      plugins: {
        legend: {
          // 區間上下界不需要各自出現在圖例，只留一個說明
          labels: { filter: (item) => !item.text.includes("下界") },
        },
        tooltip: {
          callbacks: {
            label: (ctx) => {
              if (ctx.parsed.y == null) return null;
              // 第 3 條線（index 2）圖例叫「預測區間」，但 tooltip 要寫清楚是上界
              const name = ctx.datasetIndex === 2 ? `${pct}% 區間上界` : ctx.dataset.label;
              return `${name}：${ctx.parsed.y.toFixed(1)}`;
            },
          },
        },
      },
    },
  });
}

// ---------- 3. 預測紀錄 ----------
async function loadHistory() {
  const body = $("history-body");
  try {
    const items = await request("/forecasts?limit=20");
    body.innerHTML = "";
    if (items.length === 0) {
      body.innerHTML = '<tr><td colspan="5" class="hint">還沒有預測紀錄</td></tr>';
      return;
    }
    for (const item of items) {
      const tr = document.createElement("tr");
      // 用 textContent 塞值，避免檔名裡的 HTML 被瀏覽器執行（XSS）
      const cells = [
        new Date(item.created_at).toLocaleString("zh-TW"),
        item.filename,
        item.horizon,
        item.model,
      ];
      for (const text of cells) {
        const td = document.createElement("td");
        td.textContent = text;
        tr.append(td);
      }
      const td = document.createElement("td");
      const btn = document.createElement("button");
      btn.className = "secondary";
      btn.textContent = "再看一次";
      // 同樣的 dataset + 天數，一小時內會直接命中 Redis 快取
      btn.addEventListener("click", () => runForecast(item.dataset_id, item.horizon));
      td.append(btn);
      tr.append(td);
      body.append(tr);
    }
  } catch (err) {
    body.innerHTML = "";
    const tr = document.createElement("tr");
    const td = document.createElement("td");
    td.colSpan = 5;
    td.className = "status error";
    td.textContent = "無法載入紀錄：" + err.message;
    tr.append(td);
    body.append(tr);
  }
}

$("refresh-btn").addEventListener("click", loadHistory);
loadHistory();

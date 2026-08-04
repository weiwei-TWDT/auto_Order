// ============================================================
// 資料層
// ============================================================
const AGENTS = [
  { id: 'bicycle2', name: 'bicycle2訂單自動化上傳', mono: 'B2', tint: 'amber', status: 'idle', group: 'order', pipeline: ['解析 PDF', '判斷 PDF 類型', '產出 Excel', 'Excel 完成'] },
  { id: 'bicycle',  name: 'bicycle&Diamant訂單自動化', mono: 'B',  tint: 'rose',  status: 'idle', group: 'order', pipeline: ['解析 PDF', '判斷 PDF 類型', '產出 Excel', 'Excel 完成'] },
];

const RAW = {
  'bicycle2': [],
  'bicycle': [],
};

async function _fetchOne(url, key) {
  try {
    const res = await fetch(`${ERP_SERVER}${url}`);
    const d = await res.json();
    if (d.success && d.runs) {
      RAW[key] = d.runs;
      TODAY[key] = d.today_count || 0;
      if (d.avg_duration) AVG[key] = d.avg_duration;
      SUCCESS_RATE[key] = d.success_rate ?? 0;
      REVIEW[key] = d.review_count ?? 0;
    }
  } catch (_) { }
}

async function fetchRuns() {
  await Promise.all([
    _fetchOne('/api/bicycle2-runs', 'bicycle2'),
    _fetchOne('/api/bicycle-runs',  'bicycle'),
  ]);
}

const TINTS = {
  indigo: { bg: '#ececfb', fg: '#5b5bd6' },
  blue:   { bg: '#e4f0fd', fg: '#2f72c9' },
  green:  { bg: '#e2f4ec', fg: '#1d8a63' },
  amber:  { bg: '#fbf0dd', fg: '#b67d0a' },
  rose:   { bg: '#fce8ed', fg: '#c44569' },
  olive:  { bg: '#eef3e3', fg: '#5f8a2c' },
  teal:   { bg: '#e0f5f3', fg: '#0d7f76' },
};
const STATUSMAP = {
  running: { label: '運行中', color: '#1d8a63' },
  paused: { label: '已暫停', color: '#b8b8c0' },
  review: { label: '待確認', color: '#b67d0a' },
  idle: { label: '待機中', color: '#b8b8c0' },
};
const COLS = [
  { key: 'queued', label: '排隊中', color: '#9a9aa5', bg: '#f0f0f2' },
  { key: 'running', label: '執行中', color: '#2f72c9', bg: '#e9f1fc' },
  { key: 'review', label: '待確認', color: '#b67d0a', bg: '#fbf2dd' },
  { key: 'done', label: '已完成', color: '#1d8a63', bg: '#e6f4ec' },
  { key: 'error', label: '失敗', color: '#c44569', bg: '#fce8ed' },
  { key: 'cancelled', label: '已取消', color: '#8a8a94', bg: '#f0f0f2' },
];
const STEPMAP = {
  done: { mark: '✓', nameColor: '#33333b', subColor: '#1d8a63', connColor: '#1d8a63', cls: 'done' },
  active: { mark: '', nameColor: '#1a1a1e', subColor: '#2f72c9', connColor: '#dcdce2', cls: 'active' },
  wait: { mark: '', nameColor: '#1a1a1e', subColor: '#b67d0a', connColor: '#dcdce2', cls: 'wait' },
  pending: { mark: '', nameColor: '#9a9aa5', subColor: '#b0b0b8', connColor: '#e6e6ea', cls: 'pending' },
};
const TODAY = { bicycle2: 0, bicycle: 0 };
let AVG = { bicycle2: '—', bicycle: '—' };
let SUCCESS_RATE = { bicycle2: 0, bicycle: 0 };
let REVIEW = { bicycle2: 0, bicycle: 0 };
const STEPDUR = ['0.4s', '0.6s', '1.2s', '0.5s', '0.9s'];
const ACCENT = { main: '#5E6AD2', soft: '#eeeffb' };

// ERP 橋接伺服器 URL (Flask 整合在同一個 Port)
const ERP_SERVER = '';

// 追蹤目前實際執行中的 Agent id（'bicycle2' / 'bicycle' / null）
let activeAgentId = null;

// ============================================================
// State
// ============================================================
const state = { sel: 'bicycle2', run: null, overrides: {} };

// ============================================================
// 工具函式
// ============================================================
function buildSteps(pipeline, status, isLatestRun = false) {
  const n = pipeline.length;
  const reviewIdx = Math.min(n - 1, Math.max(1, Math.floor(n / 2)));
  return pipeline.map((name, i) => {
    let s = 'pending';
    if (status === 'done') s = 'done';
    else if (status === 'queued') s = 'pending';
    else if (status === 'running') {
      if (isLatestRun) {
        s = i < currentActiveStep ? 'done' : (i === currentActiveStep ? 'active' : 'pending');
      } else {
        s = i < 2 ? 'done' : (i === 2 ? 'active' : 'pending');
      }
    }
    else if (status === 'review') s = i < reviewIdx ? 'done' : (i === reviewIdx ? 'wait' : 'pending');
    return { name, state: s };
  });
}

function ordersOf(agentId) {
  const agent = AGENTS.find(a => a.id === agentId);
  return (RAW[agentId] || []).map((r, i) => {
    const oid = agentId + '-' + i;
    const status = state.overrides[oid] || r[4];
    const isLatestRun = i === 0 && (erpStatus === 'running' || status === 'running');
    return {
      id: oid, no: r[0], customer: r[1], amount: r[2], time: r[3], status, tagText: r[5], supplier: r[6],
      steps: buildSteps(agent.pipeline, status, isLatestRun)
    };
  });
}

function durOf(o) {
  const durs = ['37 秒', '52 秒', '1 分 04 秒', '44 秒', '29 秒', '1 分 20 秒'];
  if (o.status === 'done') return durs[o.no.charCodeAt(o.no.length - 1) % durs.length];
  if (o.status === 'running') return '進行中…';
  if (o.status === 'review') return '等待確認';
  if (o.status === 'error' || o.status === 'cancelled') return '';
  return '排隊中';
}

function col(status) { return COLS.find(c => c.key === status); }

// ============================================================
// Toast
// ============================================================
function showToast(type, title, sub) {
  const container = document.getElementById('toast-container');
  const t = document.createElement('div');
  t.className = `toast ${type}`;
  const icon = type === 'success' ? '✅' : type === 'warn' ? '⚠' : '❌';
  t.innerHTML = `
<div class="toast-icon">${icon}</div>
<div class="toast-text">
  <div class="toast-title">${title}</div>
  ${sub ? `<div class="toast-sub">${escHtml(sub)}</div>` : ''}
</div>`;
  container.appendChild(t);
  setTimeout(() => {
    t.classList.add('hiding');
    setTimeout(() => t.remove(), 220);
  }, (type === 'warn' || type === 'error') ? 8000 : 4000);
}

// ============================================================
// ERP SSE 狀態
// ============================================================
let erpStatus = 'idle';
let currentActiveStep = 0;
let eventSource = null;
let erpLogs = [];

function connectSSE() {
  if (eventSource) { eventSource.close(); eventSource = null; }
  try {
    eventSource = new EventSource(`${ERP_SERVER}/api/logs`);
    eventSource.onmessage = (e) => {
      const msg = JSON.parse(e.data);
      if (msg.type === 'status') {
        setErpStatus(msg.status);
        // 執行結束（完成或失敗）時，重新從 DB 拉取最新紀錄
        if (msg.status === 'done' || msg.status === 'error') {
          setTimeout(async () => {
            await fetchRuns();
            render();
          }, 500);
        }
      } else if (msg.type === 'step') {
        currentActiveStep = msg.step - 1;
        if (erpStatus === 'running') render(); // 重新渲染 pipeline
      } else if (msg.type === 'toast') {
        showToast(msg.toast_type, msg.title, msg.text);
      } else {
        appendLog(msg);
      }
    };
    eventSource.onerror = () => { }; // silent reconnect
  } catch (_) { }
}

function setErpStatus(status) {
  erpStatus = status;
  const badge = document.getElementById('erp-status-badge');
  const stopBtn = document.getElementById('btn-stop-erp');
  if (!badge) return;
  const labels = { idle: '待機中', running: '執行中…', done: '完成', error: '發生錯誤' };
  badge.textContent = labels[status] || status;
  badge.className = `erp-status-badge ${status !== 'idle' ? status : ''}`;
  if (stopBtn) stopBtn.classList.toggle('visible', status === 'running');
  // 執行完成/錯誤/停止時清除 activeAgentId，確保側欄綠點消失
  if (status !== 'running') activeAgentId = null;
  // 執行中禁用供應商按鈕
  document.querySelectorAll('.btn-supplier').forEach(b => {
    b.disabled = status === 'running';
  });
}

function appendLog(msg) {
  erpLogs.push(msg);
  if (erpLogs.length > 1000) erpLogs.shift();

  const body = document.getElementById('erp-log-body');
  if (!body) return;
  // 移除空白提示
  const empty = body.querySelector('.log-empty');
  if (empty) empty.remove();

  const line = document.createElement('div');
  line.className = 'log-line';
  line.innerHTML = `<span class="log-time">${msg.time}</span><span class="log-text ${msg.type || 'log'}">${escHtml(msg.text)}</span>`;
  body.appendChild(line);
  body.scrollTop = body.scrollHeight;
}

function escHtml(s) {
  return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

// ── bicycle：選擇 PDF 後先上傳，成功再啟動 bicycle_automation.py ──
let bicycleSelectedFile = null;
let bicycleSupplier = 'fcu';
let bicycleCustomer = 'bicycle';   // 'bicycle' = TC014005 / 'diamant' = TC387002

function bicyclePickFile() {
  const input = document.getElementById('bicycle-file-input');
  if (input) input.click();
}

function bicycleSetSupplier(val) {
  bicycleSupplier = val;
  render();
}

function bicycleSetCustomer(val) {
  bicycleCustomer = val;
  render();
}

function bicycleOnFileSelected(input) {
  const file = input.files && input.files[0];
  const nameEl = document.getElementById('bicycle-file-name');
  if (file) {
    bicycleSelectedFile = file;
    if (nameEl) nameEl.textContent = file.name;
  } else {
    bicycleSelectedFile = null;
    if (nameEl) nameEl.textContent = '尚未選擇檔案';
  }
  render();
}

async function launchBicycle() {
  if (!bicycleSelectedFile) {
    showToast('error', '請先選擇 PDF 檔案', '');
    return;
  }

  activeAgentId = 'bicycle';
  setErpStatus('running');
  currentActiveStep = 0;
  erpLogs = [];

  const body = document.getElementById('erp-log-body');
  if (body) body.innerHTML = `<div class="log-empty">上傳檔案中…</div>`;
  render();

  try {
    const formData = new FormData();
    formData.append('file', bicycleSelectedFile);
    const uploadRes = await fetch(`${ERP_SERVER}/api/upload-bicycle-pdf`, {
      method: 'POST',
      body: formData,
    });
    const uploadData = await uploadRes.json();
    if (!uploadData.success) {
      showToast('error', '上傳失敗', uploadData.message);
      setErpStatus('error');
      return;
    }

    if (body) body.innerHTML = `<div class="log-empty">連線中…</div>`;

    const res = await fetch(`${ERP_SERVER}/api/launch-bicycle`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ pdf_path: uploadData.pdf_path, supplier: bicycleSupplier, customer: bicycleCustomer }),
    });
    const data = await res.json();
    if (!data.success) {
      showToast('error', '啟動失敗', data.message);
      setErpStatus('error');
      return;
    }

    bicycleSelectedFile = null;
    const nameEl = document.getElementById('bicycle-file-name');
    if (nameEl) nameEl.textContent = '尚未選擇檔案';

    setTimeout(async () => {
      await fetchRuns();
      state.run = 'bicycle-0';
      render();
    }, 800);

  } catch (err) {
    showToast('error', '無法連線到橋接伺服器', '請確認 app.py 正在執行');
    setErpStatus('error');
  }
}

// ── bicycle2：選擇 PDF 後先上傳，成功再啟動 bicycle2_automation.py ──
let bicycle2SelectedFile = null;
let bicycle2Supplier  = 'fcu';
let bicycle2Customer  = 'hk';      // 'hk'  = bicycle2(HK) TA042098 / 'tw' = bicycle2(TW) TA042133

function bicycle2PickFile() {
  const input = document.getElementById('bicycle2-file-input');
  if (input) input.click();
}

function bicycle2SetSupplier(val) {
  bicycle2Supplier = val;
  render();
}

function bicycle2SetCustomer(val) {
  bicycle2Customer = val;
  render();
}

function bicycle2OnFileSelected(input) {
  const file = input.files && input.files[0];
  const nameEl = document.getElementById('bicycle2-file-name');
  if (file) {
    bicycle2SelectedFile = file;
    if (nameEl) nameEl.textContent = file.name;
  } else {
    bicycle2SelectedFile = null;
    if (nameEl) nameEl.textContent = '尚未選擇檔案';
  }
  render();
}

async function launchBicycle2() {
  if (!bicycle2SelectedFile) {
    showToast('error', '請先選擇 PDF 檔案', '');
    return;
  }

  activeAgentId = 'bicycle2';
  setErpStatus('running');
  currentActiveStep = 0;
  erpLogs = [];

  const body = document.getElementById('erp-log-body');
  if (body) body.innerHTML = `<div class="log-empty">上傳檔案中…</div>`;
  render();

  try {
    // 1. 上傳 PDF
    const formData = new FormData();
    formData.append('file', bicycle2SelectedFile);
    const uploadRes = await fetch(`${ERP_SERVER}/api/upload-bicycle2-pdf`, {
      method: 'POST',
      body: formData,
    });
    const uploadData = await uploadRes.json();
    if (!uploadData.success) {
      showToast('error', '上傳失敗', uploadData.message);
      setErpStatus('error');
      return;
    }

    if (body) body.innerHTML = `<div class="log-empty">連線中…</div>`;

    // 2. 啟動自動化流程，帶入供應商與客戶參數
    const res = await fetch(`${ERP_SERVER}/api/launch-bicycle2`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ pdf_path: uploadData.pdf_path, supplier: bicycle2Supplier, customer: bicycle2Customer }),
    });
    const data = await res.json();
    if (!data.success) {
      showToast('error', '啟動失敗', data.message);
      setErpStatus('error');
      return;
    }

    // 成功啟動後清空已選檔案，避免重複誤觸
    bicycle2SelectedFile = null;
    const nameEl = document.getElementById('bicycle2-file-name');
    if (nameEl) nameEl.textContent = '尚未選擇檔案';

    // 等待後端寫入 DB 後，拉取最新紀錄並跳轉到該筆，讓 pipeline steps 開始顯示
    setTimeout(async () => {
      await fetchRuns();
      state.run = 'bicycle2-0';
      render();
    }, 800);

  } catch (err) {
    showToast('error', '無法連線到橋接伺服器', '請確認 app.py 正在執行');
    setErpStatus('error');
  }
}

async function stopErp() {
  try {
    await fetch(`${ERP_SERVER}/api/stop-erp`, { method: 'POST' });
    showToast('success', '已停止執行', '');
    // 停止後重新拉取執行紀錄，讓清單顯示「失敗」
    setTimeout(async () => {
      await fetchRuns();
      render();
    }, 500);
  } catch (_) { }
}

// ============================================================
// Render 函式
// ============================================================
// ── bicycle Agent 控制面板 HTML（供兩個 renderPipeline 分支共用）──
function buildBicyclePanel(isRunning, fileName) {
  const bicycleActive    = bicycleCustomer === 'bicycle';
  const diamantActive = bicycleCustomer === 'diamant';
  const accentMain = ACCENT.main;
  const launchDis  = (isRunning || !bicycleSelectedFile) ? 'disabled' : '';
  return `
<div class="erp-control">
  <div class="erp-control-header">
    <div class="erp-header-icon">📄</div>
    <div class="erp-header-info">
      <div class="erp-header-title">bicycle&amp;Diamant 訂單自動化</div>
      <div class="erp-header-sub">選擇客戶並上傳採購單 PDF，自動解析轉換為 Excel</div>
    </div>
    <span class="erp-status-badge" id="erp-status-badge">待機中</span>
  </div>

  <div class="erp-supplier-section">
    <div class="erp-supplier-label">選擇客戶</div>
    <div class="erp-supplier-btns">
      <button class="btn-supplier"
        style="${bicycleActive ? `background:${accentMain};color:#fff;border-color:${accentMain};` : ''}"
        onclick="bicycleSetCustomer('bicycle')" ${isRunning ? 'disabled' : ''}>
        bicycle
      </button>
      <button class="btn-supplier"
        style="${diamantActive ? `background:${accentMain};color:#fff;border-color:${accentMain};` : ''}"
        onclick="bicycleSetCustomer('diamant')" ${isRunning ? 'disabled' : ''}>
        Diamant
      </button>
    </div>
  </div>

  <div class="erp-supplier-section">
    <div class="erp-supplier-label">選擇採購單 PDF</div>
    <div class="erp-supplier-btns" style="align-items:center; gap:12px; flex-wrap:wrap;">
      <input type="file" id="bicycle-file-input" accept="application/pdf" style="display:none"
        onchange="bicycleOnFileSelected(this)" ${isRunning ? 'disabled' : ''}>
      <button class="btn-supplier" onclick="bicyclePickFile()" ${isRunning ? 'disabled' : ''}>
        <img src="static/img/pdf.jpg" alt="選擇 PDF 檔案"> 選擇 PDF 檔案
      </button>
      <span id="bicycle-file-name" style="font-size:12.5px; color:#6b6b76;">${escHtml(fileName)}</span>
      <button class="btn-supplier" style="margin-left:auto;background:${ACCENT.main};color:#fff;border-color:${ACCENT.main}" onclick="launchBicycle()" ${launchDis}>▶ 開始</button>
    </div>
  </div>

  <div class="erp-log-section">
    <div class="erp-log-header">
      <span class="erp-log-title">執行記錄</span>
      <button class="btn-clear" onclick="erpLogs=[]; document.getElementById('erp-log-body').innerHTML='<div class=\\'log-empty\\'>等待執行…</div>'">Clear</button>
      <button class="btn-stop visible" id="btn-stop-erp" onclick="stopErp()">█ 停止</button>
    </div>
    <div class="erp-log-body" id="erp-log-body">
      ${erpLogs.length === 0
        ? '<div class="log-empty">選擇供應商與 PDF 後點擊「開始轉換並上傳」</div>'
        : erpLogs.map(msg => `<div class="log-line"><span class="log-time">${msg.time}</span><span class="log-text ${msg.type || 'log'}">${escHtml(msg.text)}</span></div>`).join('')}
    </div>
  </div>
</div>`;
}

// ── bicycle2 Agent 控制面板 HTML（供兩個 renderPipeline 分支共用）──
function buildBicycle2Panel(isRunning, fileName) {
  const hkActive     = bicycle2Customer === 'hk';
  const twActive     = bicycle2Customer === 'tw';
  const accentMain   = ACCENT.main;
  const launchDis    = (isRunning || !bicycle2SelectedFile) ? 'disabled' : '';
  return `
<div class="erp-control">
  <div class="erp-control-header">
    <div class="erp-header-icon">📄</div>
    <div class="erp-header-info">
      <div class="erp-header-title">bicycle2訂單自動化上傳</div>
      <div class="erp-header-sub">選擇客戶並上傳採購單 PDF，自動解析轉換為 Excel</div>
    </div>
    <span class="erp-status-badge" id="erp-status-badge">待機中</span>
  </div>

  <div class="erp-supplier-section">
    <div class="erp-supplier-label">選擇客戶</div>
    <div class="erp-supplier-btns">
      <button class="btn-supplier"
        style="${hkActive ? `background:${accentMain};color:#fff;border-color:${accentMain};` : ''}"
        onclick="bicycle2SetCustomer('hk')" ${isRunning ? 'disabled' : ''}>
        bicycle2（HK）
      </button>
      <button class="btn-supplier"
        style="${twActive ? `background:${accentMain};color:#fff;border-color:${accentMain};` : ''}"
        onclick="bicycle2SetCustomer('tw')" ${isRunning ? 'disabled' : ''}>
        bicycle2（TW）
      </button>
    </div>
  </div>

  <div class="erp-supplier-section">
    <div class="erp-supplier-label">選擇採購單 PDF</div>
    <div class="erp-supplier-btns" style="align-items:center; gap:12px; flex-wrap:wrap;">
      <input type="file" id="bicycle2-file-input" accept="application/pdf" style="display:none"
        onchange="bicycle2OnFileSelected(this)" ${isRunning ? 'disabled' : ''}>
      <button class="btn-supplier" onclick="bicycle2PickFile()" ${isRunning ? 'disabled' : ''}>
        <img src="static/img/pdf.jpg" alt="選擇 PDF 檔案"> 選擇 PDF 檔案
      </button>
      <span id="bicycle2-file-name" style="font-size:12.5px; color:#6b6b76;">${escHtml(fileName)}</span>
      <button class="btn-supplier" style="margin-left:auto;background:${ACCENT.main};color:#fff;border-color:${ACCENT.main}" onclick="launchBicycle2()" ${launchDis}>▶ 開始</button>
    </div>
  </div>

  <div class="erp-log-section">
    <div class="erp-log-header">
      <span class="erp-log-title">執行記錄</span>
      <button class="btn-clear" onclick="erpLogs=[]; document.getElementById('erp-log-body').innerHTML='<div class=\\'log-empty\\'>等待執行…</div>'">Clear</button>
      <button class="btn-stop visible" id="btn-stop-erp" onclick="stopErp()">█ 停止</button>
    </div>
    <div class="erp-log-body" id="erp-log-body">
      ${erpLogs.length === 0
        ? '<div class="log-empty">選擇供應商與 PDF 後點擊「開始轉換並上傳」</div>'
        : erpLogs.map(msg => `<div class="log-line"><span class="log-time">${msg.time}</span><span class="log-text ${msg.type || 'log'}">${escHtml(msg.text)}</span></div>`).join('')}
    </div>
  </div>
</div>`;
}

const GROUP_LABELS = { order: '自動化小幫手' };

function renderSidebar() {
  const list = document.getElementById('agent-list');
  let html = '';
  let lastGroup = null;
  for (const a of AGENTS) {
    if (a.group !== lastGroup) {
      if (GROUP_LABELS[a.group]) {
        html += `<div class="group-section"><div class="group-label">${GROUP_LABELS[a.group]}</div></div>`;
      }
      lastGroup = a.group;
    }
    const t = TINTS[a.tint];
    const isActive = a.id === state.sel;
    const dotStatus = (erpStatus === 'running' && a.id === activeAgentId) ? 'running' : a.status;
    html += `<div class="agent-row ${isActive ? 'active' : ''}" data-agent="${a.id}" onclick="selectAgent(this)">
  <span class="agent-mono" style="background:${t.bg};color:${t.fg}">${a.mono}</span>
  <span class="agent-name">${a.name}</span>
  <span class="status-dot ${dotStatus}"></span>
</div>`;
  }
  list.innerHTML = html;
}

function renderHeader(agent) {
  const t = TINTS[agent.tint];
  const st = STATUSMAP[agent.status];
  document.getElementById('header-mono').style.cssText = `background:${t.bg};color:${t.fg}`;
  document.getElementById('header-mono').textContent = agent.mono;
  document.getElementById('header-name').textContent = agent.name;
  document.getElementById('header-status-dot').style.background = st.color;
  document.getElementById('header-status-text').textContent = `${st.label} · ${agent.pipeline.join(' → ')}`;
}


function renderRunsList(orders, currentRunId) {
  document.getElementById('runs-count').textContent = String(orders.length);
  document.getElementById('runs-list').innerHTML = orders.map(o => {
    const c = col(o.status);
    const isActive = o.id === currentRunId;
    return `<div class="run-row ${isActive ? 'active' : ''}" data-run="${o.id}" onclick="selectRun(this)">
  <span class="run-dot ${o.status === 'running' ? 'running' : ''}" style="background:${c.color}"></span>
  <div class="run-info">
    <div class="run-top">
      <span class="run-no">${o.no}</span>
      <span class="run-customer">${o.supplier || o.customer}</span>
    </div>
    <div class="run-sub">${c.label}${durOf(o) ? ' · ' + durOf(o) : ''}</div>
  </div>
  <span class="run-time">${o.time}</span>
</div>`;
  }).join('');
}

function renderPipeline(agent, order) {
  const panel = document.getElementById('pipeline-panel');
  // bicycle2 / bicycle：沒有執行紀錄時也要顯示 PDF 上傳控制面板
  if (!order) {
    if (agent && agent.id === 'bicycle2') {
      const isRunning = erpStatus === 'running';
      const fileName = bicycle2SelectedFile ? bicycle2SelectedFile.name : '尚未選擇檔案';
      panel.innerHTML = buildBicycle2Panel(isRunning, fileName);
      return;
    }
    if (agent && agent.id === 'bicycle') {
      const isRunning = erpStatus === 'running';
      const fileName = bicycleSelectedFile ? bicycleSelectedFile.name : '尚未選擇檔案';
      panel.innerHTML = buildBicyclePanel(isRunning, fileName);
      return;
    }
    panel.innerHTML = ''; return;
  }
  const c = col(order.status);
  const isBicycle2Agent = agent.id === 'bicycle2';
  const isBicycleAgent = agent.id === 'bicycle';

  const steps = order.steps.map((s, i) => {
    const m = STEPMAP[s.state];
    let sub = '', dur = '';
    if (s.state === 'done') { sub = '已完成'; dur = STEPDUR[i % STEPDUR.length]; }
    else if (s.state === 'active') { sub = '執行中…'; }
    else if (s.state === 'wait') { sub = '等待人工確認'; }
    else { sub = '尚未開始'; }
    const isLast = i === order.steps.length - 1;
    return `<div class="step-row">
  <div class="step-timeline">
    <div class="step-node ${m.cls}">${m.mark}</div>
    ${!isLast ? `<div class="step-connector" style="background:${m.connColor}"></div>` : ''}
  </div>
  <div class="step-body">
    <div>
      <div class="step-name" style="color:${m.nameColor}">${s.name}</div>
      <div class="step-sub" style="color:${m.subColor}">${sub}</div>
    </div>
    <span class="step-dur">${dur}</span>
  </div>
</div>`;
  }).join('');

  let erpBanner = '';
  if (isBicycle2Agent) {
    const isRunning = erpStatus === 'running';
    const fileName = bicycle2SelectedFile ? bicycle2SelectedFile.name : '尚未選擇檔案';
    erpBanner = buildBicycle2Panel(isRunning, fileName);
  } else if (isBicycleAgent) {
    const isRunning = erpStatus === 'running';
    const fileName = bicycleSelectedFile ? bicycleSelectedFile.name : '尚未選擇檔案';
    erpBanner = buildBicyclePanel(isRunning, fileName);
  }

  // 人工確認橫幅
  const reviewBanner = order.status === 'review' ? `
<div class="review-banner">
  <span class="review-text">此筆需人工確認後才會建立訂單</span>
  <button class="btn-approve" data-run="${order.id}" onclick="approveRun(this)">核准建立</button>
  <button class="btn-reject"  data-run="${order.id}" onclick="rejectRun(this)">退回</button>
</div>` : '';

  panel.innerHTML = `
<div class="pipeline-content">
  <div class="run-header-top">
    <div class="run-header-customer">${(isBicycle2Agent || isBicycleAgent) ? (order.supplier || order.customer) : order.customer}</div>
    <span class="status-pill" style="color:${c.color};background:${c.bg}">${c.label}</span>
  </div>
  ${(isBicycle2Agent || isBicycleAgent) ? `<div class="run-customer">${order.customer}</div>` : ''}
  ${erpBanner}
  ${reviewBanner}
  <div class="pipeline-section-title">處理流程</div>
  <div class="pipeline-steps-container">${steps}</div>
</div>`;
}

function render() {
  const agent = AGENTS.find(a => a.id === state.sel);
  const orders = ordersOf(state.sel);
  const runId = (state.run && orders.find(o => o.id === state.run)) ? state.run : (orders[0] && orders[0].id);
  const order = orders.find(o => o.id === runId) || null;

  renderSidebar();
  renderHeader(agent);
  renderRunsList(orders, runId);
  renderPipeline(agent, order);
}

// ============================================================
// Event handlers
// ============================================================
function doLogout() {
  if (eventSource) { eventSource.close(); eventSource = null; }
  fetch('/logout', { method: 'POST' }).then(() => { window.location.href = '/login'; });
}

function toggleSidebar() {
  document.getElementById('sidebar').classList.toggle('collapsed');
}

function selectAgent(el) {
  const id = el.getAttribute('data-agent');
  const firstOrder = ordersOf(id)[0];
  state.sel = id;
  state.run = firstOrder ? firstOrder.id : null;
  render();
}

function selectRun(el) {
  state.run = el.getAttribute('data-run');
  render();
}

function approveRun(btn) {
  const id = btn.getAttribute('data-run');
  state.overrides[id] = 'done';
  showToast('success', '已核准建立', `訂單 ${id.split('-').slice(-2).join('-')} 已完成`);
  render();
}

function rejectRun(btn) {
  const id = btn.getAttribute('data-run');
  state.overrides[id] = 'queued';
  showToast('error', '已退回排隊', `訂單已重設為排隊中`);
  render();
}

// ============================================================
// Init
// ============================================================
async function init() {
  // 從伺服器注入的 meta 取得登入者資訊
  const meta = document.querySelector('meta[name="current-user"]');
  if (meta) {
    const username    = meta.getAttribute('content') || '';
    const displayName = meta.getAttribute('data-display') || username;
    const avatar      = document.getElementById('user-avatar');
    const nameEl      = document.getElementById('user-display-name');
    const unameEl     = document.getElementById('user-username');
    if (avatar)  avatar.textContent  = displayName.charAt(0);
    if (nameEl)  nameEl.textContent  = displayName;
    if (unameEl) unameEl.textContent = username;
  }
  await fetchRuns();
  render();
  connectSSE();
}
init();





/**
 * ERP 橋接伺服器 v2
 * - 啟動 python main.py --supplier <xxx>
 * - 透過 SSE (/api/logs) 串流 stdout 到前端
 */

const http = require('http');
const { spawn } = require('child_process');
const path = require('path');
const fs = require('fs');

// ============================================================
// ⚙️  設定區 - 使用相對路徑自動偵測，不再依賴特定使用者
// ============================================================
// 自動偵測可用的 Python 執行檔
function findPython() {
  const candidates = [
    path.join(process.env.USERPROFILE || 'C:\\Users\\default', 'AppData', 'Local', 'Programs', 'Python', 'Python313', 'python.exe'),
    path.join(process.env.USERPROFILE || 'C:\\Users\\default', 'AppData', 'Local', 'Programs', 'Python', 'Python312', 'python.exe'),
    path.join(process.env.USERPROFILE || 'C:\\Users\\default', 'AppData', 'Local', 'Programs', 'Python', 'Python311', 'python.exe'),
    path.join(process.env.USERPROFILE || 'C:\\Users\\default', 'AppData', 'Local', 'Programs', 'Python', 'Python310', 'python.exe'),
    'C:\\Python313\\python.exe',
    'C:\\Python312\\python.exe',
    'C:\\Python311\\python.exe',
    'C:\\Python310\\python.exe',
    'python',
  ];
  for (const p of candidates) {
    try {
      if (fs.existsSync(p)) return p;
    } catch (_) {}
  }
  return 'python'; // fallback
}
const CONFIG = {
  port: 3001,
  pythonPath: findPython(),
  erpDir: path.join(__dirname, '巨大訂單上傳ERP'),
  shipmentDir: path.join(__dirname, '巨大出貨上傳ERP'),
};
// ============================================================

const CORS_HEADERS = {
  'Access-Control-Allow-Origin': '*',
  'Access-Control-Allow-Methods': 'POST, GET, OPTIONS',
  'Access-Control-Allow-Headers': 'Content-Type',
};

// 全域狀態
let sseClients = [];
let currentProcess = null;
let logBuffer = [];        // 保留最近 1000 行供新連線補看
let processStatus = 'idle'; // idle | running | done | error

function respond(res, code, data) {
  res.writeHead(code, { ...CORS_HEADERS, 'Content-Type': 'application/json' });
  res.end(JSON.stringify(data));
}

/** 廣播一行 log 給所有 SSE 連線 */
function broadcast(text, type = 'log') {
  const msg = { time: new Date().toLocaleTimeString('zh-TW'), text, type };
  logBuffer.push(msg);
  if (logBuffer.length > 1000) logBuffer.shift();
  const payload = `data: ${JSON.stringify(msg)}\n\n`;
  sseClients.forEach(client => { try { client.write(payload); } catch (_) {} });
}

/** 廣播狀態變化 */
function broadcastStatus(status) {
  processStatus = status;
  const payload = `data: ${JSON.stringify({ type: 'status', status })}\n\n`;
  sseClients.forEach(client => { try { client.write(payload); } catch (_) {} });
}

const server = http.createServer((req, res) => {
  // CORS preflight
  if (req.method === 'OPTIONS') {
    res.writeHead(204, CORS_HEADERS);
    res.end();
    return;
  }

  // ── 健康檢查 ────────────────────────────────────────────────
  if (req.method === 'GET' && req.url === '/api/health') {
    respond(res, 200, { status: 'ok', processStatus, port: CONFIG.port });
    return;
  }

  // ── SSE Log 串流 ─────────────────────────────────────────────
  if (req.method === 'GET' && req.url === '/api/logs') {
    res.writeHead(200, {
      ...CORS_HEADERS,
      'Content-Type': 'text/event-stream',
      'Cache-Control': 'no-cache',
      'Connection': 'keep-alive',
    });

    // 新連線先補送已有的 log
    logBuffer.forEach(msg => {
      res.write(`data: ${JSON.stringify(msg)}\n\n`);
    });
    // 補送目前狀態
    res.write(`data: ${JSON.stringify({ type: 'status', status: processStatus })}\n\n`);

    sseClients.push(res);
    console.log(`[SSE] 新連線，目前共 ${sseClients.length} 個客戶端`);

    req.on('close', () => {
      sseClients = sseClients.filter(c => c !== res);
      console.log(`[SSE] 連線關閉，剩餘 ${sseClients.length} 個客戶端`);
    });
    return;
  }

  // ── 取得 SQLite 紀錄 ──────────────────────────────────────────
  if (req.method === 'GET' && req.url === '/api/runs') {
    const scriptPath = path.join(CONFIG.erpDir, 'get_runs.py');
    if (!fs.existsSync(scriptPath)) {
      respond(res, 200, { success: true, runs: [] });
      return;
    }
    const child = spawn(CONFIG.pythonPath, [scriptPath], { cwd: CONFIG.erpDir });
    let out = '';
    child.stdout.on('data', d => out += d);
    child.on('close', () => {
      try {
        const data = JSON.parse(out);
        respond(res, 200, { success: true, runs: data.runs, today_count: data.today_count });
      } catch (err) {
        respond(res, 200, { success: true, runs: [], today_count: 0 });
      }
    });
    return;
  }

  // ── 啟動 ERP ─────────────────────────────────────────────────
  if (req.method === 'POST' && req.url === '/api/launch-erp') {
    let body = '';
    req.on('data', chunk => body += chunk);
    req.on('end', () => {
      try {
        const { supplier } = JSON.parse(body || '{}');

        // 若已有程序在跑，先終止
        if (currentProcess) {
          currentProcess.kill();
          currentProcess = null;
        }

        const scriptPath = path.join(CONFIG.erpDir, 'main.py');

        if (!fs.existsSync(scriptPath)) {
          respond(res, 404, { success: false, message: `找不到 main.py:\n${scriptPath}` });
          return;
        }

        // 清除舊 log，開始新的執行
        logBuffer = [];
        broadcastStatus('running');

        const supplierLabel = supplier === 'long_cheng' ? '逢甲 (FCU)' : '派瑟士 (Praxis)';
        broadcast(`=== 開始執行 [${supplierLabel}] ===`, 'info');

        const args = [scriptPath, '--supplier', supplier || 'long_cheng'];

        currentProcess = spawn(CONFIG.pythonPath, args, {
          cwd: CONFIG.erpDir,
          env: {
            ...process.env,
            PYTHONIOENCODING: 'utf-8',
            PYTHONUNBUFFERED: '1',
          },
        });

        currentProcess.stdout.setEncoding('utf-8');
        currentProcess.stderr.setEncoding('utf-8');

        currentProcess.stdout.on('data', data => {
          data.split('\n').filter(l => l.trim()).forEach(line => {
            // 解析進度標記 [PROGRESS:N:status]
            const progressMatch = line.match(/\[PROGRESS:(\d+):(\w+)\]/);
            if (progressMatch) {
              const stepMsg = {
                type: 'step',
                step: parseInt(progressMatch[1]),
                status: progressMatch[2],
                time: new Date().toLocaleTimeString('zh-TW'),
              };
              const stepPayload = `data: ${JSON.stringify(stepMsg)}\n\n`;
              sseClients.forEach(c => { try { c.write(stepPayload); } catch(_) {} });
              // 清除標記後仍顯示其餘文字
              const cleanLine = line.replace(/\[PROGRESS:\d+:\w+\]/g, '').trim();
              if (cleanLine) broadcast(cleanLine, 'log');
              return;
            }
            // 一般 log 行
            const type = line.includes('[錯誤]') || line.includes('錯誤') ? 'error'
                       : line.includes('成功') || line.includes('完成') ? 'success'
                       : 'log';
            broadcast(line, type);
          });
        });

        currentProcess.stderr.on('data', data => {
          data.split('\n').filter(l => l.trim()).forEach(line => {
            broadcast(line, 'error');
          });
        });

        currentProcess.on('close', code => {
          const type = code === 0 ? 'done' : 'error';
          broadcast(`=== 程式結束 (exit ${code}) ===`, type);
          broadcastStatus(code === 0 ? 'done' : 'error');
          currentProcess = null;
          console.log(`[${new Date().toLocaleTimeString('zh-TW')}] 程序結束，exit code: ${code}`);
        });

        console.log(`[${new Date().toLocaleTimeString('zh-TW')}] 啟動 Python 程序: ${supplierLabel}`);
        respond(res, 200, { success: true, message: '啟動中', supplier, pid: currentProcess.pid });

      } catch (err) {
        respond(res, 400, { success: false, message: err.message });
      }
    });
    return;
  }

  // ── 啟動出貨單 ERP ──────────────────────────────────────────
  if (req.method === 'POST' && req.url === '/api/launch-shipment') {
    let body = '';
    req.on('data', chunk => body += chunk);
    req.on('end', () => {
      try {
        const { supplier, date_from, date_to } = JSON.parse(body || '{}');

        if (currentProcess) {
          currentProcess.kill();
          currentProcess = null;
        }

        const scriptPath = path.join(CONFIG.shipmentDir, 'main_shipment.py');

        if (!fs.existsSync(scriptPath)) {
          respond(res, 404, { success: false, message: `找不到 main_shipment.py:\n${scriptPath}` });
          return;
        }

        logBuffer = [];
        broadcastStatus('running');

        const supplierLabel = supplier === 'long_cheng' ? '逢甲 (FCU)' : '派瑟士 (Praxis)';
        const today = new Date().toLocaleDateString('zh-TW', { year:'numeric', month:'2-digit', day:'2-digit' }).replace(/\//g, '/');
        const resolvedDateFrom = date_from || today;
        const resolvedDateTo   = date_to   || today;
        broadcast(`=== 開始執行出貨單流程 [${supplierLabel}] 交期: ${resolvedDateFrom} ~ ${resolvedDateTo} ===`, 'info');

        const args = [scriptPath, '--supplier', supplier || 'long_cheng',
                      '--date_from', resolvedDateFrom, '--date_to', resolvedDateTo];

        currentProcess = spawn(CONFIG.pythonPath, args, {
          cwd: CONFIG.shipmentDir,
          env: {
            ...process.env,
            PYTHONIOENCODING: 'utf-8',
            PYTHONUNBUFFERED: '1',
          },
        });

        currentProcess.stdout.setEncoding('utf-8');
        currentProcess.stderr.setEncoding('utf-8');

        currentProcess.stdout.on('data', data => {
          data.split('\n').filter(l => l.trim()).forEach(line => {
            const progressMatch = line.match(/\[PROGRESS:(\d+):(\w+)\]/);
            if (progressMatch) {
              const stepMsg = {
                type: 'step',
                step: parseInt(progressMatch[1]),
                status: progressMatch[2],
                time: new Date().toLocaleTimeString('zh-TW'),
              };
              const stepPayload = `data: ${JSON.stringify(stepMsg)}\n\n`;
              sseClients.forEach(c => { try { c.write(stepPayload); } catch(_) {} });
              const cleanLine = line.replace(/\[PROGRESS:\d+:\w+\]/g, '').trim();
              if (cleanLine) broadcast(cleanLine, 'log');
              return;
            }
            const type = line.includes('[錯誤]') || line.includes('錯誤') ? 'error'
                       : line.includes('成功') || line.includes('完成') ? 'success'
                       : 'log';
            broadcast(line, type);
          });
        });

        currentProcess.stderr.on('data', data => {
          data.split('\n').filter(l => l.trim()).forEach(line => {
            broadcast(line, 'error');
          });
        });

        currentProcess.on('close', code => {
          const type = code === 0 ? 'done' : 'error';
          broadcast(`=== 程式結束 (exit ${code}) ===`, type);
          broadcastStatus(code === 0 ? 'done' : 'error');
          currentProcess = null;
          console.log(`[${new Date().toLocaleTimeString('zh-TW')}] 程序結束，exit code: ${code}`);
        });

        console.log(`[${new Date().toLocaleTimeString('zh-TW')}] 啟動 Python 程序: ${supplierLabel}`);
        respond(res, 200, { success: true, message: '啟動中', supplier, pid: currentProcess.pid });

      } catch (err) {
        respond(res, 400, { success: false, message: err.message });
      }
    });
    return;
  }

  // ── 停止 ERP ─────────────────────────────────────────────────
  if (req.method === 'POST' && req.url === '/api/stop-erp') {
    if (currentProcess) {
      currentProcess.kill();
      currentProcess = null;
      broadcast('=== 使用者手動停止 ===', 'warn');
      broadcastStatus('idle');
      respond(res, 200, { success: true, message: '已停止' });
    } else {
      respond(res, 200, { success: false, message: '目前沒有執行中的程序' });
    }
    return;
  }

  respond(res, 404, { success: false, message: '找不到此 API 路由' });
});

server.listen(CONFIG.port, '127.0.0.1', () => {
  console.log('');
  console.log('ERP 橋接伺服器 v2 已啟動');
  console.log(`http://127.0.0.1:${CONFIG.port}`);
  console.log(`Python : ${CONFIG.pythonPath}`);
  console.log(`ERP 目錄: ${CONFIG.erpDir}`);
  console.log('等待前端連線...');
  console.log('');
});

server.on('error', err => {
  if (err.code === 'EADDRINUSE') {
    console.error(`[錯誤] Port ${CONFIG.port} 已被佔用`);
  } else {
    console.error('[錯誤]', err.message);
  }
  process.exit(1);
});

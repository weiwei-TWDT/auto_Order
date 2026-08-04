from flask import Flask, Response, request, jsonify, send_from_directory
import subprocess
import os
import sqlite3
import json
from datetime import datetime
import queue
import threading
import re

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ERP_DIR = os.path.join(BASE_DIR, '巨大訂單上傳ERP')
SHIPMENT_DIR = os.path.join(BASE_DIR, '巨大出貨上傳ERP')
BICYCLE2_DIR = os.path.join(BASE_DIR, 'bicycle2訂單上傳ERP')
DB_PATH = os.path.join(ERP_DIR, 'runs.db')
SHIPMENT_DB_PATH = os.path.join(SHIPMENT_DIR, 'runs.db')
BICYCLE2_DB_PATH = os.path.join(BICYCLE2_DIR, 'runs.db')

BICYCLE2_UPLOAD_DIR = r'D:\bicycle2\訂單\PDF'

BICYCLE_DIR = os.path.join(BASE_DIR, 'bicycle訂單上傳ERP')
BICYCLE_DB_PATH = os.path.join(BICYCLE_DIR, 'runs.db')
BICYCLE_UPLOAD_DIR = r'D:\bicycle\訂單\PDF'


def init_bicycle2_db():
    """確保bicycle2的 execution_logs 資料表存在（bicycle2目前沒有獨立的建表腳本，於此自動建立）"""
    try:
        os.makedirs(BICYCLE2_DIR, exist_ok=True)
        conn = sqlite3.connect(BICYCLE2_DB_PATH)
        c = conn.cursor()
        c.execute("""
            CREATE TABLE IF NOT EXISTS execution_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_time TEXT,
                end_time TEXT,
                status TEXT,
                supplier TEXT,
                pdf_filename TEXT,
                client_ip TEXT
            )
        """)
        # 舊版 DB 若缺少 client_ip 欄位，自動補上（不影響既有資料）
        try:
            c.execute("ALTER TABLE execution_logs ADD COLUMN client_ip TEXT")
        except Exception:
            pass  # 欄位已存在，忽略
        conn.commit()
        conn.close()
    except Exception as e:
        print(f"[警告] 無法初始化bicycle2 runs.db：{e}")

def init_bicycle_db():
    """確保 bicycle 的 execution_logs 資料表存在"""
    try:
        os.makedirs(BICYCLE_DIR, exist_ok=True)
        conn = sqlite3.connect(BICYCLE_DB_PATH)
        c = conn.cursor()
        c.execute("""
            CREATE TABLE IF NOT EXISTS execution_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_time TEXT,
                end_time TEXT,
                status TEXT,
                supplier TEXT,
                pdf_filename TEXT,
                client_ip TEXT
            )
        """)
        try:
            c.execute("ALTER TABLE execution_logs ADD COLUMN client_ip TEXT")
        except Exception:
            pass
        conn.commit()
        conn.close()
    except Exception as e:
        print(f"[警告] 無法初始化 bicycle runs.db：{e}")

app = Flask(__name__, static_folder=BASE_DIR)

# 自動偵測 Python 執行檔路徑（不再依賴特定使用者）
def find_python():
    candidates = [
        os.path.join(os.environ.get('USERPROFILE', 'C:\\Users\\default'), 'AppData', 'Local', 'Programs', 'Python', 'Python313', 'python.exe'),
        os.path.join(os.environ.get('USERPROFILE', 'C:\\Users\\default'), 'AppData', 'Local', 'Programs', 'Python', 'Python312', 'python.exe'),
        os.path.join(os.environ.get('USERPROFILE', 'C:\\Users\\default'), 'AppData', 'Local', 'Programs', 'Python', 'Python311', 'python.exe'),
        os.path.join(os.environ.get('USERPROFILE', 'C:\\Users\\default'), 'AppData', 'Local', 'Programs', 'Python', 'Python310', 'python.exe'),
        'C:\\Python313\\python.exe',
        'C:\\Python312\\python.exe',
        'C:\\Python311\\python.exe',
        'C:\\Python310\\python.exe',
        'python',
    ]
    for p in candidates:
        if os.path.exists(p):
            return p
    return 'python'  # fallback

PYTHON_EXE = find_python()

sse_clients = []
log_buffer = [] # keep last 1000
current_process = None
current_process_type = 'upload'  # 'upload' / 'shipment' / 'bicycle2' / 'bicycle'
process_status = 'idle'
current_process_ip = None       # 記錄佔用中的來源 IP
process_lock = threading.Lock() # 防止多台電腦同時啟動

def get_current_time():
    # Helper to mimic the JS time format like 上午11:45:00
    t = datetime.now()
    period = "上午" if t.hour < 12 else "下午"
    h = t.hour if t.hour <= 12 else t.hour - 12
    if h == 0: h = 12
    return f"{period}{h:02d}:{t.minute:02d}:{t.second:02d}"

def broadcast(text, msg_type='log'):
    msg = { 'time': get_current_time(), 'text': text, 'type': msg_type }
    log_buffer.append(msg)
    if len(log_buffer) > 1000:
        log_buffer.pop(0)
    
    payload = f"data: {json.dumps(msg)}\n\n"
    for q in sse_clients:
        q.put(payload)

def broadcast_toast(toast_type, title, text):
    msg = {'type': 'toast', 'toast_type': toast_type, 'title': title, 'text': text}
    payload = f"data: {json.dumps(msg, ensure_ascii=False)}\n\n"
    for q in sse_clients:
        q.put(payload)

def broadcast_status(status):
    global process_status
    process_status = status
    payload = f"data: {json.dumps({'type': 'status', 'status': status})}\n\n"
    for q in sse_clients:
        q.put(payload)

def broadcast_step(step, status):
    msg = { 'type': 'step', 'step': int(step), 'status': status, 'time': get_current_time() }
    payload = f"data: {json.dumps(msg)}\n\n"
    for q in sse_clients:
        q.put(payload)

@app.route('/')
def index():
    with open(os.path.join(BASE_DIR, 'templates', 'index.html'), encoding='utf-8') as f:
        return f.read()

@app.route('/metrics')
def metrics_page():
    with open(os.path.join(BASE_DIR, 'templates', 'metrics.html'), encoding='utf-8') as f:
        return f.read()

@app.route('/<path:path>')
def serve_static(path):
    return send_from_directory(BASE_DIR, path)

@app.route('/api/logs')
def logs():
    def stream():
        q = queue.Queue()
        sse_clients.append(q)
        try:
            # Send initial buffer
            for msg in log_buffer:
                yield f"data: {json.dumps(msg)}\n\n"
            yield f"data: {json.dumps({'type': 'status', 'status': process_status})}\n\n"
            
            while True:
                yield q.get()
        except GeneratorExit:
            pass
        finally:
            if q in sse_clients:
                sse_clients.remove(q)
    return Response(stream(), mimetype='text/event-stream', headers={
        'Cache-Control': 'no-cache',
        'Connection': 'keep-alive'
    })

def format_duration(seconds):
    """將秒數轉換為可讀格式，例如 '52 秒' 或 '1 分 23 秒'"""
    if seconds is None:
        return '—'
    s = int(round(seconds))
    if s < 60:
        return f'{s} 秒'
    m = s // 60
    r = s % 60
    return f'{m} 分 {r:02d} 秒' if r > 0 else f'{m} 分'

def format_run_time(run_time_str):
    """若為今日只顯示 HH:MM；非今日顯示 M/D HH:MM"""
    try:
        rt = str(run_time_str or '')
        date_part, time_part = rt.split(' ', 1)
        hhmm = time_part[:5]
        if date_part == datetime.now().strftime('%Y-%m-%d'):
            return hhmm
        dt = datetime.strptime(date_part, '%Y-%m-%d')
        return f'{dt.month}/{dt.day} {hhmm}'
    except Exception:
        return str(run_time_str or '')[:5]

@app.route('/api/runs')
def get_runs():
    if not os.path.exists(DB_PATH):
        return jsonify({"success": True, "runs": [], "today_count": 0, "avg_duration": "—", "success_rate": 0, "review_count": 0})
    try:
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        c.execute("SELECT * FROM execution_logs ORDER BY id DESC LIMIT 50")
        rows = c.fetchall()

        c.execute("SELECT COUNT(*) as count FROM execution_logs WHERE date(run_time) = date('now', 'localtime')")
        today_count = c.fetchone()['count']

        c.execute("""
            SELECT AVG((julianday(end_time) - julianday(run_time)) * 86400) as avg_sec
            FROM execution_logs
            WHERE status = 'completed' AND end_time IS NOT NULL
        """)
        avg_row = c.fetchone()
        avg_sec = avg_row['avg_sec'] if avg_row and avg_row['avg_sec'] else None

        result = []
        for r in rows:
            time_str = format_run_time(r['run_time'])
            name = "逢甲 (FCU)"
            status_map = {'started': 'running', 'completed': 'done', 'error': 'error', 'cancelled': 'cancelled'}
            result.append([
                f"#UP-{r['id']}", name, "- 筆", time_str, status_map.get(r['status'], 'done'), ""
            ])
        conn.close()
        total = len(result)
        done_count = sum(1 for r in result if r[4] == 'done')
        success_rate = round(done_count / total * 100) if total else 0
        return jsonify({"success": True, "runs": result, "today_count": today_count, "avg_duration": format_duration(avg_sec), "success_rate": success_rate, "review_count": 0})
    except Exception as e:
        return jsonify({"success": True, "runs": [], "today_count": 0, "avg_duration": "—", "success_rate": 0, "review_count": 0})

def _mark_run_status(db_path, status):
    """將指定 DB 最後一筆 status='started' 的紀錄更新為指定狀態。"""
    if not os.path.exists(db_path):
        return
    try:
        conn = sqlite3.connect(db_path)
        c = conn.cursor()
        c.execute(
            "UPDATE execution_logs SET status=?, end_time=? WHERE id = "
            "(SELECT id FROM execution_logs WHERE status='started' ORDER BY id DESC LIMIT 1)",
            (status, datetime.now())
        )
        conn.commit()
        conn.close()
    except Exception:
        pass

def mark_last_run_error():
    _mark_run_status(DB_PATH, 'error')

def mark_last_run_cancelled():
    _mark_run_status(DB_PATH, 'cancelled')

def mark_last_shipment_run_error():
    _mark_run_status(SHIPMENT_DB_PATH, 'error')

def mark_last_shipment_run_cancelled():
    _mark_run_status(SHIPMENT_DB_PATH, 'cancelled')

def insert_bicycle2_run_start(supplier, pdf_filename, client_ip=None):
    """bicycle2啟動時寫入一筆 status='started' 的執行紀錄，回傳新紀錄 id"""
    try:
        conn = sqlite3.connect(BICYCLE2_DB_PATH)
        c = conn.cursor()
        c.execute(
            "INSERT INTO execution_logs (run_time, end_time, status, supplier, pdf_filename, client_ip) "
            "VALUES (?, NULL, 'started', ?, ?, ?)",
            (datetime.now(), supplier, pdf_filename, client_ip)
        )
        conn.commit()
        new_id = c.lastrowid
        conn.close()
        return new_id
    except Exception as e:
        print(f"[警告] 寫入bicycle2執行紀錄失敗：{e}")
        return None

def mark_last_bicycle2_run_finished(status):
    """將bicycle2 DB 中最後一筆 status='started' 的紀錄標記為完成狀態，並寫入 end_time
    status 傳入 'completed' 或 'error'"""
    if not os.path.exists(BICYCLE2_DB_PATH):
        return
    try:
        conn = sqlite3.connect(BICYCLE2_DB_PATH)
        c = conn.cursor()
        c.execute(
            "UPDATE execution_logs SET status=?, end_time=? WHERE id = "
            "(SELECT id FROM execution_logs WHERE status='started' ORDER BY id DESC LIMIT 1)",
            (status, datetime.now())
        )
        conn.commit()
        conn.close()
    except Exception:
        pass

def mark_last_bicycle2_run_error():
    mark_last_bicycle2_run_finished('error')

def mark_last_bicycle2_run_cancelled():
    mark_last_bicycle2_run_finished('cancelled')

def insert_bicycle_run_start(supplier, pdf_filename, client_ip=None):
    """bicycle 啟動時寫入一筆 status='started' 的執行紀錄，回傳新紀錄 id"""
    try:
        conn = sqlite3.connect(BICYCLE_DB_PATH)
        c = conn.cursor()
        c.execute(
            "INSERT INTO execution_logs (run_time, end_time, status, supplier, pdf_filename, client_ip) "
            "VALUES (?, NULL, 'started', ?, ?, ?)",
            (datetime.now(), supplier, pdf_filename, client_ip)
        )
        conn.commit()
        new_id = c.lastrowid
        conn.close()
        return new_id
    except Exception as e:
        print(f"[警告] 寫入 bicycle 執行紀錄失敗：{e}")
        return None

def mark_last_bicycle_run_finished(status):
    """將 bicycle DB 中最後一筆 status='started' 的紀錄標記為完成狀態"""
    if not os.path.exists(BICYCLE_DB_PATH):
        return
    try:
        conn = sqlite3.connect(BICYCLE_DB_PATH)
        c = conn.cursor()
        c.execute(
            "UPDATE execution_logs SET status=?, end_time=? WHERE id = "
            "(SELECT id FROM execution_logs WHERE status='started' ORDER BY id DESC LIMIT 1)",
            (status, datetime.now())
        )
        conn.commit()
        conn.close()
    except Exception:
        pass

def mark_last_bicycle_run_error():
    mark_last_bicycle_run_finished('error')

def mark_last_bicycle_run_cancelled():
    mark_last_bicycle_run_finished('cancelled')

def process_reader(proc):
    global current_process
    while True:
        line = proc.stdout.readline()
        if not line and proc.poll() is not None:
            break
        if line:
            line = line.strip()
            if line.startswith('[MISSING_BRANDS_ERROR]'):
                toast_text = line[len('[MISSING_BRANDS_ERROR]'):].strip()
                broadcast_toast('error', '客戶料號缺少品牌名稱對應', toast_text)
                continue
            match = re.search(r'\[PROGRESS:(\d+):(\w+)\]', line)
            if match:
                broadcast_step(match.group(1), match.group(2))
                clean_line = re.sub(r'\[PROGRESS:\d+:\w+\]', '', line).strip()
                if clean_line:
                    broadcast(clean_line, 'log')
            else:
                msg_type = 'error' if '[錯誤]' in line or '錯誤' in line else ('success' if '成功' in line or '完成' in line else 'log')
                broadcast(line, msg_type)
    
    code = proc.poll()
    if code != 0:
        if current_process_type == 'shipment':
            mark_last_shipment_run_error()
        elif current_process_type == 'upload':
            mark_last_run_error()
        elif current_process_type == 'bicycle2':
            mark_last_bicycle2_run_finished('error')
        elif current_process_type == 'bicycle':
            mark_last_bicycle_run_finished('error')
    else:
        if current_process_type == 'bicycle2':
            mark_last_bicycle2_run_finished('completed')
        elif current_process_type == 'bicycle':
            mark_last_bicycle_run_finished('completed')
    msg_type = 'done' if code == 0 else 'error'
    broadcast(f"=== 程式結束 (exit {code}) ===", msg_type)
    broadcast_status(msg_type)
    current_process = None

@app.route('/api/launch-erp', methods=['POST'])
def launch_erp():
    global current_process, log_buffer, current_process_type, current_process_ip

    data = request.json or {}
    supplier = data.get('supplier', 'long_cheng')
    caller_ip = request.headers.get('X-Forwarded-For', request.remote_addr) or '未知'

    script_path = os.path.join(ERP_DIR, 'main.py')
    if not os.path.exists(script_path):
        return jsonify({"success": False, "message": f"找不到 main.py:\n{script_path}"}), 404

    env = os.environ.copy()
    env['PYTHONUNBUFFERED'] = '1'
    env['PYTHONIOENCODING'] = 'utf-8'
    supplier_label = '逢甲 (FCU)'

    with process_lock:
        if current_process and current_process.poll() is None:
            return jsonify({"success": False, "message": f"目前已有自動化流程執行中（來源：{current_process_ip}），請等待結束後再試。"}), 409
        log_buffer.clear()
        current_process_type = 'upload'
        current_process_ip = caller_ip
        current_process = subprocess.Popen(
            [PYTHON_EXE, '-u', script_path, '--supplier', supplier, '--client_ip', caller_ip],
            cwd=ERP_DIR,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding='utf-8',
            errors='replace',
            bufsize=1,
            env=env
        )

    broadcast_status('running')
    broadcast(f"=== 開始執行 [{supplier_label}] ===", 'info')
    threading.Thread(target=process_reader, args=(current_process,), daemon=True).start()
    return jsonify({"success": True, "message": "啟動中", "supplier": supplier, "pid": current_process.pid})

@app.route('/api/shipment-runs')
def get_shipment_runs():
    if not os.path.exists(SHIPMENT_DB_PATH):
        return jsonify({"success": True, "runs": [], "today_count": 0, "avg_duration": "—", "success_rate": 0, "review_count": 0})
    try:
        conn = sqlite3.connect(SHIPMENT_DB_PATH)
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        c.execute("SELECT * FROM execution_logs ORDER BY id DESC LIMIT 50")
        rows = c.fetchall()
        c.execute("SELECT COUNT(*) as count FROM execution_logs WHERE date(run_time) = date('now', 'localtime')")
        today_count = c.fetchone()['count']
        c.execute("""
            SELECT AVG((julianday(end_time) - julianday(run_time)) * 86400) as avg_sec
            FROM execution_logs
            WHERE status = 'completed' AND end_time IS NOT NULL
        """)
        avg_row = c.fetchone()
        avg_sec = avg_row['avg_sec'] if avg_row and avg_row['avg_sec'] else None
        result = []
        for r in rows:
            time_str = format_run_time(r['run_time'])
            name = "逢甲 (FCU)"
            status_map = {'started': 'running', 'completed': 'done', 'error': 'error', 'cancelled': 'cancelled'}
            result.append([
                f"#SH-{r['id']}", name, "-", time_str, status_map.get(r['status'], 'done'), ""
            ])
        conn.close()
        total = len(result)
        done_count = sum(1 for r in result if r[4] == 'done')
        success_rate = round(done_count / total * 100) if total else 0
        return jsonify({"success": True, "runs": result, "today_count": today_count, "avg_duration": format_duration(avg_sec), "success_rate": success_rate, "review_count": 0})
    except Exception as e:
        return jsonify({"success": True, "runs": [], "today_count": 0, "avg_duration": "—", "success_rate": 0, "review_count": 0})

@app.route('/api/launch-shipment', methods=['POST'])
def launch_shipment():
    global current_process, log_buffer, current_process_type, current_process_ip

    data = request.json or {}
    supplier   = data.get('supplier', 'long_cheng')
    date_from  = data.get('date_from', '')
    date_to    = data.get('date_to',   '')
    caller_ip  = request.headers.get('X-Forwarded-For', request.remote_addr) or '未知'

    script_path = os.path.join(SHIPMENT_DIR, 'main_shipment.py')
    if not os.path.exists(script_path):
        return jsonify({"success": False, "message": f"找不到 main_shipment.py:\n{script_path}"}), 404

    env = os.environ.copy()
    env['PYTHONUNBUFFERED'] = '1'
    env['PYTHONIOENCODING'] = 'utf-8'
    supplier_label = '逢甲 (FCU)'

    with process_lock:
        if current_process and current_process.poll() is None:
            return jsonify({"success": False, "message": f"目前已有自動化流程執行中（來源：{current_process_ip}），請等待結束後再試。"}), 409
        log_buffer.clear()
        current_process_type = 'shipment'
        current_process_ip = caller_ip
        current_process = subprocess.Popen(
            [PYTHON_EXE, '-u', script_path,
             '--supplier', supplier,
             '--date_from', date_from,
             '--date_to',   date_to,
             '--client_ip', caller_ip],
            cwd=SHIPMENT_DIR,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding='utf-8',
            errors='replace',
            bufsize=1,
            env=env
        )

    broadcast_status('running')
    broadcast(f"=== 開始執行出貨單流程 [{supplier_label}] 交期: {date_from} ~ {date_to} ===", 'info')
    threading.Thread(target=process_reader, args=(current_process,), daemon=True).start()
    return jsonify({"success": True, "message": "啟動中", "supplier": supplier, "pid": current_process.pid})

@app.route('/api/upload-bicycle2-pdf', methods=['POST'])
def upload_bicycle2_pdf():
    """
    接收使用者上傳的採購單 PDF，存到本機 D:\bicycle2\訂單\PDF。
    回傳存檔後的絕對路徑，供前端接著呼叫 /api/launch-bicycle2 使用。
    """
    if 'file' not in request.files:
        return jsonify({"success": False, "message": "未收到檔案"}), 400

    f = request.files['file']
    if not f.filename:
        return jsonify({"success": False, "message": "檔名為空"}), 400

    if not f.filename.lower().endswith('.pdf'):
        return jsonify({"success": False, "message": "僅接受 PDF 檔案"}), 400

    try:
        os.makedirs(BICYCLE2_UPLOAD_DIR, exist_ok=True)
    except Exception as e:
        return jsonify({"success": False, "message": f"無法建立暫存資料夾：{e}"}), 500

    safe_name = re.sub(r'[\\/:*?"<>|]', '_', f.filename)
    saved_path = os.path.join(BICYCLE2_UPLOAD_DIR, safe_name)

    try:
        f.save(saved_path)
    except Exception as e:
        return jsonify({"success": False, "message": f"存檔失敗：{e}"}), 500

    return jsonify({"success": True, "message": "上傳成功", "pdf_path": saved_path, "filename": f.filename})


@app.route('/api/bicycle2-runs')
def get_bicycle2_runs():
    if not os.path.exists(BICYCLE2_DB_PATH):
        return jsonify({"success": True, "runs": [], "today_count": 0, "avg_duration": "—", "success_rate": 0, "review_count": 0})
    try:
        conn = sqlite3.connect(BICYCLE2_DB_PATH)
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        c.execute("SELECT * FROM execution_logs ORDER BY id DESC LIMIT 50")
        rows = c.fetchall()

        c.execute("SELECT COUNT(*) as count FROM execution_logs WHERE date(run_time) = date('now', 'localtime')")
        today_count = c.fetchone()['count']

        c.execute("""
            SELECT AVG((julianday(end_time) - julianday(run_time)) * 86400) as avg_sec
            FROM execution_logs
            WHERE status = 'completed' AND end_time IS NOT NULL
        """)
        avg_row = c.fetchone()
        avg_sec = avg_row['avg_sec'] if avg_row and avg_row['avg_sec'] else None

        result = []
        for r in rows:
            time_str = format_run_time(r['run_time'])
            name = "逢甲 (FCU)"
            customer = r['pdf_filename'] or name
            status_map = {'started': 'running', 'completed': 'done', 'error': 'error', 'cancelled': 'cancelled'}
            result.append([
                f"#YH-{r['id']}", customer, "-", time_str, status_map.get(r['status'], 'done'), "", name
            ])
        conn.close()
        total = len(result)
        done_count = sum(1 for r in result if r[4] == 'done')
        success_rate = round(done_count / total * 100) if total else 0
        return jsonify({
            "success":      True,
            "runs":         result,
            "today_count":  today_count,
            "avg_duration": format_duration(avg_sec),
            "success_rate": success_rate,
            "review_count": 0,   # bicycle2無人工審核流程
        })
    except Exception as e:
        return jsonify({"success": True, "runs": [], "today_count": 0, "avg_duration": "—", "success_rate": 0, "review_count": 0})

@app.route('/api/launch-bicycle2', methods=['POST'])
def launch_bicycle2():
    """
    啟動bicycle2訂單自動化上傳：呼叫 bicycle2_automation.py 的 CLI 模式，
    傳入剛上傳的 PDF 路徑。輸出的 [PROGRESS:N:status] 透過既有的
    process_reader / SSE 機制即時傳給前端。
    """
    global current_process, log_buffer, current_process_type, current_process_ip

    data = request.json or {}
    pdf_path = data.get('pdf_path', '')
    supplier = 'fcu'
    customer = data.get('customer', 'hk')       # 'hk'=bicycle2(HK) / 'tw'=bicycle2(TW)
    caller_ip = request.headers.get('X-Forwarded-For', request.remote_addr) or '未知'

    if customer not in ('hk', 'tw'):
        customer = 'hk'

    if not pdf_path:
        return jsonify({"success": False, "message": "缺少 pdf_path 參數，請先呼叫 /api/upload-bicycle2-pdf 上傳檔案"}), 400

    if not os.path.isfile(pdf_path):
        return jsonify({"success": False, "message": f"找不到 PDF 檔案：{pdf_path}"}), 404

    script_path = os.path.join(BICYCLE2_DIR, 'bicycle2_automation.py')
    if not os.path.exists(script_path):
        return jsonify({"success": False, "message": f"找不到 bicycle2_automation.py:\n{script_path}"}), 404

    env = os.environ.copy()
    env['PYTHONUNBUFFERED'] = '1'
    env['PYTHONIOENCODING'] = 'utf-8'
    supplier_label = '逢甲 (FCU)'
    customer_label = 'bicycle2(HK)' if customer == 'hk' else 'bicycle2(TW)'
    pdf_filename = os.path.basename(pdf_path)

    with process_lock:
        if current_process and current_process.poll() is None:
            return jsonify({"success": False, "message": f"目前已有自動化流程執行中（來源：{current_process_ip}），請等待結束後再試。"}), 409
        log_buffer.clear()
        current_process_type = 'bicycle2'
        current_process_ip = caller_ip
        current_process = subprocess.Popen(
            [PYTHON_EXE, '-u', script_path, pdf_path, '--supplier', supplier, '--customer', customer],
            cwd=BICYCLE2_DIR,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding='utf-8',
            errors='replace',
            bufsize=1,
            env=env
        )

    broadcast_status('running')
    broadcast(f"=== 開始執行bicycle2訂單自動化上傳 [{customer_label} / {supplier_label}]：{pdf_filename} ===", 'info')
    broadcast(f"執行來源 IP：{caller_ip}", 'log')
    insert_bicycle2_run_start(supplier, pdf_filename, caller_ip)
    threading.Thread(target=process_reader, args=(current_process,), daemon=True).start()
    return jsonify({"success": True, "message": "啟動中", "pdf_path": pdf_path, "supplier": supplier, "customer": customer, "pid": current_process.pid})


@app.route('/api/upload-bicycle-pdf', methods=['POST'])
def upload_bicycle_pdf():
    """
    接收使用者上傳的 bicycle 採購單 PDF，存到本機 D:\bicycle\訂單\PDF。
    """
    if 'file' not in request.files:
        return jsonify({"success": False, "message": "未收到檔案"}), 400
    f = request.files['file']
    if not f.filename:
        return jsonify({"success": False, "message": "檔名為空"}), 400
    if not f.filename.lower().endswith('.pdf'):
        return jsonify({"success": False, "message": "僅接受 PDF 檔案"}), 400
    try:
        os.makedirs(BICYCLE_UPLOAD_DIR, exist_ok=True)
    except Exception as e:
        return jsonify({"success": False, "message": f"無法建立暫存資料夾：{e}"}), 500
    safe_name = re.sub(r'[\\/:*?"<>|]', '_', f.filename)
    saved_path = os.path.join(BICYCLE_UPLOAD_DIR, safe_name)
    try:
        f.save(saved_path)
    except Exception as e:
        return jsonify({"success": False, "message": f"存檔失敗：{e}"}), 500
    return jsonify({"success": True, "message": "上傳成功", "pdf_path": saved_path, "filename": f.filename})


@app.route('/api/bicycle-runs')
def get_bicycle_runs():
    if not os.path.exists(BICYCLE_DB_PATH):
        return jsonify({"success": True, "runs": [], "today_count": 0, "avg_duration": "—", "success_rate": 0, "review_count": 0})
    try:
        conn = sqlite3.connect(BICYCLE_DB_PATH)
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        c.execute("SELECT * FROM execution_logs ORDER BY id DESC LIMIT 50")
        rows = c.fetchall()
        c.execute("SELECT COUNT(*) as count FROM execution_logs WHERE date(run_time) = date('now', 'localtime')")
        today_count = c.fetchone()['count']
        c.execute("""
            SELECT AVG((julianday(end_time) - julianday(run_time)) * 86400) as avg_sec
            FROM execution_logs
            WHERE status = 'completed' AND end_time IS NOT NULL
        """)
        avg_row = c.fetchone()
        avg_sec = avg_row['avg_sec'] if avg_row and avg_row['avg_sec'] else None
        result = []
        for r in rows:
            time_str = format_run_time(r['run_time'])
            name = "逢甲 (FCU)"
            customer = r['pdf_filename'] or name
            status_map = {'started': 'running', 'completed': 'done', 'error': 'error', 'cancelled': 'cancelled'}
            result.append([
                f"#TK-{r['id']}", customer, "-", time_str, status_map.get(r['status'], 'done'), "", name
            ])
        conn.close()
        total = len(result)
        done_count = sum(1 for r in result if r[4] == 'done')
        success_rate = round(done_count / total * 100) if total else 0
        return jsonify({
            "success":      True,
            "runs":         result,
            "today_count":  today_count,
            "avg_duration": format_duration(avg_sec),
            "success_rate": success_rate,
            "review_count": 0,
        })
    except Exception as e:
        return jsonify({"success": True, "runs": [], "today_count": 0, "avg_duration": "—", "success_rate": 0, "review_count": 0})


@app.route('/api/launch-bicycle', methods=['POST'])
def launch_bicycle():
    """啟動 bicycle 訂單自動化上傳：呼叫 bicycle_automation.py CLI 模式"""
    global current_process, log_buffer, current_process_type, current_process_ip

    data = request.json or {}
    pdf_path = data.get('pdf_path', '')
    supplier = data.get('supplier', 'fcu')
    customer = data.get('customer', 'bicycle')
    caller_ip = request.headers.get('X-Forwarded-For', request.remote_addr) or '未知'

    if customer not in ('bicycle', 'diamant'):
        customer = 'bicycle'

    if not pdf_path:
        return jsonify({"success": False, "message": "缺少 pdf_path 參數，請先呼叫 /api/upload-bicycle-pdf 上傳檔案"}), 400
    if not os.path.isfile(pdf_path):
        return jsonify({"success": False, "message": f"找不到 PDF 檔案：{pdf_path}"}), 404

    script_path = os.path.join(BICYCLE_DIR, 'bicycle_automation.py')
    if not os.path.exists(script_path):
        return jsonify({"success": False, "message": f"找不到 bicycle_automation.py:\n{script_path}"}), 404

    env = os.environ.copy()
    env['PYTHONUNBUFFERED'] = '1'
    env['PYTHONIOENCODING'] = 'utf-8'
    supplier_label = '逢甲 (FCU)'
    pdf_filename = os.path.basename(pdf_path)

    with process_lock:
        if current_process and current_process.poll() is None:
            return jsonify({"success": False, "message": f"目前已有自動化流程執行中（來源：{current_process_ip}），請等待結束後再試。"}), 409
        log_buffer.clear()
        current_process_type = 'bicycle'
        current_process_ip = caller_ip
        current_process = subprocess.Popen(
            [PYTHON_EXE, '-u', script_path, pdf_path, '--supplier', supplier, '--customer', customer],
            cwd=BICYCLE_DIR,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding='utf-8',
            errors='replace',
            bufsize=1,
            env=env
        )

    broadcast_status('running')
    broadcast(f"=== 開始執行 bicycle 訂單自動化上傳 [{supplier_label}]：{pdf_filename} ===", 'info')
    broadcast(f"執行來源 IP：{caller_ip}", 'log')
    insert_bicycle_run_start(supplier, pdf_filename, caller_ip)
    threading.Thread(target=process_reader, args=(current_process,), daemon=True).start()
    return jsonify({"success": True, "message": "啟動中", "pdf_path": pdf_path, "supplier": supplier, "pid": current_process.pid})


@app.route('/api/stop-erp', methods=['POST'])
def stop_erp():
    global current_process
    if current_process:
        current_process.terminate()
        current_process = None
        if current_process_type == 'shipment':
            mark_last_shipment_run_cancelled()
        elif current_process_type == 'upload':
            mark_last_run_cancelled()
        elif current_process_type == 'bicycle2':
            mark_last_bicycle2_run_cancelled()
        elif current_process_type == 'bicycle':
            mark_last_bicycle_run_cancelled()
        broadcast("=== 使用者手動停止 ===", 'warn')
        broadcast_status('idle')
        return jsonify({"success": True, "message": "已停止"})
    return jsonify({"success": False, "message": "目前沒有執行中的程序"})


if __name__ == '__main__':
    init_bicycle2_db()
    init_bicycle_db()
    # 關閉 Windows 前景視窗鎖定，讓子程序（ERP 自動化腳本）可直接呼叫
    # SetForegroundWindow()，避免登入視窗卡在背景需人工點擊才能繼續。
    try:
        import ctypes
        # SPI_SETFOREGROUNDLOCKTIMEOUT = 0x2001，timeout 設為 0 ms = 立即解鎖
        ctypes.windll.user32.SystemParametersInfoW(0x2001, 0, ctypes.c_void_p(0), 0x03)
        print("[啟動] 已關閉 Windows 前景視窗鎖定（ForegroundLockTimeout = 0）")
    except Exception as e:
        print(f"[警告] 無法設定 ForegroundLockTimeout：{e}")
    print("Flask Server 啟動於 http://0.0.0.0:3001 (允許外部連線)")
    app.run(host='0.0.0.0', port=3001, debug=False, threaded=True)

"""
bicycle 訂單自動化上傳
依賴：pip install pymupdf pytesseract openpyxl pillow
Tesseract OCR 需另行安裝（圖片型 PDF 才需要）

支援兩種執行模式：
  1. GUI 模式（預設）：不帶參數執行，跳出 tkinter 視窗
  2. CLI 模式：python bicycle_automation.py <pdf路徑> [--out_dir ...] [--tess_path ...]
     供伺服器端（如 Flask app.py）以子行程方式呼叫，不需要顯示器/GUI 環境。
"""

import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
import re, os, io, sys, time
from datetime import datetime

# ── Windows 上 stdout 預設編碼為 cp950（Big5），會導致 app.py 的
#    subprocess 讀取時發生 UnicodeDecodeError。強制改為 UTF-8。
if sys.stdout.encoding and sys.stdout.encoding.lower() not in ('utf-8', 'utf8'):
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass

# ── tkinter 安全載入
try:
    import tkinter as tk
    from tkinter import filedialog, messagebox
    _TKINTER_AVAILABLE = True
except Exception:
    tk = None
    filedialog = None
    messagebox = None
    _TKINTER_AVAILABLE = False

# ─── Fixed values ──────────────────────────────────────────────────────────────

BRAND_NAME  = "002"        # 品牌代號
SALES_TYPE  = "2"          # 1=內銷 2=外銷

CUSTOMER_CONFIG = {
    "bicycle": "TC014005",
    "diamant": "TC387002",
}

# Excel 固定輸出路徑（網路共用資料夾）
NETWORK_OUTPUT_DIR = r"D:\bicycle\訂單\EXCEL"

# ERP 自動化相關設定
ERP_CONFIG_NAME = "config.ini"

# ─── 供應商設定對照表 ─────────────────────────────────────────────────────────────
SUPPLIER_CONFIG = {
    "fcu": {
        "label":       "逢甲 (FCU)",
        "plant":       "022",
        "upload_mode": "general",
        "order_type":  "220",
    },
}

# ─── Tesseract 路徑自動偵測 ────────────────────────────────────────────────────

def find_tesseract() -> str:
    import shutil
    candidates = [
        r"C:\Program Files\Tesseract-OCR\tesseract.exe",
        r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
        r"C:\Users\{}\AppData\Local\Programs\Tesseract-OCR\tesseract.exe".format(
            os.environ.get("USERNAME", "")),
    ]
    for p in candidates:
        if os.path.isfile(p):
            return p
    return shutil.which("tesseract") or ""

def setup_tesseract(custom_path: str = ""):
    import pytesseract
    path = custom_path.strip() or find_tesseract()
    if path:
        pytesseract.pytesseract.tesseract_cmd = path
    try:
        pytesseract.get_tesseract_version()
    except Exception:
        raise RuntimeError(
            "找不到 Tesseract！\n\n"
            "請先安裝：https://github.com/UB-Mannheim/tesseract/wiki\n"
            "安裝後若仍出錯，請在「Tesseract 路徑」欄位手動填入完整路徑，例如：\n"
            r"C:\Program Files\Tesseract-OCR\tesseract.exe"
        )

# ─── PDF text extraction ───────────────────────────────────────────────────────

def extract_text_from_pdf(pdf_path: str, tess_path: str = "") -> tuple[str, str]:
    """
    回傳 (text, mode)
    mode = 'native'（原生文字層）或 'ocr'（圖片掃描）

    對表格型 PDF 使用 words 模式：抓取每個 word 的 (x, y) 座標，
    依 Y 座標（容差 6pt）分組後按 X 排序重組為行文字，
    確保同一視覺列的各欄位合併成單一字串，regex 才能正確匹配。
    """
    import fitz

    doc = fitz.open(pdf_path)
    all_lines = []
    has_native = False

    for page in doc:
        words = page.get_text("words")  # [(x0, y0, x1, y1, "word", block, line, word_no), ...]
        if not words:
            continue
        has_native = True

        # 按 Y 座標分群（同一視覺行的 word 其 y0 差距 ≤ 10pt）
        rows: dict[float, list] = {}
        for w in words:
            y = w[1]
            matched = next((ry for ry in rows if abs(ry - y) <= 10), None)
            if matched is None:
                matched = y
                rows[matched] = []
            rows[matched].append(w)

        for ry in sorted(rows):
            row_words = sorted(rows[ry], key=lambda w: w[0])   # 依 X 排序
            all_lines.append(" ".join(w[4] for w in row_words))

    if has_native:
        return "\n".join(all_lines), "native"

    # 圖片型 → OCR
    setup_tesseract(tess_path)
    import pytesseract
    from PIL import Image

    parts = []
    for page in doc:
        mat = fitz.Matrix(200 / 72, 200 / 72)
        pix = page.get_pixmap(matrix=mat)
        img = Image.open(io.BytesIO(pix.tobytes("png")))
        parts.append(pytesseract.image_to_string(img, lang="chi_sim+eng"))
    return "\n".join(parts), "ocr"


# ─── Parsing ───────────────────────────────────────────────────────────────────
# Trek PDF 格式（原生文字型）：
#   Header: Line | Item Number | Supplier Item # | Description | Rev | Ship Date | Ordered | UOM | Unit Price | Extended Price
#   行格式: 1.000  5286170  EC-FZA-165C  CRK PRX CRB DOM+SLR TQ 165  0  05/01/26  1  EA  90.1200  90.12
#   - 行號格式固定為 X.000（小數點後三位）
#   - Trek Item Number = 純數字（客戶料號）
#   - 交貨日期格式 MM/DD/YY（兩位年份）
#   - UOM 固定為 EA

def _make_item_pat(date_digits: str = r'\d{2}') -> re.Pattern:
    """建立行項目 regex。date_digits 控制年份位數（預設兩位）。"""
    return re.compile(
        r'(\d+[.,]\d{3})\s+'                            # 行號 e.g. 1.000（Trek）或 10,000（Diamant）
        r'(\d+)\s+'                                      # Trek Item Number（純數字）
        r'.+'                                            # 供應商料號、說明、版本號（greedy）
        r'(\d{2}/\d{2}/' + date_digits + r')\s+'        # 交貨日期 DD/MM/YY、MM/DD/YY 或四位年
        r'(\d+)\s+EA\b'                                  # 數量 + EA
    )

_PAT_2Y = _make_item_pat(r'\d{2}')    # MM/DD/YY
_PAT_4Y = _make_item_pat(r'\d{4}')   # MM/DD/YYYY


def _try_parse_line(line: str, fmt: str = 'MM/DD') -> dict | None:
    """嘗試用兩位或四位年份解析單一行。fmt: 'MM/DD' 或 'DD/MM'"""
    for pat in (_PAT_2Y, _PAT_4Y):
        m = pat.search(line)
        if m:
            return {
                "seq":           str(int(float(m.group(1).replace(',', '.')))),
                "part_no":       m.group(2),
                "delivery_date": _parse_date(m.group(3), fmt),
                "qty":           m.group(4),
            }
    return None


def _parse_items_native(lines: list[str], fmt: str = 'MM/DD') -> list[dict]:
    """Trek 採購單原生文字解析。"""
    items = []
    for line in lines:
        item = _try_parse_line(line, fmt)
        if item:
            items.append(item)
    return items


# ── date helper ────────────────────────────────────────────────────────────────
_DATE_RE = re.compile(r'\b(\d{2}/\d{2}/\d{2,4})\b')

def _detect_date_fmt(lines: list[str]) -> str:
    """若 PDF 明確標示 (DD/MM 格式，回傳 'DD/MM'；否則預設 'MM/DD'（Trek 格式）。"""
    for line in lines:
        if re.search(r'\(DD/MM', line, re.IGNORECASE):
            return 'DD/MM'
    return 'MM/DD'

def _parse_date(s: str, fmt: str = 'MM/DD') -> str:
    """依 fmt 解析日期字串 → 'YYYY-MM-DD'。
    fmt='MM/DD'：MM/DD/YY 或 MM/DD/YYYY（Trek 格式）
    fmt='DD/MM'：DD/MM/YY 或 DD/MM/YYYY（Diamant 德式格式）
    """
    parts = s.split('/')
    if fmt == 'DD/MM':
        dd, mm = parts[0], parts[1]
    else:
        mm, dd = parts[0], parts[1]
    yy = parts[2][-2:]
    return f"20{yy}-{mm}-{dd}"


def _parse_items_two_pass(lines: list[str], fmt: str = 'MM/DD') -> list[dict]:
    """
    備用解析：PDF 行號/料號 與 日期/數量 分在不同文字行時使用。
    第一趟收集 (line_index, seq, part_no)；
    第二趟收集 (line_index, date, qty)；
    按 line_index 順序配對。
    fmt: 'MM/DD' 或 'DD/MM'
    """
    # 行號接受 1.000（Trek）或 10,000（Diamant）兩種格式
    hdr_pat = re.compile(r'^\s*(\d+[.,]\d{3})\s+(\d+)\s')
    det_pat = re.compile(r'(\d{2}/\d{2}/\d{2,4})\s+(\d+)\s+EA\b')

    headers, details = [], []
    for i, line in enumerate(lines):
        hm = hdr_pat.match(line)
        if hm:
            headers.append((i, hm.group(1), hm.group(2)))
        dm = det_pat.search(line)
        if dm and not hm:   # 不重複計入已匹配行號的行
            details.append((i, _parse_date(dm.group(1), fmt), dm.group(2)))

    items = []
    di = 0
    for hi, seq, part_no in headers:
        while di < len(details) and details[di][0] <= hi:
            di += 1
        if di < len(details):
            _, date_str, qty = details[di]
            items.append({
                "seq":           str(int(float(seq.replace(',', '.')))),
                "part_no":       part_no,
                "delivery_date": date_str,
                "qty":           qty,
            })
            di += 1
    return items


# ── PO / date label patterns ───────────────────────────────────────────────────
_PO_LABEL = re.compile(
    r'(?:Order\s+Number|Purchase\s+Order\s*No\.?|Bestellnummer)',
    re.IGNORECASE
)
_DATE_LABEL = re.compile(
    r'\b(?:Ordered|Order\s+Date)\b',
    re.IGNORECASE
)


def parse_pdf(pdf_path: str, tess_path: str = "") -> dict:
    """解析 Trek / Diamant 採購單 PDF，回傳結構化資料。"""
    data = {"po_number": "", "order_date": "", "items": [], "mode": ""}
    text, mode = extract_text_from_pdf(pdf_path, tess_path)
    data["mode"] = mode
    lines = text.splitlines()

    # ── 日期格式自動偵測（Diamant 標頭明寫 DD/MM/YY）──
    fmt = _detect_date_fmt(lines)
    if fmt == 'DD/MM':
        print("  [資訊] 偵測到 DD/MM/YY 日期格式（Diamant）")

    # ── 採購單號 ──
    # Trek:    "Order Number : 1831573"（數字同行或下幾行）
    # Diamant: "Purchase Order No./Bestellnummer" 標籤，數字可能在標籤前幾行
    for i, line in enumerate(lines):
        if _PO_LABEL.search(line):
            # 情況 A：數字在同一行
            m = re.search(r'(\d{6,})', line)
            if m:
                data["po_number"] = m.group(1)
                break
            # 情況 B：數字在標籤前後各 5 行內
            for j in range(max(0, i - 5), min(i + 6, len(lines))):
                m2 = re.search(r'\b(\d{6,})\b', lines[j])
                if m2:
                    data["po_number"] = m2.group(1)
                    break
            if data["po_number"]:
                break

    # ── 採購日期 ──
    # Trek:    near "Ordered"  with MM/DD/YY
    # Diamant: near "Order Date" with DD/MM/YYYY（由 fmt 決定解析方向）
    for i, line in enumerate(lines):
        if _DATE_LABEL.search(line):
            for j in range(i, min(i + 5, len(lines))):
                m = _DATE_RE.search(lines[j])
                if m:
                    data["order_date"] = _parse_date(m.group(1), fmt)
                    break
            break

    # ── 明細列（單行優先，失敗時改用雙趟配對）──
    data["items"] = _parse_items_native(lines, fmt)
    if not data["items"]:
        data["items"] = _parse_items_two_pass(lines, fmt)

    if not data["items"]:
        print("  [除錯] PDF 原始文字（全部行）：")
        for idx, ln in enumerate(lines):
            print(f"    {idx:3d}: {repr(ln)}")

    return data


# ─── Excel writing ─────────────────────────────────────────────────────────────
# TODO: 根據 Trek ERP 上傳所需欄位調整 HEADER 與 write_excel()

HEADER = [
    "內外銷\n(1.內銷2.外銷)", "客戶編號", "客戶訂單",
    "項次", "客戶料號", "交貨日期", "數量",
    "單價(028用)", "料號(028用)", "客戶交期",
    "品牌名稱", "品牌名稱", "<--- 標題不要刪除",
]

def _border():
    s = Side(style="thin")
    return Border(left=s, right=s, top=s, bottom=s)

def write_excel(data: dict, out_path: str, customer_id: str = "TC014005"):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sheet1"

    fill = PatternFill("solid", fgColor="BDD7EE")
    for col, h in enumerate(HEADER, 1):
        c = ws.cell(row=1, column=col, value=h)
        c.font      = Font(name="Arial", bold=True, size=10)
        c.fill      = fill
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        c.border    = _border()
    ws.row_dimensions[1].height = 30

    for idx, item in enumerate(data["items"], 2):
        d = item["delivery_date"]
        row = [
            SALES_TYPE, customer_id, data["po_number"],
            int(item["seq"]), item["part_no"],
            d, float(item["qty"]),
            "", "",
            d,
            BRAND_NAME, BRAND_NAME, "",
        ]
        for col, val in enumerate(row, 1):
            c = ws.cell(row=idx, column=col, value=val)
            c.font      = Font(name="Arial", size=10)
            c.alignment = Alignment(horizontal="center", vertical="center")
            c.border    = _border()

    widths = [12, 12, 16, 6, 16, 14, 8, 10, 12, 14, 10, 10, 16]
    for col, w in enumerate(widths, 1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(col)].width = w

    wb.save(out_path)



# ─── GUI ───────────────────────────────────────────────────────────────────────

if _TKINTER_AVAILABLE:

    class App(tk.Tk):
        def __init__(self):
            super().__init__()
            self.title("bicycle 訂單自動化上傳")
            self.geometry("660x480")
            self.resizable(False, False)
            self.configure(bg="#F0F4F8")
            self._build_ui()
            self._tess_path = find_tesseract()
            if self._tess_path:
                self._log(f"已偵測到 Tesseract：{self._tess_path}")
            else:
                self._log("⚠ 未偵測到 Tesseract（原生文字型 PDF 不需要，圖片型才需要）")

        def _build_ui(self):
            pad = dict(padx=16, pady=5)

            tk.Label(self, text="bicycle 訂單自動化上傳",
                     font=("Arial", 15, "bold"), bg="#C8102E", fg="white",
                     pady=12).pack(fill="x")

            sf = tk.LabelFrame(self, text="供應商", font=("Arial", 10, "bold"),
                               bg="#F0F4F8", padx=12, pady=6)
            sf.pack(fill="x", **pad)
            self.supplier_var = tk.StringVar(value="fcu")
            sr = tk.Frame(sf, bg="#F0F4F8"); sr.pack(fill="x")
            for key, cfg in SUPPLIER_CONFIG.items():
                tk.Radiobutton(
                    sr, text=cfg["label"],
                    variable=self.supplier_var, value=key,
                    font=("Arial", 10), bg="#F0F4F8", activebackground="#F0F4F8",
                    selectcolor="#F0F4F8",
                ).pack(side="left", padx=(0, 20))

            pf = tk.LabelFrame(self, text="PDF 檔案路徑", font=("Arial", 10, "bold"),
                               bg="#F0F4F8", padx=12, pady=5)
            pf.pack(fill="x", **pad)
            pr = tk.Frame(pf, bg="#F0F4F8"); pr.pack(fill="x")
            self.pdf_var = tk.StringVar()
            tk.Entry(pr, textvariable=self.pdf_var, font=("Arial", 10),
                     width=46, relief="solid", bd=1).pack(side="left", padx=(0, 8))
            tk.Button(pr, text="瀏覽…", font=("Arial", 10),
                      bg="#C8102E", fg="white", relief="flat", padx=10,
                      command=self._browse_pdf).pack(side="left")

            of = tk.LabelFrame(self, text="輸出資料夾", font=("Arial", 10, "bold"),
                               bg="#F0F4F8", padx=12, pady=5)
            of.pack(fill="x", **pad)
            or_ = tk.Frame(of, bg="#F0F4F8"); or_.pack(fill="x")
            self.out_var = tk.StringVar(value=NETWORK_OUTPUT_DIR)
            tk.Entry(or_, textvariable=self.out_var, font=("Arial", 10),
                     width=46, relief="solid", bd=1).pack(side="left", padx=(0, 8))
            tk.Button(or_, text="瀏覽…", font=("Arial", 10),
                      bg="#5A7FA8", fg="white", relief="flat", padx=10,
                      command=self._browse_out).pack(side="left")
            tk.Label(of, text="預設輸出至公司網路共用資料夾，如有需要可自行更改",
                     font=("Arial", 8), fg="#888", bg="#F0F4F8").pack(anchor="w")

            tk.Button(self, text="▶  開始轉換", font=("Arial", 12, "bold"),
                      bg="#1A8A44", fg="white", relief="flat", padx=20, pady=8,
                      command=self._convert).pack(pady=(6, 0))

            lf = tk.LabelFrame(self, text="執行紀錄", font=("Arial", 10, "bold"),
                               bg="#F0F4F8", padx=8, pady=5)
            lf.pack(fill="both", expand=True, **pad)
            self.log_txt = tk.Text(lf, height=7, font=("Consolas", 9),
                                   bg="#1E1E2E", fg="#A6E3A1", relief="flat",
                                   state="disabled")
            self.log_txt.pack(fill="both", expand=True)

        def _log(self, msg: str):
            self.log_txt.configure(state="normal")
            self.log_txt.insert("end", f"[{datetime.now():%H:%M:%S}] {msg}\n")
            self.log_txt.see("end")
            self.log_txt.configure(state="disabled")
            self.update_idletasks()

        def _browse_pdf(self):
            p = filedialog.askopenfilename(
                title="選擇採購單 PDF",
                filetypes=[("PDF 檔案", "*.pdf"), ("所有檔案", "*.*")])
            if p: self.pdf_var.set(p)

        def _browse_out(self):
            d = filedialog.askdirectory(title="選擇輸出資料夾")
            if d: self.out_var.set(d)

        def _convert(self):
            supplier = self.supplier_var.get()
            supplier_label = SUPPLIER_CONFIG[supplier]["label"]

            pdf_path = self.pdf_var.get().strip()
            if not pdf_path:
                messagebox.showwarning("未選擇檔案", "請先選擇 PDF 檔案！"); return
            if not os.path.isfile(pdf_path):
                messagebox.showerror("檔案不存在", f"找不到檔案：\n{pdf_path}"); return

            out_dir = self.out_var.get().strip() or NETWORK_OUTPUT_DIR
            if not os.path.isdir(out_dir):
                messagebox.showerror(
                    "資料夾不存在",
                    f"輸出資料夾不存在或無法存取：\n{out_dir}\n\n"
                    "請確認網路磁碟機已連線，或改用「瀏覽…」選擇其他資料夾。"
                )
                return

            self._log(f"供應商：{supplier_label}")
            self._log(f"讀取 PDF：{os.path.basename(pdf_path)}")

            try:
                data = parse_pdf(pdf_path, self._tess_path)
            except RuntimeError as e:
                self._log(f"❌ {e}")
                messagebox.showerror("Tesseract 錯誤", str(e)); return
            except Exception as e:
                self._log(f"❌ 解析失敗：{e}")
                messagebox.showerror("解析失敗", str(e)); return

            mode_label = "原生文字" if data["mode"] == "native" else "圖片OCR"
            self._log(f"PDF 類型：{mode_label}")
            po = data["po_number"] or "unknown_po"
            self._log(f"採購單號：{po}")
            self._log(f"採購日期：{data['order_date']}")
            self._log(f"找到 {len(data['items'])} 筆料件")

            if not data["items"]:
                self._log("⚠ 未找到任何明細列，請確認 PDF 格式。")
                messagebox.showwarning("無資料", "PDF 中未偵測到料件明細，請確認格式。"); return

            for it in data["items"]:
                self._log(f"  #{it['seq']}  料號:{it['part_no']}  交期:{it['delivery_date']}  數量:{it['qty']}")

            out_name = f"bicycle訂單_{datetime.now():%Y%m%d%H%M}.xlsx"
            out_path = os.path.join(out_dir, out_name)

            try:
                write_excel(data, out_path)
            except Exception as e:
                self._log(f"❌ 寫入 Excel 失敗：{e}")
                messagebox.showerror("寫入失敗", str(e)); return

            self._log(f"✅ Excel 轉換完成！→ {out_path}")


# ─── CLI 模式 ───────────────────────────────────────────────────────────────────

def run_cli(pdf_path: str, out_dir: str = "", tess_path: str = "", supplier: str = "fcu", customer: str = "bicycle") -> tuple[bool, str]:
    """
    CLI 模式主函式：解析 PDF → 產出 Excel → 啟動 ERP 自動上傳
    customer: 'bicycle'（TC014005）或 'diamant'（TC387002）
    """
    def log(msg: str):
        print(msg, flush=True)

    customer_id = CUSTOMER_CONFIG.get(customer, CUSTOMER_CONFIG["bicycle"])
    supplier_label = SUPPLIER_CONFIG.get(supplier, SUPPLIER_CONFIG["fcu"])["label"]
    customer_label = "bicycle" if customer == "bicycle" else "Diamant"
    log(f"[PROGRESS:1:active] 開始解析 PDF：{os.path.basename(pdf_path)}（客戶：{customer_label}，供應商：{supplier_label}）")

    if not out_dir:
        out_dir = NETWORK_OUTPUT_DIR

    if not os.path.isfile(pdf_path):
        return False, f"找不到檔案：{pdf_path}"

    if not os.path.isdir(out_dir):
        try:
            os.makedirs(out_dir, exist_ok=True)
            log(f"已建立輸出資料夾：{out_dir}")
        except Exception as e:
            return False, f"無法建立輸出資料夾 {out_dir}：{e}"

    try:
        data = parse_pdf(pdf_path, tess_path)
    except RuntimeError as e:
        return False, f"Tesseract 錯誤：{e}"
    except Exception as e:
        return False, f"解析 PDF 失敗：{e}"

    mode_label = "原生文字" if data["mode"] == "native" else "圖片OCR"
    log(f"[PROGRESS:2:active] PDF 類型：{mode_label}")
    po = data["po_number"] or "unknown_po"
    log(f"採購單號：{po}　明細筆數：{len(data['items'])}")

    if not data["items"]:
        return False, "PDF 中未偵測到料件明細（請先確認 PDF 版面並更新 parse_pdf 邏輯）"

    log(f"[PROGRESS:3:active] 正在產出 Excel…")
    out_name = f"bicycle訂單_{datetime.now():%Y%m%d%H%M}.xlsx"
    out_path = os.path.join(out_dir, out_name)

    try:
        write_excel(data, out_path, customer_id)
    except Exception as e:
        return False, f"寫入 Excel 失敗：{e}"

    log(f"[PROGRESS:4:done] Excel 已產出 → {out_path}")
    return True, f"轉換完成！採購單 {po}，共 {len(data['items'])} 筆明細"


if __name__ == "__main__":
    if len(sys.argv) > 1:
        import argparse
        parser = argparse.ArgumentParser(description="bicycle 訂單自動化上傳")
        parser.add_argument("pdf_path", help="PDF 檔案路徑")
        parser.add_argument("--out_dir", default="", help="輸出資料夾（預設 D:\\bicycle\\訂單\\EXCEL）")
        parser.add_argument("--tess_path", default="", help="Tesseract 路徑（選填）")
        parser.add_argument("--supplier", default="fcu",
                            choices=["fcu"],
                            help="供應商：fcu=逢甲（預設 fcu）")
        parser.add_argument("--customer", default="bicycle",
                            choices=["bicycle", "diamant"],
                            help="客戶：bicycle=TC014005、diamant=TC387002（預設 bicycle）")
        args = parser.parse_args()

        success, msg = run_cli(args.pdf_path, args.out_dir, args.tess_path, args.supplier, args.customer)
        print(f"{'✅ 成功' if success else '❌ 失敗'}: {msg}", flush=True)
        sys.exit(0 if success else 1)
    else:
        if not _TKINTER_AVAILABLE:
            print("錯誤：此環境未安裝 tkinter，無法開啟 GUI 模式。")
            print("請改用 CLI 模式：python bicycle_automation.py <pdf路徑>")
            sys.exit(1)
        app = App()
        app.mainloop()

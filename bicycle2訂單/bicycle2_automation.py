"""
bicycle2訂單自動化上傳
依賴：pip install pymupdf pytesseract openpyxl pillow
Tesseract OCR 需另行安裝（圖片型 PDF 才需要）

支援兩種執行模式：
  1. GUI 模式（預設）：不帶參數執行，跳出 tkinter 視窗
  2. CLI 模式：python bicycle2_automation.py <pdf路徑> [--out_dir ...] [--tess_path ...]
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

# ── tkinter 安全載入：伺服器/CLI 模式可能沒有顯示器或未安裝 tkinter，
#    此處 import 失敗不會中斷整支程式，只有真的呼叫 GUI（App 類別）時才會報錯。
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
CUSTOMER_CONFIG = {
    "hk": {"label": "bicycle2(HK)", "customer_id": "TA042098"},
    "tw": {"label": "bicycle2(TW)", "customer_id": "TA042133"},
}
CUSTOMER_ID = "TA042098"  # 預設（向下相容）
BRAND_NAME  = "002"       #品牌客戶
SALES_TYPE  = "1"         #內/外銷 1=內銷 2=外銷

# Excel 固定輸出路徑（網路共用資料夾）
NETWORK_OUTPUT_DIR = r"D:\bicycle2\訂單\EXCEL"

# ERP 自動化相關設定（與本程式同資料夾）
ERP_CONFIG_NAME   = "config.ini"

# ERP 客戶端啟動連結（自訂 URL 協定，效果等同雙擊桌面捷徑）
ERP_LAUNCH_URL_DEFAULT = "topgp53://192.168.59.192/cgi-bin/fglccgi/wa/r/gdc-tiptop-udm-intranet"

# ─── 供應商設定對照表 ─────────────────────────────────────────────────────────────
SUPPLIER_CONFIG = {
    "fcu": {
        "label":       "逢甲 (FCU)",
        "plant":       "022",
        "upload_mode": "general",   # → radio_title = 一般訂單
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
    """
    import fitz

    doc = fitz.open(pdf_path)
    native = "\n".join(page.get_text() for page in doc).strip()
    if native:
        return native, "native"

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

def _parse_items_native(lines: list[str]) -> list[dict]:
    """
    原生文字 PDF：各欄位分散在不同行。
    格式：
        1               ← 項次（獨立一行的純數字）
        402080600014    ← 料件編號（獨立一行，9位以上數字）
        2026/05/28      ← 交貨日期
        184.000 PCS     ← 數量
    """
    # 找到表頭行，只解析表頭之後的內容
    header_idx = 0
    for i, line in enumerate(lines):
        if re.search(r'[项項][次].*[料料][件件]', line) or \
           re.search(r'[项項][次]料件', line):
            header_idx = i
            break

    items = []
    i = header_idx + 1
    while i < len(lines):
        line = lines[i].strip()

        # 找到獨立項次數字
        if re.match(r'^\d{1,3}$', line):
            seq = line
            part_no = date = qty = ""
            j = i + 1
            # 往後最多掃 10 行收集欄位
            while j < len(lines) and j < i + 10:
                l = lines[j].strip()
                if not part_no and re.match(r'^\d{9,}$', l):
                    part_no = l
                elif not date and re.match(r'^\d{4}[/\-]\d{2}[/\-]\d{2}$', l):
                    date = l.replace("/", "-")
                elif not qty:
                    m = re.match(r'^([\d,]+\.?\d*)\s*PCS', l, re.IGNORECASE)
                    if m:
                        qty = m.group(1).replace(",", "")
                    else:
                        # 計價數量與計價單位（PCS）為分離欄位時，各自獨立一行
                        qty_m = re.match(r'^([\d,]+\.\d+)$', l)
                        if qty_m:
                            nxt = lines[j + 1].strip() if j + 1 < len(lines) else ""
                            if re.match(r'^PCS$', nxt, re.IGNORECASE):
                                qty = qty_m.group(1).replace(",", "")
                # 遇到下一個項次就停
                if re.match(r'^\d{1,3}$', l) and l != seq:
                    break
                j += 1

            if part_no and date and qty:
                items.append({
                    "seq": seq,
                    "part_no": part_no,
                    "delivery_date": date,
                    "qty": qty,
                })
            i = j
        else:
            i += 1

    return items


def _parse_items_ocr(lines: list[str]) -> list[dict]:
    """
    OCR 版本：各欄位通常在同一行。
    格式：1  402070100037  2026/03/26  50.000 PCS ...
    """
    pat = re.compile(
        r'^\s*(\d+)\s+(\d{9,})\s+(\d{4}[/\-]\d{2}[/\-]\d{2})\s+([\d,]+\.?\d*)\s*PCS',
        re.IGNORECASE,
    )
    items = []
    for line in lines:
        m = pat.match(line)
        if m:
            items.append({
                "seq":           m.group(1),
                "part_no":       m.group(2),
                "delivery_date": m.group(3).replace("/", "-"),
                "qty":           m.group(4).replace(",", ""),
            })
    return items


def parse_pdf(pdf_path: str, tess_path: str = "") -> dict:
    data = {"po_number": "", "order_date": "", "items": [], "mode": ""}
    text, mode = extract_text_from_pdf(pdf_path, tess_path)
    data["mode"] = mode
    lines = text.splitlines()

    # ── 採購單號 ──
    # 同行格式：採購單號 TTK61-260700029（支援多個大寫字母前綴，如 TTK、TK、T 等）
    for line in lines:
        m = re.search(r'[单單].{0,2}[号號][:： ]+([A-Z]+\d[\w\-]+)', line)
        if m:
            data["po_number"] = m.group(1).strip()
            break
    # 採購單號與值在不同行時，往後幾行找
    if not data["po_number"]:
        for i, line in enumerate(lines):
            if re.search(r'[单單].{0,2}[号號]', line):
                for next_line in lines[i + 1:i + 4]:
                    m = re.match(r'^\s*([A-Z]{1,5}\d[\w\-]+)', next_line.strip())
                    if m:
                        data["po_number"] = m.group(1).strip()
                        break
                if data["po_number"]:
                    break
    # 最後備援：在任一行直接搜尋採購單號格式（多字母前綴 + 數字 + 連字號）
    if not data["po_number"]:
        for line in lines:
            m = re.search(r'\b([A-Z]{1,5}\d{1,4}-\d{6,})\b', line)
            if m:
                data["po_number"] = m.group(1)
                break

    # ── 採購日期 ──
    for line in lines:
        m = re.search(r'[采採][购購]日期[:： ]+(\d{4}[/\-]\d{2}[/\-]\d{2})', line)
        if m:
            data["order_date"] = m.group(1).replace("/", "-")
            break

    # ── 明細列：依模式選不同解析策略 ──
    if mode == "native":
        data["items"] = _parse_items_native(lines)
        # native 若沒找到，也試試 OCR 單行格式（防呆）
        if not data["items"]:
            data["items"] = _parse_items_ocr(lines)
    else:
        data["items"] = _parse_items_ocr(lines)
        # OCR 若沒找到，也試試多行格式（防呆）
        if not data["items"]:
            data["items"] = _parse_items_native(lines)

    return data


# ─── Excel writing ─────────────────────────────────────────────────────────────

HEADER = [
    "內外銷\n(1.內銷2.外銷)", "客戶編號", "客戶訂單",
    "項次", "客戶料號", "交貨日期", "數量",
    "單價(028用)", "料號(028用)", "客戶交期",
    "品牌名稱", "品牌名稱", "<--- 標題不要刪除",
]

def _border():
    s = Side(style="thin")
    return Border(left=s, right=s, top=s, bottom=s)

def write_excel(data: dict, out_path: str, customer_id: str = CUSTOMER_ID):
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
# App 類別只有在 tkinter 可用時才定義，避免無顯示器的伺服器環境 import 失敗。

if _TKINTER_AVAILABLE:

    class App(tk.Tk):
        def __init__(self):
            super().__init__()
            self.title("bicycle2訂單自動化上傳")
            self.geometry("660x480")
            self.resizable(False, False)
            self.configure(bg="#F0F4F8")
            self._build_ui()
            # Tesseract 路徑於內部自動偵測，不在畫面上顯示/編輯
            self._tess_path = find_tesseract()
            if self._tess_path:
                self._log(f"已偵測到 Tesseract：{self._tess_path}")
            else:
                self._log("⚠ 未偵測到 Tesseract（原生文字型 PDF 不需要，圖片型才需要）")

        def _build_ui(self):
            pad = dict(padx=16, pady=5)

            tk.Label(self, text="bicycle2訂單自動化上傳",
                     font=("Arial", 15, "bold"), bg="#2B5EA7", fg="white",
                     pady=12).pack(fill="x")

            # 供應商選擇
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

            # PDF 路徑
            pf = tk.LabelFrame(self, text="PDF 檔案路徑", font=("Arial", 10, "bold"),
                               bg="#F0F4F8", padx=12, pady=5)
            pf.pack(fill="x", **pad)
            pr = tk.Frame(pf, bg="#F0F4F8"); pr.pack(fill="x")
            self.pdf_var = tk.StringVar()
            tk.Entry(pr, textvariable=self.pdf_var, font=("Arial", 10),
                     width=46, relief="solid", bd=1).pack(side="left", padx=(0, 8))
            tk.Button(pr, text="瀏覽…", font=("Arial", 10),
                      bg="#2B5EA7", fg="white", relief="flat", padx=10,
                      command=self._browse_pdf).pack(side="left")

            # 輸出資料夾（預設固定網路路徑，可手動覆寫）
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

            # 轉換按鈕
            tk.Button(self, text="▶  開始轉換", font=("Arial", 12, "bold"),
                      bg="#1A8A44", fg="white", relief="flat", padx=20, pady=8,
                      command=self._convert).pack(pady=(6, 0))

            # 執行紀錄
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

            out_name = f"訂單_{po}_{datetime.now():%Y%m%d%H%M}.xlsx"
            out_path = os.path.join(out_dir, out_name)

            try:
                write_excel(data, out_path)
            except Exception as e:
                self._log(f"❌ 寫入 Excel 失敗：{e}")
                messagebox.showerror("寫入失敗", str(e)); return

            self._log(f"✅ Excel 轉換完成！→ {out_path}")


# ─── CLI 模式 ───────────────────────────────────────────────────────────────────
# 供伺服器端（如 Flask app.py）以子行程方式呼叫，輸出 [PROGRESS:N:status] 標記
# 讓前端 SSE 解析、即時更新 pipeline 進度條。步驟對應：
#   1 解析PDF  2 判斷PDF類型  3 產出Excel中  4 Excel完成  5 ERP上傳

def run_cli(pdf_path: str, out_dir: str = "", tess_path: str = "", supplier: str = "fcu", customer: str = "hk") -> tuple[bool, str]:
    """
    CLI 模式主函式：解析 PDF → 產出 Excel
    customer: 'hk'（bicycle2HK, TA042098）或 'tw'（bicycle2TW, TA042133）
    回傳 (是否成功, 訊息字串)
    """
    def log(msg: str):
        print(msg, flush=True)

    supplier_label = SUPPLIER_CONFIG.get(supplier, SUPPLIER_CONFIG["fcu"])["label"]
    customer_cfg   = CUSTOMER_CONFIG.get(customer, CUSTOMER_CONFIG["hk"])
    customer_id    = customer_cfg["customer_id"]
    customer_label = customer_cfg["label"]
    log(f"[PROGRESS:1:active] 開始解析 PDF：{os.path.basename(pdf_path)}（供應商：{supplier_label}，客戶：{customer_label}）")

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
        return False, "PDF 中未偵測到料件明細"

    log(f"[PROGRESS:3:active] 正在產出 Excel…")
    out_name = f"訂單_{po}_{datetime.now():%Y%m%d%H%M}.xlsx"
    out_path = os.path.join(out_dir, out_name)

    try:
        write_excel(data, out_path, customer_id)
    except Exception as e:
        return False, f"寫入 Excel 失敗：{e}"

    log(f"[PROGRESS:4:done] Excel 已產出 → {out_path}")
    return True, f"轉換完成！採購單 {po}，共 {len(data['items'])} 筆明細"


if __name__ == "__main__":
    if len(sys.argv) > 1:
        # ── CLI 模式：第一個參數為 PDF 路徑 ──
        import argparse
        parser = argparse.ArgumentParser(description="bicycle2訂單自動化上傳")
        parser.add_argument("pdf_path", help="PDF 檔案路徑")
        parser.add_argument("--out_dir", default="", help="輸出資料夾（預設 D:\\bicycle2\\訂單\\EXCEL）")
        parser.add_argument("--tess_path", default="", help="Tesseract 路徑（選填）")
        parser.add_argument("--supplier", default="fcu",
                            choices=["fcu"],
                            help="供應商：fcu=逢甲（預設 fcu）")
        parser.add_argument("--customer", default="hk",
                            choices=["hk", "tw"],
                            help="客戶：hk=bicycle2(HK) TA042098、tw=bicycle2(TW) TA042133（預設 hk）")
        args = parser.parse_args()

        success, msg = run_cli(args.pdf_path, args.out_dir, args.tess_path, args.supplier, args.customer)
        print(f"{'✅ 成功' if success else '❌ 失敗'}: {msg}", flush=True)
        sys.exit(0 if success else 1)
    else:
        # ── GUI 模式：不帶參數，跳出 tkinter 視窗 ──
        if not _TKINTER_AVAILABLE:
            print("錯誤：此環境未安裝 tkinter，無法開啟 GUI 模式。")
            print("請改用 CLI 模式：python bicycle2_automation.py <pdf路徑>")
            sys.exit(1)
        app = App()
        app.mainloop()

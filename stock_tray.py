"""
Stock Tray - 任务栏股票行情条
- 任务栏静态显示主股票：价格 + 涨跌幅 + 盘前/盘中/盘后/休市
- 单击弹窗：100日K线 + MACD(12,26,9) + 盘前/盘后价格标注
- 实时：腾讯证券；历史K线：Alpha Vantage 免费Key
"""

import ctypes, json, threading, time, tkinter as tk
import tkinter.font as tkfont
import urllib.request, datetime
from pathlib import Path

import pystray
from PIL import Image, ImageDraw, ImageFont

# ── 配置 ──────────────────────────────────────────────────────
CONFIG_FILE = Path.home() / ".stock_tray_config.json"

DEFAULT_CONFIG = {
    "symbols": [
        {"symbol": "usSNDK", "name": "闪迪"},
        {"symbol": "usAAPL", "name": "苹果"},
        {"symbol": "usTSLA", "name": "特斯拉"},
        {"symbol": "hk00700","name": "腾讯"},
    ],
    "primary_symbol": "usSNDK",
    "refresh_interval": 30,
    "bar_height": 28,
    "font_size": 12,
    "opacity": 0.92,
    "bg_color": "#0d0d1a",
    "av_key": "",
}

def load_config():
    if CONFIG_FILE.exists():
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            for k, v in DEFAULT_CONFIG.items():
                cfg.setdefault(k, v)
            return cfg
        except Exception:
            pass
    return dict(DEFAULT_CONFIG)

def save_config(cfg):
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


# ── 市场状态 ──────────────────────────────────────────────────
# 北京时间对应美东（夏令时 UTC-4，北京 UTC+8，差12小时）
# 盘前  美东 04:00-09:30 = 北京 16:00-21:30
# 盘中  美东 09:30-16:00 = 北京 21:30-04:00(+1)
# 盘后  美东 16:00-20:00 = 北京 04:00-08:00
# 休市  其余时间

def get_market_state() -> str:
    now = datetime.datetime.now()
    # 周六周日休市
    if now.weekday() >= 5:
        return "CLOSED"
    h, m = now.hour, now.minute
    mins = h * 60 + m
    if 16 * 60 <= mins < 21 * 60 + 30:
        return "PRE"
    if mins >= 21 * 60 + 30 or mins < 4 * 60:
        return "REGULAR"
    if 4 * 60 <= mins < 8 * 60:
        return "POST"
    return "CLOSED"

_MS = {
    "PRE":     ("盘前",  "#f0a020"),
    "REGULAR": ("盘中",  "#22dd77"),
    "POST":    ("盘后",  "#6699ff"),
    "CLOSED":  ("休市",  "#555577"),
}


# ── 腾讯实时行情 ──────────────────────────────────────────────

_HDR = {"Referer": "https://gu.qq.com",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}

def _get(url, enc="gbk", timeout=5):
    req = urllib.request.Request(url, headers=_HDR)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode(enc, errors="replace")

def fetch_quotes(codes: list) -> dict:
    raw = _get(f"https://qt.gtimg.cn/q={','.join(codes)}")
    out = {}
    for line in raw.strip().splitlines():
        if "~" not in line or '""' in line:
            continue
        try:
            code = line.split('"')[0].replace("v_","").strip().rstrip("=")
            p = line.split('"')[1].split("~")
            if len(p) < 35: continue
            out[code] = {
                "symbol":     code,
                "name":       p[1],
                "price":      float(p[3])  if p[3]  else None,
                "prev_close": float(p[4])  if p[4]  else None,
                "open":       float(p[5])  if p[5]  else None,
                "high":       float(p[33]) if p[33] else None,
                "low":        float(p[34]) if p[34] else None,
                "change":     float(p[31]) if p[31] else 0.0,
                "change_pct": float(p[32]) if p[32] else 0.0,
                "volume":     p[36] if len(p)>36 else "",
                "currency":   "HKD" if code.startswith("hk") else "USD",
                "ts": time.time(),
            }
        except Exception:
            continue
    return out

def fetch_extended(symbol: str) -> dict:
    """
    腾讯 ifzq K线接口的 pandata 字段包含盘后/夜盘价
    返回 {after_price, after_pct, after_time, after_tag}
    """
    try:
        url = f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?_var=k&param={symbol},day,,,2,qfq"
        raw = _get(url, "utf-8")
        body = raw[raw.index("=") + 1:].strip()
        data = json.loads(body)
        pd = data["data"][symbol].get("pandata", {})
        if not pd:
            return {}
        return {
            "after_price": float(pd["last"]) if pd.get("last") else None,
            "after_pct":   float(pd["pct"])  if pd.get("pct")  else None,
            "after_time":  pd.get("time", ""),
            "after_tag":   pd.get("tag", ""),   # "after" / "pre" / "season"
        }
    except Exception:
        return {}


# ── Alpha Vantage 日K ─────────────────────────────────────────

def fetch_av_daily(symbol: str, av_key: str) -> list:
    """返回最近100根日K: [(date,open,high,low,close,volume), ...]"""
    if not av_key:
        return []
    av_sym = symbol[2:] if symbol.startswith("us") else \
             symbol[2:].lstrip("0") + ".HKG" if symbol.startswith("hk") else symbol
    url = (f"https://www.alphavantage.co/query"
           f"?function=TIME_SERIES_DAILY&symbol={av_sym}"
           f"&outputsize=compact&apikey={av_key}")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=8) as r:
        data = json.loads(r.read().decode())
    ts = data.get("Time Series (Daily)", {})
    if not ts:
        return []  # 限速或无数据时静默返回空
    rows = []
    for d in sorted(ts.keys())[-100:]:
        v = ts[d]
        rows.append((d, float(v["1. open"]), float(v["2. high"]),
                        float(v["3. low"]),  float(v["4. close"]),
                        int(v["5. volume"])))
    return rows


# ── MACD ──────────────────────────────────────────────────────

def _ema(p, n):
    if not p: return []
    k = 2/(n+1); e = [p[0]]
    for v in p[1:]: e.append(v*k + e[-1]*(1-k))
    return e

def calc_macd(closes, fast=12, slow=26, sig=9):
    if len(closes) < slow: return [],  [], []
    dif = [f-s for f,s in zip(_ema(closes,fast), _ema(closes,slow))]
    dea = _ema(dif, sig)
    bar = [2*(d-s) for d,s in zip(dif, dea)]
    return dif, dea, bar


# ── 缓存 ──────────────────────────────────────────────────────

class Cache:
    def __init__(self):
        self._lk = threading.Lock()
        self._q  = {}
        self._kl = {}   # daily klines
        self._ex = {}   # extended hours
        self.err = None

    def get(self, s):
        with self._lk: return self._q.get(s)
    def get_kl(self, s):
        with self._lk: return self._kl.get(s)
    def get_ex(self, s):
        with self._lk: return self._ex.get(s)
    def get_all(self):
        with self._lk: return dict(self._q)

    def set_q(self, d):
        with self._lk: self._q.update(d); self.err = None
    def set_kl(self, s, v):
        with self._lk: self._kl[s] = v
    def set_ex(self, s, v):
        with self._lk: self._ex[s] = v
    def set_err(self, e):
        with self._lk: self.err = e

def refresh_quotes(cfg, cache: Cache):
    """并发刷新实时行情 + 盘前/盘后延伸价，不碰历史K线。"""
    codes = [it["symbol"] for it in cfg.get("symbols", [])]
    nm    = {it["symbol"]: it.get("name") for it in cfg["symbols"]}
    pri   = cfg.get("primary_symbol", "")

    q_result = {}
    ex_result = {}

    def do_quotes():
        try:
            data = fetch_quotes(codes)
            for s, d in data.items():
                if nm.get(s): d["name"] = nm[s]
            q_result.update(data)
        except Exception as e:
            cache.set_err(str(e)[:60])

    def do_extended():
        if not pri: return
        try:
            ex = fetch_extended(pri)
            ex_result.update(ex)
        except Exception:
            pass

    t1 = threading.Thread(target=do_quotes,   daemon=True)
    t2 = threading.Thread(target=do_extended, daemon=True)
    t1.start(); t2.start()
    t1.join(timeout=7)   # 最多等 7s，不阻塞主循环
    t2.join(timeout=7)

    if q_result:
        cache.set_q(q_result)
    if ex_result and pri:
        cache.set_ex(pri, ex_result)


def refresh_klines(cfg, cache: Cache):
    """单独刷新历史K线，调用频率由调用方控制（每小时一次）。"""
    pri    = cfg.get("primary_symbol", "")
    av_key = cfg.get("av_key", "").strip()
    if not pri or not av_key:
        return
    try:
        rows = fetch_av_daily(pri, av_key)
        if rows:
            cache.set_kl(pri, rows)
    except Exception:
        pass


# 兼容旧调用
def refresh_all(cfg, cache: Cache):
    refresh_quotes(cfg, cache)


# ── 工具 ──────────────────────────────────────────────────────

def fmt_p(data, field="price"):
    ccy = "HK$" if data.get("currency") == "HKD" else "$"
    v = data.get(field)
    return "N/A" if v is None else f"{ccy}{v:,.2f}"

def get_taskbar_h():
    try:
        class R(ctypes.Structure):
            _fields_ = [("l",ctypes.c_long),("t",ctypes.c_long),
                        ("r",ctypes.c_long),("b",ctypes.c_long)]
        rc = R()
        ctypes.windll.user32.SystemParametersInfoW(48,0,ctypes.byref(rc),0)
        return ctypes.windll.user32.GetSystemMetrics(1) - rc.b
    except: return 48


# ── 详情窗 ────────────────────────────────────────────────────

class DetailWindow:
    W=560; H=500; KH=230; MH=110; PAD=10

    def __init__(self, cache, config):
        self.cache = cache
        self.config = config
        self._win = None
        self._cv  = None
        self._visible = False

    def toggle(self, ax, ay):
        if self._visible: self._close()
        else: self._open(ax, ay)

    def _close(self):
        self._visible = False
        if self._win:
            try: self._win.destroy()
            except: pass
            self._win = None

    def _open(self, ax, ay):
        self._visible = True
        win = tk.Toplevel()
        self._win = win
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.attributes("-alpha", 0.97)
        win.configure(bg="#08080f")
        win.bind("<Escape>", lambda e: self._close())
        cv = tk.Canvas(win, width=self.W, height=self.H,
                       bg="#08080f", highlightthickness=0)
        cv.pack()
        self._cv = cv

        # 拖动支持
        self._drag_x = 0
        self._drag_y = 0
        self._dragging = False
        def on_press(e):
            self._drag_x = e.x_root - win.winfo_x()
            self._drag_y = e.y_root - win.winfo_y()
            self._dragging = False
        def on_drag(e):
            self._dragging = True
            win.geometry(f"+{e.x_root - self._drag_x}+{e.y_root - self._drag_y}")
        def on_release(e):
            self._dragging = False
        cv.bind("<ButtonPress-1>",  on_press)
        cv.bind("<B1-Motion>",      on_drag)
        cv.bind("<ButtonRelease-1>", on_release)

        # 点击窗口外关闭（拖动时跳过）
        def on_focus_out(e):
            if not self._dragging:
                self._close()
        win.bind("<FocusOut>", on_focus_out)

        win.update_idletasks()
        x = max(0, ax - self.W//2)
        y = ay - self.H - 4
        win.geometry(f"{self.W}x{self.H}+{x}+{y}")
        win.focus_force()
        self._draw()
        def tick():
            if self._visible and self._win:
                self._draw()
                self._win.after(10000, tick)
        win.after(10000, tick)

    # ─────────────────────────────────────────────────────────
    def _draw(self):
        cv = self._cv
        if not cv: return
        cv.delete("all")

        sym = self.config.get("primary_symbol", "")
        q   = self.cache.get(sym)
        kl  = self.cache.get_kl(sym) or []
        ex  = self.cache.get_ex(sym) or {}
        W, H, PAD = self.W, self.H, self.PAD

        state = get_market_state()
        slabel, scolor = _MS.get(state, ("--","#555577"))

        # ── 标题栏 ────────────────────────────────────────────
        cv.create_rectangle(0, 0, W, 38, fill="#0e0e20", outline="")

        name = q["name"] if q else sym
        price_s = fmt_p(q) if q else "N/A"
        pct  = q["change_pct"] if q else 0
        arrow = "▲" if pct >= 0 else "▼"
        pcol  = "#22ee77" if pct >= 0 else "#ff4444"

        cv.create_text(PAD+2, 19, text=name, anchor="w",
                       fill="#aaaacc", font=("Microsoft YaHei UI",11,"bold"))
        cv.create_text(84, 19, text=price_s, anchor="w",
                       fill="#ffffff", font=("Consolas",12,"bold"))
        cv.create_text(200, 19, text=f"{arrow}{abs(pct):.2f}%", anchor="w",
                       fill=pcol, font=("Consolas",11,"bold"))

        # 延伸价 + 状态标签
        _TAG_INFO = {
            "after":  ("盘后", "#6699ff"),
            "pre":    ("盘前", "#f0a020"),
            "season": ("夜盘", "#cc88ff"),
        }
        tag   = ex.get("after_tag","")
        ap    = ex.get("after_price")
        apct  = ex.get("after_pct") or 0
        atime = ex.get("after_time","")

        if ap and state != "REGULAR":
            acol = "#22ee77" if apct >= 0 else "#ff4444"
            tlabel, tcol = _TAG_INFO.get(tag, ("延伸", "#aaaacc"))
            # 延伸价显示在价格右侧
            cv.create_text(308, 12, anchor="w",
                           text=f"{tlabel}  ${ap:.2f}",
                           fill=acol, font=("Consolas",9,"bold"))
            cv.create_text(308, 26, anchor="w",
                           text=f"{apct:+.2f}%   {atime[-8:] if atime else ''}",
                           fill=acol, font=("Consolas",8))
            # 右上角标签用延伸色
            badge_label = tlabel
            badge_color = tcol
        else:
            badge_label = slabel
            badge_color = scolor

        cv.create_rectangle(W-76, 9, W-8, 29,
                            fill=badge_color+"22", outline=badge_color, width=1)
        cv.create_text(W-42, 19, text=badge_label, anchor="center",
                       fill=badge_color, font=("Microsoft YaHei UI",10,"bold"))

        # 关闭
        close_bg = cv.create_rectangle(W-22, 3, W-3, 18,
                                        fill="", outline="", tags="cls")
        close_tx = cv.create_text(W-5, 4, text="✕", anchor="ne",
                                   fill="#444466", font=("Arial",10), tags="cls")
        cv.tag_bind("cls","<Button-1>", lambda e: self._close())
        cv.tag_bind("cls","<Enter>", lambda e: cv.itemconfig(close_tx,fill="#ff5555"))
        cv.tag_bind("cls","<Leave>", lambda e: cv.itemconfig(close_tx,fill="#444466"))

        cv.create_line(0,38, W,38, fill="#1a1a30")

        # ── OHLC 文字行 ──────────────────────────────────────
        if q:
            o=q.get("open"); h2=q.get("high"); l2=q.get("low")
            pc=q.get("prev_close"); vol=q.get("volume","")
            if o and h2 and l2 and pc:
                info = f"  开 {o:.2f}   高 {h2:.2f}   低 {l2:.2f}   昨收 {pc:.2f}   量 {vol}"
            else:
                info = "  行情加载中..."
            cv.create_text(PAD, 48, text=info, anchor="w",
                           fill="#4a4a6a", font=("Consolas",9))

        # ── K 线区 ────────────────────────────────────────────
        ky0 = 58; ky1 = ky0 + self.KH
        cv.create_rectangle(PAD, ky0, W-PAD, ky1, fill="#060612", outline="#1a1a30")
        kl_ts = time.strftime("%H:%M:%S") if kl else "--"
        cv.create_text(PAD+4, ky0+4, text=f"日K线 (近100日)  更新 {kl_ts}", anchor="nw",
                       fill="#2a2a48", font=("Microsoft YaHei UI",8))

        if kl:
            self._draw_klines(cv, kl, q, PAD+2, ky0+16, W-PAD-2, ky1-2)
        elif not self.config.get("av_key","").strip():
            # 无Key → 单根当日蜡烛
            if q and q.get("open"):
                self._draw_single_candle(cv, q, PAD+2, ky0+16, W-PAD-2, ky1-2)
            else:
                cv.create_text(W//2, (ky0+ky1)//2,
                               text="右键 → 设置 → 填入 Alpha Vantage Key\n即可显示历史K线",
                               fill="#333355", font=("Microsoft YaHei UI",9), justify="center")
        else:
            cv.create_text(W//2, (ky0+ky1)//2, text="K线加载中...",
                           fill="#333355", font=("Microsoft YaHei UI",9))

        cv.create_line(0, ky1+2, W, ky1+2, fill="#1a1a30")

        # ── MACD 区 ───────────────────────────────────────────
        closes = [r[4] for r in kl] if kl else []
        my0 = ky1 + 6; my1 = my0 + self.MH
        cv.create_rectangle(PAD, my0, W-PAD, my1, fill="#060612", outline="#1a1a30")
        macd_ts = time.strftime("%H:%M:%S") if closes else "--"
        cv.create_text(PAD+4, my0+4, text=f"MACD 12·26·9  更新 {macd_ts}", anchor="nw",
                       fill="#2a2a48", font=("Microsoft YaHei UI",8))
        if len(closes) >= 26:
            self._draw_macd(cv, closes, PAD+2, my0+16, W-PAD-2, my1-4)
        else:
            msg = f"数据 {len(closes)}/26 日，计算MACD需要更多历史" if closes \
                  else "填入 Alpha Vantage Key 后显示MACD"
            cv.create_text(W//2, (my0+my1)//2, text=msg,
                           fill="#333355", font=("Microsoft YaHei UI",9))

        # ── 底部 ──────────────────────────────────────────────
        cv.create_text(PAD, H-5, anchor="sw",
                       text=f"更新 {time.strftime('%H:%M:%S')}   实时:腾讯证券  历史:Alpha Vantage",
                       fill="#1e1e38", font=("Consolas",8))

    # ─────────────────────────────────────────────────────────
    def _draw_klines(self, cv, kl, q, x0, y0, x1, y1):
        n = len(kl)
        if n == 0: return
        lo = min(r[3] for r in kl)
        hi = max(r[2] for r in kl)
        if hi == lo: hi += 1
        W = x1-x0; H = y1-y0
        pad_ratio = 0.06

        def px(i): return x0 + int((i+0.5)/n * W)
        def py(p): return y1 - int((p-lo)/(hi-lo) * H*(1-2*pad_ratio)) - int(H*pad_ratio)

        # 水平网格
        for frac in [0.2, 0.4, 0.6, 0.8]:
            gy = y0 + int(H*frac)
            cv.create_line(x0, gy, x1, gy, fill="#0e0e22", dash=(2,4))
            val = hi - (hi-lo)*frac
            cv.create_text(x1-1, gy, text=f"{val:.1f}", anchor="e",
                           fill="#252540", font=("Consolas",7))

        # 昨收参考线
        if q and q.get("prev_close"):
            ref_y = py(q["prev_close"])
            if y0 <= ref_y <= y1:
                cv.create_line(x0, ref_y, x1, ref_y, fill="#333366", dash=(4,3))

        bw = max(1, W//n - 1)
        for i, (date, o, h, l, c_, vol) in enumerate(kl):
            bx = px(i)
            col = "#22ee77" if c_ >= o else "#ff4444"
            # 影线
            cv.create_line(bx, py(h), bx, py(l), fill=col, width=1)
            # 实体
            top = py(max(o,c_)); bot = py(min(o,c_))
            if bot <= top: bot = top + 1
            cv.create_rectangle(bx-bw//2, top, bx+bw//2, bot,
                                 fill=col, outline="")

        # 当前价横线
        if q and q.get("price"):
            ry = py(q["price"])
            if y0 <= ry <= y1:
                cv.create_line(x0, ry, x1, ry, fill="#ffffff33", dash=(3,3))
                cv.create_text(x1-1, ry-1, text=f"{q['price']:.2f}",
                               anchor="se", fill="#ffffff77", font=("Consolas",7))

        # 盘后价横线
        ex = self.cache.get_ex(self.config.get("primary_symbol","")) or {}
        if ex.get("after_price"):
            ay = py(ex["after_price"])
            if y0 <= ay <= y1:
                tag = ex.get("after_tag","")
                acol = {"after":"#6699ff","pre":"#f0a020"}.get(tag,"#aaaaff")
                cv.create_line(x0, ay, x1, ay, fill=acol+"66", dash=(3,3))
                label = {"after":"盘后","pre":"盘前","season":"夜盘"}.get(tag,"延")
                cv.create_text(x0+2, ay-1, text=f"{label} {ex['after_price']:.2f}",
                               anchor="sw", fill=acol, font=("Consolas",7))

    # ─────────────────────────────────────────────────────────
    def _draw_single_candle(self, cv, q, x0, y0, x1, y1):
        o=q["open"]; h2=q["high"]; l2=q["low"]; c_=q["price"]
        W=x1-x0; H=y1-y0
        lo=min(l2,o,c_)*0.997; hi=max(h2,o,c_)*1.003
        if hi==lo: hi+=1
        def py(p): return y1 - int((p-lo)/(hi-lo)*H*0.88) - int(H*0.06)
        cx = x0 + W//2
        col = "#22ee77" if c_ >= o else "#ff4444"
        cv.create_line(cx, py(h2), cx, py(l2), fill=col, width=2)
        top=py(max(o,c_)); bot=py(min(o,c_))
        if bot<=top: bot=top+2
        cv.create_rectangle(cx-22, top, cx+22, bot, fill=col, outline="")
        for val, label in [(h2,"高"),(l2,"低"),(o,"开"),(c_,"现")]:
            cv.create_text(cx+30, py(val), text=f"{label} {val:.2f}",
                           anchor="w", fill="#4a4a6a", font=("Consolas",8))
        cv.create_text(x0+2, y0+2, anchor="nw",
                       text="当日单根（配置Key后显示历史100根）",
                       fill="#2a2a48", font=("Consolas",8))

    # ─────────────────────────────────────────────────────────
    def _draw_macd(self, cv, closes, x0, y0, x1, y1):
        dif, dea, bar = calc_macd(closes)
        n = len(bar)
        if n == 0: return
        W=x1-x0; H=y1-y0
        hmin=min(bar); hmax=max(bar)
        if hmax==hmin: hmin-=0.01; hmax+=0.01
        rng=hmax-hmin
        pad_r=0.06

        def px(i): return x0 + int((i+0.5)/n * W)
        def py(v): return y1 - int((v-hmin)/rng * H*(1-2*pad_r)) - int(H*pad_r)

        zero_y = py(0)
        cv.create_line(x0, zero_y, x1, zero_y, fill="#1e1e38", dash=(3,3))

        bw = max(1, W//n - 1)
        for i, v in enumerate(bar):
            bx = px(i)
            col = "#22ee77" if v >= 0 else "#ff4444"
            cv.create_rectangle(bx-bw//2, min(py(v),zero_y),
                                 bx+bw//2, max(py(v),zero_y),
                                 fill=col, outline="")

        # DIF / DEA 线
        def draw_line(vals, color, w=1):
            pts = []
            for i,v in enumerate(vals[-n:]): pts += [px(i), py(v)]
            if len(pts) >= 4:
                cv.create_line(*pts, fill=color, width=w, smooth=True)

        draw_line(dif, "#ffcc00", 1)
        draw_line(dea, "#ff8800", 1)

        # 当前值
        cv.create_text(x0+2, y1, anchor="sw",
                       text=f"DIF {dif[-1]:.3f}   DEA {dea[-1]:.3f}   MACD {bar[-1]:.3f}",
                       fill="#4a4a6a", font=("Consolas",8))


# ── 任务栏行情条 ──────────────────────────────────────────────

class TickerBar:
    def __init__(self, cfg, cache):
        self.config = cfg
        self.cache  = cache
        self._dwin  = DetailWindow(cache, cfg)
        self._root  = None
        self._cv    = None
        self._tray  = None

    def build(self):
        root = tk.Tk()
        self._root = root
        sw = root.winfo_screenwidth()
        sh = root.winfo_screenheight()
        th = get_taskbar_h()
        bh = self.config.get("bar_height", 28)
        self._sw=sw; self._sh=sh; self._th=th; self._bh=bh

        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.attributes("-alpha", self.config.get("opacity", 0.92))
        root.configure(bg=self.config.get("bg_color", "#0d0d1a"))

        # 不出现在 Alt+Tab
        try:
            hwnd = ctypes.windll.user32.GetParent(root.winfo_id())
            s = ctypes.windll.user32.GetWindowLongW(hwnd, -20)
            ctypes.windll.user32.SetWindowLongW(hwnd, -20, (s|0x80)&~0x40000)
        except: pass

        cv = tk.Canvas(root, bg=self.config.get("bg_color","#0d0d1a"),
                       highlightthickness=0, height=bh)
        cv.pack(fill="x")
        self._cv = cv

        menu = tk.Menu(root, tearoff=0, bg="#1a1a2e", fg="#ccccdd",
                       activebackground="#2a2a44", activeforeground="white",
                       font=("Microsoft YaHei UI", 9))
        menu.add_command(label="立即刷新", command=self._refresh_now)
        menu.add_command(label="设置",     command=self._open_settings)
        menu.add_separator()
        menu.add_command(label="退出",     command=self._quit)
        self._menu = menu

        cv.bind("<Button-1>", self._on_click)
        cv.bind("<Button-3>", lambda e: (self._menu.tk_popup(e.x_root, e.y_root),
                                          self._menu.grab_release()))
        self._draw()
        root.mainloop()

    def _draw(self):
        cv = self._cv
        if not cv: return
        cv.delete("all")

        sym  = self.config.get("primary_symbol","")
        q    = self.cache.get(sym)
        ex   = self.cache.get_ex(sym) or {}
        bh   = self._bh
        fnt  = tkfont.Font(family="Microsoft YaHei UI",
                           size=self.config.get("font_size",12))
        state = get_market_state()
        slabel, scolor = _MS.get(state, ("--","#555577"))

        if q:
            pct   = q["change_pct"]
            arrow = "▲" if pct >= 0 else "▼"
            pcol  = "#22ee77" if pct >= 0 else "#ff4444"

            # 根据当前时段决定显示哪个价格
            ap   = ex.get("after_price")
            apct = ex.get("after_pct") or 0
            tag  = ex.get("after_tag","")
            acol = "#22ee77" if apct >= 0 else "#ff4444"

            # tag → 标签文字和颜色
            _TAG_INFO = {
                "after":  ("盘后", "#6699ff"),
                "pre":    ("盘前", "#f0a020"),
                "season": ("夜盘", "#cc88ff"),  # 港股夜盘
            }

            if state == "REGULAR":
                # 盘中：显示实时价
                segs = [
                    (f"  {q['name']}  ", "#9999bb"),
                    (fmt_p(q) + "  ",   "#eeeeee"),
                    (f"{arrow}{abs(pct):.2f}%  ", pcol),
                    (f"[{slabel}]  ",    scolor),
                ]
            elif ap:
                # 非盘中 & 有延伸价：无论什么状态都优先显示延伸价
                tlabel, tcol = _TAG_INFO.get(tag, ("延伸", "#aaaacc"))
                segs = [
                    (f"  {q['name']}  ", "#9999bb"),
                    (f"${ap:.2f}  ",     "#eeeeee"),
                    (f"{apct:+.2f}%  ", acol),
                    (f"[{tlabel}]  ",    tcol),
                ]
            else:
                # 无延伸数据：降级显示普通收盘价
                segs = [
                    (f"  {q['name']}  ", "#9999bb"),
                    (fmt_p(q) + "  ",   "#eeeeee"),
                    (f"{arrow}{abs(pct):.2f}%  ", pcol),
                    (f"[{slabel}]  ",    scolor),
                ]
            # 刷新时间（所有时段都显示）
            ts = time.strftime("%H:%M")
            segs.append((f"{ts}  ", "#333355"))
        elif self.cache.err:
            segs = [("  网络错误  ", "#ff5555")]
        else:
            segs = [("  加载中...  ", "#666688")]

        tw = sum(fnt.measure(t) for t,_ in segs)
        tw = max(tw+8, 220)

        xp = self._sw - tw - 200
        yp = self._sh - self._th - bh
        self._root.geometry(f"{tw}x{bh}+{xp}+{yp}")
        self._cv.configure(width=tw)

        x = 0; cy = bh // 2
        for t, c in segs:
            cv.create_text(x, cy, text=t, anchor="w", fill=c, font=fnt)
            x += fnt.measure(t)

        if q:
            lc = "#22ee77" if q["change_pct"] >= 0 else "#ff4444"
            cv.create_line(0, bh-2, tw, bh-2, fill=lc, width=2)

    def refresh_display(self):
        if self._root: self._root.after(0, self._draw)

    def _on_click(self, e):
        ax = self._root.winfo_x() + e.x
        ay = self._root.winfo_y()
        self._dwin.toggle(ax, ay)

    def _refresh_now(self):
        threading.Thread(
            target=lambda: (refresh_quotes(self.config, self.cache),
                            self.refresh_display()),
            daemon=True).start()

    def _open_settings(self):
        def apply_opacity(v):
            if self._root:
                self._root.attributes("-alpha", v)
        SettingsWindow(self.config, self._on_save, apply_opacity).show()

    def _on_save(self):
        self._dwin.config = self.config
        self._draw()

    def _quit(self):
        if self._dwin._visible: self._dwin._close()
        self._root.destroy()
        if self._tray: self._tray.stop()

    def start(self, tray=None):
        self._tray = tray
        self.build()


# ── 设置窗口 ──────────────────────────────────────────────────

class SettingsWindow:
    def __init__(self, cfg, on_save=None, apply_opacity=None):
        self.config = cfg
        self.on_save = on_save
        self.apply_opacity = apply_opacity  # callable(float) 实时更新透明度

    def show(self):
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        # ── 颜色 token ───────────────────────────────────────
        C = {
            "bg":       "#0b0c14",   # 窗口底色
            "card":     "#13141f",   # 卡片/分组背景
            "border":   "#1f2133",   # 边框
            "input":    "#0e0f1a",   # 输入框背景
            "input_bd": "#2a2d45",   # 输入框边框
            "accent":   "#3d7eff",   # 主蓝
            "accent_h": "#5590ff",   # 悬停蓝
            "txt":      "#e8eaf2",   # 主文字
            "txt2":     "#7880a0",   # 次级文字
            "txt3":     "#3a3f5c",   # hint/placeholder
            "danger":   "#ff4d4d",
            "ok":       "#22dd77",
        }

        root = tk.Tk()
        root.title("设置")
        root.configure(bg=C["bg"])
        root.resizable(False, False)
        root.attributes("-topmost", True)

        W = 420  # 固定宽度

        # ── 辅助：统一字体 ───────────────────────────────────
        F_TITLE  = ("Microsoft YaHei UI", 13, "bold")
        F_LABEL  = ("Microsoft YaHei UI", 9)
        F_HINT   = ("Microsoft YaHei UI", 8)
        F_INPUT  = ("Consolas", 10)
        F_BTN    = ("Microsoft YaHei UI", 10)

        def section(parent, title):
            """分组卡片：标题 + 返回内容 frame"""
            outer = tk.Frame(parent, bg=C["bg"])
            outer.pack(fill="x", padx=16, pady=(10, 0))
            lbl = tk.Label(outer, text=title, bg=C["bg"], fg=C["txt2"],
                           font=("Microsoft YaHei UI", 8))
            lbl.pack(anchor="w", pady=(0, 4))
            card = tk.Frame(outer, bg=C["card"],
                            highlightthickness=1,
                            highlightbackground=C["border"])
            card.pack(fill="x")
            return card

        def field(parent, label, hint=""):
            """一行 label + hint，返回 (frame, entry_var)"""
            row = tk.Frame(parent, bg=C["card"])
            row.pack(fill="x", padx=14, pady=8)
            top = tk.Frame(row, bg=C["card"])
            top.pack(fill="x")
            tk.Label(top, text=label, bg=C["card"], fg=C["txt"],
                     font=F_LABEL).pack(side="left")
            if hint:
                tk.Label(top, text=hint, bg=C["card"], fg=C["txt3"],
                         font=F_HINT).pack(side="left", padx=(6,0))
            var = tk.StringVar()
            ent = tk.Entry(row, textvariable=var, bg=C["input"], fg=C["txt"],
                           insertbackground=C["txt"], font=F_INPUT,
                           relief="flat", highlightthickness=1,
                           highlightbackground=C["input_bd"],
                           highlightcolor=C["accent"])
            ent.pack(fill="x", pady=(5, 0), ipady=5)
            # 悬停边框
            ent.bind("<FocusIn>",  lambda e: ent.config(highlightbackground=C["accent"]))
            ent.bind("<FocusOut>", lambda e: ent.config(highlightbackground=C["input_bd"]))
            return row, var

        def divider(parent):
            tk.Frame(parent, bg=C["border"], height=1).pack(fill="x", padx=14)

        # ═══════════════════════════════════════════════════
        # 标题栏
        hdr = tk.Frame(root, bg=C["bg"])
        hdr.pack(fill="x", padx=16, pady=(18, 4))
        tk.Label(hdr, text="行情设置", bg=C["bg"], fg=C["txt"],
                 font=F_TITLE).pack(side="left")
        tk.Button(hdr, text="✕", bg=C["bg"], fg=C["txt3"],
                  activebackground=C["bg"], activeforeground=C["danger"],
                  font=("Arial", 11), bd=0, cursor="hand2",
                  command=lambda: root.destroy()).pack(side="right")

        # ═══════════════════════════════════════════════════
        # 分组 1：股票列表
        card1 = section(root, "股票列表")
        hints_f = tk.Frame(card1, bg=C["card"])
        hints_f.pack(fill="x", padx=14, pady=(10, 4))
        for h in ["美股  usAAPL 苹果 · usTSLA 特斯拉 · usSNDK 闪迪",
                  "港股  hk00700 腾讯 · hk09988 阿里巴巴"]:
            tk.Label(hints_f, text=h, bg=C["card"], fg=C["txt3"],
                     font=F_HINT).pack(anchor="w")

        txt = tk.Text(card1, width=46, height=7,
                      bg=C["input"], fg=C["txt"],
                      insertbackground=C["txt"],
                      font=F_INPUT, bd=0, relief="flat",
                      highlightthickness=1,
                      highlightbackground=C["input_bd"],
                      selectbackground=C["accent"],
                      pady=6, padx=8)
        txt.pack(fill="x", padx=14, pady=(0, 12))
        for it in self.config.get("symbols", []):
            txt.insert("end", f"{it['symbol']} {it.get('name','')}\n")

        divider(card1)

        _, pv = field(card1, "主显股票",  "任务栏常驻显示的代码")
        pv.set(self.config.get("primary_symbol", "usSNDK"))

        # ═══════════════════════════════════════════════════
        # 分组 2：数据源
        card2 = section(root, "数据源")
        _, av = field(card2, "Alpha Vantage Key", "历史K线 · MACD")
        av.set(self.config.get("av_key", ""))

        # ═══════════════════════════════════════════════════
        # 分组 3：显示参数
        card3 = section(root, "显示参数")

        # 刷新间隔
        row_iv = tk.Frame(card3, bg=C["card"])
        row_iv.pack(fill="x", padx=14, pady=8)
        tk.Label(row_iv, text="刷新间隔", bg=C["card"], fg=C["txt"],
                 font=F_LABEL).pack(side="left")
        tk.Label(row_iv, text="秒 · 最快 3", bg=C["card"], fg=C["txt3"],
                 font=F_HINT).pack(side="left", padx=6)
        iv = tk.StringVar(value=str(self.config.get("refresh_interval", 10)))
        iv_ent = tk.Entry(row_iv, textvariable=iv, width=5,
                          bg=C["input"], fg=C["txt"],
                          insertbackground=C["txt"], font=F_INPUT,
                          relief="flat", highlightthickness=1,
                          highlightbackground=C["input_bd"],
                          highlightcolor=C["accent"], justify="center")
        iv_ent.pack(side="right", ipady=4)
        iv_ent.bind("<FocusIn>",  lambda e: iv_ent.config(highlightbackground=C["accent"]))
        iv_ent.bind("<FocusOut>", lambda e: iv_ent.config(highlightbackground=C["input_bd"]))

        divider(card3)

        # 透明度滑块
        row_op = tk.Frame(card3, bg=C["card"])
        row_op.pack(fill="x", padx=14, pady=10)
        tk.Label(row_op, text="透明度", bg=C["card"], fg=C["txt"],
                 font=F_LABEL).pack(side="left")

        ov = tk.DoubleVar(value=self.config.get("opacity", 0.92))
        op_val = tk.Label(row_op, text=f"{ov.get():.0%}",
                          bg=C["card"], fg=C["accent"],
                          font=("Consolas", 10, "bold"), width=4)
        op_val.pack(side="right")

        def on_op(val):
            v = round(float(val), 2)
            op_val.config(text=f"{v:.0%}")
            if self.apply_opacity:
                self.apply_opacity(v)

        sl = tk.Scale(row_op, from_=0.3, to=1.0, resolution=0.05,
                      orient="horizontal", variable=ov,
                      bg=C["card"], fg=C["txt2"],
                      troughcolor=C["input"], activebackground=C["accent"],
                      highlightthickness=0, bd=0,
                      length=220, showvalue=False,
                      command=on_op)
        sl.pack(side="left", padx=(8, 4))

        # ═══════════════════════════════════════════════════
        # 底部按钮
        def save():
            lines = txt.get("1.0", "end").strip().splitlines()
            syms = []
            for l in lines:
                pts = l.strip().split(maxsplit=1)
                if pts and pts[0]:
                    syms.append({"symbol": pts[0],
                                 "name": pts[1] if len(pts) > 1 else pts[0]})
            self.config["symbols"]          = syms
            self.config["primary_symbol"]   = pv.get().strip()
            self.config["av_key"]           = av.get().strip()
            self.config["opacity"]          = max(0.3, min(1.0, ov.get()))
            try:
                self.config["refresh_interval"] = max(3, min(600, int(iv.get())))
            except ValueError:
                self.config["refresh_interval"] = 10
            save_config(self.config)
            if self.on_save: self.on_save()
            root.destroy()

        btn_row = tk.Frame(root, bg=C["bg"])
        btn_row.pack(fill="x", padx=16, pady=(14, 18))

        # 保存按钮（带悬停）
        btn_save = tk.Button(btn_row, text="保存", command=save,
                             bg=C["accent"], fg="white",
                             activebackground=C["accent_h"], activeforeground="white",
                             font=F_BTN, padx=24, pady=7, bd=0, cursor="hand2",
                             relief="flat")
        btn_save.pack(side="left")

        btn_cancel = tk.Button(btn_row, text="取消", command=root.destroy,
                               bg=C["card"], fg=C["txt2"],
                               activebackground=C["border"], activeforeground=C["txt"],
                               font=F_BTN, padx=16, pady=7, bd=0, cursor="hand2",
                               relief="flat",
                               highlightthickness=1, highlightbackground=C["border"])
        btn_cancel.pack(side="left", padx=(10, 0))

        root.update_idletasks()
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        ww, wh = root.winfo_reqwidth(), root.winfo_reqheight()
        root.geometry(f"{ww}x{wh}+{(sw-ww)//2}+{(sh-wh)//2}")
        root.mainloop()


# ── 托盘 ──────────────────────────────────────────────────────

def make_tray_icon():
    img = Image.new("RGBA",(64,64),(0,0,0,0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([0,0,63,63], radius=10, fill=(20,20,50,230))
    try: f = ImageFont.truetype("arial.ttf",12)
    except: f = ImageFont.load_default()
    d.text((10,22),"行情",font=f,fill="white")
    return img


# ── 主程序 ────────────────────────────────────────────────────

class App:
    def __init__(self):
        self.config = load_config()
        self.cache  = Cache()
        self._stop  = threading.Event()
        self._bar   = None

    def _loop(self):
        # 启动时立刻拉一次 K 线
        threading.Thread(target=refresh_klines,
                         args=(self.config, self.cache), daemon=True).start()
        kl_last = time.time()

        while not self._stop.is_set():
            refresh_quotes(self.config, self.cache)
            if self._bar:
                self._bar.refresh_display()

            # K 线每小时更新一次（AV 免费版限速 25次/天）
            if time.time() - kl_last >= 3600:
                threading.Thread(target=refresh_klines,
                                 args=(self.config, self.cache), daemon=True).start()
                kl_last = time.time()

            self._stop.wait(self.config.get("refresh_interval", 30))

    def run(self):
        threading.Thread(target=self._loop, daemon=True).start()
        icon = make_tray_icon()
        menu = pystray.Menu(
            pystray.MenuItem("设置", lambda i,it: SettingsWindow(self.config).show()),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("退出", self._quit),
        )
        tray = pystray.Icon("StockBar", icon, "股票行情 (右键退出)", menu)
        threading.Thread(target=tray.run, daemon=True).start()
        self._bar = TickerBar(self.config, self.cache)
        self._bar.start(tray)

    def _quit(self, icon=None, item=None):
        self._stop.set()
        if icon: icon.stop()
        if self._bar and self._bar._root:
            try: self._bar._root.after(0, self._bar._root.destroy)
            except: pass

if __name__ == "__main__":
    App().run()

"""内置指标 (Pine Script v4 逐行移植)

1. IDEAL BB with MA (With Alerts) by Adarsh  + HULL TREND WITH KAHLMAN
2. WT_X  Oscilador WaveTrend

约定: 所有序列与 K 线等长；缺值用 NaN 表示 (输出 JSON 时转为 None)。
Pine 内置函数语义:
  sma/wma/stdev  前 length-1 根为 na；窗口内含 na 则为 na
  ema/rma        以第一个完整窗口的 sma 为种子，之后递推 (与 TradingView 一致)
  stdev          总体标准差 (biased)
  vwap           按交易日锚定的累计 hlc3*vol / vol
"""
from __future__ import annotations

import math
import time
from typing import Any, Dict, List, Optional, Sequence

NaN = float("nan")


def _isna(v: float) -> bool:
    return v is None or (isinstance(v, float) and math.isnan(v))


def nz(v: float, d: float = 0.0) -> float:
    return d if _isna(v) else v


# ---------------- Pine 内置函数 ----------------
def sma(src: Sequence[float], n: int) -> List[float]:
    n = max(1, int(n))
    out = [NaN] * len(src)
    for i in range(n - 1, len(src)):
        w = src[i - n + 1 : i + 1]
        if any(_isna(x) for x in w):
            continue
        out[i] = sum(w) / n
    return out


def ema(src: Sequence[float], n: int) -> List[float]:
    n = max(1, int(n))
    alpha = 2.0 / (n + 1)
    out = [NaN] * len(src)
    prev = NaN
    seed = sma(src, n)
    for i, x in enumerate(src):
        if _isna(prev):
            prev = seed[i]
        elif not _isna(x):
            prev = alpha * x + (1 - alpha) * prev
        else:
            prev = NaN
        out[i] = prev
    return out


def wma(src: Sequence[float], n: int) -> List[float]:
    n = max(1, int(n))
    denom = n * (n + 1) / 2.0
    out = [NaN] * len(src)
    for i in range(n - 1, len(src)):
        w = src[i - n + 1 : i + 1]
        if any(_isna(x) for x in w):
            continue
        out[i] = sum(x * (k + 1) for k, x in enumerate(w)) / denom
    return out


def vwma(src: Sequence[float], vol: Sequence[float], n: int) -> List[float]:
    num = sma([s * v if not _isna(s) else NaN for s, v in zip(src, vol)], n)
    den = sma(list(vol), n)
    return [a / b if not _isna(a) and not _isna(b) and b != 0 else NaN for a, b in zip(num, den)]


def stdev(src: Sequence[float], n: int) -> List[float]:
    n = max(1, int(n))
    out = [NaN] * len(src)
    for i in range(n - 1, len(src)):
        w = src[i - n + 1 : i + 1]
        if any(_isna(x) for x in w):
            continue
        m = sum(w) / n
        out[i] = math.sqrt(sum((x - m) ** 2 for x in w) / n)
    return out


def shift(src: Sequence[float], k: int) -> List[float]:
    """src[k] (k 根之前的值)"""
    return [src[i - k] if i - k >= 0 else NaN for i in range(len(src))]


def rising(src: Sequence[float], n: int) -> List[bool]:
    out = []
    for i in range(len(src)):
        if i < n or _isna(src[i]):
            out.append(False)
            continue
        prev = src[i - n : i]
        out.append(all(not _isna(p) and src[i] > p for p in prev))
    return out


def falling(src: Sequence[float], n: int) -> List[bool]:
    out = []
    for i in range(len(src)):
        if i < n or _isna(src[i]):
            out.append(False)
            continue
        prev = src[i - n : i]
        out.append(all(not _isna(p) and src[i] < p for p in prev))
    return out


def crossover(x: Sequence[float], y: Sequence[float]) -> List[bool]:
    out = [False] * len(x)
    for i in range(1, len(x)):
        a, b, a1, b1 = x[i], y[i], x[i - 1], y[i - 1]
        if any(_isna(v) for v in (a, b, a1, b1)):
            continue
        out[i] = a > b and a1 <= b1
    return out


def crossunder(x: Sequence[float], y: Sequence[float]) -> List[bool]:
    out = [False] * len(x)
    for i in range(1, len(x)):
        a, b, a1, b1 = x[i], y[i], x[i - 1], y[i - 1]
        if any(_isna(v) for v in (a, b, a1, b1)):
            continue
        out[i] = a < b and a1 >= b1
    return out


def vwap_session(bars: Sequence[Dict[str, Any]]) -> List[float]:
    """vwap(hlc3): 以本地交易日为锚，每日重置"""
    out = []
    cum_pv = cum_v = 0.0
    last_day = None
    for b in bars:
        day = time.strftime("%Y%m%d", time.localtime(int(b["time"])))
        if day != last_day:
            cum_pv = cum_v = 0.0
            last_day = day
        tp = (b["high"] + b["low"] + b["close"]) / 3.0
        v = float(b.get("volume", 0) or 0)
        cum_pv += tp * v
        cum_v += v
        out.append(cum_pv / cum_v if cum_v > 0 else tp)
    return out


def source_series(bars: Sequence[Dict[str, Any]], name: str) -> List[float]:
    name = (name or "close").lower()
    if name == "hl2":
        return [(b["high"] + b["low"]) / 2.0 for b in bars]
    if name == "hlc3":
        return [(b["high"] + b["low"] + b["close"]) / 3.0 for b in bars]
    if name == "ohlc4":
        return [(b["open"] + b["high"] + b["low"] + b["close"]) / 4.0 for b in bars]
    if name in ("open", "high", "low", "close"):
        return [float(b[name]) for b in bars]
    return [float(b["close"]) for b in bars]


# ---------------- Indicator 1: IDEAL BB with MA + Hull/Kahlman ----------------
IDEAL_DEFAULTS: Dict[str, Any] = {
    "length1": 48, "length2": 9, "ma_type": "EMA", "source": "hl2",
    "vwap_len": 1, "vwap_source": "close", "vwap_offset": 0,
    "bb_period": 20, "bb_mult": 2.0,
    "hull_src": "hl2", "hull_len": 24, "hull_gain": 5000, "use_kahlman": True, "show_cross": True,
}


def _get_ma(kind: str, src: List[float], vol: List[float], n: int) -> List[float]:
    kind = (kind or "EMA").upper()
    if kind == "SMA":
        return sma(src, n)
    if kind == "VWMA":
        return vwma(src, vol, n)
    if kind == "WMA":
        return wma(src, n)
    return ema(src, n)


def _hma(src: List[float], length: float) -> List[float]:
    half = wma(src, int(length / 2))
    full = wma(src, int(length))
    diff = [2 * a - b if not _isna(a) and not _isna(b) else NaN for a, b in zip(half, full)]
    return wma(diff, int(round(math.sqrt(length))))


def _hma3(close: List[float], length: float) -> List[float]:
    # Pine 原文: p = lengthhull/2; wma(wma(close,p/3)*3 - wma(close,p/2) - wma(close,p), p)  (注意使用 close)
    p = length / 2
    a = wma(close, int(p / 3))
    b = wma(close, int(p / 2))
    c = wma(close, int(p))
    diff = [x * 3 - y - z if not any(_isna(v) for v in (x, y, z)) else NaN for x, y, z in zip(a, b, c)]
    return wma(diff, int(p))


def _kahlman(x: List[float], g: float) -> List[float]:
    out = [NaN] * len(x)
    kf_prev = NaN
    velo_prev = NaN
    k1 = math.sqrt((g / 10000.0) * 2)
    k2 = g / 10000.0
    for i, xi in enumerate(x):
        base = nz(kf_prev, xi)
        dk = xi - base if not _isna(xi) and not _isna(base) else NaN
        smooth = base + dk * k1 if not _isna(dk) else NaN
        velo = nz(velo_prev, 0.0) + k2 * dk if not _isna(dk) else NaN
        kf = smooth + velo if not _isna(smooth) and not _isna(velo) else NaN
        out[i] = kf
        kf_prev, velo_prev = kf, velo
    return out


def compute_ideal(bars: Sequence[Dict[str, Any]], params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    p = {**IDEAL_DEFAULTS, **(params or {})}
    n = len(bars)
    close = [float(b["close"]) for b in bars]
    vol = [float(b.get("volume", 0) or 0) for b in bars]
    src = source_series(bars, p["source"])

    # NMA (Moving Average 3.0)
    l1, l2 = int(p["length1"]), int(p["length2"])
    lam = l1 / l2
    alpha = lam * (l1 - 1) / (l1 - lam) if l1 != lam else 0.0
    ma1 = _get_ma(p["ma_type"], src, vol, l1)
    ma2 = _get_ma(p["ma_type"], ma1, vol, l2)
    nma = [(1 + alpha) * a - alpha * b if not _isna(a) and not _isna(b) else NaN for a, b in zip(ma1, ma2)]

    # VWAP (hlc3, 日内锚定)
    vw = vwap_session(bars)

    # Bollinger: sma(close,20) ± 2*stdev
    bp, bm = int(p["bb_period"]), float(p["bb_mult"])
    basis = sma(close, bp)
    dev = stdev(close, bp)
    upper = [a + bm * d if not _isna(a) and not _isna(d) else NaN for a, d in zip(basis, dev)]
    lower = [a - bm * d if not _isna(a) and not _isna(d) else NaN for a, d in zip(basis, dev)]

    # Hull + Kahlman
    hsrc = source_series(bars, p["hull_src"])
    hl = float(p["hull_len"])
    a_raw = _hma(hsrc, hl)
    b_raw = _hma3(close, hl)
    if p["use_kahlman"]:
        a_s = _kahlman(a_raw, float(p["hull_gain"]))
        b_s = _kahlman(b_raw, float(p["hull_gain"]))
    else:
        a_s, b_s = a_raw, b_raw

    crossup = [False] * n
    crossdn = [False] * n
    for i in range(1, n):
        a, b, a1, b1 = a_s[i], b_s[i], a_s[i - 1], b_s[i - 1]
        if any(_isna(v) for v in (a, b, a1, b1)):
            continue
        crossdn[i] = a > b and a1 < b1
        crossup[i] = b > a and b1 < a1

    # plotshape(..., offset=-1): 信号画在前一根 K 线上
    buy_idx = [i - 1 for i in range(1, n) if crossup[i]] if p["show_cross"] else []
    sell_idx = [i - 1 for i in range(1, n) if crossdn[i]] if p["show_cross"] else []

    return {
        "nma": nma, "vwap": vw, "bb_basis": basis, "bb_upper": upper, "bb_lower": lower,
        "hull_a": a_s, "hull_b": b_s,
        "hull_up": [(not _isna(a) and not _isna(b) and b > a) for a, b in zip(a_s, b_s)],
        "crossup": crossup, "crossdn": crossdn, "buy_idx": buy_idx, "sell_idx": sell_idx,
    }


# ---------------- Indicator 2: WT_X Oscilador WaveTrend ----------------
WTX_DEFAULTS: Dict[str, Any] = {
    "n1": 10, "n2": 21, "reaction_wt": 1, "nsc": 53, "nsv": -53,
    "only_ob_sell": True, "only_os_buy": True,
    "show_hist": True, "show_signal": False, "color_bars": True,
    "show_div_reg_bull": False, "show_div_reg_bear": False,
    "show_div_hid_bull": False, "show_div_hid_bear": False, "show_div_labels": True,
    "show_extra_ma": False, "extra_ma_type": "EMA", "extra_ma_len": 200, "extra_ma_reaction": 1,
}


def _smma(src: List[float], n: int) -> List[float]:
    out = [NaN] * len(src)
    s = sma(src, n)
    prev = NaN
    for i, x in enumerate(src):
        v = s[i] if _isna(prev) else (prev * (n - 1) + x) / n
        out[i] = v
        prev = v
    return out


def _supersmoother(src: List[float], n: int) -> List[float]:
    a1 = math.exp(-1.414 * 3.14159 / n)
    b1 = 2 * a1 * math.cos(1.414 * 3.14159 / n)
    c2, c3 = b1, -a1 * a1
    c1 = 1 - c2 - c3
    out = [NaN] * len(src)
    for i, x in enumerate(src):
        x1 = src[i - 1] if i >= 1 else NaN
        v1 = out[i - 1] if i >= 1 else NaN
        v2 = out[i - 2] if i >= 2 else NaN
        if _isna(x):
            out[i] = NaN
            continue
        out[i] = c1 * (x + nz(x1)) / 2 + c2 * nz(v1) + c3 * nz(v2)
    return out


def _variant(kind: str, src: List[float], vol: List[float], n: int) -> List[float]:
    kind = (kind or "EMA").upper()
    n = max(1, int(n))
    if kind == "EMA":
        return ema(src, n)
    if kind == "WMA":
        return wma(src, n)
    if kind == "VWMA":
        return vwma(src, vol, n)
    if kind == "SMMA":
        return _smma(src, n)
    if kind == "DEMA":
        e = ema(src, n)
        e2 = ema(e, n)
        return [2 * a - b if not _isna(a) and not _isna(b) else NaN for a, b in zip(e, e2)]
    if kind == "TEMA":
        e = ema(src, n)
        e2 = ema(e, n)
        e3 = ema(e2, n)
        return [3 * (a - b) + c if not any(_isna(v) for v in (a, b, c)) else NaN for a, b, c in zip(e, e2, e3)]
    if kind == "HULLMA":
        return _hma(src, n)
    if kind == "SSMA":
        return _supersmoother(src, n)
    if kind == "ZEMA":
        e = ema(src, n)
        e2 = ema(e, n)
        return [a + a - b if not _isna(a) and not _isna(b) else NaN for a, b in zip(e, e2)]
    if kind == "TMA":
        return sma(sma(src, n), n)
    return sma(src, n)


def _direction(series: List[float], reaction: int) -> List[int]:
    r = rising(series, reaction)
    f = falling(series, reaction)
    out, prev = [], 0
    for i in range(len(series)):
        d = 1 if r[i] else (-1 if f[i] else prev)
        out.append(d)
        prev = d
    return out


def _truthy(v: float) -> bool:
    return not _isna(v) and v != 0


def compute_wtx(bars: Sequence[Dict[str, Any]], params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    p = {**WTX_DEFAULTS, **(params or {})}
    n = len(bars)
    high = [float(b["high"]) for b in bars]
    low = [float(b["low"]) for b in bars]
    vol = [float(b.get("volume", 0) or 0) for b in bars]
    ap = [(b["high"] + b["low"] + b["close"]) / 3.0 for b in bars]

    n1, n2 = int(p["n1"]), int(p["n2"])
    esa = ema(ap, n1)
    d = ema([abs(a - e) if not _isna(e) else NaN for a, e in zip(ap, esa)], n1)
    ci = [(a - e) / (0.015 * dd) if not _isna(e) and not _isna(dd) and dd != 0 else NaN for a, e, dd in zip(ap, esa, d)]
    wt1 = ema(ci, n2)
    wt2 = sma(wt1, 4)

    direction = _direction(wt1, int(p["reaction_wt"]))

    nsc, nsv = float(p["nsc"]), float(p["nsv"])
    midpoint = (nsc + nsv) / 2
    ploff = (nsc - midpoint) / 8

    co = crossover(wt1, wt2)
    cu = crossunder(wt1, wt2)
    only_sell, only_buy = bool(p["only_ob_sell"]), bool(p["only_os_buy"])
    venta = [cu[i] and wt1[i] >= nsc and only_sell for i in range(n)]
    venta_1 = [cu[i] and not only_sell for i in range(n)]
    compra = [co[i] and wt1[i] <= nsv and only_buy for i in range(n)]
    compra_1 = [co[i] and not only_buy for i in range(n)]
    wt2_1 = shift(wt2, 1)
    sell_dots = [wt2_1[i] + ploff if (venta[i] or venta_1[i]) and not _isna(wt2_1[i]) else NaN for i in range(n)]
    buy_dots = [wt2_1[i] - ploff if (compra[i] or compra_1[i]) and not _isna(wt2_1[i]) else NaN for i in range(n)]
    hist = [a - b if p["show_hist"] and not _isna(a) and not _isna(b) else NaN for a, b in zip(wt1, wt2)]

    bar_colors: List[Optional[str]] = [None] * n
    if p["color_bars"]:
        for i in range(n):
            if compra[i] or compra_1[i]:
                bar_colors[i] = "#00FF00"
            if venta[i] or venta_1[i]:
                bar_colors[i] = "#FF0000"  # Pine 中后一个 barcolor 覆盖前一个

    # ---- 分形与背离 ----
    def w(i: int, k: int, arr: List[float]) -> float:
        return arr[i - k] if i - k >= 0 else NaN

    fractal_top = [NaN] * n
    fractal_bot = [NaN] * n
    for i in range(4, n):
        s0, s1, s2, s3, s4 = wt1[i], wt1[i - 1], wt1[i - 2], wt1[i - 3], wt1[i - 4]
        if any(_isna(v) for v in (s0, s1, s2, s3, s4)):
            continue
        if s4 < s2 and s3 < s2 and s2 > s1 and s2 > s0:
            fractal_top[i] = s2
        elif s4 > s2 and s3 > s2 and s2 < s1 and s2 < s0:
            fractal_bot[i] = s2

    def valuewhen(cond: List[float], val_fn) -> List[float]:
        out, last = [NaN] * n, NaN
        for i in range(n):
            if _truthy(cond[i]):
                last = val_fn(i)
            out[i] = last
        return out

    high_prev = shift(valuewhen(fractal_top, lambda i: w(i, 2, wt1)), 2)
    high_price = shift(valuewhen(fractal_top, lambda i: w(i, 2, high)), 2)
    low_prev = shift(valuewhen(fractal_bot, lambda i: w(i, 2, wt1)), 2)
    low_price = shift(valuewhen(fractal_bot, lambda i: w(i, 2, low)), 2)

    divs: List[Dict[str, Any]] = []  # {idx(已含 offset=-2), kind, y, label_y, prev_idx, prev_y}
    last_top: Optional[int] = None
    last_bot: Optional[int] = None
    for i in range(2, n):
        prev_top, prev_bot = last_top, last_bot
        if _truthy(fractal_top[i]):
            last_top = i
        if _truthy(fractal_bot[i]):
            last_bot = i
        h2, l2, wt_2 = w(i, 2, high), w(i, 2, low), w(i, 2, wt1)
        wt_1 = w(i, 1, wt1)
        if _truthy(fractal_top[i]) and not any(_isna(v) for v in (high_price[i], high_prev[i])):
            if p["show_div_reg_bear"] and h2 > high_price[i] and wt_2 < high_prev[i]:
                divs.append({"idx": i - 2, "kind": "reg_bear", "prev_idx": (prev_top - 2) if prev_top is not None else None, "prev_y": wt1[prev_top - 2] if prev_top is not None else None, "y": wt_2, "label_y": wt_1 + ploff, "text": "🐻 R"})
            if p["show_div_hid_bear"] and h2 < high_price[i] and wt_2 > high_prev[i]:
                divs.append({"idx": i - 2, "kind": "hid_bear", "prev_idx": (prev_top - 2) if prev_top is not None else None, "prev_y": wt1[prev_top - 2] if prev_top is not None else None, "y": wt_2, "label_y": wt_1 + ploff, "text": "🐻 O"})
        if _truthy(fractal_bot[i]) and not any(_isna(v) for v in (low_price[i], low_prev[i])):
            if p["show_div_reg_bull"] and l2 < low_price[i] and wt_2 > low_prev[i]:
                divs.append({"idx": i - 2, "kind": "reg_bull", "prev_idx": (prev_bot - 2) if prev_bot is not None else None, "prev_y": wt1[prev_bot - 2] if prev_bot is not None else None, "y": wt_2, "label_y": wt_1 - ploff, "text": "🐂 R"})
            if p["show_div_hid_bull"] and l2 > low_price[i] and wt_2 < low_prev[i]:
                divs.append({"idx": i - 2, "kind": "hid_bull", "prev_idx": (prev_bot - 2) if prev_bot is not None else None, "prev_y": wt1[prev_bot - 2] if prev_bot is not None else None, "y": wt_2, "label_y": wt_1 - ploff, "text": "🐂 O"})
    if not p["show_div_labels"]:
        for dv in divs:
            dv["text"] = ""

    # ---- 额外均线 ----
    extra = _variant(p["extra_ma_type"], wt1, vol, int(p["extra_ma_len"])) if p["show_extra_ma"] else [NaN] * n
    extra_dir = _direction(extra, int(p["extra_ma_reaction"])) if p["show_extra_ma"] else [0] * n

    return {
        "wt1": wt1, "wt2": wt2 if p["show_signal"] else [NaN] * n, "direction": direction,
        "hist": hist, "sell_dots": sell_dots, "buy_dots": buy_dots, "bar_colors": bar_colors,
        "divs": divs, "extra_ma": extra, "extra_dir": extra_dir,
        "nsc": nsc, "nsv": nsv,
    }


# ---------------- Indicator 3: Ehlers-Smoothed Stochastic RSI [Krypt] (Pine v3) ----------------
ESRSI_DEFAULTS: Dict[str, Any] = {
    "smoothK": 10, "smoothD": 3, "lengthRSI": 14, "lengthStoch": 14, "showsignals": True, "src": "close",
}


def _safe_div(a: float, b: float) -> float:
    """Pine: 除数为 0 或任一为 na → na"""
    if _isna(a) or _isna(b) or b == 0:
        return NaN
    return a / b


def _pine_max(a: float, b: float) -> float:
    return NaN if _isna(a) or _isna(b) else max(a, b)


def _pine_min(a: float, b: float) -> float:
    return NaN if _isna(a) or _isna(b) else min(a, b)


def _change(src: List[float], k: int) -> List[float]:
    return [src[i] - src[i - k] if i - k >= 0 and not _isna(src[i]) and not _isna(src[i - k]) else NaN
            for i in range(len(src))]


def _xrma(src: List[float], length: int) -> List[float]:
    out, prev = [], NaN
    for x in src:
        v = (x + (length - 1) * nz(prev, x)) / length if not _isna(x) else NaN
        out.append(v)
        prev = v
    return out


def _xrsi(src: List[float], length: int) -> List[float]:
    msig = [nz(v, 0.0) for v in _change(src, 1)]
    up = _xrma([max(m, 0.0) for m in msig], length)
    dn = _xrma([max(-m, 0.0) for m in msig], length)
    out = []
    for u, d in zip(up, dn):
        rs = _safe_div(u, d)
        out.append(100.0 - 100.0 / (1.0 + rs) if not _isna(rs) else NaN)
    return out


def _xextreme(src: List[float], length: int, fn) -> List[float]:
    out = []
    for i in range(len(src)):
        x = src[i]
        for k in range(1, length):
            if i - k < 0:
                break  # 超出历史 → src[i] 为 na → break
            v = src[i - k]
            if _isna(v):
                break
            x = fn(x, v)
        out.append(x)
    return out


def _ehlers_ss(src: List[float], lower: float) -> List[float]:
    a1 = math.exp(-PI * math.sqrt(2) / lower)
    coeff2 = 2 * a1 * math.cos(math.sqrt(2) * PI / lower)
    coeff3 = -(a1 ** 2)
    coeff1 = (1 - coeff2 - coeff3) / 2
    out: List[float] = []
    for i, x in enumerate(src):
        x1 = src[i - 1] if i >= 1 else NaN
        f1 = out[i - 1] if i >= 1 else NaN
        f2 = out[i - 2] if i >= 2 else NaN
        if _isna(x) or _isna(f1) or _isna(f2):
            v = NaN
        else:
            v = coeff1 * (x + nz(x1, x)) + coeff2 * f1 + coeff3 * f2
        out.append(x if _isna(v) else v)  # nz(..., src)
    return out


PI = 3.14159265359


def compute_esrsi(bars: Sequence[Dict[str, Any]], params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    p = {**ESRSI_DEFAULTS, **(params or {})}
    n = len(bars)
    src = source_series(bars, p["src"])
    # price = log(drop1st(src)): 第一根为 na；非正价格取 log 无意义 → na
    price = [NaN if i == 0 or _isna(src[i - 1]) or _isna(src[i]) or src[i] <= 0 else math.log(src[i]) for i in range(n)]
    rsi1 = _xrsi(price, int(p["lengthRSI"]))
    ls = int(p["lengthStoch"])
    lo = _xextreme(rsi1, ls, _pine_min)
    hi = _xextreme(rsi1, ls, _pine_max)
    raw = []
    for c, l, h in zip(rsi1, lo, hi):
        st = _safe_div(100 * (c - l) if not _isna(c) and not _isna(l) else NaN, h - l if not _isna(h) and not _isna(l) else NaN)
        raw.append(_pine_min(_pine_max(st, 0.0), 100.0))
    sig = _ehlers_ss(raw, float(p["smoothK"]))
    ma = sma(sig, int(p["smoothD"]))

    mm1 = _change(_change(ma, 1), 1)
    mm2 = _change(_change(ma, 2), 2)
    ms1 = _change(_change(sig, 1), 1)
    ms2 = _change(_change(sig, 2), 2)
    co = crossover(sig, ma)
    cu = crossunder(sig, ma)
    midpoint, ploff = 50.0, 4.0
    show = bool(p["showsignals"])
    buy = [False] * n
    sell = [False] * n
    for i in range(1, n):
        if not show or any(_isna(v) for v in (mm1[i], mm2[i], ms1[i], ms2[i], sig[i - 1])):
            continue
        sell[i] = (mm1[i] + ms1[i] < 0 and mm2[i] + ms2[i] < 0) and cu[i] and sig[i - 1] > midpoint
        buy[i] = (mm1[i] + ms1[i] > 0 and mm2[i] + ms2[i] > 0) and co[i] and sig[i - 1] < midpoint
    buy_dots = [sig[i - 1] - ploff if buy[i] else NaN for i in range(n)]
    sell_dots = [sig[i - 1] + ploff if sell[i] else NaN for i in range(n)]
    return {
        "sig": sig, "ma": ma, "buysignals": buy, "sellsignals": sell,
        "buy_dots": buy_dots, "sell_dots": sell_dots, "ob": 80, "os": 20, "params": p,
    }


def _clean(v: Any) -> Any:
    if isinstance(v, float):
        return None if math.isnan(v) or math.isinf(v) else round(v, 6)
    if isinstance(v, list):
        return [_clean(x) for x in v]
    if isinstance(v, dict):
        return {k: _clean(x) for k, x in v.items()}
    return v


def compute_all(bars: Sequence[Dict[str, Any]], ideal_params=None, wtx_params=None, esrsi_params=None) -> Dict[str, Any]:
    bars = [b for b in bars if b and b.get("close") is not None]
    return _clean({
        "times": [int(b["time"]) for b in bars],
        "ideal": compute_ideal(bars, ideal_params) if bars else {},
        "wtx": compute_wtx(bars, wtx_params) if bars else {},
        "esrsi": compute_esrsi(bars, esrsi_params) if bars else {},
    })

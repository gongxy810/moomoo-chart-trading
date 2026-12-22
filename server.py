"""
Moomoo OpenD 多窗口日内期权图表交易执行台 (后端服务)
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import sys
import threading
import time
import urllib.parse
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from zoneinfo import ZoneInfo

import config
import indicators

MOOMOO_AVAILABLE = False
MOOMOO_IMPORT_ERR = ""

try:
    from moomoo import (
        CurKlineHandlerBase,
        KLType,
        ModifyOrderOp,
        OpenQuoteContext,
        OpenSecTradeContext,
        OrderBookHandlerBase,
        OrderType,
        RET_OK,
        SecurityFirm,
        StockQuoteHandlerBase,
        SubType,
        TimeInForce,
        TradeDealHandlerBase,
        TradeOrderHandlerBase,
        TickerHandlerBase,
        TrdEnv,
        TrdMarket,
        TrdSide,
    )
    MOOMOO_AVAILABLE = True
except Exception as exc:
    MOOMOO_AVAILABLE = False
    MOOMOO_IMPORT_ERR = str(exc)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("OptionDesk")

STATIC_DIR = Path(__file__).parent / "static"
# 「成交后挂出 TP/SL」与本地止损只存在于本服务内，落盘以便重启后恢复 (模拟盘 / 实盘分开存放)
PROTECT_FILE = Path(__file__).parent / "protection_state.json"

# 前端周期 id -> (订阅类型 SubType 名, 历史 K 线 KLType 名, 拉取根数)
# 30秒: OpenD 无原生 30s K 线，订阅逐笔 TICKER 在本地聚合
# 5日: OpenD 无原生 5 日分时，使用 5 分 K 截取最近 5 个交易日
KTYPE_DEFS: Dict[str, Tuple[str, Optional[str], int]] = {
    "30s": ("TICKER", None, 1000),
    "1m": ("K_1M", "K_1M", 1000),
    "3m": ("K_3M", "K_3M", 1000),
    "5m": ("K_5M", "K_5M", 1000),
    "10m": ("K_10M", "K_10M", 1000),
    "15m": ("K_15M", "K_15M", 1000),
    "30m": ("K_30M", "K_30M", 1000),
    "60m": ("K_60M", "K_60M", 1000),
    "5d": ("K_5M", "K_5M", 1000),
    "day": ("K_DAY", "K_DAY", 1000),
    "week": ("K_WEEK", "K_WEEK", 1000),
    "month": ("K_MON", "K_MON", 1000),
    "quarter": ("K_QUARTER", "K_QUARTER", 1000),
    "year": ("K_YEAR", "K_YEAR", 1000),
}
DEFAULT_KTYPE = "1m"
MAX_BARS = 1000
# 期权不支持的周期 -> (由哪个已支持周期聚合, 聚合规则: 秒数 或 W/M/Q/Y 日历周期)
OPTION_AGG_FALLBACK: Dict[str, Tuple[str, Any]] = {
    "3m": ("1m", 180),
    "10m": ("5m", 600),
    "30m": ("15m", 1800),
    "60m": ("15m", 3600),
    "week": ("day", "W"),
    "month": ("day", "M"),
    "quarter": ("day", "Q"),
    "year": ("day", "Y"),
}
SUB_MIN_HOLD_SEC = 62  # OpenD 规定订阅满 1 分钟后才能退订
SNAPSHOT_MAX_PER_30S = 55  # 快照接口频控 (官方 60 次/30 秒，留余量)
# 合约处于这些市场状态时视为休市，图内买卖按钮置灰 (其余状态及未知状态由有无盘口报价决定)
CLOSED_MARKET_STATES = {
    "CLOSED", "WAITING_OPEN", "PRE_MARKET_BEGIN", "PRE_MARKET_END",
    "AFTER_HOURS_BEGIN", "AFTER_HOURS_END", "OVERNIGHT",
}


NO_SHORT_MSG = "已开启禁止卖空保护：当前无可用多头持仓，禁止卖出开空"
VERIFY_MAX_PER_30S = 5  # 卖出核验强制刷新的次数上限 (OpenD 限 10 次/30 秒，其余留给平仓)；超出后读 OpenD 缓存


def normalize_underlying_code(raw: str) -> str:
    sym = raw.strip().upper()
    if sym.startswith("US."):
        sym = sym[3:]
    alias_map = {
        "NDQ": "NDX",
        "SPXW": "SPX",
    }
    sym = alias_map.get(sym, sym)
    return f"US.{sym}"


# 美股指数期权: OpenD 的指数代码为双点格式 (US..SPX)，指数快照不支持 → 用 ETF 代理估算现价
INDEX_OPTION_ROOT = {"US.SPX": "US..SPX", "US.NDX": "US..NDX", "US.RUT": "US..RUT", "US.VIX": "US..VIX"}
INDEX_SPOT_PROXY = {"US.SPX": ("US.SPY", 10.0)}


def option_root_code(u_code: str) -> str:
    return INDEX_OPTION_ROOT.get(u_code, u_code)


def is_option_code(code: str) -> bool:
    return bool(re.search(r"\d{6}[CP]\d+$", code.upper()))


def num(v: Any, default: float = 0.0) -> float:
    """容错数值转换: None / NaN / 'N/A' 一律返回 default"""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    return default if math.isnan(f) or math.isinf(f) else f


def aggregate_bars(raw: List[Dict[str, Any]], rule: Any) -> List[Dict[str, Any]]:
    """把基础周期 K 线聚合为更大周期。分钟类按 K 线结束时间向上取整对齐 (与 OpenD 一致)"""
    out: List[Dict[str, Any]] = []
    last_key: Any = None
    for b in raw:
        t = int(b["time"])
        if isinstance(rule, int):
            key = -(-t // rule) * rule
            btime = key
        else:
            lt = time.localtime(t)
            if rule == "W":
                iso = time.strftime("%G-%V", lt)
                key = iso
            elif rule == "M":
                key = (lt.tm_year, lt.tm_mon)
            elif rule == "Q":
                key = (lt.tm_year, (lt.tm_mon - 1) // 3)
            else:
                key = lt.tm_year
            btime = t
        if out and key == last_key:
            a = out[-1]
            a["high"] = max(a["high"], b["high"])
            a["low"] = min(a["low"], b["low"])
            a["close"] = b["close"]
            a["volume"] = a.get("volume", 0) + b.get("volume", 0)
            if not isinstance(rule, int):
                a["time"] = btime
        else:
            out.append({"time": btime, "open": b["open"], "high": b["high"], "low": b["low"], "close": b["close"], "volume": b.get("volume", 0)})
            last_key = key
    return out


def get_option_tick_size(code: str, price: float) -> float:
    p = max(0.01, float(price))
    upper = code.upper()
    penny_symbols = (
        "SPY", "QQQ", "IWM", "TSLA", "NVDA", "AAPL", "AMD", "AMZN",
        "META", "MSFT", "GOOG", "INTC", "MU", "IGV", "NOW", "SNDK",
    )
    if "SPX" in upper or "NDX" in upper:
        return 0.05 if p < 3.0 else 0.10
    if any(f".{sym}" in upper for sym in penny_symbols):
        return 0.01
    return 0.01 if p < 3.0 else 0.05


def round_option_price(code: str, raw_price: float) -> float:
    p = max(0.01, float(raw_price))
    step = get_option_tick_size(code, p)
    rounded = round(round(p / step) * step, 2)
    return max(step, rounded)


US_EASTERN = ZoneInfo("America/New_York")


def expiry_over(expiry: str) -> bool:
    """期权到期日是否已收盘 (美东 16:00 之后视为结束)"""
    now = now_et()
    today = now.strftime("%Y-%m-%d")
    return expiry[:10] < today or (expiry[:10] == today and now.hour >= 16)


def live_expirations(expirations: List[str]) -> List[str]:
    return [e for e in expirations if not expiry_over(e)]


import exec_engine
import fee_engine

RISK_FILE = Path(__file__).parent / "risk_state.json"
ENVS = ("REAL", "SIMULATE")
RISK_DEFAULTS = {
    "max_loss_usd_on": True, "max_loss_usd": 300.0, "max_loss_pct_on": True, "max_loss_pct": 5.0,
    "loss_streak_on": True, "max_consecutive_losses": 3,
    "daily_profit_target_usd": 500.0, "daily_profit_target_pct": 8.0, "target_display": "both", "target_alert": True,
}
LOTTO_DEFAULTS = {
    "auto": True, "underlying": "SPY", "mode": "PRICE",
    "spy_lo": 0.08, "spy_hi": 0.35, "spx_lo": 0.20, "spx_hi": 1.20, "qqq_lo": 0.10, "qqq_hi": 0.40, "iwm_lo": 0.05, "iwm_hi": 0.25,
    "delta_lo": 0.05, "delta_hi": 0.15,
    "tp1_pct": 30.0, "tp1_ratio": 70.0, "tp2_pct": 80.0, "sl_pct": 35.0, "be": True, "trail": True, "trail_pct": 15.0,
    "max_usd": 200.0,
}
LOTTO_START, LOTTO_END = (15, 30), (16, 0)
LOTTO_SYMS = ("SPX", "SPY", "QQQ", "IWM")
DEFAULT_STRIKE_RANGE, SNAPSHOT_BATCH, SNAPSHOT_GAP, PICK_STRIKE_RANGE = 45, 400, 0.15, 60


def parse_strike_range(v: Any) -> int:
    """strike_range: 整数档数 (ATM 上下各 N 档，5~500) 或 "all" (返回 0 表示全部)"""
    if str(v).strip().lower() == "all":
        return 0
    try:
        n = int(float(v))
    except (TypeError, ValueError):
        return DEFAULT_STRIKE_RANGE
    return max(5, min(500, n))
LOTTO_RULES = {"SPX": {"dte": "0DTE", "label": "0DTE (当日现金交割)"}, "ETF": {"dte": "1DTE", "label": "1DTE (次日防强平)"}}
# 实盘 order_fee_query: 成交后 +3s / +15s / +60s 三次延迟重查 (相对成交时刻)；两次调用至少间隔 4s (OpenD 30s 内最多 10 次)；批量 <=100
FEE_SCHEDULE = (3.0, 15.0, 60.0)
FEE_FIRST_DELAY, FEE_MAX_RETRY, FEE_COOLDOWN, FEE_BATCH = FEE_SCHEDULE[0], len(FEE_SCHEDULE), 4.0, 100


def now_et() -> datetime:
    """美东当前时间 (自动夏令时)。测试时可替换本函数模拟时间"""
    return datetime.now(US_EASTERN)


def _clamp(v: Any, lo: float, hi: float, default: float) -> float:
    v = num(v, default)
    return round(v, 4) if lo <= v <= hi else default


def clean_risk_settings(raw: Any, base: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    base = {**RISK_DEFAULTS, **(base or {})}
    raw = raw if isinstance(raw, dict) else {}
    r = {**base, **{k: raw[k] for k in raw if k in RISK_DEFAULTS}}
    return {
        "max_loss_usd_on": r["max_loss_usd_on"] is True, "max_loss_usd": _clamp(r["max_loss_usd"], 1, 1e7, base["max_loss_usd"]),
        "max_loss_pct_on": r["max_loss_pct_on"] is True, "max_loss_pct": _clamp(r["max_loss_pct"], 0.1, 100, base["max_loss_pct"]),
        "loss_streak_on": r["loss_streak_on"] is True,
        "max_consecutive_losses": int(_clamp(r["max_consecutive_losses"], 1, 10, base["max_consecutive_losses"])),
        "daily_profit_target_usd": _clamp(r["daily_profit_target_usd"], 0, 1e8, base["daily_profit_target_usd"]),
        "daily_profit_target_pct": _clamp(r["daily_profit_target_pct"], 0, 1000, base["daily_profit_target_pct"]),
        "target_display": r["target_display"] if r["target_display"] in ("usd", "pct", "both") else "both",
        "target_alert": r["target_alert"] is True,
    }


def clean_lotto_settings(raw: Any, base: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    base = {**LOTTO_DEFAULTS, **(base or {})}
    raw = raw if isinstance(raw, dict) else {}
    r = {**base, **{k: raw[k] for k in raw if k in LOTTO_DEFAULTS}}
    out = {"auto": r["auto"] is True, "be": r["be"] is True, "trail": r["trail"] is True,
           "underlying": r["underlying"] if r["underlying"] in LOTTO_SYMS else "SPY",
           "mode": "DELTA" if str(r["mode"]).upper() == "DELTA" else "PRICE"}
    for pre, top in (("spy", 100), ("spx", 1000), ("qqq", 100), ("iwm", 100), ("delta", 1)):
        lo, hi = sorted((num(r[pre + "_lo"], base[pre + "_lo"]), num(r[pre + "_hi"], base[pre + "_hi"])))
        if not (0 <= lo < hi <= top):
            lo, hi = LOTTO_DEFAULTS[pre + "_lo"], LOTTO_DEFAULTS[pre + "_hi"]
        out[pre + "_lo"], out[pre + "_hi"] = round(lo, 4), round(hi, 4)
    if (out["spx_lo"], out["spx_hi"]) == (0.5, 2.5):  # 升级: 旧 SPX 尾盘默认区间 -> SPXW 0DTE $0.20 ~ <$1.20
        out["spx_lo"], out["spx_hi"] = LOTTO_DEFAULTS["spx_lo"], LOTTO_DEFAULTS["spx_hi"]
    out["tp1_pct"] = _clamp(r["tp1_pct"], 1, 1000, base["tp1_pct"])
    out["tp1_ratio"] = _clamp(r["tp1_ratio"], 1, 100, base["tp1_ratio"])
    out["tp2_pct"] = _clamp(r["tp2_pct"], 0, 5000, base["tp2_pct"])
    out["sl_pct"] = _clamp(r["sl_pct"], 1, 99, base["sl_pct"])
    out["trail_pct"] = _clamp(r["trail_pct"], 1, 90, base["trail_pct"])
    out["max_usd"] = _clamp(r["max_usd"], 0, 1e7, base["max_usd"])
    return out


def new_risk_day() -> Dict[str, Any]:
    return {"start_of_day_equity": 0.0, "equity_calibrated": False, "completed_trades": [], "consecutive_losses": 0,
            "locked": False, "lock_reasons": [], "lock_msg": "", "locked_at": "", "locked_ts": 0, "manual_overrides": [],
            "cycles": {}, "done": {}, "unlock_ref": None,
            "order_fees": {}, "realized_gross": None, "fee_warnings": []}


def fmt_usd(v: float) -> str:
    return f"{'-' if v < 0 else ''}${abs(v):,.2f}"


def split_tp_qty(total: int, tp1_ratio: float, tp2_on: bool) -> Tuple[int, int]:
    """TP1 / TP2 张数拆分 (前端 splitTpQty 与此一致)。不足 2 张、未启用 TP2 或 TP1 占满时全部归 TP1"""
    total = int(total)
    if total < 2 or not tp2_on or tp1_ratio >= 100:
        return max(0, total), 0
    tp1 = max(1, min(total - 1, int(total * tp1_ratio / 100 + 0.5)))
    return tp1, total - tp1


def is_tp_order(o: Dict[str, Any]) -> bool:
    return "SELL" in str(o["trd_side"]).upper() and "DESK_TP" in str(o.get("remark", ""))


BRACKET_PRICES = ("tp_price", "tp2_price", "sl_price", "tp_pct", "tp2_pct", "sl_pct")
STOP_FIELDS = {"code": "", "qty": 0, "trigger": 0.0, "visible": True, "broker_oid": "", "created": 0.0, "cost": 0.0,
               "avg": 0.0, "avg_qty": 0.0, "tp1_oid": "", "tp1_done": False, "be_done": False, "trail_pct": 0.0,
               "sl_stage": "INITIAL", "high_water_mark": 0.0, "entry_price": 0.0, "tp1_filled_at": 0.0, "initial_trigger": 0.0}
EXIT_OPTS_DEFAULT = {"be": False, "trail": False, "trail_pct": 15.0}


def clean_exit_opts(raw: Any) -> Dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    pct = num(raw.get("trail_pct"), EXIT_OPTS_DEFAULT["trail_pct"])
    return {"be": raw.get("be") is True, "trail": raw.get("trail") is True,
            "trail_pct": round(pct, 1) if 1 <= pct <= 90 else EXIT_OPTS_DEFAULT["trail_pct"]}


class RateLimiter:
    def __init__(self, max_ops: int = 12, window_sec: float = 30.0):
        self.max_ops = max_ops
        self.window_sec = window_sec
        self._timestamps: deque[float] = deque()
        self._lock = threading.Lock()

    def try_acquire(self) -> Tuple[bool, float]:
        now = time.monotonic()
        with self._lock:
            while self._timestamps and now - self._timestamps[0] > self.window_sec:
                self._timestamps.popleft()
            if len(self._timestamps) >= self.max_ops:
                wait = self.window_sec - (now - self._timestamps[0])
                return False, round(max(0.1, wait), 1)
            self._timestamps.append(now)
            return True, 0.0


@dataclass
class DeskState:
    connected: bool = False
    opend_error: str = ""
    trd_env: str = config.TRD_ENV
    view_count: int = 2  # 默认双图视角
    focused_pane: int = 0
    pane_codes: List[str] = field(default_factory=lambda: ["", "", "", ""])
    pane_ktypes: List[str] = field(default_factory=lambda: [DEFAULT_KTYPE] * 4)
    quotes: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    order_books: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    bars: Dict[str, List[Dict[str, Any]]] = field(default_factory=dict)
    positions: List[Dict[str, Any]] = field(default_factory=list)
    orders: List[Dict[str, Any]] = field(default_factory=list)
    orders_all: List[Dict[str, Any]] = field(default_factory=list)
    account_info: Dict[str, Any] = field(default_factory=dict)
    deals: List[Dict[str, Any]] = field(default_factory=list)
    last_event: str = ""
    alert: str = ""
    alert_seq: int = 0
    version: int = 0


from functools import wraps

def serialized_trade(fn):
    @wraps(fn)
    def run(self, *args, **kwargs):
        with self._trade_gate:
            return fn(self, *args, **kwargs)
    return run


class MoomooOptionBridge:
    ACTIVE_ORDER_STATUSES = {
        "WAITING_SUBMIT",
        "SUBMITTING",
        "SUBMITTED",
        "FILLED_PART",
    }
    TERMINAL_ORDER_STATUSES = {
        "FILLED_ALL", "CANCELLED_ALL", "CANCELLED_PART", "FAILED", "DISABLED", "DELETED", "SUBMIT_FAILED",
    }

    def __init__(self):
        self.state = DeskState()
        self._lock = threading.RLock()
        self._trade_gate = threading.RLock()
        self._closing = set()
        self._pending_close = {}
        self._limiter = RateLimiter(max_ops=config.MAX_OPS_PER_30S, window_sec=30.0)
        self.quote_ctx: Optional[Any] = None
        self.trd_ctx: Optional[Any] = None
        # code -> {SubType 名: 订阅时间}
        self._subs: Dict[str, Dict[str, float]] = {}
        self._sub_lock = threading.Lock()
        self._snap_limiter = RateLimiter(max_ops=SNAPSHOT_MAX_PER_30S, window_sec=30.0)
        # K 线序列版本: key="code|ktype" -> (gen 全量重载代数, ver 变化计数)
        self._bar_gen: Dict[str, int] = {}
        # 聚合周期的基础序列: key -> 基础周期 K 线
        self._raw_bars: Dict[str, List[Dict[str, Any]]] = {}
        self._stop_evt = threading.Event()
        self._acc_labels: Dict[str, str] = {}
        # 本地行情止损: code -> {id, code, qty, trigger, visible, broker_oid, created}
        # 模拟盘不支持任何止损单类型 → 可见的本地止损单；实盘 → 交易所止损限价单 + 隐藏本地兜底
        self._local_stops: Dict[str, Dict[str, Any]] = {}
        self._mkt_ref_px: Dict[str, float] = {}  # 市价单 order_id → 下单时参考价 (OpenD 对 MARKET 返回 price=0)
        self._stop_firing: Dict[str, float] = {}
        self._oco_pairs: Dict[str, Dict[str, str]] = {}
        self._pending_entry_brackets: Dict[str, Dict[str, Any]] = {}
        self._settling: Dict[str, Dict[str, Any]] = {}  # 主单已成交、保护单正在挂出的附加 TP/SL
        self._protect_doc: Optional[Dict[str, Any]] = None  # 保护状态文件内容 (None = 尚未读取)
        self._protect_ready = ""    # 已与券商核对完毕、允许写入文件的账户环境
        self._protect_acc = ""
        self._protect_dirty = False
        self._protect_retry_at = 0.0
        self._protect_warned = False
        # 禁止卖空 (仅做买方): 后端权威状态，启动与切换账户环境时一律恢复为开启
        self.long_only = True
        self._verify_limiter = RateLimiter(max_ops=VERIFY_MAX_PER_30S, window_sec=30.0)
        # (环境, 账户, 合约) → 最近一次卖出时的核验基线，用于识别券商尚未更新的持仓/订单
        self._sell_guard: Dict[Tuple[Any, int, str], Dict[str, Any]] = {}
        # 撤单/改单已被券商接受、但订单查询可能仍返回旧值: order_id → (失效时间, None=已撤 或 覆盖字段)
        self._order_overrides: Dict[str, Tuple[float, Optional[Dict[str, float]]]] = {}
        self._market_states: Dict[str, str] = {}  # 窗格合约 → OpenD 市场状态
        # TP1 成交后自动保本 / Runner 追踪止损 的开关 (随保护状态文件保存)
        self.exit_opts: Dict[str, Any] = dict(EXIT_OPTS_DEFAULT)
        # 当前窗格为自动选出的默认合约时的筛选条件；用户手动换过合约后为 None，不再自动更换
        self._auto_pair: Optional[Dict[str, Any]] = None
        self._user_picked = False
        self._pair_lock = threading.Lock()
        self._pair_latest = 0
        self._fee_last_call = 0.0
        self._stop_conf: Dict[str, Dict[str, Any]] = {}  # 本地止损的防插针确认状态 (内存)
        self._cancel_events: Dict[str, threading.Event] = {}  # TradeOrderHandlerBase 撤单回执
        self._order_live: Dict[str, Tuple[str, float]] = {}  # 订单推送缓存 oid -> (状态, 已成交)
        self._order_polled: Dict[str, float] = {}
        self._ladder_log: List[str] = []
        self._cooldown_until = 0.0
        self._cooldown_kind = ""
        self._wd: Dict[str, Any] = {"alert": False, "since": 0.0, "msg": "", "held_since": 0.0}
        self._wd_notified = 0.0
        self._wh_last = 0.0
        self._glitch_logged: Dict[str, float] = {}
        self._fee_env_seen = ""
        # 风控熔断 / 每日目标 / 尾盘模式 (持久化在 risk_state.json)
        self._risk: Optional[Dict[str, Any]] = None
        self._risk_dirty = False
        self._risk_lock = threading.RLock()
        self._lotto_loaded = False
        self._lotto_pair: Optional[Dict[str, Any]] = None
        self._lotto_was = False
        self._lotto_try_at = 0.0

    def _acc_id(self) -> int:
        """当前环境实际使用的账户: 该环境下第一个具备美股交易权限的账户 (缓存)；取不到返回 0 (OpenD 默认)"""
        env = self.state.trd_env.upper()
        cache = getattr(self, "_acc_id_cache", None)
        if cache is None:
            cache = self._acc_id_cache = {}
        if env in cache:
            return cache[env]
        acc = 0
        if self.trd_ctx:
            try:
                ret, df = self.trd_ctx.get_acc_list()
                if ret == RET_OK:
                    rows = [r for _, r in df.iterrows() if str(r["trd_env"]).upper() == env]
                    us = [r for r in rows if any("US" in str(m) for m in (r.get("trdmarket_auth") or []))]
                    pick = (us or rows or [None])[0]
                    if pick is not None:
                        acc = int(pick["acc_id"])
                        cache[env] = acc
            except Exception as exc:
                log.warning("读取账户列表失败: %s", exc)
        return acc

    def _acc_tail(self) -> str:
        """当前交易环境实际绑定账户的尾号 (只读缓存，不发请求；供顶栏核对是否与手机 App 为同一账户)"""
        env = self.state.trd_env.upper()
        acc = (getattr(self, "_acc_id_cache", None) or {}).get(env, 0)
        if acc:
            return str(acc)[-4:]
        m = re.search(r"\((\d+)\)\s*$", self._acc_label())
        return m.group(1)[-4:] if m else ""

    @property
    def _trd_env_enum(self):
        return TrdEnv.REAL if self.state.trd_env.upper() == "REAL" else TrdEnv.SIMULATE

    def start(self) -> None:
        if not MOOMOO_AVAILABLE:
            log.error("未检测到 moomoo-api: %s", MOOMOO_IMPORT_ERR)
            sys.exit(1)

        log.info("正在连接本地 OpenD (%s:%s) | 默认环境: %s ...", config.OPEND_HOST, config.OPEND_PORT, self.state.trd_env)
        try:
            self.quote_ctx = OpenQuoteContext(host=config.OPEND_HOST, port=config.OPEND_PORT)
            trd_kwargs: Dict[str, Any] = {
                "filter_trdmarket": TrdMarket.US,
                "host": config.OPEND_HOST,
                "port": config.OPEND_PORT,
            }
            firm_name = getattr(config, "SECURITY_FIRM", "").strip().upper()
            if firm_name and hasattr(SecurityFirm, firm_name):
                trd_kwargs["security_firm"] = getattr(SecurityFirm, firm_name)

            self.trd_ctx = OpenSecTradeContext(**trd_kwargs)
        except Exception as exc:
            err_msg = f"连接 OpenD 失败 ({config.OPEND_HOST}:{config.OPEND_PORT}): {exc}"
            log.error(err_msg)
            with self._lock:
                self.state.connected = False
                self.state.opend_error = err_msg
                self._bump(err_msg)
            return

        bridge = self

        class _QuoteHandler(StockQuoteHandlerBase):
            def on_recv_rsp(self, rsp_pb):
                ret, data = super().on_recv_rsp(rsp_pb)
                if ret == RET_OK:
                    bridge._on_quote_push(data)
                return ret, data

        class _BookHandler(OrderBookHandlerBase):
            def on_recv_rsp(self, rsp_pb):
                ret, data = super().on_recv_rsp(rsp_pb)
                if ret == RET_OK:
                    bridge._on_book_push(data)
                return ret, data

        class _KlineHandler(CurKlineHandlerBase):
            def on_recv_rsp(self, rsp_pb):
                ret, data = super().on_recv_rsp(rsp_pb)
                if ret == RET_OK:
                    bridge._on_kline_push(data)
                return ret, data

        class _OrderHandler(TradeOrderHandlerBase):
            def on_recv_rsp(self, rsp_pb):
                ret, data = super().on_recv_rsp(rsp_pb)
                if ret == RET_OK:
                    bridge._on_order_push(data)
                return ret, data

        class _DealHandler(TradeDealHandlerBase):
            def on_recv_rsp(self, rsp_pb):
                ret, data = super().on_recv_rsp(rsp_pb)
                if ret == RET_OK:
                    bridge._on_deal_push(data)
                return ret, data

        self.quote_ctx.set_handler(_QuoteHandler())
        self.quote_ctx.set_handler(_BookHandler())
        class _TickerHandler(TickerHandlerBase):
            def on_recv_rsp(self, rsp_pb):
                ret, data = super().on_recv_rsp(rsp_pb)
                if ret == RET_OK:
                    bridge._on_ticker_push(data)
                return ret, data

        self.quote_ctx.set_handler(_KlineHandler())
        self.quote_ctx.set_handler(_TickerHandler())
        self.trd_ctx.set_handler(_OrderHandler())
        self.trd_ctx.set_handler(_DealHandler())

        self._load_account_labels()

        if self._trd_env_enum == TrdEnv.REAL and config.TRADE_UNLOCK_PWD:
            self.unlock_trade(config.TRADE_UNLOCK_PWD)

        with self._lock:
            self.state.connected = True
            self.state.opend_error = ""
            self._bump("已连接本地 OpenD")

        self.sync_account_state()
        self._restore_protection()

        self.ensure_default_pair()

        threading.Thread(target=self._maintenance_loop, name="desk-maint", daemon=True).start()
        threading.Thread(target=self._stop_monitor_loop, name="desk-stopmon", daemon=True).start()

    def _stop_monitor_loop(self) -> None:
        """本地止损监控: 每 1s 检查一次；每 2s 对配置了止损的合约拉一次快照 (未订阅推送时也能触发)"""
        n = 0
        while not self._stop_evt.wait(1.0):
            n += 1
            try:
                self.watchdog_tick()
            except Exception as exc:
                log.warning("看门狗异常: %s", exc)
            try:
                with self._lock:
                    codes = [c for c in self._local_stops
                             if any(p["code"] == c and p["qty"] > 0 for p in self.state.positions)]
                if not codes:
                    continue
                if n % 2 == 0 and self.quote_ctx:
                    ok_rate, _ = self._snap_limiter.try_acquire()
                    if ok_rate:
                        ret, df = self.quote_ctx.get_market_snapshot(codes)
                        if ret == RET_OK:
                            with self._lock:
                                for _, r in df.iterrows():
                                    info = self._parse_snapshot_row(r)
                                    q = self.state.quotes.get(info["code"], {})
                                    for k in ("last", "bid", "ask"):
                                        if num(info.get(k)) > 0:
                                            q[k] = num(info.get(k))
                                    if num(q.get("bid")) > 0 and num(q.get("ask")) > 0:
                                        q["mid"] = round((q["bid"] + q["ask"]) / 2, 3)
                                    q["code"] = info["code"]
                                    q["_ts"] = time.time()
                                    self.state.quotes[info["code"]] = q
                for c in codes:
                    self._maybe_fire_stop(c)
            except Exception as exc:
                log.warning("止损监控异常: %s", exc)

    def arm_local_stop(self, code: str, trigger: float, reject_crossed: bool = False) -> Dict[str, Any]:
        """仅在本地启用行情止损 (图上 SL 线同步到后端)，不向券商下单。
        reject_crossed: 触发价已被现价触及时拒绝，避免一设置就立即市价平仓"""
        code = code.strip().upper()
        trigger = round_option_price(code, float(trigger))
        if trigger <= 0:
            return {"ok": False, "error": "止损价无效"}
        with self._lock:
            pos = next((p for p in self.state.positions if p["code"] == code and p["qty"] > 0), None)
            if not pos or pos.get("side") != "LONG":
                return {"ok": False, "error": "该合约无多头持仓"}
            if self._blocked(code):
                return {"ok": False, "error": "平仓锁定中"}
            if reject_crossed:
                q = self.state.quotes.get(code, {})
                marks = [v for v in (num(q.get("last")), num(q.get("bid"))) if v > 0]
                if marks and trigger >= min(marks):
                    return {"ok": False, "error": f"止损价 {trigger:.2f} 未低于最新价/Bid ({min(marks):.2f})，会立即触发平仓，已拒绝"}
            cur = self._local_stops.get(code)
            if cur and cur["broker_oid"]:
                return {"ok": False, "error": "已有券商止损单，请直接改动该止损单的价位"}
            if cur:
                blocked = self._no_widen_block(cur["trigger"], trigger)
                if blocked:
                    return {"ok": False, "error": blocked, "guard": True}
                self._manual_stop(cur, trigger)
                cur["qty"] = int(pos["qty"])
            else:
                self._new_stop(code, int(pos["qty"]), trigger)
            self._stop_firing.pop(code, None)
            self._bump()
        msg = f"本地止损已启用 {code} @ {trigger:.2f} (行情触及即市价卖出，需本服务保持运行)"
        log.info(msg)
        self._pair_oco_from_orders(code)
        self._maybe_fire_stop(code)
        return {"ok": True, "order_id": f"LSL-{code}", "message": msg}

    def _refresh_market_states(self) -> None:
        """查询窗格合约的市场状态 (频控 10 次/30 秒，由维护线程每 5 秒调用一次)"""
        with self._lock:
            codes = sorted({c for c in self.state.pane_codes[: self.state.view_count] if c})
        if not codes or not self.quote_ctx:
            return
        ret, df = self.quote_ctx.get_market_state(codes)
        # 查询失败时清空为未知，避免沿用过期状态
        states = {str(r["code"]): str(r["market_state"]) for _, r in df.iterrows()} if ret == RET_OK else {}
        with self._lock:
            if states != self._market_states:
                self._market_states = states
                self._bump()

    def _maintenance_loop(self) -> None:
        """后台维护: 重试延迟退订 (OpenD 要求订阅满 1 分钟)，定时同步持仓/挂单"""
        tick = 0
        while not self._stop_evt.wait(5.0):
            tick += 1
            try:
                self._reconcile_subscriptions()
            except Exception as exc:
                log.warning("订阅维护异常: %s", exc)
            try:
                self._refresh_market_states()
            except Exception as exc:
                log.warning("市场状态查询异常: %s", exc)
            if self._protect_ready != self.state.trd_env.upper():  # 上次核对未成功 (如查询频控)，继续重试
                self._restore_protection()
            self.lotto_tick()
            try:
                self.fee_verify_tick()
            except Exception as exc:
                log.warning("费用复验异常: %s", exc)
            if tick % 3 == 0:  # 每 15 秒同步一次账户 (交易查询接口频控 10 次/30 秒)
                self.sync_account_state()

    def _load_account_labels(self) -> None:
        """缓存各环境默认账户的展示名 (类型 + 尾号)，供成交明细浮层显示"""
        try:
            ret, df = self.trd_ctx.get_acc_list()
            if ret != RET_OK:
                return
            for _, r in df.iterrows():
                env = str(r["trd_env"])
                if env in self._acc_labels:
                    continue  # OpenD 默认使用该环境下第一个账户
                tail = str(r["acc_id"])[-4:]
                kind = "模拟账户" if env == "SIMULATE" else "实盘账户"
                self._acc_labels[env] = f"{kind} {r.get('acc_type', '')} ({tail})"
        except Exception as exc:
            log.warning("读取账户列表失败: %s", exc)

    def _acc_label(self) -> str:
        env = self.state.trd_env
        return self._acc_labels.get(env, "模拟账户" if env == "SIMULATE" else "实盘账户")

    @staticmethod
    def _order_from_row(row) -> Dict[str, Any]:
        aux_raw = str(row.get("aux_price", ""))
        return {
            "order_id": str(row["order_id"]),
            "code": str(row["code"]),
            "name": str(row.get("stock_name", "")),
            "trd_side": str(row["trd_side"]),
            "order_type": str(row["order_type"]),
            "order_status": str(row["order_status"]),
            "qty": num(row.get("qty")),
            "dealt_qty": num(row.get("dealt_qty")),
            "dealt_avg_price": num(row.get("dealt_avg_price")),
            "price": num(row.get("price")),
            "aux_price": num(row.get("aux_price")) if aux_raw not in ("", "N/A", "nan") else 0.0,
            "remark": str(row.get("remark", "")),
            "create_time": str(row.get("create_time", "")).split(".")[0],
            "updated_time": str(row.get("updated_time", "")).split(".")[0],
            "err": str(row.get("last_err_msg", "") or ""),
        }

    def _deal_from_order_row(self, row) -> Optional[Dict[str, Any]]:
        """模拟盘不支持成交查询: 以订单的已成交数量/均价/更新时间作为成交点"""
        dealt = num(row.get("dealt_qty"))
        if dealt <= 0:
            return None
        avg = num(row.get("dealt_avg_price"))
        if avg <= 0:
            return None  # 成交均价尚未回填: 不计入盈亏 (绝不以委托价代替)，下一轮同步再取
        t_str = str(row.get("updated_time", "") or row.get("create_time", ""))
        return {
            "id": f"ord-{row['order_id']}",
            "order_id": str(row["order_id"]),
            "code": str(row["code"]),
            "side": "BUY" if "BUY" in str(row["trd_side"]).upper() else "SELL",
            "qty": dealt,
            "price": avg,  # 实际成交均价 dealt_avg_price，绝不用委托价 price 顶替
            "time": self._parse_time_to_unix(t_str),
            "time_str": t_str.split(".")[0],
            "status": str(row.get("order_status", "")),
            "account": self._acc_label(),
            "env": self.state.trd_env,
            "source": "order",
        }

    def _deal_from_deal_row(self, row) -> Dict[str, Any]:
        t_str = str(row.get("create_time", ""))
        return {
            "id": f"deal-{row['deal_id']}",
            "order_id": str(row.get("order_id", "")),
            "code": str(row["code"]),
            "side": "BUY" if "BUY" in str(row["trd_side"]).upper() else "SELL",
            "qty": num(row.get("qty")),
            "price": num(row.get("price")),
            "time": self._parse_time_to_unix(t_str),
            "time_str": t_str.split(".")[0],
            "status": str(row.get("status", "OK")),
            "account": self._acc_label(),
            "env": self.state.trd_env,
            "source": "deal",
        }

    def _upsert_deals(self, items: List[Dict[str, Any]], replace: bool = False) -> None:
        with self._lock:
            book = {} if replace else {d["id"]: d for d in self.state.deals}
            for d in items:
                if d and d["time"] > 0:
                    book[d["id"]] = d
            self.state.deals = sorted(book.values(), key=lambda d: d["time"])[-400:]

    def stop(self) -> None:
        self._stop_evt.set()
        try:
            if self.quote_ctx:
                self.quote_ctx.unsubscribe_all()
                self.quote_ctx.close()
        except Exception:
            pass
        try:
            if self.trd_ctx:
                self.trd_ctx.close()
        except Exception:
            pass

    def _bump(self, event_msg: str = "") -> None:
        self.state.version += 1
        if event_msg:
            self.state.last_event = event_msg
        self._persist_protection()

    # ---------- 本地保护状态落盘与重启恢复 ----------
    def _persist_protection(self) -> None:
        """附加 TP/SL 或本地止损有变化时原子写入文件。与券商核对完成前不写，避免启动时的空内存覆盖旧记录"""
        with self._lock:
            env = self._protect_ready
            if not env or env != self.state.trd_env.upper():
                return
            longs = {p["code"]: p for p in self.state.positions if p["qty"] > 0 and p["side"] == "LONG"}
            for code, stop in self._local_stops.items():
                p = longs.get(code)
                if not p:
                    continue
                stop["cost"] = p["cost_price"] or stop.get("cost", 0.0)
                # 持仓均价: 优先用券商的 average_cost；没有时用未减仓前的成本价 (减仓后的 cost_price 可能是摊薄成本)
                if p.get("avg_cost", 0) > 0:
                    stop["avg"] = p["avg_cost"]
                elif p["qty"] > stop.get("avg_qty", 0) or not stop.get("avg"):
                    stop["avg"] = stop["cost"]
                stop["avg_qty"] = p["qty"]
            section = {
                "account": self._protect_acc,
                "entry_brackets": {oid: {"code": b["code"], "qty": b["qty"], **{k: b.get(k, 0.0) for k in BRACKET_PRICES}, "tp1_ratio": b.get("tp1_ratio", 100.0)}
                                   for oid, b in {**self._settling, **self._pending_entry_brackets}.items()},
                "local_stops": {c: {k: st.get(k, d) for k, d in STOP_FIELDS.items()}
                                for c, st in self._local_stops.items()},
            }
            if section != (self._protect_doc or {}).get(env):
                self._protect_doc = {**(self._protect_doc or {}), "version": 2, env: section}
                self._protect_dirty = True
            if self.exit_opts != clean_exit_opts((self._protect_doc or {}).get("exit_opts")):
                self._protect_doc = {**(self._protect_doc or {}), "version": 2, "exit_opts": dict(self.exit_opts)}
                self._protect_dirty = True
            if not self._protect_dirty or time.time() < self._protect_retry_at:
                return
            try:
                self._write_protect_file(self._protect_doc)
                self._protect_dirty = False
                self._protect_warned = False
            except OSError as exc:
                self._protect_retry_at = time.time() + 2
                log.error("保护状态写入失败: %s", exc)
                if not self._protect_warned:
                    self._protect_warned = True
                    self.state.alert = f"⚠ 保护状态文件写入失败 ({exc})，本地止损与附加 TP/SL 仍在运行，但重启后可能无法恢复"
                    self.state.alert_seq += 1

    @staticmethod
    def _write_protect_file(doc: Dict[str, Any]) -> None:
        tmp = PROTECT_FILE.with_name(PROTECT_FILE.name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        for attempt in range(4):
            try:
                os.replace(tmp, PROTECT_FILE)
                return
            except PermissionError:  # Windows: 文件被杀毒/编辑器短暂占用
                if attempt == 3:
                    raise
                time.sleep(0.03)

    def _load_protect_file(self) -> None:
        """首次使用时读取文件；内容损坏则改名留存并告警，不猜测其中的止损"""
        if self._protect_doc is not None:
            return
        try:
            doc = json.loads(PROTECT_FILE.read_text(encoding="utf-8"))
            if not isinstance(doc, dict):
                raise ValueError("格式不正确")
        except FileNotFoundError:
            doc = {}
        except ValueError as exc:
            bad = PROTECT_FILE.with_name(f"{PROTECT_FILE.name}.corrupt-{int(time.time())}")
            os.replace(PROTECT_FILE, bad)
            doc = {}
            self._alert(f"⚠ 保护状态文件已损坏 ({exc})，未恢复任何本地止损 / 附加 TP/SL，请核查持仓。原文件已存为 {bad.name}")
        self._protect_doc = doc
        self.exit_opts = clean_exit_opts(doc.get("exit_opts"))

    @staticmethod
    def _parse_protection(section: Any) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Dict[str, Any]], int]:
        """校验文件中的记录，返回 (附加 TP/SL, 本地止损, 无效条数)。v1 文件没有 TP2 / 保本 / 追踪字段，按「单一止盈、未启用」补齐"""
        brackets: Dict[str, Dict[str, Any]] = {}
        stops: Dict[str, Dict[str, Any]] = {}
        bad = 0
        section = section if isinstance(section, dict) else {}
        raw_b, raw_s = (v if isinstance(v, dict) else {} for v in (section.get("entry_brackets"), section.get("local_stops")))
        for oid, r in raw_b.items():
            rec = {k: num(r.get(k)) for k in BRACKET_PRICES} if isinstance(r, dict) else {}
            if not rec or not r.get("code") or num(r.get("qty")) < 1 or min(rec.values()) < 0 or max(rec.values()) <= 0:
                bad += 1
                continue
            brackets[str(oid)] = {"code": str(r["code"]), "qty": int(num(r["qty"])), **rec,
                                  "tp1_ratio": max(1.0, min(100.0, num(r.get("tp1_ratio"), 100.0)))}
        for code, r in raw_s.items():
            if not isinstance(r, dict) or r.get("code") != code or num(r.get("qty")) < 1 or num(r.get("trigger")) <= 0:
                bad += 1
                continue
            stops[code] = {"id": f"LSL-{code}", "code": code, "qty": int(num(r["qty"])), "trigger": num(r["trigger"]),
                           "visible": bool(r.get("visible", True)), "broker_oid": str(r.get("broker_oid") or ""),
                           "created": num(r.get("created")) or time.time(), "cost": num(r.get("cost")),
                           "avg": num(r.get("avg")), "avg_qty": num(r.get("avg_qty")), "tp1_oid": str(r.get("tp1_oid") or ""),
                           "tp1_done": r.get("tp1_done") is True, "be_done": r.get("be_done") is True,
                           "trail_pct": max(0.0, min(95.0, num(r.get("trail_pct")))),
                           "sl_stage": r.get("sl_stage") if r.get("sl_stage") in ("INITIAL", "BE_PROTECTED", "TRAILING") else ("BE_PROTECTED" if r.get("tp1_done") is True else "INITIAL"),
                           "high_water_mark": num(r.get("high_water_mark")), "entry_price": num(r.get("entry_price")),
                           "tp1_filled_at": num(r.get("tp1_filled_at")), "initial_trigger": num(r.get("initial_trigger"))}
        return brackets, stops, bad

    def _protect_snapshot(self) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Tuple[float, float]]]:
        """强制向券商刷新 (全部订单, 多头持仓 {code: (张数, 成本)})；查询失败抛 RuntimeError"""
        if not self._verify_limiter.try_acquire()[0]:
            raise RuntimeError("查询频控，稍后重试")
        query = dict(trd_env=self._trd_env_enum, acc_id=self._acc_id(), refresh_cache=True)
        ret, df = self.trd_ctx.order_list_query(**query)
        if ret != RET_OK:
            raise RuntimeError(str(df))
        orders = {o["order_id"]: o for o in (self._order_from_row(r) for _, r in df.iterrows())}
        ret, df = self.trd_ctx.position_list_query(**query)
        if ret != RET_OK:
            raise RuntimeError(str(df))
        longs = {str(r["code"]): (num(r["qty"]), num(r.get("cost_price"))) for _, r in df.iterrows()
                 if str(r.get("position_side")) == "LONG" and num(r["qty"]) > 0}
        return orders, longs

    def _mark_price(self, code: str) -> float:
        """最新价与买价中的较低者；没有缓存行情时拉一次快照，取不到返回 0"""
        with self._lock:
            q = dict(self.state.quotes.get(code, {}))
        if num(q.get("last")) <= 0 and self.quote_ctx and self._snap_limiter.try_acquire()[0]:
            ret, df = self.quote_ctx.get_market_snapshot([code])
            if ret == RET_OK and len(df) > 0:
                q = self._parse_snapshot_row(df.iloc[0])
        marks = [v for v in (num(q.get("last")), num(q.get("bid"))) if v > 0]
        return min(marks) if marks else 0.0

    def _match_protection(self, brackets, stops, orders, longs):
        """把文件记录与券商真实订单/持仓逐条核对 → (恢复的附加 TP/SL, 需立即挂出的, 恢复的止损, {被清除的记录: 需告警的原因或空})"""
        keep_b: Dict[str, Dict[str, Any]] = {}
        fire: Dict[str, Dict[str, Any]] = {}
        keep_s: Dict[str, Dict[str, Any]] = {}
        drop: Dict[str, str] = {}
        for code, s in stops.items():
            held, cost = longs.get(code, (0.0, 0.0))
            if held <= 0:
                drop[f"本地止损 {code}"] = ""
                continue
            # 停机期间 TP1 成交造成的减仓不算换仓 (减仓后券商的摊薄成本会变)；之后又有买入则按换仓处理
            tp1 = orders.get(s.get("tp1_oid", ""))
            if tp1 and tp1["order_status"] == "FILLED_ALL":
                s = {**s, "tp1_done": True}
            reduced = bool(tp1 and tp1["dealt_qty"] > 0 and held == s["qty"] - tp1["dealt_qty"] and not any(
                o["code"] == code and "BUY" in o["trd_side"].upper() and o["dealt_qty"] > 0 and o["create_time"] >= tp1["create_time"]
                for o in orders.values()))
            s = {**s, "qty": int(min(s["qty"], held))}
            if s["broker_oid"]:
                o = orders.get(s["broker_oid"])
                if o and o["order_status"] in self.TERMINAL_ORDER_STATUSES:
                    drop[f"本地止损 {code}"] = "对应的券商止损单已结束，但仍有持仓"
                    continue
                if not o:  # 当日有效的止损单已过期消失: 改为可见的本地止损
                    s.update(broker_oid="", visible=True)
            # 成本变化说明持仓已不是设置止损时的那一笔；若价格又已越过触发价，一恢复就会误平新仓
            if not reduced and s["cost"] > 0 and cost > 0 and abs(cost - s["cost"]) > s["cost"] * 0.005:
                mark = self._mark_price(code)
                if mark <= 0 or mark <= s["trigger"]:
                    drop[f"本地止损 {code}"] = f"持仓成本已变化且止损价 {s['trigger']:.2f} 已被越过或暂无报价"
                    continue
            keep_s[code] = s
        for oid, b in brackets.items():
            o, code, name = orders.get(oid), b["code"], f"入场单 {oid} 的附加 TP/SL"
            if o and o["code"] == code and "BUY" in o["trd_side"].upper():
                if o["order_status"] not in self.TERMINAL_ORDER_STATUSES:
                    keep_b[oid] = b
                    continue
                dealt = int(o["qty"] if o["order_status"] == "FILLED_ALL" else o["dealt_qty"])
                later = [x for x in orders.values() if x["code"] == code and "SELL" in x["trd_side"].upper()
                         and x["create_time"] >= o["create_time"]]
                if dealt > 0 and longs.get(code, (0, 0))[0] >= dealt:
                    if any(x["dealt_qty"] > 0 for x in later):
                        drop[name] = "停机期间主单已成交且之后又有卖出，无法确认剩余持仓归属"
                        continue
                    spec = {**b, "qty": dealt, "fill_price": o["dealt_avg_price"] or o["price"]}
                    t1, t2 = split_tp_qty(dealt, b.get("tp1_ratio", 100), b.get("tp2_price", 0) > 0 or b.get("tp2_pct", 0) > 0)
                    # 停机前已挂出的止盈不重复挂
                    if any("DESK_TP" in x["remark"] and x["qty"] == dealt for x in later):
                        spec.update(tp_price=0.0, tp_pct=0.0, tp2_price=0.0, tp2_pct=0.0)
                    done1 = next((x for x in later if x["remark"] == "DESK_TP1" and x["qty"] == t1), None)
                    if done1:
                        spec.update(tp_price=0.0, tp_pct=0.0, tp1_oid=done1["order_id"])
                    if any(x["remark"] == "DESK_TP2" and x["qty"] == t2 for x in later):
                        spec.update(tp2_price=0.0, tp2_pct=0.0, tp2_placed=True)
                    if code in stops or code in self._local_stops:
                        spec.update(sl_price=0.0, sl_pct=0.0)
                    if any(spec.get(k, 0) > 0 for k in BRACKET_PRICES):
                        fire[oid] = spec
                    else:
                        drop[name] = ""
                    continue
            drop[name] = "主单已结束或不存在，但该合约仍有持仓" if longs.get(code) else ""
        return keep_b, fire, keep_s, drop

    @serialized_trade
    def _restore_protection(self) -> bool:
        """启动 / 切换账户后读取文件并与券商核对: 仍有效的恢复，主单已撤或已无持仓的清除。核对不成功则一条都不动，稍后重试"""
        env = self.state.trd_env.upper()
        if not self.trd_ctx or self._protect_ready == env:
            return bool(self.trd_ctx)
        total = 0
        try:
            self._load_protect_file()
            section = self._protect_doc.get(env)
            brackets, stops, bad = self._parse_protection(section)
            total = len(brackets) + len(stops)
            acc_id = self._acc_id()
            acc = hashlib.sha256(str(acc_id).encode()).hexdigest()[:12] if acc_id else ""
            keep_b, fire, keep_s, drop = {}, {}, {}, {}
            if total:
                if not acc:
                    raise RuntimeError("未取得交易账户")
                if section.get("account") not in ("", None, acc):
                    drop = {f"{total} 条记录": "属于另一个交易账户"}
                else:
                    prev = None
                    for _ in range(4):
                        orders, longs = self._protect_snapshot()
                        keep_b, fire, keep_s, drop = self._match_protection(brackets, stops, orders, longs)
                        if not drop or set(drop) == prev:
                            break
                        prev = set(drop)  # OpenD 刚连接时列表可能尚未就绪: 连续两次结论一致才清除
                        time.sleep(1.5)
                    else:
                        raise RuntimeError("券商订单/持仓尚未稳定")
        except Exception as exc:
            log.warning("本地保护记录核对失败，稍后重试: %s", exc)
            if not self._protect_warned:
                self._protect_warned = True
                self._alert(f"⚠ 重启前的 {total or ''} 条本地止损 / 附加 TP/SL 尚未恢复 ({exc})，正在自动重试")
            return False

        with self._lock:
            now = time.time()
            # 内存中已有的同名记录是启动后用户新设的，优先于文件
            self._pending_entry_brackets = {**keep_b, **self._pending_entry_brackets}
            self._local_stops = {**{c: {**s, "since": now} for c, s in keep_s.items() if not self._blocked(c)}, **self._local_stops}
            start = []
            for oid, spec in fire.items():
                self._settling[oid] = spec = {**spec, "order_id": oid}
                start.append(spec)
            self._protect_acc, self._protect_ready, self._protect_warned = acc, env, False
            n = len(keep_b) + len(keep_s) + len(fire)
            for name, why in drop.items():
                log.info("清除过期保护记录: %s %s", name, why)
            msg = "；".join(m for m in (
                f"已恢复 {len(keep_b) + len(fire)} 组附加 TP/SL、{len(keep_s)} 个本地止损" if n else "",
                f"已清除 {len(drop)} 条过期保护记录" if drop else "") if m)
            self._bump(msg)
        if msg:
            log.info(msg)
        loud = [f"{name} 未恢复: {why}" for name, why in drop.items() if why] + ([f"{bad} 条无效记录已忽略"] if bad else [])
        if loud:
            self._alert("⚠ " + "；".join(loud) + "，请核查该持仓的保护")
        for code in keep_s:
            self._pair_oco_from_orders(code)
        self._start_entry_brackets(start)
        self.sync_account_state()
        return True

    def _alert(self, msg: str) -> None:
        """后台异步事件 (如成交后自动挂止损失败、本地止损触发) 推送到前端反馈区红字显示"""
        log.warning(msg)
        with self._lock:
            self.state.alert = msg
            self.state.alert_seq += 1
            self._bump(msg)

    def run_diagnostics(self) -> Dict[str, Any]:
        """实时诊断 OpenD 行情连接、期权链拉取与账户通道"""
        diag: Dict[str, Any] = {
            "ok": True,
            "opend_addr": f"{config.OPEND_HOST}:{config.OPEND_PORT}",
            "quote_connected": bool(self.quote_ctx is not None),
            "trade_connected": bool(self.trd_ctx is not None),
            "trd_env": self.state.trd_env,
            "sample_option_chain": "未测试",
            "account_query": "未测试",
            "opend_state": {},
            "accounts": [],
        }
        if self.quote_ctx:
            try:
                ret_g, gs = self.quote_ctx.get_global_state()
                if ret_g == RET_OK:
                    diag["opend_state"] = {
                        "qot_logined": bool(gs.get("qot_logined")),
                        "trd_logined": bool(gs.get("trd_logined")),
                        "server_ver": str(gs.get("server_ver", "")),
                        "market_us": str(gs.get("market_us", "")),
                    }
                    diag["quote_connected"] = bool(gs.get("qot_logined"))
                else:
                    diag["quote_connected"] = False
                    diag["opend_state"] = {"error": str(gs)}
            except Exception as exc:
                diag["quote_connected"] = False
                diag["opend_state"] = {"error": str(exc)}
        if self.trd_ctx:
            try:
                ret_l, df_l = self.trd_ctx.get_acc_list()
                if ret_l == RET_OK:
                    diag["accounts"] = [
                        {
                            "acc_id": str(r["acc_id"])[-4:].rjust(len(str(r["acc_id"])), "*"),
                            "trd_env": str(r["trd_env"]),
                            "acc_type": str(r.get("acc_type", "")),
                            "trdmarket_auth": [str(m) for m in (r.get("trdmarket_auth") or [])],
                        }
                        for _, r in df_l.iterrows()
                    ]
                    diag["trade_connected"] = True
                else:
                    diag["trade_connected"] = False
                    diag["accounts"] = [{"error": str(df_l)}]
            except Exception as exc:
                diag["trade_connected"] = False
                diag["accounts"] = [{"error": str(exc)}]
        if self.quote_ctx:
            try:
                ret_e, df_e = self.quote_ctx.get_option_expiration_date(code="US.SPY")
                if ret_e == RET_OK and len(df_e) > 0:
                    diag["sample_option_chain"] = f"正常 (SPY 最近到期日 {df_e.iloc[0]['strike_time']})"
                else:
                    diag["sample_option_chain"] = f"异常: {df_e}"
            except Exception as exc:
                diag["sample_option_chain"] = f"异常: {exc}"
        else:
            diag["sample_option_chain"] = "未连接 OpenD"

        if self.trd_ctx:
            try:
                ret_a, df_a = self.trd_ctx.accinfo_query(trd_env=self._trd_env_enum, acc_id=self._acc_id())
                if ret_a == RET_OK and len(df_a) > 0:
                    assets = float(df_a.iloc[0].get("total_assets", 0.0) or 0.0)
                    power = float(df_a.iloc[0].get("power", 0.0) or 0.0)
                    diag["account_query"] = f"正常 [{self.state.trd_env}] 资产=${assets:,.2f} 购买力=${power:,.2f}"
                else:
                    diag["account_query"] = f"返回提示: {df_a}"
            except Exception as exc:
                diag["account_query"] = f"异常: {exc}"
        else:
            diag["account_query"] = "未连接 OpenD"

        diag["ok"] = bool(diag["quote_connected"] and diag["trade_connected"])
        return diag

    @serialized_trade
    def switch_trd_env(self, target_env: str, unlock_pwd: str = "") -> Dict[str, Any]:
        if self._closing:
            return {"ok": False, "error": "平仓中，请稍后切换账户"}
        env_up = target_env.strip().upper()
        if env_up not in ("SIMULATE", "REAL"):
            return {"ok": False, "error": "不支持的账户环境，仅支持 SIMULATE 或 REAL"}

        unlock_note = ""
        if env_up == "REAL":
            if not self.trd_ctx:
                return {"ok": False, "error": "OpenD 交易通道未连接，无法切换实盘 (请确认 OpenD 已登录并运行在 127.0.0.1:11111)"}
            # 1) 确认存在可用的实盘账户
            try:
                ret_l, df_l = self.trd_ctx.get_acc_list()
            except Exception as exc:
                return {"ok": False, "error": f"读取账户列表失败: {exc}"}
            if ret_l != RET_OK:
                return {"ok": False, "error": f"读取账户列表失败: {df_l}"}
            real_rows = [r for _, r in df_l.iterrows() if str(r["trd_env"]).upper() == "REAL"]
            if not real_rows:
                return {"ok": False, "error": "OpenD 未连接实盘账户 (账户列表中没有 REAL 账户)，请在 OpenD 登录已开通交易的牛牛号"}
            # 2) 解锁交易: 前端输入优先，其次 config.TRADE_UNLOCK_PWD
            pwd = (unlock_pwd or "").strip() or str(getattr(config, "TRADE_UNLOCK_PWD", "") or "").strip()
            unlocked = False
            gui_note = ""
            if pwd:
                res_unlock = self.unlock_trade(pwd)
                if res_unlock.get("ok"):
                    unlocked = True
                    unlock_note = "，交易已解锁"
                else:
                    err = str(res_unlock.get("error", ""))
                    if any(k in err for k in ("GUI", "屏蔽", "解锁按钮")):
                        # GUI 版 OpenD 屏蔽了解锁接口 → 非致命，改为直接读取实盘账户判断能否切换
                        log.info("GUI 版 OpenD 屏蔽解锁接口，改为直接读取实盘账户: %s", err)
                        gui_note = "GUI 版 OpenD 不支持接口解锁，"
                    else:
                        hint = "交易密码错误或 OpenD 拒绝解锁" if "密码" in err or "password" in err.lower() else "解锁失败"
                        return {"ok": False, "error": f"{hint}: {err}"}
            if not unlocked:
                # OpenD 无查询解锁状态的接口: 先验证实盘资金可查询，再提示解锁要求
                self._acc_id_cache = {k: v for k, v in (getattr(self, "_acc_id_cache", {}) or {}).items() if k != "REAL"}
                prev = self.state.trd_env
                self.state.trd_env = "REAL"
                try:
                    ret_a, df_a = self.trd_ctx.accinfo_query(trd_env=TrdEnv.REAL, acc_id=self._acc_id())
                finally:
                    self.state.trd_env = prev
                if ret_a != RET_OK:
                    msg = str(df_a)
                    if "unlock" in msg.lower() or "解锁" in msg:
                        return {"ok": False, "error": "实盘交易未解锁且无法读取实盘账户，请先在 OpenD 窗口右上角点击「解锁」后再切换"}
                    return {"ok": False, "error": f"无法读取实盘账户资金: {msg} (请确认 OpenD 已登录实盘账户并在右上角解锁交易)"}
                unlock_note = (f"。{gui_note}已直接读取实盘账户；如下单被拒，请在 OpenD 窗口右上角手动解锁交易")

        with self._lock:
            self._protect_ready = ""  # 先停止落盘: 清空内存不应清掉原账户已保存的记录
            self._protect_warned = False
            self.state.trd_env = env_up
            self._oco_pairs.clear()
            self._pending_entry_brackets.clear()
            self._settling.clear()
            self._order_overrides.clear()
            self.long_only = True
            self.state.deals = []
            self.state.orders_all = []
            self._local_stops.clear()
            label = "实盘账户 (LIVE)" if env_up == "REAL" else "Paper Trading (模拟盘)"
            self._bump(f"已切换至 {label}")

        self.sync_account_state()
        self._restore_protection()
        acc_tail = str(self._acc_id())[-4:] if env_up == "REAL" else ""
        with self._lock:
            info = dict(self.state.account_info or {})
        msg = f"已切换至 {label}" + (f" (账户 ****{acc_tail})" if acc_tail else "") + unlock_note
        return {"ok": True, "trd_env": env_up, "message": msg, "account_info": info,
                "positions": len(self.state.positions)}

    def unlock_trade(self, password: str) -> Dict[str, Any]:
        if not self.trd_ctx:
            return {"ok": False, "error": "OpenD 交易通道未连接"}
        pwd = password.strip()
        if not pwd:
            return {"ok": False, "error": "请输入交易密码"}
        ret, msg = self.trd_ctx.unlock_trade(password=pwd)
        if ret != RET_OK:
            return {"ok": False, "error": f"解锁失败: {msg}"}
        log.info("实盘交易解锁成功")
        return {"ok": True, "message": "实盘交易权限已解锁"}

    def set_layout(self, view_count: Optional[int] = None, focused_pane: Optional[int] = None) -> Dict[str, Any]:
        with self._lock:
            if view_count is not None:
                vc = max(1, min(4, int(view_count)))
                # 新显示出来的窗格一律默认 1分
                for idx in range(self.state.view_count, vc):
                    self.state.pane_ktypes[idx] = DEFAULT_KTYPE
                self.state.view_count = vc
                if self.state.focused_pane >= vc:
                    self.state.focused_pane = 0
                for idx in range(vc):
                    if not self.state.pane_codes[idx]:
                        base_code = self.state.pane_codes[0]
                        if base_code and "C0" in base_code:
                            self.state.pane_codes[idx] = base_code.replace("C0", "P0", 1)
                        elif base_code:
                            self.state.pane_codes[idx] = base_code
            if focused_pane is not None:
                fp = max(0, min(self.state.view_count - 1, int(focused_pane)))
                self.state.focused_pane = fp
            self._bump()

        self._reconcile_subscriptions()
        return {"ok": True, "view_count": self.state.view_count, "focused_pane": self.state.focused_pane}

    def set_pane_contract(self, pane: int, new_code: str) -> Dict[str, Any]:
        pane_idx = max(0, min(3, int(pane)))
        code = new_code.strip().upper()
        if not code:
            return {"ok": False, "error": "合约代码不能为空"}
        if not code.startswith("US."):
            code = f"US.{code}"

        with self._lock:
            if pane_idx < 2:
                self._user_picked = True
            self.state.pane_codes[pane_idx] = code
            self.state.focused_pane = pane_idx
            self._bump(f"窗口 {pane_idx + 1} 已加载: {code}")

        if not self.quote_ctx:
            return {"ok": True, "pane": pane_idx, "code": code, "warning": "OpenD 未连接，仅更新本地视图"}

        self._reconcile_subscriptions()
        self.sync_account_state()
        return {"ok": True, "pane": pane_idx, "code": code}

    def set_pane_ktype(self, pane: int, ktype: str) -> Dict[str, Any]:
        pane_idx = max(0, min(3, int(pane)))
        kt = str(ktype).strip()
        if kt not in KTYPE_DEFS:
            return {"ok": False, "error": f"不支持的K线周期: {kt}"}
        with self._lock:
            self.state.pane_ktypes[pane_idx] = kt
            self.state.focused_pane = pane_idx
            self._bump(f"窗口 {pane_idx + 1} 周期切换为 {kt}")
        self._reconcile_subscriptions()
        return {"ok": True, "pane": pane_idx, "ktype": kt}

    @staticmethod
    def bar_key(code: str, kt: str) -> str:
        return f"{code}|{kt}"

    @staticmethod
    def source_of(code: str, kt: str) -> Tuple[str, Any]:
        """返回 (实际向 OpenD 请求的周期, 聚合规则或 None)"""
        if is_option_code(code) and kt in OPTION_AGG_FALLBACK:
            return OPTION_AGG_FALLBACK[kt]
        return kt, None

    def _needed_subscriptions(self) -> Tuple[Dict[str, Set[str]], Set[str]]:
        """返回 (code -> 需要的 SubType 名集合, 需要的 K 线 key 集合)"""
        needed: Dict[str, Set[str]] = {}
        keys: Set[str] = set()
        with self._lock:
            vc = self.state.view_count
            for i in range(vc):
                code = self.state.pane_codes[i]
                if not code:
                    continue
                kt = self.state.pane_ktypes[i] if self.state.pane_ktypes[i] in KTYPE_DEFS else DEFAULT_KTYPE
                s = needed.setdefault(code, set())
                src_kt, _rule = self.source_of(code, kt)
                s.update({"QUOTE", "ORDER_BOOK", KTYPE_DEFS[src_kt][0]})
                keys.add(self.bar_key(code, kt))
            # 持仓合约仅订阅 QUOTE，保证持仓面板盈亏实时跳动
            for p in self.state.positions:
                if p.get("code") and p.get("qty", 0) != 0:
                    needed.setdefault(p["code"], set()).add("QUOTE")
        return needed, keys

    def _reconcile_subscriptions(self) -> None:
        if not self.quote_ctx:
            return
        with self._sub_lock:
            needed, needed_keys = self._needed_subscriptions()
            now = time.time()

            # 1) 退订多余的 (仅退订满 1 分钟的，其余留给后台维护线程稍后重试)
            for code, held in list(self._subs.items()):
                extra = [st for st in held if st not in needed.get(code, set())]
                ripe = [st for st in extra if now - held[st] >= SUB_MIN_HOLD_SEC]
                if not ripe:
                    continue
                try:
                    ret, msg = self.quote_ctx.unsubscribe([code], [getattr(SubType, st) for st in ripe])
                    if ret == RET_OK:
                        for st in ripe:
                            held.pop(st, None)
                        if not held:
                            self._subs.pop(code, None)
                        log.info("已退订释放额度: %s %s", code, ripe)
                    else:
                        log.warning("退订 %s %s 失败: %s", code, ripe, msg)
                except Exception as exc:
                    log.warning("退订合约异常: %s", exc)

            # 2) 订阅缺少的
            for code, want in needed.items():
                held = self._subs.setdefault(code, {})
                missing = [st for st in want if st not in held]
                if not missing:
                    continue
                ret_sub, msg_sub = self.quote_ctx.subscribe(
                    [code], [getattr(SubType, st) for st in missing], subscribe_push=True
                )
                if ret_sub != RET_OK:
                    log.error("订阅 %s %s 失败: %s", code, missing, msg_sub)
                    with self._lock:
                        self._bump(f"订阅失败: {msg_sub}")
                    if not held:
                        self._subs.pop(code, None)
                    continue
                for st in missing:
                    held[st] = now
                log.info("已订阅 %s %s", code, missing)
                if "QUOTE" in missing:
                    with self._lock:
                        self.state.quotes.setdefault(code, {"code": code, "last": 0.0, "bid": 0.0, "ask": 0.0, "mid": 0.0})
                    ret_q, df_q = self.quote_ctx.get_stock_quote([code])
                    if ret_q == RET_OK and len(df_q) > 0:
                        self._on_quote_push(df_q)
                if "ORDER_BOOK" in missing:
                    with self._lock:
                        self.state.order_books.setdefault(code, {"bid": 0.0, "bid_vol": 0, "ask": 0.0, "ask_vol": 0})
                    ret_b, book_data = self.quote_ctx.get_order_book(code, num=1)
                    if ret_b == RET_OK:
                        self._on_book_push(book_data)

            # 3) 加载新需要的 K 线历史，丢弃不再显示的序列
            with self._lock:
                to_load = [k for k in needed_keys if k not in self.state.bars]
                for k in list(self.state.bars.keys()):
                    if k not in needed_keys:
                        self.state.bars.pop(k, None)
                        self._bar_gen.pop(k, None)
                        self._raw_bars.pop(k, None)
        for key in to_load:
            self._load_bars(key)

    def _load_bars(self, key: str, retry: bool = True) -> None:
        code, kt = key.split("|", 1)
        src_kt, rule = self.source_of(code, kt)
        sub_name, kl_name, n_req = KTYPE_DEFS[src_kt]
        bars: List[Dict[str, Any]] = []
        try:
            if kl_name is None:
                ret_t, df_t = self.quote_ctx.get_rt_ticker(code, num=n_req)
                if ret_t == RET_OK and len(df_t) > 0:
                    bars = self._aggregate_ticks([], df_t)
            else:
                ret_k, df_k = self.quote_ctx.get_cur_kline(code, num=n_req, ktype=getattr(KLType, kl_name))
                if ret_k == RET_OK and len(df_k) > 0:
                    for _, row in df_k.iterrows():
                        bar = self._row_to_bar(row)
                        if bar:
                            bars.append(bar)
                elif ret_k != RET_OK:
                    log.warning("拉取 %s K线失败: %s", key, df_k)
        except Exception as exc:
            log.warning("拉取 %s K线异常: %s", key, exc)

        with self._lock:
            if not retry and key not in self.state.bars:
                return  # 重载期间窗格已切换走
            if rule is not None:
                self._raw_bars[key] = bars[-MAX_BARS:]
                series = aggregate_bars(bars, rule)
            else:
                series = bars
            if kt == "5d":
                days = sorted({time.strftime("%Y-%m-%d", time.localtime(b["time"])) for b in series})[-5:]
                series = [b for b in series if time.strftime("%Y-%m-%d", time.localtime(b["time"])) in days]
            self.state.bars[key] = series[-MAX_BARS:]
            self._bar_gen[key] = self._bar_gen.get(key, 0) + 1
            self._bump()

        # 刚订阅时 OpenD 缓存的 K 线可能不完整，3 秒后补拉一次
        if retry and kl_name is not None and len(bars) < n_req:
            t = threading.Timer(3.0, self._load_bars, args=(key, False))
            t.daemon = True
            t.start()

    def _row_to_bar(self, row) -> Optional[Dict[str, Any]]:
        ts = self._parse_time_to_unix(str(row["time_key"]))
        if ts <= 0:
            return None
        return {
            "time": ts,
            "open": num(row["open"]),
            "high": num(row["high"]),
            "low": num(row["low"]),
            "close": num(row["close"]),
            "volume": int(num(row.get("volume", 0))),
        }

    @classmethod
    def _aggregate_ticks(cls, series: List[Dict[str, Any]], df) -> List[Dict[str, Any]]:
        """逐笔成交聚合为 30 秒 K 线 (原地更新 series 并返回)"""
        for _, row in df.iterrows():
            ts = cls._parse_time_to_unix(str(row.get("time", "")))
            price = float(row.get("price", 0.0) or 0.0)
            if ts <= 0 or price <= 0:
                continue
            bucket = ts - ts % 30
            vol = int(row.get("volume", 0) or 0)
            if series and series[-1]["time"] == bucket:
                b = series[-1]
                b["high"] = max(b["high"], price)
                b["low"] = min(b["low"], price)
                b["close"] = price
                b["volume"] = b.get("volume", 0) + vol
            elif not series or bucket > series[-1]["time"]:
                series.append({"time": bucket, "open": price, "high": price, "low": price, "close": price, "volume": vol})
        if len(series) > MAX_BARS:
            del series[: len(series) - MAX_BARS]
        return series

    def _pick_pair(self, underlying: str, mode: str, lo: float, hi: float, fb_mid: float = 0.0) -> Tuple[str, str, str, bool, bool]:
        """最近一个未收盘到期日中选 Call / Put → (call, put, 到期日, 是否全部命中区间, 是否用了价格兜底)。
        区间内多只命中: 取最接近区间中值且点差更窄者；区间内没有则取最接近中值者。
        |Delta| 模式下合约缺 Delta 时，按价格最接近 fb_mid (对应标的默认价格区间中值) 兜底，不报错。
        SPX 经 US..SPX 取链，OpenD 返回的 SPXW 周度合约与 SPX 月度合约同在该链内，原样使用返回的 code"""
        u_code = normalize_underlying_code(underlying)
        root = option_root_code(u_code)
        ret, df = self.quote_ctx.get_option_expiration_date(code=root)
        if ret != RET_OK and u_code in INDEX_SPOT_PROXY:
            ret, df = self.quote_ctx.get_option_expiration_date(code=INDEX_SPOT_PROXY[u_code][0])
        if ret != RET_OK:
            raise RuntimeError(f"获取到期日失败: {df}")
        spot = self._underlying_spot(u_code)[0]
        target = (lo + hi) / 2
        for expiry in live_expirations(sorted(str(x) for x in df["strike_time"].tolist()))[:3]:
            ret, chain = self.quote_ctx.get_option_chain(code=root, start=expiry, end=expiry)
            if ret != RET_OK or len(chain) == 0:
                continue
            rows = [(abs(float(r["strike_price"]) - spot), str(r["option_type"]).upper(), str(r["code"])) for _, r in chain.iterrows()]
            if spot > 0:
                rows.sort()
            codes = [c for _, _, c in rows][:(2 * PICK_STRIKE_RANGE + 1) * 2]  # 现价附近 ±60 档
            snaps: Dict[str, Dict[str, Any]] = {}
            snap_rows, err = self._snapshot_batched(codes)
            if err:
                raise RuntimeError(err)
            snaps.update({str(r["code"]): self._parse_snapshot_row(r) for r in snap_rows})
            span = max(hi - lo, 1e-6)

            def spread(x):
                return (x["ask"] - x["bid"]) / x["mid"] if x["bid"] > 0 and x["ask"] > 0 and x["mid"] > 0 else 1.0

            picks, inside, fallback = [], True, False
            for kind in ("CALL", "PUT"):
                side = [snaps[c] for _, t, c in rows if t == kind and c in snaps]
                if mode == "DELTA":
                    have = [x for x in side if x["delta"] != 0]
                    val = (lambda x: abs(x["delta"])) if have else (lambda x: x["ref"])
                    pool, t_mid, rng = (have, target, span) if have else ([x for x in side if x["ref"] > 0], fb_mid, max(fb_mid, 1e-6))
                    fallback = fallback or not have
                else:
                    val, pool, t_mid, rng = (lambda x: x["ref"]), [x for x in side if x["ref"] > 0], target, span
                hit = [x for x in pool if lo <= val(x) <= hi] if not (mode == "DELTA" and not have) else []
                if hit:
                    picks.append(min(hit, key=lambda x: abs(val(x) - t_mid) / rng + 0.5 * spread(x))["code"])
                else:
                    inside = False
                    picks.append(min(pool, key=lambda x: abs(val(x) - t_mid))["code"] if pool else next((c for _, t, c in rows if t == kind), ""))
            if any(picks):
                return picks[0], picks[1], expiry, inside, fallback
        raise RuntimeError("最近到期日没有可用合约")

    def ensure_default_pair(self, mode: str = "PRICE", lo: float = 0.8, hi: float = 1.2, force: bool = False,
                            underlying: str = "", fb_mid: float = 0.0, req_id: int = 0) -> Dict[str, Any]:
        """W1 / W2 载入 Call / Put (默认 SPY，可指定 SPX/SPY/QQQ/IWM)。force=False 时只在用户未手动选过合约、且当前默认已过期 / 条件已变 / 已偏离区间时更换。
        只换窗格合约，绝不撤销任何挂单 / TP / 本地 SL；原窗格合约有持仓或挂单时在结果中列出 busy_prev"""
        mode = "DELTA" if str(mode).upper() == "DELTA" else "PRICE"
        lo, hi = sorted((num(lo), num(hi)))
        und = normalize_underlying_code(underlying or config.DEFAULT_UNDERLYING)
        if und not in ("US.SPX", "US.SPY", "US.QQQ", "US.IWM"):
            und = normalize_underlying_code(config.DEFAULT_UNDERLYING)
        sym = und[3:]
        if not 0 < hi <= (1 if mode == "DELTA" else 10000) or lo < 0:
            return {"ok": False, "error": "筛选区间无效"}
        if not self.quote_ctx:
            return {"ok": False, "error": "OpenD 未连接"}
        if req_id:
            with self._lock:
                self._pair_latest = max(getattr(self, "_pair_latest", 0), req_id)  # 只应用最后一次点击的结果
        with self._pair_lock:
            with self._lock:
                if req_id and req_id < self._pair_latest:
                    return {"ok": True, "changed": False, "stale": True, "message": "已被更新的选约请求取代"}
                if not force and self._user_picked:
                    return {"ok": True, "changed": False, "message": "沿用已选合约"}
                cur = self._auto_pair
                if cur and cur.get("lotto") and self.lotto_active() and not force:
                    return {"ok": True, "changed": False, "message": "尾盘模式中，沿用 Lotto 合约"}
                if cur and not force:
                    codes = set(cur["codes"])
                    busy = any(x["code"] in codes and x.get("qty", 1) for x in [*self.state.positions, *self.state.orders])
                    refs = [num(self.state.quotes.get(c, {}).get("mid")) for c in codes]
                    drift = mode == "PRICE" and time.time() - cur["at"] > 600 and any(v > 0 and not lo <= v <= hi for v in refs)
                    if busy or not (expiry_over(cur["expiry"]) or drift or cur.get("lotto") or cur.get("und", "SPY") != sym
                                    or (cur["mode"], cur["lo"], cur["hi"]) != (mode, lo, hi)):
                        return {"ok": True, "changed": False, "message": "默认合约无需更换"}
                prev = [c for c in self.state.pane_codes[:2] if c]
                busy_prev = [c for c in prev if any(x["code"] == c and x.get("qty", 1) for x in [*self.state.positions, *self.state.orders])
                             or any(b["code"] == c for b in self._pending_entry_brackets.values())]
            try:
                if force and sym in LOTTO_SYMS and self.lotto_active():
                    st = dict(self._risk_load()["lotto"])
                    st["underlying"] = sym
                    with self._risk_lock:  # 尾盘标的随快捷条同步 (不触发重新选约)
                        self._risk_load()["lotto"]["underlying"] = sym
                        self._risk_dirty = True
                    call, put, expiry, inside = self.lotto_pick(st)
                    is_lotto, fallback = True, False
                else:
                    call, put, expiry, inside, fallback = self._pick_pair(sym, mode, lo, hi, fb_mid)
                    is_lotto = False
            except Exception as exc:
                log.warning("自动选取默认合约失败: %s", exc)
                return {"ok": False, "error": f"默认合约选取失败: {exc}"}
            with self._lock:
                if self._user_picked and not force:  # 选取期间用户已手动换过
                    return {"ok": True, "changed": False, "message": "沿用已选合约"}
                if req_id and req_id < self._pair_latest:  # 选取期间有更新的点击
                    return {"ok": True, "changed": False, "stale": True, "message": "已被更新的选约请求取代"}
                if force:
                    self.state.view_count = max(2, self.state.view_count)
                for i, c in enumerate((call, put)):
                    if c:
                        self.state.pane_codes[i] = c
                self._user_picked = False
                self._auto_pair = {"mode": "LOTTO" if is_lotto else mode, "lo": 0 if is_lotto else lo, "hi": 0 if is_lotto else hi, "at": time.time(),
                                   "expiry": expiry, "codes": [call, put], "und": sym, **({"lotto": True} if is_lotto else {})}
                if is_lotto:
                    self._lotto_loaded = True
                    self._lotto_pair = self._lotto_pair_doc(call, put, expiry, inside)
                self._bump(f"已载入 {sym} Call / Put ({expiry})")
        self._reconcile_subscriptions()
        note = ""
        if fallback:
            note = " (Delta 暂缺，已按价格最接近默认区间中值选取)"
        elif not inside:
            note = " (未精确命中区间，已自动选择最接近合约)"
        log.info("2-View 选约 %s %s %s: %s / %s%s", sym, mode, expiry, call, put, note)
        return {"ok": True, "changed": True, "codes": [call, put], "expiry": expiry, "underlying": sym, "inside": inside, "fallback": fallback,
                "lotto": is_lotto, "busy_prev": busy_prev,
                "message": f"已载入 {sym}{' 尾盘' if is_lotto else ''} {expiry}: W1 {call.replace('US.', '')} · W2 {put.replace('US.', '')}{note}"}

    _last_snapshot_calls = 0

    def _snapshot_batched(self, codes: List[str], size: int = SNAPSHOT_BATCH, gap: float = SNAPSHOT_GAP) -> Tuple[List[Any], str]:
        """get_market_snapshot 严格每批 <= 400 只；多批之间留 150ms 安全间隔，汇总完整报价 → (行列表, 错误)"""
        rows: List[Any] = []
        calls = 0
        for i in range(0, len(codes), size):
            if i:
                time.sleep(gap)
            ok_rate, wait_sec = self._snap_limiter.try_acquire()
            if not ok_rate:
                self._last_snapshot_calls = calls
                return rows, f"快照频控，请 {wait_sec}s 后重试"
            ret, df = self.quote_ctx.get_market_snapshot(codes[i:i + size])
            calls += 1
            if ret == RET_OK and len(df) > 0:
                rows.extend(r for _, r in df.iterrows())
        self._last_snapshot_calls = calls
        return rows, ""

    def get_t_option_chain(self, underlying: str, expiry: str = "", strike_range: Any = DEFAULT_STRIKE_RANGE, lotto: bool = False) -> Dict[str, Any]:
        if not self.quote_ctx:
            return {"ok": False, "error": "OpenD 未连接 (请先确认本地 Moomoo OpenD 已登录并运行在 127.0.0.1:11111)"}

        u_code = normalize_underlying_code(underlying)
        root = option_root_code(u_code)
        ret_exp, df_exp = self.quote_ctx.get_option_expiration_date(code=root)
        if ret_exp != RET_OK and u_code in INDEX_SPOT_PROXY:
            # 指数到期日获取失败 → 回退用代理 ETF (SPY) 的到期日列表
            log.warning("%s 到期日获取失败 (%s)，回退使用 %s 到期日", root, df_exp, INDEX_SPOT_PROXY[u_code][0])
            ret_exp, df_exp = self.quote_ctx.get_option_expiration_date(code=INDEX_SPOT_PROXY[u_code][0])
        if ret_exp != RET_OK:
            return {"ok": False, "error": f"获取到期日失败: {df_exp}"}

        expirations = [str(x) for x in df_exp["strike_time"].tolist()] if len(df_exp) > 0 else []
        if not expirations:
            return {"ok": False, "error": f"{u_code} 暂无可用期权到期日"}

        target_exp = expiry if expiry in expirations else (live_expirations(expirations) or expirations)[0]
        lotto_meta = None
        if lotto:  # 尾盘: SPX 当日 0DTE (收盘后顺延预览) / ETF 次日 1DTE
            sym = u_code[3:]
            sym = sym if sym in LOTTO_SYMS else "SPY"
            exps = sorted(str(e)[:10] for e in expirations)
            today = now_et().strftime("%Y-%m-%d")
            nxt = next((e for e in exps if e > today), "")
            if sym == "SPX":
                live0 = now_et().weekday() < 5 and now_et().hour < 16 and today in exps
                pick_exp, dte, prev = (today, "0DTE", False) if live0 else (nxt, "0DTE", True)
            else:
                pick_exp, dte, prev = nxt, "1DTE", False
            lotto_meta = {"und": sym, "dte": dte, "preview": prev, "expiry": pick_exp}
            if not expiry and pick_exp:
                target_exp = next((e for e in expirations if str(e)[:10] == pick_exp), target_exp)
        ret_chain, df_chain = self.quote_ctx.get_option_chain(
            code=root,
            start=target_exp,
            end=target_exp,
        )
        if ret_chain != RET_OK or len(df_chain) == 0:
            return {"ok": False, "error": f"获取期权链失败: {df_chain}"}

        spot, u_chg, u_chg_pct, spot_note = self._underlying_spot(u_code)
        u_name = u_code.replace("US.", "")

        strike_map: Dict[float, Dict[str, str]] = {}
        if lotto and u_code == "US.SPX" and df_chain["code"].astype(str).str.contains("SPXW").any():
            df_chain = df_chain[df_chain["code"].astype(str).str.contains("SPXW")]  # 尾盘 0DTE: 只用 SPXW 周度合约
        for _, row in df_chain.iterrows():
            k = float(row["strike_price"])
            otype = str(row["option_type"]).upper()
            strike_map.setdefault(k, {})[otype] = str(row["code"])

        all_strikes = sorted(strike_map.keys())
        if spot <= 0 and all_strikes:
            spot = all_strikes[len(all_strikes) // 2]
            spot_note = "估算现价 (行权价中位数)"
        rng = parse_strike_range(strike_range)  # 0 = 全部
        if lotto and rng:
            rng = max(rng, 60)  # 尾盘远虚值彩票单: 至少 ATM 上下各 60 档
        if rng and spot > 0 and len(all_strikes) > rng * 2 + 1:
            atm_idx = min(range(len(all_strikes)), key=lambda i: abs(all_strikes[i] - spot))
            low_i = max(0, atm_idx - rng)
            high_i = min(len(all_strikes), atm_idx + rng + 1)
            selected_strikes = all_strikes[low_i:high_i]
        else:
            selected_strikes = all_strikes

        batch_codes: List[str] = []
        for k in selected_strikes:
            pair = strike_map[k]
            if "CALL" in pair:
                batch_codes.append(pair["CALL"])
            if "PUT" in pair:
                batch_codes.append(pair["PUT"])

        snap_lookup: Dict[str, Dict[str, Any]] = {}
        total_call_vol = 0
        total_put_vol = 0
        iv_samples: List[float] = []

        if batch_codes:
            snap_rows, err = self._snapshot_batched(batch_codes)
            if err:
                return {"ok": False, "error": err}
            for r in snap_rows:
                info = self._parse_snapshot_row(r)
                c_str = info["code"]
                if info["iv"] > 0:
                    iv_samples.append(info["iv"])
                if re.search(r"\d{6}C\d+$", c_str):
                    total_call_vol += info["vol"]
                else:
                    total_put_vol += info["vol"]
                snap_lookup[c_str] = info

        rows = []
        for k in selected_strikes:
            pair = strike_map[k]
            c_code = pair.get("CALL", "")
            p_code = pair.get("PUT", "")
            c_info = snap_lookup.get(c_code, {"code": c_code, "bid": 0, "ask": 0, "mid": 0, "last": 0, "chg_pct": 0, "iv": 0, "vol": 0, "oi": 0, "delta": 0, "ref": 0})
            p_info = snap_lookup.get(p_code, {"code": p_code, "bid": 0, "ask": 0, "mid": 0, "last": 0, "chg_pct": 0, "iv": 0, "vol": 0, "oi": 0, "delta": 0, "ref": 0})
            rows.append({
                "strike": k,
                "call_itm": bool(spot > 0 and k < spot),
                "put_itm": bool(spot > 0 and k > spot),
                "call": c_info,
                "put": p_info,
            })

        avg_iv = round(sum(iv_samples) / len(iv_samples), 2) if iv_samples else 0.0
        pc_ratio = round(total_put_vol / total_call_vol, 2) if total_call_vol > 0 else 0.0

        return {
            "ok": True,
            "underlying": u_code,
            "name": u_name,
            "spot": spot,
            "spot_note": spot_note,
            "chg": u_chg,
            "chg_pct": u_chg_pct,
            "expirations": expirations,
            "selected_expiry": target_exp,
            "avg_iv": avg_iv,
            "pc_ratio": pc_ratio,
            "total_call_vol": total_call_vol,
            "total_put_vol": total_put_vol,
            "rows": rows,
            "total_strikes": len(all_strikes), "loaded_strikes": len(selected_strikes), "strike_range": rng or "all",
            "snapshot_calls": self._last_snapshot_calls,
            "lotto_meta": lotto_meta,
        }

    def _settle_entry_brackets(self, orders: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """主单结束时取出其附加 TP/SL (需持有 _lock): 有成交则按成交张数挂出，未成交即撤单则直接清除"""
        ready = []
        for o in orders:
            if o["order_status"] not in self.TERMINAL_ORDER_STATUSES or o["order_id"] not in self._pending_entry_brackets:
                continue
            spec = self._pending_entry_brackets.pop(o["order_id"])
            dealt = int(o["qty"] if o["order_status"] == "FILLED_ALL" else o["dealt_qty"])
            if dealt > 0:
                spec = {**spec, "order_id": o["order_id"], "qty": dealt, "fill_price": o["dealt_avg_price"] or o["price"]}
                self._settling[o["order_id"]] = spec  # 保护单挂出前仍保留在文件中
                ready.append(spec)
        return ready

    def _start_entry_brackets(self, specs: List[Dict[str, Any]]) -> None:
        for spec in specs:
            threading.Thread(target=self._execute_entry_bracket, args=(spec,), daemon=True).start()

    def sync_account_state(self) -> None:
        if not self.trd_ctx:
            return
        triggered: List[Dict[str, Any]] = []
        try:
            env_enum = self._trd_env_enum
            started = time.time()
            ret_p, df_p = self.trd_ctx.position_list_query(trd_env=env_enum, acc_id=self._acc_id())
            positions = []
            if ret_p == RET_OK and len(df_p) > 0:
                for _, row in df_p.iterrows():
                    qty = num(row["qty"])
                    # 保留数量为 0 的合约，用于展示其盈亏/今日盈亏
                    positions.append({
                        "code": str(row["code"]),
                        "name": str(row.get("stock_name", row["code"])),
                        "qty": qty,
                        "can_sell_qty": num(row.get("can_sell_qty")),
                        "cost_price": num(row.get("cost_price")),
                        "avg_cost": num(row.get("average_cost")),
                        "nominal_price": num(row.get("nominal_price")),
                        "market_val": num(row.get("market_val")),
                        "pl_val": num(row.get("pl_val")),
                        "pl_ratio": num(row.get("pl_ratio")),
                        "today_pl_val": num(row.get("today_pl_val")),
                        "realized_pl": num(row.get("realized_pl")),
                        "unrealized_pl": num(row.get("unrealized_pl")),
                        "today_buy_qty": num(row.get("today_buy_qty")),
                        "today_sell_qty": num(row.get("today_sell_qty")),
                        "side": str(row.get("position_side", "LONG")),
                    })

            ret_o, df_o = self.trd_ctx.order_list_query(trd_env=env_enum, acc_id=self._acc_id())
            deals: List[Dict[str, Any]] = []
            if env_enum == TrdEnv.REAL:
                ret_d, df_d = self.trd_ctx.deal_list_query(trd_env=env_enum, acc_id=self._acc_id())
                if ret_d == RET_OK:
                    deals = [self._deal_from_deal_row(r) for _, r in df_d.iterrows()]
                else:
                    log.warning("成交查询失败，改用订单 dealt_qty × dealt_avg_price: %s", df_d)
                    if ret_o == RET_OK:
                        deals = [d for d in (self._deal_from_order_row(r) for _, r in df_o.iterrows()) if d]
            elif ret_o == RET_OK:
                deals = [d for d in (self._deal_from_order_row(r) for _, r in df_o.iterrows()) if d]
            self._upsert_deals(deals, replace=True)
            orders: List[Dict[str, Any]] = []
            orders_all: List[Dict[str, Any]] = []
            if ret_o == RET_OK and len(df_o) > 0:
                for _, row in df_o.iterrows():
                    od = self._order_from_row(row)
                    orders_all.append(od)  # 保留全部状态 (已成交/已撤/失败/活跃)
                    if od["order_status"] in self.ACTIVE_ORDER_STATUSES:
                        orders.append(od)

            acc_summary: Dict[str, Any] = {}
            ret_a, df_a = self.trd_ctx.accinfo_query(trd_env=env_enum, acc_id=self._acc_id())
            if ret_a == RET_OK and len(df_a) > 0:
                arow = df_a.iloc[0]
                acc_summary = {
                    "total_assets": float(arow.get("total_assets", 0.0) or 0.0),
                    "cash": float(arow.get("cash", 0.0) or 0.0),
                    "power": float(arow.get("power", 0.0) or 0.0),
                    "currency": str(arow.get("currency", "USD")),
                }

            with self._lock:
                if env_enum != self._trd_env_enum:
                    return  # 查询期间已切换账户，丢弃旧账户的数据
                if ret_p == RET_OK:
                    self.state.positions = positions
                if ret_o == RET_OK:
                    triggered = self._settle_entry_brackets(orders_all)
                if ret_o == RET_OK:
                    self.state.orders = orders
                if ret_o == RET_OK:
                    self.state.orders_all = sorted(orders_all, key=lambda o: o["create_time"], reverse=True)
                self.state.account_info = acc_summary
                if ret_p == RET_OK:
                    held = {p["code"] for p in positions if p["qty"] > 0 and p["side"] == "LONG"}
                    for code in self._local_stops.keys() - held:
                        stop = self._local_stops[code]
                        if stop.get("since", stop["created"]) > started:
                            continue
                        self._local_stops.pop(code)
                        self._stop_firing[code] = time.time()
                    if ret_o == RET_OK:
                        self._follow_position({p["code"]: int(p["qty"]) for p in positions if p["code"] in held}, orders_all)
                self._bump()
        except Exception as exc:
            log.warning("同步账户持仓/挂单失败: %s", exc)
        try:
            if ret_a == RET_OK and env_enum == self._trd_env_enum:
                self._risk_update(self.state.trd_env, acc_summary.get("total_assets", 0.0), deals)
        except Exception as exc:
            log.warning("风控状态更新失败: %s", exc)
        self._start_entry_brackets(triggered)

    # ================= 风控熔断 / 每日目标 / 尾盘 Lotto 模式 =================
    # 熔断只拦「新开仓 / 加仓 (BUY)」: 平仓、全平、撤单、TP 成交、本地止损、改保护单一律不经过 check_risk_lockout
    @staticmethod
    def _atomic_json(path: Path, doc: Dict[str, Any]) -> None:
        tmp = path.with_name(path.name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        for attempt in range(4):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if attempt == 3:
                    raise
                time.sleep(0.03)

    def _risk_load(self) -> Dict[str, Any]:
        with self._risk_lock:
            if self._risk is not None:
                return self._risk
            doc: Dict[str, Any] = {}
            try:
                doc = json.loads(RISK_FILE.read_text(encoding="utf-8"))
                if not isinstance(doc, dict):
                    raise ValueError("格式不正确")
            except FileNotFoundError:
                doc = {}
            except Exception as exc:
                bad = RISK_FILE.with_name(f"{RISK_FILE.name}.corrupt-{int(time.time())}")
                try:
                    os.replace(RISK_FILE, bad)
                except OSError:
                    pass
                doc = {}
                self._alert(f"⚠ 风控状态文件已损坏 ({exc})，今日基准净值 / 连亏记录已重置，请核对。原文件已存为 {bad.name}")
            sets = doc.get("settings") if isinstance(doc.get("settings"), dict) else {}
            rt = doc.get("lotto_rt") if isinstance(doc.get("lotto_rt"), dict) else {}
            self._risk = {
                "settings": {e: clean_risk_settings(sets.get(e)) for e in ENVS},
                "lotto": clean_lotto_settings(doc.get("lotto")),
                "lotto_rt": {"manual": rt.get("manual") if isinstance(rt.get("manual"), bool) else None,
                             "manual_day": str(rt.get("manual_day", "")),
                             "exit_before": clean_exit_opts(rt["exit_before"]) if isinstance(rt.get("exit_before"), dict) else None},
                "days": doc.get("days") if isinstance(doc.get("days"), dict) else {},
                "fees": self._clean_fee_doc(doc.get("fees")),
                "guard": exec_engine.clean_guard(doc.get("guard")),
            }
            if "guard" not in doc:  # 升级: 模拟盘连亏熔断改为默认开启，旧文件首次升级时同步
                self._risk["settings"]["SIMULATE"]["loss_streak_on"] = True
            self._risk_dirty = False
            return self._risk

    @staticmethod
    def _clean_fee_doc(raw: Any) -> Dict[str, Any]:
        raw = raw if isinstance(raw, dict) else {}
        region = fee_engine.norm_region(raw.get("region", "US_RESIDENT"))
        ov = raw.get("params") if isinstance(raw.get("params"), dict) else {}
        ov = {**ov, **({"US_RESIDENT": ov["US"]} if "US" in ov and "US_RESIDENT" not in ov else {})}  # 旧配置 US -> US_RESIDENT
        return {"region": region,
                "params": {r: fee_engine.clean_params(r, ov.get(r)) for r in fee_engine.REGIONS}}

    def _fee_cfg(self) -> Tuple[str, Dict[str, float]]:
        f = self._risk_load()["fees"]
        return f["region"], f["params"][f["region"]]

    def _est_fee(self, side: str, qty: float, price: float, code: str) -> Dict[str, float]:
        region, params = self._fee_cfg()
        return fee_engine.calc_order_fee(side, qty, price, code, region, params)

    def _risk_save(self) -> None:
        with self._risk_lock:
            if not self._risk_dirty or self._risk is None:
                return
            doc = {"version": 1, **self._risk}
            try:
                self._atomic_json(RISK_FILE, doc)
                self._risk_dirty = False
            except OSError as exc:
                log.error("风控状态写入失败: %s", exc)
                self._alert(f"⚠ 风控状态文件写入失败 ({exc})，重启后可能丢失今日连亏 / 锁定记录")

    def _risk_day(self, env: str) -> Tuple[str, Dict[str, Any]]:
        risk = self._risk_load()
        today = now_et().strftime("%Y-%m-%d")
        days = risk["days"]
        if today not in days or not isinstance(days[today], dict):
            days[today] = {}
            for old in sorted(days)[:-14]:
                days.pop(old, None)
            self._risk_dirty = True
        day = days[today].get(env)
        if not isinstance(day, dict):
            day = days[today][env] = new_risk_day()
            self._risk_dirty = True
        for k, v in new_risk_day().items():
            day.setdefault(k, v)
        return today, day

    def _risk_reasons(self, env: str, day: Dict[str, Any], assets: float, use_ref: bool = True) -> Tuple[List[str], str]:
        s = self._risk["settings"][env]
        label = "实盘" if env == "REAL" else "模拟盘"
        ref = day.get("unlock_ref") if use_ref else None
        reasons: List[str] = []
        msgs: List[str] = []
        n = int(day["consecutive_losses"])
        if (env == "REAL" or s["loss_streak_on"]) and n >= s["max_consecutive_losses"] and not (ref and n <= ref["streak"]):
            reasons.append("CONSECUTIVE_LOSS")
            msgs.append(f"已达到{label}连续 {s['max_consecutive_losses']} 笔亏损限制")
        base = float(day["start_of_day_equity"])
        if True:
            pnl = self._risk_pnl(env, day, assets)["risk_pnl"]
            pct = pnl / base * 100 if base > 0 else 0.0
            usd_hit = s["max_loss_usd_on"] and pnl <= -abs(s["max_loss_usd"])
            pct_hit = base > 0 and s["max_loss_pct_on"] and pct <= -abs(s["max_loss_pct"])
            if ref and (usd_hit or pct_hit):  # 手动解锁后，需在解锁时的亏损上再扩大一段才会重新锁定
                lims = ([s["max_loss_usd"]] if s["max_loss_usd_on"] else []) + ([s["max_loss_pct"] * base / 100] if s["max_loss_pct_on"] and base > 0 else [])
                if lims and pnl > ref["pnl"] - max(25.0, 0.25 * min(lims)):
                    usd_hit = pct_hit = False
            if usd_hit:
                reasons.append("MAX_LOSS_USD")
            if pct_hit:
                reasons.append("MAX_LOSS_PCT")
            if usd_hit or pct_hit:
                msgs.append(f"已触发当日最大亏损限制（{fmt_usd(pnl)} / {pct:.1f}%）")
        return reasons, (("⛔ " + "；".join(msgs) + "，今日禁止新开仓") if msgs else "")

    def _risk_evaluate(self, env: str) -> Dict[str, Any]:
        """按最新净资产 / 连亏评估并在触发时锁定 (已锁定则保持，只能手动解除)。调用方持有 _risk_lock"""
        _, day = self._risk_day(env)
        if day["locked"] or env != self.state.trd_env:
            return day
        assets = num((self.state.account_info or {}).get("total_assets"))
        reasons, msg = self._risk_reasons(env, day, assets)
        if reasons:
            day.update(locked=True, lock_reasons=reasons, lock_msg=msg, locked_at=now_et().strftime("%Y-%m-%d %H:%M:%S"),
                       locked_ts=time.time())
            self._risk_dirty = True
            log.warning("风控熔断触发 (%s): %s", env, msg)
            self._alert(msg)
        return day

    def _fee_entry(self, day: Dict[str, Any], oid: str, d: Dict[str, Any]) -> Dict[str, Any]:
        e = day["order_fees"].get(oid)
        if e is None:
            e = day["order_fees"][oid] = {
                "code": str(d["code"]), "side": d["side"], "qty": 0.0, "notional": 0.0, "price": 0.0, "estimated_fee": 0.0,
                "actual_fee": None, "fee_diff": None, "fee_source": "ESTIMATED", "fee_details": [], "verified_at": "",
                "retry_count": 0, "first_seen": time.time(), "next_try": time.time() + FEE_FIRST_DELAY, "parts": {}, "region": "",
                "api_down": False}
        return e

    def _fee_refresh_entry(self, e: Dict[str, Any], env: str) -> None:
        """按当前地区重算预估费；已核验订单保留实扣，只刷新与预估的差异"""
        if e["qty"] <= 0:
            return
        e["price"] = round(e["notional"] / e["qty"], 4)
        f = self._est_fee(e["side"], e["qty"], e["price"], e["code"])
        e["estimated_fee"] = f["total"]
        e["region"] = self._fee_cfg()[0]
        if e["fee_source"] == "BROKER_VERIFIED":
            e["fee_diff"] = round(e["actual_fee"] - e["estimated_fee"], 2)
        else:
            e["parts"] = {k: f[k] for k in ("commission", "platform", "contract", "settlement", "exchange", "regulatory")}
            # 实盘: 券商账单是唯一真源。API 未结算 → PENDING_VERIFY (费用按 0 计并标注「结算中」，绝不用本地预估冒充)；
            # 仅当 order_fee_query 整体不可用 (api_down) 才降级为预估
            e["fee_source"] = "PENDING_VERIFY" if env == "REAL" and not e.get("api_down") else "ESTIMATED"

    def _stress_extra(self, day: Dict[str, Any]) -> float:
        """压力测试 (仅展示): 每笔市价单额外扣 2 ticks 滑点"""
        types = {o["order_id"]: str(o.get("order_type", "")).upper() for o in self.state.orders_all}
        extra = 0.0
        for oid, e in day["order_fees"].items():
            if types.get(oid) == "MARKET" and e["qty"] > 0:
                extra += 2 * get_option_tick_size(e["code"], e["price"] or 1.0) * 100 * e["qty"]
        return extra

    def _fee_by_code(self, day: Dict[str, Any]) -> Dict[str, float]:
        out: Dict[str, float] = {}
        for e in day["order_fees"].values():
            out[e["code"]] = round(out.get(e["code"], 0.0) + self._fee_of(e), 2)
        return out

    @staticmethod
    def _fee_of(e: Optional[Dict[str, Any]]) -> float:
        if not e:
            return 0.0
        if e["fee_source"] == "BROKER_VERIFIED" and e.get("actual_fee") is not None:
            return float(e["actual_fee"])
        if e["fee_source"] == "PENDING_VERIFY":
            return 0.0  # 实盘未结算: 不用本地估算覆盖账单，等待 API 实扣
        return float(e["estimated_fee"])

    def _risk_recompute(self, env: str, day: Dict[str, Any]) -> None:
        """费用变化后重算: 每笔完整交易的 net_pnl = gross_pnl - 费用，连亏次数严格按扣费后净盈亏判定"""
        fees = day["order_fees"]
        for e in fees.values():
            self._fee_refresh_entry(e, env)
        for t in day["completed_trades"]:
            oids = t.get("order_ids")
            if oids is None:
                continue  # 旧版记录 (未扣费)，保持原样
            gross = float(t.get("gross_pnl", t["net_pnl"]))
            fee = round(sum(self._fee_of(fees.get(o)) for o in oids), 2)
            t.update(gross_pnl=round(gross, 2), fees=fee, net_pnl=round(gross - fee, 2),
                     fee_verified=bool(oids) and all(fees.get(o, {}).get("fee_source") == "BROKER_VERIFIED" for o in oids))
            t["loss"] = t["net_pnl"] < 0
        n = 0
        for t in reversed(day["completed_trades"]):
            if not t["loss"]:
                break
            n += 1
        if n != day["consecutive_losses"]:
            day["consecutive_losses"] = n
        self._risk_dirty = True

    def _risk_apply_deals(self, env: str, day: Dict[str, Any], today: str, deals: List[Dict[str, Any]]) -> None:
        """成交 → 合约多头生命周期 (持仓 0→>0 起算，回到 0 记为 1 笔完整交易；TP1/TP2 分批卖出合并为同一笔)。
        同时按委托 (order) 累计成交并计费；完整交易的净盈亏 = 毛盈亏 - 该交易涉及委托的手续费"""
        if day["realized_gross"] is None:
            day["realized_gross"] = round(sum(float(t.get("gross_pnl", t["net_pnl"])) for t in day["completed_trades"]), 2)
        todays = [d for d in deals if str(d.get("time_str", ""))[:10] == today and d.get("qty", 0) > 0]
        for d in sorted(todays, key=lambda x: (x["time"], 0 if x["side"] == "BUY" else 1, x["id"])):
            prev = float(day["done"].get(d["id"], 0))
            delta = round(float(d["qty"]) - prev, 6)
            if delta <= 0:
                continue
            day["done"][d["id"]] = float(d["qty"])
            self._risk_dirty = True
            code, px = str(d["code"]), float(d["price"])
            mult = 100.0 if is_option_code(code) else 1.0
            oid = str(d.get("order_id") or d["id"])
            fe = self._fee_entry(day, oid, d)
            if env == "REAL" or fe["fee_source"] == "BROKER_VERIFIED":  # 新成交 (含已核验订单追加成交) → 重新计时: +3s/+15s/+60s 重查
                fe.update(fee_source="PENDING_VERIFY" if env == "REAL" else "ESTIMATED", retry_count=0, first_seen=time.time(),
                          next_try=time.time() + FEE_FIRST_DELAY)
            fe["qty"] += delta
            fe["notional"] += delta * px
            cyc = day["cycles"].setdefault(code, {"qty": 0.0, "cost": 0.0, "proceeds": 0.0, "opened": str(d.get("time_str", "")), "bought": 0.0, "oids": []})
            cyc.setdefault("bought", cyc["qty"])
            cyc.setdefault("oids", None)
            if d["side"] == "BUY":
                if cyc["qty"] <= 1e-9:
                    cyc.update(qty=0.0, cost=0.0, proceeds=0.0, bought=0.0, opened=str(d.get("time_str", "")), oids=[])
                cyc["qty"] += delta
                cyc["bought"] += delta
                cyc["cost"] += delta * px * mult
                if cyc["oids"] is not None and oid not in cyc["oids"]:
                    cyc["oids"].append(oid)
                continue
            if cyc["qty"] <= 1e-9:
                continue  # 没有今日买入记录 (隔夜持仓等)，无法核算成本，不计入
            sold = min(delta, cyc["qty"])
            avg_cost = cyc["cost"] / cyc["bought"] if cyc["bought"] > 0 else px * mult
            day["realized_gross"] = round(day["realized_gross"] + sold * (px * mult - avg_cost), 4)
            cyc["qty"] -= sold
            cyc["proceeds"] += sold * px * mult
            if cyc["oids"] is not None and oid not in cyc["oids"]:
                cyc["oids"].append(oid)
            if cyc["qty"] <= 1e-9:
                gross = round(cyc["proceeds"] - cyc["cost"], 2)
                day["completed_trades"].append({"code": code, "opened_at": cyc["opened"], "closed_at": str(d.get("time_str", "")),
                                                "cost": round(cyc["cost"], 2), "proceeds": round(cyc["proceeds"], 2),
                                                "gross_pnl": gross, "net_pnl": gross, "loss": gross < 0, "fees": 0.0,
                                                **({"order_ids": list(cyc["oids"])} if cyc["oids"] is not None else {})})
                day["cycles"].pop(code, None)
                if env == self.state.trd_env and time.time() - float(d.get("time", 0)) < 180:
                    self._start_cooldown(gross < 0)  # 完整平仓后进入离场冷静期
        self._risk_recompute(env, day)

    def _risk_pnl(self, env: str, day: Dict[str, Any], assets: Optional[float] = None) -> Dict[str, Any]:
        """今日盈亏口径: 毛 = 已实现 + 持仓浮动 (按当日买入成本)；净 = 毛 - 手续费。
        熔断用盈亏: 模拟盘 = 净；实盘 = min(券商净资产变动, 净) 取更保守者"""
        realized = float(day.get("realized_gross") or 0.0)
        floating = 0.0
        if env == self.state.trd_env:
            for code, cyc in day["cycles"].items():
                if cyc["qty"] <= 1e-9 or not cyc.get("bought"):
                    continue
                q = self.state.quotes.get(code, {})
                mark = num(q.get("mid")) or num(q.get("last"))
                if mark > 0:
                    mult = 100.0 if is_option_code(code) else 1.0
                    floating += cyc["qty"] * (mark * mult - cyc["cost"] / cyc["bought"])
        gross = realized + floating
        fees = sum(self._fee_of(e) for e in day["order_fees"].values())
        net = gross - fees
        base = float(day["start_of_day_equity"])
        if assets is None:
            assets = num((self.state.account_info or {}).get("total_assets"))
        delta = assets - base if base > 0 and assets > 0 else None
        risk = min(delta, net) if env == "REAL" and delta is not None else net
        return {"realized": realized, "floating": floating, "gross": gross, "fees": fees, "net": net, "equity_delta": delta, "risk_pnl": risk}

    # ---------- 手续费: 地区设置 / 实盘实扣复验 (OpenD order_fee_query，事件驱动 + 退避 + 冷却) ----------
    def fee_view(self) -> Dict[str, Any]:
        f = self._risk_load()["fees"]
        return {"region": f["region"], "params": f["params"], "defaults": fee_engine.FEE_DEFAULTS, "names": fee_engine.REGION_NAMES}

    def fee_set(self, region: Any = None, params: Any = None, reset: bool = False) -> Dict[str, Any]:
        with self._risk_lock:
            f = self._risk_load()["fees"]
            if region is not None:
                r = fee_engine.norm_region(region, "")
                if r not in fee_engine.REGIONS:
                    return {"ok": False, "error": "账户地区仅支持 US_RESIDENT / US_NON_RESIDENT / CA / HK"}
                f["region"] = r
            tgt = fee_engine.norm_region(params.get("region", f["region"])) if isinstance(params, dict) else f["region"]
            if reset:
                f["params"][f["region"]] = dict(fee_engine.FEE_DEFAULTS[f["region"]])
            elif isinstance(params, dict) and tgt in fee_engine.REGIONS:
                f["params"][tgt] = fee_engine.clean_params(tgt, params.get("values", params))
            for env in ENVS:  # 即时重算当日所有预估订单 (已核验的保留实扣)
                _, day = self._risk_day(env)
                self._risk_recompute(env, day)
                if env == self.state.trd_env:
                    self._risk_evaluate(env)
            self._risk_dirty = True
            self._risk_save()
        with self._lock:
            self._bump(f"账户地区费率已更新: {self._fee_cfg()[0]}")
        return {"ok": True, "fees": self.fee_view(), "risk": self.risk_view()}

    def _region_hint(self, e: Dict[str, Any], amt: float, region: str) -> str:
        """US_RESIDENT 下实扣更接近 US 非居民 / CA 费率时给出提示"""
        if region != "US_RESIDENT":
            return ""
        try:
            fc = self._risk_load()["fees"]["params"]
            est = {r: fee_engine.calc_order_fee(e["side"], e["qty"], e["price"], e["code"], r, fc[r])["total"] for r in ("US_NON_RESIDENT", "CA")}
            cur = abs(amt - e["estimated_fee"])
            best = min(est, key=lambda r: abs(est[r] - amt))
            if abs(est[best] - amt) < cur and abs(est[best] - amt) <= max(0.05, 0.1 * amt):
                return "。当前实扣与 US 非居民/CA 费率更接近，建议核对账户收费方案"
        except Exception:
            pass
        return ""

    @staticmethod
    def _fee_bucket(details: Any) -> Dict[str, float]:
        out: Dict[str, float] = {}
        for it in details or []:
            name, amt = (str(it[0]), num(it[1])) if isinstance(it, (list, tuple)) and len(it) >= 2 else (str(it), 0.0)
            low = name.lower()
            k = ("commission" if "commission" in low or "佣金" in name else "platform" if "platform" in low or "平台" in name
                 else "settlement" if "settle" in low or "交收" in name
                 else "exchange" if "exchange" in low or "cboe" in low or "交易所" in name else "contract" if "contract" in low or "合约" in name else "regulatory")
            out[k] = out.get(k, 0.0) + amt
        return {k: round(v, 2) for k, v in out.items()}

    def fee_verify_tick(self, force: bool = False, now: Optional[float] = None) -> Dict[str, Any]:
        """仅实盘: 对已成交且未核验的订单批量调用 order_fee_query。成交后 2s 首查，空 / 0 按 5s→15s→30s 退避最多重试 3 次；
        批量 <=100；两次调用之间至少冷却 4s。已 BROKER_VERIFIED 的订单永久缓存。接口不可用时降级为预估，绝不阻断交易"""
        now = time.time() if now is None else now
        if self.state.trd_env != "REAL":
            self._fee_env_seen = self.state.trd_env
            return {"ok": False, "skipped": True, "error": "仅实盘支持费用复验"}
        if not self.trd_ctx:
            return {"ok": False, "skipped": True, "error": "交易连接未就绪"}
        with self._risk_lock:
            _, day = self._risk_day("REAL")
            real_ids = [oid for oid, e in day["order_fees"].items() if e["qty"] > 0 and not str(oid).startswith("deal-")]
            if force or self._fee_env_seen != "REAL":  # 切到实盘 / 手动刷新: 把当日全部已成交订单合并成一次批量查询
                self._fee_env_seen = "REAL"
                for oid in real_ids:
                    e = day["order_fees"][oid]
                    e["api_down"] = False
                    if e["fee_source"] != "BROKER_VERIFIED":
                        e.update(retry_count=0, first_seen=now, next_try=0.0, fee_source="PENDING_VERIFY")
                    else:
                        e["next_try"] = 0.0
                force_all = True
            else:
                force_all = False
            if now - self._fee_last_call < FEE_COOLDOWN:
                return {"ok": True, "throttled": True}
            if force_all:
                due = real_ids[:FEE_BATCH]
            else:
                due = [oid for oid in real_ids if day["order_fees"][oid]["fee_source"] != "BROKER_VERIFIED"
                       and day["order_fees"][oid]["retry_count"] < FEE_MAX_RETRY and day["order_fees"][oid]["next_try"] <= now][:FEE_BATCH]
            if not due:
                return {"ok": True, "queried": 0}
            self._fee_last_call = now
        got: Dict[str, Any] = {}
        err = ""
        try:
            ret, df = self.trd_ctx.order_fee_query(order_id_list=due, acc_id=self._acc_id(), trd_env=TrdEnv.REAL)  # 一次批量，严禁逐单循环
            if ret != RET_OK:
                err = str(df)
            else:
                for _, r in df.iterrows():
                    got[str(r["order_id"])] = r
        except Exception as exc:  # 接口不支持 / 暂时报错: 降级
            err = f"{type(exc).__name__}: {exc}"
        with self._risk_lock:
            _, day = self._risk_day("REAL")
            region = self._fee_cfg()[0]
            verified = 0
            for oid in due:
                e = day["order_fees"].get(oid)
                if not e:
                    continue
                r = got.get(oid)
                amt = num(r.get("fee_amount")) if r is not None else 0.0
                if e["fee_source"] == "BROKER_VERIFIED" and amt <= 0:
                    continue  # 已落账的订单，本次查询为空则保留原实扣
                if amt > 0:
                    self._fee_refresh_entry(e, "REAL")
                    det = r.get("fee_details")
                    det = [list(x) for x in det] if isinstance(det, (list, tuple)) else []
                    parts = self._fee_bucket(det)
                    if det and sum(parts.values()) <= 0:
                        parts = {}
                    e.update(actual_fee=round(amt, 2), fee_source="BROKER_VERIFIED", fee_details=det, parts=parts or {"other": round(amt, 2)},
                             verified_at=now_et().strftime("%Y-%m-%d %H:%M:%S"), fee_diff=round(amt - e["estimated_fee"], 2))
                    verified += 1
                    diff = e["fee_diff"]
                    if abs(diff) >= 0.10 or (e["estimated_fee"] > 0 and abs(diff) / e["estimated_fee"] > 0.20):
                        msg = (f"⚠ 实盘费用复验差异：当前地区[{region}]预估 ${e['estimated_fee']:.2f}，券商实扣 ${amt:.2f}"
                               f"（差 {'+' if diff >= 0 else '-'}${abs(diff):.2f}），请核对「账户地区」设置是否正确！")
                        msg += self._region_hint(e, amt, region)
                        day["fee_warnings"] = (day["fee_warnings"] + [msg])[-20:]
                        log.warning(msg)
                else:
                    e["retry_count"] += 1
                    # 下一次重查: 距成交 +15s / +60s；3 次用尽后保持「API 结算中」(费用不估算)，可手动刷新再查
                    e["next_try"] = e["first_seen"] + FEE_SCHEDULE[e["retry_count"]] if e["retry_count"] < FEE_MAX_RETRY else 1e18
                    if err and e["retry_count"] == 1:
                        log.warning("order_fee_query 不可用，回退预估费用 (%s): %s", region, err)
            if err and "not support" in err.lower():
                for e in day["order_fees"].values():
                    if e["fee_source"] != "BROKER_VERIFIED":
                        e.update(fee_source="ESTIMATED", retry_count=FEE_MAX_RETRY, api_down=True)  # 接口不可用: 明确降级为预估
            self._risk_recompute("REAL", day)  # 倒推重算: 完整交易净盈亏 / 连亏 / 今日费用
            self._risk_evaluate("REAL")
            self._risk_save()
        with self._lock:
            self._bump("实盘费用已复验" if verified else "")
        return {"ok": True, "queried": len(due), "verified": verified, "error": err}

    # ---------- 撤单回执 / 三段护栏追单 ----------
    def _guard(self) -> Dict[str, Any]:
        return self._risk_load()["guard"]

    def _cancel_event(self, oid: str) -> threading.Event:
        with self._lock:
            ev = self._cancel_events.get(oid)
            if ev is None:
                ev = self._cancel_events[oid] = threading.Event()
                if self._order_live.get(oid, ("", 0))[0] in ("CANCELLED_ALL", "DELETED"):
                    ev.set()
            if len(self._cancel_events) > 200:
                for k in list(self._cancel_events)[:100]:
                    self._cancel_events.pop(k, None)
            return ev

    def _wait_cancels(self, oids: List[str], timeout: float = 0.35) -> bool:
        deadline = time.time() + timeout
        t0 = time.time()
        ok = True
        for oid in oids:
            if not self._cancel_event(oid).wait(max(0.0, deadline - time.time())):
                ok = False
        log.info("撤单回执等待 %s: %.0fms", "命中" if ok else "超时 (回退轮询)", (time.time() - t0) * 1000)
        return ok

    def _ladder_note(self, msg: str) -> None:
        log.info(msg)
        self._ladder_log = (self._ladder_log + [msg])[-12:]
        with self._lock:
            self._bump(msg)

    def _ladder_quote(self, code: str) -> Tuple[float, float]:
        q = self.state.quotes.get(code, {})
        bid, ask = num(q.get("bid")), num(q.get("ask"))
        return bid, ((bid + ask) / 2 if bid > 0 and ask > 0 else num(q.get("mid")) or num(q.get("last")))

    def _ladder_place(self, code, qty, price, held, net, order_type="NORMAL"):
        return self.place_order(code=code, side="SELL", qty=qty, price_mode="CUSTOM" if price else "AGGRESSIVE_SELL", custom_price=price or None,
                                order_type_str=order_type, remark="DESK_FLATTEN", bypass_limit=True, verified_long=(held, net))

    def _ladder_modify(self, oid: str, code: str, qty: float, price: float):
        ret, data = self.trd_ctx.modify_order(modify_order_op=ModifyOrderOp.NORMAL, order_id=str(oid), qty=qty, price=price,
                                              trd_env=self._trd_env_enum, acc_id=self._acc_id())
        return ret == RET_OK, str(data)

    def _ladder_cancel(self, oid: str) -> bool:
        self._cancel_event(oid)
        res = self.cancel_order(oid, True)
        return bool(res.get("ok"))

    def _ladder_status(self, oid: str) -> Tuple[str, float]:
        st = self._order_live.get(oid)
        if st and st[0] in ("FILLED_ALL", "CANCELLED_ALL", "CANCELLED_PART", "DELETED", "FAILED"):
            return st
        if time.time() - self._order_polled.get(oid, 0) >= 0.6 and self.trd_ctx:  # 查询频控 10 次/30 秒: 兜底轮询放慢
            self._order_polled[oid] = time.time()
            try:
                ret, df = self.trd_ctx.order_list_query(order_id=str(oid), trd_env=self._trd_env_enum, acc_id=self._acc_id(), refresh_cache=True)
                if ret == RET_OK and len(df) > 0:
                    r = df.iloc[0]
                    self._order_live[oid] = st = (str(r["order_status"]), num(r.get("dealt_qty")))
            except Exception as exc:
                log.warning("追单状态查询失败: %s", exc)
        return st or ("SUBMITTED", 0.0)

    def _ladder_sell(self, code: str, qty: int, held: float, net: float, key) -> Dict[str, Any]:
        """护栏超价限价三段追单 (取代裸市价): 第1跳 bid-step1 → +hop2 改价 bid-step2 → +hop3 撤单并 MARKET 兜底。
        价格均不低于 floor = mid×(1-max_slip)；买盘跌破 floor (限价追不上) 则直接升级为市价"""
        g = self._guard()
        idx = exec_engine.is_index_code(code)
        rt = lambda p: round_option_price(code, p)
        bid, mid = self._ladder_quote(code)
        if bid <= 0 or mid <= 0:
            self._ladder_note(f"SL 无有效盘口 {code}，直接市价兜底")
            return self._ladder_market(code, qty, held, net, 0)
        p1, floor = exec_engine.ladder_price(1, bid, mid, g, idx, rt)
        res = self._ladder_place(code, qty, p1, held, net)
        if not res.get("ok"):
            self._ladder_note(f"SL 第1跳限价 @ {p1:.2f} 下单失败 ({res.get('error')}) -> 改市价")
            return self._ladder_market(code, qty, held, net, 0)
        oid = res["order_id"]
        self._pending_close[key] = oid
        self._ladder_note(f"SL 第1跳限价 @ {p1:.2f} (护栏下限 {floor:.2f}) 已发出")
        t0, hop, cur = time.time(), 1, p1
        while True:
            time.sleep(0.02)
            st, dealt = self._ladder_status(oid)
            el = (time.time() - t0) * 1000
            if st == "FILLED_ALL":
                self._ladder_note(f"SL 第{hop}跳限价 @ {cur:.2f} -> 已成交")
                return {"ok": True, "order_id": oid, "message": f"止损平仓完成: 第{hop}跳限价 @ {cur:.2f} 已成交 ({qty} 张)"}
            bid, mid = self._ladder_quote(code)
            crash = bid > 0 and bid < floor  # 极端穿仓: 限价已追不上
            if st in ("CANCELLED_ALL", "FAILED", "DELETED") or el >= g["hop3_ms"] or crash:
                break
            if hop == 1 and el >= g["hop2_ms"]:
                p2, _ = exec_engine.ladder_price(2, bid or p1, mid, g, idx, rt)
                ok, err = self._ladder_modify(oid, code, qty - dealt, p2)
                self._ladder_note(f"SL 第2跳改单 @ {p2:.2f}" + ("" if ok else f" 失败 ({err})"))
                hop, cur = 2, p2 if ok else cur
        self._ladder_note(f"SL 第3跳: {'触发极端穿仓底线' if crash else '限价未完全成交'}，撤单并市价兜底")
        if st not in ("CANCELLED_ALL", "DELETED", "FILLED_ALL"):
            self._ladder_cancel(oid)
            self._wait_cancels([oid], 0.35)
        st, dealt = self._ladder_status(oid)
        if st == "FILLED_ALL":
            return {"ok": True, "order_id": oid, "message": f"止损平仓完成: 限价已成交 ({qty} 张)"}
        return self._ladder_market(code, int(qty - dealt), held - dealt, net + dealt, dealt)

    def _ladder_market(self, code, qty, held, net, filled):
        if qty <= 0:
            return {"ok": True, "message": "止损平仓完成"}
        res = self._ladder_place(code, qty, 0.0, held, net, "MARKET")
        self._ladder_note(f"SL 第3跳市价兜底 {qty} 张 -> {'已提交' if res.get('ok') else '失败: ' + str(res.get('error'))}")
        if res.get("ok"):
            res = {**res, "message": f"止损平仓: 限价成交 {int(filled)} 张 + 市价兜底 {qty} 张"}
        return res

    # ---------- 开仓前护栏 / 离场冷静期 / 看门狗 / Webhook ----------
    def cooldown_left(self) -> int:
        return max(0, int(math.ceil(self._cooldown_until - time.time())))

    def cooldown_skip(self) -> Dict[str, Any]:
        self._cooldown_until = 0.0
        with self._lock:
            self._bump("已跳过离场冷静期")
        return {"ok": True, "message": "已跳过离场冷静期"}

    def _start_cooldown(self, loss: bool) -> None:
        g = self._guard()
        sec = g["cooldown_loss_sec"] if loss else g["cooldown_win_sec"]
        if sec > 0:
            self._cooldown_until = time.time() + sec
            self._cooldown_kind = "亏损" if loss else "盈利"

    def entry_guard(self, code: str, qty: int, price: float, otype: str, mode: str, bid: float, ask: float,
                    sl_price: float = 0.0) -> str:
        """开仓 (BUY) 前的硬护栏，返回拒绝原因，空串放行: 冷静期 / 宽点差追高 / 胖手指金额 / 以损定仓"""
        g = self._guard()
        left = self.cooldown_left()
        if left > 0:
            return f"⏳ 离场冷静期还剩 {left} 秒（{self._cooldown_kind}平仓后），暂不允许新开仓；确需开仓可在顶部点「跳过冷静期」"
        idx = exec_engine.is_index_code(code)
        if g["spread_on"] and bid > 0 and ask > 0:
            mid = (bid + ask) / 2
            sp = (ask - bid) / mid * 100
            thr = g["spread_lotto_pct"] if self.lotto_active() else g["spread_idx_pct"] if idx else g["spread_etf_pct"]
            chasing = otype == "MARKET" or mode in ("ASK", "AGGRESSIVE_BUY") or price >= ask
            if sp > thr and chasing:
                return f"当前点差过大（{sp:.1f}% > {thr:g}%），已拦截市价 / Ask 追单，请改用 Mid 限价"
        if g["fat_on"]:
            notional = qty * price * 100
            caps = [g["max_notional_usd"]] if g["max_notional_usd"] > 0 else []
            assets = num((self.state.account_info or {}).get("total_assets"))
            if g["max_notional_pct"] > 0 and assets > 0:
                caps.append(assets * g["max_notional_pct"] / 100)
            if caps and notional > min(caps) + 1e-6:
                return f"单笔投入 ${notional:,.0f} 超过上限 ${min(caps):,.0f}（胖手指保护），请核对张数"
        if g["risk_per_trade_on"] and g["risk_block"] and sl_price > 0 and price > sl_price:
            risk = (price - sl_price) * 100 * qty
            if risk > g["max_risk_usd"] + 1e-6:
                mx = int(g["max_risk_usd"] // ((price - sl_price) * 100))
                return f"单笔风险 ${risk:,.0f} 超过上限 ${g['max_risk_usd']:,.0f}（以损定仓），安全最大 {mx} 张"
        return ""

    @staticmethod
    def in_rth(now: Optional[datetime] = None) -> bool:
        n = now or now_et()
        return n.weekday() < 5 and (9, 30) <= (n.hour, n.minute) < (16, 0)

    def watchdog_tick(self, now: Optional[float] = None) -> Dict[str, Any]:
        """真实多头持仓 + 常规交易时段: 报价 / OpenD 超过 3 秒无更新 → 告警 (本地止损此时无法工作)"""
        now = time.time() if now is None else now
        g = self._guard()
        with self._lock:
            held = [p["code"] for p in self.state.positions if p["qty"] > 0 and p.get("side") == "LONG"]
            active = g["watchdog_on"] and self.state.trd_env == "REAL" and bool(held) and self.in_rth()
            if not held:
                self._wd["held_since"] = 0.0
            elif not self._wd["held_since"]:
                self._wd["held_since"] = now
            last = max([num(self.state.quotes.get(c, {}).get("_ts")) for c in held] + [self._wd["held_since"]]) if held else 0.0
            stale = active and (not self.state.connected or now - last > 3.0)
            was = self._wd["alert"]
            self._wd.update(alert=bool(stale), msg=("⚠ 行情/服务连接中断已超 3 秒，当前持仓的本地止损暂停工作，请立即检查或打开手机 App 接管！" if stale else ""),
                            since=(self._wd["since"] or now) if stale else 0.0)
            if stale != was:
                self._bump("行情看门狗告警" if stale else "行情已恢复")
        if stale and not was:
            log.error("看门狗: 持仓行情中断 >3s")
            self.notify_webhook(self._wd["msg"])
        return dict(self._wd)

    def notify_webhook(self, msg: str) -> bool:
        """可选强提醒: 未配置 URL 时绝不发起任何外部请求；60 秒冷却防轰炸；异步发送"""
        url = self._guard()["webhook_url"]
        now = time.time()
        if not url or now - self._wh_last < 60:
            return False
        self._wh_last = now

        def send():
            try:
                import urllib.request
                u = url.replace("{msg}", urllib.parse.quote(msg)) if "{msg}" in url else url + ("&" if "?" in url else "?") + "msg=" + urllib.parse.quote(msg)
                urllib.request.urlopen(u, timeout=5).read(64)
            except Exception as exc:
                log.warning("Webhook 推送失败: %s", exc)
        threading.Thread(target=send, daemon=True).start()
        return True

    def guard_view(self) -> Dict[str, Any]:
        return {"settings": self._guard(), "cooldown_left": self.cooldown_left(), "cooldown_kind": self._cooldown_kind,
                "watchdog": {k: self._wd[k] for k in ("alert", "msg", "since")}, "ladder_log": self._ladder_log[-6:]}

    def guard_set(self, patch: Any) -> Dict[str, Any]:
        with self._risk_lock:
            risk = self._risk_load()
            risk["guard"] = exec_engine.clean_guard(patch, risk["guard"])
            self._risk_dirty = True
            self._risk_save()
        with self._lock:
            self._bump("护栏设置已更新")
        return {"ok": True, "guard": self.guard_view()}

    def _no_widen_block(self, current: float, new: float) -> str:
        if self._guard()["no_widen"] and current > 0 and new < current - 1e-9:
            return "🛡 纪律锁已开启：禁止向下拉宽止损，严防扛单"
        return ""

    def _risk_update(self, env: str, assets: float, deals: List[Dict[str, Any]]) -> None:
        """每次账户同步后调用: 记录基准净值、结算完整交易、评估熔断、必要时落盘"""
        with self._risk_lock:
            today, day = self._risk_day(env)
            if day["start_of_day_equity"] <= 0 and assets > 0:
                day["start_of_day_equity"] = round(assets, 2)
                self._risk_dirty = True
            self._risk_apply_deals(env, day, today, deals)
            self._risk_evaluate(env)
            self._risk_save()

    def check_risk_lockout(self, env: str, side: str) -> Optional[str]:
        """新开仓 / 加仓 (BUY) 的统一后端拦截；返回拒绝原因，None 表示放行。SELL 平仓永不拦截"""
        if str(side).upper() != "BUY":
            return None
        with self._risk_lock:
            day = self._risk_evaluate(env)
            self._risk_save()
            return day["lock_msg"] or "⛔ 风控熔断中，今日禁止新开仓" if day["locked"] else None

    def risk_view(self) -> Dict[str, Any]:
        env = self.state.trd_env
        with self._risk_lock:
            today, day = self._risk_day(env)
            s = self._risk["settings"][env]
            assets = num((self.state.account_info or {}).get("total_assets"))
            base = float(day["start_of_day_equity"])
            pp = self._risk_pnl(env, day, assets)
            pnl = pp["net"]  # 进度条 / 展示一律用扣费后的净收益
            rpnl = pp["risk_pnl"]  # 熔断用 (实盘取更保守者)
            pct = pnl / base * 100 if base > 0 else 0.0
            ents = list(day["order_fees"].values())
            ver = sum(1 for e in ents if e["fee_source"] == "BROKER_VERIFIED")
            pend_n = sum(1 for e in ents if e["fee_source"] == "PENDING_VERIFY")
            parts = {k: round(sum(float((e.get("parts") or {}).get(k, 0.0)) for e in ents), 2) for k in ("commission", "platform", "contract", "settlement", "exchange", "regulatory", "other")}
            diffs = [e["fee_diff"] for e in ents if e["fee_diff"] is not None]
            warns = day["fee_warnings"][-5:]
            region = self._fee_cfg()[0]
            lims = ([s["max_loss_usd"]] if s["max_loss_usd_on"] else []) + ([s["max_loss_pct"] * base / 100] if s["max_loss_pct_on"] and base > 0 else [])
            lim = min(lims) if lims else 0.0
            trades = day["completed_trades"]
            tgt_usd = s["daily_profit_target_usd"]
            tgt_pct_usd = s["daily_profit_target_pct"] * base / 100 if base > 0 else 0.0
            tgts = [t for t in (tgt_usd, tgt_pct_usd) if t > 0]
            tgt = {"usd": tgt_usd, "pct": tgt_pct_usd, "both": min(tgts) if tgts else 0.0}[s["target_display"]] if tgts else 0.0
            return {
                "env": env, "date": today, "settings": s, "streak_on": env == "REAL" or s["loss_streak_on"],
                "start_equity": base, "calibrated": day["equity_calibrated"], "total_assets": assets,
                "daily_pnl": round(pnl, 2), "daily_pnl_pct": round(pct, 2),
                "locked": day["locked"], "reasons": day["lock_reasons"], "lock_msg": day["lock_msg"],
                "locked_at": day["locked_at"], "locked_ts": day["locked_ts"], "manual_overrides": day["manual_overrides"][-5:],
                "consecutive_losses": day["consecutive_losses"], "max_streak": s["max_consecutive_losses"],
                "wins": sum(1 for t in trades if not t["loss"]), "losses": sum(1 for t in trades if t["loss"]),
                "trades": trades[-30:],
                "loss_limit_usd": round(lim, 2), "loss_left_usd": round(max(0.0, lim + rpnl), 2) if lim > 0 else 0.0,
                "loss_left_pct": round(max(0.0, lim + rpnl) / base * 100, 2) if lim > 0 and base > 0 else 0.0,
                "loss_used": round(max(0.0, -rpnl) / lim, 4) if lim > 0 else 0.0,
                "region": region, "gross_pnl": round(pp["gross"], 2), "total_fees": round(pp["fees"], 2), "net_pnl": round(pnl, 2),
                "realized_gross": round(pp["realized"], 2), "floating_gross": round(pp["floating"], 2),
                "equity_delta": None if pp["equity_delta"] is None else round(pp["equity_delta"], 2),
                "fee_parts": parts, "fee_orders": len(ents), "fee_verified": ver, "fee_pending": pend_n,
                "fee_source": "API" if env == "REAL" else "ESTIMATE", "fee_diff_total": round(sum(diffs), 2),
                "fee_warnings": warns,
                "fee_raw": [{"code": e["code"], "side": e["side"], "qty": e["qty"], "actual": e["actual_fee"], "est": e["estimated_fee"],
                             "details": e["fee_details"]} for e in ents if e["fee_source"] == "BROKER_VERIFIED" and e["fee_details"]][-4:],
                "fee_pending_orders": [{"code": e["code"], "side": e["side"], "qty": e["qty"]} for e in ents if e["fee_source"] == "PENDING_VERIFY"][-6:],
                "fee_by_code": self._fee_by_code(day),
                "stress_net": round(pnl - self._stress_extra(day), 2),
                "deal_fees": {oid: {"code": e["code"], "side": e["side"], "qty": e["qty"], "fee": round(self._fee_of(e), 2),
                                    "verified": e["fee_source"] == "BROKER_VERIFIED", "source": e["fee_source"]} for oid, e in day["order_fees"].items()},
                "date_fee_region": region,
                "fee_status": "est" if env != "REAL" else "pending" if pend_n else "warn" if warns else "est" if ver < len(ents) else "verified",
                "target_usd": round(tgt, 2), "target_pct_usd": round(tgt_pct_usd, 2),
                "target_progress": round(max(0.0, pnl) / tgt, 4) if tgt > 0 else 0.0,
            }

    def risk_set_settings(self, env: str, patch: Dict[str, Any]) -> Dict[str, Any]:
        env = str(env).upper()
        if env not in ENVS:
            return {"ok": False, "error": "环境无效"}
        with self._risk_lock:
            risk = self._risk_load()
            risk["settings"][env] = clean_risk_settings(patch, risk["settings"][env])
            self._risk_dirty = True
            self._risk_save()
        with self._lock:
            self._bump("风控设置已更新")
        return {"ok": True, "risk": self.risk_view()}

    def risk_calibrate(self, value: Any) -> Dict[str, Any]:
        v = num(value)
        if not 0 < v < 1e9:
            return {"ok": False, "error": "初始净值无效"}
        with self._risk_lock:
            _, day = self._risk_day(self.state.trd_env)
            day["start_of_day_equity"] = round(v, 2)
            day["equity_calibrated"] = True
            self._risk_dirty = True
            self._risk_save()
        with self._lock:
            self._bump("今日初始净值已校准")
        return {"ok": True, "risk": self.risk_view()}

    def risk_unlock(self, confirm: str = "", reeval: bool = False) -> Dict[str, Any]:
        """reeval: 按当前（可能已调整的）阈值重新评估，不再触发才解除；否则必须手动输入 UNLOCK"""
        env = self.state.trd_env
        with self._risk_lock:
            _, day = self._risk_day(env)
            if not day["locked"]:
                return {"ok": True, "message": "当前没有锁定", "risk": self.risk_view()}
            assets = num((self.state.account_info or {}).get("total_assets"))
            if reeval:
                reasons, msg = self._risk_reasons(env, day, assets, use_ref=False)
                if reasons:
                    return {"ok": False, "error": "按当前阈值仍然超限，未解除。" + msg}
                kind = "REEVAL"
            elif str(confirm) == "UNLOCK":
                kind = "MANUAL"
            else:
                return {"ok": False, "error": "请输入 UNLOCK 确认解除"}
            base = float(day["start_of_day_equity"])
            day["manual_overrides"].append({"at": now_et().strftime("%Y-%m-%d %H:%M:%S"), "kind": kind, "reasons": day["lock_reasons"],
                                            "pnl": round(self._risk_pnl(env, day, assets)["risk_pnl"], 2),
                                            "streak": day["consecutive_losses"]})
            day["unlock_ref"] = None if kind == "REEVAL" else {"streak": day["consecutive_losses"], "pnl": self._risk_pnl(env, day, assets)["risk_pnl"]}
            day.update(locked=False, lock_reasons=[], lock_msg="", locked_at="", locked_ts=0)
            self._risk_dirty = True
            self._risk_save()
        log.warning("风控锁定已解除 (%s, %s)", env, kind)
        with self._lock:
            self._bump("风控锁定已解除")
        return {"ok": True, "message": "已解除今日锁定" + ("（手动，已记录日志）" if kind == "MANUAL" else ""), "risk": self.risk_view()}

    # ---------- 尾盘 Lotto ----------
    def lotto_active(self) -> bool:
        risk = self._risk_load()
        now = now_et()
        rt, st = risk["lotto_rt"], risk["lotto"]
        if rt["manual"] is not None and rt["manual_day"] == now.strftime("%Y-%m-%d"):
            return rt["manual"]
        if not st["auto"] or now.weekday() >= 5:
            return False
        return LOTTO_START <= (now.hour, now.minute) < LOTTO_END

    def lotto_view(self) -> Dict[str, Any]:
        risk = self._risk_load()
        now = now_et()
        manual = risk["lotto_rt"]["manual"] if risk["lotto_rt"]["manual_day"] == now.strftime("%Y-%m-%d") else None
        active = self.lotto_active()
        return {"active": active, "manual": manual, "today": now.strftime("%Y-%m-%d"), "settings": risk["lotto"], "et": now.strftime("%H:%M:%S"),
                "loaded": self._lotto_loaded and active, "pending": active and not self._lotto_loaded,
                "pair": self._lotto_pair if active else None, "rules": LOTTO_RULES,
                "clock": self._lotto_clock(now)}

    @staticmethod
    def _lotto_clock(now: datetime) -> Dict[str, Any]:
        """收盘倒计时校准: 服务器 ET 时间 (毫秒) 与当日 16:00:00 ET (毫秒) 同源，前端取偏移量，不依赖本机时钟/时区"""
        close = now.replace(hour=16, minute=0, second=0, microsecond=0)
        return {"now_ms": int(now.timestamp() * 1000), "close_ms": int(close.timestamp() * 1000), "et": now.strftime("%H:%M:%S"),
                "date": now.strftime("%Y-%m-%d"), "weekday": now.weekday(), "tz": "America/New_York"}

    def lotto_set(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        with self._risk_lock:
            risk = self._risk_load()
            if "manual" in patch:
                m = patch["manual"]
                risk["lotto_rt"]["manual"] = m if isinstance(m, bool) else None
                risk["lotto_rt"]["manual_day"] = now_et().strftime("%Y-%m-%d")
            if "settings" in patch:
                new = clean_lotto_settings(patch.get("settings"), risk["lotto"])
                if any(new[k] != risk["lotto"][k] for k in ("underlying", "mode", "spy_lo", "spy_hi", "spx_lo", "spx_hi", "qqq_lo", "qqq_hi", "iwm_lo", "iwm_hi", "delta_lo", "delta_hi")):
                    self._lotto_loaded = False  # 筛选条件变了，空仓时重新选约
                    self._lotto_try_at = 0.0
                risk["lotto"] = new
                if self.lotto_active():
                    self._lotto_apply_exit_opts(True)
            self._risk_dirty = True
            self._risk_save()
        self.lotto_tick()
        with self._lock:
            self._bump("尾盘模式设置已更新")
        return {"ok": True, "lotto": self.lotto_view()}

    def _lotto_apply_exit_opts(self, active: bool) -> None:
        """进入尾盘: 自动开启 TP1 后保本 + Runner 追踪止损；退出时恢复进入前的设置"""
        with self._risk_lock:
            risk = self._risk_load()
            rt, st = risk["lotto_rt"], risk["lotto"]
            if active:
                if rt["exit_before"] is None:
                    rt["exit_before"] = dict(self.exit_opts)
                self.exit_opts = clean_exit_opts({"be": st["be"], "trail": st["trail"], "trail_pct": st["trail_pct"]})
            elif rt["exit_before"] is not None:
                self.exit_opts = clean_exit_opts(rt["exit_before"])
                rt["exit_before"] = None
            else:
                return
            self._risk_dirty = True
            self._risk_save()
        self._protect_dirty = True

    def _lotto_next_expiry(self, root: str) -> str:
        ret, df = self.quote_ctx.get_option_expiration_date(code=root)
        if ret != RET_OK:
            raise RuntimeError(f"获取到期日失败: {df}")
        today = now_et().strftime("%Y-%m-%d")
        nxt = [e for e in sorted(str(x)[:10] for x in df["strike_time"].tolist()) if e > today]  # 绝不选当天 (0DTE)
        if not nxt:
            raise RuntimeError("没有晚于今天的有效到期日")
        return nxt[0]

    def _lotto_expiry(self, und: str, root: str) -> Tuple[str, str, bool]:
        """(到期日, DTE 标签, 是否预览)。SPX/SPXW: 16:00 ET 前严格当日 0DTE，已收盘/周末顺延下一有效交易日并标注预览；
        SPY/QQQ/IWM: 严格下一个有效到期日 1DTE，绝不选当天"""
        ret, df = self.quote_ctx.get_option_expiration_date(code=root)
        if ret != RET_OK and root in ("US..SPX",):
            ret, df = self.quote_ctx.get_option_expiration_date(code=INDEX_SPOT_PROXY["US.SPX"][0])
        if ret != RET_OK:
            raise RuntimeError(f"获取到期日失败: {df}")
        exps = sorted({str(x)[:10] for x in df["strike_time"].tolist()})
        now = now_et()
        today = now.strftime("%Y-%m-%d")
        nxt = [e for e in exps if e > today]
        if und == "SPX":
            if now.weekday() < 5 and now.hour < 16 and today in exps:
                return today, "0DTE", False
            if not nxt:
                raise RuntimeError("没有可用的 0DTE / 下一交易日到期合约")
            return nxt[0], "0DTE", True
        if not nxt:
            raise RuntimeError("没有晚于今天的有效到期日")
        return nxt[0], "1DTE", False

    def _lotto_meta_doc(self, st: Dict[str, Any], expiry: str, dte: str, preview: bool) -> Dict[str, Any]:
        und = st["underlying"]
        d = st["mode"] == "DELTA"
        lo, hi = (st["delta_lo"], st["delta_hi"]) if d else (st[und.lower() + "_lo"], st[und.lower() + "_hi"])
        return {"und": und, "dte": dte, "preview": preview, "expiry": expiry, "mode": st["mode"], "lo": lo, "hi": hi,
                "strict_hi": und == "SPX" and not d}

    def lotto_pick(self, st: Dict[str, Any]) -> Tuple[str, str, str, bool]:
        """尾盘选约。SPXW 当日 0DTE (0.20 <= 价格 < 1.20) / ETF 1DTE 超低价 OTM；W1=Call, W2=Put。
        盘中要求 bid>0 (过滤僵尸单)，盘后无盘口用最新价/昨收；区间内取点差窄、流动性好、贴近中高位者"""
        und = st["underlying"]
        u_code = normalize_underlying_code(und)
        root = option_root_code(u_code)
        expiry, dte, preview = self._lotto_expiry(und, root)
        ret, chain = self.quote_ctx.get_option_chain(code=root, start=expiry, end=expiry)
        if ret != RET_OK or len(chain) == 0:
            raise RuntimeError(f"获取 {expiry} 期权链失败")
        spot = self._underlying_spot(u_code)[0]
        rows = [(float(r["strike_price"]), str(r["option_type"]).upper(), str(r["code"])) for _, r in chain.iterrows()]
        if und == "SPX" and any("SPXW" in c for _, _, c in rows):
            rows = [x for x in rows if "SPXW" in x[2]]  # 优先周度 SPXW
        if spot <= 0:
            ks = sorted({k for k, _, _ in rows})
            spot = ks[len(ks) // 2]
        cand: List[str] = []
        for kind in ("CALL", "PUT"):
            otm = sorted((abs(k - spot), c) for k, t, c in rows if t == kind and (k > spot if kind == "CALL" else k < spot))
            cand += [c for _, c in otm[:PICK_STRIKE_RANGE * 2 + 10]]  # 远虚值: 至少 ±60 档，不因截断找不到便宜彩票
        snaps: Dict[str, Dict[str, Any]] = {}
        snap_rows, err = self._snapshot_batched(cand)
        if err:
            raise RuntimeError(err)
        snaps.update({str(r["code"]): self._parse_snapshot_row(r) for r in snap_rows})
        delta_mode = st["mode"] == "DELTA"
        meta = self._lotto_meta_doc(st, expiry, dte, preview)
        lo, hi, strict = meta["lo"], meta["hi"], meta["strict_hi"]
        mid_t = (lo + hi) / 2
        now = now_et()
        intraday = now.weekday() < 5 and (9, 30) <= (now.hour, now.minute) < (16, 0) and not preview
        picks, inside = [], True
        val = (lambda x: abs(x["delta"])) if delta_mode else (lambda x: x["ref"])
        hit = (lambda v: lo <= v < hi) if strict else (lambda v: lo <= v <= hi)

        def spread(x):
            return (x["ask"] - x["bid"]) / x["mid"] if x["bid"] > 0 and x["ask"] > 0 and x["mid"] > 0 else 1.0

        for kind in ("CALL", "PUT"):
            items = [snaps[c] for _, t, c in sorted(rows) if t == kind and c in snaps and val(snaps[c]) > 0]
            live = [x for x in items if x["bid"] > 0] if intraday else items
            ok = [x for x in live if hit(val(x))]
            if ok:
                def score(x):
                    bonus = 1.5 if (und == "SPX" and not delta_mode and 0.5 <= val(x) <= 1.15) else 1.0
                    return (x["vol"] + 0.5 * x["oi"] + 1) * bonus / (1 + 8 * spread(x))
                picks.append(max(ok, key=score)["code"])
            else:
                inside = False
                pool = live or items
                tgt = (hi - 0.05) if strict else mid_t
                picks.append(min((abs(val(x) - tgt), x["code"]) for x in pool)[1] if pool else "")
        if not any(picks):
            raise RuntimeError(f"{expiry} 没有可用的远虚值合约")
        meta["inside"] = inside
        self._lotto_last_meta = meta
        return picks[0], picks[1], expiry, inside

    def _lotto_pair_doc(self, call: str, put: str, expiry: str, inside: bool) -> Dict[str, Any]:
        return {"codes": [call, put], "expiry": expiry, "inside": inside, **(getattr(self, "_lotto_last_meta", None) or {})}

    def lotto_load(self, force: bool = False) -> Dict[str, Any]:
        """把 W1 / W2 换成 Next Expiry 远虚值 Call / Put。任一窗格有持仓或挂单时只有用户手动点击 (force) 才切换"""
        if not self.quote_ctx:
            return {"ok": False, "error": "OpenD 未连接"}
        st = self._risk_load()["lotto"]
        with self._pair_lock:
            with self._lock:
                codes = [c for c in self.state.pane_codes[:2] if c]
                busy = any(x["code"] in codes and x.get("qty", 1) for x in [*self.state.positions, *self.state.orders])
                busy = busy or any(b["code"] in codes for b in self._pending_entry_brackets.values())
            if busy and not force:
                return {"ok": True, "changed": False, "busy": True, "message": "W1 / W2 有持仓或挂单，未自动切换"}
            try:
                call, put, expiry, inside = self.lotto_pick(st)
            except Exception as exc:
                log.warning("尾盘合约选取失败: %s", exc)
                return {"ok": False, "error": f"尾盘合约选取失败: {exc}"}
            with self._lock:
                self.state.view_count = max(2, self.state.view_count)
                for i, c in enumerate((call, put)):
                    if c:
                        self.state.pane_codes[i] = c
                self._user_picked = False
                self._auto_pair = {"lotto": True, "mode": "LOTTO", "lo": 0, "hi": 0, "at": time.time(), "expiry": expiry, "codes": [call, put]}
                self._lotto_loaded = True
                self._lotto_pair = self._lotto_pair_doc(call, put, expiry, inside)
                self._bump(f"已载入尾盘 Lotto 合约 ({expiry})")
        self._reconcile_subscriptions()
        return {"ok": True, "changed": True, "codes": [call, put], "expiry": expiry, "inside": inside,
                "message": f"已载入尾盘合约 {expiry}: W1 {call.replace('US.', '')} · W2 {put.replace('US.', '')}"
                           + ("" if inside else " (区间内无合约，取最接近)")}

    def lotto_tick(self) -> None:
        """维护线程每 5 秒调用: 进入 / 退出尾盘时切换 Exits 预设，进入时空仓自动换合约，有仓位则只提示"""
        try:
            active = self.lotto_active()
        except Exception as exc:
            log.warning("尾盘状态判断异常: %s", exc)
            return
        if active != self._lotto_was:
            self._lotto_was = active
            self._lotto_apply_exit_opts(active)
            if not active:
                self._lotto_loaded = False
                self._lotto_pair = None
            with self._lock:
                self._bump("⚡ 已进入尾盘 Lotto 模式" if active else "已退出尾盘 Lotto 模式")
        if active and not self._lotto_loaded and self.quote_ctx and self.state.connected:
            if time.time() - self._lotto_try_at > 30:
                self._lotto_try_at = time.time()
                res = self.lotto_load(force=False)
                if res.get("ok") and res.get("busy"):
                    with self._lock:
                        self._bump()

    def _on_quote_push(self, df) -> None:
        with self._lock:
            for _, row in df.iterrows():
                code = str(row["code"])
                if "QUOTE" not in self._subs.get(code, {}):
                    continue
                last_p = float(row.get("last_price", 0.0) or 0.0)
                prev_close = float(row.get("prev_close_price", 0.0) or 0.0)
                ob = self.state.order_books.get(code, {})
                bid = float(ob.get("bid", 0.0))
                ask = float(ob.get("ask", 0.0))
                mid = round((bid + ask) / 2, 3) if (bid > 0 and ask > 0) else last_p
                q = self.state.quotes.get(code, {})
                q.update({
                    "code": code,
                    "last": last_p,
                    "bid": bid,
                    "ask": ask,
                    "mid": mid,
                    "prev_close": prev_close,
                    "chg_pct": round((last_p - prev_close) / prev_close * 100, 2) if (last_p > 0 and prev_close > 0) else 0.0,
                    "volume": int(row.get("volume", 0) or 0),
                    "update_time": str(row.get("data_time", row.get("update_time", ""))),
                    "_ts": time.time(),
                })
                self.state.quotes[code] = q
            self._bump()
        for code in {str(c) for c in df["code"].tolist()}:
            self._maybe_fire_stop(code)

    def _on_book_push(self, data: Dict[str, Any]) -> None:
        code = str(data.get("code", ""))
        with self._lock:
            if "ORDER_BOOK" not in self._subs.get(code, {}):
                return
            bids = data.get("Bid", [])
            asks = data.get("Ask", [])
            bid_p, bid_v = (float(bids[0][0]), int(bids[0][1])) if bids else (0.0, 0)
            ask_p, ask_v = (float(asks[0][0]), int(asks[0][1])) if asks else (0.0, 0)
            q_prev = self.state.quotes.get(code, {})
            mid_p = round((bid_p + ask_p) / 2, 3) if (bid_p > 0 and ask_p > 0) else float(q_prev.get("last", 0.0))
            self.state.order_books[code] = {
                "bid": bid_p,
                "bid_vol": bid_v,
                "ask": ask_p,
                "ask_vol": ask_v,
            }
            q_prev.update({"code": code, "bid": bid_p, "ask": ask_p, "mid": mid_p, "_ts": time.time()})
            self.state.quotes[code] = q_prev
            self._bump()
        self._maybe_fire_stop(code)

    @staticmethod
    def _merge_bar(series: List[Dict[str, Any]], bar: Dict[str, Any]) -> None:
        if series and series[-1]["time"] == bar["time"]:
            series[-1] = bar
        elif not series or bar["time"] > series[-1]["time"]:
            series.append(bar)
            if len(series) > MAX_BARS:
                series.pop(0)

    def _on_kline_push(self, df) -> None:
        with self._lock:
            changed = False
            for _, row in df.iterrows():
                code = str(row["code"])
                k_type = str(row.get("k_type", "")).replace("KLType.", "")
                bar = self._row_to_bar(row)
                if not bar or not k_type:
                    continue
                for key in list(self.state.bars.keys()):
                    k_code, kt = key.split("|", 1)
                    if k_code != code:
                        continue
                    src_kt, rule = self.source_of(code, kt)
                    if KTYPE_DEFS[src_kt][1] != k_type:
                        continue
                    if rule is None:
                        self._merge_bar(self.state.bars[key], dict(bar))
                    else:
                        raw = self._raw_bars.setdefault(key, [])
                        self._merge_bar(raw, dict(bar))
                        agg = aggregate_bars(raw, rule)
                        series = self.state.bars[key]
                        # 仅替换末尾受影响的聚合 K 线，保持 SSE 增量推送
                        if series and agg and agg[-1]["time"] >= series[-1]["time"]:
                            self._merge_bar(series, agg[-1])
                            if len(agg) >= 2 and len(series) >= 2 and series[-2]["time"] == agg[-2]["time"]:
                                series[-2] = agg[-2]
                        else:
                            self.state.bars[key] = agg
                    changed = True
            if changed:
                self._bump()

    def _on_ticker_push(self, df) -> None:
        with self._lock:
            for code in set(str(c) for c in df["code"].tolist()):
                series = self.state.bars.get(self.bar_key(code, "30s"))
                if series is None:
                    continue
                self._aggregate_ticks(series, df[df["code"] == code])
            self._bump()

    def _request_fast_sync(self, delays=(0.8, 2.5, 5.0)) -> None:
        """下单/成交后快速刷新持仓与订单 (节流: 每 1.5s 最多一次，避免触发交易查询频控)"""
        def run():
            start = time.time()
            for d in delays:
                time.sleep(max(0.0, start + d - time.time()))
                if time.time() - getattr(self, "_last_fast_sync", 0) < 1.5:
                    continue
                self._last_fast_sync = time.time()
                try:
                    self.sync_account_state()
                except Exception as exc:
                    log.warning("快速同步异常: %s", exc)
        threading.Thread(target=run, daemon=True).start()

    def _on_order_push(self, df) -> None:
        if any(str(st) in ("FILLED_ALL", "FILLED_PART") for st in df["order_status"].tolist()):
            self._request_fast_sync((0.2, 1.5))
        oco_to_cancel: List[str] = []
        tp_codes: Set[str] = set()
        triggered_brackets: List[Dict[str, Any]] = []

        with self._lock:
            order_map = {o["order_id"]: o for o in self.state.orders}
            if self.state.trd_env != "REAL":
                new_deals = [d for d in (self._deal_from_order_row(r) for _, r in df.iterrows()) if d]
                if new_deals:
                    book = {d["id"]: d for d in self.state.deals}
                    for d in new_deals:
                        book[d["id"]] = d
                    self.state.deals = sorted(book.values(), key=lambda d: d["time"])[-400:]
            all_map = {o["order_id"]: o for o in self.state.orders_all}
            for _, row in df.iterrows():
                od = self._order_from_row(row)
                triggered_brackets.extend(self._settle_entry_brackets([od]))
                if od["order_id"] in all_map:
                    od["create_time"] = all_map[od["order_id"]]["create_time"] or od["create_time"]
                all_map[od["order_id"]] = od
            self.state.orders_all = sorted(all_map.values(), key=lambda o: o["create_time"], reverse=True)
            for _, row in df.iterrows():
                oid = str(row["order_id"])
                code = str(row["code"])
                status = str(row["order_status"])
                self._order_live[oid] = (status, num(row.get("dealt_qty")))
                if status in ("CANCELLED_ALL", "DELETED") and oid in self._cancel_events:
                    self._cancel_events[oid].set()  # 撤单回执: 唤醒等待中的平仓流程
                if status in ("FAILED", "SUBMIT_FAILED") and "DESK_SL" in str(row.get("remark", "")):
                    self.state.alert = f"⚠ 止损单 {oid} 被拒: {row.get('last_err_msg', '')} —— 止损未生效，请手动止损"
                    self.state.alert_seq += 1
                if status in self.ACTIVE_ORDER_STATUSES:
                    order_map[oid] = {
                        "order_id": oid,
                        "code": code,
                        "trd_side": str(row["trd_side"]),
                        "order_type": str(row["order_type"]),
                        "order_status": status,
                        "qty": float(row["qty"]),
                        "dealt_qty": float(row.get("dealt_qty", 0.0)),
                        "price": float(row.get("price", 0.0)),
                        "aux_price": float(row.get("aux_price", 0.0)) if str(row.get("aux_price", "")) not in ("", "N/A", "nan") else 0.0,
                        "remark": str(row.get("remark", "")),
                    }
                else:
                    order_map.pop(oid, None)
                    if status == "FILLED_ALL":
                        pair = self._oco_pairs.get(code, {})
                        others = [o for o in order_map.values() if o["code"] == code and is_tp_order(o)]
                        if pair.get("sl") == oid:  # 券商止损单成交 → 撤掉该合约全部止盈
                            self._oco_pairs.pop(code)
                            oco_to_cancel.extend(o["order_id"] for o in others)
                        elif pair.get("tp") == oid or is_tp_order(all_map[oid]):
                            self._oco_pairs.pop(code, None)
                            tp_codes.add(code)
                            if self._local_stop_by_id(pair.get("sl", "")) is None and pair.get("sl") and not others:
                                oco_to_cancel.append(pair["sl"])
                            self._shrink_stop(all_map[oid], others)

            self.state.orders = list(order_map.values())
            self._bump("订单状态已更新")

        for code in tp_codes:
            self._pair_oco_from_orders(code)
            self._advance_stop(code)
        for i, cancel_oid in enumerate(oco_to_cancel):
            if i:
                time.sleep(0.1)
            log.info("OCO 触发: 一侧已成交，自动撤销另一侧挂单 %s", cancel_oid)
            self.cancel_order(cancel_oid, bypass_rate_limit=True)

        self._start_entry_brackets(triggered_brackets)

    def _new_stop(self, code: str, qty: int, trigger: float, broker: str = "", tp1_oid: str = "") -> Dict[str, Any]:
        """登记一个合约的止损 (每个合约只有一条，保护当前全部多头)。需持有 _lock"""
        held = next((int(p["qty"]) for p in self.state.positions if p["code"] == code and p["side"] == "LONG"), 0)
        if not tp1_oid:
            tp1_oid = next((o["order_id"] for o in self.state.orders if o["code"] == code and o.get("remark") == "DESK_TP1"), "")
        stop = self._local_stops[code] = {
            **STOP_FIELDS, "id": f"LSL-{code}", "code": code, "qty": int(qty) if broker else max(int(qty), held),
            "trigger": round_option_price(code, trigger), "visible": not broker, "broker_oid": broker,
            "created": time.time(), "tp1_oid": tp1_oid,
        }
        return stop

    def _shrink_stop(self, tp: Dict[str, Any], others: List[Dict[str, Any]]) -> None:
        """止盈成交后按剩余持仓缩减本地止损张数 (持仓查询可能滞后，先按成交量推算)。需持有 _lock"""
        stop = self._local_stops.get(tp["code"])
        if not stop:
            return
        if stop["tp1_oid"] == tp["order_id"]:
            stop["tp1_done"] = True
        if stop["broker_oid"]:
            return
        seen = stop.setdefault("seen", {})
        left = stop["qty"] - (int(tp["qty"]) - seen.get(tp["order_id"], 0))
        seen[tp["order_id"]] = int(tp["qty"])
        now = time.time()
        if left < 1 and not others:
            # 推算已无剩余: 暂停止损并从界面隐藏，由随后的持仓同步确认清除；若实际仍有持仓则自动恢复
            stop.update(hold_until=now + 5, hold_qty=stop["qty"])
            return
        stop.update(qty=max(1, left), shrunk=now)

    def _follow_position(self, held: Dict[str, int], orders: List[Dict[str, Any]]) -> None:
        """本地止损张数始终等于当前多头持仓。需持有 _lock"""
        by_id = {o["order_id"]: o for o in orders}
        now = time.time()
        for code, stop in self._local_stops.items():
            if code not in held:
                continue
            tp1 = by_id.get(stop["tp1_oid"])
            if tp1 and tp1["order_status"] == "FILLED_ALL":
                stop["tp1_done"] = True
            if stop["broker_oid"]:
                continue
            seen = stop.setdefault("seen", {})
            for o in orders:
                if o["code"] == code and is_tp_order(o):
                    seen[o["order_id"]] = max(seen.get(o["order_id"], 0), int(o["dealt_qty"]))
            if stop.get("hold_until"):
                if now < stop["hold_until"] and held[code] >= stop["hold_qty"]:
                    continue
                stop.pop("hold_until")
            if held[code] < stop["qty"] or now - stop.get("shrunk", 0) > 10:
                stop["qty"] = held[code]

    def _stop_base(self, code: str) -> float:
        """移动止损的参考价: 买价与最新价的较低者，两者齐全才有效，避免单边报价或陈旧成交价误推止损"""
        q = self.state.quotes.get(code, {})
        bid, last = num(q.get("bid")), num(q.get("last"))
        return min(bid, last) if bid > 0 and last > 0 else 0.0

    def _be_price(self, stop: Dict[str, Any]) -> float:
        p = next((p for p in self.state.positions if p["code"] == stop["code"] and p["qty"] > 0), {})
        avg = num(p.get("avg_cost")) or stop.get("avg") or num(p.get("cost_price")) or stop.get("cost", 0.0)
        if avg <= 0:
            return 0.0
        code = stop["code"]
        start = round_option_price(code, avg)
        region, params = self._fee_cfg()
        qty = int(num(stop.get("qty")) or num(p.get("qty")))
        # 含往返费的保本价 (US 通常 = 成本或 +1 tick；CA / HK 自动上移覆盖最低佣金)
        return fee_engine.breakeven_price(code, qty, avg, lambda x: get_option_tick_size(code, x), region, params, start) if qty > 0 else start

    def _entry_price(self, stop: Dict[str, Any]) -> float:
        p = next((p for p in self.state.positions if p["code"] == stop["code"] and p["qty"] > 0), {})
        return num(p.get("avg_cost")) or stop.get("avg") or num(p.get("cost_price")) or stop.get("cost", 0.0) or 0.0

    def _advance_stop(self, code: str) -> None:
        """Runner 三阶段止损状态机。
        INITIAL → (TP1 成交) BE_PROTECTED: SL 缩为剩余张数；开启自动保本时只上移到 min(含费保本价, bid - 呼吸缓冲)，绝不贴着 TP1 / 现价；
        BE_PROTECTED → (价格突破追踪激活线) TRAILING: 按高水位 × 回撤% 阶梯上移 (至少高于当前 SL N 个 tick)，只升不降。"""
        alert = ""
        with self._lock:
            stop = self._local_stops.get(code)
            if not stop or not stop["tp1_done"] or stop["broker_oid"] or stop.get("hold_until") or self._blocked(code):
                return
            base = self._stop_base(code)
            if base <= 0:
                return
            g = self._guard()
            idx = exec_engine.is_index_code(code)
            rt = lambda p: round_option_price(code, p)
            tick = get_option_tick_size(code, base)
            msg = ""
            if stop.get("sl_stage", "INITIAL") == "INITIAL":
                stop.update(sl_stage="BE_PROTECTED", tp1_filled_at=time.time(), initial_trigger=stop["trigger"])
                msg = f"TP1 已成交，{code} 止损进入 BE_PROTECTED 阶段 (保护剩余 {stop['qty']} 张)"
            entry = self._entry_price(stop)
            if entry > 0:
                stop["entry_price"] = entry
            if self.exit_opts["be"] and not stop["be_done"]:
                be = self._be_price(stop)
                if 0 < be <= stop["trigger"]:
                    stop["be_done"] = True
                else:
                    new = exec_engine.plan_be(stop["trigger"], be, base, g, idx, rt)
                    if new:
                        stop["trigger"] = new
                        stop["be_done"] = new >= be - 1e-9
                        msg = f"TP1 已成交，{code} 止损移至 {new:.2f} (含费保本 {be:.2f}，已留呼吸缓冲，现价 {base:.2f})"
                    elif be > 0 and not stop.get("be_warned"):
                        stop["be_warned"] = True
                        alert = f"⚠ TP1 已成交，但 {code} 现价 {base:.2f} 距含费保本价 {be:.2f} 不足呼吸缓冲，止损暂留 {stop['trigger']:.2f}，价格回升后自动移动"
            if self.exit_opts["trail"]:
                tp1 = next((o for o in self.state.orders_all if o["order_id"] == stop["tp1_oid"]), None)
                tp1_px = num(tp1.get("dealt_avg_price")) or num(tp1.get("price")) if tp1 else 0.0
                act = exec_engine.trail_activation_price(stop.get("entry_price") or entry, tp1_px, g)
                if stop["sl_stage"] != "TRAILING" and act > 0 and base >= act:
                    stop.update(sl_stage="TRAILING", high_water_mark=base)
                    msg = f"{code} 价格 {base:.2f} 突破追踪激活线 {act:.2f}，Runner 进入 TRAILING"
                if stop["sl_stage"] == "TRAILING":
                    stop["high_water_mark"] = max(stop.get("high_water_mark", 0.0), base)
                    stop["peak"] = stop["high_water_mark"]
                    pct = stop["trail_pct"] or self.exit_opts["trail_pct"]
                    new = exec_engine.plan_trail(stop["trigger"], stop["high_water_mark"], pct, tick, g, rt, base)
                    if new:
                        stop["trigger"] = new
                        msg = f"追踪止损 {code} 上移至 {new:.2f} (高水位 {stop['high_water_mark']:.2f} 回撤 {pct:g}%)"
            if msg:
                log.info(msg)
                self._bump(msg)
        if alert:
            self._alert(alert)

    def _manual_stop(self, stop: Dict[str, Any], trigger: float) -> str:
        """用户手动设定止损价: 立即接管。追踪运行中若拖到比设定回撤更远的位置，则按新距离继续追踪。需持有 _lock"""
        stop["trigger"] = trigger
        if not stop["tp1_done"]:
            return ""
        stop["be_done"] = True
        stop["trail_pct"] = 0.0
        base = self._stop_base(stop["code"])
        stop["peak"] = base
        if self.exit_opts["trail"] and base > trigger:
            pct = round((base - trigger) / base * 100, 1)
            if pct > self.exit_opts["trail_pct"]:
                stop["trail_pct"] = min(95.0, pct)
                return f"，追踪回撤按此距离调整为 {stop['trail_pct']:g}%"
        return ""

    def move_stop_breakeven(self, code: str) -> Dict[str, Any]:
        """把该合约的止损移至持仓均价"""
        code = code.strip().upper()
        with self._lock:
            stop = self._local_stops.get(code)
            if not stop:
                return {"ok": False, "error": "该合约没有生效中的止损"}
            if self._blocked(code):
                return {"ok": False, "error": "平仓锁定中"}
            be = self._be_price(stop)
            if be <= 0:
                return {"ok": False, "error": "未取得持仓均价"}
            if stop["trigger"] >= be:
                return {"ok": False, "error": f"止损 {stop['trigger']:.2f} 已不低于保本价 {be:.2f}"}
            q = self.state.quotes.get(code, {})
            marks = [v for v in (num(q.get("last")), num(q.get("bid"))) if v > 0]
            if not marks or be >= min(marks):
                return {"ok": False, "error": f"现价未高于保本价 {be:.2f}，移动后会立即触发平仓，已拒绝"}
            broker = stop["broker_oid"]
            if not broker:
                self._manual_stop(stop, be)
                stop["trail_pct"] = 0.0  # 保本不改变追踪回撤幅度
                self._bump()
                return {"ok": True, "order_id": stop["id"], "new_price": be, "message": f"止损已移至保本价 {be:.2f}"}
        return self.modify_order_price(broker, be)

    def set_exit_opts(self, raw: Dict[str, Any]) -> Dict[str, Any]:
        pct = num(raw.get("trail_pct"), -1)
        if not isinstance(raw.get("be"), bool) or not isinstance(raw.get("trail"), bool) or not 1 <= pct <= 90:
            return {"ok": False, "error": "参数无效: 追踪回撤需在 1% ~ 90% 之间"}
        with self._lock:
            self.exit_opts = clean_exit_opts(raw)
            self._bump()
            codes = list(self._local_stops)
        for c in codes:
            self._advance_stop(c)
        o = self.exit_opts
        return {"ok": True, "exit_opts": o, "message": f"TP1 成交后自动保本: {'开' if o['be'] else '关'} · Runner 追踪止损: "
                                                      f"{str(o['trail_pct']) + '%' if o['trail'] else '关'}"}

    def _place_tps(self, code: str, legs: List[Tuple[float, int, str]]) -> Tuple[Dict[str, str], List[str]]:
        """逐笔挂出止盈限价卖单 → ({标记: 订单号}, 错误)。各笔张数之和不超过持仓，由禁止卖空校验兜底"""
        oids: Dict[str, str] = {}
        errors: List[str] = []
        for price, qty, remark in legs:
            res = self.place_order(code=code, side="SELL", qty=qty, price_mode="CUSTOM", custom_price=price,
                                   order_type_str="NORMAL", remark=remark)
            if res.get("ok"):
                oids[remark] = res["order_id"]
            else:
                errors.append(f"{remark.replace('DESK_', '')} {qty} 张 @ {price:.2f}: {res.get('error')}")
        return oids, errors

    @staticmethod
    def _tp_legs(qty: int, tp1: float, tp2: float, ratio: float, tp2_on: bool) -> List[Tuple[float, int, str]]:
        t1, t2 = split_tp_qty(qty, ratio, tp2_on)
        legs = [(tp1, t1, "DESK_TP1" if t2 else "DESK_TP"), (tp2, t2, "DESK_TP2")]
        return [x for x in legs if x[0] > 0 and x[1] > 0]

    def _place_stop_loss(self, code: str, qty: int, trigger: float, with_tp=False, tp1_oid: str = "") -> Dict[str, Any]:
        with self._lock:
            if self._blocked(code):
                return {"ok": False, "error": "平仓锁定中"}
            reserved = any(o["code"] == code and o["trd_side"] == "SELL" for o in self.state.orders)
        broker = ""
        gd = self._guard()
        if self.state.trd_env == "REAL" and not with_tp and not reserved and gd["native_stop"]:
            # 无 TP 冲突: 券商原生 STOP_LIMIT (断网断电仍有效)；限价 = 触发价 - step2，并受滑点护栏下限约束
            step = gd["step2_idx"] if exec_engine.is_index_code(code) else gd["step2_etf"]
            lim = round_option_price(code, max(trigger * (1 - gd["max_slip_pct"] / 100), trigger - step, 0.01))
            res = self.place_order(code=code, side="SELL", qty=qty, price_mode="CUSTOM",
                                   custom_price=lim, order_type_str="STOP_LIMIT", aux_price=trigger, remark="DESK_SL")
            if res.get("ok"):
                broker = res["order_id"]

        # 成交推送可能早于持仓快照。用成交量注册，触发时独立核验可卖量。
        with self._lock:
            if self._blocked(code):
                return {"ok": False, "error": "平仓锁定中，未启用止损"}
            oid = self._new_stop(code, qty, trigger, broker, tp1_oid)["id"]
            self._bump()
        self._maybe_fire_stop(code)
        if broker:
            return {"ok": True, "order_id": broker, "message": f"券商 STOP 与本地监控 @ {trigger:.2f}"}
        return {"ok": True, "order_id": oid, "message": f"本地止损 @ {trigger:.2f}，请保持服务运行"}

    def _with_mkt_price(self, orders: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """MARKET 单 price<=0 时补全展示价: 下单参考价 → 当前最新价/中间价 (保留 order_type=MARKET)"""
        out = []
        for o in orders:
            if str(o.get("order_type", "")).upper() == "MARKET" and num(o.get("price")) <= 0:
                q = self.state.quotes.get(o["code"], {})
                ref = self._mkt_ref_px.get(o["order_id"]) or num(q.get("last")) or num(q.get("mid"))
                if ref > 0:
                    o = {**o, "price": ref, "display_price": ref, "price_is_ref": True}
            out.append(o)
        return out

    def _local_stop_orders(self) -> List[Dict[str, Any]]:
        """可见本地止损 → 伪订单，供活跃挂单列表与图表 SL 线使用"""
        out = []
        for s in self._local_stops.values():
            if not s["visible"] or s.get("hold_until"):
                continue
            out.append({
                "order_id": s["id"], "code": s["code"], "name": "", "trd_side": "SELL",
                "order_type": "LOCAL_STOP", "order_status": "LOCAL_ARMED",
                "qty": float(s["qty"]), "dealt_qty": 0.0, "dealt_avg_price": 0.0,
                "price": s["trigger"], "aux_price": s["trigger"], "remark": "本地行情止损",
                "create_time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(s["created"])),
                "updated_time": "", "err": "", "local": True, "sl_stage": s.get("sl_stage", "INITIAL"),
            })
        return out

    def _maybe_fire_stop(self, code: str) -> None:
        """行情到达时检查本地止损。防插针: 忽略 bid<=0 / 陈旧报价 / 点差 >25% 的流动性真空 / 刚成交缓冲；
        普通跌破须连续 2 次有效快照或持续 >=500ms；有效买盘瞬间击穿止损 12% 以上则直通紧急平仓"""
        g = self._guard()
        with self._lock:
            stop = self._local_stops.get(code)
            if not stop or time.time() < stop.get("hold_until", 0):
                return
            if self._blocked(code):
                return
            pos = next((p for p in self.state.positions if p["code"] == code and p["qty"] > 0), None)
            if not pos:
                return
            q = dict(self.state.quotes.get(code, {}))
            trig = stop["trigger"]
            now = time.time()
            action, reason = exec_engine.evaluate_stop(trig, q, now, self._stop_conf.setdefault(code, {}), g, stop.get("created", 0.0))
            if action == "ignore" and "流动性真空" in reason and now - self._glitch_logged.get(code, 0) > 10:
                self._glitch_logged[code] = now
                log.warning("止损防插针: %s %s，不触发普通止损", code, reason)
            hit_px = num(q.get("bid")) if action == "fire" else 0.0
            if action == "fire" and not self._claim_close(code):
                return
            if action == "fire":
                self._stop_conf.pop(code, None)
        if action != "fire":
            return self._advance_stop(code)
        threading.Thread(target=self._fire_local_stop, args=(code, trig, hit_px, reason), daemon=True).start()

    def _blocked(self, code):
        return code in self._closing or time.time() - self._stop_firing.get(code, 0) < 10

    def _claim_close(self, code):
        with self._lock:
            if self._blocked(code):
                return False
            self._closing.add(code)
            self._stop_firing[code] = time.time()
            self._local_stops.pop(code, None)
            self._oco_pairs.pop(code, None)
            self._bump()
            return True

    def _fire_local_stop(self, code, trigger, hit_px, reason=""):
        ladder = self._guard()["ladder_on"]
        self._alert(f"触发本地止损 {code} {hit_px:.2f} ≤ {trigger:.2f} ({reason})，正在撤单并{'护栏超价限价分段' if ladder else '市价'}平仓")
        res = self._finish_close(code, ladder)
        msg = res.get("message") or f"⚠ {code} 止损未完成，监控已解除，请立即核查：{res.get('error')}"
        self._alert(msg)
        if not res.get("ok"):
            self.notify_webhook(f"本地止损触发失败 {code}: {res.get('error')}")

    def _execute_entry_bracket(self, spec: Dict[str, Any]) -> None:
        time.sleep(0.25)
        # 成交推送可能早于持仓到账，先等到可卖数量足够，否则 TP 会被禁止卖空校验拒绝
        need = sum(q for _, q, _ in self._entry_exits(spec)[0])
        for wait in (0.5, 1.0, 2.0):
            if not self.long_only or not need:
                break
            try:
                with self._trade_gate:
                    if self._long_available(spec["code"])[1] >= need:
                        break
            except RuntimeError as exc:
                log.warning("等待持仓到账: %s", exc)
            time.sleep(wait)
        self._place_entry_protection(spec)
        with self._lock:
            if self._settling.get(spec["order_id"]) is spec:
                self._settling.pop(spec["order_id"])
                self._bump()

    def _entry_exits(self, spec: Dict[str, Any]) -> Tuple[List[Tuple[float, int, str]], float]:
        """主单成交后需挂出的止盈各笔与止损价 (按百分比设置的以成交均价换算)"""
        code, fill_p = spec["code"], float(spec.get("fill_price", 0.0))

        def price(name: str, sign: int) -> float:
            pct = abs(float(spec.get(f"{name}_pct") or 0.0))
            return round_option_price(code, fill_p * (1.0 + sign * pct)) if fill_p > 0 and pct else float(spec.get(f"{name}_price") or 0.0)

        tp2 = price("tp2", 1)
        legs = self._tp_legs(int(spec["qty"]), price("tp", 1), tp2, spec.get("tp1_ratio", 100.0), tp2 > 0 or bool(spec.get("tp2_placed")))
        return legs, price("sl", -1)

    @serialized_trade
    def _place_entry_protection(self, spec: Dict[str, Any]) -> None:
        code = spec["code"]
        if self._settling.get(spec["order_id"]) is not spec:
            return  # 等待期间已切换账户: 记录留在原账户的文件中，切回时重新核对
        if self._blocked(code):
            self._alert(f"{code} 平仓锁定中，未挂载入场保护")
            return
        qty = int(spec["qty"])
        legs, sl_price = self._entry_exits(spec)
        oids, errors = self._place_tps(code, legs)
        tp1_oid = oids.get("DESK_TP1", "") or spec.get("tp1_oid", "")
        for err in errors:
            self._alert(f"⚠ 入场成交后止盈单未挂出: {err}")

        if sl_price > 0:
            res_sl = self._place_stop_loss(code, qty, sl_price, bool(legs), tp1_oid)
            if res_sl.get("ok"):
                with self._lock:
                    self._bump(f"入场成交，{res_sl.get('message')}")
            else:
                self._alert(f"⚠ 入场成交后{res_sl.get('error')}")
        self._pair_oco_from_orders(code, next(iter(oids.values()), ""))

    def _on_deal_push(self, df) -> None:
        # 实盘成交推送: 立即加入成交点，再后台同步持仓
        try:
            self._upsert_deals([self._deal_from_deal_row(r) for _, r in df.iterrows()])
            with self._lock:
                self._bump("收到成交推送")
        except Exception as exc:
            log.warning("解析成交推送失败: %s", exc)
        threading.Thread(target=self.sync_account_state, daemon=True).start()

    @staticmethod
    def _parse_time_to_unix(time_str: str) -> int:
        try:
            clean = time_str.split(".")[0]
            struct_t = time.strptime(clean, "%Y-%m-%d %H:%M:%S")
            return int(time.mktime(struct_t))
        except Exception:
            return 0

    @staticmethod
    def _net_dealt(rows: List[Dict[str, Any]]) -> float:
        """订单列表中的累计净成交张数 (买 - 卖)"""
        return sum(o["dealt_qty"] * (1 if "BUY" in o["trd_side"].upper() else -1) for o in rows)

    def _guard_key(self, code: str) -> Tuple[Any, int, str]:
        return (self._trd_env_enum, self._acc_id(), code)

    def _long_available(self, code: str) -> Tuple[int, int, float]:
        """向券商核验 (多头持仓, 扣除在途卖单后的可卖张数, 净成交)。需持有 _trade_gate；查询失败抛 RuntimeError"""
        query = dict(trd_env=self._trd_env_enum, acc_id=self._acc_id(),
                     refresh_cache=self._verify_limiter.try_acquire()[0])
        # 先查订单再查持仓: 两次查询之间若有成交，只会少算可卖数量，不会多算
        ret, df = self.trd_ctx.order_list_query(**query)
        if ret != RET_OK:
            raise RuntimeError(str(df))
        rows = [self._order_from_row(r) for _, r in df.iterrows() if str(r["code"]) == code]
        ret, df = self.trd_ctx.position_list_query(**query)
        if ret != RET_OK:
            raise RuntimeError(str(df))
        longs = [(num(r["qty"]), num(r.get("can_sell_qty"))) for _, r in df.iterrows()
                 if str(r["code"]) == code and str(r.get("position_side")) == "LONG" and num(r["qty"]) > 0]
        held, can_sell = longs[0] if longs else (0.0, 0.0)
        net = self._net_dealt(rows)
        pending = sum(o["qty"] - o["dealt_qty"] for o in rows
                      if "SELL" in o["trd_side"].upper() and o["order_status"] not in self.TERMINAL_ORDER_STATUSES)
        guard = self._sell_guard.get(self._guard_key(code))
        if guard:
            age = time.time() - guard["t"]
            if age < 15:
                # 上一笔卖单已成交但持仓仍是旧值时，按净成交推算
                held = min(held, guard["held"] + net - guard["net"])
            if age < 30:
                seen = {o["order_id"] for o in rows}
                pending += sum(q for oid, q in guard["sent"] if oid not in seen)
        return int(max(0, held)), int(max(0, min(can_sell, held - pending))), net

    def _remember_sell(self, code: str, order_id: str, qty: int, held: float, net: float) -> None:
        key, now = self._guard_key(code), time.time()
        prev = self._sell_guard.get(key)
        sent = prev["sent"][-20:] if prev and now - prev["t"] < 30 else []
        self._sell_guard[key] = {"t": now, "held": held, "net": net, "sent": sent + [(order_id, qty)]}

    @serialized_trade
    def set_long_only(self, enabled: bool) -> Dict[str, Any]:
        with self._lock:
            self.long_only = enabled
            self._bump()
        log.warning("禁止卖空保护已%s", "开启" if enabled else "关闭")
        return {"ok": True, "long_only": enabled,
                "message": "禁止卖空保护已开启" if enabled else "⚠ 禁止卖空保护已关闭，空仓卖出将开立空单"}

    @serialized_trade
    def place_order(
        self,
        code: str,
        side: str,
        qty: int,
        price_mode: str = "MID",
        custom_price: Optional[float] = None,
        order_type_str: str = "NORMAL",
        aux_price: Optional[float] = None,
        time_in_force_str: str = "DAY",
        fill_outside_rth: bool = False,
        tp_price: Optional[float] = None,
        sl_price: Optional[float] = None,
        tp_pct: Optional[float] = None,
        sl_pct: Optional[float] = None,
        tp2_price: Optional[float] = None,
        tp1_ratio: Optional[float] = None,
        remark: str = "",
        bypass_limit: bool = False,
        verified_long: Optional[Tuple[float, float]] = None,
    ) -> Dict[str, Any]:
        """verified_long: 仅供平仓流程传入其刚核验过的 (持仓, 净成交)，避免重复查询耗尽频控而延误止损"""
        if not self.trd_ctx:
            return {"ok": False, "error": "OpenD 交易通道未连接"}

        qty = int(qty)
        if qty <= 0 or qty > config.MAX_ORDER_QTY:
            return {"ok": False, "error": f"下单张数 {qty} 超出安全范围 (1 ~ {config.MAX_ORDER_QTY})"}

        # 风控熔断: 所有买入入口的最底层拦截 (卖出平仓不受影响)
        locked = self.check_risk_lockout(self.state.trd_env, side)
        if locked:
            return {"ok": False, "error": locked, "risk_locked": True}

        # 禁止卖空: 所有下单入口都经过此处，是否校验只取决于后端状态。非 BUY 一律按卖出处理
        if side.upper() != "BUY" and self.long_only and verified_long is None:
            try:
                held, avail, net = self._long_available(code)
            except Exception as exc:
                return {"ok": False, "error": f"已开启禁止卖空保护：无法核验多头持仓，未卖出 ({exc})"}
            if qty > avail:
                detail = f" (持仓 {held} 张，可卖 {avail} 张，委托 {qty} 张)" if held > 0 else ""
                return {"ok": False, "error": NO_SHORT_MSG + detail}
            verified_long = (held, net)

        ok_rate, wait_sec = (True, 0) if bypass_limit else self._limiter.try_acquire()
        if not ok_rate:
            return {"ok": False, "error": f"触发防限频保护，请 {wait_sec} 秒后再试"}

        with self._lock:
            q_obj = self.state.quotes.get(code, {})
            bid = float(q_obj.get("bid", 0.0))
            ask = float(q_obj.get("ask", 0.0))
            mid = float(q_obj.get("mid", 0.0))
            last_p = float(q_obj.get("last", 0.0))

        mode = price_mode.upper()
        if mode == "CUSTOM" and custom_price is not None and float(custom_price) > 0:
            raw_p = float(custom_price)
        elif mode == "BID":
            raw_p = bid or mid or last_p
        elif mode == "ASK":
            raw_p = ask or mid or last_p
        elif mode == "MID":
            raw_p = mid or last_p or bid or ask
        elif mode == "AGGRESSIVE_BUY":
            base = ask or last_p or mid
            raw_p = base + config.CLOSE_SLIPPAGE if base > 0 else 0.0
        elif mode == "AGGRESSIVE_SELL":
            base = bid or last_p or mid
            raw_p = max(0.01, base - config.CLOSE_SLIPPAGE)
        else:
            raw_p = mid or last_p or ask or bid

        otype_up = order_type_str.upper()
        if raw_p <= 0 and otype_up != "MARKET":
            return {"ok": False, "error": "当前无有效盘口报价，无法计算限价"}

        if raw_p > 0:
            final_price = round_option_price(code, raw_p)
        else:
            ref_p = mid or ask or bid or last_p or 0.05
            final_price = round_option_price(code, ref_p)

        if side.upper() == "BUY" and not bypass_limit:
            blocked = self.entry_guard(code, qty, final_price, otype_up, mode, bid, ask, num(sl_price))
            if blocked:
                return {"ok": False, "error": blocked, "guard": True}

        trd_side = TrdSide.BUY if side.upper() == "BUY" else TrdSide.SELL

        if otype_up == "MARKET":
            otype = OrderType.MARKET
        elif otype_up == "STOP":
            otype = OrderType.STOP
        elif otype_up == "STOP_LIMIT":
            otype = OrderType.STOP_LIMIT
        else:
            otype = OrderType.NORMAL

        tif_enum = TimeInForce.GTC if time_in_force_str.upper() == "GTC" else TimeInForce.DAY

        kwargs: Dict[str, Any] = {
            "price": final_price,
            "qty": qty,
            "code": code,
            "trd_side": trd_side,
            "order_type": otype,
            "trd_env": self._trd_env_enum,
            "acc_id": self._acc_id(),
            "time_in_force": tif_enum,
            "fill_outside_rth": bool(fill_outside_rth),
            "remark": remark[:60],
        }
        if aux_price is not None and float(aux_price) > 0:
            kwargs["aux_price"] = round_option_price(code, float(aux_price))
        elif otype_up == "STOP":
            kwargs["aux_price"] = final_price

        ret, data = self.trd_ctx.place_order(**kwargs)
        if ret != RET_OK and otype_up == "MARKET" and remark != "DESK_FLATTEN":
            # 券商/模拟盘拒绝市价单 → 立即改用保护性超价限价单 (买: Ask+滑点 / 卖: Bid-滑点)
            base = (ask or last_p or mid) if trd_side == TrdSide.BUY else (bid or last_p or mid)
            if base > 0:
                px = base + config.CLOSE_SLIPPAGE if trd_side == TrdSide.BUY else max(0.01, base - config.CLOSE_SLIPPAGE)
                log.warning("市价单被拒 (%s)，改用超价限价 @ %.2f", data, px)
                kwargs["order_type"] = OrderType.NORMAL
                kwargs["price"] = round_option_price(code, px)
                final_price = kwargs["price"]
                otype_up = "NORMAL(超价代市价)"
                ret, data = self.trd_ctx.place_order(**kwargs)
        if ret != RET_OK:
            log.error("下单失败: %s", data)
            return {"ok": False, "error": str(data)}

        order_id = str(data.iloc[0]["order_id"]) if len(data) > 0 else ""
        if trd_side == TrdSide.SELL and verified_long is not None:
            self._remember_sell(code, order_id, qty, *verified_long)
        if order_id and otype_up == "MARKET":
            ref = (ask or last_p or mid) if trd_side == TrdSide.BUY else (bid or last_p or mid)
            with self._lock:
                self._mkt_ref_px[order_id] = round_option_price(code, ref or final_price)
        self._request_fast_sync()

        if side.upper() == "BUY" and order_id and (
            (tp_price and float(tp_price) > 0)
            or (tp2_price and float(tp2_price) > 0)
            or (sl_price and float(sl_price) > 0)
            or (tp_pct and float(tp_pct) > 0)
            or (sl_pct and float(sl_pct) > 0)
        ):
            with self._lock:
                self._pending_entry_brackets[order_id] = {
                    "code": code,
                    "qty": qty,
                    "tp_price": float(tp_price or 0.0),
                    "tp2_price": float(tp2_price or 0.0),
                    "tp1_ratio": self._ratio(tp1_ratio),
                    "sl_price": float(sl_price or 0.0),
                    "tp_pct": float(tp_pct or 0.0),
                    "sl_pct": float(sl_pct or 0.0),
                }
                self._bump()

        log.info("下单成功 [%s] %s %s %s张 @ %.2f [%s] (ID=%s)", self.state.trd_env, side, code, qty, final_price, otype_up, order_id)
        self.sync_account_state()
        return {
            "ok": True,
            "order_id": order_id,
            "price": final_price,
            "message": f"已提交 {side} {qty} {code.replace('US.', '')} @ {final_price:.2f} ({otype_up})",
        }

    def _release_tp(self, code: str, qty: int) -> Dict[str, Any]:
        """可卖数量被止盈限价单占用时，撤掉刚好够用的止盈单并等券商释放。需持有 _trade_gate。
        成功返回 {ok, verified: (持仓, 净成交), cancelled: 撤单数}；任何一步不确定都不卖出"""
        try:
            held0, avail, net0 = self._long_available(code)
        except Exception as exc:
            return {"ok": False, "error": f"无法核验多头持仓，未撤单也未卖出 ({exc})"}
        if qty > held0:
            return {"ok": False, "error": f"{NO_SHORT_MSG} (持仓 {held0} 张，委托 {qty} 张)"}
        if qty <= avail:
            return {"ok": True, "verified": (held0, net0), "cancelled": 0}
        with self._lock:
            ask = num(self.state.quotes.get(code, {}).get("ask"))
            tps = sorted((o for o in self.state.orders
                          if o["code"] == code and "SELL" in o["trd_side"].upper() and o["order_type"].upper() == "NORMAL"
                          and "DESK_FLATTEN" not in o.get("remark", "")
                          and ("DESK_TP" in o.get("remark", "") or 0 < ask < o["price"])),
                         key=lambda o: -o["price"])
        pick, freed = [], 0.0
        for o in tps:
            if avail + freed >= qty:
                break
            pick.append(o)
            freed += o["qty"] - o["dealt_qty"]
        if avail + freed < qty:
            return {"ok": False, "error": f"可卖数量不足: 持仓 {held0} 张，可卖 {avail} 张，被非止盈挂单占用，请先撤单或使用平仓"}
        ok_rate, wait_sec = self._limiter.try_acquire()  # 先确认有下单额度，避免撤了止盈却卖不出
        if not ok_rate:
            return {"ok": False, "error": f"触发防限频保护，止盈单未动，请 {wait_sec} 秒后再试"}
        done = 0
        for o in pick:
            if done:
                time.sleep(0.1)
            res = self.cancel_order(o["order_id"], bypass_rate_limit=True)
            if not res.get("ok"):
                lost = f"，此前已撤 {done} 笔止盈" if done else ""
                return {"ok": False, "error": f"撤销止盈单 {o['order_id']} 失败，未卖出{lost}: {res.get('error')}"}
            done += 1
        why = "券商尚未释放可卖数量"
        for _ in range(3):
            time.sleep(0.3)
            if self._blocked(code):
                return {"ok": False, "error": "止盈单已撤销，但该合约已进入平仓锁定，未重复卖出"}
            try:
                held, avail, net = self._long_available(code)
            except Exception as exc:
                why = str(exc)
                continue
            # 撤单瞬间止盈可能已成交而持仓仍是旧值: 按净成交变化扣减
            real = min(held, held0 + net - net0)
            avail -= held - real
            if qty <= avail:
                return {"ok": True, "verified": (real, net), "cancelled": done}
            if real <= 0:
                return {"ok": False, "error": "止盈单已成交，当前已无多头持仓，未再卖出"}
            if qty > real:
                why = f"止盈单已部分或全部成交，剩余持仓 {int(real)} 张"
        return {"ok": False, "error": f"止盈单已撤销但未卖出: {why}。当前持仓没有该止盈保护，请核查后重试"}

    @serialized_trade
    def place_chart_order(self, code: str, side: str, qty: int, price_mode: str, custom_price: Optional[float],
                          order_type: str, intent: str, expect_env: str, release_tp: bool = False) -> Dict[str, Any]:
        """图内快捷下单: 在交易串行锁内核验账户环境、平仓锁定与可卖数量后，再走通用下单流程"""
        code, side, order_type = code.strip().upper(), side.upper(), order_type.upper()
        if not code or side not in ("BUY", "SELL") or order_type not in ("NORMAL", "MARKET"):
            return {"ok": False, "error": "图内下单参数无效"}
        if not self.trd_ctx:
            return {"ok": False, "error": "OpenD 交易通道未连接"}
        if expect_env != self.state.trd_env:
            return {"ok": False, "error": f"账户环境已变为 {self.state.trd_env}，未下单"}
        if self._blocked(code):
            return {"ok": False, "error": "平仓锁定中 (10 秒)，未下单"}
        if release_tp and side == "SELL" and intent == "close":
            if not 0 < int(qty) <= config.MAX_ORDER_QTY:
                return {"ok": False, "error": f"下单张数 {qty} 超出安全范围 (1 ~ {config.MAX_ORDER_QTY})"}
            with self._lock:
                q = self.state.quotes.get(code, {})
                priced = num(custom_price) > 0 or any(num(q.get(k)) > 0 for k in ("bid", "mid", "last"))
            if not priced:
                return {"ok": False, "error": "当前无有效盘口报价，未撤止盈也未卖出"}
            rel = self._release_tp(code, int(qty))
            if not rel["ok"]:
                return rel
            res = self.place_order(code=code, side=side, qty=qty, price_mode=price_mode, custom_price=custom_price,
                                   order_type_str=order_type, remark="DESK_CHART",
                                   bypass_limit=rel["cancelled"] > 0, verified_long=rel["verified"])
            if rel["cancelled"]:
                if res.get("ok"):
                    left = int(rel["verified"][0]) - int(qty)
                    res["message"] = f"已撤 {rel['cancelled']} 笔止盈，" + res["message"] + (f"；剩余 {left} 张请留意止盈" if left > 0 else "")
                else:
                    res["error"] = f"止盈单已撤销，但卖单未成功: {res.get('error')}。当前持仓没有该止盈保护"
            return res
        if side == "SELL" and not self.long_only:  # 开启禁止卖空时由 place_order 统一核验
            if self.state.trd_env == "REAL":
                ret, df = self.trd_ctx.position_list_query(trd_env=self._trd_env_enum,
                                                          acc_id=self._acc_id(), refresh_cache=True)
                if ret != RET_OK:
                    return {"ok": False, "error": f"无法核验可卖数量，未下单: {df}"}
                longs = [(num(r["qty"]), num(r.get("can_sell_qty"))) for _, r in df.iterrows()
                         if str(r["code"]) == code and str(r.get("position_side")) == "LONG" and num(r["qty"]) > 0]
            else:
                with self._lock:
                    longs = [(p["qty"], p["can_sell_qty"]) for p in self.state.positions
                             if p["code"] == code and p["side"] == "LONG" and p["qty"] > 0]
            if not longs and intent != "open":
                return {"ok": False, "error": "多头持仓已不存在，已拦截卖单以防反向开空"}
            if longs:
                avail = int(min(longs[0]))
                if int(qty) > avail:
                    return {"ok": False, "error": f"可卖数量不足: 持仓 {int(longs[0][0])} 张，可卖 {avail} 张 (其余可能被挂单占用)"}
        return self.place_order(code=code, side=side, qty=qty, price_mode=price_mode, custom_price=custom_price,
                                order_type_str=order_type, remark="DESK_CHART")

    @staticmethod
    def _ratio(v: Any) -> float:
        """TP1 占比 (1~100)，缺省 80"""
        return max(1.0, min(100.0, num(v, 80.0) or 80.0))

    def update_entry_bracket(self, order_id: str, tp_price: Optional[float], sl_price: Optional[float],
                             tp2_price: Optional[float] = None, tp1_ratio: Optional[float] = None) -> Dict[str, Any]:
        """拖拽入场挂单的 TP/SL 抓手: 更新成交后自动下达的保护单价位 (传 0 取消该侧)"""
        oid = str(order_id)
        with self._lock:
            target = next((o for o in self.state.orders if o["order_id"] == oid), None)
            if not target:
                return {"ok": False, "error": "入场挂单不存在或已成交/撤销"}
            if "BUY" not in target["trd_side"].upper():
                return {"ok": False, "error": "仅买入挂单可附加成交后止盈止损"}
            spec = self._pending_entry_brackets.get(oid) or {
                "code": target["code"], "qty": int(target["qty"]),
                **{k: 0.0 for k in BRACKET_PRICES}, "tp1_ratio": 80.0,
            }
            code = target["code"]
            if tp_price is not None:
                spec["tp_price"] = round_option_price(code, float(tp_price)) if float(tp_price) > 0 else 0.0
                spec["tp_pct"] = 0.0
            if tp2_price is not None:
                spec["tp2_price"] = round_option_price(code, float(tp2_price)) if float(tp2_price) > 0 else 0.0
                spec["tp2_pct"] = 0.0
                if spec["tp2_price"] > 0 and spec.get("tp1_ratio", 100.0) >= 100:
                    spec["tp1_ratio"] = 80.0
            if tp1_ratio is not None:
                spec["tp1_ratio"] = self._ratio(tp1_ratio)
            if sl_price is not None:
                spec["sl_price"] = round_option_price(code, float(sl_price)) if float(sl_price) > 0 else 0.0
                spec["sl_pct"] = 0.0
            if not any(spec.get(k, 0) > 0 for k in BRACKET_PRICES):
                self._pending_entry_brackets.pop(oid, None)
            else:
                self._pending_entry_brackets[oid] = spec
            self._bump()
        t1, t2 = split_tp_qty(target["qty"], spec.get("tp1_ratio", 100.0), spec.get("tp2_price", 0) > 0)
        tp_s = f"{spec['tp_price']:.2f}" if spec["tp_price"] > 0 else "无"
        if t2:
            tp_s = f"1 {tp_s} ({t1}张) / TP2 {spec['tp2_price']:.2f} ({t2}张)"
        sl_s = f"{spec['sl_price']:.2f}" if spec["sl_price"] > 0 else "无"
        return {"ok": True, "order_id": oid, "tp_price": spec["tp_price"], "sl_price": spec["sl_price"],
                "tp2_price": spec.get("tp2_price", 0.0), "message": f"入场单 {oid} 成交后保护单: TP {tp_s} / SL {sl_s}"}

    def _pair_oco_from_orders(self, code: str, tp: str = "") -> None:
        """单独追加 TP 或 SL 后，若两侧保护单都在，则重新组成 OCO (tp: 刚挂出、订单列表可能尚未包含的止盈单)"""
        with self._lock:
            tp = tp or next((o["order_id"] for o in self.state.orders if o["code"] == code and o["trd_side"] == "SELL" and "STOP" not in o["order_type"].upper() and "DESK_TP" in o.get("remark", "")), "")
            sl = next((o["order_id"] for o in self.state.orders if o["code"] == code and o["trd_side"] == "SELL" and "STOP" in o["order_type"].upper()), "")
            if not sl and code in self._local_stops and self._local_stops[code]["visible"]:
                sl = self._local_stops[code]["id"]
            if tp and sl:
                self._oco_pairs[code] = {"tp": tp, "sl": sl}

    @serialized_trade
    def place_bracket_protection(
        self,
        code: str,
        tp_pct: float = 0.0,
        sl_pct: float = 0.0,
        tp_price_override: float = 0.0,
        sl_price_override: float = 0.0,
        tp2_price: float = 0.0,
        tp1_ratio: Optional[float] = None,
    ) -> Dict[str, Any]:
        with self._lock:
            pos = next((p for p in self.state.positions if p["code"] == code and p["qty"] > 0), None)
        if not pos:
            return {"ok": False, "error": "当前合约无多头持仓，无法挂载止盈止损"}

        if self._blocked(code) or pos.get("side") != "LONG":
            return {"ok": False, "error": "平仓锁定中或无多头持仓"}
        qty = int(pos["qty"])
        if tp_price_override > 0 or tp_pct > 0 or tp2_price > 0:
            with self._lock:
                stop = self._local_stops.get(code)
                broker = stop and stop["broker_oid"]
            if broker:
                # 先保留本地保护，再释放独立 STOP 占用的可卖量。
                with self._lock:
                    stop.update(visible=True, broker_oid="")
                    self._bump()
                result = self.cancel_order(broker, True)
                if not result.get("ok"):
                    with self._lock:
                        stop.update(visible=False, broker_oid=broker)
                    return result
                time.sleep(0.3)
                if self._blocked(code):
                    return {"ok": False, "error": "已触发平仓"}
            if self.state.trd_env == "REAL":
                ret, df = self.trd_ctx.position_list_query(trd_env=self._trd_env_enum,
                                                          acc_id=self._acc_id(), refresh_cache=True)
                if ret != RET_OK:
                    return {"ok": False, "error": "无法确认可卖量，未发止盈单"}
                qty = next((min(qty, int(num(r["qty"])), int(num(r.get("can_sell_qty"))))
                            for _, r in df.iterrows() if r["code"] == code and str(r.get("position_side")) == "LONG"), 0)
            else:
                qty = min(qty, int(pos["can_sell_qty"]))
            with self._lock:  # 已有卖单占用的张数不能重复挂
                qty = min(qty, int(pos["qty"] - sum(o["qty"] - o["dealt_qty"] for o in self.state.orders
                                                    if o["code"] == code and "SELL" in o["trd_side"].upper())))
            if qty <= 0:
                return {"ok": False, "error": "持仓已全部被挂单占用，请先撤销或直接改动已有止盈单"}
        cost = float(pos["cost_price"])
        if qty <= 0 or cost <= 0:
            return {"ok": False, "error": "持仓数量或成本价异常"}

        tp_price = round_option_price(code, tp_price_override) if tp_price_override > 0 else (
            round_option_price(code, cost * (1.0 + abs(tp_pct))) if tp_pct > 0 else 0.0
        )
        sl_trigger = round_option_price(code, sl_price_override) if sl_price_override > 0 else (
            round_option_price(code, cost * (1.0 - abs(sl_pct))) if sl_pct > 0 else 0.0
        )

        tp2 = round_option_price(code, tp2_price) if tp2_price > 0 else 0.0
        if tp_price <= 0 and tp2 <= 0 and sl_trigger <= 0:
            return {"ok": False, "error": "请至少启用止盈或止损中的一项"}

        # 只追加 TP2 (TP1 已在场) 时全部可卖张数归 TP2
        legs = [(tp2, qty, "DESK_TP2")] if tp_price <= 0 < tp2 else self._tp_legs(qty, tp_price, tp2, self._ratio(tp1_ratio), tp2 > 0)
        oids, errors = self._place_tps(code, legs)
        tp_oid = next(iter(oids.values()), "")
        if errors and not oids:
            return {"ok": False, "error": f"止盈单下达失败: {errors[0]}"}
        tp1_oid = oids.get("DESK_TP1", "")
        if tp1_oid:
            with self._lock:
                stop = self._local_stops.get(code)
                if stop:
                    stop.update(tp1_oid=tp1_oid, tp1_done=False, be_done=False, be_warned=False)

        sl_oid = ""
        sl_note = ""
        if sl_trigger > 0:
            res_sl = self._place_stop_loss(code, qty, sl_trigger, bool(legs) or pos["can_sell_qty"] < qty, tp1_oid)
            if not res_sl.get("ok"):
                prefix = "止盈单已挂出；" if tp_oid else ""
                return {"ok": False, "tp_order_id": tp_oid, "error": prefix + res_sl["error"]}
            sl_oid = res_sl["order_id"]
            sl_note = " · " + res_sl["message"]
        self._pair_oco_from_orders(code, tp_oid)
        if errors:
            return {"ok": False, "tp_order_id": tp_oid, "error": f"部分止盈单未挂出: {errors[0]}{sl_note}"}

        tp_s = " / ".join(f"{m.replace('DESK_', '')} {p:.2f}×{q}" for p, q, m in legs) or "TP 无"
        return {
            "ok": True,
            "tp_order_id": tp_oid,
            "tp2_order_id": oids.get("DESK_TP2", ""),
            "tp_price": tp_price,
            "sl_order_id": sl_oid,
            "sl_trigger": sl_trigger,
            "message": f"已为持仓挂载保护单 ({tp_s} / SL: {sl_trigger or '无'}){sl_note}",
        }

    def _local_stop_by_id(self, order_id: str) -> Optional[Dict[str, Any]]:
        return next((s for s in self._local_stops.values() if s["id"] == str(order_id)), None)

    @serialized_trade
    def modify_order_price(self, order_id: str, new_price: float) -> Dict[str, Any]:
        if not self.trd_ctx:
            return {"ok": False, "error": "OpenD 未连接"}

        # 本地止损: 直接更新触发价
        with self._lock:
            ls = self._local_stop_by_id(order_id)
            if ls:
                blocked = self._no_widen_block(ls["trigger"], round_option_price(ls["code"], new_price))
                if blocked:
                    return {"ok": False, "error": blocked, "guard": True}
                note = self._manual_stop(ls, round_option_price(ls["code"], new_price))
                self._stop_firing.pop(ls["code"], None)
                self._bump()
                return {"ok": True, "order_id": ls["id"], "new_price": ls["trigger"],
                        "message": f"本地止损触发价已改为 {ls['trigger']:.2f}{note}"}

        with self._lock:
            target = next((o for o in self.state.orders if o["order_id"] == str(order_id)), None)
        if not target:
            return {"ok": False, "error": "未找到对应活跃挂单，可能已成交或已撤销"}

        ok_rate, wait_sec = self._limiter.try_acquire()
        if not ok_rate:
            return {"ok": False, "error": f"操作过快触发防限频，请 {wait_sec}s 后再拖"}

        code = target["code"]
        rounded_p = round_option_price(code, new_price)
        qty = target["qty"]
        otype = target["order_type"]
        if target["trd_side"] == "SELL" and "STOP" in otype.upper() and any(p["code"] == code and p["qty"] > 0 for p in self.state.positions):
            blocked = self._no_widen_block(num(target.get("aux_price")) or num(target.get("price")), rounded_p)
            if blocked:
                return {"ok": False, "error": blocked, "guard": True}

        kwargs: Dict[str, Any] = {
            "modify_order_op": ModifyOrderOp.NORMAL,
            "order_id": str(order_id),
            "qty": qty,
            "price": rounded_p,
            "trd_env": self._trd_env_enum,
            "acc_id": self._acc_id(),
        }
        if otype.upper() == "STOP_LIMIT":
            sl_limit = round_option_price(code, max(0.01, rounded_p - config.CLOSE_SLIPPAGE))
            kwargs["aux_price"] = rounded_p
            kwargs["price"] = sl_limit
        elif "STOP" in otype.upper():
            kwargs["aux_price"] = rounded_p

        ret, data = self.trd_ctx.modify_order(**kwargs)
        if ret != RET_OK:
            log.error("改单失败 (ID=%s): %s", order_id, data)
            return {"ok": False, "error": str(data)}

        if "STOP" in otype.upper():
            # 同步更新该交易所止损单对应的本地兜底价位
            with self._lock:
                for s in self._local_stops.values():
                    if s["broker_oid"] == str(order_id):
                        s["trigger"] = rounded_p
        with self._lock:
            self._order_overrides[str(order_id)] = (time.time() + 3, {k: kwargs[k] for k in ("price", "aux_price") if k in kwargs})
        self._request_fast_sync()
        log.info("拖拽改单成功 ID=%s -> %.2f", order_id, rounded_p)
        self.sync_account_state()
        return {"ok": True, "order_id": str(order_id), "new_price": rounded_p, "message": f"挂单已修改至 {rounded_p:.2f}"}

    def _drop_oco(self, order_id: str) -> None:
        for c, pair in list(self._oco_pairs.items()):
            if order_id in pair.values():
                self._oco_pairs.pop(c, None)

    @serialized_trade
    def cancel_order(self, order_id: str, bypass_rate_limit: bool = False) -> Dict[str, Any]:
        if not self.trd_ctx:
            return {"ok": False, "error": "OpenD 未连接"}

        with self._lock:
            ls = self._local_stop_by_id(order_id)
            if ls:
                self._local_stops.pop(ls["code"], None)
                self._drop_oco(str(order_id))
                self._bump()
                return {"ok": True, "order_id": str(order_id), "message": f"已取消本地止损 {ls['code']}"}
            # 撤销交易所止损单时一并解除其本地兜底 (用户主动撤销 SL)
            for c, s in list(self._local_stops.items()):
                if s["broker_oid"] == str(order_id):
                    self._local_stops.pop(c, None)

        if not bypass_rate_limit:
            ok_rate, wait_sec = self._limiter.try_acquire()
            if not ok_rate:
                return {"ok": False, "error": f"触发防限频，请 {wait_sec}s 后重试"}

        ret, data = self.trd_ctx.modify_order(
            modify_order_op=ModifyOrderOp.CANCEL,
            order_id=str(order_id),
            qty=0,
            price=0,
            trd_env=self._trd_env_enum, acc_id=self._acc_id(),
        )
        if ret != RET_OK:
            log.error("撤单失败 (ID=%s): %s", order_id, data)
            return {"ok": False, "error": str(data)}

        with self._lock:
            # 附加 TP/SL 随主单一起从列表移除；撤单前若已有部分成交，由 _settle_entry_brackets 按成交张数挂出
            self._order_overrides[str(order_id)] = (time.time() + 3, None)
            self._drop_oco(str(order_id))
        self._request_fast_sync()
        log.info("撤单成功 ID=%s", order_id)
        self.sync_account_state()
        return {"ok": True, "order_id": str(order_id), "message": f"已撤销挂单 {order_id}"}

    def flatten_contract(self, code):
        code = code.strip().upper()
        if not code or not self._claim_close(code):
            return {"ok": False, "error": "合约无效或处于平仓锁定期"}
        return self._finish_close(code)

    @serialized_trade
    def _finish_close(self, code, ladder=False):
        try:
            return self._close_checked(code, ladder)
        except Exception as exc:
            log.exception("平仓核验失败 %s", code)
            return {"ok": False, "error": f"请核查订单及持仓：{exc}"}
        finally:
            with self._lock:
                self._closing.discard(code)
                self._stop_firing[code] = time.time()
                self._bump()
            threading.Thread(target=self.sync_account_state, daemon=True).start()

    def _close_checked(self, code, ladder=False):
        ctx = self.trd_ctx
        query = dict(trd_env=self._trd_env_enum, acc_id=self._acc_id(), refresh_cache=True)
        key = (query["trd_env"], query["acc_id"], code)
        net = 0.0
        def active():
            ret, df = ctx.order_list_query(**query)
            if ret != RET_OK:
                raise RuntimeError(str(df))
            rows = [self._order_from_row(r) for _, r in df.iterrows() if r["code"] == code]
            nonlocal net
            net = self._net_dealt(rows)
            terminal = self.TERMINAL_ORDER_STATUSES
            if key in self._pending_close:
                if not any(o["order_id"] == self._pending_close[key] and o["order_status"] in terminal for o in rows):
                    raise RuntimeError("上一笔平仓状态未确认")
                del self._pending_close[key]
            return [o for o in rows if o["order_status"] not in terminal]

        orders = active()
        with self._lock:
            if any(o["code"] == code and o["trd_side"] == "SELL" and
                   (o["order_type"] == "MARKET" or o.get("remark") == "DESK_FLATTEN")
                   for o in self.state.orders):
                raise RuntimeError("已有在途市价卖单或平仓单")
        for o in orders:
            if o["order_status"] not in self.ACTIVE_ORDER_STATUSES or (
                o["trd_side"] == "SELL" and (o["order_type"] == "MARKET" or o["remark"] == "DESK_FLATTEN")
            ):
                raise RuntimeError("已有在途平仓或订单状态未确认")
        for o in orders:
            self._cancel_event(o["order_id"])  # 先登记撤单回执事件，再发撤单
        for i, o in enumerate(orders):
            if i:
                time.sleep(0.1)
            result = self.cancel_order(o["order_id"], True)
            if not result.get("ok"):
                return result
        for attempt in range(2):
            if orders or attempt:
                # TradeOrderHandlerBase 推送回执: 全部撤单确认后毫秒级唤醒；超时才回退到原有固定等待 + 查询兜底
                if attempt == 0 and orders and self._wait_cancels([o["order_id"] for o in orders], 0.35):
                    pass
                else:
                    time.sleep(0.3)
                if active():
                    raise RuntimeError("仍有活动订单，已停止平仓")
            ret, df = ctx.position_list_query(**query)
            if ret != RET_OK:
                raise RuntimeError(str(df))
            longs = [r for _, r in df.iterrows() if r["code"] == code and str(r.get("position_side")) == "LONG"]
            if not longs or num(longs[0]["qty"]) <= 0:
                return {"ok": True, "message": "无多头持仓，未卖出"}
            held = int(num(longs[0]["qty"]))
            qty = min(held, int(num(longs[0].get("can_sell_qty"))))
            if qty <= 0:
                raise RuntimeError("可卖数量为零或未知，未卖出")
            if ladder:
                result = self._ladder_sell(code, qty, held, net, key)
            else:
                result = self.place_order(code=code, side="SELL", qty=qty, price_mode="AGGRESSIVE_SELL",
                                          order_type_str="MARKET", remark="DESK_FLATTEN", bypass_limit=True,
                                          verified_long=(held, net))
            if result.get("ok"):
                self._pending_close[key] = result.get("order_id")
                if qty < held:
                    result["message"] = f"仅提交 {qty}/{held} 张平仓，请核查剩余持仓"
                return result
            err = str(result.get("error", "")).lower()
            if not orders or not any(x in err for x in ("交叉", "cross", "self trade")):
                break
        return result

    def book_state(self) -> Dict[str, Any]:
        """挂单与保护单的最新状态: 券商挂单 + 本地止损 (orders)、成交后挂出的 TP/SL (entry_brackets)、止损监控 (local_stops)"""
        with self._lock:
            now = time.time()
            for oid in [k for k, v in self._order_overrides.items() if v[0] < now]:
                self._order_overrides.pop(oid)
            over = {oid: v[1] for oid, v in self._order_overrides.items()}
            orders = [{**o, **(over.get(o["order_id"]) or {})} for o in self.state.orders
                      if over.get(o["order_id"], {}) is not None]
            return {
                "version": self.state.version,
                "positions": self.state.positions,
                "orders": self._with_mkt_price(orders) + self._local_stop_orders(),
                "entry_brackets": {
                    oid: {"order_id": oid, "code": s["code"], "qty": s["qty"],
                          **{k: s.get(k, 0.0) for k in BRACKET_PRICES}, "tp1_ratio": s.get("tp1_ratio", 100.0)}
                    for oid, s in self._pending_entry_brackets.items() if over.get(oid, {}) is not None
                },
                "local_stops": {
                    c: {"order_id": s["id"], "qty": s["qty"], "trigger": s["trigger"], "visible": s["visible"],
                        "broker_oid": s["broker_oid"], "status": "LOCAL_ARMED", "tp1_done": s["tp1_done"], "sl_stage": s.get("sl_stage", "INITIAL"),
                        "be_price": self._be_price(s),
                        "trail_pct": (s["trail_pct"] or self.exit_opts["trail_pct"]) if self.exit_opts["trail"] and s["tp1_done"] else 0}
                    for c, s in self._local_stops.items() if not s.get("hold_until")
                },
                "exit_opts": self.exit_opts,
            }

    def snapshot_json(self, cursor: Optional[Dict[str, Tuple[int, int]]] = None) -> str:
        """cursor=None 返回全量 K 线；传入 SSE 连接的游标 {key: (gen, 最后一根时间)} 则只发增量"""
        with self._lock:
            bars_full: Dict[str, List[Dict[str, Any]]] = {}
            bars_tail: Dict[str, List[Dict[str, Any]]] = {}
            for key, series in self.state.bars.items():
                gen = self._bar_gen.get(key, 0)
                if cursor is None:
                    bars_full[key] = series
                    continue
                prev = cursor.get(key)
                last_t = series[-1]["time"] if series else 0
                if prev is None or prev[0] != gen or not series or series[0]["time"] > prev[1]:
                    bars_full[key] = list(series)
                else:
                    tail = [b for b in series[-60:] if b["time"] >= prev[1]]
                    if series[-60:] and series[-60:][0]["time"] > prev[1]:
                        bars_full[key] = list(series)
                    elif tail:
                        bars_tail[key] = [dict(b) for b in tail]
                cursor[key] = (gen, last_t)
            if cursor is not None:
                for k in list(cursor.keys()):
                    if k not in self.state.bars:
                        cursor.pop(k, None)

            payload = {
                "connected": self.state.connected,
                "opend_error": self.state.opend_error,
                "trd_env": self.state.trd_env,
                "view_count": self.state.view_count,
                "focused_pane": self.state.focused_pane,
                "pane_codes": self.state.pane_codes,
                "pane_ktypes": self.state.pane_ktypes,
                "quotes": self.state.quotes,
                "order_books": self.state.order_books,
                "bar_keys": list(self.state.bars.keys()),
                "bars_full": bars_full,
                "bars_tail": bars_tail,
                **self.book_state(),
                "long_only": self.long_only,
                "auto_pair": self._auto_pair if not self._user_picked else None,
                "acc_label": self._acc_label(),
                "acc_tail": self._acc_tail(),
                "risk": self.risk_view(),
                "fees": self.fee_view(),
                "guard": self.guard_view(),
                "lotto": self.lotto_view(),
                "orders_all": self._local_stop_orders() + self._with_mkt_price(self.state.orders_all),
                "market_closed": [c for c, st in self._market_states.items() if st in CLOSED_MARKET_STATES],
                "closing_codes": [c for c in self._stop_firing if self._blocked(c)],
                "alert": self.state.alert,
                "alert_seq": self.state.alert_seq,
                "account_info": self.state.account_info,
                "deals": self.state.deals,
                "last_event": self.state.last_event,
                "watchlists": {
                    "index_etfs": getattr(config, "WATCHLIST_INDEX_ETFS", []),
                    "stocks": getattr(config, "WATCHLIST_STOCKS", []),
                },
                "limits": {
                    "max_qty": config.MAX_ORDER_QTY,
                    "default_qty": config.DEFAULT_QTY,
                    "default_tp_pct": config.DEFAULT_TP_PCT,
                    "default_sl_pct": config.DEFAULT_SL_PCT,
                },
            }
            return json.dumps(payload, ensure_ascii=False)

    @staticmethod
    def _parse_snapshot_row(r) -> Dict[str, Any]:
        bid_p = num(r.get("bid_price"))
        ask_p = num(r.get("ask_price"))
        last_p = num(r.get("last_price"))
        prev_p = num(r.get("prev_close_price"))
        return {
            "code": str(r["code"]),
            "bid": bid_p,
            "ask": ask_p,
            "mid": round((bid_p + ask_p) / 2, 3) if (bid_p > 0 and ask_p > 0) else last_p,
            "last": last_p,
            "prev_close": prev_p,
            "chg_pct": round(((last_p - prev_p) / prev_p) * 100, 2) if (last_p > 0 and prev_p > 0) else 0.0,
            "ref": round((bid_p + ask_p) / 2, 3) if (bid_p > 0 and ask_p > 0) else (last_p or prev_p),  # 选约比较用: Mid → 最新价 → 昨收
            "delta": round(num(r.get("option_delta")), 4),
            "iv": round(num(r.get("option_implied_volatility")), 2),
            "vol": int(num(r.get("volume"))),
            "oi": int(num(r.get("option_open_interest"))),
            "name": str(r.get("name", "")),
        }

    def get_order_history(self, days: int = 7) -> Dict[str, Any]:
        """历史订单 (不含今日)，history_order_list_query 频控 10 次/30 秒，按需调用"""
        if not self.trd_ctx:
            return {"ok": False, "error": "OpenD 未连接"}
        days = max(1, min(90, int(days)))
        end = time.strftime("%Y-%m-%d %H:%M:%S")
        start = time.strftime("%Y-%m-%d 00:00:00", time.localtime(time.time() - days * 86400))
        ret, df = self.trd_ctx.history_order_list_query(start=start, end=end, trd_env=self._trd_env_enum, acc_id=self._acc_id())
        if ret != RET_OK:
            return {"ok": False, "error": str(df)}
        orders = [self._order_from_row(r) for _, r in df.iterrows()]
        orders.sort(key=lambda o: o["create_time"], reverse=True)
        return {"ok": True, "days": days, "orders": orders}

    def get_option_quotes(self, codes: List[str], underlying: str = "") -> Dict[str, Any]:
        """T 型链轮询: 单次一个快照请求 (<=60 个合约)，受快照频控保护"""
        if not self.quote_ctx:
            return {"ok": False, "error": "OpenD 未连接"}
        req: List[str] = []
        u_code = normalize_underlying_code(underlying) if underlying else ""
        proxy = INDEX_SPOT_PROXY.get(u_code)
        if u_code in INDEX_OPTION_ROOT:
            # 指数不支持快照 (整批会失败)，改为请求代理 ETF
            u_code = proxy[0] if proxy else ""
        if u_code:
            req.append(u_code)
        for c in codes:
            c = c.strip().upper()
            if c and c not in req:
                req.append(c)
        req = req[:60]
        if not req:
            return {"ok": True, "quotes": {}}
        ok_rate, wait_sec = self._snap_limiter.try_acquire()
        if not ok_rate:
            return {"ok": False, "throttled": True, "retry_after": wait_sec, "error": f"快照频控，{wait_sec}s 后重试"}
        ret, df = self.quote_ctx.get_market_snapshot(req)
        if ret != RET_OK:
            return {"ok": False, "error": str(df)}
        quotes: Dict[str, Any] = {}
        result: Dict[str, Any] = {"ok": True, "quotes": quotes, "ts": time.time()}
        for _, r in df.iterrows():
            info = self._parse_snapshot_row(r)
            if info["code"] == u_code:
                spot, prev_c = info["last"], info["prev_close"]
                result["spot"] = spot
                result["chg"] = round(spot - prev_c, 3) if spot > 0 and prev_c > 0 else 0.0
                result["chg_pct"] = round((spot - prev_c) / prev_c * 100, 2) if spot > 0 and prev_c > 0 else 0.0
                if proxy and spot > 0:
                    result["spot"] = round(spot * proxy[1], 2)
                    result["chg"] = round(result["chg"] * proxy[1], 2)
                    result["spot_note"] = f"估算现价 ({proxy[0][3:]}×{proxy[1]:g})"
            else:
                quotes[info["code"]] = info
        return result

    def _underlying_spot(self, u_code: str) -> Tuple[float, float, float, str]:
        """标的现价 / 涨跌 / 涨跌幅 / 说明；指数无现价时用代理 ETF × 倍数估算"""
        note = ""
        target, mult = u_code, 1.0
        if u_code in INDEX_OPTION_ROOT:
            if u_code not in INDEX_SPOT_PROXY:
                return 0.0, 0.0, 0.0, ""
            target, mult = INDEX_SPOT_PROXY[u_code]
            note = f"估算现价 ({target[3:]}×{mult:g})"
        self._snap_limiter.try_acquire()
        ret_s, df_s = self.quote_ctx.get_market_snapshot([target])
        if ret_s != RET_OK or len(df_s) == 0:
            return 0.0, 0.0, 0.0, ""
        srow = df_s.iloc[0]
        spot = num(srow.get("last_price"))
        prev_c = num(srow.get("prev_close_price"))
        chg = round(spot - prev_c, 3) if spot > 0 and prev_c > 0 else 0.0
        chg_pct = round(chg / prev_c * 100, 2) if spot > 0 and prev_c > 0 else 0.0
        return round(spot * mult, 2), round(chg * mult, 2), chg_pct, note


BRIDGE = MoomooOptionBridge()


class DeskRequestHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC_DIR), **kwargs)

    def log_message(self, format: str, *args) -> None:
        return

    # 所有响应 (含静态 html/js/css) 统一禁用缓存，避免浏览器加载旧版前端脚本
    def send_header(self, keyword: str, value: str) -> None:
        if keyword.lower() == "cache-control":
            self._cache_header_sent = True
        super().send_header(keyword, value)

    def end_headers(self) -> None:
        if not getattr(self, "_cache_header_sent", False):
            super().send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
            super().send_header("Pragma", "no-cache")
            super().send_header("Expires", "0")
        self._cache_header_sent = False
        super().end_headers()

    def send_head(self):
        # 禁用 If-Modified-Since 304 协商，始终返回最新静态文件
        if "If-Modified-Since" in self.headers:
            del self.headers["If-Modified-Since"]
        return super().send_head()

    # 这些接口无论成败都附带最新挂单状态 (book)，前端据此立即刷新或回滚
    BOOK_PATHS = {"/api/place_order", "/api/chart_order", "/api/place_bracket", "/api/arm_local_stop", "/api/sl_breakeven", "/api/exit_opts",
                  "/api/update_entry_bracket", "/api/modify_order", "/api/cancel_order", "/api/flatten", "/api/sync"}

    def _send_json(self, data: Dict[str, Any], status: int = 200) -> None:
        if self.command == "POST" and self.path.split("?")[0] in self.BOOK_PATHS:
            data = {**data, "book": BRIDGE.book_state()}
        if data.get("risk_locked"):
            status = 403  # 风控熔断拦截新开仓
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> Dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8")
        return json.loads(raw) if raw else {}

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/api/state":
            body = BRIDGE.snapshot_json().encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/api/diag":
            self._send_json(BRIDGE.run_diagnostics())
            return

        if path == "/api/stream":
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()

            last_ver = -1
            cursor: Dict[str, Tuple[int, int]] = {}
            try:
                while True:
                    cur_ver = BRIDGE.state.version
                    if cur_ver != last_ver:
                        last_ver = cur_ver
                        msg = f"data: {BRIDGE.snapshot_json(cursor)}\n\n".encode("utf-8")
                        self.wfile.write(msg)
                        self.wfile.flush()
                    time.sleep(0.1)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                return

        if path == "/api/order_history":
            self._send_json(BRIDGE.get_order_history(int(qs.get("days", ["7"])[0] or 7)))
            return

        if path == "/api/option_quotes":
            codes = [c for c in qs.get("codes", [""])[0].split(",") if c]
            self._send_json(BRIDGE.get_option_quotes(codes, qs.get("underlying", [""])[0]))
            return

        if path == "/api/option_chain":
            underlying = qs.get("underlying", [config.DEFAULT_UNDERLYING])[0]
            expiry = qs.get("expiry", [""])[0]
            res = BRIDGE.get_t_option_chain(underlying=underlying, expiry=expiry, strike_range=qs.get("strike_range", [DEFAULT_STRIKE_RANGE])[0],
                                            lotto=qs.get("lotto", [""])[0] == "1")
            self._send_json(res)
            return

        return super().do_GET()

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        try:
            body = self._read_json_body()
        except Exception as exc:
            self._send_json({"ok": False, "error": f"JSON 解析错误: {exc}"}, status=400)
            return

        # 页面显示的账户环境与后端不一致时拒绝 (如另一标签页刚切换过实盘)
        expect_env = body.get("expect_env")
        if expect_env and expect_env != BRIDGE.state.trd_env:
            self._send_json({"ok": False, "error": f"账户环境已变为 {BRIDGE.state.trd_env}，指令未执行"})
            return

        if path == "/api/set_long_only":
            if not isinstance(body.get("enabled"), bool):
                self._send_json({"ok": False, "error": "enabled 必须为布尔值"})
                return
            self._send_json(BRIDGE.set_long_only(body["enabled"]))
            return

        if path == "/api/chart_order":
            try:
                args = dict(
                    code=str(body["code"]), side=str(body["side"]), qty=int(body["qty"]),
                    price_mode=str(body["price_mode"]),
                    custom_price=None if body.get("custom_price") is None else float(body["custom_price"]),
                    order_type=str(body.get("order_type", "NORMAL")), intent=str(body.get("intent", "")),
                    expect_env=str(body["expect_env"]), release_tp=body.get("release_tp") is True,
                )
            except (KeyError, TypeError, ValueError) as exc:
                self._send_json({"ok": False, "error": f"图内下单参数无效: {exc}"})
                return
            self._send_json(BRIDGE.place_chart_order(**args))
            return

        if path == "/api/switch_env":
            res = BRIDGE.switch_trd_env(
                target_env=str(body.get("trd_env", "SIMULATE")),
                unlock_pwd=str(body.get("unlock_pwd", "")),
            )
            self._send_json(res)
            return

        if path == "/api/unlock_trade":
            res = BRIDGE.unlock_trade(password=str(body.get("password", "")))
            self._send_json(res)
            return

        if path == "/api/set_layout":
            res = BRIDGE.set_layout(
                view_count=body.get("view_count"),
                focused_pane=body.get("focused_pane"),
            )
            self._send_json(res)
            return

        if path == "/api/set_pane_contract":
            res = BRIDGE.set_pane_contract(
                pane=int(body.get("pane", BRIDGE.state.focused_pane)),
                new_code=str(body.get("code", "")),
            )
            self._send_json(res)
            return

        if path == "/api/update_entry_bracket":
            tp = body.get("tp_price")
            sl = body.get("sl_price")
            res = BRIDGE.update_entry_bracket(
                order_id=str(body.get("order_id", "")),
                tp_price=None if tp is None else float(tp),
                sl_price=None if sl is None else float(sl),
                tp2_price=None if body.get("tp2_price") is None else float(body["tp2_price"]),
                tp1_ratio=body.get("tp1_ratio"),
            )
            self._send_json(res)
            return

        if path == "/api/set_pane_ktype":
            res = BRIDGE.set_pane_ktype(
                pane=int(body.get("pane", BRIDGE.state.focused_pane)),
                ktype=str(body.get("ktype", DEFAULT_KTYPE)),
            )
            self._send_json(res)
            return

        if path == "/api/place_order":
            focused = BRIDGE.state.focused_pane
            default_code = BRIDGE.state.pane_codes[focused] if focused < len(BRIDGE.state.pane_codes) else ""
            res = BRIDGE.place_order(
                code=str(body.get("code") or default_code),
                side=str(body.get("side", "BUY")),
                qty=int(body.get("qty", config.DEFAULT_QTY)),
                price_mode=str(body.get("price_mode", "MID")),
                custom_price=body.get("custom_price"),
                order_type_str=str(body.get("order_type", "NORMAL")),
                aux_price=body.get("aux_price"),
                time_in_force_str=str(body.get("time_in_force", "DAY")),
                fill_outside_rth=bool(body.get("fill_outside_rth", False)),
                tp_price=body.get("tp_price"),
                sl_price=body.get("sl_price"),
                tp_pct=body.get("tp_pct"),
                sl_pct=body.get("sl_pct"),
                tp2_price=body.get("tp2_price"),
                tp1_ratio=body.get("tp1_ratio"),
                remark=str(body.get("remark", "DESK_ORDER")),
            )
            self._send_json(res)
            return

        if path == "/api/indicators":
            key = f"{str(body.get('code', '')).strip().upper()}|{body.get('ktype', '1m')}"
            with BRIDGE._lock:
                bars = [dict(b) for b in BRIDGE.state.bars.get(key, [])]
            try:
                res = indicators.compute_all(bars, body.get("ideal") or {}, body.get("wtx") or {}, body.get("esrsi") or {})
                res.update({"ok": True, "key": key, "n": len(bars)})
            except Exception as exc:
                log.exception("指标计算失败")
                res = {"ok": False, "error": f"指标计算失败: {exc}"}
            return self._send_json(res)
        if path == "/api/arm_local_stop":
            return self._send_json(BRIDGE.arm_local_stop(str(body.get("code", "")), float(body.get("trigger", 0) or 0),
                                                         bool(body.get("reject_crossed"))))
        if path == "/api/sl_breakeven":
            return self._send_json(BRIDGE.move_stop_breakeven(str(body.get("code", ""))))
        if path == "/api/exit_opts":
            return self._send_json(BRIDGE.set_exit_opts(body))
        if path == "/api/default_pair":
            return self._send_json(BRIDGE.ensure_default_pair(body.get("mode", "PRICE"), num(body.get("lo"), 0.8),
                                                              num(body.get("hi"), 1.2), body.get("force") is True,
                                                              str(body.get("underlying") or ""), num(body.get("fb_mid"), 0.0), int(num(body.get("req_id"), 0))))
        if path == "/api/risk_settings":
            return self._send_json(BRIDGE.risk_set_settings(str(body.get("env") or BRIDGE.state.trd_env), body.get("settings") or {}))
        if path == "/api/fee_settings":
            return self._send_json(BRIDGE.fee_set(body.get("region"), body.get("params"), body.get("reset") is True))
        if path == "/api/guard_settings":
            return self._send_json(BRIDGE.guard_set(body.get("settings") or {}))
        if path == "/api/cooldown_skip":
            return self._send_json(BRIDGE.cooldown_skip())
        if path == "/api/fee_verify":
            return self._send_json(BRIDGE.fee_verify_tick(force=True))
        if path == "/api/risk_calibrate":
            return self._send_json(BRIDGE.risk_calibrate(body.get("value")))
        if path == "/api/risk_unlock":
            return self._send_json(BRIDGE.risk_unlock(str(body.get("confirm", "")), body.get("reeval") is True))
        if path == "/api/lotto_mode":
            return self._send_json(BRIDGE.lotto_set(body))
        if path == "/api/lotto_load":
            return self._send_json(BRIDGE.lotto_load(force=True))
        if path == "/api/place_bracket":
            focused = BRIDGE.state.focused_pane
            default_code = BRIDGE.state.pane_codes[focused] if focused < len(BRIDGE.state.pane_codes) else ""
            res = BRIDGE.place_bracket_protection(
                code=str(body.get("code") or default_code),
                tp_pct=float(body.get("tp_pct", 0.0)),
                sl_pct=float(body.get("sl_pct", 0.0)),
                tp_price_override=float(body.get("tp_price", 0.0)),
                sl_price_override=float(body.get("sl_price", 0.0)),
                tp2_price=float(body.get("tp2_price") or 0.0),
                tp1_ratio=body.get("tp1_ratio"),
            )
            self._send_json(res)
            return

        if path == "/api/modify_order":
            res = BRIDGE.modify_order_price(
                order_id=str(body.get("order_id", "")),
                new_price=float(body.get("new_price", 0.0)),
            )
            self._send_json(res)
            return

        if path == "/api/cancel_order":
            res = BRIDGE.cancel_order(order_id=str(body.get("order_id", "")))
            self._send_json(res)
            return

        if path == "/api/flatten":
            focused = BRIDGE.state.focused_pane
            default_code = BRIDGE.state.pane_codes[focused] if focused < len(BRIDGE.state.pane_codes) else ""
            res = BRIDGE.flatten_contract(code=str(body.get("code") or default_code))
            self._send_json(res)
            return

        if path == "/api/sync":
            BRIDGE.sync_account_state()
            self._send_json({"ok": True, "message": "已同步账户持仓与订单"})
            return

        self._send_json({"ok": False, "error": "未知接口"}, status=404)


def main() -> None:
    if not MOOMOO_AVAILABLE:
        log.error("未检测到 moomoo-api (%s)，请执行: %s -m pip install moomoo-api", MOOMOO_IMPORT_ERR, sys.executable)
        sys.exit(1)
    log.info("Python: %s", sys.executable)
    ThreadingHTTPServer.allow_reuse_address = False  # Windows 下防止与旧进程同时绑定同一端口
    try:
        server = ThreadingHTTPServer((config.WEB_HOST, config.WEB_PORT), DeskRequestHandler)
    except OSError as exc:
        log.error("端口 %s 已被占用 (可能有旧的 server.py 未退出): %s", config.WEB_PORT, exc)
        sys.exit(1)
    server.daemon_threads = True
    # 网页先起，OpenD 连接/默认 ATM 合约选取放到后台，避免阻塞页面加载
    threading.Thread(target=BRIDGE.start, name="opend-connect", daemon=True).start()
    url = f"http://{config.WEB_HOST}:{config.WEB_PORT}"
    log.info("==========================================================")
    log.info("  Moomoo 多窗口期权图表交易执行台已启动!")
    log.info("  浏览器访问: %s", url)
    log.info("  默认交易环境: %s (页面顶部支持实时切换实盘/模拟盘)", BRIDGE.state.trd_env)
    log.info("==========================================================")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log.info("正在关闭服务并释放 OpenD 订阅...")
    finally:
        BRIDGE.stop()
        server.server_close()


if __name__ == "__main__":
    main()

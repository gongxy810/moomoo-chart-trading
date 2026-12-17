"""实盘防暴涨暴跌「拉爆」执行引擎的纯函数部分 (无 IO，便于测试)。server.py 负责接线。"""
import math
from typing import Any, Callable, Dict, Optional, Tuple

GUARD_DEFAULTS: Dict[str, Any] = {
    # 开仓前 3 道护栏
    "risk_per_trade_on": False, "max_risk_usd": 150.0, "risk_block": False,
    "spread_on": True, "spread_etf_pct": 8.0, "spread_idx_pct": 10.0, "spread_lotto_pct": 18.0,
    "fat_on": True, "max_notional_usd": 1500.0, "max_notional_pct": 20.0,
    # 防插针 + 三段追单
    "ladder_on": True, "max_slip_pct": 8.0, "step1_etf": 0.02, "step1_idx": 0.10, "step2_etf": 0.05, "step2_idx": 0.25,
    "hop2_ms": 800, "hop3_ms": 1800,
    "confirm_n": 2, "confirm_ms": 500, "glitch_spread_pct": 25.0, "stale_sec": 3.0, "buffer_sec": 1.5, "bypass_pct": 12.0,
    # Runner 三阶段
    "breath_pct": 6.0, "breath_min": 0.06, "breath_min_idx": 0.30, "trail_act_min_pct": 25.0, "trail_act_extra_pct": 10.0, "trail_step_ticks": 2,
    # 看门狗 / 原生止损
    "watchdog_on": True, "mute": False, "webhook_url": "", "native_stop": True,
    # 纪律锁
    "no_widen": True, "cooldown_loss_sec": 60, "cooldown_win_sec": 15,
}
_BOOLS = {k for k, v in GUARD_DEFAULTS.items() if isinstance(v, bool)}
_RANGES = {
    "max_risk_usd": (1, 1e6), "spread_etf_pct": (0.5, 100), "spread_idx_pct": (0.5, 100), "spread_lotto_pct": (0.5, 100),
    "max_notional_usd": (0, 1e7), "max_notional_pct": (0, 100), "max_slip_pct": (0.5, 50), "step1_etf": (0.01, 5), "step1_idx": (0.01, 50),
    "step2_etf": (0.01, 5), "step2_idx": (0.01, 50), "hop2_ms": (100, 10000), "hop3_ms": (200, 20000), "confirm_n": (1, 10),
    "confirm_ms": (0, 5000), "glitch_spread_pct": (5, 100), "stale_sec": (1, 60), "buffer_sec": (0, 10), "bypass_pct": (3, 90),
    "breath_pct": (0, 50), "breath_min": (0, 50), "breath_min_idx": (0, 100), "trail_act_min_pct": (1, 500), "trail_act_extra_pct": (0, 500),
    "trail_step_ticks": (1, 20), "cooldown_loss_sec": (0, 3600), "cooldown_win_sec": (0, 3600),
}


def clean_guard(raw: Any, base: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    base = base or GUARD_DEFAULTS
    out: Dict[str, Any] = {}
    for k, d in GUARD_DEFAULTS.items():
        v = raw.get(k, base.get(k, d))
        if k in _BOOLS:
            out[k] = v if isinstance(v, bool) else bool(base.get(k, d))
        elif k == "webhook_url":
            u = str(v or "").strip()
            out[k] = u if u.startswith(("http://", "https://")) and len(u) < 500 else ""
        else:
            try:
                f = float(v)
                lo, hi = _RANGES[k]
                out[k] = max(lo, min(hi, f)) if math.isfinite(f) else base.get(k, d)
            except (TypeError, ValueError):
                out[k] = base.get(k, d)
            if k in ("hop2_ms", "hop3_ms", "confirm_n", "trail_step_ticks", "cooldown_loss_sec", "cooldown_win_sec"):
                out[k] = int(out[k])
    return out


def is_index_code(code: str) -> bool:
    c = str(code or "").upper()
    return any(c.startswith(f"US.{r}") for r in ("SPX", "NDX", "RUT", "VIX", "XSP"))


# ---------------- Runner 三阶段 ----------------
def safe_ceiling(bid: float, g: Dict[str, Any], idx: bool, rt: Callable[[float], float]) -> float:
    """呼吸缓冲: 新止损不得贴近现价。ETF 默认 max($0.06, bid×6%)，指数默认 max($0.30, bid×6%)"""
    min_amt = g["breath_min_idx"] if idx else g["breath_min"]
    return rt(bid - max(min_amt, rt(bid * g["breath_pct"] / 100)))


def plan_be(trigger: float, be: float, bid: float, g: Dict[str, Any], idx: bool, rt: Callable[[float], float]) -> float:
    """TP1 成交后的保本移动: 新 SL = min(含费保本价, safe_ceiling)；不高于现有 SL 则保持 (返回 0)。绝不贴着 TP1 或现价"""
    if bid <= 0 or be <= 0:
        return 0.0
    new = min(be, safe_ceiling(bid, g, idx, rt))
    return new if new > trigger + 1e-9 else 0.0


def trail_activation_price(entry: float, tp1_px: float, g: Dict[str, Any]) -> float:
    """追踪激活线 = Entry × (1 + max(TP1 涨幅% + 10%, 25%))"""
    if entry <= 0:
        return 0.0
    tp1_pct = (tp1_px - entry) / entry * 100 if tp1_px > entry else 0.0
    return entry * (1 + max(tp1_pct + g["trail_act_extra_pct"], g["trail_act_min_pct"]) / 100)


def plan_trail(trigger: float, hwm: float, pct: float, tick: float, g: Dict[str, Any], rt: Callable[[float], float], bid: float) -> float:
    """按高水位与回撤比例算目标 SL；阶梯上移 (至少高于当前 SL N 个 tick)，只升不降，且低于现价"""
    raw = hwm * (1 - pct / 100)
    new = rt(raw)
    if new > raw + 1e-9:
        new = round(new - tick, 2)
    if new >= trigger + g["trail_step_ticks"] * tick - 1e-9 and new < bid:
        return new
    return 0.0


# ---------------- 防插针确认 ----------------
def evaluate_stop(trig: float, q: Dict[str, Any], now: float, st: Dict[str, Any], g: Dict[str, Any], armed_at: float = 0.0) -> Tuple[str, str]:
    """返回 (action, reason)，action ∈ ignore / wait / fire。st 为可变确认状态 {hits, first, last_ts}"""
    bid, ask, last = float(q.get("bid") or 0), float(q.get("ask") or 0), float(q.get("last") or 0)
    ts = float(q.get("_ts") or 0)
    if bid <= 0:
        st.update(hits=0, first=0.0)
        return "ignore", "无买盘 / 无盘口 (bid<=0)"
    if ts and now - ts > g["stale_sec"]:
        st.update(hits=0, first=0.0)
        return "ignore", f"报价陈旧 ({now - ts:.1f}s)"
    if armed_at and now - armed_at < g["buffer_sec"]:
        return "ignore", "刚设置 / 刚成交缓冲期"
    if ask > 0:
        mid = (bid + ask) / 2
        if mid > 0 and (ask - bid) / mid * 100 > g["glitch_spread_pct"]:
            st.update(hits=0, first=0.0)
            return "ignore", f"流动性真空 (点差 {(ask - bid) / mid * 100:.0f}% > {g['glitch_spread_pct']:g}%)"
    hit = bid <= trig or (0 < last <= trig)
    if not hit:
        st.update(hits=0, first=0.0)
        return "ignore", "未触及"
    if bid <= trig * (1 - g["bypass_pct"] / 100):
        return "fire", "极端穿仓直通"
    if st.get("last_ts") != ts or not st.get("hits"):
        st["hits"] = st.get("hits", 0) + 1
        st["last_ts"] = ts
    if not st.get("first"):
        st["first"] = now
    if st["hits"] >= g["confirm_n"] or now - st["first"] >= g["confirm_ms"] / 1000:
        return "fire", "连续确认"
    return "wait", f"等待确认 ({st['hits']}/{g['confirm_n']})"


# ---------------- 三段追单价位 ----------------
def ladder_price(hop: int, bid: float, mid: float, g: Dict[str, Any], idx: bool, rt: Callable[[float], float]) -> Tuple[float, float]:
    """返回 (委托价, 滑点护栏下限)。hop=1: bid-step1；hop=2: 最新 bid-step2；均不低于 floor = mid×(1-max_slip)"""
    floor = rt(mid * (1 - g["max_slip_pct"] / 100)) if mid > 0 else 0.0
    step = g[("step1_" if hop == 1 else "step2_") + ("idx" if idx else "etf")]
    return max(floor, rt(bid - step), 0.01), floor

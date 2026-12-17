"""地区费率引擎 (US / CA / HK)。纯函数，前端 static/app.js 中的 calcOrderFee 与此逐项一致。

单笔委托 (一个 order 的单边买或卖) 计费: 所有子项保留精度后汇总，总额四舍五入至 $0.01。
"""
import math
import re
from typing import Any, Dict, List, Optional

REGIONS = ("US_RESIDENT", "US_NON_RESIDENT", "CA", "HK")
REGION_NAMES = {"US_RESIDENT": "US_RESIDENT — 美国居民 (Moomoo US · 默认)", "US_NON_RESIDENT": "US_NON_RESIDENT — 非美国居民 (Moomoo US)",
                "CA": "CA — 加拿大 (Moomoo CA)", "HK": "HK — 香港 (Futu / Moomoo HK)"}
REGION_ALIAS = {"US": "US_RESIDENT"}


def norm_region(region: Any, default: str = "US_RESIDENT") -> str:
    r = str(region or "").strip().upper()
    r = REGION_ALIAS.get(r, r)
    return r if r in REGIONS else default

_COMMON = {"orf": 0.0122, "occ": 0.025, "cat": 0.0003, "sec_rate": 0.0000206, "sec_min": 0.01, "taf": 0.0}
# CBOE 专有费 (仅 SPX / SPXW，单边每张): 基础费按权利金分档 + 电子成交附加费；cboe_on=0 关闭；round_item=1 逐项取整
_CBOE = {"cboe_on": 1.0, "cboe_lt1": 0.36, "cboe_ge1": 0.45, "cboe_spxw_sur": 0.14, "cboe_spx_sur": 0.21, "round_item": 0.0}
# commission_per_lo / lo_threshold: 单价 <= 阈值时的每张佣金 (HK 权利金 <= $0.10 降为 $0.15/张)
FEE_DEFAULTS: Dict[str, Dict[str, float]] = {
    "US_RESIDENT": {**_COMMON, **_CBOE, "commission_per": 0.0, "commission_per_lo": 0.0, "lo_threshold": 0.10, "commission_min": 0.0,
                    "platform_per": 0.0, "settlement_per": 0.0, "index_contract_per": 0.50, "stock_contract_per": 0.0},
    "US_NON_RESIDENT": {**_COMMON, **_CBOE, "commission_per": 0.65, "commission_per_lo": 0.65, "lo_threshold": 0.10, "commission_min": 1.99,
                        "platform_per": 0.30, "settlement_per": 0.0, "index_contract_per": 0.65, "stock_contract_per": 0.65},
    "CA": {**_COMMON, **_CBOE, "commission_per": 0.65, "commission_per_lo": 0.65, "lo_threshold": 0.10, "commission_min": 1.00,
           "platform_per": 0.0, "settlement_per": 0.0, "index_contract_per": 0.50, "stock_contract_per": 0.0},
    "HK": {**_COMMON, **_CBOE, "commission_per": 0.65, "commission_per_lo": 0.15, "lo_threshold": 0.10, "commission_min": 1.99,
           "platform_per": 0.30, "settlement_per": 0.18, "index_contract_per": 0.0, "stock_contract_per": 0.0},
}
INDEX_ROOTS = {"SPX", "SPXW", "NDX", "NDXP", "VIX", "VIXW", "RUT", "RUTW", "XSP", "XSPW", "DJX", "OEX", "XEO"}
_OPT_RE = re.compile(r"^(?:[A-Z]{2}\.)?\.?\.?([A-Z]+)\d{6}[CP]\d+$")


def r2(x: float) -> float:
    return math.floor(x * 100 + 0.5 + 1e-9) / 100


def is_index_option(code: str) -> bool:
    """SPX / SPXW / NDX / NDXP / VIX / RUT / XSP 等指数期权 (其余为股票 / ETF 期权)"""
    c = str(code or "").strip().upper().replace("US..", "US.")
    m = _OPT_RE.match(c)
    if m:
        return m.group(1) in INDEX_ROOTS
    return c.replace("US.", "").lstrip(".") in INDEX_ROOTS


def option_class(code: str) -> str:
    """SPXW / SPX (标准月度，不含 SPXW) / INDEX (NDX、VIX、RUT 等其他指数期权) / OTHER (股票、ETF 期权)"""
    c = str(code or "").strip().upper().replace("US..", "US.")
    m = _OPT_RE.match(c)
    root = m.group(1) if m else c.replace("US.", "").lstrip(".")
    if root == "SPXW" or (not m and "SPXW" in c):
        return "SPXW"
    if root == "SPX":
        return "SPX"
    return "INDEX" if root in INDEX_ROOTS else "OTHER"


def clean_params(region: str, raw: Optional[Dict[str, Any]]) -> Dict[str, float]:
    base = FEE_DEFAULTS[norm_region(region)]
    out = dict(base)
    if isinstance(raw, dict):
        for k in base:
            try:
                v = float(raw.get(k, base[k]))
                if math.isfinite(v) and 0 <= v <= 10000:
                    out[k] = v
            except (TypeError, ValueError):
                pass
    return out


def calc_order_fee(side: str, qty: float, price: float, code: str = "", region: str = "US_RESIDENT",
                   params: Optional[Dict[str, Any]] = None) -> Dict[str, float]:
    """返回 {total, commission, platform, contract, settlement, regulatory, orf, occ, cat, sec, taf}"""
    p = clean_params(region, params)
    q = max(0.0, float(qty or 0))
    px = max(0.0, float(price or 0))
    zero = {"total": 0.0, "commission": 0.0, "platform": 0.0, "contract": 0.0, "settlement": 0.0, "exchange": 0.0, "regulatory": 0.0,
            "orf": 0.0, "occ": 0.0, "cat": 0.0, "sec": 0.0, "taf": 0.0}
    if q <= 0:
        return zero
    sell = str(side).upper() == "SELL"
    per = p["commission_per"] if px > p["lo_threshold"] else p["commission_per_lo"]
    commission = max(p["commission_min"], per * q) if (per > 0 or p["commission_min"] > 0) else 0.0
    platform = p["platform_per"] * q
    cls = option_class(code)
    contract = (p["index_contract_per"] if cls in ("SPXW", "SPX", "INDEX") else p["stock_contract_per"]) * q
    settlement = p["settlement_per"] * q
    exchange = 0.0
    if cls in ("SPXW", "SPX") and p["cboe_on"] > 0:
        exchange = ((p["cboe_lt1"] if px < 1.0 else p["cboe_ge1"]) + (p["cboe_spxw_sur"] if cls == "SPXW" else p["cboe_spx_sur"])) * q
    orf, occ, cat = p["orf"] * q, p["occ"] * q, p["cat"] * q
    sec = max(p["sec_min"], r2(p["sec_rate"] * px * 100 * q)) if sell else 0.0
    taf = p["taf"] * q if sell else 0.0
    if p["round_item"] > 0:  # 逐项四舍五入至 $0.01 后再汇总
        commission, platform, contract, settlement, exchange, orf, occ, cat, taf = (
            r2(v) for v in (commission, platform, contract, settlement, exchange, orf, occ, cat, taf))
    regulatory = orf + occ + cat + sec + taf
    total = commission + platform + contract + settlement + exchange + regulatory
    return {"total": r2(total), "commission": r2(commission), "platform": r2(platform), "contract": r2(contract),
            "settlement": r2(settlement), "exchange": r2(exchange), "regulatory": r2(regulatory),
            "orf": orf, "occ": occ, "cat": cat, "sec": sec, "taf": taf}


def leg_fee(code: str, total_qty: int, entry: float, leg_qty: int, exit_price: float, region: str = "US_RESIDENT",
            params: Optional[Dict[str, Any]] = None) -> Dict[str, float]:
    """某一腿 (TP1 / TP2 / SL) 的往返分摊费: 买单费按张数占比分摊 + 该腿卖单费。TP1+TP2 分两笔卖出时各自计最低佣金"""
    buy = calc_order_fee("BUY", total_qty, entry, code, region, params)["total"]
    share = buy * (leg_qty / total_qty) if total_qty > 0 else 0.0
    sell = calc_order_fee("SELL", leg_qty, exit_price, code, region, params)["total"]
    gross = (exit_price - entry) * 100 * leg_qty
    fee = share + sell
    base = entry * 100 * leg_qty + share
    net = gross - fee
    return {"gross": gross, "buy_share": share, "sell_fee": sell, "fee": fee, "net": net,
            "net_pct": net / base * 100 if base > 0 else 0.0}


def breakeven_price(code: str, qty: int, avg: float, tick, region: str = "US_RESIDENT", params: Optional[Dict[str, Any]] = None, start: float = 0.0) -> float:
    """含费保本价: 最小合规 tick 价位使 净收益 >= 0。tick(price) 返回该价位的最小报价单位"""
    if avg <= 0 or qty <= 0:
        return 0.0
    px = start if start > 0 else avg
    for _ in range(2000):
        if leg_fee(code, qty, avg, qty, px, region, params)["net"] >= -1e-9:
            return round(px, 2)
        px = round(px + tick(px), 2)
    return round(px, 2)

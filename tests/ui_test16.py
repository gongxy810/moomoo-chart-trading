"""实盘 (REAL) 手续费 / 成交口径测试: order_fee_query 为唯一真源、批量查询、+3s/+15s/+60s 延迟重拉、
dealt_avg_price 盈亏、账户尾号徽章。全部 mock，不连 OpenD、不向任何真实账户发单。"""
import sys, tempfile, time
from pathlib import Path
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
import server as S

TMP = Path(tempfile.mkdtemp())
S.RISK_FILE = TMP / "risk_state.json"  # 不触碰用户真实状态文件
S.PROTECT_FILE = TMP / "protection_state.json"
PASS = 0
CODE = "US.SPY261220C600000"


def ok(cond, msg):
    global PASS
    assert cond, msg
    PASS += 1


def close(a, b, msg, tol=0.0051):
    ok(abs(a - b) <= tol, f"{msg}: {a} != {b}")


class FeeCtx:
    """mock OpenD: 记录每次 order_fee_query 的参数；table 里没有的订单返回 fee_amount=0 (刚成交，尚未结算)"""
    def __init__(self):
        self.calls, self.kw, self.table = [], [], {}

    def order_fee_query(self, order_id_list=None, acc_id=0, trd_env=None):
        self.calls.append(list(order_id_list))
        self.kw.append({"acc_id": acc_id, "trd_env": trd_env})
        rows = []
        for o in order_id_list:
            amt, det = self.table.get(o, (0.0, []))
            rows.append({"order_id": o, "fee_amount": amt, "fee_details": det})
        return S.RET_OK, pd.DataFrame(rows)


def mk_deal(i, oid, side, qty, price, t):
    return {"id": f"deal-{i}", "order_id": oid, "code": CODE, "side": side, "qty": qty, "price": price, "time": t,
            "time_str": S.now_et().strftime("%Y-%m-%d %H:%M:%S")}


def real_bridge():
    S.RISK_FILE.unlink(missing_ok=True)
    b = S.MoomooOptionBridge()
    b.state.trd_env = "REAL"
    b._protect_ready = ""
    b.quote_ctx = None
    ctx = FeeCtx()
    b.trd_ctx = ctx
    b._acc_id_cache = {"REAL": 1002876}
    b._fee_env_seen = "REAL"
    return b, ctx


def backend_tests():
    now = time.time()
    # ---- 1. REAL: API fee_amount / fee_details 直接驱动今日手续费、净盈亏、已平仓净收益 (不被本地 fee_engine 覆盖)
    b, ctx = real_bridge()
    det_b = [("Commission", 0.99), ("Platform Fee", 0.30), ("Option Regulatory Fee", 0.08)]
    det_s = [("Commission", 0.99), ("Platform Fee", 0.30), ("OCC Fee", 0.04), ("SEC Fee", 0.01)]
    ctx.table = {"RB": (1.37, det_b), "RS": (1.34, det_s)}
    b._risk_update("REAL", 10000.0, [mk_deal(1, "RB", "BUY", 2, 1.00, now), mk_deal(2, "RS", "SELL", 2, 1.10, now + 1)])
    rv = b.risk_view()
    est = S.fee_engine.calc_order_fee("BUY", 2, 1.0, CODE, "US_RESIDENT")["total"]
    ok(est < 0.5, f"本地预估远小于 API 实扣 (预估 {est})，足以区分来源")
    ok(rv["fee_pending"] == 2 and rv["total_fees"] == 0 and rv["fee_status"] == "pending", f"成交前 API 未落账: 费 $0 + 标注结算中 {rv['fee_status']} {rv['total_fees']}")
    t = time.time() + 10
    r = b.fee_verify_tick(now=t)
    rv = b.risk_view()
    ok(r["verified"] == 2, f"批量落账 {r}")
    close(rv["total_fees"], 1.37 + 1.34, "今日手续费 = API fee_amount 之和")
    close(rv["gross_pnl"], 20.0, "毛盈亏 = 2 × 0.10 × 100")
    close(rv["net_pnl"], 20.0 - 2.71, "今日净盈亏 = 毛 − API 费")
    close(rv["trades"][-1]["net_pnl"], 20.0 - 2.71, "已平仓净收益 = 毛 − API 费")
    ok(rv["trades"][-1]["fee_verified"] and rv["fee_status"] in ("verified", "warn") and rv["fee_source"] == "API" and rv["fee_pending"] == 0, "来源 = API 实扣")
    raw = {x["code"] + x["side"]: x for x in rv["fee_raw"]}
    ok(raw[CODE + "BUY"]["details"] == [list(x) for x in det_b], "fee_details 原始分项原样保留")
    ok(rv["deal_fees"]["RB"]["source"] == "BROKER_VERIFIED" and abs(rv["deal_fees"]["RB"]["fee"] - 1.37) < 1e-9, "逐单费用来自 API")
    # 本地费率设置变化不影响已落账的实盘账单
    b.fee_set("HK")
    close(b.risk_view()["total_fees"], 2.71, "切换本地地区不改变 API 实扣")
    snap = b.snapshot_json()
    ok('"acc_tail": "2876"' in snap, "snapshot 含当前绑定账户尾号 2876")
    ok(b._acc_tail() == "2876", "_acc_tail 取自实际 acc_id (非列表第一项)")

    # ---- 2. 批量: 一次 order_id_list 查完当日全部已成交订单，不逐单循环; 参数 acc_id / REAL
    b, ctx = real_bridge()
    deals = []
    for i in range(5):
        deals += [mk_deal(2 * i, f"B{i}", "BUY", 1, 1.0, now + i), mk_deal(2 * i + 1, f"S{i}", "SELL", 1, 1.05, now + i + 0.5)]
    b._risk_update("REAL", 10000.0, deals)
    ctx.table = {f"{s}{i}": (1.0, [("Commission", 1.0)]) for i in range(5) for s in "BS"}
    b.fee_verify_tick(now=time.time() + 10)
    ok(len(ctx.calls) == 1 and sorted(ctx.calls[0]) == sorted(f"{s}{i}" for i in range(5) for s in "BS"), f"10 单仅 1 次批量调用 {len(ctx.calls)}")
    ok(ctx.kw[0]["acc_id"] == 1002876 and ctx.kw[0]["trd_env"] == S.TrdEnv.REAL, f"acc_id / trd_env=REAL {ctx.kw[0]}")
    n = len(ctx.calls)
    b.fee_verify_tick(now=time.time() + 100)
    ok(len(ctx.calls) == n, "全部落账后不再重复请求")
    # 手动刷新: 当日全部已成交订单合并为一次 (含已落账)，且遵守冷却
    b._fee_last_call = 0
    b.fee_verify_tick(force=True, now=time.time() + 200)
    ok(len(ctx.calls) == n + 1 and len(ctx.calls[-1]) == 10, "手动刷新 = 单次批量 10 单")
    r = b.fee_verify_tick(force=True, now=time.time() + 201)
    ok(r.get("throttled") and len(ctx.calls) == n + 1, "手动刷新受 >=4s 冷却保护 (OpenD 30s/10 次)")

    # ---- 3. 刚成交返回 0 → API 结算中 (不估算) → +15s 重拉更新
    b, ctx = real_bridge()
    b._risk_update("REAL", 10000.0, [mk_deal(1, "NB", "BUY", 1, 2.0, now), mk_deal(2, "NS", "SELL", 1, 2.5, now + 1)])
    day = b._risk_day("REAL")[1]
    F0 = now + 1000
    for e in day["order_fees"].values():
        e.update(first_seen=F0, next_try=F0 + 3)
    b.fee_verify_tick(now=F0 + 1)
    ok(not ctx.calls, "+1s 不查询")
    b.fee_verify_tick(now=F0 + 3.2)  # +3s: API 仍返回 0
    ok(len(ctx.calls) == 1, "+3s 首次重查")
    rv = b.risk_view()
    ok(rv["fee_pending"] == 2 and rv["total_fees"] == 0 and rv["fee_status"] == "pending", "返回 0 → 仍标 API 结算中，费用不用预估冒充")
    close(rv["net_pnl"], 50.0, "结算中: 净 = 毛 (未扣 API 费)，并且界面标注结算中")
    ctx.table = {"NB": (1.40, [("Commission", 1.40)]), "NS": (1.45, [("Commission", 1.45)])}
    b.fee_verify_tick(now=F0 + 8)    # 未到 +15s
    ok(len(ctx.calls) == 1, "+8s 不重复调用")
    b.fee_verify_tick(now=F0 + 15.2)  # +15s: 落账
    ok(len(ctx.calls) == 2, "+15s 二次重查")
    rv = b.risk_view()
    close(rv["total_fees"], 2.85, "+15s 落账后手续费更新")
    close(rv["net_pnl"], 50.0 - 2.85, "+15s 落账后净盈亏更新")
    ok(rv["fee_pending"] == 0, "不再结算中")

    # ---- 4. 盈亏 = dealt_qty × dealt_avg_price，绝不用委托价 price
    b = S.MoomooOptionBridge()
    b.state.trd_env = "SIMULATE"
    t_str = S.now_et().strftime("%Y-%m-%d %H:%M:%S")
    buy = {"order_id": "OB", "code": CODE, "trd_side": "BUY", "order_status": "FILLED_ALL", "qty": 2, "dealt_qty": 2,
           "price": 5.00, "dealt_avg_price": 1.00, "updated_time": t_str, "create_time": t_str}
    sell = {**buy, "order_id": "OS", "trd_side": "SELL", "price": 0.50, "dealt_avg_price": 1.10}
    dB, dS = b._deal_from_order_row(buy), b._deal_from_order_row(sell)
    ok(dB["price"] == 1.00 and dS["price"] == 1.10, f"成交价取 dealt_avg_price，非委托价 {dB['price']} {dS['price']}")
    ok(b._deal_from_order_row({**buy, "dealt_avg_price": 0.0}) is None, "均价未回填 → 不计入盈亏 (不以委托价顶替)")
    b._risk_update("SIMULATE", 10000.0, [dB, dS])
    close(b.risk_view()["gross_pnl"], 20.0, "毛盈亏按 dealt_avg_price × dealt_qty")
    # 部分成交: 仅按已成交张数
    part = {**buy, "order_id": "OP", "qty": 5, "dealt_qty": 3, "dealt_avg_price": 2.00}
    ok(b._deal_from_order_row(part)["qty"] == 3, "部分成交按 dealt_qty")
    print("backend OK")


def ui_tests():
    import ui_test9 as T9
    from playwright.sync_api import sync_playwright
    srv, b = T9.start_server()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    T9.pick(b, "SPY")
    call = b.state.pane_codes[0]
    S.RISK_FILE.unlink(missing_ok=True)
    now = time.time()
    b.state.trd_env = "REAL"
    ctx = FeeCtx()
    b.trd_ctx = ctx
    b._acc_id_cache = {"REAL": 1002876}
    b._fee_env_seen = "REAL"
    b.state.account_info = {"total_assets": 10000.0, "cash": 9000.0, "power": 9000.0}
    ds = [dict(mk_deal(1, "UB", "BUY", 2, 1.0, now), code=call), dict(mk_deal(2, "US", "SELL", 2, 1.1, now + 1), code=call)]
    b._upsert_deals(ds)
    b._risk_update("REAL", 10000.0, ds)
    with sync_playwright() as p:
        br = p.chromium.launch(channel="msedge")
        pg = br.new_page(viewport={"width": 1500, "height": 900})
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.goto(base)
        pg.wait_for_selector("#hud-pair")
        pg.wait_for_function("document.querySelector('#env-badge') && document.querySelector('#env-badge').innerText.includes('REAL')")
        badge = pg.inner_text("#env-badge")
        ok(badge.strip().endswith("REAL · 2876"), f"顶栏徽章 REAL · 尾号 {badge!r}")
        pg.wait_for_function("document.querySelector('#hud-fee-badge').innerText.includes('API 结算中')")
        ok("API 结算中" in pg.inner_text("#hud-fee-badge"), "刚成交: 顶栏标 API 结算中...")
        pg.hover("#hud-pair"); pg.wait_for_selector("#fee-pop:not(.hidden)")
        txt = pg.inner_text("#fee-pop")
        ok("API 结算中" in txt and "order_fee_query" in txt, f"悬停浮层标注来源(结算中) {txt[:80]!r}")
        pg.mouse.move(5, 500)
        # 落账: 顶栏切换为 API 实扣，浮层展示 fee_details 原始分项
        ctx.table = {"UB": (1.37, [("Commission", 0.99), ("Platform Fee", 0.30), ("Option Regulatory Fee", 0.08)]),
                     "US": (1.34, [("Commission", 0.99), ("Platform Fee", 0.30), ("OCC Fee", 0.05)])}
        b._fee_last_call = 0
        r = pg.evaluate("verifyFees()")
        ok(r.get("queried") == 2, f"前端「刷新实扣手续费」触发批量重查 {r}")
        pg.wait_for_function("document.querySelector('#hud-fee-badge').innerText.includes('API 实扣')")
        ok("$2.71" in pg.inner_text("#hud-fee-badge"), f"顶栏今日手续费=API 实扣 {pg.inner_text('#hud-fee-badge')!r}")
        pg.hover("#hud-pair"); pg.wait_for_selector("#fee-pop:not(.hidden)")
        txt = pg.inner_text("#fee-pop")
        ok("API 实扣" in txt and "Commission $0.99" in txt and "Platform Fee $0.30" in txt and "OCC Fee $0.05" in txt, "浮层展示 API fee_details 原始分项")
        ok("刷新实扣手续费" in txt, "浮层提供手动刷新")
        pg.mouse.move(5, 500)
        net = pg.inner_text("#hud-pnl-badge")
        ok("$17.29" in net, f"顶栏今日净盈亏 = 毛 $20 − API $2.71 {net!r}")
        # 模拟盘回退: 徽章 / 来源标注
        b.state.trd_env = "SIMULATE"
        with b._lock:
            b._bump("env")
        pg.wait_for_function("document.querySelector('#env-badge').innerText.includes('PAPER')", timeout=15000)
        ok("REAL" not in pg.inner_text("#env-badge"), "模拟盘徽章不含 REAL 尾号")
        ok(not errs, errs)
        br.close()
    print("ui OK")


if __name__ == "__main__":
    backend_tests()
    ui_tests()
    print(f"ui_test16: {PASS} checks passed")

"""地区费率引擎 / 净收益重算 / 实盘费用复验 / 净收益与手续费拆分展示 测试 (全部 mock，不连 OpenD、不发真实订单)"""
import sys, tempfile, threading, time, json, itertools
from pathlib import Path
from http.server import ThreadingHTTPServer
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
import server as S
import fee_engine as F

TMP = Path(tempfile.mkdtemp())
S.RISK_FILE = TMP / "risk_state.json"  # 绝不触碰用户真实的状态文件
S.PROTECT_FILE = TMP / "protection_state.json"

PASS = 0


def ok(cond, msg):
    global PASS
    assert cond, msg
    PASS += 1


def close(a, b, msg, tol=0.0051):
    ok(abs(a - b) <= tol, f"{msg}: {a} != {b}")


# ---------------- (1) 三地费率公式 ----------------
def formulas():
    f = F.calc_order_fee
    # US: SPY 0 佣金；regulatory 4 张买 = 0.0488+0.1+0.0012 = 0.15
    close(f("BUY", 4, 1.15, "US.SPY261220C600000", "US_RESIDENT")["total"], 0.15, "US SPY 买4")
    close(f("SELL", 4, 1.15, "US.SPY261220C600000", "US_RESIDENT")["total"], 0.16, "US SPY 卖4 (含 SEC 最低 0.01)")
    close(f("BUY", 1, 10, "US.SPXW261220C6000000", "US_RESIDENT")["total"], 1.13, "US SPXW 买1@10 = 0.50 + 0.0375 + CBOE 0.59")
    ok(F.calc_order_fee("BUY", 1, 1, "US.SPY261220C600000", "US_RESIDENT")["contract"] == 0, "US ETF 合约费 0")
    ok(F.calc_order_fee("BUY", 1, 10, "US.SPXW261220C6000000", "US_RESIDENT")["contract"] == 0.5, "US 指数合约费 0.5/张")
    # SEC 大额: 0.0000206*price*100*qty
    close(f("SELL", 10, 20, "US.SPY261220C600000", "US_RESIDENT")["regulatory"], 0.375 + round(0.0000206 * 20 * 100 * 10, 2), "SEC 卖单")
    # CA: 每张 0.65，每单最低 1.00
    close(f("BUY", 1, 1.0, "US.SPY261220C600000", "CA")["commission"], 1.0, "CA 最低 1.00")
    close(f("BUY", 4, 1.0, "US.SPY261220C600000", "CA")["commission"], 2.6, "CA 4张 2.60")
    close(f("BUY", 1, 10, "US.SPXW261220C6000000", "CA")["total"], 1.0 + 0.5 + 0.0375 + 0.59, "CA 指数 (含 CBOE 0.59)")
    # HK
    h1 = f("BUY", 1, 1.0, "US.SPY261220C600000", "HK")
    close(h1["commission"], 1.99, "HK 最低 1.99"); close(h1["platform"], 0.30, "HK 平台费"); close(h1["settlement"], 0.18, "HK 交收费")
    close(h1["total"], 1.99 + 0.30 + 0.18 + 0.0375, "HK 买1")
    close(f("BUY", 4, 1.0, "US.SPY261220C600000", "HK")["commission"], 2.6, "HK 4张 > 最低")
    close(f("BUY", 20, 0.05, "US.SPY261220C600000", "HK")["commission"], 3.0, "HK 权利金<=0.10 → 0.15/张 (20张=3.00)")
    close(f("BUY", 20, 0.50, "US.SPY261220C600000", "HK")["commission"], 13.0, "HK 权利金>0.10 → 0.65/张 (20张=13.00)")
    # 4 张 = TP1(3) + TP2(1): TP1 / TP2 各自计最低佣金
    for region in ("US_RESIDENT", "US_NON_RESIDENT", "CA", "HK"):
        code = "US.SPY261220C600000"
        buy = f("BUY", 4, 1.0, code, region)["total"]
        t1 = F.leg_fee(code, 4, 1.0, 3, 1.5, region)
        t2 = F.leg_fee(code, 4, 1.0, 1, 2.0, region)
        sl = F.leg_fee(code, 4, 1.0, 4, 0.8, region)
        close(t1["fee"], buy * 3 / 4 + f("SELL", 3, 1.5, code, region)["total"], f"{region} TP1 费")
        close(t2["fee"], buy * 1 / 4 + f("SELL", 1, 2.0, code, region)["total"], f"{region} TP2 费")
        close(sl["fee"], buy + f("SELL", 4, 0.8, code, region)["total"], f"{region} SL 费")
        close(t1["net"], 150 - t1["fee"], f"{region} TP1 净")
    # HK 单张最低佣金使 TP2 1 张的费用显著高于按比例摊
    ok(F.leg_fee("US.SPY261220C600000", 4, 1.0, 1, 1.02, "HK")["net"] < 0, "HK 1 张 +0.02 扣费后净亏")
    # 指数识别
    for c in ("US.SPXW261220C6000000", "US.SPX261220C6000000", "US.NDX261220C20000000", "US.NDXP261220P20000000", "US.VIX261220C20000", "US.RUT261220C2000000", "US.XSP261220C600000"):
        ok(F.is_index_option(c), c)
    for c in ("US.SPY261220C600000", "US.QQQ261220C500000", "US.IWM261220C220000", "US.TSLA261220C300000"):
        ok(not F.is_index_option(c), c)
    # 含费保本价
    be = F.breakeven_price("US.SPY261220C600000", 4, 1.18, lambda p: 0.01, "US", None, 1.18)
    ok(1.18 <= be <= 1.19, f"US 保本 {be}")
    be_hk = F.breakeven_price("US.SPY261220C600000", 1, 1.0, lambda p: 0.01, "HK", None, 1.0)
    ok(be_hk >= 1.0 + 4.0 / 100 - 0.01, f"HK 保本上移覆盖最低佣金 {be_hk}")
    print("formulas OK")


# ---------------- (3) 实盘复验 / 缓存 / 冷却 / 倒推重算 ----------------
class FeeCtx:
    def __init__(self):
        self.calls = []
        self.table = {}
        self.fail = None

    def order_fee_query(self, order_id_list=None, trd_env=None, acc_id=0):
        self.calls.append(list(order_id_list))
        if self.fail:
            raise RuntimeError(self.fail)
        rows = [{"order_id": o, "fee_amount": self.table.get(o, 0.0), "fee_details": [("Commission", self.table.get(o, 0.0) * 0.5), ("Platform Fee", self.table.get(o, 0.0) * 0.5)]} for o in order_id_list]
        return S.RET_OK, pd.DataFrame(rows)


def mk_deal(i, oid, code, side, qty, price, t):
    ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t))
    return {"id": f"deal-{i}", "order_id": oid, "code": code, "side": side, "qty": qty, "price": price, "time": t, "time_str": ts}


def fresh_bridge(env="SIMULATE", keep=False):
    if not keep:
        S.RISK_FILE.unlink(missing_ok=True)
    b = S.MoomooOptionBridge()
    b.state.trd_env = env
    b._protect_ready = ""
    b.quote_ctx = None
    return b


def risk_tests():
    code = "US.SPY261220C600000"
    # --- SIMULATE: 默认 US；切地区即时重算
    b = fresh_bridge()
    ok(b.fee_view()["region"] == "US_RESIDENT", "默认地区 US")
    now = time.time()
    today = S.now_et().strftime("%Y-%m-%d")
    et_now = S.now_et().timestamp()
    deals = [mk_deal(1, "B1", code, "BUY", 4, 1.00, now), mk_deal(2, "S1", code, "SELL", 4, 1.05, now + 1)]
    for d in deals:
        d["time_str"] = S.now_et().strftime("%Y-%m-%d %H:%M:%S")
    b._risk_update("SIMULATE", 10000.0, deals)
    rv = b.risk_view()
    close(rv["gross_pnl"], 20.0, "gross +$20")
    close(rv["total_fees"], 0.15 + 0.16, "US 费 = 买.15 + 卖.16")
    close(rv["net_pnl"], 20.0 - 0.31, "net = gross - fees")
    close(rv["daily_pnl"], rv["net_pnl"], "进度条用净收益")
    ok(rv["region"] == "US_RESIDENT", "risk_view 地区")
    b.fee_set("HK")
    rv = b.risk_view()
    ok(rv["region"] == "HK" and rv["total_fees"] > 8, f"切 HK 立即重算 {rv['total_fees']}")
    close(rv["net_pnl"], rv["gross_pnl"] - rv["total_fees"], "HK net")
    b.fee_set("CA")
    close(b.risk_view()["total_fees"], F.calc_order_fee("BUY", 4, 1.0, code, "CA")["total"] + F.calc_order_fee("SELL", 4, 1.05, code, "CA")["total"], "CA 总费")
    ok(json.loads(S.RISK_FILE.read_text(encoding="utf-8"))["fees"]["region"] == "CA", "地区持久化到 risk_state.json")
    b.fee_set("US_RESIDENT", reset=True)

    # --- 模拟盘 Max Loss: 以净口径 (含地区费)，改地区立即影响熔断
    b = fresh_bridge()
    day = b._risk_day("SIMULATE")[1]
    st = b._risk_load()["settings"]["SIMULATE"]
    st.update(max_loss_usd_on=True, max_loss_usd=5.0, max_loss_pct_on=False)
    d2 = [mk_deal(1, "B", code, "BUY", 1, 1.00, now), mk_deal(2, "S", code, "SELL", 1, 0.97, now + 1)]
    for d in d2:
        d["time_str"] = S.now_et().strftime("%Y-%m-%d %H:%M:%S")
    b._risk_update("SIMULATE", 10000.0, d2)
    ok(not b.risk_view()["locked"], "US 下 -3 - 0.09 未触发 Max Loss")
    b.fee_set("HK")
    ok(b.risk_view()["locked"], "切到 HK 后净亏超 $5 → 立即熔断")

    # --- REAL: order_fee_query 复验
    b = fresh_bridge("REAL")
    ctx = FeeCtx()
    b.trd_ctx = ctx
    b._acc_id = lambda: 1
    # 毛利 +$0.50: 买 1 张 @1.00，卖 1 张 @1.005
    d3 = [mk_deal(1, "RB", code, "BUY", 1, 1.00, now), mk_deal(2, "RS", code, "SELL", 1, 1.005, now + 1)]
    for d in d3:
        d["time_str"] = S.now_et().strftime("%Y-%m-%d %H:%M:%S")
    b._risk_update("REAL", 10000.0, d3)
    rv = b.risk_view()
    ok(rv["consecutive_losses"] == 0 and rv["losses"] == 0, "预估费用下该笔为盈利")
    ok(rv["fee_status"] == "pending", "实盘未复验 → pending")
    t0 = time.time()
    b._fee_env_seen = "REAL"  # 已处于实盘 (启动 / 切换时的批量核验另测)
    ctx.table = {"RB": 0.60, "RS": 0.60}
    r = b.fee_verify_tick(now=t0)  # 刚成交不到 2s: 不查询
    ok(r.get("queried") == 0 and not ctx.calls, "成交后 2s 内不查询")
    r = b.fee_verify_tick(now=t0 + 10)
    ok(r["verified"] == 2 and len(ctx.calls) == 1 and set(ctx.calls[0]) == {"RB", "RS"}, f"批量复验 {r}")
    rv = b.risk_view()
    close(rv["total_fees"], 1.20, "实扣覆盖预估")
    ok(rv["net_pnl"] < 0 and rv["trades"][-1]["net_pnl"] < 0 and rv["trades"][-1]["fee_verified"], "净亏 -0.70")
    close(rv["trades"][-1]["net_pnl"], -0.70, "净亏 -0.70")
    ok(rv["consecutive_losses"] == 1 and rv["losses"] == 1, "按扣费后净亏计入连亏")
    ok(rv["fee_status"] == "warn" and any("复验差异" in w for w in rv["fee_warnings"]), "偏差告警")
    ok(rv["fee_verified"] == 2 and rv["fee_orders"] == 2, "已复验计数")
    # 已核验锁定: 不再重复请求；冷却保护
    n = len(ctx.calls)
    b.fee_verify_tick(now=t0 + 11)
    b.fee_verify_tick(now=t0 + 100)
    ok(len(ctx.calls) == n, "已 BROKER_VERIFIED 不再请求")
    # 新订单: +3s / +15s / +60s 三次延迟重查 (相对成交)，冷却 4s；空返回 → 保持「API 结算中」(不估算)，3 次后停止
    d4 = [mk_deal(3, "RB2", code, "BUY", 1, 1.0, now + 2)]
    d4[0]["time_str"] = S.now_et().strftime("%Y-%m-%d %H:%M:%S")
    b._risk_update("REAL", 10000.0, d3 + d4)
    ctx.table = {}
    e = b._risk_day("REAL")[1]["order_fees"]["RB2"]
    F0 = t0 + 200
    e.update(first_seen=F0, next_try=F0 + 3, retry_count=0)
    b._fee_last_call = 0
    c0 = len(ctx.calls)
    b.fee_verify_tick(now=F0 + 1)         # 未到 +3s
    ok(len(ctx.calls) == c0, "成交 +1s 不查询")
    b.fee_verify_tick(now=F0 + 3.1)       # +3s: 第 1 次 (空) → 下次 +15s
    ok(len(ctx.calls) == c0 + 1 and ctx.calls[-1] == ["RB2"], "+3s 重查")
    b.fee_verify_tick(now=F0 + 8)         # 冷却/未到
    ok(len(ctx.calls) == c0 + 1, "未到 +15s 不重复调用")
    b.fee_verify_tick(now=F0 + 15.1)      # +15s: 第 2 次
    b.fee_verify_tick(now=F0 + 30)
    b.fee_verify_tick(now=F0 + 60.1)      # +60s: 第 3 次
    ok(len(ctx.calls) == c0 + 3, f"共 3 次重查 {len(ctx.calls) - c0}")
    b.fee_verify_tick(now=F0 + 400)
    ok(len(ctx.calls) == c0 + 3, "3 次后停止，不死循环")
    e = b._risk_day("REAL")[1]["order_fees"]["RB2"]
    ok(e["fee_source"] == "PENDING_VERIFY" and e["retry_count"] == 3, "未落账保持 API 结算中，不伪装成预估/已结算")
    ok(b._fee_of(e) == 0.0, "结算中的订单不计本地预估")
    rv = b.risk_view()
    ok(rv["fee_pending"] == 1 and rv["fee_status"] == "pending" and rv["fee_source"] == "API", "risk_view 标注结算中")
    # 手动刷新: 全部当日已成交订单合并为一次批量查询
    ctx.table = {"RB": 0.60, "RS": 0.60, "RB2": 0.30}
    n = len(ctx.calls)
    b._fee_last_call = 0
    b.fee_verify_tick(force=True, now=F0 + 500)
    ok(len(ctx.calls) == n + 1 and set(ctx.calls[-1]) == {"RB", "RS", "RB2"}, f"手动刷新单次批量 {ctx.calls[-1]}")
    e = b._risk_day("REAL")[1]["order_fees"]["RB2"]
    ok(e["fee_source"] == "BROKER_VERIFIED" and abs(e["actual_fee"] - 0.30) < 1e-9, "手动刷新后落账")
    # 接口不支持: 优雅降级，不崩溃
    ctx.fail = "order_fee_query not support"
    d5 = [mk_deal(4, "RB3", code, "BUY", 1, 1.0, now + 3)]
    d5[0]["time_str"] = S.now_et().strftime("%Y-%m-%d %H:%M:%S")
    b._risk_update("REAL", 10000.0, d3 + d4 + d5)
    r = b.fee_verify_tick(now=F0 + 700)
    ok(r["ok"] and b._risk_day("REAL")[1]["order_fees"]["RB3"]["fee_source"] == "ESTIMATED", "接口不支持 → ESTIMATED")
    # 模拟盘不调用
    bs = fresh_bridge("SIMULATE"); bs.trd_ctx = ctx
    ok(bs.fee_verify_tick(now=F0)["skipped"], "模拟盘跳过复验")
    # 连亏熔断: 实盘连续 3 笔净亏
    b2 = fresh_bridge("REAL"); c2 = FeeCtx(); b2.trd_ctx = c2; b2._acc_id = lambda: 1
    b2._risk_load()["settings"]["REAL"]["max_consecutive_losses"] = 3
    dl = []
    for i in range(3):
        dl += [mk_deal(10 + 2 * i, f"X{i}B", code, "BUY", 1, 1.0, now + i), mk_deal(11 + 2 * i, f"X{i}S", code, "SELL", 1, 1.005, now + i + 0.5)]
    for d in dl:
        d["time_str"] = S.now_et().strftime("%Y-%m-%d %H:%M:%S")
    b2._risk_update("REAL", 10000.0, dl)
    ok(b2.risk_view()["consecutive_losses"] == 0, "预估下 3 笔均小赚")
    c2.table = {f"X{i}{s}": 0.60 for i in range(3) for s in "BS"}
    b2.fee_verify_tick(now=time.time() + 10)
    rv = b2.risk_view()
    ok(rv["consecutive_losses"] == 3 and rv["locked"], "实扣后连亏 3 笔 → 熔断")
    # 旧版 JSON 平滑升级
    S.RISK_FILE.write_text(json.dumps({"version": 1, "settings": {}, "days": {today: {"SIMULATE": {"start_of_day_equity": 100, "completed_trades": [{"code": code, "net_pnl": -3.0, "loss": True}], "consecutive_losses": 1, "cycles": {}, "done": {}}}}}), encoding="utf-8")
    bo = fresh_bridge(keep=True)
    rv = bo.risk_view()
    ok(rv["region"] == "US_RESIDENT" and rv["consecutive_losses"] == 1 and not list(TMP.glob("*.corrupt-*")), "旧 risk_state.json 平滑升级")
    print("risk OK")


# ---------------- (2)(4) UI ----------------
def ui_tests():
    import ui_test9 as T9
    from playwright.sync_api import sync_playwright
    srv, b = T9.start_server()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    # 先造出几笔成交 (SIMULATE，US 默认)
    T9.pick(b, "SPY")
    call = b.state.pane_codes[0]
    now_s = S.now_et().strftime("%Y-%m-%d %H:%M:%S")
    deals = [mk_deal(1, "UB", call, "BUY", 4, 1.00, time.time()), mk_deal(2, "US", call, "SELL", 4, 1.05, time.time() + 1)]
    for d in deals:
        d["time_str"] = now_s
    b._upsert_deals(deals)
    b._risk_update("SIMULATE", 10000.0, deals)
    put = b.state.pane_codes[1]
    b.state.positions = [
        {"code": put, "name": "p", "qty": 2, "side": "LONG", "cost_price": 1.0, "nominal_price": 1.1, "pl_val": 20.0, "today_pl_val": 20.0, "market_val": 220.0, "pl_ratio": 10.0, "avg_cost": 1.0},
        {"code": call, "name": "c", "qty": 0, "side": "LONG", "cost_price": 0.0, "nominal_price": 0, "pl_val": 20.0, "today_pl_val": 20.0, "market_val": 0, "pl_ratio": 0},
    ]
    b.state.account_info = {"total_assets": 10000.0, "cash": 9000.0, "power": 9000.0}
    b.state.quotes[put] = {"bid": 1.0, "ask": 1.02, "mid": 1.01, "last": 1.01}
    b.state.quotes[call] = {"bid": 1.0, "ask": 1.02, "mid": 1.01, "last": 1.01}
    with sync_playwright() as p:
        br = p.chromium.launch(channel="msedge")
        pg = br.new_page(viewport={"width": 1500, "height": 900})
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.goto(base)
        pg.wait_for_selector("#hud-pair")
        ok(pg.evaluate("feeCfg.region") == "US_RESIDENT", "前端默认地区 US")
        ok("净收益" in pg.inner_text("#hud-pnl-badge") and "手续费" in pg.inner_text("#hud-fee-badge"), "顶栏拆分为净收益 / 手续费双块")
        ok("US_RESIDENT" in pg.inner_text("#hud-fee-badge") and "预估" in pg.inner_text("#hud-fee-badge"), "模拟盘显示 US · 预估")
        us_fee = pg.inner_text("#hud-fee-badge")
        # 悬停对账浮层
        pg.hover("#hud-pair")
        pg.wait_for_selector("#fee-pop:not(.hidden)")
        box = pg.eval_on_selector("#fee-pop", "e => { const r = e.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom, innerWidth, innerHeight]; }")
        ok(box[0] >= 0 and box[1] >= 0 and box[2] <= box[4] and box[3] <= box[5], f"对账浮层不被裁切 {box}")
        txt = pg.inner_text("#fee-pop")
        ok("毛收益" in txt and "总手续费" in txt and "净收益" in txt and "模拟按区计算" in txt and "模拟账户原始净值变动" in txt, "对账浮层内容")
        pg.mouse.move(5, 500)
        # 持仓 (N) 只统计 qty > 0
        ok(pg.inner_text("#pos-count") == "1", "持仓(N)仅统计 qty>0")
        ok("今日已平仓 (1)" in pg.inner_text("#positions-list"), "今日已平仓分组")
        tot = pg.inner_text("#pos-total-pnl")
        ok("今日净收益" in tot and "手续费" in tot and "毛盈亏" in tot, f"持仓区拆分 {tot}")
        # 下单面板预估费 + Exits 净收益
        pg.evaluate("el('qty-input').value = 4; refreshTicketCalculations()")
        pg.wait_for_function("document.querySelector('#fee-est-line').innerText.includes('预估费用(US_RESIDENT)')")
        line_us = pg.inner_text("#fee-est-line")
        tp_us = pg.inner_text("#tp-preview-tag")
        rr_us = pg.inner_text("#rr-ratio-tag")
        ok("净" in tp_us and "费" in tp_us, f"TP 预览含净收益/费 {tp_us}")
        be_us = pg.evaluate("feeBreakeven(focusedCode(), 4, 1.18, 1.18)")
        ok(1.18 <= be_us <= 1.19, f"US 含费 BE {be_us}")
        # JS / Python 一致性
        cases = [(r, s, q, px, c) for r in ("US_RESIDENT", "US_NON_RESIDENT", "CA", "HK") for s in ("BUY", "SELL") for q in (1, 3, 4, 20) for px in (0.05, 0.1, 0.11, 1.15, 12.3) for c in ("US.SPY261220C600000", "US.SPXW261220P6000000", "US.NDXP261220C20000000")]
        js = pg.evaluate("cs => cs.map(([r,s,q,p,c]) => calcOrderFee(s,q,p,c,r).total)", [list(c) for c in cases])
        for c, j in zip(cases, js):
            close(j, F.calc_order_fee(c[1], c[2], c[3], c[4], c[0])["total"], f"JS/Py 一致 {c}", 1e-9)
        # 切换到 CA / HK 即时联动
        seen = {"US_RESIDENT": (us_fee, line_us, tp_us, rr_us)}
        for region in ("CA", "HK"):
            pg.evaluate("openSettings('fee-group')")
            pg.select_option("#fee-region", region)
            pg.wait_for_function(f"feeCfg.region === '{region}'")
            pg.wait_for_function(f"document.querySelector('#fee-est-line').innerText.includes('预估费用({region})')")
            pg.wait_for_function(f"document.querySelector('#hud-fee-badge').innerText.includes('{region}')")
            pg.evaluate("document.getElementById('ct-modal').classList.add('hidden')")
            cur = (pg.inner_text("#hud-fee-badge"), pg.inner_text("#fee-est-line"), pg.inner_text("#tp-preview-tag"), pg.inner_text("#rr-ratio-tag"))
            ok(cur[0] != seen["US_RESIDENT"][0] and cur[1] != seen["US_RESIDENT"][1] and cur[2] != seen["US_RESIDENT"][2], f"{region} 顶栏/下单/Exits 立即重算")
            ok(b.risk_view()["region"] == region, f"{region} 后端同步")
            seen[region] = cur
            lines = pg.evaluate("collectTradeLines(focusedCode()).map(l => l.label)")
            ok(any("净" in (l or "") and "费" in (l or "") for l in lines), f"{region} 图表胶囊含净/费 {lines}")
        ok(seen["HK"][3] != seen["US_RESIDENT"][3] or "⚠" in seen["HK"][3], "HK 盈亏比按净口径变化")
        # HK 小单: TP 扣费后净亏警告
        pg.evaluate("el('qty-input').value = 1; refreshTicketCalculations()")
        pg.evaluate("document.getElementById('tp-val-input').value = '1'; document.getElementById('tp-val-input').dispatchEvent(new Event('input', {bubbles:true})); refreshTicketCalculations()")
        ok("⚠ 扣费后净亏" in pg.inner_text("#tp-preview-tag") or "⚠" in pg.inner_text("#rr-ratio-tag"), "HK 1 张小盈利扣费后净亏警告")
        # 主题: 浅色 / 深色下顶栏拆分块可读 (对比度: 前景与背景不同)
        for mode in ("light", "dark"):
            pg.evaluate(f"document.documentElement.dataset.theme = '{mode}'")
            cc = pg.evaluate("""() => { const a = getComputedStyle(document.querySelector('#hud-fee-badge > span')).color, b = getComputedStyle(document.querySelector('#hud-fee-badge')).backgroundColor; return [a, b]; }""")
            ok(cc[0] != cc[1], f"{mode} 对比度 {cc}")
            pg.hover("#hud-pair"); pg.wait_for_selector("#fee-pop:not(.hidden)")
            box = pg.eval_on_selector("#fee-pop", "e => { const r = e.getBoundingClientRect(); return [r.right, r.bottom, innerWidth, innerHeight]; }")
            ok(box[0] <= box[2] and box[1] <= box[3], f"{mode} 浮层无裁切")
            pg.mouse.move(5, 500); pg.wait_for_selector("#fee-pop.hidden", state="attached")
        # 四档地区 + 取整开关 + 旧 US 本地配置迁移 + 券商明细展示
        ok(pg.evaluate("[...document.querySelectorAll('#fee-region option')].map(o=>o.value).join()") == "US_RESIDENT,US_NON_RESIDENT,CA,HK", "地区下拉 4 档")
        ok(pg.evaluate("document.querySelectorAll('#fee-p-round_item option').length") == 2 and pg.evaluate("feeRegionNorm('US')") == "US_RESIDENT", "取整开关 + US 迁移")
        jsf = pg.evaluate("[0,1].map(r=>calcOrderFee('SELL',10,2,'US.SPXW261220C6000000','US_RESIDENT',{...feeP('US_RESIDENT'),round_item:r}).total)")
        pyf = [F.calc_order_fee("SELL", 10, 2, "US.SPXW261220C6000000", "US_RESIDENT", {"round_item": r})["total"] for r in (0, 1)]
        ok(jsf == pyf, f"JS/PY 取整一致 {jsf} {pyf}")
        html = pg.evaluate("rawFeeHtml({fee_raw:[{code:'US.SPY',side:'BUY',qty:1,actual:0.6,est:0.04,details:[['Commission',0.5],['Exchange Fee',0.1]]}]})")
        ok("Commission $0.50" in html and "Exchange Fee $0.10" in html, "券商原始明细展示")
        ok(not errs, errs)
        br.close()
    print("ui OK")


# ---------------- (5) 四档方案 / CBOE 分档 / 取整 / 旧配置迁移 / 对账明细 ----------------
def calib_tests():
    f = F.calc_order_fee
    R = "US_RESIDENT"
    spy, spxw, spx = "US.SPY261220C600000", "US.SPXW261220C6000000", "US.SPX261221C6000000"
    ok(F.option_class(spxw) == "SPXW" and F.option_class(spx) == "SPX" and F.option_class("US.NDXP261220C20000000") == "INDEX" and F.option_class(spy) == "OTHER", "合约三分类")
    rt = lambda c, q, px=2.0, reg=R: f("BUY", q, px, c, reg)["total"] + f("SELL", q, px, c, reg)["total"]
    for c, q, exp in ((spy, 1, 0.09), (spxw, 1, 2.27), (spx, 1, 2.41), (spy, 10, 0.79), (spxw, 10, 22.59), (spx, 10, 23.99)):
        close(rt(c, q), exp, f"往返 {c[3:7]} x{q}", 0.0101)
    # CBOE 分档: <1 = 0.36, >=1 = 0.45; SPXW +0.14, SPX +0.21
    close(f("BUY", 1, 0.99, spxw, R)["exchange"], 0.50, "SPXW <$1 交易所 0.50")
    close(f("BUY", 1, 1.00, spxw, R)["exchange"], 0.59, "SPXW >=$1 交易所 0.59")
    close(f("BUY", 1, 0.99, spx, R)["exchange"], 0.57, "SPX <$1 交易所 0.57")
    close(f("BUY", 1, 1.00, spx, R)["exchange"], 0.66, "SPX >=$1 交易所 0.66")
    ok(f("BUY", 1, 2, "US.NDXP261220C20000000", R)["exchange"] == 0 and f("BUY", 1, 2, spy, R)["exchange"] == 0, "其他指数/ETF 无 CBOE 费")
    # 非居民: 佣金 0.65 最低 1.99, 合约 0.65, 平台 0.30
    n = f("BUY", 1, 2, spy, "US_NON_RESIDENT")
    close(n["commission"], 1.99, "非居民最低佣金"); close(n["contract"], 0.65, "非居民合约费"); close(n["platform"], 0.30, "非居民平台费")
    close(f("BUY", 10, 2, spy, "US_NON_RESIDENT")["commission"], 6.50, "非居民 10 张佣金")
    # CA / HK 对 SPXW 同样启用 CBOE, 可关闭
    for reg in ("CA", "HK"):
        ok(f("BUY", 1, 2, spxw, reg)["exchange"] == 0.59, f"{reg} 启用 CBOE")
        ok(f("BUY", 1, 2, spxw, reg, {"cboe_on": 0})["exchange"] == 0, f"{reg} 可关闭 CBOE")
    close(f("BUY", 1, 2, spxw, R, {"cboe_spxw_sur": 0.20})["exchange"], 0.65, "附加费可微调")
    # 取整方式: 逐项取整 ORF .0122->.01 OCC .025->.03 CAT->0
    a, b = f("BUY", 10, 2, spy, R), f("BUY", 10, 2, spy, R, {"round_item": 1})
    close(a["total"], 0.38, "汇总取整 10 张 ETF 买"); close(b["total"], 0.12 + 0.25 + 0.0, "逐项取整 10 张 ETF 买", 0.0101)
    # 旧 "US" 迁移
    d = S.Bridge._clean_fee_doc({"region": "US", "params": {"US": {"index_contract_per": 0.7}}}) if hasattr(S, "Bridge") else None
    if d is None:
        d = [v for v in vars(S).values() if isinstance(v, type) and hasattr(v, "_clean_fee_doc")][0]._clean_fee_doc({"region": "US", "params": {"US": {"index_contract_per": 0.7}}})
    ok(d["region"] == "US_RESIDENT" and d["params"]["US_RESIDENT"]["index_contract_per"] == 0.7 and d["params"]["US_RESIDENT"]["cboe_on"] == 1, "旧 US 配置迁移")
    ok(d["params"]["CA"]["round_item"] == 0, "旧配置缺项补默认")
    # 偏差提示: US_RESIDENT 但实扣接近 非居民
    b2 = fresh_bridge("REAL")
    e = {"side": "BUY", "qty": 1.0, "price": 2.0, "code": spy, "estimated_fee": 0.04}
    nr = f("BUY", 1, 2.0, spy, "US_NON_RESIDENT")["total"]
    ok("US 非居民/CA" in b2._region_hint(e, nr, "US_RESIDENT"), "偏差提示 非居民")
    ok(b2._region_hint(e, 0.04, "US_RESIDENT") == "" and b2._region_hint(e, nr, "HK") == "", "无偏差/非 US 不提示")
    # fee_set 兼容 "US" 与新区名
    ok(b2.fee_set("US_NON_RESIDENT")["ok"] and b2.fee_view()["region"] == "US_NON_RESIDENT" and b2.fee_set("US")["ok"] and b2.fee_view()["region"] == "US_RESIDENT", "fee_set 新旧区名")
    print("calib OK")


if __name__ == "__main__":
    formulas()
    risk_tests()
    calib_tests()
    ui_tests()
    print(f"ui_test10: {PASS} checks passed")

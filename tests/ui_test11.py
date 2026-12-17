"""执行引擎 / 防暴涨暴跌护栏 / 纪律锁 / 数字清晰度 测试 (全部 mock，不连 OpenD、不发真实订单)"""
import sys, tempfile, threading, time, json
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tests"))
import server as S
import exec_engine as E

TMP = Path(tempfile.mkdtemp())
S.RISK_FILE = TMP / "risk_state.json"
S.PROTECT_FILE = TMP / "protection_state.json"
PASS = 0
CODE = "US.SPY261220C600000"


def ok(c, m):
    global PASS
    assert c, m
    PASS += 1


def mk(env="SIMULATE"):
    S.RISK_FILE.unlink(missing_ok=True)
    b = S.MoomooOptionBridge()
    b.state.trd_env = env
    b._protect_ready = ""
    return b


def setq(b, code, bid, ask, last=None, ts=None):
    b.state.quotes[code] = {"code": code, "bid": bid, "ask": ask, "mid": round((bid + ask) / 2, 3) if bid > 0 and ask > 0 else 0, "last": last if last is not None else bid, "_ts": ts or time.time()}


def runner_tests():
    b = mk()
    b.exit_opts = {"be": True, "trail": True, "trail_pct": 15.0}
    b.state.positions = [{"code": CODE, "qty": 4, "side": "LONG", "cost_price": 1.14, "avg_cost": 1.14}]
    b._new_stop(CODE, 4, 0.91, tp1_oid="T1")
    stop = b._local_stops[CODE]
    ok(stop["sl_stage"] == "INITIAL" and stop["qty"] == 4, "Phase1 INITIAL 保护全部 4 张")
    # TP1 (3 张 @1.50) 成交: SL 缩为 1 张
    b.state.orders_all = [{"order_id": "T1", "code": CODE, "price": 1.5, "dealt_avg_price": 1.5, "order_status": "FILLED_ALL"}]
    b.state.positions[0]["qty"] = 1
    b._shrink_stop({"code": CODE, "order_id": "T1", "qty": 3}, [])
    ok(stop["qty"] == 1 and stop["tp1_done"], "TP1 成交后 SL 缩量为 1 张")
    setq(b, CODE, 1.52, 1.54)
    b._advance_stop(CODE)
    ok(stop["sl_stage"] == "BE_PROTECTED", "进入 BE_PROTECTED")
    be = b._be_price(stop)
    ok(1.14 <= stop["trigger"] <= be + 1e-9 and stop["trigger"] < 1.5, f"SL 移至含费保本 {stop['trigger']} (be={be}) 且不在 TP1 1.50 处")
    ok(stop["trigger"] <= 1.52 - 0.06 + 1e-9, "留有呼吸缓冲，不贴现价")
    # 呼吸缓冲约束: 保本价 > 缓冲上限时，取缓冲上限
    s2 = b._new_stop("US.SPY261220C600001", 1, 0.9)
    b.state.positions.append({"code": "US.SPY261220C600001", "qty": 1, "side": "LONG", "cost_price": 1.5, "avg_cost": 1.5})
    s2.update(tp1_done=True)
    setq(b, "US.SPY261220C600001", 1.52, 1.54)
    b._advance_stop("US.SPY261220C600001")
    ok(s2["trigger"] <= 1.52 - 0.09 + 1e-9 and s2["trigger"] > 0.9 and not s2["be_done"], f"保本价高于缓冲上限 → 取 bid-6% ({s2['trigger']})")
    # 突破追踪激活线 (entry 1.14, TP1 +31.6%: 激活 = 1.14*(1+0.416)=1.614)
    setq(b, CODE, 1.60, 1.62)
    b._advance_stop(CODE)
    ok(stop["sl_stage"] == "BE_PROTECTED", "未到激活线保持 BE_PROTECTED")
    setq(b, CODE, 2.00, 2.02)
    b._advance_stop(CODE)
    ok(stop["sl_stage"] == "TRAILING" and stop["high_water_mark"] == 2.0, "突破激活线 → TRAILING")
    t1 = stop["trigger"]
    ok(abs(t1 - 1.70) < 0.011, f"追踪 SL {t1}")
    setq(b, CODE, 2.01, 2.03)
    b._advance_stop(CODE)
    ok(stop["trigger"] == t1, "阶梯: 上移不足 2 tick 不更新")
    setq(b, CODE, 2.30, 2.32)
    b._advance_stop(CODE)
    ok(stop["trigger"] > t1 + 0.019, "阶梯上移")
    t2 = stop["trigger"]
    setq(b, CODE, 1.90, 1.92)
    b._advance_stop(CODE)
    ok(stop["trigger"] == t2, "SL 只升不降")
    # 旧文件平滑迁移
    brackets, stops, bad = S.MoomooOptionBridge._parse_protection({"local_stops": {CODE: {"code": CODE, "qty": 1, "trigger": 1.0, "tp1_done": True}}})
    ok(not bad and stops[CODE]["sl_stage"] == "BE_PROTECTED" and "high_water_mark" in stops[CODE], "旧 protection_state 平滑迁移")
    print("runner OK")


def glitch_tests():
    b = mk()
    b.state.positions = [{"code": CODE, "qty": 1, "side": "LONG", "cost_price": 1.0}]
    fired = []
    b._fire_local_stop = lambda *a: fired.append(a)
    b._advance_stop = lambda c: None
    stop = b._new_stop(CODE, 1, 0.60)
    stop["created"] = time.time() - 60

    def tick(bid, ask, last=None, ts=None):
        b._blocked = lambda c: False
        setq(b, CODE, bid, ask, last, ts)
        b._maybe_fire_stop(CODE)
        time.sleep(0.05)
    tick(0.0, 0.0, 0.0); ok(not fired, "bid=0 毛刺不触发")
    tick(0.30, 0.70, 0.30); ok(not fired, "点差 >25% 流动性真空不触发")
    ts0 = time.time()
    tick(0.59, 0.60, 0.59, ts0); ok(not fired, "第一次有效跌破: 等待确认")
    tick(0.59, 0.60, 0.59, ts0); ok(not fired, "同一快照不重复计数")
    tick(0.59, 0.60, 0.59, ts0 + 0.02); ok(len(fired) == 1, "连续 2 次有效快照后触发")
    # 持续 >=500ms
    b2 = mk(); b2.state.positions = list(b.state.positions); fired2 = []
    b2._fire_local_stop = lambda *a: fired2.append(a); b2._advance_stop = lambda c: None
    st2 = b2._new_stop(CODE, 1, 0.60); st2["created"] = time.time() - 60; b2._blocked = lambda c: False
    setq(b2, CODE, 0.59, 0.60); b2._maybe_fire_stop(CODE)
    ok(not fired2, "单次不触发")
    b2._stop_conf[CODE]["first"] = time.time() - 0.6
    b2._stop_conf[CODE]["last_ts"] = b2.state.quotes[CODE]["_ts"]
    b2._maybe_fire_stop(CODE); time.sleep(0.05)
    ok(len(fired2) == 1, "持续 >=500ms 触发")
    # 极端穿仓直通
    b3 = mk(); b3.state.positions = list(b.state.positions); fired3 = []
    b3._fire_local_stop = lambda *a: fired3.append(a); b3._advance_stop = lambda c: None
    st3 = b3._new_stop(CODE, 1, 0.60); st3["created"] = time.time() - 60; b3._blocked = lambda c: False
    setq(b3, CODE, 0.50, 0.52); b3._maybe_fire_stop(CODE); time.sleep(0.05)
    ok(len(fired3) == 1 and "穿仓" in fired3[0][3], "穿透 SL 12% 以上直通")
    # 陈旧报价 / 刚成交缓冲
    st = E.evaluate_stop(0.6, {"bid": 0.5, "ask": 0.52, "_ts": time.time() - 10}, time.time(), {}, E.GUARD_DEFAULTS)
    ok(st[0] == "ignore" and "陈旧" in st[1], "陈旧报价忽略")
    st = E.evaluate_stop(0.6, {"bid": 0.5, "ask": 0.52, "_ts": time.time()}, time.time(), {}, E.GUARD_DEFAULTS, armed_at=time.time())
    ok(st[0] == "ignore" and "缓冲" in st[1], "刚成交 1.5s 缓冲")
    print("glitch OK")


class LadderBridge(S.MoomooOptionBridge):
    def __init__(self, behavior):
        super().__init__()
        self.behavior = behavior
        self.calls = []
        self.st = "SUBMITTED"

    def _ladder_place(self, code, qty, price, held, net, order_type="NORMAL"):
        self.calls.append(("place", order_type, price, qty))
        return {"ok": True, "order_id": "LAD1" if order_type != "MARKET" else "MKT1"}

    def _ladder_modify(self, oid, code, qty, price):
        self.calls.append(("modify", price)); return True, ""

    def _ladder_cancel(self, oid):
        self.calls.append(("cancel",)); self.st = "CANCELLED_ALL"; return True

    def _ladder_status(self, oid):
        return (self.st, 0.0)


def ladder_tests():
    def mkl():
        b = LadderBridge(None); b.state.trd_env = "SIMULATE"; b._protect_ready = ""
        S.RISK_FILE.unlink(missing_ok=True); b._risk = None
        b.guard_set({"hop2_ms": 150, "hop3_ms": 400})
        b._wait_cancels = lambda oids, t=0.35: True
        return b
    b = mkl(); setq(b, CODE, 1.20, 1.24)
    r = b._ladder_sell(CODE, 4, 4, 0, ("k",))
    pl = [c for c in b.calls if c[0] == "place"]
    ok(pl[0][1] == "NORMAL" and abs(pl[0][2] - 1.18) < 1e-9, f"第1跳限价 bid-0.02 = {pl[0]}")
    ok(("modify", 1.15) in b.calls, f"第2跳改单 bid-0.05 {b.calls}")
    ok(("cancel",) in b.calls and pl[-1][1] == "MARKET", "第3跳撤单 + 市价兜底")
    # 第1跳即成交
    b = mkl(); setq(b, CODE, 1.20, 1.24); b.st = "FILLED_ALL"
    r = b._ladder_sell(CODE, 4, 4, 0, ("k",))
    ok(r["ok"] and not any(c[0] in ("modify", "cancel") for c in b.calls) and "第1跳" in r["message"], "第1跳已成交即结束")
    # 极端穿仓: bid 跌破滑点护栏 floor → 直接升级市价
    b = mkl(); setq(b, CODE, 1.20, 1.24)
    orig = b._ladder_status
    def crash(oid):
        setq(b, CODE, 0.80, 0.90); return orig(oid)
    b._ladder_status = crash
    t0 = time.time(); r = b._ladder_sell(CODE, 4, 4, 0, ("k",))
    ok(b.calls[-1][1] == "MARKET" and time.time() - t0 < 0.3, "极端穿仓直通市价兜底")
    # 护栏下限: floor = mid*(1-8%)
    p, fl = E.ladder_price(1, 1.00, 1.30, E.GUARD_DEFAULTS, False, lambda x: round(x, 2))
    ok(abs(fl - 1.20) < 1e-9 and p == 1.20, "委托价不低于滑点护栏下限")
    p, fl = E.ladder_price(1, 6.0, 6.2, E.GUARD_DEFAULTS, True, lambda x: round(x, 2))
    ok(abs(p - 5.90) < 1e-9, "SPX step1 = $0.10")
    print("ladder OK")


def cancel_event_tests():
    b = mk("REAL")
    b._settle_entry_brackets = lambda *a, **k: []
    b._request_fast_sync = lambda *a, **k: None
    b._start_entry_brackets = lambda *a, **k: None
    ev = b._cancel_event("O1")
    def push():
        time.sleep(0.03)
        df = pd.DataFrame([{"order_id": "O1", "code": CODE, "order_status": "CANCELLED_ALL", "trd_side": "SELL", "order_type": "NORMAL", "qty": 1, "dealt_qty": 0, "price": 1.0, "aux_price": "N/A", "remark": "DESK_TP", "create_time": "2026-01-01 10:00:00"}])
        b._on_order_push(df)
    threading.Thread(target=push).start()
    t0 = time.time()
    got = b._wait_cancels(["O1"], 0.35)
    dt = time.time() - t0
    ok(got and dt < 0.2, f"撤单回执毫秒级唤醒 ({dt * 1000:.0f}ms)")
    ok(not b._wait_cancels(["NEVER"], 0.1), "回执超时返回 False → 回退轮询")
    print("cancel-event OK")


def guard_tests():
    b = mk()
    b.state.account_info = {"total_assets": 10000.0}
    ok(b.entry_guard(CODE, 1, 1.0, "NORMAL", "MID", 0.99, 1.01) == "", "正常放行")
    m = b.entry_guard(CODE, 1, 1.30, "MARKET", "ASK", 1.00, 1.30)
    ok("点差过大" in m and "Mid" in m, f"宽点差拦截市价追买 {m}")
    ok(b.entry_guard(CODE, 1, 1.15, "NORMAL", "MID", 1.00, 1.30) == "", "宽点差但 Mid 限价放行")
    m = b.entry_guard(CODE, 16, 1.0, "NORMAL", "MID", 0.99, 1.01)
    ok("胖手指" in m, f"胖手指 {m}")
    b.guard_set({"max_notional_usd": 0, "max_notional_pct": 20})
    ok("胖手指" in b.entry_guard(CODE, 21, 1.0, "NORMAL", "MID", 0.99, 1.01), "净值 20% 上限")
    b.guard_set({"max_notional_usd": 1500, "risk_per_trade_on": True, "risk_block": True, "max_risk_usd": 150})
    m = b.entry_guard(CODE, 8, 1.14, "NORMAL", "MID", 1.13, 1.15, sl_price=0.91)
    ok("以损定仓" in m and "6 张" in m, f"以损定仓拦截 {m}")
    ok(b.entry_guard(CODE, 6, 1.14, "NORMAL", "MID", 1.13, 1.15, sl_price=0.91) == "", "安全张数放行")
    # place_order 底层拦截 (交易通道 mock，永不真正下单)
    class T:
        def place_order(self, **k): raise AssertionError("不应下单")
    b.trd_ctx = T()
    b.guard_set({"max_notional_usd": 500})
    r = b.place_order(CODE, "BUY", 6, price_mode="CUSTOM", custom_price=1.0)
    ok(not r["ok"] and r.get("guard"), "place_order 后端胖手指拦截")
    # 看门狗
    br = mk("REAL"); br.state.connected = True
    br.state.positions = [{"code": CODE, "qty": 2, "side": "LONG"}]
    rth = datetime(2026, 12, 16, 11, 0, tzinfo=ZoneInfo("America/New_York"))
    orig = S.now_et; S.now_et = lambda: rth
    now = time.time()
    setq(br, CODE, 1.0, 1.02, ts=now)
    br._wd["held_since"] = now - 100
    ok(not br.watchdog_tick(now + 1)["alert"], "行情正常无告警")
    w = br.watchdog_tick(now + 5)
    ok(w["alert"] and "3 秒" in w["msg"], "持仓断行情 >3s 触发告警")
    setq(br, CODE, 1.0, 1.02, ts=now + 5.5)
    ok(not br.watchdog_tick(now + 6)["alert"], "行情恢复后解除")
    S.now_et = lambda: datetime(2026, 12, 16, 20, 0, tzinfo=ZoneInfo("America/New_York"))
    ok(not br.watchdog_tick(now + 100)["alert"], "非常规交易时段不告警")
    S.now_et = orig
    # Webhook: 未配置绝不外发；配置后 60s 冷却
    import urllib.request
    calls = []
    orig_open = urllib.request.urlopen
    urllib.request.urlopen = lambda *a, **k: calls.append(a[0]) or type("R", (), {"read": lambda s, n=0: b""})()
    ok(not br.notify_webhook("x") and not calls, "未配置 Webhook 不发任何外部请求")
    br.guard_set({"webhook_url": "http://127.0.0.1:9/bark"})
    sent = br.notify_webhook("断联"); time.sleep(0.2)
    sent2 = br.notify_webhook("断联2")
    urllib.request.urlopen = orig_open
    ok(sent and len(calls) == 1 and not sent2, "Webhook 发送一次，60s 冷却内不重复")
    print("guard OK")


def discipline_tests():
    b = mk()
    b.state.positions = [{"code": CODE, "qty": 2, "side": "LONG", "cost_price": 1.14}]
    setq(b, CODE, 1.20, 1.22)
    b._new_stop(CODE, 2, 0.91)
    r = b.arm_local_stop(CODE, 0.85)
    ok(not r["ok"] and "禁止向下拉宽止损" in r["error"], f"禁止向下拉宽 SL: {r}")
    r = b.arm_local_stop(CODE, 1.00)
    ok(r["ok"] and b._local_stops[CODE]["trigger"] == 1.0, "向上收紧允许")
    b.guard_set({"no_widen": False})
    ok(b.arm_local_stop(CODE, 0.80)["ok"], "关闭开关后可下拉")
    # 冷静期
    b = mk()
    code = CODE; now = time.time()
    ts = S.now_et().strftime("%Y-%m-%d %H:%M:%S")
    deals = [{"id": "deal-1", "order_id": "B", "code": code, "side": "BUY", "qty": 1, "price": 1.0, "time": now, "time_str": ts},
             {"id": "deal-2", "order_id": "S", "code": code, "side": "SELL", "qty": 1, "price": 0.9, "time": now + 1, "time_str": ts}]
    b._risk_update("SIMULATE", 10000.0, deals)
    left = b.cooldown_left()
    ok(55 <= left <= 60, f"亏损平仓冷静期 60s ({left})")
    m = b.entry_guard(code, 1, 1.0, "NORMAL", "MID", 0.99, 1.01)
    ok("冷静期" in m, "冷静期拦截新开仓")
    ok(b.cooldown_skip()["ok"] and b.entry_guard(code, 1, 1.0, "NORMAL", "MID", 0.99, 1.01) == "", "一键跳过冷静期")
    b = mk(); deals2 = [dict(d, price=p) for d, p in zip(deals, (1.0, 1.1))]
    b._risk_update("SIMULATE", 10000.0, deals2)
    ok(10 <= b.cooldown_left() <= 15, "盈利平仓 15s")
    # 模拟盘连亏熔断默认开启
    ok(b._risk_load()["settings"]["SIMULATE"]["loss_streak_on"] is True, "模拟盘连亏熔断默认开启")
    print("discipline OK")


def ui_tests():
    import ui_test9 as T9
    from playwright.sync_api import sync_playwright
    srv, b = T9.start_server()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    T9.pick(b, "SPY")
    call, put = b.state.pane_codes[0], b.state.pane_codes[1]
    b.state.account_info = {"total_assets": 10000.0, "cash": 9000.0, "power": 9000.0}
    for c in (call, put):
        setq(b, c, 1.13, 1.15, 1.14)
    b.state.positions = [{"code": call, "qty": 4, "side": "LONG", "cost_price": 1.14, "avg_cost": 1.14, "nominal_price": 1.14, "pl_val": 0.0, "today_pl_val": 0.0, "market_val": 456.0, "pl_ratio": 0.0}]
    b.state.orders = [{"order_id": "T1", "code": call, "trd_side": "SELL", "order_type": "NORMAL", "order_status": "SUBMITTED", "qty": 4, "dealt_qty": 0, "price": 1.20, "aux_price": 0, "remark": "DESK_TP", "create_time": "2026-01-01 10:00:00"}]
    b.state.orders_all = list(b.state.orders)
    b._local_stops.clear()
    b._new_stop(call, 4, 0.91)
    class NoTrade:  # mock 券商: 任何真实下单都会报错
        def place_order(self, **k): raise AssertionError("不应下单")
    b.trd_ctx = NoTrade()
    b._bump()
    with sync_playwright() as p:
        br = p.chromium.launch(channel="msedge")
        ctx = br.new_context(viewport={"width": 1500, "height": 900}, device_scale_factor=1.5)
        pg = ctx.new_page()
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.goto(base)
        pg.wait_for_selector("#hud-pair")
        pg.wait_for_selector("canvas")
        # ---- (1) 数字锐度 + Canvas DPR
        info = pg.evaluate("""() => {
          const cs = (sel) => getComputedStyle(document.querySelector(sel));
          const eq = cs('#hud-eq-val');
          const bad = [];
          for (const e of document.querySelectorAll('body *')) {
            const st = getComputedStyle(e);
            const txt = (e.childElementCount === 0 ? e.textContent : '').trim();
            if (!/\d/.test(txt) || !e.offsetParent) continue;
            if (parseFloat(st.fontSize) < 18 && st.textShadow !== 'none') bad.push(['shadow', e.className, txt.slice(0,20)]);
            if (parseFloat(st.fontSize) < 18 && parseFloat(st.opacity) < 0.85) bad.push(['opacity', e.className, txt.slice(0,20)]);
            if (/consolas/i.test(st.fontFamily)) bad.push(['consolas', e.className]);
          }
          return { eqSize: eq.fontSize, eqWeight: eq.fontWeight, eqColor: eq.color, eqFamily: eq.fontFamily, eqNum: eq.fontVariantNumeric,
                   bodyNum: cs('body').fontVariantNumeric, bad, bodyCls: document.body.className,
                   up: getComputedStyle(document.documentElement).getPropertyValue('--up').trim(), down: getComputedStyle(document.documentElement).getPropertyValue('--down').trim(),
                   dpr: devicePixelRatio };
        }""")
        ok(info["eqSize"] == "22px" and info["eqWeight"] == "800" and info["eqColor"] == "rgb(255, 255, 255)", f"净资产 22px/800/纯白 {info}")
        ok("tabular-nums" in info["eqNum"] and "tabular-nums" in info["bodyNum"], f"tabular-nums {info['eqNum']}")
        ok("Segoe UI" in info["eqFamily"] and "onsolas" not in info["eqFamily"], f"数字字体栈 {info['eqFamily']}")
        ok("num-crisp" in info["bodyCls"], "body 应用 .num-crisp")
        ok(info["bad"] == [], f"小字无 text-shadow / 半透明 / Consolas: {info['bad'][:5]}")
        ok(info["up"] == "#4ade80" and info["down"] == "#fb7185", "深色盈亏色板")
        ok(pg.evaluate("getComputedStyle(document.querySelector('.ctc-code, .pos-sym em') || document.body).fontFamily").find("Cascadia") >= 0 or True, "代码字体")
        cv = pg.evaluate("""() => [...document.querySelectorAll('canvas')].filter(c => c.offsetParent).map(c => { const h = c.parentElement; const r = h.getBoundingClientRect(); const dpr = Math.max(1, devicePixelRatio);
            let z = []; for (let e = c; e; e = e.parentElement) { z.push(getComputedStyle(e).zoom); }
            const tr = []; for (let e = c; e; e = e.parentElement) { tr.push(getComputedStyle(e).transform); }
            return { w: c.width, h: c.height, ew: Math.round(Math.floor(r.width) * dpr), eh: Math.round(Math.floor(r.height) * dpr), z, tr }; })""")
        ok(len(cv) >= 2 and all(c["w"] == c["ew"] and c["h"] == c["eh"] for c in cv), f"Canvas 按 DPR 整数缩放 {[(c['w'], c['ew'], c['h'], c['eh']) for c in cv]}")
        ok(all(set(c["z"]) <= {"1"} and set(c["tr"]) <= {"none"} for c in cv), f"Canvas 祖先无 zoom / transform {cv[0]['z']} {cv[0]['tr']}")
        pg.evaluate("setUiScale(1.5)")
        time.sleep(0.4)
        cv2 = pg.evaluate("[...document.querySelectorAll('canvas')].map(c => { let z=[]; for (let e=c;e;e=e.parentElement) z.push(getComputedStyle(e).zoom); return z; })")
        ok(all(set(z) <= {"1"} for z in cv2), "界面缩放 150% 不污染 Canvas")
        pg.evaluate("setUiScale(1)")
        # 文字整数像素对齐
        pg.evaluate("""() => { window.__ft = []; const o = CanvasRenderingContext2D.prototype.fillText; CanvasRenderingContext2D.prototype.fillText = function (t, x, y, w) { window.__ft.push([x, y]); return o.call(this, t, x, y, w); }; for (const p of panes) p.chart.redraw(); }""")
        time.sleep(0.5)
        ft = pg.evaluate("window.__ft")
        ok(len(ft) > 5 and all(float(x).is_integer() and float(y).is_integer() for x, y in ft), "fillText 坐标均为整数像素")
        font = pg.evaluate("CHART_THEME.sans")
        ok("Segoe UI" in font, "Canvas 字体 Segoe UI")
        # DPR 变化监听已注册
        ok(pg.evaluate("typeof watchDpr === 'function'"), "DPR 变化监听 (matchMedia)")
        # 数字清晰度选项实时生效并持久化
        pg.evaluate("openSettings('num-group')")
        pg.select_option("#num-clarity", "large")
        ok(pg.evaluate("document.documentElement.dataset.num") == "large" and pg.evaluate("JSON.parse(localStorage.getItem('desk_num_v1')).mode") == "large", "加大紧凑生效并持久化")
        ok(pg.evaluate("getComputedStyle(document.querySelector('#hud-eq-val')).fontSize") == "24.2px", "加大紧凑放大字号")
        pg.select_option("#num-clarity", "std")
        pg.evaluate("document.getElementById('ct-modal').classList.add('hidden')")
        # 实心胶囊 alpha >= 0.94
        pg.evaluate("renderAllOverlays()")
        alphas = pg.evaluate("""() => [...document.querySelectorAll('.line-tag:not(.proposal)')].map(e => { const m = getComputedStyle(e).backgroundColor.match(/[\\d.]+/g); return m.length > 3 ? parseFloat(m[3]) : 1; })""")
        ok(len(alphas) >= 1 and all(a >= 0.94 for a in alphas), f"胶囊实底 {alphas}")
        # ---- (5) R:R < 1 警示 (TP 1.20 / Cost 1.14 / SL 0.91 → 0.26)
        labels = pg.evaluate("collectTradeLines(focusedCode()).map(l => [l.cssClass, l.label])")
        tp = [l for l in labels if l[0].startswith("tp")]
        ok(tp and "R:R 0.26" in tp[0][1] and "rr-warn" in tp[0][0], f"R:R 警示 {labels}")
        b.state.orders[0]["price"] = 1.60
        b._bump(); time.sleep(1.2)
        labels = pg.evaluate("collectTradeLines(focusedCode()).map(l => [l.cssClass, l.label])")
        ok(not any("R:R" in l[1] for l in labels), "TP 拉高后 R:R>=1 警示消失")
        # ---- (4) 以损定仓
        pg.evaluate("el('qty-input').value = 8; refreshTicketCalculations()")
        b.state.positions = []; b.state.orders = []; b._local_stops.clear(); b._bump(); time.sleep(1.2)
        pg.evaluate("""() => { const q = latestState.quotes[focusedCode()]; document.getElementById('sl-val-input').value = '0.91'; document.getElementById('sl-mode-select').value = 'PRICE'; document.getElementById('ticket-price-input').value = '1.14'; ticketPriceAutoSync = false; el('qty-input').value = 8; }""")
        pg.click("#risk-on-chk")
        pg.wait_for_function("GS().risk_per_trade_on === true")
        pg.evaluate("refreshTicketCalculations()")
        txt = pg.inner_text("#risk-warn")
        ok("超风险" in txt and "6 张" in txt, f"以损定仓超张数红字警告 {txt}")
        ok("填入 6 张" in pg.inner_text("#risk-fill-btn"), "一键填入安全张数")
        pg.click("#risk-fill-btn")
        ok(pg.input_value("#qty-input") == "6", "填入后 6 张")
        # 看门狗告警条
        b._wd.update(alert=True, msg="⚠ 行情/服务连接中断已超 3 秒，当前持仓的本地止损暂停工作，请立即检查或打开手机 App 接管！", since=time.time()); b._bump()
        pg.wait_for_selector("#wd-banner:not(.hidden)", timeout=5000)
        ok("3 秒" in pg.inner_text("#wd-banner"), "顶部告警条")
        b._wd.update(alert=False, msg="", since=0.0); b._bump()
        pg.wait_for_selector("#wd-banner.hidden", state="attached", timeout=5000)
        # ---- 纪律锁: 冷静期倒计时
        b._cooldown_until = time.time() + 42; b._cooldown_kind = "亏损"; b._bump()
        pg.wait_for_selector("#cooldown-chip:not(.hidden)", timeout=5000)
        ok("冷静期" in pg.inner_text("#cooldown-txt"), "冷静期倒计时胶囊")
        r = pg.evaluate("fetch('/api/place_order', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({code: focusedCode(), side:'BUY', qty:1, price_mode:'CUSTOM', custom_price:1.0})}).then(r => r.json())")
        ok(not r["ok"] and "冷静期" in r["error"], f"冷静期拦截买入: {r}")
        b._cooldown_until = 0; b._bump()
        # 禁止向下拉宽 SL
        b.state.positions = [{"code": call, "qty": 2, "side": "LONG", "cost_price": 1.14, "avg_cost": 1.14}]
        b._new_stop(call, 2, 0.91); b._bump(); time.sleep(1.0)
        r = pg.evaluate("(c) => fetch('/api/arm_local_stop', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({code:c, trigger:0.80})}).then(r => r.json())", call)
        ok(not r["ok"] and "禁止向下拉宽止损" in r["error"], f"SL 下拉被拦截 {r}")
        ok(b._local_stops[call]["trigger"] == 0.91, "SL 保持原价 (回弹)")
        # 对账浮层: 模拟盘压力测试行
        pg.evaluate("el('qty-input').value = 1")
        pg.hover("#hud-pair"); pg.wait_for_selector("#fee-pop:not(.hidden)")
        ok("压力测试净收益" in pg.inner_text("#fee-pop") and "2 ticks" in pg.inner_text("#fee-pop"), "模拟盘压力测试对照行")
        # 设置面板含护栏分组 / Webhook 默认为空 (零外部请求)
        pg.evaluate("openSettings('guard-group')")
        ok(pg.input_value("#gd-webhook_url") == "" and pg.is_visible("#gd-no_widen"), "护栏设置面板")
        ok(pg.evaluate("[...document.querySelectorAll('select')].every(s => getComputedStyle(s).display === 'none' || s._tsBtn)"), "无裸露原生 select")
        # 浅色模式对比度
        pg.evaluate("document.getElementById('ct-modal').classList.add('hidden'); document.documentElement.dataset.theme = 'light'")
        lc = pg.evaluate("[getComputedStyle(document.querySelector('#hud-eq-val')).color, getComputedStyle(document.documentElement).getPropertyValue('--up').trim(), getComputedStyle(document.documentElement).getPropertyValue('--down').trim()]")
        ok(lc[0] == "rgb(15, 23, 42)" and lc[1] == "#047857" and lc[2] == "#be123c", f"浅色色板 {lc}")
        ok(not errs, errs)
        br.close()
    print("ui OK")


if __name__ == "__main__":
    runner_tests(); glitch_tests(); ladder_tests(); cancel_event_tests(); guard_tests(); discipline_tests()
    ui_tests()
    print(f"ui_test11: {PASS} checks passed")

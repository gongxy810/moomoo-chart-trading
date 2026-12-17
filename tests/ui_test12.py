"""尾盘 Lotto 升级测试: SPXW 0DTE vs ETF 1DTE / 收盘倒计时 / 提前挂单提醒 (全部 mock 行情+美东时间，绝不向真实账户发单)"""
import sys, re, tempfile, threading, time, math
from datetime import datetime, timedelta
from pathlib import Path
from http.server import ThreadingHTTPServer
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import server as S

TMP = Path(tempfile.mkdtemp())
S.RISK_FILE = TMP / "risk_state.json"  # 绝不触碰用户真实状态文件
S.PROTECT_FILE = TMP / "protection_state.json"
RET = S.RET_OK
PASS = 0
SPOT = {"US.SPY": 600.0, "US.QQQ": 520.0, "US.IWM": 220.0, "US.SPX": 6000.0}
EXPS = ["2026-12-17", "2026-12-18", "2026-12-21", "2026-12-24"]
ZOMBIE = {6065}  # SPXW 僵尸合约 (bid=0)
CLOCK = {"t0": datetime(2026, 12, 17, 15, 35, 0, tzinfo=S.US_EASTERN), "r0": time.time()}
S.now_et = lambda: CLOCK["t0"] + timedelta(seconds=time.time() - CLOCK["r0"])


def set_et(y, mo, d, h, mi, sec=0):
    CLOCK["t0"] = datetime(y, mo, d, h, mi, sec, tzinfo=S.US_EASTERN)
    CLOCK["r0"] = time.time()


def ok(cond, msg):
    global PASS
    assert cond, msg
    PASS += 1


def px_of(und, kind, k):
    if und == "US.SPX":
        dist = abs(k - SPOT[und])
        return max(0.05, round(round((6.0 - 0.08 * dist) / 0.05) * 0.05, 2))
    spot = SPOT[und]
    d = (k - spot) / spot * (1 if kind == "CALL" else -1)
    return max(0.02, round(1.0 - d * 60, 2)), max(0.02, min(0.98, 0.5 - d * 12))


def code_of(und, kind, k, exp, root=None):
    root = root or ("SPXW" if und == "US.SPX" else und[3:])
    return f"US.{root}{exp[2:].replace('-', '')}{kind[0]}{int(k * 1000)}"


class FakeCtx:
    def get_option_expiration_date(self, code):
        return RET, pd.DataFrame({"strike_time": EXPS})

    def get_option_chain(self, code, start, end):
        und = "US.SPX" if code == "US..SPX" else code
        step = 5 if und == "US.SPX" else 1
        rows = []
        for i in range(-60, 61):
            k = round(SPOT[und] + i * step)
            for kind in ("CALL", "PUT"):
                rows.append({"strike_price": k, "option_type": kind, "code": code_of(und, kind, k, start)})
                if und == "US.SPX":  # 同日也混入 SPX 月度合约
                    rows.append({"strike_price": k, "option_type": kind, "code": code_of(und, kind, k, start, "SPX")})
        return RET, pd.DataFrame(rows)

    def get_market_snapshot(self, codes):
        out = []
        for c in codes:
            m = re.match(r"US\.([A-Z]+)\d{6}([CP])(\d+)", c)
            if not m:
                out.append({"code": c, "last_price": SPOT.get(c, 1), "prev_close_price": SPOT.get(c, 1)})
                continue
            root, kd, k = m.group(1), "CALL" if m.group(2) == "C" else "PUT", int(m.group(3)) / 1000
            if root in ("SPX", "SPXW"):
                px, dl = px_of("US.SPX", kd, k), 0.1
                bid = 0.0 if (int(k) in ZOMBIE or root == "SPX") else px - 0.02
                if root == "SPX":
                    px = 0.55  # 月度 SPX 合约即使价格在区间内也不应被 0DTE 规则选中
                    bid = 0.5
            else:
                px, dl = px_of("US." + root, kd, k)
                bid = max(0.01, px - 0.02)
            out.append({"code": c, "bid_price": bid, "ask_price": px + 0.02, "last_price": px, "prev_close_price": px,
                        "option_delta": dl if kd == "CALL" else -dl, "volume": 50, "option_open_interest": 100})
        return RET, pd.DataFrame(out)


def start_server():
    b = S.BRIDGE
    b.quote_ctx = FakeCtx()
    b._reconcile_subscriptions = lambda: None
    b._snap_limiter.try_acquire = lambda: (True, 0)
    b._underlying_spot = lambda u: (SPOT.get(u, 6000.0), 0, 0, "")
    S.live_expirations = lambda e: e
    b.state.connected = True
    b.state.view_count = 1
    srv = ThreadingHTTPServer(("127.0.0.1", 0), S.DeskRequestHandler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    class NoTrade:
        def place_order(self, **k): raise AssertionError("不应下单")
    b.trd_ctx = NoTrade()
    return srv, b


def num_of(code):
    m = re.search(r"[CP](\d+)$", code)
    return int(m.group(1)) / 1000


def lotto_on(b, on=True):
    b.lotto_set({"manual": on})
    b._lotto_loaded = False


def backend(b):
    # (0) 配置迁移 / 4 标的
    c = S.clean_lotto_settings({"spx_lo": 0.5, "spx_hi": 2.5, "underlying": "QQQ", "qqq_lo": 0.1, "qqq_hi": 0.4})
    ok((c["spx_lo"], c["spx_hi"]) == (0.2, 1.2) and c["underlying"] == "QQQ" and (c["iwm_lo"], c["iwm_hi"]) == (0.05, 0.25), "旧 SPX 尾盘区间迁移 / QQQ·IWM 默认")
    d = S.LOTTO_DEFAULTS
    ok((d["spy_lo"], d["spy_hi"], d["qqq_lo"], d["qqq_hi"]) == (0.08, 0.35, 0.10, 0.40), "ETF 默认区间")

    # (1) 15:35 ET 周四: SPX -> 当日 0DTE SPXW; ETF -> 1DTE
    set_et(2026, 12, 17, 15, 35, 0)
    lotto_on(b)
    ok(b.lotto_active(), "15:35 尾盘激活")
    r = b.ensure_default_pair("PRICE", 6, 14, True, "SPX", 10.0)
    ok(r["ok"] and r["lotto"], r)
    call, put = r["codes"]
    ok(r["expiry"] == "2026-12-17" and "SPXW261217" in call and "SPXW261217" in put, f"SPX 当日 0DTE SPXW: {r}")
    ok(call.split("C")[0].endswith("17") and "C" in call and "P" in put and b.state.pane_codes[:2] == [call, put], "左 Call 右 Put")
    for cd, kd in ((call, "CALL"), (put, "PUT")):
        p = px_of("US.SPX", kd, num_of(cd))
        ok(0.20 <= p < 1.20 and int(num_of(cd)) not in ZOMBIE, f"SPXW {kd} price {p} 在 [0.20,1.20) 且 bid>0")
    ok(r["inside"] and b._lotto_pair["dte"] == "0DTE" and b._lotto_pair["preview"] is False, "meta 0DTE 非预览")
    ok(b._risk_load()["lotto"]["underlying"] == "SPX", "尾盘标的随快捷条同步")
    for sym, (lo, hi) in {"SPY": (0.08, 0.35), "QQQ": (0.10, 0.40), "IWM": (0.05, 0.25)}.items():
        r = b.ensure_default_pair("PRICE", 0.8, 1.2, True, sym, 1.0)
        call, put = r["codes"]
        ok(r["ok"] and r["expiry"] == "2026-12-18" and "261218" in call and "261218" in put, f"{sym} 次日 1DTE，绝不选 0DTE: {r['expiry']}")
        ok("C" in call and "P" in put, f"{sym} 左 Call 右 Put")
        for cd, kd in ((call, "CALL"), (put, "PUT")):
            p = px_of("US." + sym, kd, num_of(cd))[0]
            ok(lo - 1e-9 <= p <= hi + 1e-9, f"{sym} {kd} {p} 在 {lo}~{hi}")
    # 周五: ETF 跳过周末 -> 周一
    set_et(2026, 12, 18, 15, 35, 0)
    ok(b.lotto_active() or b.lotto_set({"manual": True}) and b.lotto_active(), "周五尾盘")
    r = b.ensure_default_pair("PRICE", 0.8, 1.2, True, "SPY", 1.0)
    ok(r["expiry"] == "2026-12-21", f"周五 SPY 1DTE 跳过周末 -> 周一: {r['expiry']}")
    # Delta 模式 ETF: 仍 1DTE
    set_et(2026, 12, 17, 15, 35, 0)
    lotto_on(b)
    b.lotto_set({"settings": {"mode": "DELTA"}})
    r = b.ensure_default_pair("DELTA", 0.05, 0.15, True, "QQQ", 0.2)
    ok(r["ok"] and r["expiry"] == "2026-12-18", "Delta 模式 QQQ 1DTE")
    b.lotto_set({"settings": {"mode": "PRICE"}})

    # (2) 盘后 16:10: SPXW 顺延下一交易日并标注预览, 不报错
    set_et(2026, 12, 17, 16, 10, 0)
    lotto_on(b)
    ok(b.lotto_active(), "手动尾盘 16:10 仍可开")
    r = b.ensure_default_pair("PRICE", 6, 14, True, "SPX", 10.0)
    ok(r["ok"] and r["expiry"] == "2026-12-18" and "SPXW" in r["codes"][0], f"盘后 SPXW 兜底下一交易日: {r}")
    ok(b._lotto_pair["preview"] is True and b._lotto_pair["dte"] == "0DTE", "盘后 preview 标记")
    # 周末预览
    set_et(2026, 12, 19, 11, 0, 0)
    lotto_on(b)
    r = b.ensure_default_pair("PRICE", 6, 14, True, "SPX", 10.0)
    ok(r["ok"] and r["expiry"] == "2026-12-21", "周末 SPXW 预览下一交易日")

    # (3) T 型链: 到期日 + lotto_meta
    set_et(2026, 12, 17, 15, 35, 0)
    t = b.get_t_option_chain("US.SPX", "", 16, True)
    ok(t["ok"] and t["selected_expiry"][:10] == "2026-12-17" and t["lotto_meta"]["dte"] == "0DTE" and not t["lotto_meta"]["preview"], "链 SPX 当日 0DTE")
    ok(all("SPXW" in r_["call"]["code"] for r_ in t["rows"] if r_["call"]["code"]), "尾盘链只用 SPXW")
    t = b.get_t_option_chain("US.SPY", "", 16, True)
    ok(t["selected_expiry"][:10] == "2026-12-18" and t["lotto_meta"]["dte"] == "1DTE", "链 SPY 1DTE")
    set_et(2026, 12, 17, 16, 10, 0)
    t = b.get_t_option_chain("US.SPX", "", 16, True)
    ok(t["selected_expiry"][:10] == "2026-12-18" and t["lotto_meta"]["preview"], "链 盘后预览下日")
    cl = b.lotto_view()["clock"]
    ok(cl["close_ms"] < cl["now_ms"] and cl["tz"] == "America/New_York", "clock 校准字段")

    # (4) 持仓时不强切
    set_et(2026, 12, 17, 15, 35, 0)
    lotto_on(b)
    b.ensure_default_pair("PRICE", 6, 14, True, "SPX", 10.0)
    cur = list(b.state.pane_codes[:2])
    b.state.positions = [{"code": cur[0], "qty": 1, "side": "LONG", "cost_price": 0.6}]
    b._lotto_loaded = False
    res = b.lotto_load(force=False)
    ok(res.get("busy") and b.state.pane_codes[:2] == cur, "持仓时不强行切图")
    b.state.positions = []
    print("backend OK")


def ui(base, b):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        br = p.chromium.launch(channel="msedge")
        ctx = br.new_context(viewport={"width": 1500, "height": 900})
        pg = ctx.new_page()
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))

        def load(h, mi, s=0, day=17, positions=None, manual=True):
            set_et(2026, 12, day, h, mi, s)
            b.state.positions = positions or []
            b.state.orders = []
            lotto_on(b, manual)
            b.ensure_default_pair("PRICE", 6, 14, True, "SPX", 10.0) if manual else None
            b._bump()
            pg.goto(base)
            pg.wait_for_selector("#pair-switch")
            pg.wait_for_function("latestState && latestState.lotto && latestState.lotto.clock")

        # (3) 三级倒计时
        load(15, 35)
        pg.wait_for_selector("#close-clock:not(.hidden)")
        txt = pg.inner_text("#close-clock")
        ok(re.fullmatch(r"⏱ 距收盘 2[45]:\d\d", txt), f"常规态文案 {txt}")
        ok(pg.get_attribute("#close-clock", "data-level") == "reg", "常规态 level")
        st = pg.evaluate("(() => { const e = document.getElementById('close-clock'), s = getComputedStyle(e); return [s.textShadow, s.fontVariantNumeric, e.classList.contains('num-crisp'), document.body.classList.contains('num-crisp'), s.fontFamily, parseFloat(s.opacity)]; })()")
        ok(st[0] == "none" and "tabular" in st[1] and st[2] and st[3] and "Segoe" in st[4] and st[5] == 1, f"clock 清晰度 {st}")
        ok(pg.evaluate("document.getElementById('close-clock').getBoundingClientRect().right <= innerWidth"), "clock 不溢出")
        t1 = pg.inner_text("#close-clock"); time.sleep(2.2)
        ok(pg.inner_text("#close-clock") != t1, "倒计时每秒刷新")
        load(15, 52)
        pg.wait_for_function("document.getElementById('close-clock').dataset.level === 'warn'")
        txt = pg.inner_text("#close-clock")
        ok(re.fullmatch(r"⏱ 距收盘 0[78]:\d\d · 注意平仓", txt), f"收口预警文案 {txt}")
        ok(pg.evaluate("getComputedStyle(document.getElementById('close-clock')).backgroundColor") == "rgb(249, 115, 22)", "橙色底")
        load(15, 57, 30)
        pg.wait_for_function("document.getElementById('close-clock').dataset.level === 'alert'")
        txt = pg.inner_text("#close-clock")
        ok(re.fullmatch(r"🚨 距收盘 0[12]:\d\d · 尽快平仓", txt), f"冲刺警报文案 {txt}")
        ok(pg.evaluate("getComputedStyle(document.getElementById('close-clock')).backgroundColor") == "rgb(220, 38, 38)" and pg.evaluate("getComputedStyle(document.getElementById('close-clock')).animationName") == "ccPulse", "红色实底 + 呼吸")
        ok("0DTE SPXW 16:00:00 ET 准点停盘归零/结算" in pg.get_attribute("#close-clock", "title"), "0DTE SPXW 标注")
        for mode in ("light", "dark"):
            pg.evaluate(f"document.documentElement.dataset.theme = '{mode}'")
            ok(pg.evaluate("getComputedStyle(document.getElementById('close-clock')).textShadow") == "none", f"{mode} 无阴影")
        # 超过 1 小时: HH:MM:SS (15:00 前手动开启)
        load(14, 20)
        pg.wait_for_function("document.getElementById('close-clock').dataset.level === 'reg'")
        ok(re.fullmatch(r"⏱ 距收盘 01:(?:40:00|39:\d\d)", pg.inner_text("#close-clock")), pg.inner_text("#close-clock"))
        # 非尾盘 + 15:30 前: 常规交易日 15:00~16:00 才显示 -> 14:20 非尾盘隐藏
        load(14, 20, manual=False)
        b.lotto_set({"manual": False}); b._bump(); time.sleep(0.6)
        pg.reload(); pg.wait_for_function("latestState && latestState.lotto && latestState.lotto.clock")
        time.sleep(1.3)
        ok(pg.evaluate("document.getElementById('close-clock').classList.contains('hidden')"), "非尾盘且 > 1h 隐藏")
        load(15, 10, manual=False)
        b.lotto_set({"manual": False}); b._bump()
        pg.reload(); pg.wait_for_function("latestState && latestState.lotto && latestState.lotto.clock")
        pg.wait_for_selector("#close-clock:not(.hidden)")
        ok("距收盘 49:" in pg.inner_text("#close-clock") or "距收盘 50:" in pg.inner_text("#close-clock"), "15:00~16:00 常规显示")
        # 已收盘
        load(16, 10)
        pg.wait_for_function("document.getElementById('close-clock').dataset.level === 'closed'")
        ok(pg.inner_text("#close-clock") == "⏱ 已收盘 (16:00 ET)", pg.inner_text("#close-clock"))
        tt = pg.get_attribute("#close-clock", "title")
        ok("16:1" in tt and "2026-12-18" in tt, f"已收盘悬停 {tt}")
        # (2) 盘后 SPX 预览标注
        pg.click('[data-pair-sym="SPX"]'); pg.wait_for_function("document.querySelector('#pair-chip').innerText.includes('预览下日')")
        ok("0DTE已收盘·预览下日" in pg.inner_text("#pair-chip"), pg.inner_text("#pair-chip"))

        # (1)(4) 条件胶囊 / 提示条 / T 型链
        load(15, 35)
        pg.click('[data-pair-sym="SPX"]'); pg.wait_for_function("document.querySelector('[data-pair-sym=SPX]').classList.contains('active')")
        pg.wait_for_function("document.querySelector('#pair-chip').innerText.includes('SPXW')")
        ok(pg.inner_text("#pair-chip") == "⚡ SPXW · 0DTE <$1.20", pg.inner_text("#pair-chip"))
        ok(pg.evaluate("latestState.pane_codes[0]").count("SPXW261217") == 1 and "C" in pg.evaluate("latestState.pane_codes[0]"), "UI SPXW 0DTE 左图")
        ok("SPXW 0DTE 彩票模式" in pg.inner_text("#lotto-hint-msg") and "0DTE 现金交割" in pg.inner_text("#lotto-hint-badge"), "SPXW 提示条")
        hh = pg.evaluate("document.getElementById('lotto-hint').getBoundingClientRect().height")
        ok(hh <= 30.5, f"提示条高度 {hh}")
        ok(pg.evaluate("getComputedStyle(document.getElementById('lotto-hint')).backdropFilter") .startswith("blur"), "毛玻璃")
        pg.evaluate("openTChainModal(0)")
        pg.wait_for_selector(".lotto-tag")
        ok("⚡ 0DTE LOTTO" in pg.inner_text(".lotto-tag") and "0DTE LOTTO" in pg.inner_text("#tc-pick-tag"), "T 链 0DTE 标签")
        sel = pg.evaluate("document.querySelector('#tc-expiry-select, #tc-exp-select') ? 1 : 0")
        hits = pg.evaluate("[...document.querySelectorAll('.lotto-tag')].map(e => e.closest('td').dataset.code)")
        ok(len(hits) >= 2 and all("SPXW261217" in c for c in hits) and all(0.2 <= px_of("US.SPX", "CALL", num_of(c)) < 1.2 and int(num_of(c)) not in ZOMBIE for c in hits), f"T 链高亮 <1.20 {hits[:4]}")
        ok(any("C" in c.split("2612")[1] for c in hits) and any("P" in c.split("2612")[1] for c in hits), "双侧 Call/Put 高亮")
        pg.keyboard.press("Escape")
        for sym, chip, badge in (("SPY", "⚡ SPY · 1DTE $0.08–$0.35", "1DTE 防强平"), ("QQQ", "⚡ QQQ · 1DTE $0.10–$0.40", "1DTE 防强平"), ("IWM", "⚡ IWM · 1DTE $0.05–$0.25", "1DTE 防强平")):
            pg.click(f'[data-pair-sym="{sym}"]'); pg.wait_for_function(f"document.querySelector('[data-pair-sym={sym}]').classList.contains('active') && document.querySelector('#pair-chip').innerText.includes('{sym}')")
            ok(pg.inner_text("#pair-chip") == chip, f"{sym} 胶囊 {pg.inner_text('#pair-chip')}")
            ok("ETF 1DTE 彩票模式" in pg.inner_text("#lotto-hint-msg") and badge in pg.inner_text("#lotto-hint-badge"), f"{sym} ETF 提示条")
            ok("261218" in pg.evaluate("latestState.pane_codes[0]") and "261218" in pg.evaluate("latestState.pane_codes[1]"), f"{sym} 1DTE 两窗")
        pg.wait_for_function("lottoSettings().underlying === 'IWM'")
        pg.evaluate("openTChainModal(0)"); pg.wait_for_selector(".lotto-tag")
        ok("⚡ 1DTE LOTTO" in pg.inner_text(".lotto-tag") and "1DTE LOTTO" in pg.inner_text("#tc-pick-tag"), "T 链 1DTE 标签")
        pg.keyboard.press("Escape")
        # 胶囊浮层两套规则
        pg.click("#pair-chip"); pg.wait_for_selector("#pair-pop.lotto-pop")
        pp = pg.inner_text("#pair-pop")
        ok("SPXW 尾盘规则" in pp and "0DTE (当日现金交割)" in pp and "SPY / QQQ / IWM 尾盘规则" in pp and "1DTE (次日防强平)" in pp, "浮层两套规则")
        pg.keyboard.press("Escape")
        # 设置面板分区
        pg.evaluate("openSettings('lotto-group')")
        gt = pg.inner_text("#lotto-group")
        ok("SPXW 尾盘规则" in gt and "0DTE (当日现金交割)" in gt and "1DTE (次日防强平)" in gt and pg.is_visible("#lt-qqq-lo") and pg.is_visible("#lt-iwm-hi"), "设置面板分区")
        ok(pg.evaluate("document.querySelectorAll('#lotto-group [data-lotto-und]').length") == 4, "尾盘标的 4 选")
        ok(pg.evaluate("[...document.querySelectorAll('select')].every(s => getComputedStyle(s).display==='none' || s._tsBtn)"), "无裸原生 select")
        pg.evaluate("document.getElementById('ct-modal').classList.add('hidden')")

        # (4) 提前挂单提醒 / 动态无 TP 高亮 / 一键 TP
        pg.click('[data-pair-sym="SPX"]'); pg.wait_for_function("document.querySelector('#pair-chip').innerText.includes('SPXW')")
        call = pg.evaluate("latestState.pane_codes[0]")
        ok(pg.get_attribute("#lotto-hint", "data-state") == "idle" and pg.is_hidden("#lotto-hint-tp"), "空仓: 常规提醒态")
        b.state.positions = [{"code": call, "qty": 2, "side": "LONG", "cost_price": 0.6, "avg_cost": 0.6, "nominal_price": 0.6, "pl_val": 0.0, "today_pl_val": 0.0, "market_val": 120.0, "pl_ratio": 0.0}]
        b._bump()
        pg.wait_for_function("document.getElementById('lotto-hint').dataset.state === 'danger'")
        ok("⚠ 尾盘持仓尚未挂止盈单" in pg.inner_text("#lotto-hint-msg") and pg.is_visible("#lotto-hint-tp") and "立即按预设挂 TP" in pg.inner_text("#lotto-hint-tp"), "有仓无 TP: 告警 + 按钮")
        bg = pg.evaluate("getComputedStyle(document.getElementById('lotto-hint')).backgroundColor")
        ok(bg.startswith("rgba(220, 38, 38"), f"告警红 {bg}")
        with pg.expect_request("**/api/place_bracket", timeout=6000) as ri:
            pg.click("#lotto-hint-tp")
        ok(ri.value.method == "POST", "一键挂 TP 复用 place_bracket")
        b.state.orders = [{"order_id": "T1", "code": call, "trd_side": "SELL", "order_type": "NORMAL", "order_status": "SUBMITTED", "qty": 2, "dealt_qty": 0, "price": 0.9, "aux_price": 0, "remark": "DESK_TP", "create_time": "2026-12-17 15:36:00"}]
        b.state.orders_all = list(b.state.orders)
        b._bump()
        pg.wait_for_function("document.getElementById('lotto-hint').dataset.state === 'idle'")
        ok(True, "已挂 TP 恢复常规态")
        b.state.positions = []; b.state.orders = []; b._bump()
        # 折叠
        pg.click("#lotto-hint-fold")
        ok(pg.evaluate("document.getElementById('lotto-hint').classList.contains('collapsed')"), "可折叠")
        pg.reload(); pg.wait_for_selector("#lotto-hint")
        pg.wait_for_function("latestState && latestState.lotto")
        ok(not pg.evaluate("document.getElementById('lotto-hint').classList.contains('collapsed')"), "刷新后恢复")
        # 市价提醒
        pg.evaluate("setTicketOrderType('MARKET')")
        ok(pg.is_visible("#lotto-mkt-hint") and "尾盘建议切换 Limit" in pg.inner_text("#lotto-mkt-hint"), "Market 提醒")
        pg.click("#lotto-mkt-hint")
        ok(pg.evaluate("ticketOrderType") == "NORMAL" and pg.is_hidden("#lotto-mkt-hint"), "点击切到 Limit")
        # 退出尾盘: 提示条/时钟(>1h外) 隐藏
        b.lotto_set({"manual": False}); b._bump()
        pg.wait_for_function("document.getElementById('lotto-hint').classList.contains('hidden')")
        ok(True, "退出尾盘隐藏提示条")

        # 提示音: 有持仓 05:00 / 02:00 响; 无持仓不响; 静音不响
        load(15, 54, 56, positions=[{"code": b.state.pane_codes[0], "qty": 1, "side": "LONG", "cost_price": 0.6}])
        pg.evaluate("window.__ccBeeps = 0")
        pg.wait_for_function("window.__ccBeeps >= 1", timeout=9000)
        ok(True, "有持仓 05:00 提示音")
        load(15, 54, 56)
        pg.evaluate("window.__ccBeeps = 0"); time.sleep(6)
        ok(pg.evaluate("window.__ccBeeps || 0") == 0, "无持仓默认不响")
        pg.evaluate("ccCfg.sound = 'off'")
        ok(not errs, errs)
        br.close()
    print("ui OK")


if __name__ == "__main__":
    srv, b = start_server()
    backend(b)
    ui(f"http://127.0.0.1:{srv.server_address[1]}", b)
    print(f"ui_test12: {PASS} checks passed")

"""开仓+加仓 账户风险比例 (仓位预算) 测试: 叠加占比计算、三级颜色、一键填最大张数、硬拦截只拦买入不拦平仓、配置持久化、顶栏胶囊。
全部 mock，不连 OpenD、不向任何账户发真实订单。"""
import sys, time, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
import server as S
import ui_test9 as T9
from playwright.sync_api import sync_playwright

S.RISK_FILE = Path(tempfile.mkdtemp()) / "risk_state.json"
S.PROTECT_FILE = S.RISK_FILE.parent / "protection_state.json"
PASS = 0


def ok(cond, msg):
    global PASS
    assert cond, msg
    PASS += 1


def pos(code, qty, cost):
    return {"code": code, "name": "", "qty": qty, "side": "LONG", "cost_price": cost, "nominal_price": cost, "pl_val": 0.0, "today_pl_val": 0.0,
            "market_val": qty * cost * 100, "pl_ratio": 0.0, "avg_cost": cost}


def main():
    srv, b = T9.start_server()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    S.RISK_FILE.unlink(missing_ok=True)
    T9.pick(b, "SPY")
    call, put = b.state.pane_codes[0], b.state.pane_codes[1]
    qqq = "US.QQQ261220C520000"
    for c in (call, put, qqq):
        b.state.quotes[c] = {"bid": 0.99, "ask": 1.00, "mid": 1.0, "last": 1.0}
    b.state.account_info = {"total_assets": 10000.0, "cash": 9000.0, "power": 9000.0}
    b.state.positions = [pos(call, 5, 1.00), pos(qqq, 3, 1.00)]  # SPY 持仓 $500，QQQ 持仓 $300 (不同标的)
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    b.state.orders = [{"order_id": "IB1", "code": put, "name": "", "trd_side": "BUY", "order_type": "NORMAL", "order_status": "FILLED_PART", "qty": 2.0,
                       "dealt_qty": 1.0, "dealt_avg_price": 1.5, "price": 1.5, "aux_price": 0.0, "remark": "DESK_ORDER", "create_time": ts, "updated_time": ts, "err": ""}]
    b.state.orders_all = list(b.state.orders)  # SPY 在途买单剩 1 张 × 1.50 = $150
    calls = []
    b.place_order = lambda **kw: (calls.append(("place", kw["side"])), {"ok": True, "order_id": f"X{len(calls)}"})[1]
    b.flatten_contract = lambda code: (calls.append(("flatten", code)), {"ok": True, "message": "已平仓"})[1]
    with b._lock:
        b._bump("t18")
    with sync_playwright() as p:
        br = p.chromium.launch(channel="msedge")
        ctx = br.new_context(viewport={"width": 1500, "height": 1000})
        pg = ctx.new_page()
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.goto(base)
        pg.wait_for_selector("#budget-bar #budget-pct")
        pg.evaluate("ticketSide = 'BUY'; ticketOrderType = 'LIMIT'; ticketPriceAutoSync = false; el('ticket-price-input').value = '1.00'")

        def setq(q):
            pg.evaluate(f"el('qty-input').value = {q}; refreshTicketCalculations()")
            return pg.evaluate("[document.getElementById('budget-bar').dataset.level, document.getElementById('budget-pct').innerText, document.getElementById('budget-bar').innerText]")

        # ---- 1. 叠加占比: 已用 = SPY 持仓 $500 + 在途买单 $150 = $650 (单标的口径不含 QQQ)
        lv, pct, txt = setq(1)
        ok(pct == "7.5%" and lv == "ok", f"(650+100)/10000 = 7.5% 绿色 {pct} {lv}")
        ok("已用 $650" in txt and "本次 $100" in txt and "/ 12%" in txt, f"文案含已用/本次/上限 {txt!r}")
        ok("剩 $550" in txt and "最多 5 张" in txt, f"剩余额度 = 1200-650，最多 5 张 {txt!r}")
        ok(pg.evaluate("document.getElementById('budget-bar').previousElementSibling.id") == "fee-est-line", "提示条紧贴预估费用行下方")
        lv, pct, txt = setq(4)
        ok(pct == "10.5%" and lv == "warn" and "接近开仓+加仓比例上限" in txt, f"10.5% 琥珀 {pct} {lv}")
        lv, pct, txt = setq(6)
        ok(pct == "12.5%" and lv == "over" and "已超出预设比例 12%" in txt and "多出 $50" in txt, f"12.5% 红色 + 多出 $50 {txt!r}")
        ok(not pg.evaluate("el('main-submit-btn').disabled"), "默认仅提示，不禁用买入")
        # 三级颜色真的不同 (深色 / 浅色均可分辨)
        for mode in ("dark", "light"):
            pg.evaluate(f"document.documentElement.dataset.theme = '{mode}'")
            cols = []
            for q in (1, 4, 6):
                setq(q)
                cols.append(pg.evaluate("getComputedStyle(document.getElementById('budget-pct')).color"))
            ok(len(set(cols)) == 3, f"{mode} 三级颜色互不相同 {cols}")
        pg.evaluate("document.documentElement.dataset.theme = 'dark'")
        # ---- 2. 一键填最大张数
        setq(6)
        pg.click("#budget-max-btn")
        ok(pg.input_value("#qty-input") == "5", f"一键填入最多 5 张 {pg.input_value('#qty-input')}")
        lv, pct, _ = setq(5)
        ok(pct == "11.5%" and lv == "warn", "填入后不超上限")
        # 全账户口径: + QQQ $300
        pg.evaluate("openSettings('budget-group')")
        pg.select_option("#bg-scope", "ACCOUNT")
        pg.wait_for_function("budgetCfg.scope === 'ACCOUNT'")
        lv, pct, txt = setq(1)
        ok(pct == "10.5%" and "全账户" in txt and "已用 $950" in txt, f"全账户口径含 QQQ {pct} {txt!r}")
        pg.select_option("#bg-scope", "SYMBOL")
        # 调整上限 Y / 警戒线
        pg.fill("#bg-cap", "15"); pg.dispatch_event("#bg-cap", "change")
        pg.wait_for_function("budgetCfg.cap === 15")
        lv, pct, txt = setq(6)
        ok("/ 15%" in txt and lv == "warn", f"上限改 15% 后 12.5% 变琥珀 {txt!r}")
        pg.fill("#bg-cap", "12"); pg.dispatch_event("#bg-cap", "change")
        pg.wait_for_function("budgetCfg.cap === 12")

        # ---- 3. 硬拦截: 只拦超限买入，平仓 / 卖出 / Flatten 放行
        pg.select_option("#bg-hard", "1")
        pg.wait_for_function("budgetCfg.hard === true")
        pg.evaluate("document.getElementById('ct-modal').classList.add('hidden')")
        lv, pct, txt = setq(6)
        ok(pg.evaluate("el('main-submit-btn').disabled") and "已禁止买入" in txt, "超限 → 买入按钮禁用并给出原因")
        ok("超限" in pg.inner_text("#submit-main-txt") and "超限禁止下单" in pg.get_attribute("#main-submit-btn", "title"), "主按钮说明原因")
        ok(pg.evaluate("[...document.querySelectorAll('[data-side=\"BUY\"].btn')].every(b => b.disabled)"), "买 @ Bid/Mid/Ask 同步禁用")
        pg.evaluate("quickMarketOrder()")  # Alt+M 市价买入同样拦截
        time.sleep(0.4)
        ok(not any(c[0] == "place" for c in calls), f"超限买单未发送 {calls}")
        # 卖出 / 平仓不受影响
        pg.evaluate("ticketSide = 'SELL'; refreshTicketCalculations()")
        ok(not pg.evaluate("el('main-submit-btn').disabled"), "卖出平仓按钮不受硬拦截影响")
        ok(not pg.evaluate("[...document.querySelectorAll('[data-side=\"SELL\"].btn')].some(b => b.disabled)"), "卖 @ Mid/Bid 可用")
        pg.evaluate("el('qty-input').value = 2; refreshTicketCalculations()")
        pg.click("#main-submit-btn")
        pg.wait_for_function("document.querySelectorAll('#active-orders-list .ao-row').length >= 1")
        time.sleep(0.3)
        ok(("place", "SELL") in calls, f"卖出平仓单放行 {calls}")
        pg.evaluate("flattenWithConfirm(focusedCode())")
        ok(any(c[0] == "flatten" for c in calls), "Flatten 放行")
        # 不超限的买单仍可下
        pg.evaluate("ticketSide = 'BUY'; refreshTicketCalculations()")
        setq(2)
        ok(not pg.evaluate("el('main-submit-btn').disabled"), "未超限买单可下")
        pg.click("#main-submit-btn")
        time.sleep(0.4)
        ok(("place", "BUY") in calls, "未超限买入放行")

        # ---- 4. 顶栏仓位预算胶囊 (全账户: 500 + 300 + 150 = 950)
        pg.wait_for_selector("#hud-budget")
        hud = pg.inner_text("#hud-budget")
        ok("仓位预算" in hud and "9.5%" in hud and "/ 12%" in hud, f"顶栏胶囊 {hud!r}")
        tip = pg.get_attribute("#hud-budget", "title")
        ok("今日净资产 $10,000.00" in tip and "已用 $950.00" in tip and "剩余开仓/加仓额度 $250.00" in tip, f"胶囊悬停明细 {tip!r}")
        ok(pg.evaluate("el('hud-budget').previousElementSibling.id") == "hud-loss", "胶囊位于 Max Loss 进度条旁")

        # ---- 5. 配置持久化
        pg.evaluate("openSettings('budget-group')")
        pg.fill("#bg-warn", "9"); pg.dispatch_event("#bg-warn", "change")
        pg.wait_for_function("budgetCfg.warn === 9")
        pg.reload()
        pg.wait_for_selector("#budget-bar #budget-pct")
        cfg = pg.evaluate("budgetCfg")
        ok(cfg == {"cap": 12, "warn": 9, "scope": "SYMBOL", "hard": True}, f"刷新后配置保留 {cfg}")
        pg.evaluate("openSettings('budget-group')")
        ok(pg.input_value("#bg-cap") == "12" and pg.input_value("#bg-warn") == "9" and pg.evaluate("el('bg-hard').value") == "1", "设置面板回显")
        ok(pg.locator("#budget-group .ts-btn").count() == 2 and pg.locator("#budget-group select.ts-native").count() == 2, "下拉使用 ThemeSelect，无裸原生 select")
        # 默认值 (新用户)
        pg.evaluate("localStorage.removeItem('desk_budget_v1')")
        pg.reload()
        pg.wait_for_selector("#budget-bar #budget-pct")
        ok(pg.evaluate("budgetCfg") == {"cap": 12, "warn": 10, "scope": "SYMBOL", "hard": False}, "默认 警戒 10% / 上限 12% / 单标的 / 仅提示")
        ok(not errs, errs)
        br.close()
    print(f"ui_test18: {PASS} checks passed")


if __name__ == "__main__":
    main()

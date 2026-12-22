"""全局活跃委托面板测试: 跨合约显示 / [全部|当前] 持久化 / 点击切图 / 市价单乐观上屏与终态退场 / 本地托管 SL 展示与取消。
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


def order(oid, code, side, otype="NORMAL", status="SUBMITTED", qty=2, dealt=0, price=1.0):
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    return {"order_id": oid, "code": code, "name": "", "trd_side": side, "order_type": otype, "order_status": status, "qty": float(qty),
            "dealt_qty": float(dealt), "dealt_avg_price": 0.0, "price": price, "aux_price": 0.0, "remark": "DESK_ORDER",
            "create_time": ts, "updated_time": ts, "err": ""}


def push(b, orders, orders_all=None):
    with b._lock:
        b.state.orders = orders
        b.state.orders_all = orders_all if orders_all is not None else list(orders)
        b._bump("t17")


def main():
    srv, b = T9.start_server()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    S.RISK_FILE.unlink(missing_ok=True)
    T9.pick(b, "SPY")
    call, put = b.state.pane_codes[0], b.state.pane_codes[1]
    other = "US.QQQ261220C520000"
    b.trd_ctx = object()  # cancel_order 的本地止损分支只需要「已连接」
    b.state.quotes[call] = {"bid": 1.0, "ask": 1.02, "mid": 1.01, "last": 1.01}
    b.state.quotes[put] = {"bid": 0.9, "ask": 0.92, "mid": 0.91, "last": 0.91}
    b.state.positions = [{"code": call, "name": "c", "qty": 2, "side": "LONG", "cost_price": 1.0, "nominal_price": 1.01, "pl_val": 2.0,
                          "today_pl_val": 2.0, "market_val": 202.0, "pl_ratio": 1.0, "avg_cost": 1.0}]
    b.state.account_info = {"total_assets": 10000.0, "cash": 9000.0, "power": 9000.0}
    push(b, [order("A1", call, "BUY", price=0.95), order("A2", put, "BUY", status="FILLED_PART", qty=4, dealt=1, price=0.9),
             order("A3", other, "SELL", otype="STOP", price=0.5)])
    with sync_playwright() as p:
        br = p.chromium.launch(channel="msedge")
        ctx = br.new_context(viewport={"width": 1500, "height": 1000})
        pg = ctx.new_page()
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.goto(base)
        pg.wait_for_selector("#active-orders-list .ao-row")
        # ---- 1. 跨合约显示全部挂单 (默认「全部」)
        ok(pg.inner_text("#active-orders-list").count("买") >= 2, "有买单行")
        ok(pg.inner_text(".ao-title") .startswith("活跃挂单 ("), "标题: 活跃挂单 (N)")
        ok(pg.inner_text("#ao-count") == "3", f"N=3 {pg.inner_text('#ao-count')}")
        ok(pg.eval_on_selector("#ao-scope button[data-s=ALL]", "e => e.classList.contains('active')"), "默认 全部")
        rows = pg.eval_on_selector_all("#active-orders-list .ao-row", "els => els.map(e => ({code: e.dataset.code, cur: e.classList.contains('ao-cur'), txt: e.innerText}))")
        ok({r["code"] for r in rows} == {call, put, other}, f"跨合约全部显示 {[r['code'] for r in rows]}")
        ok(all(r["cur"] == (r["code"] == call) for r in rows), "仅当前图表合约行带强调色边")
        r2 = next(r for r in rows if r["code"] == put)
        ok("买" in r2["txt"] and "限价" in r2["txt"] and "1/4" in r2["txt"] and "部分成交" in r2["txt"], f"行含方向/类型/已成/总/状态 {r2['txt']!r}")
        r3 = next(r for r in rows if r["code"] == other)
        ok("卖" in r3["txt"] and "止损" in r3["txt"] and "0/2" in r3["txt"] and "等待成交" in r3["txt"], f"止损行 {r3['txt']!r}")
        ok(pg.locator("#active-orders-list .ao-row button[data-work]").count() == 3, "每行有撤单按钮")
        ok("撤单" in pg.inner_text("#active-orders-list .ao-row button[data-work]"), "撤单按钮文案")
        # ---- 切换 [全部 | 当前] + 持久化
        pg.click("#ao-scope button[data-s=CUR]")
        pg.wait_for_function("document.querySelectorAll('#active-orders-list .ao-row').length === 1")
        ok(pg.evaluate("localStorage.getItem('desk_aoscope_v1')") == "CUR", "切换已持久化")
        ok(pg.inner_text("#ao-count") == "1", "当前模式 N=1")
        pg.reload()
        pg.wait_for_selector("#ao-scope")
        pg.wait_for_function("document.querySelector('#ao-scope button[data-s=CUR]').classList.contains('active')")
        ok(pg.locator("#active-orders-list .ao-row").count() == 1, "刷新后仍为「当前」")
        pg.click("#ao-scope button[data-s=ALL]")
        pg.wait_for_function("document.querySelectorAll('#active-orders-list .ao-row').length === 3")
        # ---- 点击其他合约的挂单行 → 切换当前图表
        pg.click(f"#active-orders-list .ao-row[data-code='{put}'] .ao-sym")
        pg.wait_for_function(f"focusedCode() === '{put}'")
        ok(pg.evaluate("focusedCode()") == put, "点击其他合约挂单行切换图表")
        pg.wait_for_function(f"document.querySelector(\"#active-orders-list .ao-row[data-code='{put}']\").classList.contains('ao-cur')")
        ok(not pg.eval_on_selector(f"#active-orders-list .ao-row[data-code='{call}']", "e => e.classList.contains('ao-cur')"), "强调色随之转移")
        # 撤单按钮不触发切图
        pg.evaluate(f"switchFocusedContract('{call}')")
        pg.wait_for_function(f"focusedCode() === '{call}'")

        # ---- 2. 市价单提交即上屏 → 真实状态 → 成交后自动消失
        push(b, [])
        pg.wait_for_function("document.querySelectorAll('#active-orders-list .ao-row').length === 0")
        real_place = b.place_order

        def slow_place(**kw):
            time.sleep(1.2)
            return {"ok": True, "order_id": "M1", "price": 1.02, "message": "已提交"}
        b.place_order = slow_place
        pg.evaluate("ticketOrderType = 'MARKET'; ticketSide = 'BUY'")
        pg.click("#main-submit-btn")
        pg.wait_for_selector("#active-orders-list .ao-pending", timeout=900)
        t = pg.inner_text("#active-orders-list .ao-pending")
        ok("提交中" in t and "市价" in t and "买" in t, f"点击后立即上屏「提交中（市价）」 {t!r}")
        ok(pg.inner_text("#ao-count") == "1", "在途单计入 N")
        time.sleep(1.5)  # 后端返回 order_id=M1，订单已在券商侧排队
        push(b, [order("M1", call, "BUY", otype="MARKET", status="SUBMITTING", qty=1)])
        pg.wait_for_function("document.querySelectorAll('#active-orders-list .ao-pending').length === 0 && document.querySelectorAll('#active-orders-list .ao-row').length === 1")
        t = pg.inner_text("#active-orders-list .ao-row")
        ok("提交中" in t and "市价" in t, f"真实订单接管 (SUBMITTING) {t!r}")
        push(b, [order("M1", call, "BUY", otype="MARKET", status="SUBMITTED", qty=1)])
        pg.wait_for_function("document.querySelector('#active-orders-list .ao-row').innerText.includes('等待成交')")
        push(b, [order("M1", call, "BUY", otype="MARKET", status="FILLED_PART", qty=2, dealt=1)])
        pg.wait_for_function("document.querySelector('#active-orders-list .ao-row').innerText.includes('部分成交')")
        ok(pg.locator("#active-orders-list .ao-row").count() == 1, "市价单部分成交仍保留在活跃区")
        # 终态: FILLED_ALL → 短暂高亮 (~400ms) → 退出
        push(b, [], [order("M1", call, "BUY", otype="MARKET", status="FILLED_ALL", qty=2, dealt=2)])
        pg.wait_for_selector("#active-orders-list .ao-ghost", timeout=1500)
        ok("已成交" in pg.inner_text("#active-orders-list .ao-ghost"), "终态高亮显示「已成交」")
        pg.wait_for_function("document.querySelectorAll('#active-orders-list .ao-row').length === 0", timeout=2000)
        ok(pg.inner_text("#ao-count") == "0", "成交后自动移出，N=0")
        # 提交失败: 在途记录立即撤回
        b.place_order = lambda **kw: (time.sleep(0.6), {"ok": False, "error": "被拒"})[1]
        pg.click("#main-submit-btn")
        pg.wait_for_selector("#active-orders-list .ao-pending", timeout=800)
        pg.wait_for_function("document.querySelectorAll('#active-orders-list .ao-pending').length === 0", timeout=3000)
        ok(pg.locator("#active-orders-list .ao-row").count() == 0, "提交失败 → 在途单撤回")
        # 超价全平: 即时上屏 → 后端核验完成后闪退
        b.flatten_contract = lambda code: (time.sleep(1.2), {"ok": True, "message": "已平仓"})[1]
        pg.evaluate("void flattenWithConfirm(focusedCode())")
        pg.wait_for_selector("#active-orders-list .ao-pending", timeout=800)
        ok("提交中" in pg.inner_text("#active-orders-list .ao-pending") and "卖" in pg.inner_text("#active-orders-list .ao-pending"), f"全平即时上屏 {pg.inner_text(chr(35)+'active-orders-list .ao-pending')!r}")
        pg.wait_for_function("document.querySelectorAll('#active-orders-list .ao-row').length === 0", timeout=4000)
        ok(pg.inner_text("#ao-count") == "0", "全平完成后退场")
        b.place_order = real_place

        # ---- 3. 本地托管 SL: 与券商单并列显示，可取消
        with b._lock:
            b._new_stop(call, 2, 0.80)
            b._local_stops[call]["sl_stage"] = "BE_PROTECTED"
            b._bump("sl")
        push(b, [order("T1", call, "SELL", price=1.3)])
        pg.wait_for_function("document.querySelectorAll('#active-orders-list .ao-row').length === 2")
        loc = pg.inner_text("#active-orders-list .ao-local")
        ok("本地托管 SL" in loc and "0.80" in loc and "0/2" in loc and "BE" in loc, f"本地托管 SL 行 {loc!r}")
        ok(pg.locator("#active-orders-list .ao-row:not(.ao-local)").count() == 1, "券商止盈单并列可见")
        ok(pg.inner_text("#ao-count") == "2", "N 含本地托管单")
        pg.click("#active-orders-list .ao-local button[data-work]")
        pg.wait_for_function("document.querySelectorAll('#active-orders-list .ao-local').length === 0")
        ok(call not in b._local_stops, "一键取消 → 后端本地止损已移除")
        ok(pg.locator("#active-orders-list .ao-row").count() == 1, "取消后仅剩券商单")
        ok(not errs, errs)
        br.close()
    print(f"ui_test17: {PASS} checks passed")


if __name__ == "__main__":
    main()

"""T 型期权链行权价扩容测试: strike_range / 400 分批 / 选约池 / 前端档数切换·ATM 居中 (mock 行情，不发任何订单)"""
import sys, re, time
from pathlib import Path
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ui_test12 as T  # 复用 mock 美东时间 / 隔离的状态文件 / mock 行情
S = T.S
PASS = 0


def ok(cond, msg):
    global PASS
    assert cond, msg
    PASS += 1


class BigCtx(T.FakeCtx):
    """每个到期日 300 个行权价 (SPX 600 只合约 > 400)，并记录每次 get_market_snapshot 的批量"""
    calls = []

    def get_option_chain(self, code, start, end):
        und = "US.SPX" if code == "US..SPX" else code
        step = 5 if und == "US.SPX" else 1
        rows = []
        for i in range(-150, 150):
            k = round(T.SPOT[und] + i * step)
            for kind in ("CALL", "PUT"):
                rows.append({"strike_price": k, "option_type": kind, "code": T.code_of(und, kind, k, start)})
        return T.RET, pd.DataFrame(rows)

    def get_market_snapshot(self, codes):
        BigCtx.calls.append(list(codes))
        return super().get_market_snapshot(codes)


def backend(b):
    ok(S.parse_strike_range("all") == 0 and S.parse_strike_range(80) == 80 and S.parse_strike_range("25") == 25 and S.parse_strike_range("x") == 45 and S.parse_strike_range(9999) == 500, "parse_strike_range")
    ok(S.DEFAULT_STRIKE_RANGE == 45 and S.SNAPSHOT_BATCH == 400, "默认 45 档 / 批量 400")
    T.set_et(2026, 12, 17, 11, 0, 0)
    T.lotto_on(b, False)
    b.quote_ctx = BigCtx()
    # 旧版 ±16 档 -> 33 个行权价; 新默认 ±45 -> 91
    old = b.get_t_option_chain("US.SPY", "", 16)
    ok(old["loaded_strikes"] == 33, "±16 = 33 档 (旧版水平)")
    BigCtx.calls.clear()
    d = b.get_t_option_chain("US.SPY", "")
    ok(d["ok"] and d["loaded_strikes"] == 91 and d["total_strikes"] == 300 and len(d["rows"]) == 91 and d["loaded_strikes"] > old["loaded_strikes"], "默认 ±45 = 91 档")
    ok(len(BigCtx.calls) == 1 and len(BigCtx.calls[0]) == 182, f"默认 1 次快照 182 只: {[len(c) for c in BigCtx.calls]}")
    ok(all(r["call"]["ref"] > 0 and r["put"]["ref"] > 0 for r in d["rows"]), "无丢合约")
    for rng, n in ((25, 51), (80, 161)):
        BigCtx.calls.clear()
        d = b.get_t_option_chain("US.SPY", "", rng)
        ok(d["loaded_strikes"] == n and len(BigCtx.calls) == 1 and len(BigCtx.calls[0]) <= 400, f"±{rng} = {n} 档, 1 次快照 {[len(c) for c in BigCtx.calls]}")
    # ATM 居中: 区间对称
    ks = [r["strike"] for r in b.get_t_option_chain("US.SPY", "", 25)["rows"]]
    ok(ks[25] == 600 and ks[0] == 575 and ks[-1] == 625, "以 ATM 为中心上下各 25 档")
    # all: SPX 600 只 -> 2 批 (400 + 200)，间隔 >= 150ms，不丢合约
    BigCtx.calls.clear()
    t0 = time.time()
    d = b.get_t_option_chain("US.SPX", "", "all")
    el = time.time() - t0
    sizes = [len(c) for c in BigCtx.calls]
    ok(d["ok"] and d["loaded_strikes"] == d["total_strikes"] == 300 and len(d["rows"]) == 300, "all 返回全部 300 档")
    ok(sizes == [400, 200] and d["snapshot_calls"] == 2 and all(s <= 400 for s in sizes), f"all 分批 {sizes}")
    ok(el >= 0.15, f"批间隔 >= 150ms ({el:.3f}s)")
    allc = {c for batch in BigCtx.calls for c in batch}
    ok(len(allc) == 600 and sum(1 for batch in BigCtx.calls for _ in batch) == 600, "600 只合约不重不漏")
    ok(all(r["call"]["code"] and r["call"]["ref"] > 0 for r in d["rows"] if r["call"]["code"]), "全部行情有报价")
    # 频控: 批中被拒绝 -> 报错而不崩
    orig = b._snap_limiter.try_acquire
    n = {"i": 0}
    def lim():
        n["i"] += 1
        return (n["i"] < 2, 3)
    b._snap_limiter.try_acquire = lim
    r = b.get_t_option_chain("US.SPX", "", "all")
    ok(not r["ok"] and "频控" in r["error"], "频控友好报错")
    b._snap_limiter.try_acquire = orig
    # 尾盘: 即使请求 ±25 也至少 ±60 档
    T.set_et(2026, 12, 17, 15, 35, 0)
    d = b.get_t_option_chain("US.SPX", "", 25, True)
    ok(d["loaded_strikes"] == 121, "尾盘链至少 ±60 档")
    # 选约池: 快捷切换 / 尾盘用 >= ±60 档，且单批 <= 400
    T.lotto_on(b, False)
    T.set_et(2026, 12, 17, 11, 0, 0)
    BigCtx.calls.clear()
    r = b.ensure_default_pair("PRICE", 0.8, 1.2, True, "SPY", 1.0)
    ok(r["ok"] and len(BigCtx.calls) == 1 and 200 <= len(BigCtx.calls[0]) <= 400, f"快捷选约池 ±60 档 {[len(c) for c in BigCtx.calls]}")
    T.set_et(2026, 12, 17, 15, 35, 0)
    T.lotto_on(b)
    BigCtx.calls.clear()
    r = b.ensure_default_pair("PRICE", 6, 14, True, "SPX", 10.0)
    far = max(abs(int(T.num_of(c)) - 6000) for batch in BigCtx.calls for c in batch)
    ok(r["ok"] and all(len(c) <= 400 for c in BigCtx.calls) and far >= 300, f"尾盘 SPXW 选约池覆盖远虚值 (最远 {far} 点)")
    print("backend OK")


def ui(base, b):
    from playwright.sync_api import sync_playwright
    b.quote_ctx = BigCtx()
    # 前端用较小链: 沿用 12 的 FakeCtx 即可 (121 个行权价)
    b.quote_ctx = T.FakeCtx()
    T.set_et(2026, 12, 17, 11, 0, 0)
    T.lotto_on(b, False)
    b.ensure_default_pair("PRICE", 0.8, 1.2, True, "SPY", 1.0)
    b._bump()
    with sync_playwright() as p:
        br = p.chromium.launch(channel="msedge")
        ctx = br.new_context(viewport={"width": 1500, "height": 900})
        pg = ctx.new_page()
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.goto(base)
        pg.wait_for_selector("#pair-switch")
        pg.evaluate("localStorage.removeItem('desk_tcrange_v1')")
        pg.reload(); pg.wait_for_selector("#pair-switch")
        pg.wait_for_function("latestState && latestState.pane_codes && latestState.pane_codes[0]")
        pg.evaluate("openTChainModal(0)")
        pg.wait_for_function("document.querySelectorAll('#tchain-tbody tr[data-strike]').length > 0")
        ok(pg.evaluate("document.querySelectorAll('#tchain-tbody tr[data-strike]').length") == 91, "默认 ±45 渲染 91 行")
        ok(pg.get_attribute("#tc-range .seg-btn.active", "data-val") == "45", "±45 默认选中")
        ok(pg.inner_text("#tc-count") == "显示 91 / 121 档", pg.inner_text("#tc-count"))
        centered = """() => { const w = document.querySelector('.tchain-table-wrap'), r = document.querySelector('.spot-divider-row'); if (!r) return false;
            const wr = w.getBoundingClientRect(), rr = r.getBoundingClientRect(), h = w.querySelector('thead').getBoundingClientRect().height;
            const c = wr.top + h + (wr.height - h) / 2; return Math.abs((rr.top + rr.height / 2) - c) < 40; }"""
        pg.wait_for_function(centered, timeout=5000)
        ok(True, "打开后 ATM 自动居中")
        pg.evaluate("document.querySelector('.tchain-table-wrap').scrollTop = 0")
        ok(not pg.evaluate(centered), "手动滚走后不在中心")
        pg.click("#tc-atm-btn"); pg.wait_for_function(centered, timeout=5000)
        ok(True, "⌖ 回到 ATM 生效")
        pg.evaluate("document.querySelector('.tchain-table-wrap').scrollTop = 99999")
        pg.click("#tc-atm-btn"); pg.wait_for_function(centered, timeout=5000)
        ok(True, "从底部回到 ATM")
        # 样式 / 清晰度 / sticky
        st = pg.evaluate("(() => { const th = document.querySelector('.tchain-table thead th'), td = document.querySelector('.tchain-table tbody td.call-cell'); return [getComputedStyle(th).position, getComputedStyle(td).fontVariantNumeric, getComputedStyle(td).textShadow, document.body.classList.contains('num-crisp'), parseFloat(getComputedStyle(td).opacity)]; })()")
        ok(st[0] == "sticky" and "tabular" in st[1] and st[2] == "none" and st[3] and st[4] == 1, f"表头吸顶 + 数字清晰 {st}")
        # 高亮 + 点击选中
        ok(pg.evaluate("document.querySelectorAll('.pick-hit').length") > 0, "常规高亮存在")
        # 顶/底展开行
        ok(pg.evaluate("document.querySelectorAll('.tc-more-row').length") == 2, "顶部/底部各一条展开行")
        ok("点击展开更多行权价（切至 ±80档）" in pg.inner_text(".tc-more-row"), pg.inner_text(".tc-more-row"))
        # 切换档数
        for val, rows, cnt in (("25", 51, "显示 51 / 121 档"), ("80", 121, "显示 121 / 121 档"), ("all", 121, "显示 121 / 121 档"), ("45", 91, "显示 91 / 121 档")):
            pg.click(f'#tc-range [data-val="{val}"]')
            pg.wait_for_function(f"document.querySelector('#tc-count').innerText === '{cnt}' && document.querySelectorAll('#tchain-tbody tr[data-strike]').length === {rows} && !document.querySelector('#tc-range').classList.contains('loading')", timeout=8000)
            ok(json_ls(pg) == val, f"持久化 {val}")
            pg.wait_for_function(centered, timeout=5000)
        ok(pg.evaluate("document.querySelectorAll('.tc-more-row').length") == 2, "±45 后展开行恢复")
        # 点击展开行 -> ±80
        pg.click(".tc-more-row")
        pg.wait_for_function("document.querySelector('#tc-count').innerText === '显示 121 / 121 档'")
        ok(pg.evaluate("document.querySelectorAll('.tc-more-row').length") == 0 and pg.get_attribute("#tc-range .seg-btn.active", "data-val") == "80", "展开行一键扩容, 全量后无展开行")
        # 防连点竞态: 只应用最后一次
        pg.evaluate("""() => { setTcRange('25'); setTcRange('80'); setTcRange('45'); }""")
        pg.wait_for_function("document.querySelector('#tc-count').innerText === '显示 91 / 121 档' && !document.querySelector('#tc-range').classList.contains('loading')", timeout=8000)
        time.sleep(0.8)
        ok(pg.inner_text("#tc-count") == "显示 91 / 121 档" and pg.evaluate("tcRange") == "45", "连点只应用最后一次")
        # 刷新页面后记忆 ±80
        pg.click('#tc-range [data-val="80"]'); pg.wait_for_function("document.querySelector('#tc-count').innerText === '显示 121 / 121 档'")
        pg.reload(); pg.wait_for_selector("#pair-switch"); pg.wait_for_function("latestState && latestState.pane_codes && latestState.pane_codes[0]")
        pg.evaluate("openTChainModal(0)"); pg.wait_for_function("document.querySelectorAll('#tchain-tbody tr[data-strike]').length > 0")
        ok(pg.get_attribute("#tc-range .seg-btn.active", "data-val") == "80" and pg.inner_text("#tc-count") == "显示 121 / 121 档", "刷新后记忆档数")
        pg.click('#tc-range [data-val="45"]'); pg.wait_for_function("document.querySelector('#tc-count').innerText === '显示 91 / 121 档'")
        # 点击选中合约
        before = pg.evaluate("latestState.pane_codes[0]")
        code = pg.evaluate("[...document.querySelectorAll('.pick-hit')].map(e => e.dataset.code).filter(c => c && c !== latestState.pane_codes[0])[0]")
        pg.click(f'td.pick-hit[data-code="{code}"]')
        pg.wait_for_function("document.getElementById('chain-modal').classList.contains('hidden')")
        ok(pg.evaluate("latestState.pane_codes[0]") == code and code != before, "点击合约选中到窗口")
        # 浅色主题下无裁切
        pg.evaluate("document.documentElement.dataset.theme = 'light'; openTChainModal(0)")
        pg.wait_for_function("document.querySelectorAll('#tchain-tbody tr[data-strike]').length > 0")
        box = pg.evaluate("(() => { const r = document.querySelector('.tchain-header').getBoundingClientRect(); const els = [...document.querySelectorAll('.tchain-header *')].filter(e => e.offsetParent); return [Math.max(...els.map(e => e.getBoundingClientRect().right)), innerWidth, r.right]; })()")
        ok(box[0] <= box[1] + 1, f"浅色头部无溢出 {box}")
        pg.keyboard.press("Escape")
        # 尾盘: 高亮仍可用 (后端至少 ±60 档)
        pg.evaluate("document.documentElement.dataset.theme = 'dark'")
        T.set_et(2026, 12, 17, 15, 35, 0)
        T.lotto_on(b)
        b.ensure_default_pair("PRICE", 6, 14, True, "SPX", 10.0); b._bump()
        pg.reload(); pg.wait_for_selector("#pair-switch"); pg.wait_for_function("latestState && latestState.lotto && latestState.lotto.active && latestState.pane_codes[0]")
        pg.evaluate("setTcRange('25')")
        pg.evaluate("openTChainModal(0)"); pg.wait_for_selector(".lotto-tag", timeout=8000)
        ok(pg.evaluate("document.querySelectorAll('.lotto-tag').length") >= 2 and "0DTE LOTTO" in pg.inner_text("#tc-pick-tag"), "尾盘 ±25 请求仍高亮 0DTE LOTTO")
        ok(not errs, errs)
        br.close()
    print("ui OK")


def json_ls(pg):
    import json
    return str(json.loads(pg.evaluate("localStorage.getItem('desk_tcrange_v1')"))["range"])


if __name__ == "__main__":
    srv, b = T.start_server()
    backend(b)
    ui(f"http://127.0.0.1:{srv.server_address[1]}", b)
    print(f"ui_test13: {PASS} checks passed")

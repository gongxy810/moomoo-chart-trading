"""四标的快捷 2-View 选约切换器测试 (全部使用 mock 行情/券商，不连接 OpenD、不向真实账户发单)"""
import sys, threading, time, json
from pathlib import Path
from http.server import ThreadingHTTPServer
import pandas as pd
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import server as S
import tempfile
S.RISK_FILE = Path(tempfile.mkdtemp()) / "risk_state.json"  # 不读写用户真实状态文件 (避免手动尾盘等设置影响测试)
S.PROTECT_FILE = S.RISK_FILE.parent / "protection_state.json"
from playwright.sync_api import sync_playwright

RET = S.RET_OK
SPOT = {"US.SPY": 600.0, "US.QQQ": 520.0, "US.IWM": 220.0, "US.SPX": 6000.0}
EXP = [time.strftime("%Y-%m-%d", time.localtime(time.time() + 86400 * 3)), time.strftime("%Y-%m-%d", time.localtime(time.time() + 86400 * 9))]
CALLS = []


def price_of(und, kind, k):  # 简单模型: 离平值越远越便宜，delta 随之变化
    spot = SPOT[und]
    d = (k - spot) / spot * (1 if kind == "CALL" else -1)
    scale = 10 if und == "US.SPX" else 1
    px = max(0.05, (1.0 - d * 60) * scale)
    delta = max(0.02, min(0.98, 0.5 - d * 12))
    return round(px, 2), delta


def code_of(und, kind, k):
    root = "SPXW" if und == "US.SPX" else und[3:]
    return f"US.{root}{EXP[0][2:].replace('-', '')}{kind[0]}{int(k * 1000)}"


class FakeCtx:
    def get_option_expiration_date(self, code):
        return RET, pd.DataFrame({"strike_time": EXP})

    def get_option_chain(self, code, start, end):
        und = "US.SPX" if code == "US..SPX" else code
        step = 5 if und == "US.SPX" else 1
        rows = []
        for i in range(-30, 31):
            k = round(SPOT[und] + i * step)
            for kind in ("CALL", "PUT"):
                rows.append({"strike_price": k, "option_type": kind, "code": code_of(und, kind, k)})
        return RET, pd.DataFrame(rows)

    def get_market_snapshot(self, codes):
        out = []
        for c in codes:
            if c in SPOT:
                out.append({"code": c, "last_price": SPOT[c], "prev_close_price": SPOT[c]})
                continue
            m = __import__("re").match(r"US\.([A-Z]+)\d{6}([CP])(\d+)", c)
            root, kd, k = m.group(1), "CALL" if m.group(2) == "C" else "PUT", int(m.group(3)) / 1000
            und = "US.SPX" if root == "SPXW" else f"US.{root}"
            px, delta = price_of(und, kd, k)
            out.append({"code": c, "bid_price": px - 0.02, "ask_price": px + 0.02, "last_price": px, "prev_close_price": px,
                        "option_delta": delta if kd == "CALL" else -delta, "volume": 10, "option_open_interest": 10})
        return RET, pd.DataFrame(out)


def start_server():
    b = S.BRIDGE
    b.quote_ctx = FakeCtx()
    b._reconcile_subscriptions = lambda: None
    b._snap_limiter.try_acquire = lambda: (True, 0)
    b._underlying_spot = lambda u: (SPOT.get(u, SPOT.get("US.SPY") * (10 if u == "US.SPX" else 1)), 0, 0, "")
    S.live_expirations = lambda e: e
    b.state.connected = True
    b.state.view_count = 1
    srv = ThreadingHTTPServer(("127.0.0.1", 0), S.DeskRequestHandler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, b


def pick(b, sym, mode="PRICE", lo=None, hi=None):
    d = {"SPY": (0.8, 1.2), "QQQ": (0.8, 1.5), "IWM": (0.5, 1.2), "SPX": (6, 14)}[sym]
    lo, hi = (lo, hi) if lo else (d if mode == "PRICE" else (0.25, 0.45))
    return b.ensure_default_pair(mode, lo, hi, True, sym, sum(d) / 2)


def backend_tests(b):
    for sym in ("SPX", "SPY", "QQQ", "IWM"):
        r = pick(b, sym)
        assert r["ok"] and r["underlying"] == sym, r
        call, put = r["codes"]
        assert call.endswith(tuple("C%d" % i for i in range(10))) or "C" in call
        assert b.state.pane_codes[0] == call and b.state.pane_codes[1] == put and b.state.view_count >= 2
        und = "US.SPX" if sym == "SPX" else f"US.{sym}"
        root = "SPXW" if sym == "SPX" else sym
        assert call.startswith(f"US.{root}") and "C" in call and "P" in put, (call, put)
        ref = [price_of(und, "CALL", int(call.split("C")[-1]) / 1000)[0], price_of(und, "PUT", int(put.split("P")[-1]) / 1000)[0]]
        lo, hi = {"SPY": (0.8, 1.2), "QQQ": (0.8, 1.5), "IWM": (0.5, 1.2), "SPX": (6, 14)}[sym]
        assert all(lo <= v <= hi for v in ref), (sym, ref)
    # SPX 不误用 SPY 区间: SPX 价格应远高于 1.2
    spx = pick(b, "SPX")
    assert price_of("US.SPX", "CALL", int(spx["codes"][0].split("C")[-1]) / 1000)[0] > 5
    # Delta 模式: 四标的一致按 |delta| 选
    for sym in ("SPX", "SPY", "QQQ", "IWM"):
        r = pick(b, sym, "DELTA")
        und = "US.SPX" if sym == "SPX" else f"US.{sym}"
        for c, kd in ((r["codes"][0], "CALL"), (r["codes"][1], "PUT")):
            dl = price_of(und, kd, int(c.split(kd[0])[-1]) / 1000)[1]
            assert 0.25 <= dl <= 0.45, (sym, kd, dl)
    # 区间过窄 -> 兜底最接近
    r = pick(b, "SPY", "PRICE", 50.0, 51.0)
    assert r["ok"] and r["inside"] is False and "最接近" in r["message"]
    # 缺 Delta -> 价格兜底不报错
    orig = FakeCtx.get_market_snapshot
    def nodelta(self, codes):
        ret, df = orig(self, codes)
        if "option_delta" in df: df["option_delta"] = 0.0
        return ret, df
    FakeCtx.get_market_snapshot = nodelta
    r = pick(b, "QQQ", "DELTA")
    FakeCtx.get_market_snapshot = orig
    assert r["ok"] and r["fallback"] and "Delta 暂缺" in r["message"], r
    # 过期请求被丢弃
    b._pair_latest = 0
    new = b.ensure_default_pair("PRICE", 0.8, 1.2, True, "SPY", 1.0, 200)
    old = b.ensure_default_pair("PRICE", 6, 14, True, "SPX", 10.0, 100)
    assert new["changed"] and old.get("stale") and "SPY" in b.state.pane_codes[0], (new, old)
    # 持仓合约被切走: 不撤保护单，返回 busy_prev
    b._pair_latest = 0
    cur = pick(b, "SPY")["codes"][0]
    b.state.positions = [{"code": cur, "qty": 1}]
    r = pick(b, "QQQ")
    assert cur in r["busy_prev"] and b.state.positions and b.state.positions[0]["code"] == cur
    b.state.positions = []
    print("backend OK")


def ui_tests(base, b):
    with sync_playwright() as p:
        br = p.chromium.launch(channel="msedge")
        pg = br.new_page(viewport={"width": 1500, "height": 900})
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.goto(base)
        pg.wait_for_selector("#pair-switch")
        # 无裸露可见原生 select: 均被 ThemeSelect 接管 (隐藏)
        assert pg.evaluate("[...document.querySelectorAll('select')].every(s => getComputedStyle(s).display==='none' || s._tsBtn)")
        for sym in ("SPX", "QQQ", "IWM", "SPY"):
            pg.click(f'[data-pair-sym="{sym}"]')
            pg.wait_for_selector(f'[data-pair-sym="{sym}"].active')
            assert pg.input_value("#view-count-select") == "2"
            assert pg.input_value("#watchlist-select") == f"US.{sym}"
            assert pg.evaluate("document.querySelectorAll('.pair-seg.active').length") == 1
            codes = b.state.pane_codes[:2]
            assert "C" in codes[0] and "P" in codes[1]
        # SPX 价格胶囊使用独立区间
        pg.click('[data-pair-sym="SPX"]'); pg.wait_for_selector('[data-pair-sym="SPX"].active')
        assert "$6.00–$14.00" in pg.inner_text("#pair-chip"), pg.inner_text("#pair-chip")
        # 胶囊浮层: 修改 Min/Max 并应用
        pg.click("#pair-chip"); pg.wait_for_selector("#pair-pop")
        pg.fill("#pp-lo", "8"); pg.fill("#pp-hi", "10")
        box = pg.eval_on_selector("#pair-pop", "e => { const r = e.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom, innerWidth, innerHeight]; }")
        assert box[0] >= 0 and box[2] <= box[4] and box[3] <= box[5]
        pg.click("#pp-apply"); pg.wait_for_selector("#pair-pop", state="detached")
        pg.wait_for_function("document.querySelector('#pair-chip').innerText.includes('$8.00–$10.00')")
        stored = json.loads(pg.evaluate("localStorage.getItem('desk_pick_v1')"))
        assert stored["price"]["SPX"] == [8, 10] and stored["price"]["SPY"] == [0.8, 1.2]
        # Esc / 点外部关闭
        pg.click("#pair-chip"); pg.wait_for_selector("#pair-pop"); pg.keyboard.press("Escape")
        pg.wait_for_selector("#pair-pop", state="detached")
        pg.click("#pair-chip"); pg.wait_for_selector("#pair-pop"); pg.mouse.click(700, 500)
        pg.wait_for_selector("#pair-pop", state="detached")
        # 切换为 |Delta| 模式
        pg.click("#pair-chip"); pg.wait_for_selector("#pair-pop")
        pg.select_option("#pp-mode", "DELTA"); pg.click("#pp-apply")
        pg.wait_for_function("document.querySelector('#pair-chip').innerText.includes('|Δ| 0.25–0.45')")
        # T 型链高亮同步 (按 |Delta| 区间)
        pg.evaluate("openTChainModal(0)")
        pg.wait_for_selector(".pick-hit")
        assert "|Delta| 0.25~0.45" in pg.inner_text("#tc-pick-tag") and "SPX" in pg.inner_text("#tc-pick-tag")
        pg.keyboard.press("Escape")
        # ↺ 重抓
        before = len(CALLS)
        pg.click("#pair-refresh-btn"); pg.wait_for_function("!document.querySelector('#pair-refresh-btn .pair-spin')")
        # 快速连点: 仅最后一次生效
        pg.evaluate("""() => { switchPair('SPX'); switchPair('QQQ'); switchPair('IWM'); }""")
        pg.wait_for_function("document.querySelector('[data-pair-sym=IWM]').classList.contains('active')")
        time.sleep(1.0)
        assert pg.evaluate("pairActiveSym()") == "IWM" and "IWM" in b.state.pane_codes[0]
        # 旧版配置迁移
        pg.evaluate("localStorage.setItem('desk_pick_v1', JSON.stringify({mode:'PRICE', priceLo:0.9, priceHi:1.3}))")
        pg.reload(); pg.wait_for_selector("#pair-switch")
        assert pg.evaluate("pickCfg.price.SPY.join()") == "0.9,1.3" and pg.evaluate("pickCfg.price.SPX.join()") == "6,14"
        # 设置面板: 4 组价格 + 启动标的
        pg.evaluate("openSettings('pick-group')")
        for k in ("SPX", "SPY", "QQQ", "IWM"):
            assert pg.is_visible(f"#pick-p-{k}-lo")
        # 主题 / 浅色模式下无裁切
        for mode in ("light", "dark"):
            pg.evaluate("document.getElementById('ct-modal').classList.add('hidden')")
            pg.evaluate(f"document.documentElement.dataset.theme = '{mode}'")
            pg.click("#pair-chip"); pg.wait_for_selector("#pair-pop")
            r = pg.eval_on_selector("#pair-switch", "e => { const r = e.getBoundingClientRect(); return [r.right, innerWidth]; }")
            assert r[0] <= r[1], r
            pg.screenshot(path=str(Path(__file__).parent / f"pair_{mode}.png"))
            pg.keyboard.press("Escape")
        assert not errs, errs
        br.close()
    print("ui OK")


if __name__ == "__main__":
    srv, b = start_server()
    backend_tests(b)
    ui_tests(f"http://127.0.0.1:{srv.server_address[1]}", b)

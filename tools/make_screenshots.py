"""Render the 100% mock README screenshots into docs/assets/ (headless browser, fake quotes, demo equity $25,000).
No OpenD connection, no real account, no orders. Usage:  python tools/make_screenshots.py
"""
import sys, time, math, random, tempfile
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
import ui_test12 as T  # mock ET clock, isolated state files, fake option chains/quotes
S = T.S
OUT = ROOT / "docs" / "assets"
OUT.mkdir(parents=True, exist_ok=True)
EQUITY = 25000.0
VIEW = {"width": 1600, "height": 940}


def fill_bars(b, code, base, seed, n=240, vol=0.012):
    """Deterministic synthetic 1-minute candles ending at the mocked ET 'now'."""
    rnd = random.Random(seed)
    end = int(S.now_et().timestamp()) // 60 * 60
    px, bars = base, []
    for i in range(n):
        o = px
        px = max(0.08, px * (1 + rnd.gauss(0.0, vol) + 0.06 * math.sin(i / 17.0) * vol))
        hi, lo = max(o, px) * (1 + abs(rnd.gauss(0, vol / 2))), min(o, px) * (1 - abs(rnd.gauss(0, vol / 2)))
        bars.append({"time": end - (n - 1 - i) * 60, "open": round(o, 2), "high": round(hi, 2), "low": round(lo, 2), "close": round(px, 2), "volume": int(200 + rnd.random() * 900)})
    with b._lock:
        b.state.bars[f"{code}|1m"] = bars
        b._bar_gen[f"{code}|1m"] = b._bar_gen.get(f"{code}|1m", 0) + 1
    return bars[-1]["close"]


def quote(b, code, last):
    b.state.quotes[code] = {"code": code, "bid": round(last - 0.01, 2), "ask": round(last + 0.01, 2), "mid": last, "last": last, "_ts": time.time()}


def order(oid, code, side, qty, price, remark=""):
    return {"order_id": oid, "code": code, "trd_side": side, "order_type": "NORMAL", "order_status": "SUBMITTED", "qty": qty, "dealt_qty": 0,
            "price": price, "aux_price": 0, "remark": remark, "create_time": "2026-12-17 11:40:00"}


def prepare(b, sym, h, mi, sec=0, lotto=False, positions=True, bases=(1.10, 1.02)):
    T.set_et(2026, 12, 17, h, mi, sec)
    T.lotto_on(b, lotto)
    r = b.ensure_default_pair("PRICE", 0.8, 1.2, True, sym, 1.0)
    call, put = r["codes"]
    b.state.view_count = 2
    b.state.account_info = {"total_assets": EQUITY, "cash": EQUITY * 0.9, "power": EQUITY * 0.9}
    last_c = fill_bars(b, call, bases[0], 11)
    last_p = fill_bars(b, put, bases[1], 23)
    quote(b, call, last_c); quote(b, put, last_p)
    b.state.positions, b.state.orders = [], []
    b._local_stops.clear()
    if positions:
        cost = round(last_c * 0.97, 2)
        b.state.positions = [{"code": call, "qty": 4, "side": "LONG", "cost_price": cost, "avg_cost": cost, "nominal_price": last_c, "pl_val": round((last_c - cost) * 400, 2),
                              "today_pl_val": 0.0, "market_val": round(last_c * 400, 2), "pl_ratio": round((last_c / cost - 1) * 100, 2)}]
        b.state.orders = [order("T1", call, "SELL", 3, round(cost * 1.18, 2), "DESK_TP1"), order("T2", call, "SELL", 1, round(cost * 1.45, 2), "DESK_TP2"),
                          order("L1", put, "BUY", 2, round(last_p * 0.93, 2))]
        b._new_stop(call, 4, round(cost * 0.80, 2), tp1_oid="T1")
    b.state.orders_all = list(b.state.orders)
    ts = S.now_et().strftime("%Y-%m-%d %H:%M:%S")
    deals = [{"id": "deal-1", "order_id": "B1", "code": call, "side": "BUY", "qty": 3, "price": 0.62, "time": time.time(), "time_str": ts},
             {"id": "deal-2", "order_id": "S1", "code": call, "side": "SELL", "qty": 3, "price": 0.98, "time": time.time() + 1, "time_str": ts}]
    b._upsert_deals(deals)
    b._risk_update("SIMULATE", EQUITY, deals)
    b._bump()
    return call, put


def new_page(br, base, theme="dark", studies=True):
    ctx = br.new_context(viewport=VIEW, device_scale_factor=2, timezone_id="America/New_York", locale="en-US")
    cfg = '{"mode":"%s","accent":"rose"}' % theme
    ctx.add_init_script(f"localStorage.setItem('desk_theme_v1', '{cfg}'); localStorage.setItem('desk_tip_off', '1'); localStorage.setItem('desk_study_tip_v1', JSON.stringify({{dismissed:true}}));")
    pg = ctx.new_page()
    pg.goto(base)
    pg.wait_for_selector("#pair-switch")
    pg.wait_for_function("latestState && latestState.pane_codes && latestState.pane_codes[0] && panes.length >= 2")
    if studies:
        pg.evaluate("['ideal','volume','wtx','esrsi'].forEach(k => toggleStudy(k, true))")
    time.sleep(2.5)
    return ctx, pg


def shot(pg, name, clip=None):
    pg.mouse.move(VIEW["width"] - 5, VIEW["height"] - 5)
    time.sleep(0.8)
    pg.screenshot(path=str(OUT / name), clip=clip or {"x": 0, "y": 0, **VIEW})
    print("wrote", name)


def main():
    from playwright.sync_api import sync_playwright
    srv, b = T.start_server()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    with sync_playwright() as p:
        br = p.chromium.launch(channel="msedge")
        # 1) hero: dark + pink, 2-View SPY, all indicators green, Limit / TP1 / TP2 / SL lines
        prepare(b, "SPY", 11, 42)
        ctx, pg = new_page(br, base, "dark")
        shot(pg, "hero-dark-pink.png")
        # 2) light theme
        pg.evaluate("setTheme({ mode: 'light' })"); time.sleep(1.5)
        shot(pg, "theme-light.png")
        ctx.close()
        # 3) option chain +-45 strikes, ATM centered, highlights
        ctx, pg = new_page(br, base, "dark", studies=False)
        pg.evaluate("openTChainModal(0)")
        pg.wait_for_function("document.querySelectorAll('#tchain-tbody tr[data-strike]').length > 0")
        time.sleep(2.0)
        shot(pg, "option-chain-highlight.png")
        ctx.close()
        # 4) end-of-day Lotto: SPXW 0DTE, 16:00 ET countdown, pre-order reminder
        prepare(b, "SPX", 15, 52, 40, lotto=True, positions=False, bases=(0.85, 0.70))
        ctx, pg = new_page(br, base, "dark", studies=True)
        pg.wait_for_function("latestState.lotto && latestState.lotto.active")
        time.sleep(1.0)
        shot(pg, "eod-lotto-mode.png")
        ctx.close()
        # 5) settings: regions / CBOE fees / risk breakers / discipline locks
        prepare(b, "SPY", 11, 42, positions=False)
        ctx, pg = new_page(br, base, "dark", studies=False)
        big = {"width": VIEW["width"], "height": 1500}
        pg.set_viewport_size(big)
        pg.evaluate("openSettings('fee-region')")
        time.sleep(1.2)
        import base64
        def grab(sel):
            pg.evaluate("(s)=>document.querySelector(s).scrollIntoView({block:'start'})", sel); time.sleep(0.4)
            return base64.b64encode(pg.locator(sel).screenshot()).decode()
        # fee group with the 4-tier region dropdown popped open
        pg.evaluate("document.getElementById('fee-region').scrollIntoView({block:'center'})"); time.sleep(0.4)
        pg.locator("#fee-group .ts-btn").first.click(); time.sleep(0.6)
        pg.add_style_tag(content="#ct-modal, #ct-modal .set-group:not(#fee-group) {backdrop-filter:none !important} #ct-modal .modal-body, #ct-modal .modal-card, #ct-modal > div {background:#0d1117 !important; background-image:none !important}"); time.sleep(0.2)
        gb = pg.locator("#fee-group").bounding_box(); pb = pg.locator("#ts-pop").bounding_box()
        y0 = gb["y"]; y1 = gb["y"] + gb["height"]
        fee = base64.b64encode(pg.screenshot(clip={"x": gb["x"], "y": y0, "width": gb["width"], "height": gb["height"]})).decode()
        pop = base64.b64encode(pg.screenshot(clip={"x": pb["x"], "y": pb["y"], "width": pb["width"], "height": pb["height"]})).decode()
        pop_dx, pop_dy, fee_w = pb["x"] - gb["x"], pb["y"] - y0, gb["width"]
        pg.evaluate("tsClose()"); time.sleep(0.3)
        risk = grab("#risk-group")
        pg.evaluate("document.querySelector('#guard-group').scrollIntoView({block:'start'})"); time.sleep(0.4)
        gg = pg.locator("#guard-group").bounding_box()
        guard = base64.b64encode(pg.screenshot(clip={"x": gg["x"], "y": gg["y"], "width": gg["width"], "height": min(gg["height"], 640, 1500 - gg["y"] - 4)})).decode()
        k = 1512 / 3 / fee_w  # scale of one column (css px of the composite per source px)
        fee_html = (f"<div style='position:relative;flex:1;min-width:0'><img style='width:100%;display:block;border-radius:10px' src='data:image/png;base64,{fee}'>"
                    f"<img style='position:absolute;left:{pop_dx / fee_w * 100:.3f}%;top:{pop_dy * k:.1f}px;width:{pb['width'] / fee_w * 100:.3f}%;border-radius:10px;box-shadow:0 8px 24px #000a' src='data:image/png;base64,{pop}'></div>")
        html = ("<body style='margin:0;background:#0d1117;padding:24px;display:flex;gap:20px;align-items:flex-start;width:1560px;overflow:hidden'>" + fee_html
                + "".join(f"<img style='flex:1;min-width:0;width:33%;border-radius:10px' src='data:image/png;base64,{x}'>" for x in (risk, guard)) + "</body>")
        pc = br.new_context(viewport={"width": 1600, "height": 900}, device_scale_factor=2)
        pp = pc.new_page(); pp.set_content(html); time.sleep(0.6)
        pp.screenshot(path=str(OUT / "settings-risk-fees.png"), full_page=True)
        pc.close()
        print("wrote settings-risk-fees.png")
        ctx.close()
        br.close()


if __name__ == "__main__":
    main()

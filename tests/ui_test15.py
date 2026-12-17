"""可拖拽布局测试: 副图分隔线 (同步/钳制/双击复位/持久化) + 下单面板宽度 (钳制/DPR 重算/复位/持久化)。纯 mock，不发订单"""
import sys, json, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import ui_test12 as T
PASS = 0


def ok(c, m):
    global PASS
    assert c, m
    PASS += 1


FAKE = "{times: [], wtx: {wt1: [], wt2: [], hist: [], direction: []}, esrsi: {k: [], d: []}}"
SETUP = f"""() => {{
  window.refreshPaneStudies = () => {{}};
  studyCfg.wtx.enabled = true; studyCfg.esrsi.enabled = true;
  for (let i = 0; i < 2; i++) {{ panes[i].studyData = {FAKE}; applyStudiesToChart(i, panes[i].studyData); }}
}}"""


def info(pg, i):
    return pg.evaluate(f"panes[{i}].chart.subInfo()")


def meta(pg, i):
    return pg.evaluate(f"(() => {{ const c = panes[{i}].chart; const s = c.subInfo(); return {{...s, plot: c.plotRange()}}; }})()")


def drag(pg, sel, dy, steps=8, release=True):
    bb = pg.locator(sel).bounding_box()
    x, y = bb["x"] + 40, bb["y"] + bb["height"] / 2
    pg.mouse.move(x, y); pg.mouse.down()
    pg.mouse.move(x, y + dy, steps=steps)
    if release:
        pg.mouse.up()


def main():
    from playwright.sync_api import sync_playwright
    srv, b = T.start_server()
    T.set_et(2026, 12, 17, 11, 0, 0)
    T.lotto_on(b, False)
    b.ensure_default_pair("PRICE", 0.8, 1.2, True, "SPY", 1.0)
    b._bump()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    with sync_playwright() as p:
        br = p.chromium.launch(channel="msedge")
        ctx = br.new_context(viewport={"width": 1500, "height": 900}, device_scale_factor=1.5)
        pg = ctx.new_page(); errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.goto(base); pg.wait_for_selector("#pair-switch")
        pg.evaluate("localStorage.removeItem('desk_subh_v1'); localStorage.removeItem('desk_deskw_v1')")
        pg.reload(); pg.wait_for_selector("#pair-switch")
        pg.wait_for_function("panes.length >= 2 && latestState && latestState.view_count >= 2")
        # ---- 无副图时没有分隔线; 仅一个副图时只有一条 ----
        ok(pg.evaluate("document.querySelectorAll('.sub-split').length") == 0, "无副图无分隔线")
        pg.evaluate(f"() => {{ window.refreshPaneStudies = () => {{}}; studyCfg.wtx.enabled = true; for (let i = 0; i < 2; i++) {{ applyStudiesToChart(i, {FAKE}); }} }}")
        pg.wait_for_function("document.querySelectorAll('#pane-wrap-0 > .sub-split').length === 1")
        ok(pg.evaluate("document.querySelectorAll('#pane-wrap-1 > .sub-split').length") == 1, "只显示已开启副图的分隔线 (1 条)")
        pg.evaluate(SETUP)
        pg.wait_for_function("document.querySelectorAll('#pane-wrap-0 > .sub-split').length === 2 && document.querySelectorAll('#pane-wrap-1 > .sub-split').length === 2")
        ok(True, "两副图 → 每窗 2 条分隔线")
        # 光标与悬停强调色
        cur = pg.evaluate("getComputedStyle(document.querySelector('.sub-split')).cursor")
        ok(cur == "ns-resize", f"光标 {cur}")
        hb = pg.locator("#pane-wrap-0 > .sub-split").first.bounding_box()
        ok(9 <= hb["height"] <= 11, f"热区高度 {hb['height']}")
        pg.mouse.move(hb["x"] + 40, hb["y"] + 5); time.sleep(0.4)
        ok(float(pg.evaluate("getComputedStyle(document.querySelector('.sub-split'), '::after').opacity")) > 0.5, "悬停显示强调色细条")
        pg.mouse.move(5, 5)
        d0 = meta(pg, 0)
        ok(len(d0["heights"]) == 2 and d0["keys"] == ["wt", "es"], "两个副图")
        # ---- 拖动 W1 的主图/副图分隔线: 两窗同步 ----
        drag(pg, "#pane-wrap-0 > .sub-split >> nth=0", -50, release=False)
        ok(pg.evaluate("document.body.classList.contains('layout-dragging')") and pg.evaluate("getComputedStyle(document.querySelector('.pane-overlay')).pointerEvents") == "none", "拖拽期间锁定 (overlay 不接收事件)")
        pg.evaluate("window.__x = 0"); pg.mouse.wheel(0, 300)
        ok(pg.evaluate("panes[0].chart.subInfo().heights[0]") > d0["heights"][0], "拖拽中滚轮不改变布局")
        pg.mouse.up()
        a, c = meta(pg, 0), meta(pg, 1)
        ok(a["heights"][0] > d0["heights"][0] + 30, f"副图变高 {d0['heights']} -> {a['heights']}")
        ok(a["heights"] == c["heights"] and a["dividers"] == c["dividers"] and a["plot"] == c["plot"], "W1/W2 副图高度与分隔线一致 (时间轴齐平)")
        ok(not pg.evaluate("document.body.classList.contains('layout-dragging')"), "释放后解锁")
        # 在 W2 上拖: 同样同步
        drag(pg, "#pane-wrap-1 > .sub-split >> nth=0", 25)
        a2, c2 = meta(pg, 0), meta(pg, 1)
        ok(a2["heights"] == c2["heights"] and a2["heights"][0] < a["heights"][0], "拖 W2 同步到 W1")
        # 副图之间的分隔线: 总高不变
        s_before = sum(meta(pg, 0)["heights"])
        drag(pg, "#pane-wrap-0 > .sub-split >> nth=1", 20)
        m = meta(pg, 0)
        ok(abs(sum(m["heights"]) - s_before) <= 2 and m["heights"] == meta(pg, 1)["heights"], f"副图间拖动总高不变 {m['heights']}")
        # ---- 钳制 ----
        drag(pg, "#pane-wrap-0 > .sub-split >> nth=0", -3000, steps=5)
        m = meta(pg, 0); avail = m["avail"]; plotH = m["plot"][1] - m["plot"][0]
        ok(all(h <= 0.42 * avail + 1 for h in m["heights"]), f"副图 <= 42% {m['heights']} / {avail}")
        ok(plotH >= 0.349 * avail, f"主图 >= 35% ({plotH}/{avail})")
        drag(pg, "#pane-wrap-0 > .sub-split >> nth=0", 3000, steps=5)
        m = meta(pg, 0); avail = m["avail"]
        ok(m["heights"][0] >= max(0.10 * avail, 70) - 1.5, f"副图 >= 10% 且 >= 70px {m['heights']}")
        drag(pg, "#pane-wrap-0 > .sub-split >> nth=1", 3000, steps=5)
        m = meta(pg, 0)
        ok(all(h >= max(0.10 * avail, 70) - 1.5 for h in m["heights"]) and all(h <= 0.42 * avail + 1 for h in m["heights"]), f"副图间极限拖动仍在范围 {m['heights']}")
        # ---- 持久化 + 刷新 ----
        drag(pg, "#pane-wrap-0 > .sub-split >> nth=0", -40)
        want = meta(pg, 0)["heights"]
        sto = json.loads(pg.evaluate("localStorage.getItem('desk_subh_v1')"))
        ok(sto["wt"] and 0.1 <= sto["wt"] <= 0.42, f"已持久化 {sto}")
        pg.reload(); pg.wait_for_selector("#pair-switch"); pg.wait_for_function("panes.length >= 2")
        pg.evaluate(SETUP)
        pg.wait_for_function("document.querySelectorAll('#pane-wrap-0 > .sub-split').length === 2")
        ok(meta(pg, 0)["heights"] == want, f"刷新后高度保持 {meta(pg, 0)['heights']} vs {want}")
        # ---- 双击复位 ----
        pg.locator("#pane-wrap-0 > .sub-split").nth(0).dblclick()
        m = meta(pg, 0); avail = m["avail"]
        ok(all(abs(h - round(0.21 * avail)) <= 1 for h in m["heights"]) and m["heights"] == meta(pg, 1)["heights"], f"双击恢复默认 {m['heights']}")
        sto = json.loads(pg.evaluate("localStorage.getItem('desk_subh_v1')"))
        ok(sto["wt"] is None and sto["es"] is None, "复位后持久化清空")
        # 关闭一个副图: 默认比例随之变为 27%，分隔线只剩 1 条
        pg.evaluate("studyCfg.esrsi.enabled = false; for (let i = 0; i < 2; i++) applyStudiesToChart(i, panes[i].studyData)")
        pg.wait_for_function("document.querySelectorAll('#pane-wrap-0 > .sub-split').length === 1")
        ok(True, "关闭副图后分隔线减少")
        # ---- 下单面板宽度 ----
        w0 = pg.evaluate("document.querySelector('.order-desk').getBoundingClientRect().width")
        ok(abs(w0 - 332) < 1.5, f"默认宽度 {w0}")
        sb = pg.locator("#desk-split").bounding_box()
        ok(5.5 <= sb["width"] <= 6.5 and pg.evaluate("getComputedStyle(document.querySelector('#desk-split')).cursor") == "col-resize", "6px 热区 + col-resize")
        ok(pg.evaluate("getComputedStyle(document.querySelector('#desk-split'), '::before').width") == "1px", "视觉 1px")
        x, y = sb["x"] + sb["width"] / 2, 400
        dpr_ok = """() => [...document.querySelectorAll('canvas')].filter(c => c.offsetParent).every(c => { const r = c.parentElement.getBoundingClientRect(); const d = window.devicePixelRatio; return c.width === Math.round(Math.floor(r.width) * d) && c.height === Math.round(Math.floor(r.height) * d); })"""
        pg.mouse.move(x, y); pg.mouse.down(); pg.mouse.move(x - 100, y, steps=6)
        pg.wait_for_function("document.body.classList.contains('layout-dragging')")
        time.sleep(0.25)
        w1 = pg.evaluate("document.querySelector('.order-desk').getBoundingClientRect().width")
        ok(abs(w1 - 432) < 3, f"拖宽 +100 -> {w1}")
        ok(pg.evaluate(dpr_ok), "拖动中 Canvas 按 DPR 实时重算 (无拉伸)")
        pg.mouse.up(); time.sleep(0.3)
        ok(pg.evaluate(dpr_ok) and pg.evaluate("devicePixelRatio") == 1.5, "释放后 Canvas 与 DPR 一致")
        ok(json.loads(pg.evaluate("localStorage.getItem('desk_deskw_v1')"))["w"] == round(w1), "宽度持久化")
        # 钳制: 极左 520 / 极右 290
        sb = pg.locator("#desk-split").bounding_box(); x = sb["x"] + 3
        pg.mouse.move(x, y); pg.mouse.down(); pg.mouse.move(100, y, steps=5); pg.mouse.up(); time.sleep(0.3)
        wmax = pg.evaluate("document.querySelector('.order-desk').getBoundingClientRect().width")
        ok(abs(wmax - 520) < 1.5, f"最大 520 ({wmax})")
        sb = pg.locator("#desk-split").bounding_box(); x = sb["x"] + 3
        pg.mouse.move(x, y); pg.mouse.down(); pg.mouse.move(1490, y, steps=5); pg.mouse.up(); time.sleep(0.3)
        wmin = pg.evaluate("document.querySelector('.order-desk').getBoundingClientRect().width")
        ok(abs(wmin - 290) < 1.5, f"最小 290 ({wmin})")
        ok(pg.evaluate(dpr_ok), "极限拖动后 Canvas 无拉伸")
        # 面板内容不错乱: 按钮不溢出
        ov = pg.evaluate("(() => { const a = document.querySelector('.order-desk'); const r = a.getBoundingClientRect(); return [...a.querySelectorAll('button')].filter(b => b.offsetParent).some(b => b.getBoundingClientRect().right > r.right + 1); })()")
        ok(not ov, "290px 下按钮无溢出")
        # 刷新后恢复
        pg.reload(); pg.wait_for_selector("#pair-switch"); time.sleep(0.4)
        ok(abs(pg.evaluate("document.querySelector('.order-desk').getBoundingClientRect().width") - 290) < 1.5, "刷新后宽度保持")
        # 双击复位
        pg.locator("#desk-split").dblclick(); time.sleep(0.3)
        ok(abs(pg.evaluate("document.querySelector('.order-desk').getBoundingClientRect().width") - 332) < 1.5, "双击恢复默认 332")
        ok(json.loads(pg.evaluate("localStorage.getItem('desk_deskw_v1')"))["w"] == 332, "复位持久化")
        ok(pg.evaluate(dpr_ok), "复位后 Canvas 一致")
        # 视口宽度限制 45%
        pg.set_viewport_size({"width": 1000, "height": 900}); time.sleep(0.3)
        sb = pg.locator("#desk-split").bounding_box(); x = sb["x"] + 3
        pg.mouse.move(x, y); pg.mouse.down(); pg.mouse.move(50, y, steps=5); pg.mouse.up(); time.sleep(0.3)
        w = pg.evaluate("document.querySelector('.order-desk').getBoundingClientRect().width")
        ok(abs(w - 450) < 1.5, f"不超过视口 45% ({w})")
        # ================= 3-View / 4-View: 视图模式 + 副图高度 + 右侧宽度 在"关闭重开"后保持 =================
        def setup_n(page, n):
            page.evaluate(f"""() => {{ window.refreshPaneStudies = () => {{}}; studyCfg.wtx.enabled = true; studyCfg.esrsi.enabled = true;
              for (let i = 0; i < {n}; i++) {{ panes[i].studyData = {FAKE}; applyStudiesToChart(i, panes[i].studyData); }} }}""")
            page.wait_for_function(f"[...Array({n}).keys()].every(i => document.querySelectorAll('#pane-wrap-' + i + ' > .sub-split').length === 2)")

        def hs(page, n):
            return [page.evaluate(f"panes[{i}].chart.subInfo().heights") for i in range(n)]

        state = None
        cur_ctx, cur_pg = ctx, pg
        pg.set_viewport_size({"width": 1500, "height": 1500})  # 多窗格下每格足够高 (副图最小 70px)
        for vc in (3, 4):
            cur_pg.evaluate(f"() => {{ const s = document.getElementById('view-count-select'); s.value = '{vc}'; s.dispatchEvent(new Event('change', {{bubbles: true}})); }}")
            cur_pg.wait_for_function(f"document.getElementById('panes-grid').classList.contains('views-{vc}')")
            ok(json.loads(cur_pg.evaluate("localStorage.getItem('desk_views_v1')"))["vc"] == vc, f"{vc} View 即时保存")
            time.sleep(0.5)
            setup_n(cur_pg, vc)
            # 3-View 的 W1 跨两行 (高度更大)，其余窗格同尺寸 → 像素一致; 比例始终共享
            same = lambda L: len({json.dumps(h) for h in L}) == 1
            ok(same(hs(cur_pg, vc)[1:]) and (vc == 3 or same(hs(cur_pg, vc))), f"{vc}-View 副图高度一致 {hs(cur_pg, vc)}")
            last = vc - 1  # 在最后一个窗格上拖动, 所有窗格同步
            before_last = hs(cur_pg, vc)[-1]
            drag(cur_pg, f"#pane-wrap-{last} > .sub-split >> nth=0", -45)
            drag(cur_pg, f"#pane-wrap-{last} > .sub-split >> nth=1", 15)
            after = hs(cur_pg, vc)
            ok(same(after[1:]) and (vc == 3 or same(after)) and after[-1] != before_last, f"{vc}-View 拖动后所有窗格同步 {before_last} -> {after[-1]}")
            ratios = [cur_pg.evaluate(f"(() => {{ const s = panes[{i}].chart.subInfo(); return s.heights[0] / s.avail; }})()") for i in range(vc)]
            ok(max(ratios[1:]) - min(ratios[1:]) < 0.01 and (vc != 3 or abs(ratios[0] - ratios[1]) < 0.02 or after[1][0] <= 72), f"{vc}-View 副图比例共享 {ratios}")
            sb = cur_pg.locator("#desk-split").bounding_box()
            x, y = sb["x"] + 3, 400
            cur_pg.mouse.move(x, y); cur_pg.mouse.down(); cur_pg.mouse.move(x - 60 - 10 * vc, y, steps=6); cur_pg.mouse.up(); time.sleep(0.3)
            want_w = round(cur_pg.evaluate("document.querySelector('.order-desk').getBoundingClientRect().width"))
            ok(want_w > 332, f"{vc}-View 拖宽 {want_w}")
            want_h = after
            # 完全关闭重开: 保存 localStorage → 新 context; 服务端重置为默认 2 View (等同重启)
            st = cur_ctx.storage_state()
            cur_ctx.close()
            b.state.view_count = 2
            b._bump()
            cur_ctx = br.new_context(viewport={"width": 1500, "height": 1500}, device_scale_factor=1.5, storage_state=st)
            cur_pg = cur_ctx.new_page()
            cur_pg.on("pageerror", lambda e: errs.append(str(e)))
            cur_pg.goto(base); cur_pg.wait_for_selector("#pair-switch")
            cur_pg.wait_for_function(f"document.getElementById('panes-grid').classList.contains('views-{vc}')")
            time.sleep(0.8)
            ok(cur_pg.evaluate("latestState.view_count") == vc and cur_pg.evaluate("document.getElementById('view-count-select').value") == str(vc), f"重开后恢复 {vc} Views (未被默认标的覆盖回 2)")
            ok(b.state.view_count == vc, "服务端同步为恢复的视图数")
            setup_n(cur_pg, vc)
            ok(hs(cur_pg, vc) == want_h, f"重开后 {vc}-View 副图高度 100% 还原 {hs(cur_pg, vc)} vs {want_h}")
            ok(abs(cur_pg.evaluate("document.querySelector('.order-desk').getBoundingClientRect().width") - want_w) < 1.5, f"重开后右侧宽度还原 {want_w}")
            ok(cur_pg.evaluate("devicePixelRatio") == 1.5 and cur_pg.evaluate(dpr_ok), f"重开后 {vc}-View Canvas 按 DPR 尺寸一致")
            # 页面初始化的默认标的加载不会覆盖; 只有主动点快捷按钮才保持 >=2 (3/4 保持不变)
            cur_pg.click('[data-pair-sym="QQQ"]')
            cur_pg.wait_for_function("document.querySelector('[data-pair-sym=QQQ]').classList.contains('active')")
            cur_pg.wait_for_function("!document.querySelector('.pair-seg.loading')")
            ok(cur_pg.evaluate("latestState.view_count") == vc and json.loads(cur_pg.evaluate("localStorage.getItem('desk_views_v1')"))["vc"] == vc, f"快捷切换不把 {vc} Views 压回 2")
        # 1 View 也被记住, 且 2 View 由快捷按钮主动触发时保存
        cur_pg.evaluate("() => { const s = document.getElementById('view-count-select'); s.value = '1'; s.dispatchEvent(new Event('change', {bubbles: true})); }")
        cur_pg.wait_for_function("document.getElementById('panes-grid').classList.contains('views-1')")
        st = cur_ctx.storage_state(); cur_ctx.close(); b.state.view_count = 2; b._bump()
        cur_ctx = br.new_context(viewport={"width": 1500, "height": 900}, storage_state=st)
        cur_pg = cur_ctx.new_page(); cur_pg.goto(base); cur_pg.wait_for_selector("#pair-switch")
        cur_pg.wait_for_function("document.getElementById('panes-grid').classList.contains('views-1')")
        ok(True, "1 View 重开保持")
        cur_pg.click('[data-pair-sym="SPY"]'); cur_pg.wait_for_function("latestState.view_count === 2")
        ok(json.loads(cur_pg.evaluate("localStorage.getItem('desk_views_v1')"))["vc"] == 2, "主动点快捷双图才切到 2 Views 并保存")
        ok(not errs, errs)
        br.close()
    print(f"ui_test15: {PASS} checks passed")


main()

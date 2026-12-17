"""指标开关 绿开红关 / 新用户默认关闭 / 引导提示 测试 (mock，不发订单)"""
import sys, json
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import ui_test12 as T
PASS = 0


def ok(c, m):
    global PASS
    assert c, m
    PASS += 1


def dot(pg, k):
    return pg.evaluate(f"getComputedStyle(document.querySelector('[data-study={k}]'), '::before').backgroundColor")


def main():
    from playwright.sync_api import sync_playwright
    srv, b = T.start_server()
    T.set_et(2026, 12, 17, 11, 0, 0)
    T.lotto_on(b, False)
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    with sync_playwright() as p:
        br = p.chromium.launch(channel="msedge")
        for theme, on_c, off_c in (("dark", "rgb(34, 197, 94)", "rgb(239, 68, 68)"), ("light", "rgb(22, 163, 74)", "rgb(220, 38, 38)")):
            ctx = br.new_context(viewport={"width": 1500, "height": 900})
            pg = ctx.new_page(); errs = []
            pg.on("pageerror", lambda e: errs.append(str(e)))
            pg.goto(base); pg.wait_for_selector(".study-btn[data-study]")
            pg.evaluate(f"document.documentElement.dataset.theme = '{theme}'")
            ok(pg.evaluate("[studyCfg.volume, studyCfg.ideal.enabled, studyCfg.wtx.enabled, studyCfg.esrsi.enabled]") == [False] * 4, "新用户 4 指标默认关闭")
            ok(all(dot(pg, k) == off_c for k in ("ideal", "volume", "wtx", "esrsi")), f"{theme} 关闭=红点 {dot(pg, 'wtx')}")
            ok(pg.is_visible("#study-tip") and "点击上方红色胶囊" in pg.inner_text("#study-tip"), "引导提示显示")
            pg.click('[data-study="volume"]')
            ok(dot(pg, "volume") == on_c and dot(pg, "wtx") == off_c, f"{theme} 开启=绿点")
            ok(pg.is_hidden("#study-tip"), "任一指标开启后提示收起")
            pg.click('[data-study="volume"]'); ok(pg.is_visible("#study-tip"), "全部关闭再次显示")
            pg.click("#study-tip-all")
            ok(pg.evaluate("[studyCfg.volume, studyCfg.ideal.enabled, studyCfg.wtx.enabled, studyCfg.esrsi.enabled]") == [True] * 4 and pg.is_hidden("#study-tip"), "一键全部开启")
            ok(all(dot(pg, k) == on_c for k in ("ideal", "volume", "wtx", "esrsi")), "4 个均绿")
            ok(pg.evaluate("document.querySelector('[data-study=wtx]').classList.contains('active')"), "active 类")
            # 持久化后刷新: 尊重已保存配置
            pg.reload(); pg.wait_for_selector(".study-btn[data-study]")
            ok(pg.evaluate("studyCfg.wtx.enabled && studyCfg.volume"), "已有保存值不被覆盖")
            for k in ("ideal", "volume", "wtx", "esrsi"):
                pg.click(f'[data-study="{k}"]')
            ok(pg.is_visible("#study-tip"), "全关后提示再现")
            pg.click("#study-tip-ok"); ok(pg.is_hidden("#study-tip"), "知道了 关闭提示")
            pg.reload(); pg.wait_for_selector(".study-btn[data-study]")
            ok(pg.is_hidden("#study-tip"), "已关闭提示不再弹出")
            ok(pg.evaluate("[...document.querySelectorAll('select')].every(s => getComputedStyle(s).display==='none' || s._tsBtn)"), "无裸 select")
            ok(not errs, errs)
            ctx.close()
        br.close()
    print(f"ui_test14: {PASS} checks passed")


main()

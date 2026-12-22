/**
 * Moomoo Chart Trading 前端 (自研零外网依赖 Canvas 图表 + 完整交互控制)
 */

const DEFAULT_EMA_PRESETS = [
  { id: "ema_0", enabled: true,  period: 9,   color: "#facc15", width: 2 },
  { id: "ema_1", enabled: true,  period: 13,  color: "#fb923c", width: 2 },
  { id: "ema_2", enabled: true,  period: 21,  color: "#22d3ee", width: 2 },
  { id: "ema_3", enabled: true,  period: 48,  color: "#a855f7", width: 2 },
  { id: "ema_4", enabled: false, period: 100, color: "#22c55e", width: 1 },
  { id: "ema_5", enabled: true,  period: 200, color: "#f87171", width: 3 },
  { id: "ema_6", enabled: false, period: 7,   color: "#38bdf8", width: 1 },
  { id: "ema_7", enabled: false, period: 50,  color: "#9ca3af", width: 1 },
];

const FALLBACK_WATCHLIST = {
  index_etfs: [
    { symbol: "SPY", code: "US.SPY", name: "SPDR 标普500 ETF" },
    { symbol: "QQQ", code: "US.QQQ", name: "纳指100 ETF" },
    { symbol: "SPX", code: "US.SPX", name: "标普500指数 (含SPXW)" },
    { symbol: "NDQ", code: "US.NDX", name: "纳斯达克100指数" },
    { symbol: "IWM", code: "US.IWM", name: "罗素2000 ETF" },
    { symbol: "VIX", code: "US.VIX", name: "恐慌指数" },
  ],
  stocks: [
    { symbol: "TSLA", code: "US.TSLA", name: "特斯拉" },
    { symbol: "AAPL", code: "US.AAPL", name: "苹果" },
    { symbol: "AMZN", code: "US.AMZN", name: "亚马逊" },
    { symbol: "META", code: "US.META", name: "Meta Platforms" },
    { symbol: "GOOG", code: "US.GOOG", name: "谷歌 C" },
    { symbol: "MSFT", code: "US.MSFT", name: "微软" },
    { symbol: "INTC", "code": "US.INTC", "name": "英特尔" },
    { symbol: "AMD", code: "US.AMD", name: "AMD" },
    { symbol: "IGV", code: "US.IGV", name: "北美科技软件 ETF" },
    { symbol: "MU", code: "US.MU", name: "美光科技" },
    { symbol: "SNDK", code: "US.SNDK", name: "闪迪 Sandisk" },
    { symbol: "NOW", code: "US.NOW", name: "ServiceNow" },
    { symbol: "NVDA", code: "US.NVDA", name: "英伟达" },
  ],
};

let latestState = {
  connected: false,
  opend_error: "",
  trd_env: "SIMULATE",
  view_count: 2,
  focused_pane: 0,
  pane_codes: ["", "", "", ""],
  quotes: {},
  order_books: {},
  bars: {},
  positions: [],
  orders: [],
  account_info: {},
  watchlists: FALLBACK_WATCHLIST,
};

let dragSession = null;
let draggingLineType = "";
let draggingOrderId = "";
const DRAG_THRESHOLD_PX = 3;
let buttonCooldown = false;
let activeEmaEditPane = 0;
let activeChainTargetPane = 0;
let currentTChainData = null;
let tcSideFilter = "ALL";
let tcMoneyFilter = "ALL";

let ticketSide = "BUY";
let ticketOrderType = "NORMAL";
let ticketPriceAutoSync = true;
let prevFocusedCode = "";

let priceMenuContext = {
  paneIdx: 0,
  code: "",
  price: 0,
};

const horizontalLinesMap = {};
const panes = [];

const el = (id) => document.getElementById(id);

function getTickSize(code, price) {
  const p = Math.max(0.01, Number(price) || 0.01);
  const up = (code || "").toUpperCase();
  if (up.includes("SPX") || up.includes("NDX")) {
    return p < 3.0 ? 0.05 : 0.10;
  }
  return 0.01;
}

function roundOptionPrice(code, rawPrice) {
  const p = Math.max(0.01, Number(rawPrice) || 0.01);
  const step = getTickSize(code, p);
  const r = Math.round(Math.round(p / step) * step * 100) / 100;
  return Math.max(step, r);
}

function parseOptionCode(code) {
  const m = (code || "").match(/^US\.([A-Z]+)(\d{2})(\d{2})(\d{2})([CP])(\d+)$/);
  if (!m) return null;
  return { root: m[1], mmdd: `${m[3]}/${m[4]}`, cp: m[5], strike: String(Number(m[6]) / 1000) };
}

function formatShortOptionName(code) {
  if (!code) return "";
  const o = parseOptionCode(code);
  if (o) return `${o.root} ${o.strike}${o.cp} · ${o.mmdd}`;
  return code.replace(/^US\./, "");
}

// 窗格标题用: Strike+C/P 高亮 (C 绿 / P 红)
function formatOptionTitleHtml(code) {
  const o = parseOptionCode(code);
  if (!o) return (code || "").replace(/^US\./, "");
  return `${o.root} <b class="opt-k ${o.cp === "C" ? "opt-call" : "opt-put"}">${o.strike}${o.cp}</b> <span class="opt-exp">· ${o.mmdd}</span>`;
}

function lastBarClose(code) {
  const bars = latestState?.bars || {};
  for (const k of Object.keys(bars)) {
    const arr = bars[k];
    if (k.startsWith(code) && Array.isArray(arr) && arr.length) return Number(arr[arr.length - 1].close || 0);
  }
  return 0;
}

function marketOrderRef(o) {
  const p = Number(o.display_price || o.price || 0);
  if (p > 0) return p;
  const q = latestState?.quotes?.[o.code] || {};
  return Number(q.last || q.mid || 0);
}

function cloneDefaultEmas() {
  return DEFAULT_EMA_PRESETS.map((item) => ({ ...item }));
}

function loadPaneEmaConfig(paneIdx) {
  try {
    const raw = localStorage.getItem(`moomoo_desk_ema_pane_${paneIdx}`);
    if (raw) {
      const parsed = JSON.parse(raw);
      if (Array.isArray(parsed) && parsed.length > 0) return parsed;
    }
  } catch (_) {}
  return cloneDefaultEmas();
}

function savePaneEmaConfig(paneIdx, cfg) {
  try {
    localStorage.setItem(`moomoo_desk_ema_pane_${paneIdx}`, JSON.stringify(cfg));
  } catch (_) {}
}

function computeEMAValues(bars, period) {
  const p = Math.max(1, parseInt(period, 10) || 9);
  const k = 2 / (p + 1);
  const out = [];
  let ema = null;
  for (let i = 0; i < bars.length; i++) {
    const close = Number(bars[i].close);
    ema = ema === null ? close : close * k + ema * (1 - k);
    out.push(ema);
  }
  return out;
}

function showLog(msg, isError = false) {
  const box = el("toast-log");
  if (!box) return;
  const ts = new Date().toLocaleTimeString("zh-CN", { hour12: false });
  box.classList.toggle("error", isError);
  box.textContent = `[${ts}] ${msg}`;
}

async function apiPost(url, payload = {}) {
  try {
    const resp = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await resp.json();
    if (data.book) {
      // 挂单 / 保护单最新状态，不等待推送。界面刷新出错不能影响指令结果的判定
      try { applyState(data.book); } catch (err) { console.error("刷新挂单状态失败:", err); }
    }
    if (!data.ok) {
      showLog(data.error || "操作失败", true);
    } else if (data.message) {
      showLog(data.message);
    } else {
      showLog(`指令成功 (${url.replace("/api/", "")})`);
    }
    return data;
  } catch (err) {
    showLog(`后端请求异常: ${err.message}`, true);
    return { ok: false, error: err.message };
  }
}

// ================= 自研本地 Canvas 蜡烛图 + EMA 渲染器 (支持缩放/平移/价格轴缩放) =================
const CHART_AXIS_W = 54;
const CHART_PAD_TOP = 18;
const CHART_PAD_BOTTOM = 24;

function formatBarTime(ts, ktype) {
  const d = new Date(ts * 1000);
  const p2 = (n) => String(n).padStart(2, "0");
  if (["day", "week"].includes(ktype)) return `${d.getFullYear()}-${p2(d.getMonth() + 1)}-${p2(d.getDate())}`;
  if (["month", "quarter"].includes(ktype)) return `${d.getFullYear()}-${p2(d.getMonth() + 1)}`;
  if (ktype === "year") return `${d.getFullYear()}`;
  if (ktype === "30s") return `${p2(d.getHours())}:${p2(d.getMinutes())}:${p2(d.getSeconds())}`;
  if (ktype === "5d") return `${p2(d.getMonth() + 1)}/${p2(d.getDate())} ${p2(d.getHours())}:${p2(d.getMinutes())}`;
  return `${p2(d.getHours())}:${p2(d.getMinutes())}`;
}

// ---------- 主题: 深色 / 浅色 + 强调色 (默认深色玫瑰粉，保存在本机) ----------
const THEME_KEY = "desk_theme_v1";
const ACCENTS = {
  rose: ["玫瑰粉", "#ec4899", "#f43f5e"], discord: ["蓝紫", "#5865f2", "#7c5cff"], aurora: ["极光青", "#06b6d4", "#3b82f6"],
  emerald: ["翡翠绿", "#10b981", "#14b8a6"], twilight: ["暮光紫", "#8b5cf6", "#c026d3"], amber: ["琥珀橙", "#f59e0b", "#f97316"],
};
const readStore = (key) => { try { return JSON.parse(localStorage.getItem(key) || "null") || {}; } catch (_) { return {}; } };
const writeStore = (key, value) => { try { localStorage.setItem(key, JSON.stringify(value)); } catch (_) { /* 存储不可用时仅本次生效 */ } };
const deskTheme = (() => {
  const t = readStore(THEME_KEY);
  return { mode: t.mode === "light" ? "light" : "dark", accent: Object.hasOwn(ACCENTS, t.accent) ? t.accent : "rose" };
})();

// 文字坐标四舍五入到整数像素 (避免亚像素模糊)；1px 线条对齐到 floor + 0.5
function fillTextPx(ctx, text, x, y) { ctx.fillText(text, Math.round(x), Math.round(y)); }
const px05 = (v) => Math.floor(v) + 0.5;
// DPR 变化 (浏览器缩放 / 换屏) 时重绘全部图表: matchMedia 只在当前 DPR 变化时触发一次，故每次重新注册
function watchDpr() {
  const mq = window.matchMedia(`(resolution: ${window.devicePixelRatio || 1}dppx)`);
  mq.addEventListener("change", () => { try { for (const p of panes) p.chart.redraw(); } catch (_) {} watchDpr(); }, { once: true });
}
watchDpr();

// 画布配色取自 style.css 的主题变量，切换主题时刷新；K 线、均线、指标与成交箭头沿用高对比度原色
const CHART_THEME = {};
function applyTheme() {
  const root = document.documentElement;
  root.dataset.theme = deskTheme.mode;
  root.dataset.accent = deskTheme.accent;
  const css = getComputedStyle(root);
  const v = (name, fallback) => css.getPropertyValue(name).trim() || fallback;
  Object.assign(CHART_THEME, {
    light: deskTheme.mode === "light",
    bg: v("--chart-bg", "#10141e"), sub: v("--chart-sub", "#131826"),
    grid: v("--chart-grid", "rgba(148,163,184,0.09)"), axis: v("--chart-axis", "rgba(148,163,184,0.2)"),
    text: v("--chart-text", "#94a3b8"), accent: v("--accent-fill", "#db2777"), badge: v("--chart-badge", "#3a4560"),
    cross: v("--chart-cross", "rgba(200,206,220,0.55)"), sync: v("--chart-sync", "rgba(250,204,21,0.6)"),
    mono: v("--num", "'Segoe UI', sans-serif"), sans: v("--num", "'Segoe UI', sans-serif"),
  });
}
applyTheme();

// 浅色画布上把过亮的线条颜色压暗，保证对比度；深色画布保持原色
function chartInk(color) {
  const m = CHART_THEME.light && /^#([0-9a-f]{6})$/i.exec(color || "");
  if (!m) return color;
  const rgb = [0, 2, 4].map((i) => parseInt(m[1].slice(i, i + 2), 16));
  const lum = (0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]) / 255;
  if (lum <= 0.5) return color;
  return `rgb(${rgb.map((c) => Math.round((c * 0.5) / lum)).join(",")})`;
}

function setTheme(patch) {
  Object.assign(deskTheme, patch);
  writeStore(THEME_KEY, deskTheme);
  applyTheme();
  for (const p of panes) p.chart.redraw();
  renderThemeControls();
}

// ---------- 副图高度: 全部窗格共享的比例 (2-View 左右一致)，持久化 ----------
const SUBH_KEY = "desk_subh_v1";
const SUB_MIN_RATIO = 0.10, SUB_MAX_RATIO = 0.42, SUB_MIN_PX = 70, MAIN_MIN_RATIO = 0.35, SUB_GAP = 8;
const SUB_LAYOUT = (() => { const s = readStore(SUBH_KEY); const ok = (v) => (Number.isFinite(Number(v)) && v !== null && Number(v) > 0 && Number(v) < 1 ? Number(v) : null); return { wt: ok(s.wt), es: ok(s.es) }; })();
const saveSubLayout = () => writeStore(SUBH_KEY, SUB_LAYOUT);
// 返回各副图的像素高度 (已钳制: 主图 >= 35%，每个副图 10%~42% 且 >= 70px)
function subHeights(avail, wtOn, esOn) {
  const n = (wtOn ? 1 : 0) + (esOn ? 1 : 0);
  if (!n || !(avail > 0)) return { wt: 0, es: 0 };
  const def = n === 1 ? 0.27 : 0.21;
  const lo = Math.max(SUB_MIN_RATIO, SUB_MIN_PX / avail), hi = SUB_MAX_RATIO;
  const cl = (v) => Math.max(lo, Math.min(hi, v ?? def));
  let rw = wtOn ? cl(SUB_LAYOUT.wt) : 0, re = esOn ? cl(SUB_LAYOUT.es) : 0;
  const maxSum = 1 - MAIN_MIN_RATIO - (n * SUB_GAP) / avail;
  const over = rw + re - maxSum;
  if (over > 1e-9) {
    const t = rw + re;
    rw = rw ? Math.max(lo, rw - (over * rw) / t) : 0;
    re = re ? Math.max(lo, re - (over * re) / t) : 0;
  }
  return { wt: Math.round(rw * avail), es: Math.round(re * avail) };
}

function createLocalCanvasChart(container, onViewChange) {
  container.innerHTML = "";
  const canvas = document.createElement("canvas");
  canvas.style.width = "100%";
  canvas.style.height = "100%";
  canvas.style.display = "block";
  container.appendChild(canvas);

  let barsData = [];
  let emaList = [];
  let ktype = "1m";
  let lastPrice = 0;
  let emptyText = "等待 OpenD K线推送 (可点击顶部「T型期权链」切换合约)";
  // 内置指标: { cfg, data(后端 /api/indicators 结果), tmap: time→指标索引 }
  let studies = null;
  // 十字光标 (相对画布坐标)；onHover(bar, prevBar) 用于左上角 OHLC 联动
  let cross = null;
  let onHover = null;
  let lastHoverIdx = -2;
  let syncTs = null; // 其他窗格 hover 的时间戳 → 本窗格联动竖线

  // 视口状态: barSpacing=每根K线像素宽; rightOffset=最右侧距最新K线的根数 (>0 表示向历史平移)
  const view = {
    barSpacing: 8,
    rightOffset: 0,
    autoScale: true,
    manualMin: 0,
    manualMax: 1,
  };
  let meta = { w: 0, h: 0, chartW: 0, minP: 0, maxP: 1, padTop: CHART_PAD_TOP, plotH: 100, firstIdx: 0, lastIdx: -1 };

  function notify() {
    if (typeof onViewChange === "function") onViewChange();
  }

  function clampView() {
    view.barSpacing = Math.max(1.5, Math.min(60, view.barSpacing));
    const maxOffset = Math.max(0, barsData.length - 5);
    view.rightOffset = Math.max(-Math.floor((meta.chartW || 300) / view.barSpacing / 2), Math.min(maxOffset, view.rightOffset));
  }

  // 根据视口计算可见K线区间: 索引 i 的 x 坐标 = chartW - (lastIdx - i + 0.5 + rightOffset) * spacing - 右侧留白
  function idxToX(i) {
    const n = barsData.length;
    return meta.chartW - 6 - (n - 1 - i + view.rightOffset + 0.5) * view.barSpacing;
  }

  function xToIdx(x) {
    const n = barsData.length;
    return n - 1 + view.rightOffset + 0.5 - (meta.chartW - 6 - x) / view.barSpacing;
  }

  function computeLayout(w, h) {
    // 副图: WT_X 与 ES Stoch RSI 可共存，自上而下堆叠
    const wtOn = Boolean(studies && studies.cfg.wtx.enabled && studies.data?.wtx);
    const esOn = Boolean(studies && studies.cfg.esrsi?.enabled && studies.data?.esrsi);
    const nSub = (wtOn ? 1 : 0) + (esOn ? 1 : 0);
    const avail = h - CHART_PAD_TOP - CHART_PAD_BOTTOM;
    const sub = subHeights(avail, wtOn, esOn);
    const plotH = Math.max(40, avail - sub.wt - sub.es - nSub * 8);
    const chartW = Math.max(40, w - CHART_AXIS_W);
    const firstSubTop = CHART_PAD_TOP + plotH + 8;
    meta = {
      ...meta, w, h, chartW, plotH, padTop: CHART_PAD_TOP, avail, nSub,
      wtH: sub.wt, wtTop: firstSubTop,
      esH: sub.es, esTop: wtOn ? firstSubTop + sub.wt + 8 : firstSubTop,
    };
    clampView();
    const n = barsData.length;
    const firstIdx = Math.max(0, Math.floor(xToIdx(0)));
    const lastIdx = Math.min(n - 1, Math.ceil(xToIdx(chartW)));
    meta.firstIdx = firstIdx;
    meta.lastIdx = lastIdx;

    let minP = Infinity;
    let maxP = -Infinity;
    if (view.autoScale) {
      for (let i = firstIdx; i <= lastIdx; i++) {
        const b = barsData[i];
        if (!b) continue;
        if (b.low < minP) minP = b.low;
        if (b.high > maxP) maxP = b.high;
      }
      if (!Number.isFinite(minP) || !Number.isFinite(maxP)) {
        minP = 1.0;
        maxP = 5.0;
      }
      if (maxP <= minP) {
        maxP = minP + Math.max(0.05, minP * 0.01);
      }
      const margin = (maxP - minP) * 0.08;
      minP -= margin;
      maxP += margin;
      view.manualMin = minP;
      view.manualMax = maxP;
    } else {
      minP = view.manualMin;
      maxP = view.manualMax;
    }
    meta.minP = minP;
    meta.maxP = maxP;
  }

  function priceToCoordinate(price) {
    const p = Number(price);
    const { minP, maxP, padTop, plotH } = meta;
    if (!Number.isFinite(p) || maxP <= minP) return null;
    return padTop + (1 - (p - minP) / (maxP - minP)) * plotH;
  }

  function coordinateToPrice(y) {
    const { minP, maxP, padTop, plotH } = meta;
    if (!Number.isFinite(y) || plotH <= 0 || maxP <= minP) return null;
    return minP + (1 - (y - padTop) / plotH) * (maxP - minP);
  }

  function draw() {
    const dpr = Math.max(1, window.devicePixelRatio || 1); // 每次重绘都重新读取 (浏览器缩放 / 换屏 / 侧栏显隐后 DPR 可能变化)
    const rect = container.getBoundingClientRect();
    const w = Math.max(120, Math.floor(rect.width));
    const h = Math.max(100, Math.floor(rect.height));
    const pw = Math.round(w * dpr), ph = Math.round(h * dpr);
    if (canvas.width !== pw || canvas.height !== ph) {
      canvas.width = pw;
      canvas.height = ph;
    }
    computeLayout(w, h);

    const ctx = canvas.getContext("2d");
    ctx.save();
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.fillStyle = CHART_THEME.bg;
    ctx.fillRect(0, 0, w, h);

    const { minP, maxP, padTop, plotH, chartW } = meta;

    // 价格网格与刻度
    ctx.font = `600 12px ${CHART_THEME.sans}`;
    ctx.textAlign = "left";
    ctx.textBaseline = "middle";
    const gridRows = Math.max(3, Math.min(10, Math.floor(plotH / 45)));
    for (let r = 0; r <= gridRows; r++) {
      const frac = r / gridRows;
      const y = padTop + frac * plotH;
      const pVal = maxP - frac * (maxP - minP);
      ctx.strokeStyle = CHART_THEME.grid;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(0, px05(y));
      ctx.lineTo(chartW, px05(y));
      ctx.stroke();
      ctx.fillStyle = CHART_THEME.text;
      fillTextPx(ctx, pVal.toFixed(2), chartW + 5, y);
    }

    // 价格轴分隔线
    ctx.strokeStyle = CHART_THEME.axis;
    ctx.beginPath();
    ctx.moveTo(px05(chartW), 0);
    ctx.lineTo(px05(chartW), h);
    ctx.stroke();

    if (!barsData || barsData.length === 0) {
      ctx.fillStyle = CHART_THEME.text;
      ctx.font = `600 12px ${CHART_THEME.sans}`;
      ctx.textAlign = "center";
      fillTextPx(ctx, emptyText, chartW / 2, h / 2);
      ctx.restore();
      return;
    }

    ctx.save();
    ctx.beginPath();
    ctx.rect(0, 0, chartW, h);
    ctx.clip();

    const candleW = Math.max(1, Math.min(view.barSpacing * 0.7, view.barSpacing - 1));
    const sv = (series, i) => {
      if (!studies || !series) return null;
      const j = studies.tmap.get(barsData[i]?.time);
      const v = j === undefined ? null : series[j];
      return v === null || v === undefined ? null : v;
    };
    // 成交量: 主图最底部 18% 区域，半透明
    if (studies && studies.cfg.volume) {
      let maxV = 0;
      for (let i = meta.firstIdx; i <= meta.lastIdx; i++) maxV = Math.max(maxV, Number(barsData[i]?.volume || 0));
      if (maxV > 0) {
        const vH = plotH * 0.18;
        const base = padTop + plotH;
        for (let i = meta.firstIdx; i <= meta.lastIdx; i++) {
          const b = barsData[i];
          if (!b || !b.volume) continue;
          const hh = (Number(b.volume) / maxV) * vH;
          ctx.fillStyle = b.close >= b.open ? "rgba(22,163,74,0.32)" : "rgba(220,38,38,0.32)";
          ctx.fillRect(idxToX(i) - candleW / 2, base - hh, candleW, hh);
        }
      }
    }
    const wtCfg = studies?.cfg.wtx;
    const barColors = wtCfg?.enabled && wtCfg.color_bars ? studies.data?.wtx?.bar_colors : null;
    if (studies && studies.data?.ideal) drawIdealBack(ctx, sv);
    for (let i = meta.firstIdx; i <= meta.lastIdx; i++) {
      const b = barsData[i];
      if (!b) continue;
      const cx = idxToX(i);
      const yO = priceToCoordinate(b.open);
      const yC = priceToCoordinate(b.close);
      const yH = priceToCoordinate(b.high);
      const yL = priceToCoordinate(b.low);
      if (yO === null || yC === null || yH === null || yL === null) continue;
      const color = (barColors && sv(barColors, i)) || (b.close >= b.open ? "#16a34a" : "#dc2626");
      ctx.strokeStyle = color;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(Math.round(cx) + 0.5, yH);
      ctx.lineTo(Math.round(cx) + 0.5, yL);
      ctx.stroke();
      ctx.fillStyle = color;
      ctx.fillRect(cx - candleW / 2, Math.min(yO, yC), candleW, Math.max(1, Math.abs(yC - yO)));
    }

    for (const emaItem of emaList) {
      if (!emaItem.enabled || !emaItem.values || emaItem.values.length === 0) continue;
      ctx.strokeStyle = chartInk(emaItem.color || "#facc15");
      ctx.lineWidth = emaItem.width || 2;
      ctx.beginPath();
      let started = false;
      for (let i = Math.max(0, meta.firstIdx - 1); i <= Math.min(emaItem.values.length - 1, meta.lastIdx + 1); i++) {
        const y = priceToCoordinate(emaItem.values[i]);
        if (y === null) continue;
        const cx = idxToX(i);
        if (!started) {
          ctx.moveTo(cx, y);
          started = true;
        } else {
          ctx.lineTo(cx, y);
        }
      }
      ctx.stroke();
    }

    if (studies && studies.data?.ideal) drawIdealFront(ctx, sv);

    // 时间轴标签
    ctx.fillStyle = CHART_THEME.text;
    ctx.font = `600 12px ${CHART_THEME.sans}`;
    ctx.textAlign = "center";
    ctx.textBaseline = "alphabetic";
    const labelEvery = Math.max(1, Math.ceil(90 / view.barSpacing));
    for (let i = meta.firstIdx; i <= meta.lastIdx; i++) {
      if (i % labelEvery !== 0 || !barsData[i]) continue;
      const cx = idxToX(i);
      if (cx < 30 || cx > chartW - 30) continue;
      fillTextPx(ctx, formatBarTime(barsData[i].time, ktype), cx, h - 7);
    }
    ctx.restore();
    if (meta.wtH > 0) drawWtPanel(ctx, sv);
    if (meta.esH > 0) drawEsPanel(ctx, sv);
    drawCrosshair(ctx, sv);

    // 最新价标签
    const lp = lastPrice || barsData[barsData.length - 1].close;
    const yLast = priceToCoordinate(lp);
    if (yLast !== null && yLast >= padTop - 8 && yLast <= padTop + plotH + 8) {
      ctx.strokeStyle = "rgba(96,165,250,0.45)";
      ctx.setLineDash([2, 3]);
      ctx.beginPath();
      ctx.moveTo(0, yLast);
      ctx.lineTo(chartW, yLast);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillStyle = CHART_THEME.accent;
      ctx.fillRect(chartW + 1, yLast - 8, CHART_AXIS_W - 1, 16);
      ctx.fillStyle = "#ffffff";
      ctx.font = `600 12px ${CHART_THEME.sans}`;
      ctx.textAlign = "left";
      ctx.textBaseline = "middle";
      fillTextPx(ctx, Number(lp).toFixed(2), chartW + 5, yLast);
    }

    if (!view.autoScale) {
      ctx.fillStyle = chartInk("#f59e0b");
      ctx.font = `600 12px ${CHART_THEME.sans}`;
      ctx.textAlign = "right";
      ctx.textBaseline = "bottom";
      fillTextPx(ctx, "手动价格比例 (双击价格轴恢复自动)", chartW - 6, padTop + plotH - 3);
    }
    ctx.restore();
  }

  function fullBarTime(ts) {
    const d = new Date(ts * 1000);
    const p2 = (v) => String(v).padStart(2, "0");
    const date = `${d.getFullYear()}/${p2(d.getMonth() + 1)}/${p2(d.getDate())}`;
    if (["day", "week", "month", "quarter", "year"].includes(ktype)) return date;
    const hm = `${p2(d.getHours())}:${p2(d.getMinutes())}`;
    return ktype === "30s" ? `${date} ${hm}:${p2(d.getSeconds())}` : `${date} ${hm}`;
  }

  function axisBadge(ctx, text, x, y, w, h, bg = CHART_THEME.badge) {
    ctx.fillStyle = bg;
    ctx.fillRect(x, y, w, h);
    ctx.fillStyle = "#ffffff";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    fillTextPx(ctx, text, x + w / 2, y + h / 2);
  }

  function nearestIdxByTime(ts) {
    const n = barsData.length;
    if (!n) return -1;
    let lo = 0, hi = n - 1;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (barsData[mid].time < ts) lo = mid + 1; else hi = mid;
    }
    if (lo > 0 && Math.abs(barsData[lo - 1].time - ts) <= Math.abs(barsData[lo].time - ts)) lo -= 1;
    return lo;
  }

  function hoverIndex() {
    if (!barsData.length) return -1;
    if (cross) {
      const idx = Math.round(xToIdx(cross.x));
      return idx >= 0 && idx < barsData.length ? idx : -1;
    }
    if (syncTs !== null) return nearestIdxByTime(syncTs);
    return -1;
  }

  function emitHover() {
    const idx = hoverIndex();
    if (idx === lastHoverIdx) return;
    lastHoverIdx = idx;
    if (typeof onHover === "function") onHover(idx >= 0 ? barsData[idx] : null, idx > 0 ? barsData[idx - 1] : null);
  }

  // 十字光标: 竖线贯穿主图+副图 (吸附到 K 线中心)，横线跟随鼠标；时间轴/价格轴/副图轴高亮标签
  function drawCrosshair(ctx, sv) {
    if (!cross && syncTs !== null && barsData.length) return drawSyncLine(ctx, sv);
    if (!cross || !barsData.length) return;
    const { chartW, h, padTop, plotH } = meta;
    const idx = hoverIndex();
    const bottom = h - CHART_PAD_BOTTOM + 4;
    ctx.save();
    ctx.strokeStyle = CHART_THEME.cross;
    ctx.lineWidth = 1;
    ctx.setLineDash([4, 4]);
    if (idx >= 0) {
      const cx = Math.round(idxToX(idx)) + 0.5;
      if (cx >= 0 && cx <= chartW) {
        ctx.beginPath();
        ctx.moveTo(cx, 0);
        ctx.lineTo(cx, bottom);
        ctx.stroke();
      }
    }
    const cy = Math.round(cross.y) + 0.5;
    ctx.beginPath();
    ctx.moveTo(0, cy);
    ctx.lineTo(chartW, cy);
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.font = `600 12px ${CHART_THEME.sans}`;

    // 纵轴标签: 主图价格 / WT_X 数值
    let yText = null;
    if (cross.y >= padTop && cross.y <= padTop + plotH) {
      const p = coordinateToPrice(cross.y);
      if (p !== null) yText = p.toFixed(Math.abs(p) >= 1 ? 2 : 3);
    } else if (meta.wtH > 0 && cross.y >= meta.wtTop && cross.y <= meta.wtTop + meta.wtH && Number.isFinite(meta.wtLo)) {
      const v = meta.wtLo + (1 - (cross.y - meta.wtTop) / meta.wtH) * (meta.wtHi - meta.wtLo);
      yText = v.toFixed(2);
    } else if (meta.esH > 0 && cross.y >= meta.esTop && cross.y <= meta.esTop + meta.esH) {
      const v = ES_LO + (1 - (cross.y - meta.esTop) / meta.esH) * (ES_HI - ES_LO);
      yText = v.toFixed(1);
    }
    if (yText !== null) axisBadge(ctx, yText, chartW + 1, cy - 9, CHART_AXIS_W - 1, 18);

    // 时间轴徽章
    if (idx >= 0) {
      const t = fullBarTime(barsData[idx].time);
      const tw = ctx.measureText(t).width + 12;
      const cx = idxToX(idx);
      const x0 = Math.max(0, Math.min(chartW - tw, cx - tw / 2));
      axisBadge(ctx, t, x0, h - CHART_PAD_BOTTOM + 4, tw, CHART_PAD_BOTTOM - 5);
    }
    ctx.restore();
  }

  // 联动竖线: 其他窗格 hover 的同一时刻；价格轴标出该 K 线收盘价，副图轴标出 WT 值
  function drawSyncLine(ctx, sv) {
    const idx = hoverIndex();
    if (idx < 0) return;
    const { chartW, h } = meta;
    const b = barsData[idx];
    const cx = Math.round(idxToX(idx)) + 0.5;
    ctx.save();
    ctx.font = `600 12px ${CHART_THEME.sans}`;
    if (cx >= 0 && cx <= chartW) {
      ctx.strokeStyle = CHART_THEME.sync;
      ctx.lineWidth = 1;
      ctx.setLineDash([4, 4]);
      ctx.beginPath();
      ctx.moveTo(cx, 0);
      ctx.lineTo(cx, h - CHART_PAD_BOTTOM + 4);
      ctx.stroke();
      ctx.setLineDash([]);
      const y = priceToCoordinate(b.close);
      if (y !== null) {
        ctx.fillStyle = CHART_THEME.sync;
        ctx.beginPath();
        ctx.arc(cx, y, 3, 0, Math.PI * 2);
        ctx.fill();
        ctx.strokeStyle = CHART_THEME.sync;
        ctx.beginPath();
        ctx.moveTo(cx, y + 0.5);
        ctx.lineTo(chartW, y + 0.5);
        ctx.stroke();
      }
      const t = fullBarTime(b.time);
      const tw = ctx.measureText(t).width + 12;
      axisBadge(ctx, t, Math.max(0, Math.min(chartW - tw, cx - tw / 2)), h - CHART_PAD_BOTTOM + 4, tw, CHART_PAD_BOTTOM - 5, "#854d0e");
    }
    const y = priceToCoordinate(b.close);
    if (y !== null && y >= meta.padTop - 9 && y <= meta.padTop + meta.plotH + 9) {
      axisBadge(ctx, Number(b.close).toFixed(2), chartW + 1, y - 9, CHART_AXIS_W - 1, 18, "#854d0e");
    }
    if (meta.wtH > 0 && studies?.data?.wtx && Number.isFinite(meta.wtLo)) {
      const v = sv(studies.data.wtx.wt1, idx);
      if (v !== null) {
        const yw = meta.wtTop + (1 - (v - meta.wtLo) / (meta.wtHi - meta.wtLo)) * meta.wtH;
        axisBadge(ctx, v.toFixed(2), chartW + 1, yw - 9, CHART_AXIS_W - 1, 18, "#854d0e");
      }
    }
    if (meta.esH > 0 && studies?.data?.esrsi) {
      const v = sv(studies.data.esrsi.sig, idx);
      if (v !== null) axisBadge(ctx, v.toFixed(1), chartW + 1, esY(v) - 9, CHART_AXIS_W - 1, 18, "#854d0e");
    }
    ctx.restore();
  }

  // ---------- 内置指标绘制 ----------
  function strokeSeries(ctx, sv, series, color, width, yMap = priceToCoordinate, colorAt = null, step = false) {
    if (!series) return;
    ctx.lineWidth = width;
    let prev = null;
    for (let i = Math.max(0, meta.firstIdx - 1); i <= Math.min(barsData.length - 1, meta.lastIdx + 1); i++) {
      const v = sv(series, i);
      if (v === null) { prev = null; continue; }
      const pt = { x: idxToX(i), y: yMap(v) };
      if (prev && pt.y !== null && prev.y !== null) {
        ctx.strokeStyle = chartInk(colorAt ? colorAt(i) : color);
        ctx.beginPath();
        ctx.moveTo(prev.x, prev.y);
        if (step) ctx.lineTo(pt.x, prev.y);
        ctx.lineTo(pt.x, pt.y);
        ctx.stroke();
      }
      prev = pt;
    }
  }

  function fillBetween(ctx, sv, s1, s2, colorAt, yMap = priceToCoordinate) {
    for (let i = Math.max(1, meta.firstIdx); i <= Math.min(barsData.length - 1, meta.lastIdx + 1); i++) {
      const a0 = sv(s1, i - 1), b0 = sv(s2, i - 1), a1 = sv(s1, i), b1 = sv(s2, i);
      if (a0 === null || b0 === null || a1 === null || b1 === null) continue;
      const x0 = idxToX(i - 1), x1 = idxToX(i);
      ctx.fillStyle = colorAt(i);
      ctx.beginPath();
      ctx.moveTo(x0, yMap(a0));
      ctx.lineTo(x1, yMap(a1));
      ctx.lineTo(x1, yMap(b1));
      ctx.lineTo(x0, yMap(b0));
      ctx.closePath();
      ctx.fill();
    }
  }

  // K 线之下: BB 填充 / Hull 填充
  function drawIdealBack(ctx, sv) {
    const c = studies.cfg.ideal;
    const d = studies.data.ideal;
    if (c.bb_fill) fillBetween(ctx, sv, d.bb_upper, d.bb_lower, () => "rgba(33,150,243,0.10)");
    if (c.hull_fill) {
      fillBetween(ctx, sv, d.hull_a, d.hull_b, (i) => (sv(d.hull_up, i) ? "rgba(0,255,0,0.45)" : "rgba(255,0,0,0.45)"));
    }
  }

  // K 线之上: 各线 + Buy/Sell 标记
  function drawIdealFront(ctx, sv) {
    const c = studies.cfg.ideal;
    const d = studies.data.ideal;
    if (c.nma) strokeSeries(ctx, sv, d.nma, "#e5e7eb", 2, priceToCoordinate, null, true);
    if (c.vwap) strokeSeries(ctx, sv, d.vwap, "#e91e63", 2);
    if (c.bb_basis) strokeSeries(ctx, sv, d.bb_basis, "#f44336", 1);
    if (c.bb_top) strokeSeries(ctx, sv, d.bb_upper, "#2196f3", 1);
    if (c.bb_bottom) strokeSeries(ctx, sv, d.bb_lower, "#311b92", 1);
    const hullColor = (i) => (sv(d.hull_up, i) ? "rgba(0,255,0,0.25)" : "rgba(255,0,0,0.25)");
    if (c.hull_long) strokeSeries(ctx, sv, d.hull_a, null, 1, priceToCoordinate, hullColor);
    if (c.hull_short) strokeSeries(ctx, sv, d.hull_b, null, 1, priceToCoordinate, hullColor);
    if (!c.show_cross) return;
    const tagAt = (idx, text, bg, above) => {
      if (idx < meta.firstIdx || idx > meta.lastIdx || !barsData[idx]) return;
      const b = barsData[idx];
      const x = idxToX(idx);
      const y = priceToCoordinate(above ? b.high : b.low);
      if (y === null) return;
      ctx.font = `700 12px ${CHART_THEME.sans}`;
      const tw = ctx.measureText(text).width + 8;
      const th = 14;
      const top = above ? y - 7 - th : y + 7;
      ctx.fillStyle = bg;
      ctx.beginPath();
      ctx.moveTo(x, above ? y - 2 : y + 2);
      ctx.lineTo(x - 4, above ? top + th : top);
      ctx.lineTo(x + 4, above ? top + th : top);
      ctx.fill();
      ctx.fillRect(x - tw / 2, top, tw, th);
      ctx.fillStyle = "#ffffff";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      fillTextPx(ctx, text, x, top + th / 2);
    };
    // 指标索引 → 当前 K 线索引 (按时间)
    const times = studies.data.times || [];
    const toBar = (j) => studies.bmap.get(times[j]);
    if (c.sig_sell) for (const j of d.sell_idx || []) { const i = toBar(j); if (i !== undefined) tagAt(i, "Sell", "#f23645", true); }
    if (c.sig_buy) for (const j of d.buy_idx || []) { const i = toBar(j); if (i !== undefined) tagAt(i, "Buy", "#089981", false); }
  }

  // ES Stoch RSI 副图: 固定 0~100 刻度 (留边)
  const ES_LO = -8;
  const ES_HI = 108;
  function esY(v) {
    return meta.esTop + (1 - (v - ES_LO) / (ES_HI - ES_LO)) * meta.esH;
  }

  function drawEsPanel(ctx, sv) {
    const c = studies.cfg.esrsi;
    const d = studies.data.esrsi;
    const top = meta.esTop;
    const H = meta.esH;
    const W = meta.chartW;
    ctx.fillStyle = CHART_THEME.sub;
    ctx.fillRect(0, top - 4, W, H + 6);
    ctx.strokeStyle = CHART_THEME.axis;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(0, top - 4.5);
    ctx.lineTo(W, top - 4.5);
    ctx.stroke();
    ctx.save();
    ctx.beginPath();
    ctx.rect(0, top - 4, W, H + 6);
    ctx.clip();
    // 80/20 之间背景 (purple, 默认 transp 90)
    ctx.fillStyle = "rgba(128,0,128,0.12)";
    ctx.fillRect(0, esY(80), W, esY(20) - esY(80));
    ctx.strokeStyle = CHART_THEME.cross;
    ctx.setLineDash([4, 4]);
    for (const lv of [80, 20]) {
      ctx.beginPath();
      ctx.moveTo(0, Math.round(esY(lv)) + 0.5);
      ctx.lineTo(W, Math.round(esY(lv)) + 0.5);
      ctx.stroke();
    }
    ctx.setLineDash([]);
    strokeSeries(ctx, sv, d.sig, "#0094ff", 1.5, esY);
    strokeSeries(ctx, sv, d.ma, "#ff6a00", 1.5, esY);
    if (c.showsignals) {
      const r = Math.max(2.5, Math.min(4, view.barSpacing * 0.35));
      for (const [series, color] of [[d.buy_dots, "#008fff"], [d.sell_dots, "#ff0000"]]) {
        for (let i = meta.firstIdx; i <= meta.lastIdx; i++) {
          const v = sv(series, i);
          if (v === null) continue;
          ctx.fillStyle = color;
          ctx.beginPath();
          ctx.arc(idxToX(i), esY(v), r, 0, Math.PI * 2);
          ctx.fill();
        }
      }
    }
    ctx.restore();
    ctx.font = `600 12px ${CHART_THEME.sans}`;
    ctx.textAlign = "left";
    ctx.textBaseline = "top";
    const lk = sv(d.sig, barsData.length - 1);
    const ld = sv(d.ma, barsData.length - 1);
    ctx.fillStyle = CHART_THEME.text;
    fillTextPx(ctx, `ES Stoch RSI ${c.smoothK} ${c.smoothD} ${c.lengthRSI} ${c.lengthStoch}`, 6, top - 1);
    const off = ctx.measureText(`ES Stoch RSI ${c.smoothK} ${c.smoothD} ${c.lengthRSI} ${c.lengthStoch}  `).width + 6;
    if (lk !== null) { ctx.fillStyle = "#0094ff"; fillTextPx(ctx, lk.toFixed(1), off, top - 1); }
    if (ld !== null) { ctx.fillStyle = "#ff6a00"; fillTextPx(ctx, ld.toFixed(1), off + 40, top - 1); }
    ctx.textBaseline = "middle";
    ctx.fillStyle = CHART_THEME.text;
    for (const v of [80, 20]) fillTextPx(ctx, String(v), W + 5, esY(v));
  }

  function drawWtPanel(ctx, sv) {
    const c = studies.cfg.wtx;
    const d = studies.data.wtx;
    const top = meta.wtTop;
    const H = meta.wtH;
    const W = meta.chartW;
    const nsc = Number(d.nsc), nsv = Number(d.nsv);
    let lo = nsv - 40, hi = nsc + 35;
    for (let i = meta.firstIdx; i <= meta.lastIdx; i++) {
      for (const s of [d.wt1, d.wt2, d.hist, d.extra_ma]) {
        const v = sv(s, i);
        if (v !== null) { lo = Math.min(lo, v); hi = Math.max(hi, v); }
      }
    }
    const pad = (hi - lo) * 0.04;
    lo -= pad; hi += pad;
    const yMap = (v) => top + (1 - (v - lo) / (hi - lo)) * H;
    meta.wtLo = lo;
    meta.wtHi = hi;

    ctx.fillStyle = CHART_THEME.sub;
    ctx.fillRect(0, top - 4, W, H + 6);
    ctx.strokeStyle = CHART_THEME.axis;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(0, top - 4.5);
    ctx.lineTo(W, top - 4.5);
    ctx.stroke();

    ctx.save();
    ctx.beginPath();
    ctx.rect(0, top - 4, W, H + 6);
    ctx.clip();
    // 8 档超买/超卖梯度带
    const ob = [0, 5, 10, 15, 20, 25, 30, 35].map((k) => nsc + k);
    const os = [-5, -10, -15, -20, -25, -30, -35, -40].map((k) => nsv + k);
    const alphas = [0.25, 0.3, 0.35, 0.4, 0.45, 0.5, 0.55];
    for (let k = 0; k < 7; k++) {
      ctx.fillStyle = `rgba(255,0,0,${alphas[k] * 0.6})`;
      ctx.fillRect(0, yMap(ob[k + 1]), W, yMap(ob[k]) - yMap(ob[k + 1]));
      ctx.fillStyle = `rgba(0,255,19,${alphas[k] * 0.45})`;
      ctx.fillRect(0, yMap(os[k]), W, yMap(os[k + 1]) - yMap(os[k]));
    }
    // 0 轴
    ctx.strokeStyle = CHART_THEME.axis;
    ctx.beginPath();
    ctx.moveTo(0, yMap(0));
    ctx.lineTo(W, yMap(0));
    ctx.stroke();
    // 直方图 (area: wt1 - wt2 到 0)
    if (c.show_hist && d.hist) {
      ctx.fillStyle = "rgba(0,155,186,0.22)";
      const y0 = yMap(0);
      for (let i = Math.max(1, meta.firstIdx); i <= Math.min(barsData.length - 1, meta.lastIdx + 1); i++) {
        const a = sv(d.hist, i - 1), b = sv(d.hist, i);
        if (a === null || b === null) continue;
        ctx.beginPath();
        ctx.moveTo(idxToX(i - 1), y0);
        ctx.lineTo(idxToX(i - 1), yMap(a));
        ctx.lineTo(idxToX(i), yMap(b));
        ctx.lineTo(idxToX(i), y0);
        ctx.closePath();
        ctx.fill();
      }
    }
    if (c.show_extra_ma) {
      strokeSeries(ctx, sv, d.extra_ma, null, 3, yMap, (i) => (sv(d.extra_dir, i) > 0 ? "rgba(46,139,87,0.9)" : sv(d.extra_dir, i) < 0 ? "rgba(255,69,0,0.9)" : "rgba(0,0,0,0)"));
    }
    if (c.show_signal) strokeSeries(ctx, sv, d.wt2, "#FF8B00", 1, yMap);
    strokeSeries(ctx, sv, d.wt1, null, 1.5, yMap, (i) => (sv(d.direction, i) > 0 ? "#0AAC00" : sv(d.direction, i) < 0 ? "#FF0000" : "#888"));
    // 买卖圆点
    const dot = (series, color) => {
      for (let i = meta.firstIdx; i <= meta.lastIdx; i++) {
        const v = sv(series, i);
        if (v === null) continue;
        ctx.fillStyle = color;
        ctx.beginPath();
        ctx.arc(idxToX(i), yMap(v), Math.max(2.5, Math.min(4, view.barSpacing * 0.35)), 0, Math.PI * 2);
        ctx.fill();
      }
    };
    dot(d.sell_dots, "#FF0000");
    dot(d.buy_dots, "#0AAC00");
    // 背离
    const times = studies.data.times || [];
    for (const dv of d.divs || []) {
      const i1 = studies.bmap.get(times[dv.idx]);
      if (i1 === undefined) continue;
      const bear = dv.kind.endsWith("bear");
      const col = bear ? "#FF0000" : "#0AAC00";
      if (dv.prev_idx !== null && dv.prev_idx !== undefined && dv.prev_y !== null) {
        const i0 = studies.bmap.get(times[dv.prev_idx]);
        if (i0 !== undefined) {
          ctx.strokeStyle = col;
          ctx.lineWidth = 2;
          ctx.beginPath();
          ctx.moveTo(idxToX(i0), yMap(dv.prev_y));
          ctx.lineTo(idxToX(i1), yMap(dv.y));
          ctx.stroke();
        }
      }
      if (dv.text && dv.label_y !== null) {
        ctx.font = `600 11px ${CHART_THEME.sans}`;
        const tw = ctx.measureText(dv.text).width + 6;
        const y = yMap(dv.label_y);
        ctx.fillStyle = col;
        ctx.fillRect(idxToX(i1) - tw / 2, bear ? y - 14 : y, tw, 13);
        ctx.fillStyle = "#FDFEFE";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        fillTextPx(ctx, dv.text, idxToX(i1), bear ? y - 7.5 : y + 6.5);
      }
    }
    ctx.restore();
    // 标题与刻度
    ctx.font = `600 12px ${CHART_THEME.sans}`;
    ctx.textAlign = "left";
    ctx.textBaseline = "top";
    ctx.fillStyle = CHART_THEME.text;
    const lastV = sv(d.wt1, barsData.length - 1);
    fillTextPx(ctx, `WT_X ${c.n1} ${c.n2}${lastV !== null ? `  ${lastV.toFixed(2)}` : ""}`, 6, top - 1);
    ctx.textBaseline = "middle";
    for (const v of [nsc, 0, nsv]) {
      ctx.fillStyle = v > 0 ? chartInk("#f87171") : v < 0 ? chartInk("#4ade80") : CHART_THEME.text;
      fillTextPx(ctx, String(v), W + 5, yMap(v));
    }
  }

  let rafPending = false, notifyPending = false;
  function scheduleDraw(withNotify = true) {
    if (withNotify) notifyPending = true; // 合并同一帧内的多次请求时不丢失「需要通知覆盖层」
    if (rafPending) return;
    rafPending = true;
    requestAnimationFrame(() => {
      rafPending = false;
      const n = notifyPending;
      notifyPending = false;
      draw();
      if (n) notify();
    });
  }

  new ResizeObserver(() => scheduleDraw(true)).observe(container);

  return {
    redraw() { scheduleDraw(false); },
    plotRange() { return [meta.padTop, meta.padTop + meta.plotH]; },
    // 副图分隔线信息: 仅包含已开启副图的分隔线 (y 为分隔缝中心)
    subInfo() {
      const keys = [], heights = [], dividers = [];
      if (meta.wtH > 0) { keys.push("wt"); heights.push(meta.wtH); dividers.push({ y: meta.wtTop - 4 }); }
      if (meta.esH > 0) { keys.push("es"); heights.push(meta.esH); dividers.push({ y: meta.esTop - 4 }); }
      return { avail: meta.avail || 0, keys, heights, dividers, chartW: meta.chartW };
    },
    relayout() { draw(); notify(); },
    setBars(nextBars) {
      barsData = Array.isArray(nextBars) ? nextBars : [];
      if (studies) {
        studies.bmap = new Map();
        barsData.forEach((b, i) => studies.bmap.set(b.time, i));
      }
      scheduleDraw(false);
    },
    setCrosshair(x, y) {
      cross = x === null ? null : { x, y };
      emitHover();
      scheduleDraw(false);
    },
    setSyncTime(ts) {
      const next = ts === null || ts === undefined ? null : Number(ts);
      if (next === syncTs) return;
      syncTs = next;
      if (!cross) emitHover();
      scheduleDraw(false);
    },
    setHoverHandler(fn) {
      onHover = fn;
    },
    setStudies(cfg, data) {
      if (!cfg) { studies = null; scheduleDraw(true); return; }
      const tmap = new Map();
      (data?.times || []).forEach((t, j) => tmap.set(t, j));
      const bmap = new Map();
      barsData.forEach((b, i) => bmap.set(b.time, i));
      const subSig = (st) => (st ? `${Boolean(st.cfg.wtx.enabled && st.data?.wtx)}|${Boolean(st.cfg.esrsi?.enabled && st.data?.esrsi)}` : "");
      studies = { cfg, data, tmap, bmap };
      // 副图开关会改变主图高度 → 通知覆盖层 (TP/SL 线) 重新定位
      scheduleDraw(true); // 副图开关 / 数据到达都会改变主图高度与分隔线位置 (cfg 与旧 studies 共享引用，无法靠签名比较)
    },
    setEmas(nextEmas) {
      emaList = Array.isArray(nextEmas) ? nextEmas : [];
      scheduleDraw(false);
    },
    setKtype(kt) {
      ktype = kt;
    },
    setLastPrice(p) {
      lastPrice = Number(p) || 0;
    },
    setEmptyText(t) {
      emptyText = t;
    },
    getChartWidth() {
      return meta.chartW;
    },
    isAutoScale() {
      return view.autoScale;
    },
    // 鼠标滚轮缩放 K 线密度 (以鼠标 x 位置为锚点)
    zoomTime(deltaY, anchorX) {
      if (!barsData.length) return;
      const anchorIdx = xToIdx(anchorX);
      const factor = Math.exp(-deltaY * 0.0015);
      view.barSpacing *= factor;
      clampView();
      // 保持锚点下的K线不动
      const n = barsData.length;
      view.rightOffset = (meta.chartW - 6 - anchorX) / view.barSpacing - (n - 1 - anchorIdx) - 0.5;
      clampView();
      draw();
      notify();
    },
    // 拖拽平移: dx 像素横移, dy 像素纵移 (仅手动价格比例下生效)
    pan(dx, dy) {
      view.rightOffset += dx / view.barSpacing;
      clampView();
      if (dy && !view.autoScale) {
        const perPx = (meta.maxP - meta.minP) / meta.plotH;
        view.manualMin += dy * perPx;
        view.manualMax += dy * perPx;
      }
      draw();
      notify();
    },
    // 价格轴缩放: factor>1 拉伸价格区间 (K 线变扁)，以 anchorPrice 为中心
    scalePrice(factor, anchorPrice) {
      if (view.autoScale) {
        view.manualMin = meta.minP;
        view.manualMax = meta.maxP;
        view.autoScale = false;
      }
      const a = Number.isFinite(anchorPrice) ? anchorPrice : (view.manualMin + view.manualMax) / 2;
      const lo = a - (a - view.manualMin) * factor;
      const hi = a + (view.manualMax - a) * factor;
      if (hi - lo > 1e-4 && hi - lo < 1e6) {
        view.manualMin = lo;
        view.manualMax = hi;
      }
      draw();
      notify();
    },
    setAutoScale(on) {
      view.autoScale = Boolean(on);
      draw();
      notify();
    },
    resetView() {
      view.barSpacing = 8;
      view.rightOffset = 0;
      view.autoScale = true;
      draw();
      notify();
    },
    // 成交时间 -> K 线 x 坐标 (不在可视区返回 null)。
    // 分钟K 时间为 K 线结束时间: 取第一根 time >= ts；30秒K 为起始时间: 取最后一根 time <= ts；
    // 日/周/月等: 以成交当日 0 点比较
    xForTime(ts) {
      const n = barsData.length;
      if (!n || !Number.isFinite(ts)) return null;
      let idx = -1;
      if (ktype === "30s") {
        let lo = 0, hi = n - 1;
        while (lo <= hi) {
          const mid = (lo + hi) >> 1;
          if (barsData[mid].time <= ts) { idx = mid; lo = mid + 1; } else hi = mid - 1;
        }
      } else {
        let target = ts;
        if (["day", "week", "month", "quarter", "year"].includes(ktype)) {
          const d = new Date(ts * 1000);
          d.setHours(0, 0, 0, 0);
          target = d.getTime() / 1000;
        }
        let lo = 0, hi = n - 1;
        while (lo <= hi) {
          const mid = (lo + hi) >> 1;
          if (barsData[mid].time >= target) { idx = mid; hi = mid - 1; } else lo = mid + 1;
        }
      }
      if (idx < 0) return null;
      const x = idxToX(idx);
      if (x < 0 || x > meta.chartW) return null;
      return { x, idx, barSpacing: view.barSpacing };
    },
    // 成交箭头的 y 坐标: 买入在 K 线最低价下方，卖出在最高价上方；
    // 该处已有指标 Buy/Sell 标签时再外移；超出主图返回 null
    execMarkerY(idx, isBuy) {
      const b = barsData[idx];
      const y = b ? priceToCoordinate(isBuy ? b.low : b.high) : null;
      if (y === null) return null;
      const c = studies?.cfg.ideal;
      const sig = c?.show_cross && (isBuy ? c.sig_buy : c.sig_sell) ? studies.data?.ideal?.[isBuy ? "buy_idx" : "sell_idx"] : null;
      const tagged = (sig || []).some((j) => studies.data.times?.[j] === b.time);
      const out = y + (isBuy ? 1 : -1) * (tagged ? 24 : 4);
      return out < meta.padTop - 14 || out > meta.padTop + meta.plotH + 4 ? null : out;
    },
    priceToCoordinate,
    coordinateToPrice,
    redraw: draw,
  };
}

// ================= 1. 初始化多 View 标签条 + 4 个独立图表窗格 =================
function renderViewTabsStrip() {
  const strip = el("view-tabs-strip");
  if (!strip) return;
  const vc = latestState.view_count || 1;
  const fp = latestState.focused_pane || 0;

  let html = "";
  for (let i = 0; i < vc; i++) {
    const code = latestState.pane_codes?.[i] || "";
    const shortName = code ? formatShortOptionName(code) : "未选合约";
    const activeCls = i === fp ? "active" : "";
    html += `<button type="button" class="view-tab-btn ${activeCls}" data-tab-idx="${i}" title="${code}">W${i + 1}: ${shortName}</button>`;
  }
  html += pairSwitchHtml();
  if (strip._html === html) return; // 内容未变时不重建，避免吞掉点击
  strip._html = html;
  strip.innerHTML = html;
  bindPairSwitch(strip);

  strip.querySelectorAll("[data-tab-idx]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const idx = Number(btn.dataset.tabIdx);
      latestState.focused_pane = idx;
      applyState(latestState);
      showLog(`已切换到窗口 W${idx + 1}`);
      await apiPost("/api/set_layout", { focused_pane: idx });
    });
  });
}

// 周期按短 → 长排序 (从 30秒 开始)；默认 1分
const KTYPE_OPTIONS = [
  { id: "30s", label: "30秒" },
  { id: "1m", label: "1分" },
  { id: "3m", label: "3分" },
  { id: "5m", label: "5分" },
  { id: "10m", label: "10分" },
  { id: "15m", label: "15分" },
  { id: "30m", label: "30分" },
  { id: "60m", label: "1小时" },
  { id: "5d", label: "5日" },
  { id: "day", label: "日K" },
  { id: "week", label: "周K" },
  { id: "month", label: "月K" },
  { id: "quarter", label: "季K" },
  { id: "year", label: "年K" },
];
// 窗格顶部常驻的快捷周期按钮 (同样按短 → 长)，其余收纳在「更多」下拉中
const KTYPE_QUICK = ["30s", "1m", "5m", "15m", "60m", "day"];

function ktypeLabel(id) {
  return (KTYPE_OPTIONS.find((k) => k.id === id) || { label: id }).label;
}

function paneKtype(i) {
  return latestState?.pane_ktypes?.[i] || "1m";
}

// 图表手势会话 (平移 / 价格轴缩放)
let chartGesture = null;

async function switchPaneKtype(i, kt) {
  if (!latestState.pane_ktypes) latestState.pane_ktypes = ["1m", "1m", "1m", "1m"];
  if (latestState.pane_ktypes[i] === kt) return;
  latestState.pane_ktypes[i] = kt;
  latestState.focused_pane = i;
  panes[i]?.chart.resetView();
  applyState(latestState);
  showLog(`窗口 W${i + 1} 切换周期: ${ktypeLabel(kt)}`);
  await apiPost("/api/set_pane_ktype", { pane: i, ktype: kt });
}

function renderPaneKtypeBar(i) {
  const bar = el(`pane-kt-bar-${i}`);
  if (!bar) return;
  const cur = paneKtype(i);
  bar.querySelectorAll("[data-kt]").forEach((b) => b.classList.toggle("active", b.dataset.kt === cur));
  const more = el(`pane-kt-more-${i}`);
  if (more) {
    const inMore = !KTYPE_QUICK.includes(cur);
    more.value = inMore ? cur : "";
    more.classList.toggle("active", inMore);
  }
  const autoBtn = el(`pane-auto-btn-${i}`);
  if (autoBtn && panes[i]) autoBtn.classList.toggle("active", panes[i].chart.isAutoScale());
}

function buildPanesDOM() {
  const grid = el("panes-grid");
  grid.innerHTML = "";

  for (let i = 0; i < 4; i++) {
    const paneEl = document.createElement("div");
    paneEl.className = `chart-pane${i === 0 ? " focused" : ""}`;
    paneEl.dataset.pane = String(i);
    if (i > 0) paneEl.classList.add("hidden");

    const quickBtns = KTYPE_QUICK
      .map((id) => `<button type="button" class="kt-btn" data-kt="${id}">${ktypeLabel(id)}</button>`)
      .join("");
    const moreOpts = KTYPE_OPTIONS.filter((k) => !KTYPE_QUICK.includes(k.id))
      .map((k) => `<option value="${k.id}">${k.label}</option>`)
      .join("");

    paneEl.innerHTML = `
      <div class="pane-header">
        <div class="pane-left-info">
          <span class="pane-idx-badge">W${i + 1}</span>
          <button type="button" class="pane-contract-btn" id="pane-code-btn-${i}" title="点击打开 T 型期权链替换此窗口合约">未加载合约 ▾</button>
          <div class="pane-kt-bar" id="pane-kt-bar-${i}">
            ${quickBtns}
            <select class="kt-more" id="pane-kt-more-${i}" title="更多周期">
              <option value="">更多 ▾</option>
              ${moreOpts}
            </select>
          </div>
        </div>
        <div class="pane-right-tools">
          <span class="pane-pnl-tag" id="pane-pnl-${i}"></span>
          <button type="button" class="mini-tool-btn active" id="pane-auto-btn-${i}" title="价格轴自动缩放">自动</button>
          <button type="button" class="mini-tool-btn" id="pane-reset-btn-${i}" title="重置缩放/平移 (回到最新K线)">重置</button>
          <button type="button" class="mini-tool-btn" id="pane-ema-btn-${i}" title="配置此窗口的 EMA 均线指标">EMA</button>
        </div>
      </div>
      <div class="pane-chart-wrap" id="pane-wrap-${i}">
        <div class="pane-tv-box" id="pane-tv-${i}"></div>
        <div class="pane-float" id="pane-float-${i}">
          <div class="pane-ohlc" id="pane-ohlc-${i}"></div>
          <div class="pane-float-row">
            <div class="ct-box" id="ct-box-${i}">
              <button type="button" class="ct-btn sell" data-ct="SELL" tabindex="-1" disabled><em>卖</em><b>...</b></button>
              <div class="ct-mid">
                <span class="ct-spread">...</span>
                <span class="ct-qty"><button type="button" data-ctq="-1" tabindex="-1" title="减 1 张">−</button><b title="张数 (点击切换 1/2/5/10，与右侧面板同步)">1</b><button type="button" data-ctq="1" tabindex="-1" title="加 1 张">+</button></span>
              </div>
              <button type="button" class="ct-btn buy" data-ct="BUY" tabindex="-1" disabled><em>买</em><b>...</b></button>
            </div>
            <button type="button" class="ind-chip" id="ind-chip-${i}" title="指标读数与显隐">⌄ 0</button>
          </div>
          <div class="ct-msg hidden" id="ct-msg-${i}"></div>
          <div class="ind-panel hidden" id="ind-panel-${i}"></div>
        </div>
        <button type="button" class="axis-plus-pill hidden" id="axis-plus-${i}" title="点击在此价格水平下单或画线">+</button>
        <div class="pane-overlay" id="pane-overlay-${i}"></div>
      </div>
    `;

    grid.appendChild(paneEl);

    const wrapEl = el(`pane-wrap-${i}`);
    const plusBtn = el(`axis-plus-${i}`);
    const tvContainer = el(`pane-tv-${i}`);
    // 视口变化 (缩放/平移/尺寸) 时同步重绘持仓线、订单线与水平线
    const localChart = createLocalCanvasChart(tvContainer, () => {
      updateSubSplits(i);
      renderPaneOverlay(i);
      renderPaneKtypeBar(i);
    });
    const emaConfig = loadPaneEmaConfig(i);

    const isOnAxis = (clientX) => {
      const rect = wrapEl.getBoundingClientRect();
      return clientX - rect.left > localChart.getChartWidth();
    };

    let hoverPrice = 0;
    localChart.setHoverHandler((bar, prev) => {
      renderPaneOhlc(i, bar, prev);
      // 仅由鼠标所在窗格广播 hover 时间到其他窗格
      if (hoverSourcePane === i || hoverSourcePane === null) broadcastHoverTime(i, bar ? bar.time : null);
    });
    wrapEl.addEventListener("mousemove", (e) => {
      const rect = wrapEl.getBoundingClientRect();
      const relY = e.clientY - rect.top;
      const onAxis = isOnAxis(e.clientX);
      // 十字光标: 拖拽 TP/SL 或平移时隐藏，避免干扰
      hoverSourcePane = i;
      const onFloat = Boolean(e.target.closest(".pane-float"));
      if (!dealPopupPinned && !e.target.closest(".deal-marker")) hideDealPopup();
      if (layoutDrag || dragSession || chartGesture || onAxis || onFloat || e.target.closest(".sub-split")) localChart.setCrosshair(null, null);
      else localChart.setCrosshair(e.clientX - rect.left, relY);
      if (dragSession || chartGesture) return;
      wrapEl.style.cursor = onAxis ? "ns-resize" : "crosshair";
      if (onAxis || onFloat || !ctCfg.showPlus || relY < 8 || relY > rect.height - 26) {
        plusBtn.classList.add("hidden");
        return;
      }
      const rawP = localChart.coordinateToPrice(relY);
      const code = latestState?.pane_codes?.[i] || "";
      if (rawP !== null && rawP > 0 && code) {
        hoverPrice = roundOptionPrice(code, rawP);
        plusBtn.style.top = `${relY}px`;
        plusBtn.classList.remove("hidden");
        // 菜单打开期间锁定其价位，鼠标划过图表不得改写
        if (el("price-ctx-menu").classList.contains("hidden")) priceMenuContext = { paneIdx: i, code, price: hoverPrice };
      } else {
        plusBtn.classList.add("hidden");
      }
    });

    wrapEl.addEventListener("mouseleave", () => {
      plusBtn.classList.add("hidden");
      if (!dealPopupPinned) hideDealPopup();
      localChart.setCrosshair(null, null);
      broadcastHoverTime(i, null);
      hoverSourcePane = null;
    });

    plusBtn.addEventListener("mousedown", (e) => e.stopPropagation());
    plusBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      const code = latestState?.pane_codes?.[i] || "";
      if (!code || hoverPrice <= 0) return;
      reviveDraft(code);
      openPriceContextMenu(i, code, hoverPrice, plusBtn.getBoundingClientRect().left - 4, e.clientY, true);
    });

    // 滚轮: 图表区缩放 K 线密度；价格轴区缩放价格比例
    wrapEl.addEventListener(
      "wheel",
      (e) => {
        e.preventDefault();
        if (layoutDrag) return;
        const rect = wrapEl.getBoundingClientRect();
        if (isOnAxis(e.clientX)) {
          const anchor = localChart.coordinateToPrice(e.clientY - rect.top);
          localChart.scalePrice(Math.exp(e.deltaY * 0.0015), anchor);
        } else if (e.shiftKey || Math.abs(e.deltaX) > Math.abs(e.deltaY)) {
          localChart.pan(-(e.deltaX || e.deltaY), 0);
        } else {
          localChart.zoomTime(e.deltaY, e.clientX - rect.left);
        }
        plusBtn.classList.add("hidden");
      },
      { passive: false }
    );

    wrapEl.addEventListener("dblclick", (e) => {
      if (isOnAxis(e.clientX)) {
        localChart.setAutoScale(true);
        showLog(`窗口 W${i + 1} 价格轴已恢复自动缩放`);
      }
    });

    wrapEl.addEventListener("mousedown", (e) => {
      if (layoutDrag || e.target.closest(".sub-split")) return;
      if (latestState && latestState.focused_pane !== i) {
        latestState.focused_pane = i;
        applyState(latestState);
        apiPost("/api/set_layout", { focused_pane: i });
      }
      if (e.button !== 0) return;
      e.preventDefault();
      chartGesture = {
        paneIdx: i,
        mode: isOnAxis(e.clientX) ? "axis" : "pan",
        startX: e.clientX,
        startY: e.clientY,
        lastX: e.clientX,
        lastY: e.clientY,
        moved: false,
      };
      plusBtn.classList.add("hidden");
    });

    wrapEl.addEventListener("contextmenu", (e) => {
      e.preventDefault();
      const rect = wrapEl.getBoundingClientRect();
      const relY = e.clientY - rect.top;
      const code = latestState?.pane_codes?.[i] || "";
      const rawP = localChart.coordinateToPrice(relY);
      if (code && rawP !== null && rawP > 0) {
        openPriceContextMenu(i, code, roundOptionPrice(code, rawP), e.clientX, e.clientY);
      }
    });

    el(`pane-code-btn-${i}`).addEventListener("click", (e) => {
      e.stopPropagation();
      openTChainModal(i);
    });

    el(`pane-ema-btn-${i}`).addEventListener("click", (e) => {
      e.stopPropagation();
      openEmaModal(i);
    });

    el(`pane-auto-btn-${i}`).addEventListener("click", (e) => {
      e.stopPropagation();
      const on = !localChart.isAutoScale();
      localChart.setAutoScale(on);
      showLog(`窗口 W${i + 1} 价格轴${on ? "自动缩放" : "锁定当前比例"}`);
    });

    el(`pane-reset-btn-${i}`).addEventListener("click", (e) => {
      e.stopPropagation();
      localChart.resetView();
      showLog(`窗口 W${i + 1} 已重置缩放`);
    });

    el(`pane-kt-bar-${i}`).querySelectorAll("[data-kt]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        switchPaneKtype(i, btn.dataset.kt);
      });
    });
    el(`pane-kt-more-${i}`).addEventListener("change", (e) => {
      if (e.target.value) switchPaneKtype(i, e.target.value);
    });

    panes.push({
      idx: i,
      el: paneEl,
      chart: localChart,
      candleSeries: localChart,
      emaConfig,
    });
    bindPaneTrade(i);
  }
}

// ---------- 副图分隔线 (主图/副图、副图/副图) 拖拽 + 右侧下单面板宽度拖拽 ----------
let layoutDrag = null; // { kind: "sub"|"desk", ... }
function updateSubSplits(i) {
  const wrap = el(`pane-wrap-${i}`), pane = panes[i];
  if (!wrap || !pane?.chart?.subInfo) return;
  const info = pane.chart.subInfo();
  const have = [...wrap.querySelectorAll(":scope > .sub-split")];
  while (have.length > info.dividers.length) have.pop().remove();
  while (have.length < info.dividers.length) {
    const d = document.createElement("div");
    d.className = "sub-split"; d.title = "上下拖动调节副图高度，双击恢复默认";
    d.addEventListener("mousedown", (e) => beginSubDrag(e, i, Number(d.dataset.idx)));
    d.addEventListener("dblclick", (e) => { e.stopPropagation(); resetSubLayout(); });
    wrap.appendChild(d);
    have.push(d);
  }
  info.dividers.forEach((dv, k) => {
    const d = have[k];
    d.dataset.idx = String(k);
    d.dataset.key = info.keys[k];
    d.style.top = `${Math.round(dv.y) - 5}px`;
    d.style.width = `${Math.round(info.chartW)}px`;
  });
}
function refreshAllSubLayouts() {
  for (const p of panes) { try { p.chart.relayout(); } catch (_) {} }
}
function resetSubLayout() {
  SUB_LAYOUT.wt = null; SUB_LAYOUT.es = null;
  saveSubLayout();
  refreshAllSubLayouts();
}
function beginSubDrag(e, paneIdx, idx) {
  if (e.button !== 0) return;
  e.preventDefault(); e.stopPropagation();
  const info = panes[paneIdx].chart.subInfo();
  layoutDrag = { kind: "sub", paneIdx, idx, startY: e.clientY, info, el: e.currentTarget };
  e.currentTarget.classList.add("active");
  document.body.classList.add("layout-dragging");
  document.body.style.cursor = "ns-resize";
  for (const p of panes) p.chart.setCrosshair(null, null);
}
// 拖拽: idx=0 为主图/首个副图分隔线 (上移 = 副图变高)；idx=1 为两副图之间 (总高不变，上副图随之增减)
function applySubDrag(clientY) {
  const g = layoutDrag, info = g.info, avail = info.avail;
  if (!(avail > 0)) return;
  const dy = (clientY - g.startY) / uiScale;
  const lo = Math.max(SUB_MIN_RATIO * avail, SUB_MIN_PX), hi = SUB_MAX_RATIO * avail;
  const n = info.keys.length, H = info.heights.slice();
  const mainMin = MAIN_MIN_RATIO * avail;
  const others = H.reduce((a, b) => a + b, 0) + n * SUB_GAP;
  if (g.idx === 0) {
    const maxByMain = avail - mainMin - (others - H[0]);
    const h0 = Math.max(lo, Math.min(hi, maxByMain, H[0] - dy));
    SUB_LAYOUT[info.keys[0]] = h0 / avail;
    if (n === 2) SUB_LAYOUT[info.keys[1]] = H[1] / avail;
  } else {
    const S = H[0] + H[1];
    const h0 = Math.max(Math.max(lo, S - hi), Math.min(Math.min(hi, S - lo), H[0] + dy));
    const dFinal = h0 - H[0];
    SUB_LAYOUT[info.keys[0]] = (H[0] + dFinal) / avail;
    SUB_LAYOUT[info.keys[1]] = (H[1] - dFinal) / avail;
  }
  refreshAllSubLayouts();
}
function beginDeskDrag(e) {
  if (e.button !== 0) return;
  e.preventDefault();
  layoutDrag = { kind: "desk", raf: 0 };
  el("desk-split").classList.add("active");
  document.body.classList.add("layout-dragging");
  document.body.style.cursor = "col-resize";
}
const DESK_KEY = "desk_deskw_v1", DESK_DEFAULT_W = 332, DESK_MIN_W = 290, DESK_MAX_W = 520;
function clampDeskW(w) {
  const cap = Math.max(DESK_MIN_W, Math.min(DESK_MAX_W, (window.innerWidth / uiScale) * 0.45));
  return Math.round(Math.max(DESK_MIN_W, Math.min(cap, w)));
}
function setDeskWidth(w, persist = true) {
  const v = clampDeskW(w);
  document.documentElement.style.setProperty("--desk-w", `${v}px`);
  if (persist) writeStore(DESK_KEY, { w: v });
  return v;
}
function redrawAllCharts() { for (const p of panes) { try { p.chart.relayout(); } catch (_) {} } }
function installDeskSplitter() {
  const aside = document.querySelector(".order-desk");
  if (!aside || el("desk-split")) return;
  const sp = document.createElement("div");
  sp.id = "desk-split"; sp.className = "desk-split"; sp.title = "左右拖动调节下单面板宽度，双击恢复默认";
  aside.before(sp);
  const saved = Number(readStore(DESK_KEY).w);
  if (saved > 0) setDeskWidth(saved, false);
  sp.addEventListener("mousedown", beginDeskDrag);
  sp.addEventListener("dblclick", () => { document.documentElement.style.setProperty("--desk-w", `${DESK_DEFAULT_W}px`); writeStore(DESK_KEY, { w: DESK_DEFAULT_W }); requestAnimationFrame(redrawAllCharts); });
  window.addEventListener("resize", () => { const w = Number(readStore(DESK_KEY).w); if (w > 0) setDeskWidth(w, false); });
}
window.addEventListener("mousemove", (e) => {
  if (!layoutDrag) return;
  if (layoutDrag.kind === "sub") { applySubDrag(e.clientY); return; }
  const x = e.clientX;
  if (layoutDrag.raf) { layoutDrag.x = x; return; }
  layoutDrag.x = x;
  layoutDrag.raf = requestAnimationFrame(() => {
    if (!layoutDrag || layoutDrag.kind !== "desk") return;
    layoutDrag.raf = 0;
    const ws = document.querySelector(".workspace").getBoundingClientRect();
    setDeskWidth((ws.right - layoutDrag.x) / uiScale, false);
    redrawAllCharts(); // 实时按 devicePixelRatio 重算全部 Canvas 尺寸并重绘
  });
}, true);
window.addEventListener("mouseup", () => {
  if (!layoutDrag) return;
  const g = layoutDrag;
  layoutDrag = null;
  document.body.classList.remove("layout-dragging");
  document.body.style.cursor = "";
  if (g.kind === "sub") { g.el?.classList.remove("active"); saveSubLayout(); }
  else {
    if (g.raf) cancelAnimationFrame(g.raf);
    el("desk-split").classList.remove("active");
    const w = parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--desk-w")) || DESK_DEFAULT_W;
    if (g.x !== undefined) { const ws = document.querySelector(".workspace").getBoundingClientRect(); setDeskWidth((ws.right - g.x) / uiScale, true); } else setDeskWidth(w, true);
    redrawAllCharts();
  }
}, true);

// 全局手势: 拖拽平移 / 价格轴拉伸；小于 4px 视为单击 → 打开价格快捷菜单
window.addEventListener("mousemove", (e) => {
  if (!chartGesture || dragSession) return;
  const g = chartGesture;
  const pane = panes[g.paneIdx];
  if (!pane) return;
  if (!g.moved && Math.hypot(e.clientX - g.startX, e.clientY - g.startY) > 4) g.moved = true;
  if (!g.moved) return;
  const dx = e.clientX - g.lastX;
  const dy = e.clientY - g.lastY;
  g.lastX = e.clientX;
  g.lastY = e.clientY;
  if (g.mode === "axis") {
    pane.chart.scalePrice(Math.exp(dy * 0.006), undefined);
  } else {
    pane.chart.pan(dx, dy);
  }
});

window.addEventListener("mouseup", (e) => {
  if (!chartGesture) return;
  const g = chartGesture;
  chartGesture = null;
  if (!g.moved && g.mode === "axis") reviveDraft(); // 单击价格轴 → 重新显示预览单
  if (g.moved || g.mode !== "pan" || e.button !== 0) return;
  const pane = panes[g.paneIdx];
  const wrapEl = el(`pane-wrap-${g.paneIdx}`);
  if (!pane || !wrapEl) return;
  const rect = wrapEl.getBoundingClientRect();
  const code = latestState?.pane_codes?.[g.paneIdx] || "";
  const rawP = pane.chart.coordinateToPrice(e.clientY - rect.top);
  if (code && rawP !== null && rawP > 0) {
    openPriceContextMenu(g.paneIdx, code, roundOptionPrice(code, rawP), e.clientX, e.clientY);
  }
});

// ================= 0. 地区费率引擎 (与 fee_engine.py 逐项一致) =================
const FEE_REGIONS = ["US_RESIDENT", "US_NON_RESIDENT", "CA", "HK"];
const FEE_COMMON = { orf: 0.0122, occ: 0.025, cat: 0.0003, sec_rate: 0.0000206, sec_min: 0.01, taf: 0 };
const FEE_CBOE = { cboe_on: 1, cboe_lt1: 0.36, cboe_ge1: 0.45, cboe_spxw_sur: 0.14, cboe_spx_sur: 0.21, round_item: 0 };
const FEE_DEFAULTS = {
  US_RESIDENT: { ...FEE_COMMON, ...FEE_CBOE, commission_per: 0, commission_per_lo: 0, lo_threshold: 0.1, commission_min: 0, platform_per: 0, settlement_per: 0, index_contract_per: 0.5, stock_contract_per: 0 },
  US_NON_RESIDENT: { ...FEE_COMMON, ...FEE_CBOE, commission_per: 0.65, commission_per_lo: 0.65, lo_threshold: 0.1, commission_min: 1.99, platform_per: 0.3, settlement_per: 0, index_contract_per: 0.65, stock_contract_per: 0.65 },
  CA: { ...FEE_COMMON, ...FEE_CBOE, commission_per: 0.65, commission_per_lo: 0.65, lo_threshold: 0.1, commission_min: 1, platform_per: 0, settlement_per: 0, index_contract_per: 0.5, stock_contract_per: 0 },
  HK: { ...FEE_COMMON, ...FEE_CBOE, commission_per: 0.65, commission_per_lo: 0.15, lo_threshold: 0.1, commission_min: 1.99, platform_per: 0.3, settlement_per: 0.18, index_contract_per: 0, stock_contract_per: 0 },
};
const FEE_LABELS = {
  commission_per: "佣金 / 张 ($)", commission_per_lo: "低价佣金 / 张 ($)", lo_threshold: "低价阈值 (权利金 ≤)", commission_min: "每单最低佣金 ($)",
  platform_per: "平台费 / 张 ($)", settlement_per: "期权交收费 / 张 ($)", index_contract_per: "指数期权合约费 / 张 ($)", stock_contract_per: "股票/ETF 合约费 / 张 ($)",
  cboe_on: "CBOE 专有费 (SPX/SPXW) 1=开 0=关", cboe_lt1: "CBOE 基础费 权利金<$1 / 张 ($)", cboe_ge1: "CBOE 基础费 权利金≥$1 / 张 ($)",
  cboe_spxw_sur: "SPXW 电子成交附加费 / 张 ($)", cboe_spx_sur: "SPX 电子成交附加费 / 张 ($)",
  round_item: "规费取整方式", orf: "ORF / 张 ($)", occ: "OCC / 张 ($)", cat: "CAT / 张 ($)", sec_rate: "SEC 费率 (卖)", sec_min: "SEC 最低 ($)", taf: "TAF / 张 (卖, $)",
};
const FEE_REGION_NAMES = { US_RESIDENT: "US_RESIDENT — 美国居民 (Moomoo US · 默认)", US_NON_RESIDENT: "US_NON_RESIDENT — 非美国居民 (Moomoo US)", CA: "CA — 加拿大 (Moomoo CA)", HK: "HK — 香港 (Futu / Moomoo HK)" };
const feeRegionNorm = (r) => { const u = String(r || "").toUpperCase(); const m = u === "US" ? "US_RESIDENT" : u; return FEE_REGIONS.includes(m) ? m : "US_RESIDENT"; };
const FEE_KEY = "desk_fee_v1";
const feeParamsClean = (region, raw) => {
  const out = { ...FEE_DEFAULTS[region] };
  for (const k of Object.keys(out)) { const v = Number(raw?.[k]); if (raw && raw[k] !== "" && raw[k] !== null && Number.isFinite(v) && v >= 0 && v <= 10000) out[k] = v; }
  return out;
};
let feeCfg = (() => {
  const raw = readStore(FEE_KEY);
  const region = feeRegionNorm(raw.region);
  const ov = { ...(raw.params || {}) };
  if (ov.US && !ov.US_RESIDENT) ov.US_RESIDENT = ov.US;
  return { region, params: Object.fromEntries(FEE_REGIONS.map((r) => [r, feeParamsClean(r, ov[r])])) };
})();
const feeP = (region = feeCfg.region) => feeCfg.params[region] || FEE_DEFAULTS[region];
const feeR2 = (x) => Math.floor(x * 100 + 0.5 + 1e-9) / 100;
const FEE_INDEX_ROOTS = new Set(["SPX", "SPXW", "NDX", "NDXP", "VIX", "VIXW", "RUT", "RUTW", "XSP", "XSPW", "DJX", "OEX", "XEO"]);
function feeOptClass(code) {
  const c = String(code || "").trim().toUpperCase().replace("US..", "US.");
  const m = c.match(/^(?:[A-Z]{2}\.)?\.?\.?([A-Z]+)\d{6}[CP]\d+$/);
  const root = m ? m[1] : c.replace("US.", "").replace(/^\./, "");
  if (root === "SPXW" || (!m && c.includes("SPXW"))) return "SPXW";
  if (root === "SPX") return "SPX";
  return FEE_INDEX_ROOTS.has(root) ? "INDEX" : "OTHER";
}
function isIndexOption(code) {
  const c = String(code || "").trim().toUpperCase().replace("US..", "US.");
  const m = c.match(/^(?:[A-Z]{2}\.)?\.?\.?([A-Z]+)\d{6}[CP]\d+$/);
  return m ? FEE_INDEX_ROOTS.has(m[1]) : FEE_INDEX_ROOTS.has(c.replace("US.", "").replace(/^\./, ""));
}
// 单笔委托 (单边买或卖) 费用；各子项保留精度，汇总后四舍五入到 $0.01
function calcOrderFee(side, qty, price, code = "", region = feeCfg.region, params = null) {
  const p = params || feeP(region), q = Math.max(0, Number(qty) || 0), px = Math.max(0, Number(price) || 0);
  const out = { total: 0, commission: 0, platform: 0, contract: 0, settlement: 0, exchange: 0, regulatory: 0 };
  if (q <= 0) return out;
  const sell = String(side).toUpperCase() === "SELL";
  const per = px > p.lo_threshold ? p.commission_per : p.commission_per_lo;
  const commission = per > 0 || p.commission_min > 0 ? Math.max(p.commission_min, per * q) : 0;
  const platform = p.platform_per * q;
  const cls = feeOptClass(code), idx = cls !== "OTHER";
  let contract = (idx ? p.index_contract_per : p.stock_contract_per) * q;
  let settlement = p.settlement_per * q;
  let exchange = (cls === "SPXW" || cls === "SPX") && p.cboe_on > 0 ? ((px < 1 ? p.cboe_lt1 : p.cboe_ge1) + (cls === "SPXW" ? p.cboe_spxw_sur : p.cboe_spx_sur)) * q : 0;
  let orf = p.orf * q, occ = p.occ * q, cat = p.cat * q, taf = sell ? p.taf * q : 0, pf = platform, cm = commission;
  const sec = sell ? Math.max(p.sec_min, feeR2(p.sec_rate * px * 100 * q)) : 0;
  if (p.round_item > 0) { [cm, pf, contract, settlement, exchange, orf, occ, cat, taf] = [cm, pf, contract, settlement, exchange, orf, occ, cat, taf].map(feeR2); }
  const regulatory = orf + occ + cat + sec + taf;
  const total = cm + pf + contract + settlement + exchange + regulatory;
  return { total: feeR2(total), commission: feeR2(cm), platform: feeR2(pf), contract: feeR2(contract), settlement: feeR2(settlement), exchange: feeR2(exchange), regulatory: feeR2(regulatory) };
}
// 某一腿 (TP1 / TP2 / SL) 的往返分摊: 买单费按张数占比 + 该腿卖单费 (TP1 / TP2 分两笔卖出时各自计最低佣金)
function legFee(code, totalQty, entry, legQty, exitPrice) {
  const buy = calcOrderFee("BUY", totalQty, entry, code).total;
  const share = totalQty > 0 ? buy * (legQty / totalQty) : 0;
  const sell = calcOrderFee("SELL", legQty, exitPrice, code).total;
  const gross = (exitPrice - entry) * 100 * legQty, fee = share + sell, net = gross - fee, base = entry * 100 * legQty + share;
  return { gross, buyShare: share, sellFee: sell, fee, net, netPct: base > 0 ? (net / base) * 100 : 0 };
}
// 含费保本价: 最小合规 tick 价位使净收益 >= 0
function feeBreakeven(code, qty, avg, start = 0) {
  if (!(avg > 0) || !(qty > 0)) return 0;
  let px = start > 0 ? start : avg;
  for (let i = 0; i < 2000; i++) {
    if (legFee(code, qty, avg, qty, px).net >= -1e-9) return Math.round(px * 100) / 100;
    px = Math.round((px + getTickSize(code, px)) * 100) / 100;
  }
  return px;
}
const usdS = (v) => `${v < 0 ? "-" : "+"}$${Math.abs(v).toFixed(2)}`;
let feeSig = JSON.stringify(feeCfg);
function syncFeeCfg(f) {
  if (!f) return false;
  f = { ...f, region: feeRegionNorm(f.region) };
  feeCfg = { region: f.region, params: Object.fromEntries(FEE_REGIONS.map((r) => [r, feeParamsClean(r, f.params?.[r])])) };
  writeStore(FEE_KEY, feeCfg);
  const sig = JSON.stringify(feeCfg);
  const changed = sig !== feeSig;
  feeSig = sig;
  return changed;
}

// ================= 实盘防拉爆护栏 / 纪律锁 (设置、以损定仓、看门狗、冷静期) =================
const GUARD_KEY = "desk_num_v1";
const GUARD_FALLBACK = { risk_per_trade_on: false, max_risk_usd: 150, risk_block: false, no_widen: true, mute: false, watchdog_on: true, cooldown_loss_sec: 60, cooldown_win_sec: 15 };
const GS = () => latestState.guard?.settings || GUARD_FALLBACK;
const GUARD_FIELDS = [
  ["sec", "开仓前 3 道护栏"],
  ["risk_per_trade_on", "bool", "启用以损定仓 (单笔最大风险)"], ["max_risk_usd", "num", "单笔最大风险 ($)"], ["risk_block", "bool", "超风险下单时强制拦截"],
  ["spread_on", "bool", "宽点差追高熔断 (拦截市价 / Ask 追买)"], ["spread_etf_pct", "num", "ETF 点差阈值 (%)"], ["spread_idx_pct", "num", "SPX 等指数点差阈值 (%)"], ["spread_lotto_pct", "num", "尾盘 Lotto 点差阈值 (%)"],
  ["fat_on", "bool", "单笔名义金额上限 (胖手指)"], ["max_notional_usd", "num", "单笔最大投入金额 ($，0=不限)"], ["max_notional_pct", "num", "单笔最大投入占净值 (%，0=不限)"],
  ["sec", "止损执行 / Runner"],
  ["ladder_on", "bool", "护栏超价限价 3 段追单 (取代裸市价)"], ["max_slip_pct", "num", "滑点护栏 max_slip (%)"], ["hop2_ms", "num", "第 2 跳延迟 (ms)"], ["hop3_ms", "num", "第 3 跳延迟 (ms)"],
  ["confirm_n", "num", "跌破确认次数"], ["confirm_ms", "num", "或持续确认 (ms)"], ["glitch_spread_pct", "num", "流动性真空点差 (%)"], ["bypass_pct", "num", "极端穿仓直通 (%)"],
  ["breath_pct", "num", "保本呼吸缓冲 (%)"], ["breath_min", "num", "呼吸缓冲最小金额 ETF ($)"], ["breath_min_idx", "num", "呼吸缓冲最小金额 SPX ($)"],
  ["trail_act_min_pct", "num", "追踪激活最小涨幅 (%)"], ["trail_act_extra_pct", "num", "追踪激活 = TP1 涨幅 + (%)"], ["trail_step_ticks", "num", "追踪阶梯上移 (ticks)"],
  ["native_stop", "bool", "无 TP 挂单时优先使用券商原生止损 (STOP_LIMIT)"],
  ["sec", "断联看门狗 / 强提醒"],
  ["watchdog_on", "bool", "持仓断行情 3 秒告警"], ["mute", "bool", "静音警示音"], ["webhook_url", "text", "断联强提醒 Webhook URL (Bark 等；留空不发任何外部请求)"],
  ["sec", "交易纪律锁"],
  ["no_widen", "bool", "禁止向下拉宽已生效持仓的止损 (防扛单)"], ["cooldown_loss_sec", "num", "亏损平仓后冷静期 (秒，0=关闭)"], ["cooldown_win_sec", "num", "盈利平仓后冷静期 (秒，0=关闭)"],
];
const guardGroupHtml = () => `<div class="set-group" id="guard-group"><div class="ema-section-title">防拉爆护栏 &amp; 纪律锁</div>${GUARD_FIELDS.map((f) => f[0] === "sec" ? `<div class="guard-sec">${f[1]}</div>`
  : f[1] === "bool" ? `<label class="study-row"><span>${f[2]}</span><input type="checkbox" id="gd-${f[0]}"></label>`
  : `<label class="study-row"><span>${f[2]}</span><input type="${f[1] === "num" ? "number" : "text"}" step="any" id="gd-${f[0]}" ${f[1] === "text" ? 'placeholder="https://..." class="wide-in"' : ""}></label>`).join("")}</div>`;
function renderGuardSettings() {
  if (!el("guard-group")) return;
  const g = GS();
  for (const f of GUARD_FIELDS) {
    if (f[0] === "sec") continue;
    const inp = el(`gd-${f[0]}`);
    if (!inp || document.activeElement === inp) continue;
    if (f[1] === "bool") inp.checked = Boolean(g[f[0]]); else inp.value = g[f[0]] ?? "";
  }
}
async function saveGuard(patch) {
  const res = await apiPost("/api/guard_settings", { settings: patch });
  if (res?.guard) { latestState.guard = res.guard; guardChanged(); }
  return res;
}
function bindGuardSettings() {
  for (const f of GUARD_FIELDS) {
    if (f[0] === "sec") continue;
    el(`gd-${f[0]}`).addEventListener("change", (e) => saveGuard({ [f[0]]: f[1] === "bool" ? e.target.checked : f[1] === "num" ? Number(e.target.value) : e.target.value.trim() }));
  }
  // 数字清晰度
  el("num-clarity").value = numClarity;
  el("num-clarity").addEventListener("change", (e) => setNumClarity(e.target.value));
}
// 数字清晰度: 标准 / 加大紧凑。只缩放 DOM 文本，Canvas 与命中区坐标不受影响
let numClarity = (readStore(GUARD_KEY).mode === "large") ? "large" : "std";
function setNumClarity(mode) {
  numClarity = mode === "large" ? "large" : "std";
  document.documentElement.dataset.num = numClarity;
  writeStore(GUARD_KEY, { mode: numClarity });
}
document.documentElement.dataset.num = numClarity;

let guardSig = "";
function guardChanged() {
  const sig = JSON.stringify(GS());
  if (sig !== guardSig) { guardSig = sig; try { renderGuardSettings(); refreshTicketCalculations(); renderAllOverlays(); } catch (_) { /* 初始化阶段 */ } }
  renderCooldown();
  renderWatchdog();
}
// 离场冷静期倒计时 (本地计时，服务端每次推送校准)
let cooldownEnd = 0;
function renderCooldown() {
  const gd = latestState.guard;
  if (gd) cooldownEnd = gd.cooldown_left > 0 ? Date.now() + gd.cooldown_left * 1000 : 0;
  paintCooldown();
}
function paintCooldown() {
  let chip = el("cooldown-chip");
  if (!chip) {
    const btn = el("main-submit-btn");
    if (!btn) return;
    chip = document.createElement("div");
    chip.id = "cooldown-chip"; chip.className = "cooldown-chip hidden";
    chip.innerHTML = '<span id="cooldown-txt"></span><button type="button" id="cooldown-skip" title="紧急跳过冷静期 (需确认)">跳过</button>';
    btn.insertAdjacentElement("beforebegin", chip);
    chip.querySelector("button").addEventListener("click", async () => {
      if (window.confirm("确认跳过离场冷静期？冷静期用于防止刚平仓后情绪化追单。")) { await apiPost("/api/cooldown_skip"); cooldownEnd = 0; paintCooldown(); }
    });
  }
  const left = Math.max(0, Math.ceil((cooldownEnd - Date.now()) / 1000));
  chip.classList.toggle("hidden", left <= 0);
  if (left > 0) el("cooldown-txt").textContent = `⏳ 冷静期 ${left}s`;
}
setInterval(paintCooldown, 500);
// 断行情看门狗: 顶部闪烁红色告警 + Web Audio 警示音
let wdBeepTimer = 0;
function renderWatchdog() {
  const wd = latestState.guard?.watchdog;
  let bar = el("wd-banner");
  if (!bar) {
    bar = document.createElement("div");
    bar.id = "wd-banner"; bar.className = "wd-banner hidden";
    document.body.prepend(bar);
  }
  const on = Boolean(wd?.alert);
  bar.classList.toggle("hidden", !on);
  if (on) bar.textContent = wd.msg || "⚠ 行情/服务连接中断已超 3 秒，当前持仓的本地止损暂停工作，请立即检查或打开手机 App 接管！";
  if (on && !wdBeepTimer && !GS().mute) { wdBeep(); wdBeepTimer = setInterval(() => { if (GS().mute || !latestState.guard?.watchdog?.alert) { clearInterval(wdBeepTimer); wdBeepTimer = 0; } else wdBeep(); }, 2000); }
  if (!on && wdBeepTimer) { clearInterval(wdBeepTimer); wdBeepTimer = 0; }
}
function wdBeep() {
  try {
    const ac = (wdBeep.ac = wdBeep.ac || new (window.AudioContext || window.webkitAudioContext)());
    const o = ac.createOscillator(), g = ac.createGain();
    o.type = "square"; o.frequency.value = 880; g.gain.value = 0.08;
    o.connect(g); g.connect(ac.destination); o.start(); o.stop(ac.currentTime + 0.25);
  } catch (_) { /* 浏览器未允许音频 */ }
}
// 以损定仓: 根据 Entry 与 SL 算安全最大张数
function riskSizing(entry, sl, qty) {
  const g = GS();
  if (!g.risk_per_trade_on || !(entry > sl) || !(sl > 0)) return null;
  const perCt = (entry - sl) * 100, maxQty = Math.floor(g.max_risk_usd / perCt);
  return { maxQty, risk: perCt * qty, over: qty > maxQty, perCt };
}

// ================= 1b. 默认选约筛选 / DTE 止盈止损预设 / TP1·TP2 拆仓 =================
const clampNum = (v, lo, hi, fallback) => {
  const n = Number(v);
  return v !== "" && v !== null && Number.isFinite(n) ? Math.max(lo, Math.min(hi, n)) : fallback;
};

const PICK_KEY = "desk_pick_v1";
const PICK_SYMS = ["SPX", "SPY", "QQQ", "IWM"];
const PICK_PRICE_DEFAULTS = { SPY: [0.8, 1.2], QQQ: [0.8, 1.5], IWM: [0.5, 1.2], SPX: [6, 14] };
const PICK_DEFAULTS = { mode: "PRICE", start: "SPY", price: PICK_PRICE_DEFAULTS, deltaLo: 0.25, deltaHi: 0.45 };
const symOf = (s) => { const x = String(s || "").replace(/^US\./i, "").toUpperCase(); return x === "SPXW" ? "SPX" : x; };
function cleanPick(raw) {
  raw = raw || {};
  const d = PICK_DEFAULTS;
  const old = raw.price || {};
  const price = {};
  for (const k of PICK_SYMS) {
    // 兼容旧版单一 priceLo/priceHi: 迁移为 SPY 的区间
    const src = Array.isArray(old[k]) ? old[k] : k === "SPY" && raw.priceLo != null ? [raw.priceLo, raw.priceHi] : [];
    let lo = clampNum(src[0], 0.01, 100000, d.price[k][0]), hi = clampNum(src[1], 0.01, 100000, d.price[k][1]);
    if (lo > hi) [lo, hi] = [hi, lo];
    price[k] = [lo, hi];
  }
  const c = {
    mode: raw.mode === "DELTA" ? "DELTA" : "PRICE",
    start: PICK_SYMS.includes(raw.start) ? raw.start : "SPY", price,
    deltaLo: clampNum(raw.deltaLo, 0.01, 1, d.deltaLo), deltaHi: clampNum(raw.deltaHi, 0.01, 1, d.deltaHi),
  };
  if (c.deltaLo > c.deltaHi) [c.deltaLo, c.deltaHi] = [c.deltaHi, c.deltaLo];
  return c;
}
let pickCfg = cleanPick(readStore(PICK_KEY));
const pickRange = (sym = pickCfg.start) => (pickCfg.mode === "DELTA" ? [pickCfg.deltaLo, pickCfg.deltaHi] : pickCfg.price[symOf(sym)] || pickCfg.price.SPY);
const pickText = (sym = pickCfg.start) => {
  const [lo, hi] = pickRange(sym).map((v) => v.toFixed(2));
  return pickCfg.mode === "DELTA" ? `|Delta| ${lo}~${hi}` : `$${lo}~$${hi}`;
};
// 合约是否落在筛选区间: 价格取 Mid，无盘口时用最新价 / 昨收 (后端给出的 ref)；Delta 取绝对值
function pickHit(x, sym) {
  const v = pickCfg.mode === "DELTA" ? Math.abs(Number(x.delta || 0)) : Number(x.ref || 0);
  const [lo, hi] = pickRange(sym);
  return Boolean(x.code) && v > 0 && v >= lo - 1e-9 && v <= hi + 1e-9;
}

// 载入默认 Call / Put (默认 SPY)。force=false 时由后端判断: 用户手动选过合约则不更换
let pairTarget = null; // 最近一次选择 / 启动默认的快捷标的
let pairReq = Date.now() * 1000, pairLoading = ""; // 递增 requestId: 只应用最后一次点击的结果
const pairPayload = (sym, force) => {
  const [lo, hi] = pickRange(sym);
  const [fl, fh] = PICK_PRICE_DEFAULTS[sym] || PICK_PRICE_DEFAULTS.SPY;
  return { mode: pickCfg.mode, lo, hi, force, underlying: sym, fb_mid: (fl + fh) / 2, req_id: ++pairReq };
};
function pairActiveSym() {
  const codes = (latestState.pane_codes || []).slice(0, 2).filter(Boolean);
  if (!codes.length) return "";
  const u = codes.map((c) => symOf(underlyingOf(c)));
  return PICK_SYMS.includes(u[0]) && u.every((x) => x === u[0]) ? u[0] : "";
}
const pairCurSym = () => pairActiveSym() || pairTarget || pickCfg.start;
async function loadDefaultPair(force, sym = pairCurSym()) {
  if (force) return switchPair(sym);
  try {
    const res = await (await fetch("/api/default_pair", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(pairPayload(sym, false)),
    })).json();
    if (res.ok && res.changed) showLog(res.message);
    return res;
  } catch (_) { return { ok: false }; }
}
async function switchPair(sym, tag = sym) {
  sym = symOf(sym);
  pairTarget = sym;
  const payload = pairPayload(sym, true);
  const id = pairReq;
  pairLoading = tag;
  renderViewTabsStrip();
  showLog(`正在载入 ${sym} Call / Put (${pickText(sym)})...`);
  let res;
  try {
    res = await (await fetch("/api/default_pair", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) })).json();
  } catch (err) { res = { ok: false, error: String(err) }; }
  if (id !== pairReq) return { ok: true, stale: true }; // 已有更新的点击，丢弃过期结果
  pairLoading = "";
  if (!res.ok) showLog(res.error || "载入失败", true);
  else if (!res.stale) {
    const wasVc = latestState.view_count || 1;
    latestState.view_count = Math.max(2, wasVc);
    viewPending = 0;
    if (wasVc < 2) saveViewMode(2); // 仅当原为 1 View 时，用户主动点快捷双图按钮才切到 2 Views 并保存 (3/4 Views 保持不变)
    if (res.codes) { latestState.pane_codes = [...latestState.pane_codes]; res.codes.forEach((c, i) => { if (c) latestState.pane_codes[i] = c; }); }
    const ws = el("watchlist-select");
    if (ws) { ws.value = `US.${sym}`; el("custom-symbol-input").value = ""; }
    showLog(res.message + (res.busy_prev?.length ? ` · 已切换展示为 ${sym} Call/Put，原持仓与保护单继续在后台运行` : ""));
    applyState(latestState);
    if (!el("chain-modal").classList.contains("hidden")) loadTChainData(`US.${sym}`);
  }
  renderViewTabsStrip();
  return res;
}
function pairChipText() {
  if (lottoOn()) return lottoChipText();
  const [lo, hi] = pickRange(pairCurSym());
  return pickCfg.mode === "DELTA" ? `|Δ| ${lo.toFixed(2)}–${hi.toFixed(2)}` : `价格 $${lo.toFixed(2)}–$${hi.toFixed(2)}`;
}
function pairSwitchHtml() {
  const act = pairActiveSym(), spin = '<i class="pair-spin"></i>';
  const seg = PICK_SYMS.map((k) => `<button type="button" class="pair-seg${act === k ? " active" : ""}${pairLoading === k ? " loading" : ""}" data-pair-sym="${k}" title="2 Views: ${k} Call(W1) / Put(W2)">${pairLoading === k ? spin : ""}${k}</button>`).join("");
  return `<div class="pair-switch" id="pair-switch"><div class="pair-segs">${seg}</div>`
    + `<button type="button" class="pair-chip${lottoOn() ? " lotto" : ""}" id="pair-chip" title="点击修改当前标的的选约区间">${pairChipText()}</button>`
    + `<button type="button" class="pair-refresh${pairLoading === "↺" ? " loading" : ""}" id="pair-refresh-btn" title="按当前价格/Delta范围重新加载该标的最新的 Call/Put">${pairLoading === "↺" ? spin : "↺"}</button></div>`;
}
function bindPairSwitch(root) {
  root.querySelectorAll("[data-pair-sym]").forEach((b) => b.addEventListener("click", () => switchPair(b.dataset.pairSym)));
  el("pair-refresh-btn").addEventListener("click", () => switchPair(pairCurSym(), "↺"));
  el("pair-chip").addEventListener("click", (e) => { e.stopPropagation(); togglePairPop(); });
}

// 条件胶囊浮层: 挂载到 body，Esc / 点外部关闭
function closePairPop() { el("pair-pop")?.remove(); }
function togglePairPop() {
  if (el("pair-pop")) return closePairPop();
  const sym = pairCurSym(), chip = el("pair-chip"), r = chip.getBoundingClientRect();
  const pop = document.createElement("div");
  pop.id = "pair-pop"; pop.className = "pair-pop";
  if (lottoOn()) { pop.classList.add("lotto-pop"); document.body.appendChild(pop); fillLottoPop(pop, sym); pop.style.left = `${Math.max(8, Math.min(r.left, window.innerWidth - pop.offsetWidth - 8))}px`; pop.style.top = `${r.bottom + 6}px`; return; }
  pop.innerHTML = `<div class="pair-pop-title">${sym} 选约条件</div>
    <label class="pair-pop-row"><span>方式</span><select id="pp-mode"><option value="PRICE">按价格</option><option value="DELTA">按 |Delta|</option></select></label>
    <div class="pair-pop-row"><span id="pp-unit"></span><div class="range-row"><input type="number" id="pp-lo" step="0.05" min="0.01" aria-label="下限"><span>~</span><input type="number" id="pp-hi" step="0.05" min="0.01" aria-label="上限"></div></div>
    <button type="button" class="btn btn-primary" id="pp-apply">应用并刷新双图</button>`;
  document.body.appendChild(pop);
  const fill = () => { const [lo, hi] = pickRange(sym); el("pp-lo").value = lo.toFixed(2); el("pp-hi").value = hi.toFixed(2); el("pp-unit").textContent = el("pp-mode").value === "DELTA" ? "|Δ|" : "$"; };
  el("pp-mode").value = pickCfg.mode;
  fill();
  el("pp-mode").addEventListener("change", () => {
    const [lo, hi] = el("pp-mode").value === "DELTA" ? [pickCfg.deltaLo, pickCfg.deltaHi] : pickCfg.price[sym] || pickCfg.price.SPY;
    el("pp-lo").value = lo.toFixed(2); el("pp-hi").value = hi.toFixed(2); el("pp-unit").textContent = el("pp-mode").value === "DELTA" ? "|Δ|" : "$";
  });
  const left = Math.max(8, Math.min(r.left, window.innerWidth - pop.offsetWidth - 8));
  pop.style.left = `${left}px`; pop.style.top = `${r.bottom + 6}px`;
  el("pp-apply").addEventListener("click", () => {
    applyPickRange(sym, el("pp-mode").value, el("pp-lo").value, el("pp-hi").value);
    closePairPop();
    switchPair(sym);
  });
}
function fillLottoPop(pop, sym) {
  const s = lottoSettings(), f = (k) => Number(s[k]).toFixed(2);
  const row = (k, name) => `<div class="pair-pop-row${k === sym.toLowerCase() || (k === "spx" && sym === "SPX") ? " cur" : ""}"><span>${name}</span><div class="range-row"><input type="number" step="0.01" data-lp="${k}_lo" value="${f(k + "_lo")}" aria-label="${name} 下限"><span>~</span><input type="number" step="0.01" data-lp="${k}_hi" value="${f(k + "_hi")}" aria-label="${name} 上限"></div></div>`;
  pop.innerHTML = `<div class="pair-pop-title">⚡ 尾盘 Lotto 选约规则</div>
    <div class="lp-sec"><b>SPXW 尾盘规则</b><em>0DTE (当日现金交割)</em></div>${row("spx", "价格 Min ~ Max (&lt; Max)")}
    <div class="lp-sec"><b>SPY / QQQ / IWM 尾盘规则</b><em>1DTE (次日防强平)</em></div>${row("spy", "SPY")}${row("qqq", "QQQ")}${row("iwm", "IWM")}
    <div class="pair-pop-row"><span>|Delta| 区间</span><div class="range-row"><input type="number" step="0.01" data-lp="delta_lo" value="${f("delta_lo")}"><span>~</span><input type="number" step="0.01" data-lp="delta_hi" value="${f("delta_hi")}"></div></div>
    <button type="button" class="btn btn-primary" id="lp-apply">应用并刷新双图</button>`;
  pop.querySelector("#lp-apply").addEventListener("click", async () => {
    const patch = {};
    pop.querySelectorAll("[data-lp]").forEach((i) => { patch[i.dataset.lp] = Number(i.value); });
    const res = await apiPost("/api/lotto_mode", { settings: patch });
    if (res.ok && res.lotto) { latestState.lotto = res.lotto; applyRiskUi(); }
    closePairPop();
    switchPair(sym);
  });
}
function applyPickRange(sym, mode, lo, hi) {
  const patch = mode === "DELTA" ? { deltaLo: lo, deltaHi: hi } : { price: { ...pickCfg.price, [sym]: [lo, hi] } };
  pickCfg = cleanPick({ ...pickCfg, mode, ...patch });
  writeStore(PICK_KEY, pickCfg);
  renderExitSettings();
  renderViewTabsStrip();
  if (!el("chain-modal").classList.contains("hidden")) renderTChainModal();
}
document.addEventListener("mousedown", (e) => { if (el("pair-pop") && !e.target.closest("#pair-pop, #pair-chip, #ts-pop")) closePairPop(); }, true);
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && el("pair-pop") && !document.getElementById("ts-pop")?.offsetParent) closePairPop(); });
let defaultPairAsked = false;

const DTE_KEY = "desk_dte_presets_v1";
const DTE_DEFAULTS = {
  auto: true,
  d0: { sl: 20, tp1: 60, ratio: 80, tp2: 100 },
  d1: { sl: 10, tp1: 30, ratio: 80, tp2: 50 },
  d3: { sl: 15, tp1: 35, ratio: 80, tp2: 70 },
};
const DTE_NAMES = { d0: "0DTE 预设", d1: "1DTE 预设", d3: "3DTE 预设" };
function cleanDte(raw) {
  const out = { auto: raw.auto !== false };
  for (const k of Object.keys(DTE_NAMES)) {
    const d = DTE_DEFAULTS[k], x = raw[k] || {};
    out[k] = { sl: clampNum(x.sl, 1, 99, d.sl), tp1: clampNum(x.tp1, 1, 2000, d.tp1), ratio: Math.round(clampNum(x.ratio, 1, 100, d.ratio)), tp2: clampNum(x.tp2, 1, 5000, d.tp2) };
  }
  return out;
}
let dteCfg = cleanDte(readStore(DTE_KEY));

// 纽交所全天休市日 (按规则推算): 用于按交易日计算 DTE
const nyseHolidays = {};
function holidaysOf(year) {
  if (nyseHolidays[year]) return nyseHolidays[year];
  const day = (m, d) => new Date(Date.UTC(year, m - 1, d));
  const nth = (m, wd, n) => { const d = day(m, 1); d.setUTCDate(1 + ((wd - d.getUTCDay() + 7) % 7) + (n - 1) * 7); return d; };
  const lastMon = day(5, 31); lastMon.setUTCDate(31 - ((lastMon.getUTCDay() + 6) % 7));
  const a = year % 19, b = Math.floor(year / 100), c = year % 100, e = (19 * a + b - Math.floor(b / 4) - Math.floor((b - Math.floor((b + 8) / 25) + 1) / 3) + 15) % 30;
  const l = (32 + 2 * (b % 4) + 2 * Math.floor(c / 4) - e - (c % 4)) % 7, m = Math.floor((a + 11 * e + 22 * l) / 451);
  const easter = day(Math.floor((e + l - 7 * m + 114) / 31), ((e + l - 7 * m + 114) % 31) + 1); easter.setUTCDate(easter.getUTCDate() - 2); // 耶稣受难日
  const fixed = [[1, 1], [6, 19], [7, 4], [12, 25]].map(([mo, d]) => {
    const x = day(mo, d);
    if (x.getUTCDay() === 0) x.setUTCDate(d + 1);
    else if (x.getUTCDay() === 6 && mo !== 1) x.setUTCDate(d - 1); // 元旦逢周六不补休
    return x;
  });
  return (nyseHolidays[year] = new Set([nth(1, 1, 3), nth(2, 1, 3), easter, lastMon, nth(9, 1, 1), nth(11, 4, 4), ...fixed].map((x) => x.toISOString().slice(0, 10))));
}
const etDate = (now = new Date()) => new Intl.DateTimeFormat("en-CA", { timeZone: "America/New_York", year: "numeric", month: "2-digit", day: "2-digit" }).format(now);
// 到期日距美东今日的交易日数 (跳过周末与休市日)；非期权返回 null，已过期返回 -1
function tradingDte(code, today = etDate()) {
  const m = (code || "").match(/(\d{2})(\d{2})(\d{2})[CP]\d+$/);
  if (!m) return null;
  const expiry = `20${m[1]}-${m[2]}-${m[3]}`;
  if (expiry < today) return -1;
  let n = 0;
  for (const d = new Date(`${today}T00:00:00Z`); n < 999;) {
    d.setUTCDate(d.getUTCDate() + 1);
    const iso = d.toISOString().slice(0, 10);
    if (iso > expiry) break;
    if (d.getUTCDay() % 6 !== 0 && !holidaysOf(d.getUTCFullYear()).has(iso)) n++;
  }
  return n;
}
const dteBucket = (code) => { const n = tradingDte(code); return n === null || n < 0 ? "" : lottoOn() ? "lotto" : n === 0 ? "d0" : n === 1 ? "d1" : "d3"; };

// 与后端 split_tp_qty 一致: 不足 2 张、未启用 TP2 或 TP1 占满时全部归 TP1
function splitTpQty(total, ratio, tp2On) {
  const n = Math.max(0, Math.floor(Number(total) || 0));
  if (n < 2 || !tp2On || ratio >= 100) return [n, 0];
  const t1 = Math.max(1, Math.min(n - 1, Math.floor((n * ratio) / 100 + 0.5)));
  return [t1, n - t1];
}

// ---------- Exits 面板与预设 ----------
const EXIT_FIELDS = ["tp-mode-select", "tp2-mode-select", "sl-mode-select", "tp-val-input", "tp2-val-input", "sl-val-input", "tp1-ratio-input", "tp-enabled-chk", "tp2-enabled-chk", "sl-enabled-chk"];
let exitsPreset = { code: "", key: "", edited: false };
const exitMemo = {}; // 合约 → 手动调整过的 Exits，切回该合约时恢复

const readExits = () => EXIT_FIELDS.map((id) => (el(id).type === "checkbox" ? el(id).checked : el(id).value));
function writeExits(values) {
  EXIT_FIELDS.forEach((id, i) => { if (el(id).type === "checkbox") el(id).checked = values[i]; else el(id).value = values[i]; });
}
function markExitsEdited() {
  exitsPreset.edited = true;
  exitsPreset.off = false;
  renderDteBadge();
}

function applyDtePreset(code = focusedCode()) {
  const key = dteBucket(code);
  exitsPreset = { code, key, edited: false };
  delete exitMemo[code];
  if (key) {
    const p = key === "lotto" ? lottoPreset() : dteCfg[key];
    writeExits(["PCT", "PCT", "PCT", String(p.tp1), String(p.tp2), String(p.sl), String(p.ratio), true, p.ratio < 100, true]);
  }
  renderDteBadge();
}

// 切换合约时: 调整过的合约恢复其设置，否则套用对应预设；跨日导致 DTE 变化且未手动调整时重新套用
function syncDtePreset(code) {
  const prev = exitsPreset;
  if (prev.code === code) {
    if ((dteCfg.auto || prev.key === "lotto" || dteBucket(code) === "lotto") && !prev.edited && prev.key !== dteBucket(code)) applyDtePreset(code);
    return;
  }
  if (prev.code && prev.edited) exitMemo[prev.code] = { key: prev.key, values: readExits() };
  const memo = exitMemo[code];
  if (memo && memo.key === dteBucket(code)) {
    writeExits(memo.values);
    exitsPreset = { code, key: memo.key, edited: true };
    renderDteBadge();
  } else if (dteCfg.auto || dteBucket(code) === "lotto") applyDtePreset(code);
  else { exitsPreset = { code, key: dteBucket(code), edited: true, off: true }; renderDteBadge(); }
}

function renderDteBadge() {
  const { code, key, edited } = exitsPreset;
  const n = tradingDte(code);
  const badge = el("dte-badge");
  badge.textContent = !key ? (n === -1 ? "已到期" : "--") : `${presetName(key)}${!edited ? "" : exitsPreset.off ? " · 未套用" : " · 已调整"}`;
  badge.classList.toggle("edited", edited || !key);
  el("dte-text").textContent = n === null ? "按到期日套用止盈止损" : n < 0 ? "该合约已到期" : `距到期 ${n} 个交易日`;
}
// 图内预览线的来源标注
const draftTag = () => (exitsPreset.key && !exitsPreset.edited ? presetName(exitsPreset.key) : "预览");

// ================= 2. 图内快捷交易 (买卖按钮 / 一键下单 / 轻量确认 / 设置) =================
const ICONS = {
  gear: '<svg class="ico" viewBox="0 0 16 16" aria-hidden="true"><circle cx="8" cy="8" r="2"/><circle cx="8" cy="8" r="5.2"/><path d="M8 1.2v1.6M8 13.2v1.6M1.2 8h1.6M13.2 8h1.6"/></svg>',
  sun: '<svg class="ico" viewBox="0 0 16 16" aria-hidden="true"><circle cx="8" cy="8" r="2.8"/><path d="M8 1.2v1.6M8 13.2v1.6M1.2 8h1.6M13.2 8h1.6M3.2 3.2l1.1 1.1M11.7 11.7l1.1 1.1M3.2 12.8l1.1-1.1M11.7 4.3l1.1-1.1"/></svg>',
  moon: '<svg class="ico" viewBox="0 0 16 16" aria-hidden="true"><path d="M13.4 9.6A5.8 5.8 0 0 1 6.4 2.6a5.8 5.8 0 1 0 7 7z"/></svg>',
  bolt: '<svg class="ico" viewBox="0 0 16 16" aria-hidden="true"><path d="M9 1.8 3.8 9H7.6L7 14.2 12.2 7H8.4z"/></svg>',
  chart: '<svg class="ico" viewBox="0 0 16 16" aria-hidden="true"><path d="M2 12.5 6 8l2.5 2.5L14 4M10.5 4H14v3.5"/></svg>',
};

// ---------- 界面缩放 (80% ~ 160%，步进 10%): 只缩放 CSS 中列出的界面容器，画布与交易线保持真实像素 ----------
const UI_SCALE_KEY = "desk_ui_scale_v1";
const UI_SCALE_MIN = 0.8, UI_SCALE_MAX = 1.6, UI_SCALE_STEP = 0.1;
let uiScale = 1;
const normalizeScale = (v) => {
  const n = Math.round(Number(v) * 10) / 10;
  return n > 0 ? Math.max(UI_SCALE_MIN, Math.min(UI_SCALE_MAX, n)) : 1;
};
function applyUiScale(value) {
  uiScale = normalizeScale(value);
  const root = document.documentElement.style;
  root.setProperty("--ui-scale", String(uiScale));
  root.setProperty("--chart-ui-scale", String(Math.min(uiScale, 1.15)));
}
function setUiScale(value) {
  applyUiScale(value);
  try { localStorage.setItem(UI_SCALE_KEY, String(uiScale)); } catch (_) {}
  closeCtConfirm();
  closePriceContextMenu();
  hideDealPopup();
  renderUiScale(uiScale);
}
function renderUiScale(value) {
  const range = el("ui-scale-range");
  if (!range) return;
  range.value = String(Math.round(value * 100));
  range.style.setProperty("--fill", `${((value - UI_SCALE_MIN) / (UI_SCALE_MAX - UI_SCALE_MIN)) * 100}%`);
  el("ui-scale-value").textContent = `${Math.round(value * 100)}%`;
  el("ui-scale-down").disabled = value <= UI_SCALE_MIN;
  el("ui-scale-up").disabled = value >= UI_SCALE_MAX;
}

const CT_STORE_KEY = "desk_chart_trading_v1";
try { applyUiScale(localStorage.getItem(UI_SCALE_KEY) ?? 1); } catch (_) {}
const CT_DEFAULTS = { showButtons: true, oneClick: false, armedEnv: "", mode: "BOOK", showPlus: true, showExec: true };
const CT_MODE_TEXT = { BOOK: "盘口", MID: "Mid", MARKET: "市价" };

function loadCtCfg() {
  const cfg = { ...CT_DEFAULTS };
  try {
    const saved = JSON.parse(localStorage.getItem(CT_STORE_KEY) || "null") || {};
    for (const k of Object.keys(CT_DEFAULTS)) if (typeof saved[k] === typeof CT_DEFAULTS[k]) cfg[k] = saved[k];
  } catch (_) { /* 忽略损坏的本地配置 */ }
  if (!CT_MODE_TEXT[cfg.mode]) cfg.mode = CT_DEFAULTS.mode;
  return cfg;
}
let ctCfg = loadCtCfg();
let serverStateSeen = false; // 收到过后端状态后才判断账户环境是否变化
let sseDown = false;

const curTrdEnv = () => latestState.trd_env || "SIMULATE";
// 一键下单只对开启它时所在的账户环境有效
const oneClickOn = () => ctCfg.oneClick && ctCfg.armedEnv === curTrdEnv();
const ticketQty = () => Math.max(1, parseInt(el("qty-input").value, 10) || 1);
// 禁止卖空以后端状态为准；后端会独立核验，前端只负责提前禁用
const longOnly = () => latestState.long_only !== false;
// 扣除在途卖单后的可卖多头张数
function sellableQty(code) {
  const pos = longPosition(code);
  if (!pos) return 0;
  const pending = (latestState.orders || []).filter((o) => o.code === code && !o.local && o.trd_side.includes("SELL"))
    .reduce((sum, o) => sum + Number(o.qty || 0) - Number(o.dealt_qty || 0), 0);
  return Math.max(0, Math.floor(Math.min(pos.qty - pending, Number(pos.can_sell_qty ?? pos.qty))));
}
function sellBlocked(code) {
  if (!longOnly() || sellableQty(code) > 0) return "";
  return longPosition(code) ? "多头持仓已被挂单占用，无可卖数量 (请先撤单或使用平仓)" : "已开启禁止卖空保护：当前无多头持仓";
}
// 可卖数量全部被止盈限价单占用时，图内「卖平」可先撤止盈再卖；返回可撤出的张数 (判定规则与后端 _release_tp 一致)
function releasableTp(code) {
  const pos = longPosition(code);
  if (!pos || sellableQty(code) > 0) return 0;
  const ask = Number(latestState.quotes?.[code]?.ask || 0);
  const held = (latestState.orders || []).filter((o) => o.code === code && !o.local && o.trd_side.includes("SELL") && o.order_type === "NORMAL"
    && !(o.remark || "").includes("DESK_FLATTEN") && ((o.remark || "").includes("DESK_TP") || (ask > 0 && o.price > ask)))
    .reduce((sum, o) => sum + Number(o.qty || 0) - Number(o.dealt_qty || 0), 0);
  return Math.floor(Math.min(pos.qty, held));
}
// 实际委托张数: 禁止卖空时，卖出不超过可卖多头
const orderQty = (code, side) => (side === "SELL" && longOnly() ? Math.max(1, Math.min(ticketQty(), sellableQty(code))) : ticketQty());
const longPosition = (code) => (latestState.positions || []).find((p) => p.code === code && p.qty > 0 && p.side !== "SHORT");

function saveCtCfg() {
  try { localStorage.setItem(CT_STORE_KEY, JSON.stringify(ctCfg)); } catch (_) {}
  renderCtControls();
  renderAllPaneTrade();
  if (!ctCfg.showPlus) document.querySelectorAll(".axis-plus-pill").forEach((b) => b.classList.add("hidden"));
  renderAllOverlays();
}

function setOneClick(on) {
  const real = curTrdEnv() === "REAL";
  ctCfg.oneClick = Boolean(on);
  ctCfg.armedEnv = on ? curTrdEnv() : "";
  saveCtCfg();
  showLog(on ? `⚡ 一键下单已开启 (${real ? "实盘账户" : "模拟盘"})：点击图内按钮与价位菜单将直接发单` : "一键下单已关闭", on && real);
}

async function setLongOnly(on) {
  if (on || window.confirm("确认关闭禁止卖空保护？关闭后，空仓时卖出会开立空单，期权卖空的亏损可能无上限。")) {
    const res = await apiPost("/api/set_long_only", { enabled: on, expect_env: curTrdEnv() });
    if (res.ok) latestState.long_only = res.long_only;
  }
  applyState(latestState); // 失败或取消时开关恢复为后端状态
}

// 账户环境变化 → 自动关闭一键下单并作废待确认的下单
let lastTradeEnv = null;
function guardTradeEnv() {
  if (!serverStateSeen) return;
  const env = curTrdEnv();
  if (lastTradeEnv !== null && lastTradeEnv !== env) {
    closeCtConfirm();
    closePriceContextMenu();
  }
  lastTradeEnv = env;
  if (ctCfg.oneClick && ctCfg.armedEnv !== env) {
    ctCfg.oneClick = false;
    ctCfg.armedEnv = "";
    saveCtCfg();
    showLog("账户环境已切换，一键下单已自动关闭", true);
  }
  renderCtControls();
}

// 某合约当前能否在图内快捷下单；返回 { bid, ask, live(有实时报价), why(不可用原因) }
function quickQuote(code) {
  const q = latestState.quotes?.[code] || {};
  const bid = Number(q.bid || 0);
  const ask = Number(q.ask || 0);
  let why = "";
  if (!code) why = "未选择合约";
  else if (!latestState.connected || sseDown) why = "行情连接已断开";
  else if (latestState.market_closed?.includes(code)) why = "非交易时段";
  else if (!(bid > 0) && !(ask > 0)) why = "暂无盘口报价";
  return { bid, ask, live: !why, why };
}

// 按「图内快捷下单模式」得出委托价；0 表示该侧当前无法下单
function quickPrice(code, side, quote) {
  const { bid, ask } = quote;
  if (ctCfg.mode === "MID") return bid > 0 && ask > 0 ? roundOptionPrice(code, (bid + ask) / 2) : 0;
  return side === "SELL" ? bid : ask;
}

function chartOrderAction(paneIdx, code, side, price, isMarket, releaseTp = 0) {
  const pos = longPosition(code);
  const qty = releaseTp > 0 ? Math.min(ticketQty(), releaseTp) : orderQty(code, side);
  const verb = side === "BUY" ? (pos ? "买入加仓" : "买入开仓") : (pos ? "卖出平仓" : "卖出开空");
  return {
    paneIdx, code, side,
    url: "/api/chart_order",
    payload: {
      code, side, qty,
      price_mode: isMarket ? (side === "BUY" ? "ASK" : "BID") : "CUSTOM",
      custom_price: isMarket ? null : price,
      order_type: isMarket ? "MARKET" : "NORMAL",
      intent: side === "SELL" ? (pos ? "close" : "open") : "",
      ...(releaseTp > 0 ? { release_tp: true } : {}),
    },
    title: `${releaseTp > 0 ? "撤 TP 并" : ""}${verb} ${qty} 张 ${isMarket ? "市价" : `限价 @ ${price.toFixed(2)}`}`,
    note: releaseTp > 0 ? `先撤销占用持仓的止盈单再卖出；若未成交或有剩余持仓，需重新设置止盈${isMarket ? `。参考价 ${price.toFixed(2)}` : ""}`
      : side === "SELL" && !pos ? "⚠ 当前无多头持仓，此单为卖出开空" : isMarket ? `参考价 ${price.toFixed(2)}，以实际成交为准` : "",
    prefill: releaseTp > 0 ? null : { side, otype: isMarket ? "MARKET" : "NORMAL", price },
  };
}

function paneMsg(paneIdx, text, kind = "") {
  const box = el(`ct-msg-${paneIdx}`);
  if (!box) return;
  box.textContent = text;
  box.className = `ct-msg ${kind}`;
  clearTimeout(box._timer);
  box._timer = setTimeout(() => box.classList.add("hidden"), kind === "error" ? 6000 : 3000);
}

const chartInflight = new Set(); // 同一合约上一笔未返回前不重复提交
async function sendChartAction(action) {
  const { code, paneIdx } = action;
  if (chartInflight.has(code)) return paneMsg(paneIdx, "上一笔指令仍在提交中", "error");
  chartInflight.add(code);
  renderAllPaneTrade();
  paneMsg(paneIdx, `⏳ ${action.title}`);
  try {
    const res = await apiPost(action.url, action.payload);
    paneMsg(paneIdx, res.ok ? `✓ ${res.message || action.title}` : `✕ ${res.error || "下单失败"}`, res.ok ? "ok" : "error");
  } finally {
    // 略微延迟解锁，防止双击变成两笔委托
    setTimeout(() => { chartInflight.delete(code); renderAllPaneTrade(); }, 350);
  }
}

function runChartAction(action, anchorRect) {
  if (riskBlocked(action.side)) return paneMsg(action.paneIdx, "✕ 风控锁定，今日禁止新开仓", "error");
  action.payload.expect_env = curTrdEnv();
  if (oneClickOn()) sendChartAction(action);
  else showCtConfirm(action, anchorRect);
}

// ---------- 轻量确认浮层 ----------
let ctConfirmTimer = null;
function closeCtConfirm() {
  clearTimeout(ctConfirmTimer);
  el("ct-confirm")?.remove();
}

function placeFloating(box, left, top) {
  // 传入的是视口像素；浮层自身带界面缩放，写入 left/top 前需除回
  const { width, height } = box.getBoundingClientRect();
  box.style.left = `${Math.max(8, Math.min(window.innerWidth - width - 8, left)) / uiScale}px`;
  box.style.top = `${Math.max(8, Math.min(window.innerHeight - height - 8, top)) / uiScale}px`;
}

function showCtConfirm(action, anchorRect) {
  closeCtConfirm();
  const real = curTrdEnv() === "REAL";
  const box = document.createElement("div");
  box.id = "ct-confirm";
  box.className = `ct-confirm ${action.side === "BUY" ? "buy" : "sell"}`;
  box.innerHTML = `
    <div class="ctc-env ${real ? "real" : ""}">${real ? "实盘账户" : "模拟盘"}</div>
    <div class="ctc-title"></div><div class="ctc-code"></div><div class="ctc-note"></div>
    <div class="ctc-btns">
      <button type="button" class="ctc-ok">确认</button>
      ${action.prefill ? '<button type="button" class="ctc-fill" title="填入右侧下单面板，可再调整后提交">填入面板</button>' : ""}
      <button type="button" class="ctc-cancel">取消</button>
    </div>`;
  box.querySelector(".ctc-title").textContent = action.title;
  box.querySelector(".ctc-code").textContent = `W${action.paneIdx + 1} · ${formatShortOptionName(action.code)}`;
  box.querySelector(".ctc-note").textContent = action.note || "";
  box.querySelector(".ctc-ok").addEventListener("click", () => { closeCtConfirm(); sendChartAction(action); });
  box.querySelector(".ctc-cancel").addEventListener("click", closeCtConfirm);
  box.querySelector(".ctc-fill")?.addEventListener("click", () => {
    closeCtConfirm();
    prefillTicket(action.paneIdx, action.code, action.prefill);
  });
  document.body.appendChild(box);
  placeFloating(box, anchorRect.left, anchorRect.bottom + 6);
  box.querySelector(".ctc-ok").focus();
  ctConfirmTimer = setTimeout(closeCtConfirm, 15000); // 价格已固定，长时间未确认则作废
}

async function prefillTicket(paneIdx, code, { side, otype = "NORMAL", price }) {
  if (latestState.focused_pane !== paneIdx) {
    latestState.focused_pane = paneIdx;
    applyState(latestState);
    await apiPost("/api/set_layout", { focused_pane: paneIdx });
  }
  if (latestState.pane_codes?.[latestState.focused_pane] !== code) return;
  reviveDraft(code);
  if (side) setTicketSide(side);
  setTicketOrderType(otype);
  if (otype !== "MARKET") {
    ticketPriceAutoSync = false;
    el("ticket-price-input").value = price.toFixed(2);
    el("ticket-price-input").focus();
    el("ticket-price-input").select();
  }
  refreshTicketCalculations();
  showLog(`已将 ${formatShortOptionName(code)} ${otype === "MARKET" ? "市价" : price.toFixed(2)} 填入右侧下单面板`);
}

// ---------- 窗格左上角买卖按钮 ----------
function renderPaneTrade(i) {
  const box = el(`ct-box-${i}`);
  if (!box) return;
  box.classList.toggle("hidden", !ctCfg.showButtons);
  if (!ctCfg.showButtons) return;
  const code = latestState.pane_codes?.[i] || "";
  const quote = quickQuote(code);
  const locked = closing(code) ? "平仓锁定中 (10 秒)" : chartInflight.has(code) ? "指令提交中" : "";
  const pos = longPosition(code);
  const armed = oneClickOn();
  box.dataset.code = code;
  box.classList.toggle("armed", armed);
  box.classList.toggle("armed-real", armed && curTrdEnv() === "REAL");

  for (const side of ["SELL", "BUY"]) {
    const btn = box.querySelector(`[data-ct="${side}"]`);
    const shown = side === "SELL" ? quote.bid : quote.ask;
    const price = quote.live ? quickPrice(code, side, quote) : 0;
    const releaseTp = side === "SELL" ? releasableTp(code) : 0;
    const noSell = side === "SELL" && !releaseTp ? sellBlocked(code) : "";
    const why = (side === "BUY" && riskLocked() ? "风控锁定" : "") || noSell || quote.why || locked || (price > 0 ? "" : "该侧暂无报价");
    btn.disabled = Boolean(why);
    btn.querySelector("b").textContent = quote.live && shown > 0 ? shown.toFixed(2) : "...";
    btn.querySelector("em").textContent = side === "BUY" && riskLocked() ? "风控锁定" : noSell ? `卖平 (${pos ? "已挂单" : "无持仓"})`
      : releaseTp ? "卖平(含撤TP)" : `${side === "BUY" ? "买" : pos ? "卖平" : "卖开"} ${CT_MODE_TEXT[ctCfg.mode]}`;
    btn.title = why || `${chartOrderAction(i, code, side, price, ctCfg.mode === "MARKET", releaseTp).title}${armed ? " · 点击立即发单" : " · 点击后确认"}`;
  }

  const spEl = box.querySelector(".ct-spread");
  const { bid, ask } = quote;
  const spread = quote.live && bid > 0 && ask > 0 ? ask - bid : null;
  const wide = spread !== null && (spread > 0.1 + 1e-9 || spread / ((bid + ask) / 2) > 0.05);
  spEl.textContent = spread === null ? "..." : spread.toFixed(2);
  spEl.classList.toggle("wide", wide);
  spEl.title = spread === null ? "买卖价差" : `买卖价差 ${((spread / ((bid + ask) / 2)) * 100).toFixed(1)}%${wide ? " · 点差较宽，注意滑点" : ""}`;
  box.querySelector(".ct-qty b").textContent = String(ticketQty());
}

function renderAllPaneTrade() {
  for (let i = 0; i < (latestState.view_count || 1); i++) renderPaneTrade(i);
}

const maxTicketQty = () => Number(latestState.limits?.max_qty || 10);
function setTicketQty(n) {
  el("qty-input").value = Math.max(1, Math.min(maxTicketQty(), n));
  refreshTicketCalculations();
}

function bindPaneTrade(i) {
  const float = el(`pane-float-${i}`);
  // 浮层上的操作不触发图表平移 / 缩放 / 菜单
  for (const type of ["mousedown", "wheel", "dblclick", "contextmenu"]) {
    float.addEventListener(type, (e) => e.stopPropagation());
  }
  const box = el(`ct-box-${i}`);
  box.addEventListener("click", (e) => {
    if (!e.detail) return; // 仅响应鼠标点击，避免空格 / 回车误触发
    const step = e.target.closest("[data-ctq]");
    if (step) return setTicketQty(ticketQty() + Number(step.dataset.ctq));
    if (e.target.closest(".ct-qty b")) {
      return setTicketQty([1, 2, 5, 10].find((n) => n > ticketQty() && n <= maxTicketQty()) || 1);
    }
    const btn = e.target.closest("[data-ct]");
    const code = latestState.pane_codes?.[i] || "";
    if (!btn || btn.disabled || !code || box.dataset.code !== code) return;
    const quote = quickQuote(code);
    const price = quote.live ? quickPrice(code, btn.dataset.ct, quote) : 0;
    const releaseTp = btn.dataset.ct === "SELL" ? releasableTp(code) : 0;
    if (!(price > 0) || closing(code) || (btn.dataset.ct === "SELL" && !releaseTp && sellBlocked(code))) return renderPaneTrade(i);
    runChartAction(chartOrderAction(i, code, btn.dataset.ct, price, ctCfg.mode === "MARKET", releaseTp), btn.getBoundingClientRect());
  });
  el(`ind-chip-${i}`).addEventListener("click", () => toggleIndPanel(i));
  const panel = el(`ind-panel-${i}`);
  panel.addEventListener("change", (e) => {
    const row = e.target.closest("[data-ind]");
    if (row) toggleIndicator(i, row.dataset.ind, e.target.checked);
  });
  panel.addEventListener("click", (e) => {
    const act = e.target.closest("[data-indact]")?.dataset.indact;
    if (!act) return;
    closeIndPanels();
    if (act === "ema") openEmaModal(i); else openStudyModal();
  });
}

// ---------- 指标折叠胶囊「⌄ N」 ----------
const IND_STUDIES = [
  { key: "ideal", name: "IDEAL BB · Hull", color: "#089981" },
  { key: "volume", name: "Volume", color: "#8b949e" },
  { key: "wtx", name: "WT_X", color: "#00D4FF" },
  { key: "esrsi", name: "ES Stoch RSI", color: "#0094ff" },
];
const studyOn = (k) => Boolean(k === "volume" ? studyCfg.volume : studyCfg[k].enabled);

function toggleStudy(k, on) {
  if (k === "volume") studyCfg.volume = on; else studyCfg[k].enabled = on;
  saveStudyCfg();
}

function toggleIndicator(i, id, on) {
  const [kind, key] = id.split(":");
  if (kind === "study") return toggleStudy(key, on);
  const pane = panes[i];
  pane.emaConfig[Number(key)].enabled = on;
  savePaneEmaConfig(i, pane.emaConfig);
  updatePaneIndicators(i);
}

function closeIndPanels() {
  for (const p of panes) {
    const panel = el(`ind-panel-${p.idx}`);
    if (panel.classList.contains("hidden")) continue;
    panel.classList.add("hidden");
    renderIndChip(p.idx);
  }
}

function toggleIndPanel(i) {
  const open = el(`ind-panel-${i}`).classList.contains("hidden");
  closeIndPanels();
  if (open) el(`ind-panel-${i}`).classList.remove("hidden");
  renderIndChip(i);
}

// 指标在当前 K 线 (悬停的或最新的) 上的读数
function indicatorValue(i, id) {
  const [kind, key] = id.split(":");
  const bars = paneBars(i) || [];
  const bar = paneHoverBar[i]?.bar || bars[bars.length - 1];
  if (!bar) return "--";
  const fmt = (v, d = 2) => (v === null || v === undefined ? "--" : Number(v).toFixed(d));
  if (kind === "ema") {
    const values = panes[i].emaValues?.[key];
    const idx = values ? bars.map((b) => b.time).lastIndexOf(bar.time) : -1;
    return idx < 0 ? "--" : fmt(values[idx]);
  }
  if (!studyOn(key)) return "--";
  if (key === "volume") return Number(bar.volume || 0).toLocaleString();
  const sd = panes[i].studyData;
  const j = sd?.times ? sd.times.lastIndexOf(bar.time) : -1;
  if (j < 0 || !sd[key]) return "--";
  if (key === "wtx") return fmt(sd.wtx.wt1?.[j]);
  if (key === "esrsi") return `K ${fmt(sd.esrsi.sig?.[j], 1)} · D ${fmt(sd.esrsi.ma?.[j], 1)}`;
  return `${fmt(sd.ideal.bb_lower?.[j])} / ${fmt(sd.ideal.bb_basis?.[j])} / ${fmt(sd.ideal.bb_upper?.[j])}`;
}

function renderIndChip(i) {
  const pane = panes[i];
  const panel = el(`ind-panel-${i}`);
  if (!pane || !panel) return;
  const n = pane.emaConfig.filter((c) => c.enabled).length + IND_STUDIES.filter((s) => studyOn(s.key)).length;
  const open = !panel.classList.contains("hidden");
  const chip = el(`ind-chip-${i}`);
  chip.textContent = `${open ? "⌃" : "⌄"} ${n}`;
  chip.classList.toggle("active", open);
  if (!open) return;
  // 行结构只在均线配置变化时重建，平时只更新读数与勾选，避免重绘吞掉点击
  const sig = JSON.stringify(pane.emaConfig.map((c) => [c.period, c.color]));
  if (panel.dataset.sig !== sig) {
    const row = (id, name, color) => `<label class="ind-row" data-ind="${id}"><input type="checkbox"><i style="background:${color}"></i><span>${name}</span><b>--</b></label>`;
    panel.innerHTML = `
      <div class="ind-sec">均线 (仅 W${i + 1})</div>
      ${pane.emaConfig.map((c, k) => row(`ema:${k}`, `EMA ${Number(c.period)}`, c.color)).join("")}
      <div class="ind-sec">指标 (所有窗口)</div>
      ${IND_STUDIES.map((s) => row(`study:${s.key}`, s.name, s.color)).join("")}
      <div class="ind-foot"><button type="button" data-indact="ema">均线参数</button><button type="button" data-indact="study">指标参数</button></div>`;
    panel.dataset.sig = sig;
  }
  for (const row of panel.querySelectorAll("[data-ind]")) {
    const [kind, key] = row.dataset.ind.split(":");
    const on = Boolean(kind === "ema" ? pane.emaConfig[Number(key)].enabled : studyOn(key));
    row.querySelector("input").checked = on;
    row.classList.toggle("off", !on);
    row.querySelector("b").textContent = indicatorValue(i, row.dataset.ind);
  }
}

// ---------- 设置弹窗与顶部开关 ----------
function renderCtControls() {
  const armed = oneClickOn();
  const btn = el("one-click-btn");
  if (btn) {
    btn.querySelector("span").textContent = `一键下单 ${armed ? "开" : "关"}`;
    btn.classList.toggle("armed", armed);
    btn.classList.toggle("armed-real", armed && curTrdEnv() === "REAL");
  }
  el("ct-modal")?.querySelectorAll("[data-ctk]").forEach((input) => {
    const k = input.dataset.ctk;
    if (input.type === "checkbox") input.checked = k === "oneClick" ? armed : k === "longOnly" ? longOnly() : ctCfg[k];
    else input.value = ctCfg[k];
  });
}

function renderThemeControls() {
  const light = deskTheme.mode === "light";
  const btn = el("theme-toggle-btn");
  if (!btn) return;
  btn.innerHTML = light ? ICONS.sun : ICONS.moon;
  btn.title = light ? "当前浅色，点击切换为深色" : "当前深色，点击切换为浅色";
  document.querySelectorAll("[data-theme-mode]").forEach((b) => b.classList.toggle("active", b.dataset.themeMode === deskTheme.mode));
  document.querySelectorAll(".accent-dot").forEach((b) => b.classList.toggle("active", b.dataset.accent === deskTheme.accent));
}

// 选约筛选 / DTE 预设 / 移动止损 三组设置
function renderExitSettings() {
  const modal = el("ct-modal");
  if (!modal || modal.contains(document.activeElement) && document.activeElement.type === "number") return;
  const delta = pickCfg.mode === "DELTA";
  el("pick-mode").value = pickCfg.mode;
  el("pick-start").value = pickCfg.start;
  el("pick-d-lo").value = pickCfg.deltaLo.toFixed(2);
  el("pick-d-hi").value = pickCfg.deltaHi.toFixed(2);
  for (const k of PICK_SYMS) [el(`pick-p-${k}-lo`).value, el(`pick-p-${k}-hi`).value] = pickCfg.price[k].map((v) => v.toFixed(2));
  el("dte-auto").checked = dteCfg.auto;
  modal.querySelectorAll("[data-dte]").forEach((input) => {
    const [k, f] = input.dataset.dte.split(".");
    input.value = dteCfg[k][f];
  });
  for (const k of Object.keys(DTE_NAMES)) el(`dte-rest-${k}`).textContent = `${100 - dteCfg[k].ratio}%`;
  const o = latestState.exit_opts || {};
  el("exo-be").checked = Boolean(o.be);
  el("exo-trail").checked = Boolean(o.trail);
  el("exo-pct").value = o.trail_pct ?? 15;
}

function renderFeeSettings() {
  const sel = el("fee-region");
  if (!sel) return;
  const p = feeP();
  sel.value = feeCfg.region;
  const reg = (p.orf + p.occ + p.cat).toFixed(4);
  const comm = p.commission_per > 0 || p.commission_min > 0 ? `佣金 $${p.commission_per}/张${p.commission_per_lo !== p.commission_per ? `（权利金 ≤$${p.lo_threshold} 为 $${p.commission_per_lo}/张）` : ""}，每单最低 $${p.commission_min}` : "佣金 $0";
  const cb = p.cboe_on > 0 ? `<br>CBOE 专有费 (SPX/SPXW 单边/张)：基础 $${p.cboe_lt1} (权利金&lt;$1) / $${p.cboe_ge1} (≥$1) + 电子成交附加 SPXW $${p.cboe_spxw_sur} · SPX $${p.cboe_spx_sur}` : "<br>CBOE 专有费：已关闭";
  el("fee-card").innerHTML = `<b>${feeCfg.region}</b> · ${comm} · 平台费 $${p.platform_per}/张 · 交收费 $${p.settlement_per}/张<br>合约费：股票/ETF $${p.stock_contract_per}/张，指数期权 (SPX/SPXW/NDX/VIX/RUT/XSP) $${p.index_contract_per}/张${cb}<br>监管规费：ORF+OCC+CAT $${reg}/张 + SEC(卖单，最低 $${p.sec_min}) · 取整：${p.round_item > 0 ? "逐项" : "汇总后"}`;
  if (!el("fee-adv-body").contains(document.activeElement)) for (const k of Object.keys(FEE_LABELS)) el(`fee-p-${k}`).value = p[k];
}

function openSettings(groupId = "") {
  renderFeeSettings();
  renderGuardSettings();
  renderCtControls();
  renderExitSettings();
  el("ct-modal").classList.remove("hidden");
  if (groupId) el(groupId).scrollIntoView({ block: "start" });
}

function bindExitSettings() {
  const savePick = () => {
    const price = {};
    for (const k of PICK_SYMS) price[k] = [el(`pick-p-${k}-lo`).value, el(`pick-p-${k}-hi`).value];
    pickCfg = cleanPick({ ...pickCfg, mode: el("pick-mode").value, start: el("pick-start").value, price, deltaLo: el("pick-d-lo").value, deltaHi: el("pick-d-hi").value });
    writeStore(PICK_KEY, pickCfg);
    document.activeElement?.blur();
    renderExitSettings();
    renderViewTabsStrip();
    if (!el("chain-modal").classList.contains("hidden")) renderTChainModal();
    if (latestState.auto_pair) loadDefaultPair(false); // 仍为自动默认合约时按新条件重选
  };
  ["pick-mode", "pick-start", "pick-d-lo", "pick-d-hi", ...PICK_SYMS.flatMap((k) => [`pick-p-${k}-lo`, `pick-p-${k}-hi`])]
    .forEach((id) => el(id).addEventListener("change", savePick));
  el("pick-reset").addEventListener("click", () => { pickCfg = cleanPick({}); writeStore(PICK_KEY, pickCfg); renderExitSettings(); savePick(); });
  el("pick-load").addEventListener("click", () => switchPair(pickCfg.start));

  bindGuardSettings();
  const postFee = async (body) => {
    const res = await apiPost("/api/fee_settings", body);
    if (res?.fees && syncFeeCfg(res.fees)) feeChanged();
    if (res?.risk) { latestState.risk = res.risk; renderRiskHud(); renderAccountHud(); renderPositionsPanel(); }
    renderFeeSettings();
    return res;
  };
  el("fee-region").addEventListener("change", (e) => postFee({ region: e.target.value }));
  const saveFeeParams = () => postFee({ params: { region: feeCfg.region, values: Object.fromEntries(Object.keys(FEE_LABELS).map((k) => [k, el(`fee-p-${k}`).value])) } });
  for (const k of Object.keys(FEE_LABELS)) el(`fee-p-${k}`).addEventListener("change", saveFeeParams);
  el("fee-reset").addEventListener("click", () => postFee({ reset: true }));
  el("fee-verify").addEventListener("click", () => verifyFees());

  const saveDte = () => {
    writeStore(DTE_KEY, dteCfg);
    document.activeElement?.blur();
    renderExitSettings();
    if (dteCfg.auto && !exitsPreset.edited) applyDtePreset();
    refreshTicketCalculations();
  };
  el("dte-auto").addEventListener("change", (e) => { dteCfg.auto = e.target.checked; saveDte(); });
  el("dte-table").addEventListener("change", (e) => {
    const [k, f] = (e.target.dataset.dte || "").split(".");
    if (!k) return;
    dteCfg = cleanDte({ ...dteCfg, [k]: { ...dteCfg[k], [f]: e.target.value } });
    saveDte();
  });
  el("dte-reset").addEventListener("click", () => { dteCfg = cleanDte({}); saveDte(); });

  const saveExo = async () => {
    const payload = { be: el("exo-be").checked, trail: el("exo-trail").checked, trail_pct: Number(el("exo-pct").value) };
    document.activeElement?.blur();
    const res = await apiPost("/api/exit_opts", payload);
    if (!res.ok) window.alert(res.error);
    renderExitSettings(); // 以后端状态为准
  };
  for (const id of ["exo-be", "exo-trail", "exo-pct"]) el(id).addEventListener("change", saveExo);
}

function installChartTrading() {
  const themeBtn = document.createElement("button");
  themeBtn.type = "button";
  themeBtn.id = "theme-toggle-btn";
  themeBtn.className = "theme-toggle";
  themeBtn.addEventListener("click", () => setTheme({ mode: deskTheme.mode === "light" ? "dark" : "light" }));
  const gear = document.createElement("button");
  gear.type = "button";
  gear.id = "ct-gear-btn";
  gear.className = "btn btn-secondary";
  gear.title = "主题、默认选约、止盈止损预设与图表交易设置";
  gear.innerHTML = `${ICONS.gear}设置`;
  const oneBtn = document.createElement("button");
  oneBtn.type = "button";
  oneBtn.id = "one-click-btn";
  oneBtn.className = "one-click-btn";
  oneBtn.innerHTML = `${ICONS.bolt}<span></span>`;
  oneBtn.title = "开启后，点击图内买卖按钮或价位菜单将直接发单，不再确认。切换账户环境时自动关闭";
  document.querySelector(".topbar-right").prepend(oneBtn, gear, themeBtn);

  const modal = document.createElement("div");
  modal.id = "ct-modal";
  modal.className = "modal-backdrop hidden";
  const check = (k, label, hint = "") => `<label class="study-row"><span>${label}${hint ? `<small>${hint}</small>` : ""}</span><input type="checkbox" data-ctk="${k}"></label>`;
  modal.innerHTML = `
    <div class="ema-dialog ct-dialog">
      <div class="ema-header"><span>${ICONS.gear}设置</span><button type="button" class="btn-close-modal">✕</button></div>
      <div class="ema-body">
        <div class="set-group">
        <div class="ema-section-title">界面</div>
        <div class="study-row"><span>深浅色模式</span><div class="seg-group"><button type="button" class="seg-btn" data-theme-mode="dark">深色</button><button type="button" class="seg-btn" data-theme-mode="light">浅色</button></div></div>
        <div class="study-row"><span>主题色<small>预览买单、Buy 按钮与高亮随之变化</small></span><div class="accent-row">
          ${Object.entries(ACCENTS).map(([k, [name, a, b]]) => `<button type="button" class="accent-dot" data-accent="${k}" title="${name}" aria-label="${name}" style="--a:${a};--b:${b}"></button>`).join("")}</div></div>
        <div class="study-row"><span>界面与字体缩放<small>缩放导航栏、面板和弹窗；图内按钮最多放大到 115%，K 线图与交易线不缩放</small></span></div>
        <div class="scale-row">
          <button type="button" class="glass-round" id="ui-scale-down" title="缩小界面">A−</button>
          <input type="range" id="ui-scale-range" min="80" max="160" step="10" aria-label="界面缩放" />
          <button type="button" class="glass-round" id="ui-scale-up" title="放大界面">A+</button>
          <output id="ui-scale-value"></output>
          <button type="button" class="btn btn-secondary" id="ui-scale-reset">重置</button>
        </div>
        </div>
        <div class="set-group" id="num-group">
        <div class="ema-section-title">数字清晰度 / 字号微调</div>
        <label class="study-row"><span>数字显示<small>标准 / 加大紧凑；只放大界面文字，图表画布与拖拽命中区不受影响</small></span><select id="num-clarity"><option value="std">标准</option><option value="large">加大紧凑</option></select></label>
        </div>
        <div class="set-group" id="fee-group">
        <div class="ema-section-title">账户地区 / 费率规则</div>
        <label class="study-row"><span>账户地区<small>默认 US；决定所有手续费、净收益、盈亏比与含费保本价</small></span><select id="fee-region">${FEE_REGIONS.map((r) => `<option value="${r}">${FEE_REGION_NAMES[r]}</option>`).join("")}</select></label>
        <div class="fee-card" id="fee-card"></div>
        <details class="fee-adv" id="fee-adv"><summary>高级费率参数微调</summary>
          <div id="fee-adv-body">${Object.keys(FEE_LABELS).map((k) => k === "round_item"
            ? `<label class="study-row"><span>${FEE_LABELS[k]}</span><select id="fee-p-${k}"><option value="0">汇总后取整至 $0.01 (默认)</option><option value="1">逐项向上或四舍五入至 $0.01</option></select></label>`
            : `<div class="study-row"><span>${FEE_LABELS[k]}</span><input type="number" step="any" min="0" id="fee-p-${k}" aria-label="${FEE_LABELS[k]}"></div>`).join("")}</div>
          <div class="set-foot"><button type="button" class="btn btn-secondary" id="fee-reset">恢复该地区官方默认</button><button type="button" class="btn btn-secondary" id="fee-verify">复验实盘费用</button></div>
        </details>
        </div>
        <div class="set-group" id="pick-group">
        <div class="ema-section-title">默认选约 &amp; 期权链筛选</div>
        <label class="study-row"><span>启动默认 2-View 标的<small>首次打开页面时载入该标的左 Call / 右 Put</small></span><select id="pick-start">${PICK_SYMS.map((k) => `<option value="${k}">${k}</option>`).join("")}</select></label>
        <label class="study-row"><span>筛选方式</span><select id="pick-mode"><option value="PRICE">按价格区间</option><option value="DELTA">按 Delta 区间</option></select></label>
        ${PICK_SYMS.map((k) => `<div class="study-row"><span>${k} 价格区间<small>${k === "SPX" ? "含 SPXW 周度；" : ""}取 Mid，无盘口依次用最新价 / 昨收</small></span>
          <div class="range-row"><span>$</span><input type="number" id="pick-p-${k}-lo" step="0.05" min="0.01" aria-label="${k} 下限"><span>~</span><input type="number" id="pick-p-${k}-hi" step="0.05" min="0.01" aria-label="${k} 上限"></div></div>`).join("")}
        <div class="study-row"><span>|Delta| 区间<small>四只标的通用，Call 正 / Put 负 Delta 取绝对值；缺 Delta 时按价格兜底</small></span>
          <div class="range-row"><span>|Δ|</span><input type="number" id="pick-d-lo" step="0.05" min="0.01" max="1" aria-label="Delta 下限"><span>~</span><input type="number" id="pick-d-hi" step="0.05" min="0.01" max="1" aria-label="Delta 上限"></div></div>
        <div class="set-foot"><button type="button" class="btn btn-secondary" id="pick-reset">恢复默认区间</button><button type="button" class="btn btn-primary" id="pick-load">按启动标的重载 2-View</button></div>
        </div>
        ${guardGroupHtml()}
        <div class="set-group" id="dte-group">
        <div class="ema-section-title">DTE 止盈止损预设</div>
        <label class="study-row"><span>切换合约时自动套用<small>按交易日计算，跳过周末与美股休市日；手动调整过的合约切回时保留调整</small></span><input type="checkbox" id="dte-auto"></label>
        <table class="dte-table" id="dte-table"><thead><tr><th></th><th>SL −%</th><th>TP1 +%</th><th>TP1 占比%</th><th>TP2 +%</th><th>剩余</th></tr></thead><tbody>
          ${[["d0", "0DTE", "当日到期"], ["d1", "1DTE", "1 个交易日"], ["d3", "3DTE", "≥2 个交易日"]].map(([k, n, h]) => `<tr><td>${n}<small>${h}</small></td>${["sl", "tp1", "ratio", "tp2"].map((f) => `<td><input type="number" data-dte="${k}.${f}" min="1" step="5" aria-label="${n} ${f}"></td>`).join("")}<td><output id="dte-rest-${k}"></output></td></tr>`).join("")}
        </tbody></table>
        <div class="set-foot"><button type="button" class="btn btn-secondary" id="dte-reset">恢复默认预设</button></div>
        </div>
        <div class="set-group" id="exo-group">
        <div class="ema-section-title">TP1 成交后的止损 (由后端执行)</div>
        <label class="study-row"><span>自动移至保本价<small>TP1 全部成交后，把剩余仓位的 SL 移到持仓均价</small></span><input type="checkbox" id="exo-be"></label>
        <label class="study-row"><span>Runner 追踪止损<small>TP1 成交后，SL 随 Runner 新高自动上移，只升不降</small></span><input type="checkbox" id="exo-trail"></label>
        <label class="study-row"><span>从高点回撤<small>拖动 SL 可随时接管</small></span><span class="range-row"><input type="number" id="exo-pct" min="1" max="90" step="1">%</span></label>
        </div>
        <div class="set-group">
        <div class="ema-section-title">图表交易</div>
        ${check("longOnly", "禁止卖空 (仅做买方)", "由后端强制执行；重启服务或切换账户环境后自动恢复为开启")}
        ${check("showButtons", "显示图内买卖按钮")}
        ${check("oneClick", "启用一键下单 (免确认)", "切换模拟盘 / 实盘后自动关闭，需重新开启")}
        <label class="study-row"><span>图内按钮默认委托方式</span>
          <select data-ctk="mode">
            <option value="BOOK">限价 @ 盘口 (买 Ask / 卖 Bid)</option>
            <option value="MID">限价 @ Mid 中间价</option>
            <option value="MARKET">市价 MARKET</option>
          </select></label>
        ${check("showPlus", "显示价格轴「+」挂单")}
        ${check("showExec", "显示成交点位箭头")}
        </div>
      </div>
    </div>`;
  document.body.appendChild(modal);
  const hide = () => modal.classList.add("hidden");
  modal.addEventListener("mousedown", (e) => { if (e.target === modal) hide(); });
  modal.querySelector(".btn-close-modal").addEventListener("click", hide);
  el("ui-scale-down").addEventListener("click", () => setUiScale(uiScale - UI_SCALE_STEP));
  el("ui-scale-up").addEventListener("click", () => setUiScale(uiScale + UI_SCALE_STEP));
  el("ui-scale-reset").addEventListener("click", () => setUiScale(1));
  // 拖动滑块时只预览百分比，松手才生效，避免滑块随界面缩放在鼠标下跳动
  el("ui-scale-range").addEventListener("input", (e) => renderUiScale(normalizeScale(e.target.value / 100)));
  el("ui-scale-range").addEventListener("change", (e) => setUiScale(e.target.value / 100));
  renderUiScale(uiScale);
  modal.addEventListener("change", (e) => {
    const k = e.target.dataset.ctk;
    if (!k) return;
    if (k === "oneClick") return setOneClick(e.target.checked);
    if (k === "longOnly") return setLongOnly(e.target.checked);
    ctCfg[k] = e.target.type === "checkbox" ? e.target.checked : e.target.value;
    saveCtCfg();
  });
  modal.addEventListener("click", (e) => {
    const b = e.target.closest("[data-theme-mode], .accent-dot");
    if (b) setTheme(b.dataset.themeMode ? { mode: b.dataset.themeMode } : { accent: b.dataset.accent });
  });
  bindExitSettings();
  renderThemeControls();
  renderExitSettings();
  gear.addEventListener("click", () => openSettings());
  oneBtn.addEventListener("click", (e) => { if (e.detail) setOneClick(!oneClickOn()); });

  // 点击浮层外部关闭 (捕获阶段: 图表区会拦截 mousedown 冒泡)
  document.addEventListener("mousedown", (e) => {
    if (!e.target.closest("#ct-confirm")) closeCtConfirm();
    if (!e.target.closest(".ind-panel, .ind-chip")) closeIndPanels();
  }, true);
  window.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    // 有浮层打开时 Esc 只关闭浮层，否则关闭预览单
    const busy = document.querySelector("#ct-confirm, .price-ctx-menu:not(.hidden), .ind-panel:not(.hidden), .modal-backdrop:not(.hidden)");
    closeCtConfirm();
    closePriceContextMenu();
    closeIndPanels();
    hide();
    if (!busy && focusedCode()) dismissDraft(focusedCode());
  }, true);
  // 调整右侧下单参数 → 重新显示预览单 (捕获阶段，先于各控件自身的重算)
  const ticketParts = "#ticket-sell-box, #ticket-buy-box, .mid-quick-bar, #order-type-tabs, .tv-field-block, #exits-acc-body";
  const desk = document.querySelector(".order-desk");
  desk.addEventListener("input", (e) => { if (e.target.closest(ticketParts)) reviveDraft(); }, true);
  desk.addEventListener("click", (e) => { if (e.target.closest("button") && e.target.closest(ticketParts)) reviveDraft(); }, true);
  bindWorkingOrders();
  renderCtControls();
}

// ================= 2b. 价位快捷菜单 (价格轴「+」/ 右键 / 单击图表) =================
let priceMenuOpenedAt = 0;

// 按持仓与价位生成菜单项；价位在打开菜单时固定，之后鼠标移动不影响
function priceMenuItems(paneIdx, code, price) {
  const pos = longPosition(code);
  const q = latestState.quotes?.[code] || {};
  const bid = Number(q.bid || 0), ask = Number(q.ask || 0), last = Number(q.last || 0);
  const p = price.toFixed(2);
  const limit = (side) => {
    const buy = side === "BUY";
    const action = chartOrderAction(paneIdx, code, side, price, false);
    const cross = buy ? ask > 0 && price >= ask : bid > 0 && price <= bid;
    const name = buy ? (pos ? "买限价加仓" : "买限价") : (pos ? "卖限价减仓" : "卖限价");
    return {
      cls: buy ? "buy" : "sell", icon: buy ? "▲" : "▼", action,
      disabled: buy ? "" : sellBlocked(code),
      text: `${name} ${action.payload.qty} 张 @ ${p}`,
      hint: cross ? "将立即成交" : `Alt+Shift+${buy ? "B" : "S"}`,
    };
  };
  const limits = !pos && longOnly() ? [limit("BUY")] : [limit("BUY"), limit("SELL")];
  if (!(pos?.cost_price > 0)) return limits;

  const mark = bid > 0 && ask > 0 ? (bid + ask) / 2 : last || Number(pos.nominal_price || 0);
  const usd = (price - pos.cost_price) * pos.qty * 100;
  const pnl = `${usd >= 0 ? "+" : "-"}$${Math.abs(usd).toFixed(0)}`;
  if (price >= mark) {
    const tp = (latestState.orders || []).find((o) => o.code === code && o.trd_side === "SELL" && !o.local
      && o.order_type === "NORMAL" && (o.remark || "").includes("DESK_TP"));
    return [{
      cls: "tp primary", icon: "◎", hint: pnl,
      text: `${tp ? `改 ${tpName(tp)}` : "挂 TP"} 止盈限价卖 @ ${p}`,
      action: {
        paneIdx, code, side: "SELL",
        title: `${tp ? "止盈单改价至" : "挂止盈限价卖"} @ ${p}`,
        note: `${tp ? `${tp.qty} 张` : "按可卖数量挂出"} · 券商限价单 · 预计 ${pnl}`,
        url: tp ? "/api/modify_order" : "/api/place_bracket",
        payload: tp ? { order_id: tp.order_id, new_price: price } : { code, tp_price: price },
      },
    }, ...limits];
  }

  const cur = latestState.local_stops?.[code];
  const broker = cur?.broker_oid;
  const floor = Math.min(...[bid, last].filter((v) => v > 0)); // 均无报价时为 Infinity
  return [{
    cls: "sl primary", icon: "■",
    hint: price < floor ? pnl : "未低于 Bid/最新价",
    disabled: price >= floor ? "止损价须低于 Bid 与最新价，否则会立即触发平仓" : "",
    text: `${cur ? "改" : "设"}${broker ? "券商" : "本地"} SL 止损 @ ${p}`,
    action: {
      paneIdx, code, side: "SELL",
      title: `${cur ? "修改" : "设置"}${broker ? "券商" : "本地"}止损 @ ${p}`,
      note: broker ? `已有券商止损单，将同步改价 · 预计 ${pnl}` : `触及即市价平仓 · 需保持本服务运行 · 预计 ${pnl}`,
      url: broker ? "/api/modify_order" : "/api/arm_local_stop",
      payload: broker ? { order_id: broker, new_price: price } : { code, trigger: price, reject_crossed: true },
    },
  }, ...limits];
}

function openPriceContextMenu(paneIdx, code, price, clientX, clientY, toLeft = false) {
  closeCtConfirm();
  priceMenuOpenedAt = performance.now();
  priceMenuContext = { paneIdx, code, price };
  const menu = el("price-ctx-menu");
  const armed = oneClickOn();
  menu.innerHTML = "";
  const add = ({ cls = "", icon, text, hint = "", disabled = "", onClick }) => {
    const b = document.createElement("button");
    b.type = "button";
    b.className = `ctx-item ${cls}`;
    b.innerHTML = '<span class="ctx-icon"></span><span class="ctx-text"></span><span class="ctx-shortcut"></span>';
    b.children[0].textContent = icon;
    b.children[1].textContent = text;
    b.children[2].textContent = hint;
    b.disabled = Boolean(disabled);
    b.title = disabled;
    b.addEventListener("click", onClick);
    menu.appendChild(b);
  };
  const head = document.createElement("div");
  head.className = `ctx-head${armed ? " armed" : ""}`;
  head.textContent = `${formatShortOptionName(code)} @ ${price.toFixed(2)}${armed ? " · ⚡ 点选即发单" : ""}`;
  menu.appendChild(head);
  for (const it of priceMenuItems(paneIdx, code, price)) {
    const lockedBuy = it.action?.side === "BUY" && riskLocked();
    add({ ...it, text: lockedBuy ? `${it.text} · 风控锁定` : it.text, disabled: lockedBuy ? "风控锁定" : it.disabled, onClick: () => {
      const rect = menu.getBoundingClientRect();
      closePriceContextMenu();
      runChartAction(it.action, { left: rect.left, bottom: rect.top });
    } });
  }
  const divider = document.createElement("div");
  divider.className = "ctx-divider";
  menu.appendChild(divider);
  add({ icon: "✎", text: "填入右侧面板…", hint: "Shift+T", onClick: execCtxAddOrderToTicket });
  add({ icon: "―", text: "画水平线", hint: "Alt+H", onClick: execCtxDrawHLine });
  menu.classList.remove("hidden");
  placeFloating(menu, toLeft ? clientX - menu.getBoundingClientRect().width : clientX, toLeft ? clientY - 40 : clientY);
}

function closePriceContextMenu() {
  el("price-ctx-menu").classList.add("hidden");
}

// Alt+Shift+B / S: 以最近悬停 (或菜单) 的价位挂限价单
function execCtxLimit(side) {
  closePriceContextMenu();
  const { paneIdx, code, price } = priceMenuContext;
  if (!code || price <= 0 || latestState.pane_codes?.[paneIdx] !== code) return;
  if (side === "SELL" && sellBlocked(code)) {
    showLog(sellBlocked(code), true);
    return paneMsg(paneIdx, `✕ ${sellBlocked(code)}`, "error");
  }
  const rect = el(`pane-float-${paneIdx}`).getBoundingClientRect();
  runChartAction(chartOrderAction(paneIdx, code, side, price, false), { left: rect.left, bottom: rect.top + 60 });
}

function execCtxAddOrderToTicket() {
  closePriceContextMenu();
  const { paneIdx, code, price } = priceMenuContext;
  if (!code || price <= 0) return;
  prefillTicket(paneIdx, code, { price });
}

function execCtxDrawHLine() {
  closePriceContextMenu();
  const { paneIdx, code, price } = priceMenuContext;
  if (!code || price <= 0) return;
  const list = horizontalLinesMap[code] || [];
  if (!list.includes(price)) {
    list.push(price);
    horizontalLinesMap[code] = list;
  }
  renderPaneOverlay(paneIdx);
  showLog(`已在 ${formatShortOptionName(code)} @ ${price.toFixed(2)} 添加水平参考线`);
}

// ================= 3. EMA 指标更新 & IBKR 交易线覆盖层 =================
// ================= 内置指标: IDEAL BB / Hull 买卖信号、Volume、WT_X =================
// 默认值严格对齐 TradingView 设置截图
const STUDY_DEFAULTS = {
  volume: false, // 新用户 (localStorage 无记录) 四个指标默认关闭；已有保存值不覆盖
  ideal: {
    enabled: false,
    length1: 48, length2: 9, ma_type: "EMA", source: "hl2",
    vwap_len: 1, vwap_source: "close", vwap_offset: 0,
    hull_src: "hl2", hull_len: 24, hull_gain: 5000, use_kahlman: true, show_cross: true,
    // Style 页: 线条全部关闭，仅 Buy / Sell 标记开启
    nma: false, vwap: false, bb_basis: false, bb_top: false, bb_bottom: false, bb_fill: false,
    hull_long: false, hull_short: false, hull_fill: false, sig_sell: true, sig_buy: true,
  },
  wtx: {
    enabled: false,
    n1: 10, n2: 21, reaction_wt: 1, nsc: 53, nsv: -53,
    only_ob_sell: true, only_os_buy: true, show_hist: true, show_signal: false, color_bars: true,
    show_div_reg_bull: false, show_div_reg_bear: false, show_div_hid_bull: false, show_div_hid_bear: false,
    show_div_labels: true, show_extra_ma: false, extra_ma_type: "EMA", extra_ma_len: 200, extra_ma_reaction: 1,
  },
  esrsi: {
    enabled: false,
    smoothK: 10, smoothD: 3, lengthRSI: 14, lengthStoch: 14, showsignals: true, src: "close",
  },
};
const STUDY_STORE_KEY = "desk_studies_v1";

function loadStudyCfg() {
  try {
    const saved = JSON.parse(localStorage.getItem(STUDY_STORE_KEY) || "null");
    if (saved) {
      return {
        volume: saved.volume ?? STUDY_DEFAULTS.volume,
        ideal: { ...STUDY_DEFAULTS.ideal, ...(saved.ideal || {}) },
        wtx: { ...STUDY_DEFAULTS.wtx, ...(saved.wtx || {}) },
        esrsi: { ...STUDY_DEFAULTS.esrsi, ...(saved.esrsi || {}) },
      };
    }
  } catch (e) { /* 忽略损坏的本地配置 */ }
  return JSON.parse(JSON.stringify(STUDY_DEFAULTS));
}
let studyCfg = loadStudyCfg();
const studyFetch = {}; // paneIdx -> { sig, inflight, at }

function studyParamsPayload() {
  const i = studyCfg.ideal;
  const w = studyCfg.wtx;
  return {
    ideal: {
      length1: i.length1, length2: i.length2, ma_type: i.ma_type, source: i.source,
      vwap_len: i.vwap_len, vwap_source: i.vwap_source, vwap_offset: i.vwap_offset,
      hull_src: i.hull_src, hull_len: i.hull_len, hull_gain: i.hull_gain, use_kahlman: i.use_kahlman, show_cross: i.show_cross,
    },
    wtx: { ...w },
    esrsi: { ...studyCfg.esrsi },
  };
}

function applyStudiesToChart(paneIdx, data) {
  const pane = panes[paneIdx];
  if (!pane?.chart) return;
  const anyOn = studyCfg.volume || studyCfg.ideal.enabled || studyCfg.wtx.enabled || studyCfg.esrsi.enabled;
  if (!anyOn) { pane.chart.setStudies(null); return; }
  const cfg = {
    volume: studyCfg.volume,
    ideal: studyCfg.ideal.enabled ? studyCfg.ideal : { ...studyCfg.ideal, show_cross: false, nma: false, vwap: false, bb_basis: false, bb_top: false, bb_bottom: false, bb_fill: false, hull_long: false, hull_short: false, hull_fill: false },
    wtx: studyCfg.wtx,
    esrsi: studyCfg.esrsi,
  };
  pane.chart.setStudies(cfg, data || pane.studyData || null);
}

// K 线变化 (根数 / 最新时间 / 最新收盘) 或参数变化时向后端请求指标，节流 1.2s、不堆积请求
function refreshPaneStudies(paneIdx, force = false) {
  const pane = panes[paneIdx];
  if (!pane || !latestState) return;
  const code = latestState.pane_codes?.[paneIdx] || "";
  const ktype = paneKtype(paneIdx);
  const bars = paneBars(paneIdx) || [];
  const last = bars[bars.length - 1];
  const sig = `${code}|${ktype}|${bars.length}|${last?.time}|${last?.close}|${JSON.stringify(studyParamsPayload())}`;
  const st = studyFetch[paneIdx] || (studyFetch[paneIdx] = { sig: "", inflight: false, at: 0, timer: null });
  if (!code || bars.length === 0) { pane.studyData = null; applyStudiesToChart(paneIdx, null); return; }
  if (!force && st.sig === sig) return;
  if (st.inflight) return;
  const wait = 1200 - (Date.now() - st.at);
  if (!force && wait > 0) {
    if (!st.timer) st.timer = setTimeout(() => { st.timer = null; refreshPaneStudies(paneIdx); }, wait);
    return;
  }
  st.inflight = true;
  st.at = Date.now();
  st.sig = sig;
  fetch("/api/indicators", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ code, ktype, ...studyParamsPayload() }),
  })
    .then((r) => r.json())
    .then((res) => {
      if (res && res.ok && (latestState.pane_codes?.[paneIdx] || "") === code) {
        pane.studyData = res;
        applyStudiesToChart(paneIdx, res);
      }
    })
    .catch(() => {})
    .finally(() => { st.inflight = false; });
}

function refreshAllStudies(force = false) {
  const vc = latestState?.view_count || 1;
  for (let i = 0; i < vc; i++) {
    applyStudiesToChart(i);
    refreshPaneStudies(i, force);
  }
}

// ---------- 指标设置面板 ----------
const STUDY_FORM = [
  { sec: "通用" },
  { k: "volume", root: true, label: "主图底部 Volume 成交量", type: "bool" },
  { sec: "IDEAL BB with MA + Hull Trend (Kahlman) — Inputs" },
  { g: "ideal", k: "enabled", label: "启用 IDEAL BB 指标", type: "bool" },
  { g: "ideal", k: "length1", label: "1st Length", type: "int" },
  { g: "ideal", k: "length2", label: "2nd Length", type: "int" },
  { g: "ideal", k: "ma_type", label: "MA Type", type: "sel", opts: ["EMA", "SMA", "VWMA", "WMA"] },
  { g: "ideal", k: "source", label: "Source", type: "sel", opts: ["hl2", "close", "open", "high", "low", "hlc3", "ohlc4"] },
  { g: "ideal", k: "vwap_len", label: "VWAP Length", type: "int" },
  { g: "ideal", k: "vwap_source", label: "VWAP Source", type: "sel", opts: ["close", "open", "high", "low", "hl2", "hlc3"] },
  { g: "ideal", k: "vwap_offset", label: "VWAP Offset", type: "int" },
  { g: "ideal", k: "hull_src", label: "Price Data", type: "sel", opts: ["hl2", "close", "open", "high", "low", "hlc3", "ohlc4"] },
  { g: "ideal", k: "hull_len", label: "Lookback", type: "int" },
  { g: "ideal", k: "show_cross", label: "Show cross over/under", type: "bool" },
  { g: "ideal", k: "hull_gain", label: "Gain", type: "num" },
  { g: "ideal", k: "use_kahlman", label: "Use Kahlman", type: "bool" },
  { sec: "IDEAL BB — Style" },
  { g: "ideal", k: "nma", label: "NMA Black Line", type: "bool" },
  { g: "ideal", k: "vwap", label: "VWAP MIDDLE", type: "bool" },
  { g: "ideal", k: "bb_basis", label: "BB Red Line", type: "bool" },
  { g: "ideal", k: "bb_top", label: "BB Top", type: "bool" },
  { g: "ideal", k: "bb_bottom", label: "BB Bottom", type: "bool" },
  { g: "ideal", k: "bb_fill", label: "BB Plots Background", type: "bool" },
  { g: "ideal", k: "hull_long", label: "Long Plot", type: "bool" },
  { g: "ideal", k: "hull_short", label: "Short Plot", type: "bool" },
  { g: "ideal", k: "hull_fill", label: "Fill (Hull)", type: "bool" },
  { g: "ideal", k: "sig_sell", label: "Shapes — Sell (红, Above bar)", type: "bool" },
  { g: "ideal", k: "sig_buy", label: "Shapes — Buy (绿, Below bar)", type: "bool" },
  { sec: "WT_X Oscilador WaveTrend (副图)" },
  { g: "wtx", k: "enabled", label: "显示 WT_X 副图面板", type: "bool" },
  { g: "wtx", k: "n1", label: "Longitud Del Canal", type: "int" },
  { g: "wtx", k: "n2", label: "Periodo Movil", type: "int" },
  { g: "wtx", k: "reaction_wt", label: "Reaccion En Cambio De Direccion", type: "int" },
  { g: "wtx", k: "nsc", label: "Nivel Sobre Compra", type: "num" },
  { g: "wtx", k: "nsv", label: "Nivel Sobre Venta", type: "num" },
  { g: "wtx", k: "only_ob_sell", label: "Solo Ventas en Sobre Compra", type: "bool" },
  { g: "wtx", k: "only_os_buy", label: "Solo Compras en Sobre Venta", type: "bool" },
  { g: "wtx", k: "show_hist", label: "Ver Histograma", type: "bool" },
  { g: "wtx", k: "show_signal", label: "Ver Media de Señal", type: "bool" },
  { g: "wtx", k: "color_bars", label: "Pintar Barras", type: "bool" },
  { g: "wtx", k: "show_div_reg_bull", label: "Ver Divergencias Regulares Alcistas", type: "bool" },
  { g: "wtx", k: "show_div_reg_bear", label: "Ver Divergencias Regulares Bajistas", type: "bool" },
  { g: "wtx", k: "show_div_hid_bull", label: "Ver Divergencias Ocultas Alcistas", type: "bool" },
  { g: "wtx", k: "show_div_hid_bear", label: "Ver Divergencias Ocultas Bajistas", type: "bool" },
  { g: "wtx", k: "show_div_labels", label: "Ver Etiquetas De Divergencias", type: "bool" },
  { g: "wtx", k: "show_extra_ma", label: "Activar media movil Extra para WT", type: "bool" },
  { g: "wtx", k: "extra_ma_type", label: "MA Extra Tipo", type: "sel", opts: ["SMA", "EMA", "WMA", "VWMA", "SMMA", "DEMA", "TEMA", "HullMA", "ZEMA", "TMA", "SSMA"] },
  { g: "wtx", k: "extra_ma_len", label: "MA Extra Periodo", type: "int" },
  { g: "wtx", k: "extra_ma_reaction", label: "MA Extra Reaccion", type: "int" },
  { sec: "Ehlers-Smoothed Stochastic RSI [Krypt] (副图)" },
  { g: "esrsi", k: "enabled", label: "显示 ES Stoch RSI 副图面板", type: "bool" },
  { g: "esrsi", k: "smoothK", label: "K", type: "int" },
  { g: "esrsi", k: "smoothD", label: "D", type: "int" },
  { g: "esrsi", k: "lengthRSI", label: "RSI Length", type: "int" },
  { g: "esrsi", k: "lengthStoch", label: "Stochastic Length", type: "int" },
  { g: "esrsi", k: "showsignals", label: "Buy/Sell Signals", type: "bool" },
  { g: "esrsi", k: "src", label: "Source", type: "sel", opts: ["close", "open", "high", "low", "hl2", "hlc3", "ohlc4"] },
];

function ensureStudyModal() {
  if (el("study-modal")) return;
  const wrap = document.createElement("div");
  wrap.className = "modal-backdrop hidden";
  wrap.id = "study-modal";
  wrap.innerHTML = `
    <div class="ema-dialog study-dialog">
      <div class="ema-header">
        <span>${ICONS.chart}指标设置 (所有窗口)</span>
        <div class="ema-header-actions">
          <button type="button" class="btn-link" id="study-reset-btn" title="恢复截图默认设置">恢复默认</button>
          <button type="button" class="btn-close-modal" id="study-close-btn">✕</button>
        </div>
      </div>
      <div class="ema-body study-body" id="study-form"></div>
    </div>`;
  document.body.appendChild(wrap);
  wrap.addEventListener("mousedown", (e) => { if (e.target === wrap) wrap.classList.add("hidden"); });
  el("study-close-btn").addEventListener("click", () => wrap.classList.add("hidden"));
  el("study-reset-btn").addEventListener("click", () => {
    studyCfg = JSON.parse(JSON.stringify(STUDY_DEFAULTS));
    saveStudyCfg();
    renderStudyForm();
  });
  el("study-form").addEventListener("change", (e) => {
    const t = e.target;
    const f = STUDY_FORM[Number(t.dataset.fi)];
    if (!f) return;
    let v;
    if (f.type === "bool") v = t.checked;
    else if (f.type === "int") v = Math.round(Number(t.value));
    else if (f.type === "num") v = Number(t.value);
    else v = t.value;
    if ((f.type === "int" || f.type === "num") && !Number.isFinite(v)) return;
    if (f.root) studyCfg[f.k] = v; else studyCfg[f.g][f.k] = v;
    saveStudyCfg();
  });
}

function saveStudyCfg() {
  localStorage.setItem(STUDY_STORE_KEY, JSON.stringify(studyCfg));
  refreshAllStudies(true);
  renderStudyToggleBar();
  for (const p of panes) renderIndChip(p.idx);
}

function renderStudyForm() {
  const html = STUDY_FORM.map((f, fi) => {
    if (f.sec) return `<div class="ema-section-title study-sec">${f.sec}</div>`;
    const v = f.root ? studyCfg[f.k] : studyCfg[f.g][f.k];
    let input;
    if (f.type === "bool") input = `<input type="checkbox" data-fi="${fi}" ${v ? "checked" : ""}>`;
    else if (f.type === "sel") input = `<select data-fi="${fi}">${f.opts.map((o) => `<option ${o === v ? "selected" : ""}>${o}</option>`).join("")}</select>`;
    else input = `<input type="number" data-fi="${fi}" value="${v}" step="${f.type === "int" ? 1 : "any"}">`;
    return `<label class="study-row"><span>${f.label}</span>${input}</label>`;
  }).join("");
  el("study-form").innerHTML = html;
}

function openStudyModal() {
  ensureStudyModal();
  renderStudyForm();
  el("study-modal").classList.remove("hidden");
}

// 顶部工具栏快捷开关
function renderStudyToggleBar() {
  const bar = el("study-toggle-bar");
  if (!bar) return;
  bar.querySelectorAll("[data-study]").forEach((b) => {
    const k = b.dataset.study;
    const on = studyOn(k);
    b.classList.toggle("active", on);
    b.classList.toggle("off", !on);
    b.setAttribute("aria-pressed", String(on));
  });
  renderStudyTip();
}

// 新用户引导: 4 个指标全部关闭且未点过「知道了」时显示非阻塞提示条
const STUDY_TIP_KEY = "desk_study_tip_v1";
const STUDY_KEYS = ["ideal", "volume", "wtx", "esrsi"];
function renderStudyTip() {
  const dismissed = Boolean(readStore(STUDY_TIP_KEY).dismissed);
  const show = !dismissed && STUDY_KEYS.every((k) => !studyOn(k));
  let tip = el("study-tip");
  if (!show) { tip?.classList.add("hidden"); return; }
  if (!tip) {
    tip = document.createElement("div");
    tip.id = "study-tip"; tip.className = "study-tip";
    tip.innerHTML = `<span class="st-msg">💡 提示：技术指标（BB·Hull、Volume、WT_X、ES Stoch RSI）默认关闭以保持画面简洁。点击上方红色胶囊可按需开启（绿色为已开启）。</span>
      <button type="button" class="btn btn-primary" id="study-tip-all">一键全部开启</button>
      <button type="button" class="btn btn-secondary" id="study-tip-ok">知道了</button>`;
    (document.querySelector(".topbar") || document.body).after(tip);
    el("study-tip-all").addEventListener("click", () => { for (const k of STUDY_KEYS) toggleStudy(k, true); });
    el("study-tip-ok").addEventListener("click", () => { writeStore(STUDY_TIP_KEY, { dismissed: true }); renderStudyTip(); });
  }
  tip.classList.remove("hidden");
}

function installStudyToolbar() {
  const topbar = document.querySelector(".topbar");
  if (!topbar || el("study-toggle-bar")) return;
  const bar = document.createElement("div");
  bar.id = "study-toggle-bar";
  bar.className = "study-toggle-bar";
  bar.innerHTML = `
    <button type="button" class="study-btn" data-study="ideal" title="主图 IDEAL BB / Hull Buy·Sell 信号">BB·Hull 信号</button>
    <button type="button" class="study-btn" data-study="volume" title="主图底部成交量">Volume</button>
    <button type="button" class="study-btn" data-study="wtx" title="底部 WT_X 副图">WT_X</button>
    <button type="button" class="study-btn" data-study="esrsi" title="底部 Ehlers-Smoothed Stochastic RSI 副图">ES Stoch RSI</button>
    <button type="button" class="study-btn gear" id="study-gear-btn" title="指标参数与图层设置">${ICONS.chart}指标设置</button>`;
  const anchor = el("view-count-select")?.parentElement;
  if (anchor) anchor.after(bar); else topbar.appendChild(bar);
  bar.addEventListener("click", (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    if (b.id === "study-gear-btn") return openStudyModal();
    const k = b.dataset.study;
    toggleStudy(k, !studyOn(k));
  });
  renderStudyToggleBar();
}

// 多 View 联动: 鼠标所在窗格的 hover 时间 → 其他可见窗格显示同一时刻竖线与 OHLC
let hoverSourcePane = null;
function broadcastHoverTime(srcIdx, ts) {
  const vc = latestState?.view_count || 1;
  for (let j = 0; j < vc; j++) {
    if (j === srcIdx || !panes[j]?.chart) continue;
    panes[j].chart.setSyncTime(ts);
  }
}

// 左上角 OHLC 信息栏: 悬停 K 线 → 该根；否则 → 最新一根
const paneHoverBar = {};
function renderPaneOhlc(paneIdx, bar, prev) {
  if (bar !== undefined) paneHoverBar[paneIdx] = bar ? { bar, prev } : null;
  const box = el(`pane-ohlc-${paneIdx}`);
  if (!box || !latestState) return;
  let h = paneHoverBar[paneIdx];
  if (!h) {
    const bars = paneBars(paneIdx) || [];
    if (!bars.length) { box.innerHTML = ""; return; }
    h = { bar: bars[bars.length - 1], prev: bars[bars.length - 2] || null };
  }
  const b = h.bar;
  const base = h.prev ? Number(h.prev.close) : Number(b.open);
  const chg = Number(b.close) - base;
  const pct = base > 0 ? (chg / base) * 100 : 0;
  const cls = chg >= 0 ? "up" : "down";
  const f = (v) => Number(v).toFixed(Number(v) >= 100 ? 2 : 2);
  const sign = chg >= 0 ? "+" : "";
  const vol = Number(b.volume || 0);
  const volTxt = vol >= 1e6 ? `${(vol / 1e6).toFixed(2)}M` : vol >= 1e3 ? `${(vol / 1e3).toFixed(1)}K` : String(vol);
  box.className = `pane-ohlc ${cls}`;
  box.innerHTML = `O <b>${f(b.open)}</b> H <b>${f(b.high)}</b> L <b>${f(b.low)}</b> C <b>${f(b.close)}</b> <b>${sign}${chg.toFixed(2)} (${sign}${pct.toFixed(2)}%)</b> V <b>${volTxt}</b>`;
  if (bar !== undefined) renderIndChip(paneIdx);
}

function updatePaneIndicators(paneIdx) {
  const pane = panes[paneIdx];
  if (!pane || !latestState) return;

  const bars = paneBars(paneIdx) || [];
  pane.emaValues = {};
  const computedEmas = [];
  for (const [k, cfg] of pane.emaConfig.entries()) {
    if (cfg.enabled) {
      pane.emaValues[k] = computeEMAValues(bars, cfg.period);
      computedEmas.push({
        enabled: true,
        color: cfg.color,
        width: Number(cfg.width) || 2,
        values: pane.emaValues[k],
      });
    }
  }
  refreshPaneStudies(paneIdx);
  renderPaneOhlc(paneIdx);
  renderIndChip(paneIdx);
  if (pane.chart) {
    pane.chart.setEmas(computedEmas);
  }
}

function formatPnlText(targetPrice, avgCost, qty) {
  if (!avgCost || avgCost <= 0 || !qty || qty <= 0) {
    return `@ ${targetPrice.toFixed(2)}`;
  }
  const diff = targetPrice - avgCost;
  const dollar = diff * qty * 100;
  const pct = (diff / avgCost) * 100;
  const sign = dollar >= 0 ? "+" : "";
  return `@ ${targetPrice.toFixed(2)} · ${sign}$${dollar.toFixed(0)} (${sign}${pct.toFixed(1)}%)`;
}

// ---------- TP / SL 抓手 ----------
// 隐藏的建议抓手 (点「−」后不再显示): `${code}|pos|tp` 或 `${orderId}|ent|sl`
const hiddenHandles = new Set();
// 建议抓手被拖动过但尚未提交时的临时价位


function defaultExitPct(role) {
  const lim = latestState.limits || {};
  return role === "tp" ? Number(lim.default_tp_pct || 0.3) : Number(lim.default_sl_pct || 0.2);
}

// 右侧 Exits 设置 → 指定基准价下的 TP/SL 价位；未启用该侧时退回默认百分比
function ticketExitPrice(role, basePrice, code) {
  const ex = computeExitPrices(basePrice, code);
  const p = role === "tp" ? ex.tpPrice : ex.slPrice;
  if ((role === "tp" ? ex.tpOn : ex.slOn) && p > 0) return p;
  const pct = defaultExitPct(role);
  return roundOptionPrice(code, Math.max(0.01, basePrice * (role === "tp" ? 1 + pct : 1 - pct)));
}

// 下单面板的有效价格: Market → 市价参考 (买看 Ask / 卖看 Bid)，Limit/Stop → 输入框价格
function ticketEffPrice(code) {
  const q = latestState?.quotes?.[code] || {};
  const bid = Number(q.bid || 0), ask = Number(q.ask || 0), mid = Number(q.mid || 0), last = Number(q.last || 0);
  if (ticketOrderType === "MARKET") {
    return ticketSide === "BUY" ? (ask || mid || last || bid) : (bid || mid || last || ask);
  }
  return Number(el("ticket-price-input").value || 0);
}

function exitLabel(tag, price, basePrice, qty, isProposal, code = "", total = 0) {
  if (!(basePrice > 0) || !(qty > 0)) return `${tag} ${price.toFixed(2)}`;
  if (code) {
    const l = legFee(code, total || qty, basePrice, qty, price);
    return `${isProposal ? "+ " : ""}${tag} ${price.toFixed(2)} · 净 ${usdS(l.net)} (费 $${l.fee.toFixed(2)}) · ${l.netPct >= 0 ? "+" : ""}${l.netPct.toFixed(1)}%`;
  }
  const diff = price - basePrice;
  const usd = diff * qty * 100;
  const pct = (diff / basePrice) * 100;
  const sign = usd >= 0 ? "+" : "";
  return `${isProposal ? "+ " : ""}${tag} ${price.toFixed(2)} · ${sign}$${usd.toFixed(0)} (${sign}${pct.toFixed(1)}%)`;
}

function exitTip(price, basePrice, qty, code, total = 0) {
  if (!(basePrice > 0) || !(qty > 0)) return "";
  const l = legFee(code, total || qty, basePrice, qty, price);
  return `[${feeCfg.region}] 毛盈亏 ${usdS(l.gross)} · 买单费(分摊) $${l.buyShare.toFixed(2)} · 卖单费 $${l.sellFee.toFixed(2)} · 净收益 ${usdS(l.net)} (${l.netPct.toFixed(1)}%)${l.net <= 0 && price > basePrice ? " · ⚠ 扣费后净亏" : ""}`;
}

// 图表只显示服务端已启用的保护，重绘不能下单。
const closingUntil = new Map();
const closing = code => latestState.closing_codes?.includes(code) || closingUntil.get(code) > Date.now();
function clearProtection(code) {
  for (const role of ["tp", "tp2", "sl"]) {
    hiddenHandles.delete(code + "|pos|" + role);
  }
  if (dragSession?.code === code && (dragSession.role || dragSession.kind === "pos-handle")) dragSession = null;
}

function confirmFlatten(code) {
  const env = (latestState.trd_env || "SIMULATE").toUpperCase();
  if (env === "REAL") {
    return window.confirm(`确认在【实盘账户】市价卖出平仓 ${code} 并撤销其全部挂单？`);
  }
  return true;
}

async function flattenWithConfirm(code) {
  if (!confirmFlatten(code)) return;
  showLog(`⚡ 平仓指令已发出: ${formatShortOptionName(code)} 撤单并市价卖出...`);
  const fpos = longPosition(code);
  const fpend = aoAddPending(code, "SELL", "MARKET", fpos?.qty || 0);
  const result = await apiPost("/api/flatten", { code });
  aoSettle(fpend, result);
  if (result.ok) {
    closingUntil.set(code, Date.now() + 10000);
    clearProtection(code);
    renderAllOverlays();
  }
  return result;
}

let flattenInFlight = 0;
function quickFlattenFocused() {
  if (!latestState) return;
  const code = latestState.pane_codes?.[latestState.focused_pane || 0];
  if (!code) return showLog("当前窗口无合约", true);
  if (Date.now() - flattenInFlight < 150) return; // 仅防连击
  flattenInFlight = Date.now();
  const btn = el("flatten-btn");
  btn.classList.add("pressed");
  flattenWithConfirm(code).finally(() => btn.classList.remove("pressed"));
}

function quickMarketOrder() {
  if (!latestState) return;
  const code = latestState.pane_codes?.[latestState.focused_pane || 0];
  if (!code) return showLog("当前窗口无合约", true);
  if (ticketSide === "SELL" && sellBlocked(code)) return showLog(sellBlocked(code), true);
  if (riskBlocked(ticketSide)) return;
  const qty = orderQty(code, ticketSide);
  const env = (latestState.trd_env || "SIMULATE").toUpperCase();
  if (env === "REAL" && !window.confirm(`确认在【实盘账户】市价 ${ticketSide} ${qty} 张 ${code}？`)) return;
  showLog(`⚡ 市价单已发出: ${ticketSide} ${qty} ${formatShortOptionName(code)}...`);
  aoPost("/api/place_order", { code, side: ticketSide, qty, price_mode: ticketSide === "BUY" ? "AGGRESSIVE_BUY" : "AGGRESSIVE_SELL", order_type: "MARKET" }, code, ticketSide, "MARKET", qty);
}

// ---------- 预览单 (本地草稿) 的关闭与唤回 ----------
const draftDismissed = new Set(); // 已关闭预览的合约
const focusedCode = () => latestState.pane_codes?.[latestState.focused_pane || 0] || "";

function dismissDraft(code) {
  draftDismissed.add(code);
  if (dragSession?.kind === "draft-handle") dragSession = null;
  renderAllOverlays();
}

function reviveDraft(code = focusedCode()) {
  if (draftDismissed.delete(code)) renderAllOverlays();
}

function disableTicketExit(role) {
  el(`${role}-enabled-chk`).checked = false;
  markExitsEdited();
  refreshTicketCalculations();
}

// 松手后、后端返回前的价位: dragId → { price }；返回后删除，以后端状态为准 (失败即回滚)
const pendingPrice = {};
const livePrice = (dragId, fallback) => (dragSession?.dragId === dragId ? dragSession.currentPrice : pendingPrice[dragId]?.price ?? fallback);

// 成交后挂出的 TP/SL 价位 (未配置返回 0)
function bracketPrice(order, role, entryPrice) {
  const br = latestState.entry_brackets?.[order.order_id] || {};
  const pct = Number(br[`${role}_pct`] || 0);
  const set = Number(br[`${role}_price`] || 0);
  return set > 0 ? set : pct > 0 ? roundOptionPrice(order.code, entryPrice * (role === "sl" ? 1 - pct : 1 + pct)) : 0;
}

// 挂单附带的 TP1 / TP2 张数与名称
function bracketSplit(order) {
  const br = latestState.entry_brackets?.[order.order_id] || {};
  const [t1, t2] = splitTpQty(order.qty, Number(br.tp1_ratio || 100), Number(br.tp2_price || 0) > 0 || Number(br.tp2_pct || 0) > 0);
  return { tp: t1, tp2: t2, sl: order.qty, name: { tp: t2 ? "TP1" : "TP", tp2: "TP2 Runner", sl: "SL" } };
}
const tpName = (o) => ((o.remark || "").includes("DESK_TP2") ? "TP2 Runner" : (o.remark || "").includes("DESK_TP1") ? "TP1" : "TP");

// 止损可否移至成本价: 返回保本价，不可移动时返回 0
function bePrice(code) {
  const st = latestState.local_stops?.[code];
  const be = Number(st?.be_price || 0);
  return be > 0 && Number(st.trigger) < be ? be : 0;
}
const beTitle = (code, be, pos) => `移至含费保本 $${be.toFixed(2)} (含往返费 $${legFee(code, pos?.qty || 1, pos?.cost_price || be, pos?.qty || 1, be).fee.toFixed(2)})`;
const moveToBe = (code) => apiPost("/api/sl_breakeven", { code });
const trailTag = (code) => { const pct = Number(latestState.local_stops?.[code]?.trail_pct || 0); return pct > 0 ? ` · 追踪 ${pct}%` : ""; };

// 收集某合约在图表上需要绘制的所有交易线 (含拖拽中的实时价位)
function collectTradeLines(code) {
  const lines = [];
  const pos = (latestState.positions || []).find((p) => p.code === code && p.qty > 0 && p.side !== "SHORT");
  const orders = (latestState.orders || []).filter((o) => o.code === code);
  const q = latestState.quotes?.[code] || {};

  // 持仓线: 左侧「×」一键市价平仓
  if (pos && pos.cost_price > 0) {
    const mark = Number(q.mid || q.last || pos.nominal_price || pos.cost_price);
    lines.push({
      kind: "pos", code, handles: [], cssClass: "pos", price: pos.cost_price,
      label: `LONG ${pos.qty} ${formatPnlText(mark, pos.cost_price, pos.qty)}`,
      leftClose: { text: "×", title: "立即市价卖出平仓并撤销该合约挂单", onClick: () => flattenWithConfirm(code) },
    });
  }

  let posHasTp = false;
  let posHasSl = false;
  for (const ord of orders) {
    if (ord.local && (!pos || closing(code))) continue;
    const isStop = ord.order_type.includes("STOP");
    const basePrice = isStop && ord.aux_price > 0 ? ord.aux_price
      : ord.order_type === "MARKET" ? (marketOrderRef(ord) || lastBarClose(code)) : ord.price;
    const dragId = `ord:${ord.order_id}`;
    const price = livePrice(dragId, basePrice);
    if (!(price > 0)) continue;

    if (ord.trd_side === "SELL" && pos) {
      const role = isStop || basePrice < pos.cost_price ? "sl" : "tp";
      if (role === "tp") posHasTp = true; else posHasSl = true;
      const name = role === "tp" ? tpName(ord) : "SL";
      const ownStop = ord.local || (isStop && latestState.local_stops?.[code]?.broker_oid === ord.order_id);
      const be = ownStop ? bePrice(code) : 0;
      lines.push({
        kind: "order", cssClass: role + (name === "TP2 Runner" ? " tp2" : ""), price, dragId, orderId: ord.order_id, code, role,
        label: `${exitLabel(name, price, pos.cost_price, ord.qty, false, code, pos.qty)} · ${ord.qty}张${ord.local ? ` 本地止损${trailTag(code)}` : isStop ? " STP" : ord.order_type === "MARKET" ? " MKT" : " LMT"}`,
        tip: exitTip(price, pos.cost_price, ord.qty, code, pos.qty), rr: { role, entry: pos.cost_price, qty: ord.qty },
        extra: be ? { text: "BE", title: beTitle(code, be, pos), onClick: () => moveToBe(code) } : null,
        close: { text: "−", title: `撤销此${role === "tp" ? "止盈" : "止损"}单`, onClick: () => {
          if (role === "sl") hiddenHandles.add(`${code}|pos|sl`); // 主动撤销 SL 后不再自动重新启用
          return apiPost("/api/cancel_order", { order_id: ord.order_id });
        } },
      });
      continue;
    }

    // 入场挂单 (BUY) 及其 TP/SL 抓手
    lines.push({
      kind: "order", cssClass: ord.trd_side === "SELL" ? "tp" : "entry", price, dragId, orderId: ord.order_id, code,
      label: ord.order_type === "MARKET"
        ? `${ord.trd_side} ${ord.qty} MKT @ ${price.toFixed(2)}`
        : dragSession?.dragId === dragId && dragSession.moved
          ? `${ord.trd_side} ${ord.qty} ${isStop ? "STP" : "LMT"}: ${Number(basePrice).toFixed(2)} → ${price.toFixed(2)} (${price - basePrice >= 0 ? "+" : ""}${(price - basePrice).toFixed(2)})`
          : `${ord.trd_side} ${ord.qty} ${isStop ? "STP" : "LMT"} @ ${price.toFixed(2)}${pendingPrice[dragId] ? " · 改单中..." : ""}`,
      close: { text: "×", title: "撤销此挂单", onClick: () => apiPost("/api/cancel_order", { order_id: ord.order_id }) },
    });
    if (ord.trd_side !== "BUY") continue;
    const entry = lines[lines.length - 1];
    entry.handles = [];
    const split = bracketSplit(ord);
    for (const role of ["tp", "tp2", "sl"]) {
      const p0 = bracketPrice(ord, role, price);
      // TP2 只在 TP1 已设且至少 2 张时提供；张数归零时不画线
      if (role === "tp2" && (p0 > 0 ? !split.tp2 : ord.qty < 2 || !(bracketPrice(ord, "tp", price) > 0))) continue;
      const active = p0 > 0;
      const hDragId = `ent:${ord.order_id}:${role}`;
      if (!active) {
        entry.handles.push(role);
        if (!livePrice(hDragId, 0)) continue;
      }
      const hp = livePrice(hDragId, p0);
      lines.push({
        kind: "entry-handle", cssClass: `${role === "tp2" ? "tp tp2" : role} handle${active ? "" : " proposal"}`, price: hp, dragId: hDragId,
        orderId: ord.order_id, code, role, active, rr: { role, entry: price, qty: split[role] || ord.qty }, tip: exitTip(hp, price, split[role] || ord.qty, code, ord.qty),
        label: `${exitLabel(split.name[role], hp, price, split[role] || ord.qty, !active, code, ord.qty)}${split.tp2 ? ` · ${split[role]}张` : ""}${active ? " · 成交后挂出" : ""}`,
        close: {
          text: "−",
          title: "取消入场单附带的此保护单",
          onClick: () => apiPost("/api/update_entry_bracket", { order_id: ord.order_id, [role + "_price"]: 0 }),
        },
      });
    }
  }

  // 下单前预览: 无持仓、无挂单时，按右侧下单面板绘制入场线与 TP/SL (与 Exits 预览严格一致)
  if (!pos && orders.length === 0 && code === focusedCode() && !draftDismissed.has(code)
    && !(ticketSide === "SELL" && sellBlocked(code))) {
    const eff0 = ticketEffPrice(code);
    if (eff0 > 0) {
      const qty = Math.max(1, parseInt(el("qty-input").value, 10) || 1);
      const isMkt = ticketOrderType === "MARKET";
      const entryDragId = `draft:${code}:entry`;
      const eff = isMkt ? eff0 : livePrice(entryDragId, eff0);
      const exNow = ticketSide === "BUY" ? computeExitPrices(eff, code, qty) : null;
      const bad = !isMkt && exNow && ((exNow.tpPrice > 0 && eff >= exNow.tpPrice) || (exNow.slPrice > 0 && eff <= exNow.slPrice));
      lines.push({
        kind: "draft-entry", cssClass: `entry proposal${ticketSide === "SELL" ? " sell-side" : ""}${bad ? " invalid" : ""}`, price: eff,
        dragId: isMkt ? "" : entryDragId, code, role: "entry",
        dismiss: { title: "关闭预览 (Esc)；调整右侧下单面板可重新显示", onClick: () => dismissDraft(code) },
        label: isMkt ? `预览 ${ticketSide} ${qty} MARKET 市价参考 ${eff.toFixed(2)}`
          : `预览 ${ticketSide} ${qty} ${ticketOrderType === "STOP" ? "STOP" : "LIMIT"} @ ${eff.toFixed(2)} · 成本 $${Math.round(eff * qty * 100).toLocaleString()}${bad ? " · 价格越界" : ""}`,
      });
      if (ticketSide === "BUY") {
        const ex = exNow;
        for (const [role, name, p0, n] of [["tp", ex.tp2Qty ? "TP1" : "TP", ex.tpPrice, ex.tp1Qty], ["tp2", "TP2 Runner", ex.tp2Price, ex.tp2Qty], ["sl", "SL", ex.slPrice, qty]]) {
          if (!(p0 > 0) || !n) continue;
          const dragId = `draft:${code}:${role}`;
          const hp = livePrice(dragId, p0);
          lines.push({
            kind: "draft-handle", cssClass: `${role === "tp2" ? "tp" : role} handle proposal`, price: hp, dragId, code, role,
            dismiss: { title: `关闭右侧 Exits 的 ${name} 开关`, onClick: () => disableTicketExit(role) },
            tip: exitTip(hp, eff, n, code, qty), rr: { role, entry: eff, qty: n },
            label: `${exitLabel(name, hp, eff, n, true, code, qty)}${ex.tp2Qty ? ` · ${n}张` : ""} · ${draftTag()}`,
          });
        }
      }
    }
  }

  if (pos?.cost_price > 0 && !closing(code)) {
    for (const role of ["tp", "tp2", "sl"]) {
      // 已有止盈且仍有未覆盖的张数时，可再拖出一笔 TP2
      if (role === "tp2" ? !posHasTp || sellableQty(code) < 1 : role === "tp" ? posHasTp : posHasSl) continue;
      lines[0].handles.push(role);
      const dragId = 'pos:' + code + ':' + role;
      const price = livePrice(dragId, 0);
      if (!price) continue;
      lines.push({kind: "preview", cssClass: role === "tp2" ? "tp tp2" : role, price, code,
        label: exitLabel(role.toUpperCase(), price, pos.cost_price, role === "tp2" ? sellableQty(code) : pos.qty, false, code, pos.qty)});
    }
  }
  applyRrGuard(lines);
  return lines;
}

// R:R < 1.0 警示: 整体加权预估 Risk/Reward = Σ(TP-Entry)×张数 / (Entry-SL)×张数；拉低 TP 时 TP 胶囊变琥珀并标注 ⚠ R:R
function rrOf(lines) {
  const legs = lines.filter((l) => l.rr && l.price > 0);
  const sl = legs.find((l) => l.rr.role === "sl"), tps = legs.filter((l) => l.rr.role === "tp" || l.rr.role === "tp2");
  if (!sl || !tps.length) return null;
  const entry = sl.rr.entry, risk = (entry - sl.price) * sl.rr.qty;
  const reward = tps.reduce((a, l) => a + (l.price - entry) * l.rr.qty, 0);
  return risk > 0 && reward > 0 ? reward / risk : null;
}
function applyRrGuard(lines) {
  const rr = rrOf(lines);
  if (rr === null || rr >= 1) return;
  for (const l of lines) {
    if (l.rr && (l.rr.role === "tp")) { l.cssClass += " rr-warn"; l.label += ` · ⚠ R:R ${rr.toFixed(2)}`; }
  }
}

function renderAllOverlays() {
  const vc = latestState.view_count || 1;
  for (let i = 0; i < vc; i++) renderPaneOverlay(i);
}

function renderPaneOverlay(paneIdx) {
  const pane = panes[paneIdx];
  const overlay = el(`pane-overlay-${paneIdx}`);
  if (!pane || !overlay || !pane.candleSeries || !latestState) return;

  const code = latestState.pane_codes?.[paneIdx] || "";
  if (overlay.contains(pressedAction)) return;
  overlay.innerHTML = "";
  if (!code) return;

  for (const hp of horizontalLinesMap[code] || []) {
    const y = pane.candleSeries.priceToCoordinate(hp);
    if (y === null || y < 0) continue;
    overlay.appendChild(
      buildLineElement({
        paneIdx, cssClass: "hline", y, label: `LEVEL ${hp.toFixed(2)}`,
        close: {
          text: "×", title: "删除此水平线",
          onClick: () => {
            horizontalLinesMap[code] = (horizontalLinesMap[code] || []).filter((v) => v !== hp);
            renderPaneOverlay(paneIdx);
          },
        },
      })
    );
  }

  // 超出当前价格范围的可拖动线贴在主图上 / 下边缘 (多条依次错开)，保证始终看得到、拖得动
  const [top, bottom] = pane.chart.plotRange();
  const drawn = collectTradeLines(code).map((line) => ({ line, y: pane.candleSeries.priceToCoordinate(line.price) })).filter((d) => d.y !== null);
  const loose = drawn.filter((d) => d.line.dragId && d.line.dragId !== dragSession?.dragId);
  loose.filter((d) => d.y < top).sort((a, b) => a.y - b.y).forEach((d, i) => { d.y = top + 14 + i * 25; d.edge = "up"; });
  loose.filter((d) => d.y > bottom && !d.edge).sort((a, b) => b.y - a.y).forEach((d, i) => { d.y = bottom - 14 - i * 25; d.edge = "down"; });
  for (const { line, y, edge } of drawn) overlay.appendChild(buildLineElement({ paneIdx, y, edge, ...line }));

  renderDealMarkers(paneIdx, overlay);
}

let pressedAction = null;
window.addEventListener("mouseup", () => { pressedAction = null; }, true);
window.addEventListener("blur", () => {
  pressedAction = null;
  if (dragSession) { dragSession = null; renderAllOverlays(); }
});

function buildLineElement({ paneIdx, cssClass, y, edge, price, label, tip, dragId, kind, orderId, code, role, active, close, leftClose, extra, dismiss, handles = [] }) {
  const row = document.createElement("div");
  row.className = "chart-line-row " + cssClass + (edge ? " at-edge" : "");
  row.style.top = y + "px";
  const moving = dragId && dragSession?.dragId === dragId;
  const tag = document.createElement("div");
  tag.className = "line-tag " + cssClass + (moving ? " dragging" : "");
  const actions = document.createElement("div");
  actions.className = "line-actions";
  tag.append(actions);
  function button(text, title, type) {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "line-action " + type;
    b.title = title;
    b.textContent = text;
    b.addEventListener("pointerdown", e => e.stopPropagation());
    b.addEventListener("mousedown", e => { e.stopPropagation(); e.preventDefault(); });
    actions.append(b);
    return b;
  }
  for (const [action, cls] of [[extra, "be"], [close || leftClose, "remove"]]) {
    if (!action) continue;
    const b = button(action.text, action.title, cls);
    b.addEventListener("mousedown", e => { if (!e.button) pressedAction = b; });
    b.addEventListener("click", async e => {
      e.stopPropagation();
      b.disabled = true;
      b.textContent = "…";
      try {
        const result = await action.onClick();
        if (result?.ok && kind === "order") await apiPost("/api/sync");
      } finally { renderPaneOverlay(paneIdx); }
    });
  }
  function start(e, id, type, side) {
    if (e.button || dragSession) return;
    e.preventDefault();
    e.stopPropagation();
    if (latestState.focused_pane !== paneIdx) {
      // 拖动非焦点窗格的线时切换焦点，使右侧挂单区显示同一合约
      latestState.focused_pane = paneIdx;
      applyState(latestState);
      apiPost("/api/set_layout", { focused_pane: paneIdx });
    }
    dragSession = { paneIdx, dragId:id, kind:type, orderId, code, role:side, active,
      startPrice:price, currentPrice:price, moved:false, passed:false, startY:e.clientY, y,
      origInput: el("ticket-price-input").value, origAuto: ticketPriceAutoSync };
    draggingLineType = type;
    draggingOrderId = orderId || "";
    if (type === "draft-entry") ticketPriceAutoSync = false;
  }
  for (const side of handles) {
    button("⋮⋮ " + side.toUpperCase(), "上下拖动创建保护", "grip " + (side === "tp2" ? "tp" : side))
      .addEventListener("mousedown", e => kind === "pos"
        ? start(e, "pos:" + code + ":" + side, "pos-handle", side)
        : start(e, "ent:" + orderId + ":" + side, "entry-handle", side));
  }
  const body = document.createElement("div");
  body.className = "tag-drag-body";
  body.textContent = (edge ? (edge === "up" ? "▲ " : "▼ ") : "") + label + (moving ? " Δ" + (price - dragSession.startPrice).toFixed(2) : "");
  if (dragId) {
    const begin = e => start(e, dragId, kind, role);
    button("⋮⋮", "上下拖动改价", "grip").addEventListener("mousedown", begin);
    body.addEventListener("mousedown", begin);
    row.addEventListener("mousedown", (e) => { if (e.target === row) begin(e); });
    body.style.cursor = "ns-resize";
    row.classList.add("draggable");
    tag.classList.add("draggable");
  }
  tag.append(body);
  if (tip) tag.title = tip;
  if (dismiss) {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "line-dismiss";
    b.title = dismiss.title;
    b.textContent = "×";
    b.addEventListener("mousedown", (e) => {
      e.stopPropagation(); // 不触发拖拽
      e.preventDefault();
      if (!e.button) pressedAction = b;
    });
    b.addEventListener("click", (e) => { e.stopPropagation(); dismiss.onClick(); });
    tag.append(b);
  }
  row.append(tag);
  if (price > 0) {
    const badge = document.createElement("span");
    badge.className = "line-price";
    badge.textContent = price.toFixed(2);
    row.append(badge);
  }
  if (kind === "preview") row.classList.add("exit-preview");
  return row;
}

window.addEventListener("mousemove", (e) => {
  if (!dragSession) return;
  const pane = panes[dragSession.paneIdx];
  if (!pane || !pane.candleSeries) return;
  if (!dragSession.passed) {
    if (Math.abs(e.clientY - dragSession.startY) < DRAG_THRESHOLD_PX) return; // 3px 死区: 视为点击
    dragSession.passed = true;
  }
  const rect = el(`pane-wrap-${dragSession.paneIdx}`).getBoundingClientRect();
  const relY = Math.max(5, Math.min(rect.height - 24, dragSession.y + e.clientY - dragSession.startY));
  const price = pane.candleSeries.coordinateToPrice(relY);
  if (price !== null && price > 0) {
    const next = roundOptionPrice(dragSession.code || latestState.pane_codes?.[dragSession.paneIdx] || "", price);
    if (next !== dragSession.currentPrice) {
      dragSession.currentPrice = next;
      dragSession.moved = true;
      if (dragSession.kind === "draft-entry") {
        el("ticket-price-input").value = next.toFixed(2);
        refreshTicketCalculations();
      }
      renderAllOverlays();
      renderWorkingOrders(); // 挂单区实时预览
    }
  }
});

function endDrag() {
  dragSession = null;
  draggingLineType = "";
  draggingOrderId = "";
}

// 取消拖拽: 线条、右侧 Price 输入框一并还原
function cancelDrag(note = "") {
  const s = dragSession;
  if (!s) return;
  if (s.kind === "draft-entry") {
    el("ticket-price-input").value = s.origInput;
    ticketPriceAutoSync = s.origAuto;
    refreshTicketCalculations();
  }
  endDrag();
  renderAllOverlays();
  renderWorkingOrders();
  if (note) paneMsg(s.paneIdx, note, "error");
}

window.addEventListener("keydown", (e) => {
  if (e.key !== "Escape" || !dragSession) return;
  e.stopImmediatePropagation();
  e.preventDefault();
  cancelDrag();
}, true);

// 入场单拖到成交后挂出的 TP / SL 之外属于越界
function entryBounds(orderId) {
  const br = latestState.entry_brackets?.[orderId] || {};
  const tps = [br.tp_price, br.tp2_price].map(Number).filter((v) => v > 0);
  const sl = Number(br.sl_price || 0);
  return { tp: tps.length ? Math.min(...tps) : 0, sl };
}

window.addEventListener("mouseup", async (e) => {
  if (!dragSession) return;
  const s = dragSession;
  const wrap = el(`pane-wrap-${s.paneIdx}`).getBoundingClientRect();
  const outside = e.clientX < wrap.left || e.clientX > wrap.right || e.clientY < wrap.top || e.clientY > wrap.bottom;
  if (s.moved && outside && (s.kind === "order" || s.kind === "draft-entry")) return cancelDrag(); // 拖出画布 = 取消
  endDrag();
  const price = Number(s.currentPrice);
  if (s.kind === "draft-entry") {
    // 预览入场价: 纯本地。绝对价 TP/SL 被拖越界时钳制在合法范围内
    if (s.moved && price > 0) {
      const code = s.code, qty = Math.max(1, parseInt(el("qty-input").value, 10) || 1);
      const ex = ticketSide === "BUY" ? computeExitPrices(price, code, qty) : null;
      let fixed = price;
      const step = getTickSize(code, price);
      if (ex?.tpPrice > 0 && fixed >= ex.tpPrice) fixed = roundOptionPrice(code, ex.tpPrice - step);
      if (ex?.slPrice > 0 && fixed <= ex.slPrice) fixed = roundOptionPrice(code, ex.slPrice + step);
      el("ticket-price-input").value = fixed.toFixed(2);
      ticketPriceAutoSync = false;
      if (fixed !== price) paneMsg(s.paneIdx, `价格越界，已钳制到 ${fixed.toFixed(2)}`, "error");
    }
    refreshTicketCalculations();
    renderAllOverlays();
    return;
  }
  if (s.kind === "order" && s.moved && price > 0 && price !== s.startPrice) {
    const ord = (latestState.orders || []).find((o) => o.order_id === s.orderId);
    if (ord?.trd_side === "BUY") {
      const { tp, sl } = entryBounds(s.orderId);
      if ((tp > 0 && price >= tp) || (sl > 0 && price <= sl)) {
        renderAllOverlays();
        renderWorkingOrders();
        return paneMsg(s.paneIdx, `✕ 新限价 ${price.toFixed(2)} 越过成交后挂出的${tp > 0 && price >= tp ? ` TP ${tp.toFixed(2)}` : ` SL ${sl.toFixed(2)}`}，已回弹到 ${s.startPrice.toFixed(2)}`, "error");
      }
    }
  }
  if (!s.moved || !(price > 0) || price === s.startPrice || latestState.pane_codes?.[s.paneIdx] !== s.code) {
    renderAllOverlays();
    renderWorkingOrders();
    return;
  }
  if (s.kind === "draft-handle") {
    // 预览抓手 → 写回右侧 Exits (切为价格模式)，图表与面板保持一致
    el(`${s.role}-mode-select`).value = "PRICE";
    el(`${s.role}-val-input`).value = price.toFixed(2);
    markExitsEdited();
    return refreshTicketCalculations();
  }
  if (s.kind === "order" && s.role === "sl" && GS().no_widen && price < s.startPrice - 1e-9 && longPosition(s.code)) {
    renderAllOverlays();
    renderWorkingOrders();
    showLog("🛡 纪律锁已开启：禁止向下拉宽止损，严防扛单", true);
    return paneMsg(s.paneIdx, "🛡 纪律锁已开启：禁止向下拉宽止损，严防扛单", "error");
  }
  if (s.kind === "order") {
    // 已存在的挂单 / 保护单 / 本地止损 → 改价
    await commitDrag(s, price, "/api/modify_order", { order_id: s.orderId, new_price: price });
  } else if (s.kind === "entry-handle") {
    // 入场单附带的 TP/SL → 更新成交后自动挂出的价位
    await commitDrag(s, price, "/api/update_entry_bracket", { order_id: s.orderId, [`${s.role}_price`]: price });
  } else if (s.kind === "pos-handle") {
    // 持仓建议抓手 → 挂出真实保护单 (TP 限价 / SL 止损)
    if (closing(s.code) || !longPosition(s.code)) return renderAllOverlays();
    await commitDrag(s, price, "/api/place_bracket", { code: s.code, [`${s.role}_price`]: price });
  }
});

// 先按新价位显示，后端返回后改用其返回的状态；失败时自然回滚到原价位
async function commitDrag(s, price, url, payload) {
  const mark = { price };
  pendingPrice[s.dragId] = mark;
  renderAllOverlays();
  renderWorkingOrders();
  const res = await apiPost(url, payload);
  if (pendingPrice[s.dragId] === mark) delete pendingPrice[s.dragId];
  if (!res.ok) paneMsg(s.paneIdx, `✕ ${res.error || "修改失败"}，已恢复原价位`, "error");
  else if (url === "/api/modify_order") showLog(`改单成功: ${s.code.replace("US.", "")} ${s.startPrice.toFixed(2)} → ${price.toFixed(2)}`);
  renderAllOverlays();
  renderWorkingOrders();
}

// ---------- 历史成交箭头 ----------
let dealPopupPinned = false;

function dealsForCode(code) {
  return (latestState.deals || []).filter((d) => d.code === code && d.time > 0 && d.price > 0);
}

// 逐笔回放今日成交，按移动平均成本估算每笔平仓盈亏 (未计手续费)。
// 今日之前已有的持仓以券商成本价代入；成本未知时不给出估算
function estimateDealPnl(code) {
  const deals = dealsForCode(code);
  const pos = (latestState.positions || []).find((p) => p.code === code);
  const mult = /\d{6}[CP]\d+$/.test(code) ? 100 : 1;
  const signed = (d) => (d.side === "BUY" ? 1 : -1) * Number(d.qty || 0);
  let held = Number(pos?.qty || 0) - deals.reduce((sum, d) => sum + signed(d), 0);
  let cost = held !== 0 && Number(pos?.cost_price) > 0 ? Number(pos.cost_price) : null;
  const out = new Map();
  for (const d of deals) {
    const dq = signed(d);
    const px = Number(d.price);
    if (held * dq < 0) {
      const closed = Math.min(Math.abs(held), Math.abs(dq));
      if (cost !== null) out.set(d.id, (px - cost) * closed * Math.sign(held) * mult);
      if (Math.abs(dq) > Math.abs(held)) cost = px; // 反手部分按成交价重新建仓
    } else if (held === 0) {
      cost = px;
    } else if (cost !== null) {
      cost = (cost * Math.abs(held) + px * Math.abs(dq)) / Math.abs(held + dq);
    }
    held += dq;
  }
  return out;
}

function renderDealMarkers(paneIdx, overlay) {
  if (!ctCfg.showExec) return;
  const pane = panes[paneIdx];
  const code = latestState.pane_codes?.[paneIdx] || "";
  const deals = dealsForCode(code);
  if (!deals.length) return;

  // 同一根 K 线 + 同方向的成交合并为一个箭头
  const groups = new Map();
  for (const d of deals) {
    const pos = pane.chart.xForTime(d.time);
    if (!pos) continue;
    const key = `${pos.idx}|${d.side}`;
    if (!groups.has(key)) groups.set(key, { x: pos.x, idx: pos.idx, side: d.side, deals: [] });
    groups.get(key).deals.push(d);
  }

  for (const g of groups.values()) {
    const isBuy = g.side === "BUY";
    const y = pane.chart.execMarkerY(g.idx, isBuy);
    if (y === null) continue;
    const badge = document.createElement("div");
    badge.className = `deal-marker ${isBuy ? "buy" : "sell"}`;
    badge.style.left = `${g.x}px`;
    badge.style.top = `${y}px`;
    badge.innerHTML = `<svg viewBox="0 0 14 17" width="14" height="17"><path d="M7 1 L13 8 H9.5 V16 H4.5 V8 H1 Z"/></svg>${g.deals.length > 1 ? `<sub>${g.deals.length}</sub>` : ""}`;
    badge.addEventListener("mousedown", (e) => e.stopPropagation());
    badge.addEventListener("mouseenter", () => {
      if (!dealPopupPinned) showDealPopup(g.deals, badge);
    });
    badge.addEventListener("mouseleave", () => {
      if (!dealPopupPinned) hideDealPopup();
    });
    badge.addEventListener("click", (e) => {
      e.stopPropagation();
      dealPopupPinned = true;
      showDealPopup(g.deals, badge);
    });
    overlay.appendChild(badge);
  }
}

// 一笔卖出成交的往返手续费: 该委托费用按张数分摊 + 同合约买单每张均摊费 × 张数；优先用已复验的实扣
function dealFeeInfo(d) {
  const ledger = latestState.risk?.deal_fees || {};
  const e = ledger[d.order_id];
  let sellFee, src;
  const real = curTrdEnv().toUpperCase() === "REAL";
  const srcOf = (x) => (x.verified ? "API 实扣" : real && x.source !== "ESTIMATED" ? "API 结算中..." : "预估");
  if (e && e.qty > 0) { sellFee = e.fee * (Number(d.qty) / e.qty); src = srcOf(e); }
  else if (real) { sellFee = 0; src = "API 结算中..."; }  // 实盘不用本地预估冒充账单
  else { sellFee = calcOrderFee("SELL", d.qty, d.price, d.code).total; src = "预估"; }
  if (d.side !== "SELL") return { fee: sellFee, src };
  const buys = Object.values(ledger).filter((x) => x.code === d.code && x.side === "BUY" && x.qty > 0);
  const bq = buys.reduce((a, x) => a + x.qty, 0), bf = buys.reduce((a, x) => a + x.fee, 0);
  const buyPer = bq > 0 ? bf / bq : real ? 0 : calcOrderFee("BUY", 1, d.price, d.code).total;
  return { fee: sellFee + buyPer * Number(d.qty), src: buys.length && !buys.every((x) => x.verified) ? (real ? "API 结算中..." : "预估") : src };
}

function showDealPopup(deals, anchor) {
  let pop = el("deal-popup");
  if (!pop) {
    pop = document.createElement("div");
    pop.id = "deal-popup";
    pop.className = "deal-popup hidden";
    pop.addEventListener("mousedown", (e) => e.stopPropagation());
    pop.addEventListener("click", (e) => e.stopPropagation());
    document.body.appendChild(pop);
  }
  const pnls = estimateDealPnl(deals[0].code);
  const typeText = (d) => {
    const o = (latestState.orders_all || []).find((x) => x.order_id === d.order_id);
    return o ? ORDER_TYPE_TEXT[o.order_type] || o.order_type : "--";
  };
  pop.innerHTML = `
    <div class="deal-popup-head"><span>${formatShortOptionName(deals[0].code)} 成交</span><button type="button" class="deal-popup-close" title="关闭">✕</button></div>
    ${deals.map((d) => {
      const isBuy = d.side === "BUY";
      const pnl = pnls.get(d.id);
      return `
      <div class="deal-popup-item">
        <div class="dp-row"><span>${isBuy ? "买入" : "卖出"}</span><strong class="${isBuy ? "dp-buy" : "dp-sell"}">${Number(d.qty)} 张 @ ${Number(d.price).toFixed(2)}</strong></div>
        <div class="dp-row"><span>时间</span><strong>${d.time_str || ""}</strong></div>
        <div class="dp-row"><span>委托类型</span><strong>${typeText(d)}</strong></div>
        ${pnl === undefined ? "" : (() => {
          const fi = dealFeeInfo(d), net = pnl - fi.fee;
          return `<div class="dp-row" title="按今日成交的平均成本估算"><span>毛盈亏</span><strong class="${pnl >= 0 ? "dp-win" : "dp-sell"}">${fmtUsd(pnl)}</strong></div>
        <div class="dp-row" title="卖单费 + 对应买入张数的买单费 (${fi.src})"><span>手续费(${fi.src})</span><strong class="fee-neg">-$${fi.fee.toFixed(2)}</strong></div>
        <div class="dp-row"><span>净收益</span><strong class="${net >= 0 ? "dp-win" : "dp-sell"}">${fmtUsd(net)}</strong></div>`;
        })()}
      </div>`;
    }).join("")}
  `;
  pop.querySelector(".deal-popup-close").addEventListener("click", () => {
    dealPopupPinned = false;
    hideDealPopup();
  });
  pop.classList.remove("hidden");
  const r = anchor.getBoundingClientRect();
  const { width: pw, height: ph } = pop.getBoundingClientRect();
  let left = r.right + 8;
  if (left + pw > window.innerWidth - 8) left = r.left - pw - 8;
  placeFloating(pop, left, r.top - ph / 2);
}

function hideDealPopup() {
  const pop = el("deal-popup");
  if (pop) pop.classList.add("hidden");
}

document.addEventListener("click", () => {
  if (dealPopupPinned) {
    dealPopupPinned = false;
    hideDealPopup();
  }
});

// ================= 4. 右侧 TradingView 风格 Order Ticket 动态计算 =================
function setTicketSide(side) {
  ticketSide = side.toUpperCase();
  el("ticket-sell-box").classList.toggle("active", ticketSide === "SELL");
  el("ticket-buy-box").classList.toggle("active", ticketSide === "BUY");

  const submitBtn = el("main-submit-btn");
  submitBtn.classList.toggle("buy", ticketSide === "BUY");
  submitBtn.classList.toggle("sell", ticketSide === "SELL");
  refreshTicketCalculations();
}

function setTicketOrderType(otype) {
  ticketOrderType = otype.toUpperCase();
  if (typeof updateLottoMktHint === "function") updateLottoMktHint();
  document.querySelectorAll("#order-type-tabs .tv-tab").forEach((tab) => {
    tab.classList.toggle("active", tab.dataset.otype === ticketOrderType);
  });

  const priceBlock = el("price-field-block");
  const priceLabel = el("price-field-label");
  if (ticketOrderType === "MARKET") {
    priceBlock.style.opacity = "0.45";
    el("ticket-price-input").disabled = true;
    priceLabel.textContent = "Market Price (市价)";
  } else if (ticketOrderType === "STOP") {
    priceBlock.style.opacity = "1";
    el("ticket-price-input").disabled = false;
    priceLabel.textContent = "Stop Trigger Price";
  } else {
    priceBlock.style.opacity = "1";
    el("ticket-price-input").disabled = false;
    priceLabel.textContent = "Limit Price";
  }
  refreshTicketCalculations();
}

function computeExitPrices(entryPrice, code, qty = ticketQty()) {
  const on = (role) => el(`${role}-enabled-chk`).checked;
  const step = getTickSize(code, entryPrice);
  const priceOf = (role) => {
    const raw = Number(el(`${role}-val-input`).value || 0);
    const mode = el(`${role}-mode-select`).value;
    if (!(raw > 0) || !(entryPrice > 0)) return 0;
    const sign = role === "sl" ? -1 : 1;
    const p = mode === "PCT" ? entryPrice * (1 + (sign * raw) / 100) : mode === "TICKS" ? entryPrice + sign * raw * step : raw;
    return roundOptionPrice(code, Math.max(0.01, p));
  };
  const tpOn = on("tp"), slOn = on("sl"), tp2On = tpOn && on("tp2");
  const ratio = Math.round(clampNum(el("tp1-ratio-input").value, 1, 100, 80));
  const tp2Price = tp2On ? priceOf("tp2") : 0;
  const [tp1Qty, tp2Qty] = splitTpQty(qty, ratio, tp2Price > 0);
  return { tpOn, slOn, tp2On, ratio, tp1Qty, tp2Qty, tpPrice: tpOn ? priceOf("tp") : 0, tp2Price, slPrice: slOn ? priceOf("sl") : 0 };
}

// 附带到委托 / 持仓保护请求中的 TP1 / TP2 参数 (张数由后端按实际成交数量拆分)
const tpPayload = (ex) => ({ tp_price: ex.tpOn ? ex.tpPrice : 0, tp2_price: ex.tp2Price, tp1_ratio: ex.ratio });

function refreshTicketCalculations() {
  const fp = latestState?.focused_pane || 0;
  const code = latestState?.pane_codes?.[fp] || "";
  const q = latestState?.quotes?.[code] || {};
  const bid = Number(q.bid || 0);
  const ask = Number(q.ask || 0);
  const mid = Number(q.mid || 0);
  const last = Number(q.last || 0);

  const refMarket = ticketSide === "BUY" ? (ask || mid || last) : (bid || mid || last);
  if (ticketPriceAutoSync && refMarket > 0) {
    el("ticket-price-input").value = roundOptionPrice(code, refMarket).toFixed(2);
  }

  const effPrice = ticketEffPrice(code);
  const qty = orderQty(code, ticketSide);
  const step = getTickSize(code, effPrice || 1);

  el("tick-value-tag").textContent = `$${(step * 100).toFixed(2)} USD`;

  const anchor = ticketSide === "BUY" ? (ask || mid) : (bid || mid);
  const anchorName = ticketSide === "BUY" ? "Ask" : "Bid";
  if (anchor > 0 && effPrice > 0) {
    const diffTicks = Math.round((effPrice - anchor) / step);
    const sign = diffTicks >= 0 ? "+" : "";
    el("price-offset-label").textContent = `${anchorName} ${sign}${diffTicks}`;
    el("price-ticks-tag").textContent = `${sign}${diffTicks} ticks`;
  } else {
    el("price-offset-label").textContent = "--";
    el("price-ticks-tag").textContent = "0 ticks";
  }

  const totalUsd = qty * effPrice * 100;
  el("total-usd-tag").textContent = `$${totalUsd.toFixed(2)} USD`;

  const ex = computeExitPrices(effPrice, code, qty);
  const { tpOn, slOn, tpPrice, slPrice } = ex;
  const lf = (p, n) => legFee(code, qty, effPrice, n, p);
  const tpWarn = { tp: false, tp2: false };
  const tpPreview = (price, n, key) => {
    const l = lf(price, n);
    tpWarn[key] = l.net <= 0;
    el(key === "tp" ? "tp-preview-tag" : "tp2-preview-tag").title = exitTip(price, effPrice, n, code, qty);
    return l.net <= 0 ? `$${price.toFixed(2)} · ⚠ 扣费后净亏 ${usdS(l.net)} (费 $${l.fee.toFixed(2)})` : `$${price.toFixed(2)} · 净 ${usdS(l.net)} (费 $${l.fee.toFixed(2)})`;
  };
  el("tp-preview-tag").textContent = tpOn && tpPrice > 0 && effPrice > 0 ? tpPreview(tpPrice, ex.tp1Qty, "tp") : "未启用";
  el("tp1-alloc-tag").textContent = tpOn ? `${ex.tp1Qty} 张` : "";
  el("tp2-alloc-tag").textContent = ex.tp2Qty ? `剩余 ${ex.tp2Qty} 张` : "";
  el("tp2-item").classList.toggle("idle", !ex.tp2Qty);
  el("tp2-preview-tag").textContent = !ex.tp2On ? "未启用" : ex.tp2Qty ? tpPreview(ex.tp2Price, ex.tp2Qty, "tp2") : ex.ratio >= 100 ? "TP1 已占 100%" : "1 张时全部归 TP1";

  el("tp-preview-tag").classList.toggle("fee-warn", tpWarn.tp);
  el("tp2-preview-tag").classList.toggle("fee-warn", tpWarn.tp2);
  const slLeg = slOn && slPrice > 0 && effPrice > 0 ? lf(slPrice, qty) : null;
  if (slLeg) {
    el("sl-preview-tag").textContent = `$${slPrice.toFixed(2)} · 净 ${usdS(slLeg.net)} (费 $${slLeg.fee.toFixed(2)})`;
    el("sl-preview-tag").title = exitTip(slPrice, effPrice, qty, code, qty);
  } else {
    el("sl-preview-tag").textContent = "未启用";
  }

  // 盈亏比 = 扣费后净收益 / 扣费后净亏损
  if (tpOn && slOn && tpPrice > effPrice && effPrice > slPrice && slLeg) {
    const reward = lf(tpPrice, ex.tp1Qty).net + (ex.tp2Qty ? lf(ex.tp2Price, ex.tp2Qty).net : 0);
    const risk = -slLeg.net;
    el("rr-ratio-tag").textContent = reward <= 0 ? "⚠ 扣费后净亏" : risk > 0 ? (reward / risk).toFixed(2) : "--";
    el("rr-ratio-tag").classList.toggle("fee-warn", reward <= 0);
  } else {
    el("rr-ratio-tag").textContent = "--";
    el("rr-ratio-tag").classList.remove("fee-warn");
  }
  const buyFee = calcOrderFee("BUY", qty, effPrice, code).total;
  let rtFee = buyFee;
  if (tpOn && tpPrice > 0) rtFee = lf(tpPrice, ex.tp1Qty).fee + (ex.tp2Qty ? lf(ex.tp2Price, ex.tp2Qty).fee : 0);
  else if (slLeg) rtFee = slLeg.fee;
  else rtFee = buyFee + calcOrderFee("SELL", qty, effPrice, code).total;
  const rs = ticketSide === "BUY" && slLeg ? riskSizing(effPrice, slPrice, qty) : null;
  const rsRow = el("risk-size-row");
  if (rsRow) {
    const g = GS();
    if (document.activeElement !== el("risk-usd-input")) el("risk-usd-input").value = g.max_risk_usd;
    el("risk-on-chk").checked = Boolean(g.risk_per_trade_on);
    el("risk-fill-btn").classList.toggle("hidden", !rs);
    if (rs) el("risk-fill-btn").textContent = `填入 ${Math.max(0, Math.min(rs.maxQty, 10))} 张`;
    el("risk-fill-btn").dataset.qty = rs ? String(Math.max(1, Math.min(rs.maxQty, 10))) : "";
    el("risk-warn").textContent = rs ? (rs.over ? `⚠ 超风险：${qty} 张最大亏损 $${rs.risk.toFixed(0)} > $${g.max_risk_usd}，安全最大 ${rs.maxQty} 张${g.risk_block ? " · 下单将被拦截" : ""}` : `最大亏损 $${rs.risk.toFixed(0)} · 安全最大 ${rs.maxQty} 张`) : "";
    el("risk-warn").classList.toggle("over", Boolean(rs?.over));
  }
  el("fee-est-line").textContent = effPrice > 0
    ? (ticketSide === "BUY"
      ? `权利金 $${totalUsd.toFixed(2)} + 预估费 $${buyFee.toFixed(2)} · 预估费用(${feeCfg.region}): 买 $${buyFee.toFixed(2)} · 往返约 $${rtFee.toFixed(2)}`
      : `预估费用(${feeCfg.region}): 卖 $${calcOrderFee("SELL", qty, effPrice, code).total.toFixed(2)}`)
    : "";

  const sideLabel = ticketSide === "BUY" ? "Buy" : "Sell";
  const shortSym = formatShortOptionName(code) || "Contract";
  const typeTag = ticketOrderType === "MARKET" ? "MARKET" : (ticketOrderType === "STOP" ? "STOP" : "LIMIT");
  const pricePart = ticketOrderType === "MARKET"
    ? `MARKET (市价参考 ${effPrice > 0 ? effPrice.toFixed(2) : "--"})`
    : `@ ${effPrice.toFixed(2)} ${typeTag}`;

  el("submit-main-txt").textContent = sideLabel;
  el("submit-sub-txt").textContent = `${qty} ${shortSym} ${pricePart}`;
  const noSell = sellBlocked(code);
  el("main-submit-btn").disabled = ticketSide === "SELL" && Boolean(noSell);
  if (ticketSide === "SELL" && noSell) {
    el("submit-main-txt").textContent = "Sell (已禁用)";
    el("submit-sub-txt").textContent = longPosition(code) ? "持仓已被挂单占用" : "无多头持仓 · 禁止卖空";
  }
  el("main-submit-btn").title = ticketSide === "SELL" ? noSell : "";
  updateLottoWarn(code, qty, effPrice);
  try { renderBudget(code, qty, effPrice); } catch (err) { console.error("仓位预算提示失败:", err); }
  if (riskLocked()) renderRiskLock();
  document.querySelectorAll('.quick-scalp-strip [data-side="SELL"]').forEach((b) => {
    b.disabled = Boolean(noSell);
    b.title = noSell;
  });
  renderAllPaneTrade();
  if (latestState && !dragSession) renderAllOverlays();
}

// ================= 5. 全局状态同步与 SSE 接收 =================
function populateWatchlistControls(watchlists) {
  const wl = watchlists && (watchlists.index_etfs?.length || watchlists.stocks?.length)
    ? watchlists
    : FALLBACK_WATCHLIST;

  const quickBox = el("tc-quick-tickers");
  if (quickBox && quickBox.children.length === 0) {
    const allItems = [...(wl.index_etfs || []), ...(wl.stocks || [])];
    quickBox.innerHTML = allItems
      .map((it) => `<button type="button" class="tc-sym-chip" data-code="${it.code}">${it.symbol}</button>`)
      .join("");
    quickBox.querySelectorAll(".tc-sym-chip").forEach((chip) => {
      chip.addEventListener("click", () => loadTChainData(chip.dataset.code));
    });
  }
}

// 合并 SSE 增量 K 线: bars_full 全量替换, bars_tail 按时间替换/追加末尾
function mergeIncomingBars(state) {
  if (!state || !Array.isArray(state.bar_keys)) return;
  const bars = latestState.bars || {};
  for (const [k, series] of Object.entries(state.bars_full || {})) {
    bars[k] = series;
  }
  for (const [k, tail] of Object.entries(state.bars_tail || {})) {
    const series = bars[k];
    if (!series) continue;
    for (const b of tail) {
      const last = series[series.length - 1];
      if (last && last.time === b.time) series[series.length - 1] = b;
      else if (!last || b.time > last.time) series.push(b);
    }
    if (series.length > 1000) series.splice(0, series.length - 1000);
  }
  const keep = new Set(state.bar_keys);
  for (const k of Object.keys(bars)) {
    if (!keep.has(k)) delete bars[k];
  }
  state.bars = bars;
  delete state.bars_full;
  delete state.bars_tail;
  delete state.bar_keys;
}

function paneBars(i) {
  const code = latestState.pane_codes?.[i] || "";
  return latestState.bars?.[`${code}|${paneKtype(i)}`];
}

let lastAlertSeq = null;
let bookVersion = 0; // 已应用的挂单状态版本

// 视图模式 (1/2/3/4 Views) 持久化: 用户切换时保存，重开页面自动恢复；初始化/加载默认标的绝不覆盖
const VIEW_KEY = "desk_views_v1";
let viewRestored = false, viewPending = 0;
const saveViewMode = (vc) => writeStore(VIEW_KEY, { vc });
function restoreViewMode() {
  if (!latestState.trd_env) return; // 尚未收到服务端状态
  const sv = Number(readStore(VIEW_KEY).vc);
  if (!viewRestored) {
    viewRestored = true;
    if (sv >= 1 && sv <= 4 && sv !== latestState.view_count) {
      viewPending = sv;
      apiPost("/api/set_layout", { view_count: sv });
    }
  }
  if (viewPending) {
    if (latestState.view_count === viewPending) viewPending = 0; // 服务端已同步
    else latestState.view_count = viewPending; // 等待期间忽略旧推送，避免闪回
  }
}
function applyState(state) {
  if (!state) return;
  if (state !== latestState) {
    if (state.trd_env) serverStateSeen = true;
    if (state.version < bookVersion) {
      // 比已应用的挂单状态更旧的推送: 丢弃其中的挂单部分，避免价格回跳
      for (const k of ["version", "positions", "orders", "entry_brackets", "local_stops"]) delete state[k];
    } else if (state.version) bookVersion = state.version;
  }
  mergeIncomingBars(state);
  if (typeof state.alert_seq === "number") {
    if (lastAlertSeq !== null && state.alert_seq > lastAlertSeq && state.alert) {
      showLog(state.alert, true);
    }
    lastAlertSeq = state.alert_seq;
  }
  for (const p of latestState.positions || []) {
    if (p.qty > 0 && (state.closing_codes?.includes(p.code) ||
        (state.positions && !state.positions.some(n => n.code === p.code && n.qty > 0)))) clearProtection(p.code);
  }
  latestState = { ...latestState, ...state };
  restoreViewMode();
  if (state.fees && syncFeeCfg(state.fees)) feeChanged();
  if (state.guard) guardChanged();
  guardTradeEnv();
  populateWatchlistControls(latestState.watchlists);
  renderViewTabsStrip();

  el("conn-dot").classList.toggle("online", Boolean(latestState.connected));
  const curEnv = (latestState.trd_env || "SIMULATE").toUpperCase();
  el("btn-env-sim").classList.toggle("active", curEnv === "SIMULATE");
  el("btn-env-real").classList.toggle("active", curEnv === "REAL");

  try { applyRiskUi(); } catch (err) { console.error("风控界面刷新失败:", err); }

  const viewCount = latestState.view_count || 1;
  const focusedPane = latestState.focused_pane || 0;
  el("view-count-select").value = String(viewCount);

  const grid = el("panes-grid");
  grid.className = `panes-grid views-${viewCount}`;

  for (let i = 0; i < 4; i++) {
    const pane = panes[i];
    if (!pane) continue;
    const isVisible = i < viewCount;
    pane.el.classList.toggle("hidden", !isVisible);
    pane.el.classList.toggle("focused", i === focusedPane);

    if (!isVisible) continue;

    const code = latestState.pane_codes?.[i] || "";
    const codeBtn = el(`pane-code-btn-${i}`);
    if (codeBtn.dataset.code !== code) {
      codeBtn.dataset.code = code || "";
      codeBtn.innerHTML = code ? `${formatOptionTitleHtml(code)} ▾` : "点击选择期权合约 ▾";
      codeBtn.title = code ? `${code} · 点击打开 T 型期权链替换此窗口合约` : "点击打开 T 型期权链替换此窗口合约";
    }

    const pos = (latestState.positions || []).find((p) => p.code === code && p.qty > 0 && p.side !== "SHORT");
    const q = latestState.quotes?.[code] || {};
    const pnlTag = el(`pane-pnl-${i}`);
    if (pos && pos.cost_price > 0) {
      const mark = Number(q.mid || q.last || pos.nominal_price || pos.cost_price);
      const diff = mark - pos.cost_price;
      const dollar = diff * pos.qty * 100;
      const pct = (diff / pos.cost_price) * 100;
      const sign = dollar >= 0 ? "+" : "";
      pnlTag.textContent = `${pos.qty}张 ${sign}$${dollar.toFixed(0)} (${sign}${pct.toFixed(1)}%)`;
      pnlTag.className = `pane-pnl-tag ${dollar >= 0 ? "profit" : "loss"}`;
    } else {
      pnlTag.textContent = "";
      pnlTag.className = "pane-pnl-tag";
    }

    const series = paneBars(i);
    const kt = paneKtype(i);
    pane.chart.setKtype(kt);
    pane.chart.setLastPrice(q.last || 0);
    pane.chart.setEmptyText(
      !code ? "点击左上角合约按钮或「T型期权链」加载合约"
        : series === undefined ? `正在加载 ${ktypeLabel(kt)} K线...`
        : `${ktypeLabel(kt)} 暂无K线数据${kt === "30s" ? " (30秒K由逐笔成交实时聚合，等待成交)" : ""}`
    );
    pane.chart.setBars(series || []);
    updatePaneIndicators(i);
    renderPaneOverlay(i);
    renderPaneKtypeBar(i);
  }

  const activeCode = latestState.pane_codes?.[focusedPane] || "";
  if (activeCode !== prevFocusedCode) {
    prevFocusedCode = activeCode;
    ticketPriceAutoSync = true;
  }
  syncDtePreset(activeCode);
  if (latestState.connected && serverStateSeen && !defaultPairAsked) {
    defaultPairAsked = true;
    loadDefaultPair(false).then((res) => { if (!res.ok) setTimeout(() => { defaultPairAsked = false; }, 20000); });
  }

  el("focused-pane-badge").textContent = `W${focusedPane + 1}`;
  el("focused-code-label").textContent = activeCode || "未选择合约";

  const fPos = (latestState.positions || []).find((p) => p.code === activeCode && p.qty > 0);
  const fQuote = latestState.quotes?.[activeCode] || {};
  const fBook = latestState.order_books?.[activeCode] || {};
  const fPnlText = el("focused-pnl-text");

  if (fPos && fPos.cost_price > 0) {
    const mark = Number(fQuote.mid || fQuote.last || fPos.nominal_price || fPos.cost_price);
    const diff = mark - fPos.cost_price;
    const dollar = diff * fPos.qty * 100;
    const pct = (diff / fPos.cost_price) * 100;
    const sign = dollar >= 0 ? "+" : "";
    fPnlText.className = `focused-pnl ${dollar >= 0 ? "profit" : "loss"}`;
    fPnlText.textContent = `持仓 ${fPos.qty}张 @ ${fPos.cost_price.toFixed(2)} | ${sign}$${dollar.toFixed(2)} (${sign}${pct.toFixed(1)}%)`;
  } else {
    fPnlText.className = "focused-pnl";
    fPnlText.textContent = "当前合约无持仓";
  }

  const bid = Number(fQuote.bid || 0);
  const ask = Number(fQuote.ask || 0);
  const mid = Number(fQuote.mid || 0);
  el("q-bid").textContent = bid > 0 ? bid.toFixed(2) : "--";
  el("q-ask").textContent = ask > 0 ? ask.toFixed(2) : "--";
  el("q-mid").textContent = mid > 0 ? mid.toFixed(2) : "--";
  el("q-bid-vol").textContent = `x${fBook.bid_vol || 0}`;
  el("q-ask-vol").textContent = `x${fBook.ask_vol || 0}`;
  el("q-spread").textContent = bid > 0 && ask > 0 ? (ask - bid).toFixed(2) : "--";

  refreshTicketCalculations();
  renderPositionsPanel();
  renderOrdersPanel();

  renderWorkingOrders();
}

// ================= 当前合约活跃挂单 (券商挂单 / 成交后挂出 TP·SL / 本地止损) =================
const workBusy = new Set(); // 正在取消的行
let workPressed = false; // 按下期间不重绘，避免点击丢失

// 每行: { id(取消用), role, price, qty, base(盈亏基准价), text, tag, indent, btn }
function workingRows(code) {
  const rows = [];
  const pos = longPosition(code);
  for (const o of (latestState.orders || []).filter((x) => x.code === code)) {
    const isStop = o.order_type.includes("STOP");
    const isMkt = o.order_type === "MARKET";
    const price = livePrice(`ord:${o.order_id}`, isStop && o.aux_price > 0 ? o.aux_price : isMkt ? marketOrderRef(o) : o.price);
    const at = isMkt ? `MKT${price > 0 ? ` (参考 ${price.toFixed(2)})` : ""}` : `${isStop ? "STP" : "LMT"} @ ${price.toFixed(2)}`;
    const row = { id: o.order_id, code, o, price, qty: o.qty, role: "", base: 0, text: `${o.trd_side} ${o.qty} ${at}`, tag: "券商挂单", btn: "撤单" };
    if (o.local) Object.assign(row, { role: "sl", text: `↳ SL (${o.qty}张) @ ${price.toFixed(2)}`, tag: `本地托管 SL${trailTag(code)}`, btn: "取消", be: bePrice(code), local: true });
    else if (o.trd_side.includes("SELL") && pos) {
      row.role = isStop || price < pos.cost_price ? "sl" : "tp";
      row.tag = isStop ? "券商止损" : row.role === "tp" ? "券商止盈" : "券商挂单";
      if (row.role === "tp" && !isMkt) {
        row.text = `↳ ${tpName(o)} (${o.qty}张) @ ${price.toFixed(2)}`;
        row.runner = tpName(o) === "TP2 Runner";
      }
      if (isStop && latestState.local_stops?.[code]?.broker_oid === o.order_id) row.be = bePrice(code);
    }
    if (row.role && pos) row.base = pos.cost_price;
    rows.push(row);
    if (!o.trd_side.includes("BUY")) continue;
    const split = bracketSplit(o);
    for (const role of ["tp", "tp2", "sl"]) {
      const p = livePrice(`ent:${o.order_id}:${role}`, bracketPrice(o, role, price));
      if (!(p > 0) || !split[role]) continue;
      rows.push({ id: o.order_id, code, role, runner: role === "tp2", attached: true, price: p, qty: split[role], base: price, tag: "成交后挂出", btn: "取消",
        text: `↳ ${split.name[role]} (${split[role]}张) @ ${p.toFixed(2)}` });
    }
  }
  // 持仓保护固定按 TP1 → TP2 → SL 排列
  const rank = (r) => (r.role === "sl" ? 2 : r.runner ? 1 : 0);
  const exits = rows.filter((r) => r.role && !r.attached).sort((a, b) => rank(a) - rank(b));
  return [...exits, ...rows.filter((r) => !r.role || r.attached)];
}

// ---------- 全局活跃委托面板: [全部 | 当前]，乐观在途单，终态短暂高亮后退场 ----------
const AO_SCOPE_KEY = "desk_aoscope_v1";
let aoScope = (() => { try { return localStorage.getItem(AO_SCOPE_KEY) === "CUR" ? "CUR" : "ALL"; } catch { return "ALL"; } })();
const aoPending = []; // 前端乐观在途单 { pid, code, side, type, qty, price, oid, t, done, until, status }
const aoGhosts = new Map(); // 刚进入终态的订单 id -> { row, status, until }
let aoPrev = new Map(); // 上一次渲染的券商单 id -> { row, code }
let aoTimer = 0;
const AO_STATUS = { SUBMITTING: "提交中", WAITING_SUBMIT: "提交中", SUBMITTED: "等待成交", FILLED_PART: "部分成交", CANCELLING_ALL: "撤单中", CANCELLING_PART: "撤单中", LOCAL_ARMED: "本地监控中" };
const AO_TERMINAL = { FILLED_ALL: "已成交", CANCELLED_ALL: "已撤单", CANCELLED_PART: "已撤单", FAILED: "失败", SUBMIT_FAILED: "失败", DISABLED: "已失效", DELETED: "已撤单" };
const AO_TYPE = (t) => (t === "MARKET" ? "市价" : String(t).includes("STOP") ? "止损" : "限价");
const AO_STAGE = { INITIAL: "INITIAL", BE_PROTECTED: "BE", TRAILING: "TRAILING" };

function aoAddPending(code, side, type, qty, price = 0) {
  const p = { pid: `P${Date.now()}${aoPending.length}`, code, side: side.includes("BUY") ? "BUY" : "SELL", type, qty: Number(qty) || 0, price, oid: "", t: Date.now(), done: "", until: 0, status: "" };
  aoPending.unshift(p);
  renderWorkingOrders();
  return p;
}
function aoSettle(p, res) {
  if (!res?.ok) { const i = aoPending.indexOf(p); if (i >= 0) aoPending.splice(i, 1); }
  else if (res.order_id) p.oid = String(res.order_id);
  else p.done = "已成交"; // 平仓类指令: 后端已核验完成
  renderWorkingOrders();
}
async function aoPost(url, payload, code, side, type, qty, price) {
  const p = aoAddPending(code, side, type, qty, price);
  const res = await apiPost(url, payload);
  aoSettle(p, res);
  return res;
}

function aoScopeApply() {
  document.querySelectorAll("#ao-scope button").forEach((b) => b.classList.toggle("active", b.dataset.s === aoScope));
}

function aoRowModel(r) {
  const o = r.o, code = r.code;
  let side = o ? (o.trd_side.includes("BUY") ? "BUY" : "SELL") : "SELL", type, st, px = r.price, fill = "", tag = r.tag;
  if (o) {
    type = o.local ? "止损" : AO_TYPE(o.order_type);
    st = AO_STATUS[o.order_status] || o.order_status;
    fill = `${Number(o.dealt_qty || 0)}/${Number(o.qty || 0)}`;
    if (o.local) { const stg = latestState.local_stops?.[code]?.sl_stage || o.sl_stage || "INITIAL"; st = `监控中 · ${AO_STAGE[stg] || stg}`; tag = `本地托管 SL${trailTag(code)}`; }
  } else { type = r.role === "sl" ? "止损" : "限价"; st = "待成交挂出"; fill = `0/${r.qty}`; }
  return { side, type, st, px, fill, tag };
}

function aoRowHtml(r, ghost) {
  const m = aoRowModel(r), key = `${r.id}|${r.attached ? r.role : ""}`;
  const usd = (r.price - r.base) * r.qty * 100, sign = usd >= 0 ? "+" : "-";
  const pnl = r.base > 0 && !ghost ? `<em class="${usd >= 0 ? "profit" : "loss"}">(${sign}$${Math.abs(usd).toFixed(0)})</em>` : "";
  const busy = workBusy.has(key);
  const cur = r.code === focusedCode();
  const stTxt = ghost ? ghost.status : busy ? "撤单中" : m.st;
  const pxTxt = r.local ? `触发 ${m.px.toFixed(2)}` : r.o?.order_type === "MARKET" && !(m.px > 0) ? "MKT" : `@ ${m.px.toFixed(2)}`;
  const lbl = r.role === "tp" || r.role === "tp2" ? (r.attached ? r.text.replace(/^↳\s*/, "").replace(/\s*\(.*$/, "") : tpName(r.o)) : "";
  return `<div class="work-row ao-row ${r.role || "main"}${r.attached ? " attached" : ""}${r.runner ? " tp2" : ""}${cur ? " ao-cur" : " ao-other"}${r.local ? " ao-local" : ""}${ghost ? " ao-ghost" : ""}" data-code="${r.code}" data-key="${key}">
      <span class="ao-side ${m.side === "BUY" ? "buy" : "sell"}">${m.side === "BUY" ? "买" : "卖"}</span><span class="ao-sym">${formatShortOptionName(r.code)}</span>
      <span class="ao-type">${lbl || m.type}</span><span class="ao-px work-text">${pxTxt} ${pnl}</span><span class="ao-fill">${m.fill}</span><span class="ao-st">${stTxt}</span><span class="work-tag">${m.tag}</span>
      ${r.be && !ghost ? `<button type="button" class="work-be" data-be="${r.code}" title="${beTitle(r.code, r.be, longPosition(r.code))}">BE</button>` : ""}
      ${ghost ? "" : `<button type="button" data-work="${key}" ${busy ? "disabled" : ""}>${busy ? "…" : r.btn}</button>`}
    </div>`;
}

function aoPendingHtml(p) {
  const term = p.until > 0;
  const cur = p.code === focusedCode();
  const txt = term ? p.status : `提交中（${AO_TYPE(p.type)}）`;
  return `<div class="work-row ao-row main ao-pending${term ? " ao-ghost" : ""}${cur ? " ao-cur" : " ao-other"}" data-code="${p.code}" data-pid="${p.pid}">
      <span class="ao-side ${p.side === "BUY" ? "buy" : "sell"}">${p.side === "BUY" ? "买" : "卖"}</span><span class="ao-sym">${formatShortOptionName(p.code)}</span>
      <span class="ao-type">${AO_TYPE(p.type)}</span><span class="ao-px work-text">${p.type === "MARKET" || !(p.price > 0) ? "MKT" : `@ ${Number(p.price).toFixed(2)}`}</span><span class="ao-fill">0/${p.qty}</span><span class="ao-st">${txt}</span><span class="work-tag">在途</span>
    </div>`;
}

function renderWorkingOrders() {
  const box = el("active-orders-list");
  if (!box || workPressed) return;
  const now = Date.now();
  const cur = focusedCode();
  const all = latestState.orders_all || [];
  const orders = latestState.orders || [];
  const codes = aoScope === "CUR" ? [cur] : [...new Set([cur, ...orders.map((o) => o.code)])].filter(Boolean);
  const rows = [];
  for (const c of codes) rows.push(...workingRows(c));
  // 终态订单: 短暂高亮 (~400ms) 后退场，并刷新持仓 / 历史订单
  const nowMain = new Map(rows.filter((r) => !r.attached && !r.local && r.o).map((r) => [r.id, r]));
  let changed = false;
  for (const [id, prev] of aoPrev) {
    if (nowMain.has(id) || aoGhosts.has(id)) continue;
    const fin = all.find((o) => o.order_id === id && AO_TERMINAL[o.order_status]);
    if (fin) { aoGhosts.set(id, { row: prev.row, status: AO_TERMINAL[fin.order_status], until: now + 400 }); changed = true; }
  }
  aoPrev = new Map([...nowMain].map(([id, r]) => [id, { row: r }]));
  for (const [id, g] of aoGhosts) if (g.until <= now) { aoGhosts.delete(id); changed = true; }
  // 乐观在途单: 真实订单上屏后交接；终态确认后短暂高亮再移出
  for (let i = aoPending.length - 1; i >= 0; i--) {
    const p = aoPending[i];
    if (p.until > 0) { if (p.until <= now) { aoPending.splice(i, 1); changed = true; } continue; }
    const live = p.oid && nowMain.has(p.oid);
    const fin = p.oid && all.find((o) => o.order_id === p.oid && AO_TERMINAL[o.order_status]);
    if (live && !fin) { aoPending.splice(i, 1); continue; }
    if (fin) { p.until = now + 400; p.status = AO_TERMINAL[fin.order_status]; changed = true; }
    else if (p.done) { p.until = now + 400; p.status = p.done; changed = true; }
    else if (now - p.t > 15000) aoPending.splice(i, 1);
  }
  const scopedPending = aoPending.filter((p) => aoScope === "ALL" || p.code === cur);
  const ghosts = [...aoGhosts.entries()].filter(([, g]) => aoScope === "ALL" || g.row.code === cur);
  const live = rows.filter((r) => !(aoGhosts.has(r.id) && !r.attached));
  const n = live.length + scopedPending.filter((p) => !(p.until > 0)).length;
  const title = el("ao-count");
  if (title) title.textContent = String(n);
  const html = scopedPending.map(aoPendingHtml).join("") + live.map((r) => aoRowHtml(r)).join("") + ghosts.map(([, g]) => aoRowHtml(g.row, g)).join("")
    || `<div class="empty-tip">暂无活跃挂单</div>`;
  if (box._html !== html) { box._html = html; box.innerHTML = html; }
  clearTimeout(aoTimer);
  if (aoGhosts.size || aoPending.some((p) => p.until > 0)) aoTimer = setTimeout(() => { renderWorkingOrders(); if (changed) { renderPositionsPanel(); renderOrdersPanel(); } }, 430);
  else if (changed) { renderPositionsPanel(); renderOrdersPanel(); }
}

async function cancelWorking(key) {
  const [id, role] = key.split("|");
  workBusy.add(key);
  renderWorkingOrders();
  try {
    // 返回结果附带最新挂单状态，图表与挂单区随之同步移除
    if (role) await apiPost("/api/update_entry_bracket", { order_id: id, [`${role}_price`]: 0 });
    else await apiPost("/api/cancel_order", { order_id: id });
  } finally {
    workBusy.delete(key);
    renderWorkingOrders();
  }
}

function bindWorkingOrders() {
  const box = el("active-orders-list");
  aoScopeApply();
  el("ao-scope")?.addEventListener("click", (e) => {
    const b = e.target.closest("button[data-s]");
    if (!b) return;
    aoScope = b.dataset.s === "CUR" ? "CUR" : "ALL";
    try { localStorage.setItem(AO_SCOPE_KEY, aoScope); } catch { /* 无痕模式 */ }
    aoScopeApply();
    box._html = "";
    renderWorkingOrders();
  });
  box.addEventListener("mousedown", (e) => { workPressed = Boolean(e.target.closest("button")); });
  window.addEventListener("mouseup", () => {
    if (workPressed) setTimeout(() => { workPressed = false; renderWorkingOrders(); }, 0);
  });
  box.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-work], [data-be]");
    if (!btn) {
      const row = e.target.closest(".ao-row[data-code]");
      if (row && row.dataset.code && row.dataset.code !== focusedCode()) switchFocusedContract(row.dataset.code);
      return;
    }
    if (btn.disabled) return;
    workPressed = false;
    if (btn.dataset.be) {
      btn.disabled = true;
      return moveToBe(btn.dataset.be).finally(() => { btn.disabled = false; renderWorkingOrders(); });
    }
    cancelWorking(btn.dataset.work);
  });
}

// ================= 持仓 / 订单 双 Tab 面板 =================
let acctTab = "pos";
let posView = "A";
let ordFilter = "ALL";
let ordRangeDays = 0;
let ordHistory = [];
const collapsedGroups = new Set();

function underlyingOf(code) {
  const m = (code || "").match(/^US\.([A-Z]+)\d{6}[CP]\d+$/);
  return m ? `US.${m[1]}` : code;
}

function underlyingName(uCode) {
  const wl = latestState.watchlists || FALLBACK_WATCHLIST;
  const it = [...(wl.index_etfs || []), ...(wl.stocks || [])].find((x) => x.code === uCode || `US.${x.symbol}` === uCode);
  const sym = uCode.replace("US.", "");
  return it ? `${sym} · ${it.name}` : sym;
}

function positionMark(pos) {
  const q = latestState.quotes?.[pos.code] || {};
  return Number(q.last || q.mid || pos.nominal_price || 0);
}

function fmtUsd(v, withSign = true) {
  const n = Number(v) || 0;
  const sign = withSign ? (n >= 0 ? "+" : "-") : n < 0 ? "-" : "";
  return `${sign}$${Math.abs(n).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

function pnlCls(v) {
  return Number(v) >= 0 ? "profit" : "loss";
}

// 单条持仓的实时数据: 持仓中按实时行情计算，数量为 0 的使用 OpenD 返回的盈亏
function positionMetrics(p) {
  const qty = Number(p.qty) || 0;
  const cost = Number(p.cost_price) || 0;
  const mult = /\d{6}[CP]\d+$/.test(p.code) ? 100 : 1;
  const open = qty !== 0;
  const mark = positionMark(p);
  let pl = Number(p.pl_val) || 0;
  let plPct = Number(p.pl_ratio) || 0;
  let mv = Number(p.market_val) || 0;
  let today = Number(p.today_pl_val) || 0;
  if (open && mark > 0) {
    mv = mark * qty * mult;
    if (cost > 0) {
      const live = (mark - cost) * qty * mult;
      today += live - (Number(p.pl_val) || 0); // 今日盈亏随行情同步变动
      pl = live;
      plPct = ((mark - cost) / cost) * 100 * Math.sign(qty);
    }
  }
  return { qty, cost, mark, open, pl, plPct, mv, today };
}

function fmtNum(v, signed = false) {
  const n = Number(v) || 0;
  const s = Math.abs(n).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  if (!signed) return n < 0 ? `-${s}` : s;
  return n > 0 ? `+${s}` : n < 0 ? `-${s}` : s;
}

function optionParts(code) {
  const m = (code || "").match(/^US\.([A-Z]+)(\d{6})([CP])(\d+)$/);
  if (!m) return { title: (code || "").replace("US.", ""), sub: "" };
  return { title: `${m[1]} ${m[3] === "C" ? "CALL" : "PUT"}`, sub: `${m[2]} ${(Number(m[4]) / 1000).toFixed(2)}` };
}

function groupDisplayName(uCode) {
  const wl = latestState.watchlists || FALLBACK_WATCHLIST;
  const it = [...(wl.index_etfs || []), ...(wl.stocks || [])].find((x) => x.code === uCode || `US.${x.symbol}` === uCode);
  return it?.name || uCode.replace("US.", "");
}

function renderPositionsPanel() {
  const box = el("positions-list");
  if (!box) return;
  const env = (latestState.trd_env || "SIMULATE").toUpperCase();
  const envTag = el("pos-env-tag");
  envTag.textContent = env === "REAL" ? "实盘账户" : "Paper Trading";
  envTag.classList.toggle("real", env === "REAL");

  const allPos = latestState.positions || [];
  const list = allPos.filter((p) => Number(p.qty) > 0); // 持仓 (N) 只统计数量 > 0 的活跃合约
  const closedList = allPos.filter((p) => !(Number(p.qty) > 0));
  el("pos-count").textContent = String(list.length);
  el("pos-count").parentElement.title = "";

  el("pos-head").innerHTML = posView === "A"
    ? "<span>名称代码</span><span>市值/数量</span><span>现价/成本</span><span>持仓盈亏</span>"
    : "<span>名称代码</span><span>持仓盈亏</span><span>今日盈亏</span><span>持仓占比</span>";

  const totalEl = el("pos-total-pnl");
  const rk = latestState.risk || {};
  const feeBy = rk.fee_by_code || {};
  const feeTxt = (code) => (feeBy[code] ? `费 ${money(-feeBy[code])}` : "");
  const splitTotal = (gross) => {
    const useRk = rk.fee_orders > 0 || Number(rk.gross_pnl) !== 0;
    const g = useRk ? Number(rk.gross_pnl) : gross, f = useRk ? Number(rk.total_fees) : 0, n = useRk ? Number(rk.net_pnl) : gross;
    return `<span title="持仓盈亏合计 ${fmtNum(gross, true)}">今日净收益 <b class="${pnlCls(n)}">${money(n, true)}</b></span> | <span class="fee-neg">手续费 ${money(-Math.abs(f))}</span> | <span>毛盈亏 <b class="${pnlCls(g)}">${money(g, true)}</b></span>`;
  };
  const closedHtml = () => {
    if (!closedList.length) return "";
    const pcc = (v) => (Number(v) > 0 ? "profit" : Number(v) < 0 ? "loss" : "");
    const closedFeeSrc = curTrdEnv().toUpperCase() !== "REAL" ? "预估" : rk.fee_pending > 0 ? "API 结算中..." : rk.fee_status === "verified" ? "API 实扣" : "预估";
    return `<div class="pos-closed-head">今日已平仓 (${closedList.length})</div>` + closedList.map((p) => {
      const op = optionParts(p.code), gross = Number(p.today_pl_val ?? p.pl_val) || 0, fee = Number(feeBy[p.code] || 0), net = gross - fee;
      return `<div class="pos-row closed" data-code="${p.code}" title="已清仓 · 今日净收益 = 毛盈亏 − 手续费(${closedFeeSrc})">
        <span class="pos-sym">${op.title}<em>${op.sub}</em></span>
        <span class="pos-num ${pcc(gross)}">毛 ${fmtNum(gross, true)}</span><span class="pos-num fee-neg">${fee ? `费 ${money(-fee)}` : "费 $0.00"}</span><span class="pos-num ${pcc(net)}">净 ${fmtNum(net, true)}</span></div>`;
    }).join("");
  };
  if (list.length === 0) {
    box.innerHTML = (closedList.length ? "" : `<div class="empty-tip">暂无持仓</div>`) + closedHtml();
    totalEl.innerHTML = closedList.length ? splitTotal(closedList.reduce((a, p) => a + (Number(p.today_pl_val ?? p.pl_val) || 0), 0)) : "--";
    return;
  }

  const totalAssets = Number(latestState.account_info?.total_assets || 0);
  const share = (mv) => (totalAssets > 0 && Math.abs(mv) > 0 ? `${((Math.abs(mv) / totalAssets) * 100).toFixed(2)}%` : "--");
  const pc = (v) => (Number(v) > 0 ? "profit" : Number(v) < 0 ? "loss" : "");
  const activeCode = latestState.pane_codes?.[latestState.focused_pane || 0] || "";
  const groups = new Map();
  for (const p of list) {
    const u = underlyingOf(p.code);
    if (!groups.has(u)) groups.set(u, []);
    groups.get(u).push(p);
  }

  let totalPl = 0;
  let totalToday = 0;
  const html = [];
  const ordered = [...groups.entries()].sort((a, b) => b[1].length - a[1].length || a[0].localeCompare(b[0]));
  for (const [u, items] of ordered) {
    const metrics = items.map((p) => ({ p, m: positionMetrics(p) }));
    metrics.sort((a, b) => Number(b.m.open) - Number(a.m.open));
    const gPl = metrics.reduce((s, x) => s + x.m.pl, 0);
    const gToday = metrics.reduce((s, x) => s + x.m.today, 0);
    const gMv = metrics.reduce((s, x) => s + x.m.mv, 0);
    totalPl += gPl;
    totalToday += gToday;
    const grouped = items.length > 1;
    const collapsed = grouped && collapsedGroups.has(u);
    if (grouped) {
      const uq = latestState.quotes?.[u] || {};
      const uPx = Number(uq.last || uq.mid || 0);
      const cols = posView === "A"
        ? `<span class="pos-num">${fmtNum(gMv)}</span><span class="pos-num">${uPx > 0 ? uPx.toFixed(2) : "--"}</span><span class="pos-num ${pc(gPl)}">${fmtNum(gPl, true)}</span>`
        : `<span class="pos-num ${pc(gPl)}">${fmtNum(gPl, true)}</span><span class="pos-num ${pc(gToday)}">${fmtNum(gToday, true)}</span><span class="pos-num">${share(gMv)}</span>`;
      html.push(`<div class="pos-group" data-group="${u}">
        <span class="pg-name"><span class="pg-arrow">${collapsed ? "▸" : "▾"}</span>${groupDisplayName(u)}(${items.length})</span>${cols}
      </div>`);
      if (collapsed) continue;
    }
    for (const { p, m } of metrics) {
      const op = optionParts(p.code);
      const active = p.code === activeCode ? " active" : "";
      let cols;
      if (posView === "A") {
        cols = `
          <span class="pos-num">${fmtNum(m.open ? m.mv : 0)}<em>${m.qty}</em></span>
          <span class="pos-num">${m.mark > 0 ? m.mark.toFixed(2) : "--"}<em>${(m.open ? m.cost : 0).toFixed(2)}</em></span>
          <span class="pos-num ${pc(m.pl)}">${fmtNum(m.pl, true)}<em>${fmtNum(m.open ? m.plPct : 0, true)}%</em></span>`;
      } else {
        cols = `
          <span class="pos-num ${pc(m.pl)}">${fmtNum(m.pl, true)}<em>${fmtNum(m.open ? m.plPct : 0, true)}%</em></span>
          <span class="pos-num ${pc(m.today)}">${fmtNum(m.today, true)}<em>${feeTxt(p.code)}</em></span>
          <span class="pos-num">${m.open ? share(m.mv) : "--"}</span>`;
      }
      html.push(`<div class="pos-row${active}${grouped ? " in-group" : ""}" data-code="${p.code}" title="${p.name || p.code} · 点击切换为当前操作合约">
        <span class="pos-sym">${op.title}<em>${op.sub}</em>${m.open ? `<button type="button" class="pos-close-btn" data-close="${p.code}" title="市价平仓并撤销该合约挂单">平仓</button>` : ""}</span>
        ${cols}
      </div>`);
    }
  }
  box.innerHTML = html.join("") + closedHtml();
  totalEl.innerHTML = splitTotal(totalToday);
}

const ORDER_STATUS_TEXT = {
  WAITING_SUBMIT: "待提交", SUBMITTING: "提交中", SUBMITTED: "已提交", FILLED_PART: "部分成交",
  FILLED_ALL: "已成交", CANCELLING_PART: "撤单中", CANCELLING_ALL: "撤单中", CANCELLED_PART: "部分成交已撤",
  CANCELLED_ALL: "已撤单", FAILED: "下单失败", SUBMIT_FAILED: "提交失败", TIMEOUT: "超时", DISABLED: "已失效",
  DELETED: "已删除", FILL_CANCELLED: "成交撤销", EXPIRED: "已过期", LOCAL_ARMED: "本地止损监控中",
};
const ACTIVE_STATUS = new Set(["WAITING_SUBMIT", "SUBMITTING", "SUBMITTED", "FILLED_PART", "LOCAL_ARMED"]);
const ORDER_TYPE_TEXT = { NORMAL: "限价", MARKET: "市价", STOP: "止损", STOP_LIMIT: "止损限价", LOCAL_STOP: "本地止损" };

function orderBucket(o) {
  const s = o.order_status;
  if (ACTIVE_STATUS.has(s)) return "ACTIVE";
  if (s === "FILLED_ALL" || (o.dealt_qty > 0 && s.startsWith("CANCELLED"))) return "FILLED";
  return "CANCELLED";
}

function renderOrdersPanel() {
  const box = el("orders-all-list");
  if (!box) return;
  const today = latestState.orders_all || [];
  // 今日订单 + (可选) 历史订单，按 order_id 去重
  const seen = new Set();
  const all = [];
  for (const o of [...today, ...(ordRangeDays > 0 ? ordHistory : [])]) {
    if (seen.has(o.order_id)) continue;
    seen.add(o.order_id);
    all.push(o);
  }
  el("ord-count").textContent = String(all.length);
  const rows = all.filter((o) => ordFilter === "ALL" || orderBucket(o) === ordFilter);
  if (rows.length === 0) {
    box.innerHTML = `<div class="empty-tip">暂无${ordFilter === "ALL" ? "" : "该类"}订单</div>`;
    return;
  }
  box.innerHTML = rows.slice(0, 300).map((o) => {
    const bucket = orderBucket(o);
    const isBuy = o.trd_side.includes("BUY");
    const timeShort = (o.create_time || "").slice(5, 16);
    const px = o.dealt_qty > 0 && o.dealt_avg_price > 0
      ? `成交 ${o.dealt_avg_price.toFixed(2)}`
      : o.order_type.includes("STOP") && o.aux_price > 0 ? `触发 ${o.aux_price.toFixed(2)}` : o.order_type === "MARKET" ? "市价" : `委托 ${o.price.toFixed(2)}`;
    return `<div class="ord-row ${bucket.toLowerCase()}" data-code="${o.code}" title="${o.order_id}${o.remark ? " · " + o.remark : ""}${o.err ? " · " + o.err : ""}">
      <span class="ord-side ${isBuy ? "buy" : "sell"}">${isBuy ? "买" : "卖"}</span>
      <span class="ord-main"><b>${formatShortOptionName(o.code)}</b><em>${ORDER_TYPE_TEXT[o.order_type] || o.order_type} · ${timeShort}</em></span>
      <span class="ord-qty">${Number(o.dealt_qty)}/${Number(o.qty)}<em>${px}</em></span>
      <span class="ord-status s-${bucket.toLowerCase()}">${ORDER_STATUS_TEXT[o.order_status] || o.order_status}</span>
      ${bucket === "ACTIVE" ? `<button type="button" class="pos-close-btn" data-cancel="${o.order_id}" title="撤销此挂单">撤单</button>` : "<span></span>"}
    </div>`;
  }).join("");
}

async function loadOrderHistory(days) {
  showLog(`正在查询近 ${days} 日历史订单...`);
  try {
    const resp = await fetch(`/api/order_history?days=${days}`, { cache: "no-store" });
    const data = await resp.json();
    if (!data.ok) {
      showLog(`历史订单查询失败: ${data.error}`, true);
      return;
    }
    ordHistory = data.orders || [];
    showLog(`已加载近 ${days} 日历史订单 ${ordHistory.length} 条`);
    renderOrdersPanel();
  } catch (err) {
    showLog(`历史订单查询异常: ${err.message}`, true);
  }
}

async function switchFocusedContract(code) {
  const fp = latestState.focused_pane || 0;
  if (!code || latestState.pane_codes[fp] === code) return;
  latestState.pane_codes[fp] = code;
  applyState(latestState);
  showLog(`窗口 W${fp + 1} 切换到 ${formatShortOptionName(code)}`);
  await apiPost("/api/set_pane_contract", { pane: fp, code });
}

function bindPositionsPanel() {
  document.querySelectorAll(".acct-tab").forEach((tab) => {
    tab.addEventListener("click", () => {
      acctTab = tab.dataset.tab;
      document.querySelectorAll(".acct-tab").forEach((t) => t.classList.toggle("active", t === tab));
      el("acct-pane-pos").classList.toggle("hidden", acctTab !== "pos");
      el("acct-pane-ord").classList.toggle("hidden", acctTab !== "ord");
    });
  });
  const segBind = (boxId, onPick) => {
    el(boxId).querySelectorAll("button").forEach((b) => {
      b.addEventListener("click", () => {
        el(boxId).querySelectorAll("button").forEach((x) => x.classList.toggle("active", x === b));
        onPick(b);
      });
    });
  };
  segBind("pos-view-toggle", (b) => { posView = b.dataset.view; renderPositionsPanel(); });
  segBind("ord-filter", (b) => { ordFilter = b.dataset.f; renderOrdersPanel(); });
  segBind("ord-range", (b) => {
    ordRangeDays = Number(b.dataset.days);
    if (ordRangeDays > 0) loadOrderHistory(ordRangeDays);
    else renderOrdersPanel();
  });

  // 事件委托: 列表频繁重绘无需重新绑定
  el("positions-list").addEventListener("click", async (e) => {
    const group = e.target.closest(".pos-group");
    if (group) {
      const u = group.dataset.group;
      if (collapsedGroups.has(u)) collapsedGroups.delete(u); else collapsedGroups.add(u);
      renderPositionsPanel();
      return;
    }
    const closeBtn = e.target.closest("[data-close]");
    if (closeBtn) {
      e.stopPropagation();
      await flattenWithConfirm(closeBtn.dataset.close);
      return;
    }
    const row = e.target.closest(".pos-row");
    if (row) await switchFocusedContract(row.dataset.code);
  });

  el("orders-all-list").addEventListener("click", async (e) => {
    const cancelBtn = e.target.closest("[data-cancel]");
    if (cancelBtn) {
      e.stopPropagation();
      await apiPost("/api/cancel_order", { order_id: cancelBtn.dataset.cancel });
      return;
    }
    const row = e.target.closest(".ord-row");
    if (row) await switchFocusedContract(row.dataset.code);
  });
}

async function fetchInitialState() {
  try {
    const resp = await fetch("/api/state", { cache: "no-store" });
    if (resp.ok) {
      const data = await resp.json();
      applyState(data);
    }
  } catch (_) {}
}

async function runConnectionDiagnostics() {
  showLog("正在检测 OpenD 连接、期权链与账户状态...");
  try {
    const resp = await fetch("/api/diag", { cache: "no-store" });
    const d = await resp.json();
    const summary = `OpenD(${d.opend_addr}) 行情=${d.quote_connected ? "已连" : "未连"} | 期权链=${d.sample_option_chain} | 账户=${d.account_query}`;
    showLog(summary, !d.quote_connected || !d.trade_connected);
  } catch (err) {
    showLog(`诊断请求失败: ${err.message}`, true);
  }
}

function connectSSE() {
  try {
    const es = new EventSource("/api/stream");
    es.onmessage = (event) => {
      sseDown = false;
      try {
        applyState(JSON.parse(event.data));
      } catch (_) {}
    };
    es.onerror = () => {
      es.close();
      sseDown = true;
      bookVersion = 0; // 后端重启后版本号会从头计
      renderAllPaneTrade(); // 行情推送中断 → 图内按钮置灰
      setTimeout(connectSSE, 1500);
    };
  } catch (_) {}
}

// ================= 6. T 型期权链弹窗逻辑 =================
function openTChainModal(targetPaneIdx, underlyingOverride = "") {
  activeChainTargetPane = targetPaneIdx;
  el("tc-target-pane").textContent = `加载到: 窗口 W${targetPaneIdx + 1}`;
  el("chain-modal").classList.remove("hidden");

  let sym = underlyingOverride;
  if (!sym) {
    const customInput = el("custom-symbol-input").value.trim();
    if (customInput) {
      sym = customInput;
    } else {
      const paneCode = latestState?.pane_codes?.[targetPaneIdx] || "";
      if (lottoOn() && paneCode) { loadTChainData(`US.${lottoSettings().underlying}`); return; }
      const match = paneCode.match(/^US\.([A-Z]+)\d{6}[CP]/);
      sym = match ? `US.${symOf(match[1])}` : el("watchlist-select").value || "US.SPY";
    }
  }
  loadTChainData(sym);
}

// ---------- T 型链实时轮询 (仅弹窗打开时运行，单飞不重入，遵守快照频控) ----------
const TC_POLL_MS = 1800;
let tcPollTimer = null;
let tcPollGen = 0;
let tcPrevVals = {};

function stopTChainPolling() {
  tcPollGen++;
  if (tcPollTimer) clearTimeout(tcPollTimer);
  tcPollTimer = null;
}

function startTChainPolling() {
  stopTChainPolling();
  const gen = tcPollGen;
  const loop = async () => {
    if (gen !== tcPollGen || el("chain-modal").classList.contains("hidden")) return;
    let delay = TC_POLL_MS;
    try {
      delay = await pollTChainOnce(gen);
    } catch (_) {}
    if (gen === tcPollGen && !el("chain-modal").classList.contains("hidden")) {
      tcPollTimer = setTimeout(loop, delay);
    }
  };
  tcPollTimer = setTimeout(loop, TC_POLL_MS);
}

// 取当前滚动视口内可见的行权价档位对应合约 (最多 58 个 + 标的 = 单次 <= 60)
function visibleTChainCodes() {
  const wrap = document.querySelector(".tchain-table-wrap");
  const wr = wrap.getBoundingClientRect();
  const codes = [];
  const rows = Array.from(document.querySelectorAll("#tchain-tbody tr[data-strike]"));
  const visible = rows.filter((tr) => {
    const r = tr.getBoundingClientRect();
    return r.bottom >= wr.top - 30 && r.top <= wr.bottom + 30;
  });
  for (const tr of visible) {
    if (tcSideFilter !== "PUT" && tr.dataset.call) codes.push(tr.dataset.call);
    if (tcSideFilter !== "CALL" && tr.dataset.put) codes.push(tr.dataset.put);
    if (codes.length >= 58) break;
  }
  return codes.slice(0, 58);
}

async function pollTChainOnce(gen) {
  const data = currentTChainData;
  if (!data) return TC_POLL_MS;
  const codes = visibleTChainCodes();
  const params = new URLSearchParams({ underlying: data.underlying, codes: codes.join(",") });
  const resp = await fetch(`/api/option_quotes?${params.toString()}`, { cache: "no-store" });
  const res = await resp.json();
  if (gen !== tcPollGen || data !== currentTChainData) return TC_POLL_MS;
  if (!res.ok) {
    return res.throttled ? Math.max(TC_POLL_MS, (res.retry_after || 2) * 1000) : TC_POLL_MS * 2;
  }
  const qmap = res.quotes || {};
  let callVol = 0;
  let putVol = 0;
  for (const r of data.rows) {
    if (qmap[r.call.code]) Object.assign(r.call, qmap[r.call.code]);
    if (qmap[r.put.code]) Object.assign(r.put, qmap[r.put.code]);
    callVol += Number(r.call.vol || 0);
    putVol += Number(r.put.vol || 0);
  }
  if (res.spot > 0) {
    data.spot = res.spot;
    if (res.spot_note !== undefined) data.spot_note = res.spot_note;
    data.chg = res.chg;
    data.chg_pct = res.chg_pct;
    for (const r of data.rows) {
      r.call_itm = r.strike < data.spot;
      r.put_itm = r.strike > data.spot;
    }
  }
  data.total_call_vol = callVol;
  data.total_put_vol = putVol;
  data.pc_ratio = callVol > 0 ? Math.round((putVol / callVol) * 100) / 100 : 0;
  renderTChainModal();
  return TC_POLL_MS;
}

const TC_RANGE_KEY = "desk_tcrange_v1";
let tcRange = (() => { const v = readStore(TC_RANGE_KEY).range; return ["25", "45", "80", "all"].includes(String(v)) ? String(v) : "45"; })();
let tcReq = 0;
function syncTcRangeUi() {
  document.querySelectorAll("#tc-range .seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.val === tcRange));
}
function centerAtm(smooth = true) {
  const wrap = document.querySelector(".tchain-table-wrap"), row = document.querySelector("#tchain-tbody .spot-divider-row");
  if (!wrap || !row) return false;
  const head = (wrap.querySelector("thead")?.getBoundingClientRect().height || 0) / uiScale;
  const wr = wrap.getBoundingClientRect(), rr = row.getBoundingClientRect();
  const center = head + (wrap.clientHeight - head) / 2;
  const top = wrap.scrollTop + (rr.top - wr.top) / uiScale - (center - rr.height / uiScale / 2);
  wrap.scrollTo({ top: Math.max(0, top), behavior: smooth ? "smooth" : "auto" });
  return true;
}
function setTcRange(v) {
  tcRange = String(v);
  writeStore(TC_RANGE_KEY, { range: tcRange });
  syncTcRangeUi();
  if (currentTChainData) loadTChainData(currentTChainData.underlying, currentTChainData.selected_expiry, { soft: true });
}
async function loadTChainData(underlying, expiry = "", opts = {}) {
  stopTChainPolling();
  tcPrevVals = {};
  const reqId = ++tcReq;
  const tbody = el("tchain-tbody");
  syncTcRangeUi();
  el("tc-range")?.classList.add("loading");
  if (!opts.soft) tbody.innerHTML = `<tr><td colspan="11" class="tc-loading">正在从 OpenD 拉取 ${underlying} 实时 T 型期权链...</td></tr>`;

  const normSym = underlying.replace(/^US\./i, "").toUpperCase();
  document.querySelectorAll(".tc-sym-chip").forEach((c) => {
    const cSym = c.textContent.trim().toUpperCase();
    c.classList.toggle("active", cSym === normSym || (normSym === "NDX" && cSym === "NDQ"));
  });

  const params = new URLSearchParams({ underlying });
  if (expiry) params.set("expiry", expiry);
  if (lottoOn()) params.set("lotto", "1");
  params.set("strike_range", tcRange);

  try {
    const resp = await fetch(`/api/option_chain?${params.toString()}`, { cache: "no-store" });
    const data = await resp.json();
    if (reqId !== tcReq) return; // 只应用最后一次请求 (防连点竞态)
    el("tc-range")?.classList.remove("loading");
    if (!data.ok) {
      tbody.innerHTML = `<tr><td colspan="11" class="tc-loading error">${data.error}</td></tr>`;
      return;
    }
    currentTChainData = data;
    renderTChainModal();
    centerAtm(true); // 自动把 ATM 平值分割线居中
    startTChainPolling();
  } catch (err) {
    if (reqId !== tcReq) return;
    el("tc-range")?.classList.remove("loading");
    tbody.innerHTML = `<tr><td colspan="11" class="tc-loading error">加载异常: ${err.message}</td></tr>`;
  }
}

function closeTChainModal() {
  el("chain-modal").classList.add("hidden");
  stopTChainPolling();
}

function calcDTE(expiryStr) {
  try {
    const expDate = new Date(`${expiryStr}T16:00:00`);
    const now = new Date();
    const diffDays = Math.max(0, Math.ceil((expDate - now) / (1000 * 60 * 60 * 24)));
    return `${diffDays}天`;
  } catch (_) {
    return "";
  }
}

function renderTChainModal() {
  const data = currentTChainData;
  if (!data) return;

  el("tc-sym").textContent = data.underlying.replace("US.", "");
  el("tc-name").textContent = data.name || "";
  el("tc-spot").textContent = data.spot > 0 ? `${data.spot.toFixed(2)}${data.spot_note ? ` · ${data.spot_note}` : ""}` : "--";
  el("tc-spot").title = data.spot_note || "";

  const chgEl = el("tc-chg");
  const sign = data.chg >= 0 ? "+" : "";
  chgEl.textContent = data.spot > 0 ? `${sign}${data.chg.toFixed(2)} (${sign}${data.chg_pct.toFixed(2)}%)` : "--";
  chgEl.className = `tchain-chg ${data.chg >= 0 ? "up-txt" : "down-txt"}`;

  el("tc-iv").textContent = data.avg_iv > 0 ? `${data.avg_iv}%` : "--";
  el("tc-pcr").textContent = data.pc_ratio > 0 ? data.pc_ratio.toFixed(2) : "--";

  const expSel = el("tc-expiry-select");
  expSel.innerHTML = (data.expirations || [])
    .map((d) => `<option value="${d}" ${d === data.selected_expiry ? "selected" : ""}>${d} (${calcDTE(d)})</option>`)
    .join("");

  const tbody = el("tchain-tbody");
  const wrapEl = document.querySelector(".tchain-table-wrap");
  const keepScroll = wrapEl ? wrapEl.scrollTop : 0;
  const rows = data.rows || [];
  const nextVals = {};
  // 与上次渲染相比的涨跌闪烁
  const fl = (code, field, val) => {
    if (!code) return "";
    const key = `${code}:${field}`;
    nextVals[key] = val;
    const prev = tcPrevVals[key];
    if (prev === undefined || prev === val || !(val > 0)) return "";
    return val > prev ? " flash-up" : " flash-down";
  };
  if (rows.length === 0) {
    tbody.innerHTML = `<tr><td colspan="11" class="tc-loading">该到期日暂无行权价数据</td></tr>`;
    return;
  }

  let spotLineInserted = false;
  const htmlParts = [];
  const hits = { call: 0, put: 0 };

  for (const r of rows) {
    // 价内/价外筛选按当前看涨/看跌侧判断 (全部侧时: Call 或 Put 任一满足即显示)
    const callOk = tcMoneyFilter === "ALL" || (tcMoneyFilter === "ITM" ? r.call_itm : !r.call_itm);
    const putOk = tcMoneyFilter === "ALL" || (tcMoneyFilter === "ITM" ? r.put_itm : !r.put_itm);
    if (tcSideFilter === "CALL" && !callOk) continue;
    if (tcSideFilter === "PUT" && !putOk) continue;
    if (tcSideFilter === "ALL" && !callOk && !putOk) continue;

    if (!spotLineInserted && data.spot > 0 && r.strike >= data.spot) {
      spotLineInserted = true;
      htmlParts.push(`
        <tr class="spot-divider-row">
          <td colspan="5">Call 总成交 ${data.total_call_vol} 张</td>
          <td>${data.underlying.replace("US.", "")} ${data.spot.toFixed(2)}${data.spot_note ? " (估)" : ""}</td>
          <td colspan="5">Put 总成交 ${data.total_put_vol} 张</td>
        </tr>
      `);
    }

    const c = r.call;
    const p = r.put;
    const cChgCls = c.chg_pct >= 0 ? "up-txt" : "down-txt";
    const pChgCls = p.chg_pct >= 0 ? "up-txt" : "down-txt";
    const hideCall = tcSideFilter === "PUT";
    const hidePut = tcSideFilter === "CALL";
    const lotMode = lottoChainMode(data);
    const cLot = lotMode && !hideCall && lottoHit(c, "CALL", r.strike, data);
    const pLot = lotMode && !hidePut && lottoHit(p, "PUT", r.strike, data);
    const cHit = lotMode ? cLot : !hideCall && pickHit(c, data.underlying);
    const pHit = lotMode ? pLot : !hidePut && pickHit(p, data.underlying);
    hits.call += cHit;
    hits.put += pHit;
    const cItmCls = (r.call_itm ? "itm-bg" : "") + (cHit ? " pick-hit" : "");
    const pItmCls = (r.put_itm ? "itm-bg" : "") + (pHit ? " pick-hit" : "");
    const dt = (x) => (x.code ? ` title="Delta ${x.delta ? Number(x.delta).toFixed(3) : "--"} · 点击加载"` : "");

    htmlParts.push(`
      <tr data-strike="${r.strike}" data-call="${c.code || ""}" data-put="${p.code || ""}">
        <td${dt(c)} class="call-cell ${cItmCls}" data-code="${hideCall ? "" : c.code}">${hideCall ? "" : `<span class="bid-pill${fl(c.code, "bid", c.bid)}">${c.bid > 0 ? c.bid.toFixed(2) : "--"}</span>`}</td>
        <td${dt(c)} class="call-cell ${cItmCls}" data-code="${hideCall ? "" : c.code}">${hideCall ? "" : `<span class="ask-pill${fl(c.code, "ask", c.ask)}">${c.ask > 0 ? c.ask.toFixed(2) : "--"}</span>`}</td>
        <td${dt(c)} class="call-cell ${cItmCls}" data-code="${hideCall ? "" : c.code}">${hideCall ? "" : `<span class="${fl(c.code, "mid", c.mid)}">${c.mid > 0 ? c.mid.toFixed(3) : "--"}</span>${cLot ? lottoTag(data) : ""}`}</td>
        <td${dt(c)} class="call-cell ${cItmCls} ${cChgCls}" data-code="${hideCall ? "" : c.code}">${hideCall ? "" : `<span class="${fl(c.code, "last", c.last)}">${c.last > 0 ? c.last.toFixed(2) : "--"}</span>`}</td>
        <td${dt(c)} class="call-cell ${cItmCls} ${cChgCls}" data-code="${hideCall ? "" : c.code}">${hideCall ? "" : `${c.chg_pct >= 0 ? "+" : ""}${Number(c.chg_pct || 0).toFixed(2)}%`}</td>
        <td class="strike-cell">${r.strike}</td>
        <td${dt(p)} class="put-cell ${pItmCls}" data-code="${hidePut ? "" : p.code}">${hidePut ? "" : `<span class="bid-pill${fl(p.code, "bid", p.bid)}">${p.bid > 0 ? p.bid.toFixed(2) : "--"}</span>`}</td>
        <td${dt(p)} class="put-cell ${pItmCls}" data-code="${hidePut ? "" : p.code}">${hidePut ? "" : `<span class="ask-pill${fl(p.code, "ask", p.ask)}">${p.ask > 0 ? p.ask.toFixed(2) : "--"}</span>`}</td>
        <td${dt(p)} class="put-cell ${pItmCls}" data-code="${hidePut ? "" : p.code}">${hidePut ? "" : `<span class="${fl(p.code, "mid", p.mid)}">${p.mid > 0 ? p.mid.toFixed(3) : "--"}</span>${pLot ? lottoTag(data) : ""}`}</td>
        <td${dt(p)} class="put-cell ${pItmCls} ${pChgCls}" data-code="${hidePut ? "" : p.code}">${hidePut ? "" : `<span class="${fl(p.code, "last", p.last)}">${p.last > 0 ? p.last.toFixed(2) : "--"}</span>`}</td>
        <td${dt(p)} class="put-cell ${pItmCls} ${pChgCls}" data-code="${hidePut ? "" : p.code}">${hidePut ? "" : `${p.chg_pct >= 0 ? "+" : ""}${Number(p.chg_pct || 0).toFixed(2)}%`}</td>
      </tr>
    `);
  }

  const partial = data.loaded_strikes < data.total_strikes;
  const moreRow = partial ? `<tr class="tc-more-row" data-more="1"><td colspan="11">点击展开更多行权价（切至 ${Number(tcRange) < 80 ? "±80档" : "全部"}）</td></tr>` : "";
  tbody.innerHTML = moreRow + htmlParts.join("") + moreRow;
  const cnt = el("tc-count");
  if (cnt) cnt.textContent = `显示 ${data.loaded_strikes ?? rows.length} / ${data.total_strikes ?? rows.length} 档`;
  tbody.querySelectorAll(".tc-more-row").forEach((tr) => tr.addEventListener("click", () => setTcRange(Number(tcRange) < 80 ? "80" : "all")));
  tcPrevVals = { ...tcPrevVals, ...nextVals };
  if (wrapEl) wrapEl.scrollTop = keepScroll;
  const ls = lottoSettings();
  el("tc-pick-tag").textContent = lottoChainMode(data)
    ? `⚡ ${data.lotto_meta.dte} LOTTO${data.lotto_meta.preview ? " (已收盘·预览下日)" : ""} ${ls.mode === "DELTA" ? `|Delta| ${ls.delta_lo}~${ls.delta_hi}` : lottoIsIdx(ls.underlying) ? `$${ls.spx_lo}~<$${ls.spx_hi}` : `$${ls[ls.underlying.toLowerCase() + "_lo"]}~$${ls[ls.underlying.toLowerCase() + "_hi"]}`} · Call ${hits.call} / Put ${hits.put}`
    : `高亮 ${symOf(data.underlying)} ${pickText(data.underlying)} · Call ${hits.call} / Put ${hits.put}`;

  tbody.querySelectorAll("[data-code]").forEach((td) => {
    td.addEventListener("click", async () => {
      const chosenCode = td.dataset.code;
      if (!chosenCode) return;
      closeTChainModal();
      latestState.pane_codes[activeChainTargetPane] = chosenCode;
      latestState.focused_pane = activeChainTargetPane;
      applyState(latestState);
      await apiPost("/api/set_pane_contract", { pane: activeChainTargetPane, code: chosenCode });
    });
  });
}

function openEmaModal(paneIdx) {
  activeEmaEditPane = paneIdx;
  el("ema-pane-title").textContent = `窗口 W${paneIdx + 1}`;
  renderEmaModalRows();
  el("ema-modal").classList.remove("hidden");
}

function renderEmaModalRows() {
  const pane = panes[activeEmaEditPane];
  if (!pane) return;
  const box = el("ema-rows-container");
  box.innerHTML = pane.emaConfig
    .map(
      (cfg, idx) => `
      <div class="ema-row" data-idx="${idx}">
        <div class="ema-row-left">
          <input type="checkbox" class="ema-chk" ${cfg.enabled ? "checked" : ""} />
          <span>EMA</span>
          <input type="number" class="ema-period-input" value="${cfg.period}" min="1" max="500" />
        </div>
        <div class="ema-row-left">
          <input type="color" class="ema-color-input" value="${cfg.color}" />
          <select class="ema-width-select">
            <option value="1" ${Number(cfg.width) === 1 ? "selected" : ""}>1px</option>
            <option value="2" ${Number(cfg.width) === 2 ? "selected" : ""}>2px</option>
            <option value="3" ${Number(cfg.width) === 3 ? "selected" : ""}>3px</option>
          </select>
        </div>
      </div>
    `
    )
    .join("");
}

function bindEvents() {
  document.addEventListener("click", (e) => {
    const menu = el("price-ctx-menu");
    if (performance.now() - priceMenuOpenedAt < 250) return;
    if (!menu.classList.contains("hidden") && !menu.contains(e.target)) {
      closePriceContextMenu();
    }
  });

  window.addEventListener("keydown", (e) => {
    if (e.target.tagName === "INPUT" || e.target.tagName === "SELECT") return;
    if (e.repeat || !priceMenuContext.code || priceMenuContext.price <= 0) return;

    if (e.altKey && e.shiftKey && e.code === "KeyB") {
      e.preventDefault();
      execCtxLimit("BUY");
    } else if (e.altKey && e.shiftKey && e.code === "KeyS") {
      e.preventDefault();
      execCtxLimit("SELL");
    } else if (e.shiftKey && !e.altKey && e.code === "KeyT") {
      e.preventDefault();
      execCtxAddOrderToTicket();
    } else if (e.altKey && !e.shiftKey && e.code === "KeyH") {
      e.preventDefault();
      execCtxDrawHLine();
    }
  });

  el("view-count-select").addEventListener("change", async (e) => {
    const vc = Math.max(1, Math.min(4, parseInt(e.target.value, 10) || 1));
    const prevVc = latestState.view_count || 1;
    if (!latestState.pane_ktypes) latestState.pane_ktypes = ["1m", "1m", "1m", "1m"];
    for (let k = prevVc; k < vc; k++) latestState.pane_ktypes[k] = "1m";
    latestState.view_count = vc;
    viewPending = 0;
    saveViewMode(vc);
    if ((latestState.focused_pane || 0) >= vc) {
      latestState.focused_pane = 0;
    }
    applyState(latestState);
    showLog(`已切换为 ${vc} View 布局`);
    await apiPost("/api/set_layout", { view_count: vc });
  });

  el("watchlist-select").addEventListener("change", (e) => {
    el("custom-symbol-input").value = "";
    const symCode = e.target.value;
    showLog(`正在加载 ${symCode} 期权链...`);
    openTChainModal(latestState?.focused_pane || 0, symCode);
  });

  el("custom-symbol-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      const raw = e.target.value.trim();
      if (!raw) return;
      const norm = raw.toUpperCase().startsWith("US.") ? raw.toUpperCase() : `US.${raw.toUpperCase()}`;
      showLog(`正在查询 ${norm} 期权链...`);
      openTChainModal(latestState?.focused_pane || 0, norm);
    }
  });

  el("open-chain-btn").addEventListener("click", () => {
    const raw = el("custom-symbol-input").value.trim();
    const sym = raw
      ? (raw.toUpperCase().startsWith("US.") ? raw.toUpperCase() : `US.${raw.toUpperCase()}`)
      : el("watchlist-select").value;
    openTChainModal(latestState?.focused_pane || 0, sym);
  });

  el("diag-btn").addEventListener("click", runConnectionDiagnostics);

  el("focused-chain-btn").addEventListener("click", () => openTChainModal(latestState?.focused_pane || 0));
  el("close-chain-modal").addEventListener("click", closeTChainModal);
  el("chain-modal").addEventListener("mousedown", (e) => {
    if (e.target === el("chain-modal")) closeTChainModal();
  });
  window.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !el("chain-modal").classList.contains("hidden")) closeTChainModal();
  });

  el("tc-expiry-select").addEventListener("change", (e) => {
    if (currentTChainData) loadTChainData(currentTChainData.underlying, e.target.value);
  });
  el("tc-pick-tag").addEventListener("click", () => openSettings("pick-group"));
  el("tc-range").addEventListener("click", (e) => { const b = e.target.closest(".seg-btn"); if (b) setTcRange(b.dataset.val); });
  el("tc-atm-btn").addEventListener("click", () => centerAtm(true));
  el("tc-refresh-btn").addEventListener("click", () => {
    if (currentTChainData) loadTChainData(currentTChainData.underlying, currentTChainData.selected_expiry);
  });

  document.querySelectorAll("#tc-side-filter .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#tc-side-filter .seg-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      tcSideFilter = btn.dataset.val;
      renderTChainModal();
    });
  });
  document.querySelectorAll("#tc-money-filter .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#tc-money-filter .seg-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      tcMoneyFilter = btn.dataset.val;
      renderTChainModal();
    });
  });

  el("btn-env-sim").addEventListener("click", async () => {
    latestState.trd_env = "SIMULATE";
    applyState(latestState);
    showLog("正在切换到 Paper Trading (模拟盘)...");
    await apiPost("/api/switch_env", { trd_env: "SIMULATE" });
  });

  el("sync-btn").addEventListener("click", () => apiPost("/api/sync"));

  el("close-ema-modal").addEventListener("click", () => el("ema-modal").classList.add("hidden"));
  el("ema-reset-btn").addEventListener("click", () => {
    const pane = panes[activeEmaEditPane];
    if (!pane) return;
    pane.emaConfig = cloneDefaultEmas();
    renderEmaModalRows();
  });
  el("save-ema-btn").addEventListener("click", () => {
    const pane = panes[activeEmaEditPane];
    if (!pane) return;
    document.querySelectorAll("#ema-rows-container .ema-row").forEach((row) => {
      const idx = Number(row.dataset.idx);
      pane.emaConfig[idx] = {
        ...pane.emaConfig[idx],
        enabled: row.querySelector(".ema-chk").checked,
        period: Math.max(1, Math.min(500, Number(row.querySelector(".ema-period-input").value) || 9)),
        color: row.querySelector(".ema-color-input").value,
        width: Number(row.querySelector(".ema-width-select").value) || 2,
      };
    });
    savePaneEmaConfig(activeEmaEditPane, pane.emaConfig);
    updatePaneIndicators(activeEmaEditPane);
    el("ema-modal").classList.add("hidden");
    showLog(`已更新窗口 W${activeEmaEditPane + 1} EMA 指标`);
  });

  el("ticket-sell-box").addEventListener("click", () => {
    ticketPriceAutoSync = true;
    setTicketSide("SELL");
  });
  el("ticket-buy-box").addEventListener("click", () => {
    ticketPriceAutoSync = true;
    setTicketSide("BUY");
  });

  el("fill-bid-btn").addEventListener("click", () => {
    const code = latestState?.pane_codes?.[latestState?.focused_pane || 0] || "";
    const bid = Number(latestState?.quotes?.[code]?.bid || 0);
    if (bid > 0) {
      ticketPriceAutoSync = false;
      el("ticket-price-input").value = bid.toFixed(2);
      refreshTicketCalculations();
    }
  });
  el("fill-mid-btn").addEventListener("click", () => {
    const code = latestState?.pane_codes?.[latestState?.focused_pane || 0] || "";
    const mid = Number(latestState?.quotes?.[code]?.mid || 0);
    if (mid > 0) {
      ticketPriceAutoSync = false;
      el("ticket-price-input").value = roundOptionPrice(code, mid).toFixed(2);
      refreshTicketCalculations();
    }
  });
  el("fill-ask-btn").addEventListener("click", () => {
    const code = latestState?.pane_codes?.[latestState?.focused_pane || 0] || "";
    const ask = Number(latestState?.quotes?.[code]?.ask || 0);
    if (ask > 0) {
      ticketPriceAutoSync = false;
      el("ticket-price-input").value = ask.toFixed(2);
      refreshTicketCalculations();
    }
  });

  document.querySelectorAll("#order-type-tabs .tv-tab").forEach((tab) => {
    tab.addEventListener("click", () => setTicketOrderType(tab.dataset.otype));
  });

  el("ticket-price-input").addEventListener("input", () => {
    ticketPriceAutoSync = false;
    refreshTicketCalculations();
  });
  el("price-minus-btn").addEventListener("click", () => {
    const code = latestState?.pane_codes?.[latestState?.focused_pane || 0] || "";
    const cur = Number(el("ticket-price-input").value || 0);
    const step = getTickSize(code, cur);
    ticketPriceAutoSync = false;
    el("ticket-price-input").value = Math.max(step, roundOptionPrice(code, cur - step)).toFixed(2);
    refreshTicketCalculations();
  });
  el("price-plus-btn").addEventListener("click", () => {
    const code = latestState?.pane_codes?.[latestState?.focused_pane || 0] || "";
    const cur = Number(el("ticket-price-input").value || 0);
    const step = getTickSize(code, cur);
    ticketPriceAutoSync = false;
    el("ticket-price-input").value = roundOptionPrice(code, cur + step).toFixed(2);
    refreshTicketCalculations();
  });
  el("price-mode-toggle").addEventListener("click", () => {
    ticketPriceAutoSync = !ticketPriceAutoSync;
    refreshTicketCalculations();
    showLog(ticketPriceAutoSync ? "价格已切换为自动跟随最新盘口" : "价格已锁定为手动固定值");
  });

  document.querySelectorAll(".qty-chip").forEach((btn) => {
    btn.addEventListener("click", () => {
      el("qty-input").value = btn.dataset.qty;
      refreshTicketCalculations();
    });
  });
  el("qty-minus-btn").addEventListener("click", () => {
    el("qty-input").value = Math.max(1, (parseInt(el("qty-input").value, 10) || 1) - 1);
    refreshTicketCalculations();
  });
  el("qty-plus-btn").addEventListener("click", () => {
    el("qty-input").value = Math.min(10, (parseInt(el("qty-input").value, 10) || 1) + 1);
    refreshTicketCalculations();
  });
  el("qty-input").addEventListener("input", refreshTicketCalculations);

  el("exits-acc-toggle").addEventListener("click", () => {
    const body = el("exits-acc-body");
    const hidden = body.classList.toggle("hidden");
    el("exits-acc-arrow").textContent = hidden ? "⌄" : "⌃";
  });
  el("extra-acc-toggle").addEventListener("click", () => {
    const body = el("extra-acc-body");
    const hidden = body.classList.toggle("hidden");
    el("extra-acc-arrow").textContent = hidden ? "⌄" : "⌃";
  });

  for (const id of EXIT_FIELDS) {
    const onEdit = () => {
      if (id === "tp2-enabled-chk" && el(id).checked) el("tp-enabled-chk").checked = true; // TP2 依附于 TP1
      markExitsEdited();
      refreshTicketCalculations();
    };
    el(id).addEventListener("change", onEdit);
    el(id).addEventListener("input", onEdit);
  }
  el("dte-badge").addEventListener("click", () => {
    applyDtePreset();
    refreshTicketCalculations();
    if (exitsPreset.key) showLog(`已套用 ${presetName(exitsPreset.key)}`);
  });

  el("add-level-btn").addEventListener("click", () => {
    for (const role of ["tp", "tp2", "sl"]) el(`${role}-enabled-chk`).checked = true;
    markExitsEdited();
    refreshTicketCalculations();
    showLog("已启用 TP1 / TP2 Runner 与止损");
  });

  el("attach-bracket-btn").addEventListener("click", async () => {
    if (!latestState) return;
    const code = latestState.pane_codes?.[latestState.focused_pane || 0];
    if (!code) return;
    const pos = (latestState.positions || []).find((p) => p.code === code && p.qty > 0 && p.side !== "SHORT");
    const refCost = pos?.cost_price || Number(el("ticket-price-input").value || 0);
    const ex = computeExitPrices(refCost, code, pos?.qty);
    const { tpOn, slOn, slPrice } = ex;
    if (!tpOn && !slOn) {
      showLog("请先打开 Take profit 或 Stop loss 开关", true);
      return;
    }
    await apiPost("/api/place_bracket", {
      code,
      ...tpPayload(ex),
      sl_price: slOn ? slPrice : 0,
    });
  });

  el("main-submit-btn").addEventListener("click", async () => {
    if (buttonCooldown || !latestState) return;
    const code = latestState.pane_codes?.[latestState.focused_pane || 0];
    if (!code) return;

    buttonCooldown = true;
    setTimeout(() => (buttonCooldown = false), 120);

    if (ticketSide === "SELL" && sellBlocked(code)) return showLog(sellBlocked(code), true);
    if (riskBlocked(ticketSide)) return;
    const qty = orderQty(code, ticketSide);
    const inputPrice = Number(el("ticket-price-input").value || 0);
    const q = latestState.quotes?.[code] || {};
    const effPrice = ticketEffPrice(code);
    if (ticketOrderType !== "MARKET" && !(inputPrice > 0)) { showLog("请输入有效的限价"); return; }
    const ex = computeExitPrices(effPrice, code, qty);

    const payload = {
      code,
      side: ticketSide,
      qty,
      price_mode: ticketOrderType === "MARKET" ? (ticketSide === "BUY" ? "ASK" : "BID") : "CUSTOM",
      custom_price: ticketOrderType === "MARKET" ? null : inputPrice,
      order_type: ticketOrderType,
      aux_price: ticketOrderType === "STOP" ? inputPrice : null,
      time_in_force: el("tif-select").value,
      fill_outside_rth: el("rth-chk").checked,
      ...tpPayload(ex),
      sl_price: ex.slOn ? ex.slPrice : null,
    };
    await aoPost("/api/place_order", payload, code, ticketSide, ticketOrderType === "MARKET" ? "MARKET" : ticketOrderType === "STOP" ? "STOP" : "LIMIT", qty, ticketOrderType === "MARKET" ? 0 : inputPrice);
  });

  document.querySelectorAll("[data-side]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      if (buttonCooldown || !latestState) return;
      const code = latestState.pane_codes?.[latestState.focused_pane || 0];
      if (!code) return;

      buttonCooldown = true;
      setTimeout(() => (buttonCooldown = false), 120);

      if (btn.dataset.side === "SELL" && sellBlocked(code)) return showLog(sellBlocked(code), true);
      if (riskBlocked(btn.dataset.side)) return;
      const qty = orderQty(code, btn.dataset.side);
      const qq = latestState.quotes?.[code] || {};
      const refPx = { BID: qq.bid, ASK: qq.ask, MID: qq.mid }[String(btn.dataset.mode).replace("AGGRESSIVE_", "").replace(/^(BUY|SELL)$/, "")] || 0;
      await aoPost("/api/place_order", {
        code,
        side: btn.dataset.side,
        qty,
        price_mode: btn.dataset.mode,
      }, code, btn.dataset.side, "LIMIT", qty, Number(refPx) || 0);
    });
  });

  el("flatten-btn").addEventListener("click", () => quickFlattenFocused());

  // 全局快捷键: Alt+F / Alt+X 市价全平当前合约并撤单；Alt+M 按当前方向与张数市价成交
  window.addEventListener("keydown", (e) => {
    const tag = e.target.tagName;
    if (tag === "INPUT" || tag === "SELECT" || tag === "TEXTAREA" || e.repeat) return;
    if (e.altKey && !e.shiftKey && !e.ctrlKey && (e.code === "KeyF" || e.code === "KeyX")) {
      e.preventDefault();
      quickFlattenFocused();
    } else if (e.altKey && !e.shiftKey && !e.ctrlKey && e.code === "KeyM") {
      e.preventDefault();
      quickMarketOrder();
    }
  });
}

// 每个初始化步骤独立容错：任何一步异常都不会阻断后续的事件绑定与数据推送
// 实盘切换弹窗: 独立于 bindEvents 绑定 (其他绑定异常不影响此处)，带 loading 与明确的成功/失败反馈
function bindRealModal() {
  const modal = el("real-modal");
  const btn = el("confirm-real-btn");
  const pwdInput = el("real-unlock-pwd");
  let msgBox = el("real-modal-msg");
  if (!msgBox) {
    msgBox = document.createElement("div");
    msgBox.id = "real-modal-msg";
    msgBox.className = "real-modal-msg";
    modal.querySelector(".ema-body").appendChild(msgBox);
  }
  let busy = false;
  const setMsg = (text, kind) => {
    msgBox.textContent = text || "";
    msgBox.className = `real-modal-msg ${kind || ""}`;
  };
  const open = () => {
    setMsg("", "");
    btn.disabled = false;
    btn.textContent = "确认切换实盘";
    modal.classList.remove("hidden");
    setTimeout(() => pwdInput.focus(), 30);
  };
  const close = () => {
    if (busy) return;
    modal.classList.add("hidden");
    pwdInput.value = "";
  };
  const confirmSwitch = async () => {
    if (busy) return;
    busy = true;
    btn.disabled = true;
    btn.textContent = "⏳ 正在切换…";
    setMsg("正在切换至实盘账户…", "pending");
    showLog("正在切换至实盘账户…");
    let res;
    try {
      const resp = await fetch("/api/switch_env", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ trd_env: "REAL", unlock_pwd: pwdInput.value.trim() }),
      });
      res = await resp.json();
    } catch (exc) {
      res = { ok: false, error: `无法连接本地服务: ${exc}` };
    }
    busy = false;
    btn.disabled = false;
    btn.textContent = "确认切换实盘";
    if (res && res.ok) {
      showLog(res.message || "已切换至实盘账户");
      latestState.trd_env = "REAL";
      if (res.account_info) latestState.account_info = res.account_info;
      applyState(latestState);
      close();
      apiPost("/api/sync");
    } else {
      const err = (res && res.error) || "切换失败 (未知原因)";
      setMsg(`❌ ${err}`, "error");
      showLog(`实盘切换失败: ${err}`, true);
    }
  };

  el("btn-env-real").addEventListener("click", open);
  el("close-real-modal").addEventListener("click", close);
  el("cancel-real-btn").addEventListener("click", close);
  btn.addEventListener("click", (e) => {
    e.preventDefault();
    e.stopPropagation();
    confirmSwitch();
  });
  pwdInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); confirmSwitch(); }
    if (e.key === "Escape") close();
  });
}

// ================= 7. 账户 HUD / Paper·LIVE 警戒 / 风控熔断 / 每日目标 / 尾盘 Lotto =================
const RISK_CFG_KEY = "desk_risk_cfg_v1";
const RISK_SEEN_KEY = "desk_risk_seen_v1";
const money = (v, sign = false) => `${v < 0 ? "-" : sign && v > 0 ? "+" : ""}$${Math.abs(Number(v) || 0).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
const pctText = (v, sign = true) => `${v < 0 ? "-" : sign && v > 0 ? "+" : ""}${Math.abs(Number(v) || 0).toFixed(2)}%`;
const riskLocked = () => Boolean(latestState.risk?.locked);
function lottoOn() { return Boolean(latestState.lotto?.active); }
const lottoSettings = () => latestState.lotto?.settings || {};
const lottoPreset = () => { const s = lottoSettings(); return { sl: s.sl_pct ?? 35, tp1: s.tp1_pct ?? 30, ratio: s.tp1_ratio ?? 70, tp2: s.tp2_pct ?? 80 }; };
const presetName = (key) => (key === "lotto" ? "⚡ 尾盘快跑预设" : DTE_NAMES[key]);

// 买入入口统一前端拦截 (后端 check_risk_lockout 才是权威)
function riskBlocked(side) {
  if (String(side).toUpperCase() === "BUY" && budgetBlocked()) {
    showLog(budgetBlocked(), true);
    return true;
  }
  if (String(side).toUpperCase() !== "BUY" || !riskLocked()) return false;
  showLog(latestState.risk.lock_msg || "⛔ 风控熔断中，今日禁止新开仓", true);
  return true;
}

function renderAccountHud() {
  const acc = latestState.account_info || {};
  const rk = latestState.risk || {};
  const env = curTrdEnv().toUpperCase();
  const pill = el("account-balance-pill");
  if (!(acc.total_assets > 0 || acc.power > 0)) {
    pill.innerHTML = `<span class="hud-empty">${env === "REAL" ? "实盘账户" : "Paper Trading"} · 等待账户数据</span>`;
    return;
  }
  const has = rk.start_equity > 0 || rk.fee_orders > 0 || Number(rk.gross_pnl) !== 0;
  const net = Number(rk.net_pnl ?? rk.daily_pnl) || 0;
  const cls = !has ? "flat" : net >= 0 ? "up" : "down";
  const fst = rk.fee_status || "est", region = rk.region || feeCfg.region;
  const ftag = env === "REAL" ? (rk.fee_pending > 0 ? "API 结算中..." : fst === "warn" ? "API 实扣 · 偏差 ⚠" : fst === "verified" ? "API 实扣 ✓" : rk.fee_orders ? "预估 (API 不可用)" : "API 实扣") : `${region} · 预估`;
  pill.innerHTML = `<div class="hud-card">
    <span class="hud-eq"><small>净资产 Net Equity</small><b id="hud-eq-val">${money(acc.total_assets)}</b></span>
    <span class="hud-pair" id="hud-pair">
      <span class="hud-pnl ${cls}" id="hud-pnl-badge"><small>今日净收益 Net P&amp;L</small><span>${has ? `${money(net, true)} (${pctText(rk.start_equity > 0 ? (net / rk.start_equity) * 100 : 0)})` : "--"}</span></span>
      <span class="hud-fee ${fst}" id="hud-fee-badge"><small>今日手续费 Fees</small><span>${money(-Math.abs(rk.total_fees || 0))}</span><em class="hud-fee-tag ${fst}">${ftag}</em></span>
    </span>
    <span class="hud-bp"><small>购买力 BP</small><span id="hud-bp-val">${money(acc.power)}</span></span></div>`;
  if (el("fee-pop") && !el("fee-pop").classList.contains("hidden")) fillFeePop();
}

// 净收益 / 手续费对账浮层 (挂载到 body，防止被顶栏裁切)
function feeCardHtml(rk) {
  const env = curTrdEnv().toUpperCase(), real = env === "REAL", region = rk.region || feeCfg.region, p = rk.fee_parts || {};
  const row = (k, v, cls = "") => `<div class="tip-row"><span>${k}</span><b class="${cls}">${v}</b></div>`;
  const warn = (rk.fee_warnings || []).map((w) => `<div class="fee-warn-line">${w}</div>`).join("");
  const srcLine = real ? `<div class="tip-sub fee-src ${rk.fee_pending > 0 ? "pending" : rk.fee_status === "verified" ? "verified" : ""}">手续费来源：${rk.fee_pending > 0 ? `API 结算中... (${rk.fee_pending} 笔刚成交订单 order_fee_query 暂未落账，暂按 $0 计，+3s/+15s/+60s 自动重查)` : rk.fee_status === "est" && rk.fee_orders ? "预估 (order_fee_query 不可用，已降级为本地估算)" : "API 实扣 (OpenD order_fee_query · 券商账单)"}</div>` : "";
  return `<div class="tip-title">今日对账 · ${real ? "实盘" : `[${region} · 模拟按区计算]`} (${rk.date || ""} ET)</div>${srcLine}
    ${row("今日毛收益 (Gross P&L)", money(rk.gross_pnl, true), (rk.gross_pnl || 0) < 0 ? "down" : "up")}
    ${row("今日总手续费 (Total Fees)", money(-Math.abs(rk.total_fees || 0)), "fee-neg")}
    <div class="tip-sub">佣金 $${(p.commission || 0).toFixed(2)} · 平台费 $${(p.platform || 0).toFixed(2)} · 合约费 $${(p.contract || 0).toFixed(2)} · 交收费 $${(p.settlement || 0).toFixed(2)} · 交易所费 $${(p.exchange || 0).toFixed(2)} · 监管规费 $${(p.regulatory || 0).toFixed(2)}${p.other ? ` · 其他 $${p.other.toFixed(2)}` : ""}</div>
    <div class="tip-sep"></div>
    ${row("今日净收益 (Net P&L)", money(rk.net_pnl, true), (rk.net_pnl || 0) < 0 ? "down" : "up")}
    <div class="tip-sub">毛收益 ${money(rk.gross_pnl, true)} − 手续费 $${Math.abs(rk.total_fees || 0).toFixed(2)} = 净收益 ${money(rk.net_pnl, true)}</div>
    ${real ? `<div class="tip-sep"></div>${row("API 已落账订单", `${rk.fee_verified || 0}/${rk.fee_orders || 0} 笔`)}${row("本地预估 vs API 实扣偏差 (仅对照)", money(rk.fee_diff_total || 0, true))}
      <button type="button" class="btn btn-secondary" id="fee-verify-btn">刷新实扣手续费 (重查 API)</button>`
    : `<div class="tip-sub">当前按 [${region}] 地区费率计算（模拟盘原始净值变动 ${rk.equity_delta === null || rk.equity_delta === undefined ? "--" : money(rk.equity_delta, true)} 仅供参考）</div>
      ${row("压力测试净收益 (每笔市价单额外扣 2 ticks 滑点)", money(rk.stress_net ?? rk.net_pnl, true), (rk.stress_net ?? 0) < 0 ? "down" : "up")}
      ${row("模拟账户原始净值变动", `${rk.equity_delta === null || rk.equity_delta === undefined ? "--" : money(rk.equity_delta, true)} (含券商模拟盘默认扣费)`)}`}
    ${real ? rawFeeHtml(rk) : ""}
    ${warn}`;
}
function rawFeeHtml(rk) {
  const raw = rk.fee_raw || [];
  if (!raw.length) return "";
  const esc = (s) => String(s).replace(/[&<>]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" })[c]);
  return `<div class="tip-sep"></div><div class="tip-sub">API 实扣 · fee_details 原始分项 (order_fee_query)</div>` + raw.map((r) =>
    `<div class="tip-sub"><b>${esc(r.code)} ${esc(r.side)}×${r.qty}</b> API 实扣 $${Number(r.actual).toFixed(2)} (本地预估仅对照 $${Number(r.est).toFixed(2)})<br>${(r.details || []).map((d) => Array.isArray(d) ? `${esc(d[0])} $${Number(d[1]).toFixed(2)}` : esc(d)).join(" · ")}</div>`).join("");
}
let feePopHide = 0;
function fillFeePop() {
  const pop = el("fee-pop"), rk = latestState.risk;
  if (!pop || !rk) return;
  pop.innerHTML = feeCardHtml(rk);
  pop.querySelector("#fee-verify-btn")?.addEventListener("click", () => verifyFees());
}
function showFeePop() {
  clearTimeout(feePopHide);
  let pop = el("fee-pop");
  if (!pop) {
    pop = document.createElement("div");
    pop.id = "fee-pop"; pop.className = "fee-pop hidden";
    pop.addEventListener("mouseenter", () => clearTimeout(feePopHide));
    pop.addEventListener("mouseleave", hideFeePop);
    document.body.appendChild(pop);
  }
  const anchor = el("hud-pair");
  if (!anchor || !latestState.risk) return;
  fillFeePop();
  pop.classList.remove("hidden");
  const r = anchor.getBoundingClientRect(), w = pop.offsetWidth, h = pop.offsetHeight;
  pop.style.left = `${Math.max(8, Math.min(r.left, window.innerWidth - w - 8))}px`;
  pop.style.top = `${Math.max(8, Math.min(r.bottom + 6, window.innerHeight - h - 8))}px`;
}
function hideFeePop() { clearTimeout(feePopHide); feePopHide = setTimeout(() => el("fee-pop")?.classList.add("hidden"), 160); }
async function verifyFees() {
  const res = await apiPost("/api/fee_verify");
  showLog(res?.skipped ? "仅实盘支持费用复验" : res?.throttled ? "复验冷却中 (>=4s)，请稍后" : `已发起实盘手续费重查 (order_fee_query 批量 ${res?.queried || 0} 笔)`);
  return res;
}
function bindTicketRisk() {
  el("risk-on-chk").addEventListener("change", (e) => saveGuard({ risk_per_trade_on: e.target.checked }));
  el("risk-usd-input").addEventListener("change", (e) => saveGuard({ max_risk_usd: Number(e.target.value) || 150 }));
  el("risk-fill-btn").addEventListener("click", () => {
    const q = Number(el("risk-fill-btn").dataset.qty);
    if (q > 0) { el("qty-input").value = q; refreshTicketCalculations(); renderAllOverlays(); }
  });
}
function bindFeeUi() {
  bindTicketRisk();
  const pill = el("account-balance-pill");
  pill.addEventListener("mouseover", (e) => { if (e.target.closest("#hud-pair")) showFeePop(); });
  pill.addEventListener("mouseout", (e) => { if (e.target.closest("#hud-pair") && !e.relatedTarget?.closest?.("#hud-pair, #fee-pop")) hideFeePop(); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") el("fee-pop")?.classList.add("hidden"); });
}
// 地区 / 费率参数变化: 无需刷新，立即重算依赖费用的界面
function feeChanged() {
  try { refreshTicketCalculations(); renderAllOverlays(); renderWorkingOrders(); renderPositionsPanel(); renderRiskHud(); renderAccountHud(); renderFeeSettings(); } catch (_) { /* 初始化阶段部分界面尚未就绪 */ }
}

function renderEnvStrip() {
  const env = curTrdEnv().toUpperCase();
  const real = env === "REAL";
  document.body.dataset.env = env;
  const tail = latestState.acc_tail || (String(latestState.acc_label || "").match(/\((\d+)\)\s*$/) || [])[1] || "";
  const badge = el("env-badge");
  if (badge) {
    badge.className = `env-badge ${real ? "real" : "paper"}`;
    badge.textContent = real ? `🔴 REAL${tail ? ` · ${tail.slice(-4)}` : ""}` : "🧪 PAPER 模拟盘";
    badge.title = real ? `当前为真实资金账户${tail ? ` (尾号 ${tail.slice(-4)})` : ""}，所有下单将动用真实资金；请核对该尾号与手机 App 是否为同一账户` : "当前为模拟盘 (Paper Trading)";
  }
}

function renderRiskHud() {
  const rk = latestState.risk;
  const strip = el("hud-strip");
  if (!strip || !rk) return;
  const s = rk.settings || {};
  const disp = s.target_display || "both";
  const prog = Math.min(1, rk.target_progress || 0);
  const tgtPct = rk.start_equity > 0 && rk.target_usd > 0 ? (rk.target_usd / rk.start_equity) * 100 : 0;
  const part = (usd, pct) => (disp === "usd" ? `${money(usd, true)} / ${money(s.daily_profit_target_usd)}` : disp === "pct" ? `${pctText(pct)} / +${s.daily_profit_target_pct.toFixed(1)}%` :
    `${money(usd, true)} / ${money(rk.target_usd)} (${pctText(pct)} / +${tgtPct.toFixed(1)}%)`);
  const hasTgt = rk.target_usd > 0;
  const reached = hasTgt && (rk.target_progress || 0) >= 1;
  el("hud-target-fill").style.width = `${Math.round(prog * 100)}%`;
  el("hud-target").classList.toggle("reached", reached);
  el("hud-target-txt").innerHTML = !hasTgt ? "未设置每日目标" : `今日目标 <b>${Math.floor((rk.target_progress || 0) * 100)}%</b> · ${part(rk.daily_pnl, rk.daily_pnl_pct)}`;
  el("hud-goal-badge").classList.toggle("hidden", !(reached && s.target_alert));
  const used = Math.min(1, rk.loss_used || 0);
  const lossEl = el("hud-loss");
  lossEl.dataset.level = rk.loss_limit_usd > 0 ? (rk.locked && rk.reasons?.some((r) => r.startsWith("MAX_LOSS")) ? "hit" : used >= 0.75 ? "danger" : used >= 0.4 ? "warn" : "safe") : "off";
  el("hud-loss-fill").style.width = `${Math.round(used * 100)}%`;
  el("hud-loss-txt").textContent = rk.loss_limit_usd > 0 ? `距 Max Loss 熔断剩 ${money(rk.loss_left_usd)} (-${rk.loss_left_pct.toFixed(1)}%)` : "日亏限制未启用";
  el("hud-wl").textContent = `${rk.wins}W - ${rk.losses}L`;
  const n = Math.max(1, rk.max_streak || 3);
  const cl = rk.consecutive_losses || 0;
  const dots = el("hud-dots");
  dots.innerHTML = Array.from({ length: n }, (_, i) => `<i class="${i < cl ? "on" : ""}"></i>`).join("") + `<span>(${cl}/${n})</span>`;
  dots.className = `hud-dots${rk.streak_on ? "" : " muted"}${rk.streak_on && cl > 0 && cl >= n - 1 ? " warn" : ""}${rk.streak_on && cl >= n ? " hit" : ""}`;
  dots.title = rk.streak_on ? `连续亏损 ${cl} / ${n} 笔，达到 ${n} 笔将禁止新开仓` : "连亏限制仅对实盘生效 (模拟盘可在设置中开启)";
  const tip = el("hud-tip");
  const rows = (rk.trades || []).map((t, i) => `<div class="tip-row"><span>${i + 1}. ${(t.code || "").replace("US.", "")} · ${(t.closed_at || "").slice(11, 19)}</span><b class="${t.net_pnl < 0 ? "down" : "up"}">净 ${money(t.net_pnl, true)}<small class="tip-sub-inline">（毛 ${money(t.gross_pnl ?? t.net_pnl, true)} / 费 ${money(-(t.fees || 0))} [${t.fee_verified ? "已复验" : "预估"}]）</small></b></div>`).join("");
  tip.innerHTML = `<div class="tip-title">今日已完结交易 · 净收益 (${rk.env === "REAL" ? "实盘" : "模拟盘"} · ${rk.date} ET)</div>${rows || '<div class="tip-empty">暂无完结交易</div>'}
    <div class="tip-sep"></div><div class="tip-row"><span>今日初始净值${rk.calibrated ? " (已校准)" : ""}</span><b>${rk.start_equity > 0 ? money(rk.start_equity) : "--"}</b></div>
    <div class="tip-row"><span>日亏上限</span><b>${s.max_loss_usd_on ? money(s.max_loss_usd) : "关"} ${s.max_loss_pct_on ? `/ ${s.max_loss_pct}%` : ""}</b></div>
    <div class="tip-row"><span>连亏上限</span><b>${rk.streak_on ? `${rk.max_streak} 笔` : "未启用"}</b></div>
    <div class="tip-row"><span>每日目标</span><b>${money(s.daily_profit_target_usd)} / ${s.daily_profit_target_pct}%</b></div>`;
}

let lastLocked = false;
function renderRiskLock() {
  const rk = latestState.risk;
  if (!rk) return;
  const locked = rk.locked;
  document.body.classList.toggle("risk-locked", locked);
  const banner = el("risk-banner");
  banner.classList.toggle("hidden", !locked);
  if (locked) {
    const loss = rk.reasons.some((r) => r.startsWith("MAX_LOSS"));
    const streak = rk.reasons.includes("CONSECUTIVE_LOSS");
    banner.querySelector("span").textContent = `⛔ 风控熔断已触发：${[streak ? `${rk.env === "REAL" ? "实盘" : "模拟盘"}已连续亏损 ${rk.consecutive_losses} 笔` : "", loss ? `已达当日 Max Loss（${money(rk.daily_pnl)}）` : ""].filter(Boolean).join(" / ")}。已禁止新开仓，已有持仓仍可正常平仓。`;
    if (ctCfg.oneClick) { setOneClick(false); renderCtControls(); }
    const seen = readStore(RISK_SEEN_KEY);
    const key = `${rk.env}:${rk.date}`;
    if (String(rk.locked_ts) !== String(seen[key])) {
      writeStore(RISK_SEEN_KEY, { ...seen, [key]: String(rk.locked_ts) });
      el("risk-modal-body").innerHTML = `<p class="risk-reason">${rk.lock_msg}</p>
        <div class="tip-row"><span>当日盈亏</span><b class="${rk.daily_pnl < 0 ? "down" : "up"}">${money(rk.daily_pnl, true)} (${pctText(rk.daily_pnl_pct)})</b></div>
        <div class="tip-row"><span>今日初始净值</span><b>${money(rk.start_equity)}</b></div>
        <div class="tip-row"><span>连续亏损</span><b>${rk.consecutive_losses} 笔</b></div>
        ${(rk.trades || []).slice(-5).map((t) => `<div class="tip-row"><span>${(t.code || "").replace("US.", "")} ${(t.closed_at || "").slice(11, 19)}</span><b class="${t.net_pnl < 0 ? "down" : "up"}">${money(t.net_pnl, true)}</b></div>`).join("")}
        <p class="risk-note">已禁止新开仓 / 加仓；平仓、全平、撤单、止盈止损仍然正常。可在「设置 → 风控与目标」中调整或解除。</p>`;
      el("risk-modal").classList.remove("hidden");
    }
  }
  // 买入按钮统一置灰
  document.querySelectorAll('[data-side="BUY"]').forEach((b) => {
    if (b.dataset.rawText === undefined) b.dataset.rawText = b.textContent;
    b.disabled = locked || Boolean(b.dataset.budgetBlock);
    b.textContent = locked ? "风控锁定" : b.dataset.rawText;
    b.title = locked ? rk.lock_msg : b.dataset.budgetBlock || "";
  });
  const sub = el("main-submit-btn");
  if (locked && ticketSide === "BUY") {
    sub.disabled = true;
    el("submit-main-txt").textContent = "风控锁定";
    el("submit-sub-txt").textContent = "⛔ 今日禁止新开仓 · 仍可平仓";
  }
  if (locked !== lastLocked) { lastLocked = locked; renderAllPaneTrade(); }
}

let lastLotto = false;
function renderLottoUi() {
  const lt = latestState.lotto;
  if (!lt) return;
  const on = lt.active;
  const badge = el("lotto-badge");
  badge.className = `lotto-badge${on ? " on" : ""}`;
  badge.textContent = on ? "⚡ 尾盘模式 ON" : "⚡ 尾盘模式";
  badge.title = on ? `尾盘 Lotto 模式进行中 (美东 ${lt.et})，点击退出` : `美东 15:30 自动开启${lt.settings.auto ? "" : " (已关闭自动)"}，点击手动开启`;
  const bar = el("lotto-bar");
  bar.classList.toggle("hidden", !on);
  if (on) {
    const s = lt.settings;
    const pair = lt.pair;
    bar.querySelector(".lotto-msg").textContent = lt.pending
      ? "⚡ 已进入尾盘模式 — W1 / W2 有持仓或挂单，未自动切换。"
      : `⚡ 尾盘 Lotto 模式 · ${lottoDteText(pair)} ${pair?.expiry || ""} · ${pair && !pair.inside ? "区间内无合约，取最接近 · " : ""}${lottoSymName(s.underlying)} ${lottoIsIdx(s.underlying) ? "0DTE 低价" : "远虚值低价"} Call(W1) / Put(W2) · 快跑预设 TP1 +${s.tp1_pct}% (${s.tp1_ratio}%) / TP2 +${s.tp2_pct}% / SL −${s.sl_pct}%`;
    const load = el("lotto-load-btn");
    load.classList.toggle("hidden", !lt.pending);
    load.textContent = `⚡ 已进入尾盘模式 — 点击一键加载 ${lottoIsIdx(s.underlying) ? "0DTE SPXW" : "1DTE"} Lotto 合约`;
    bar.querySelectorAll("[data-lotto-und]").forEach((b) => b.classList.toggle("active", b.dataset.lottoUnd === s.underlying));
  }
  const quick = el("lotto-quick");
  if (quick) quick.classList.toggle("hidden", !on);
  document.body.classList.toggle("lotto-on", on);
  syncCloseClock(); renderCloseClock(); renderLottoHint(); updateLottoMktHint();
  if (on !== lastLotto) {
    const wasOn = lastLotto;
    lastLotto = on;
    if (on) lottoHintFold = false; // 下次进入尾盘恢复提示条
    else if (wasOn) loadDefaultPair(false); // 退出尾盘: 空仓时恢复常规 2-View 选约 (有持仓/挂单则保持不动)
    const code = focusedCode();
    if (code && exitsPreset.code === code) syncDtePreset(code);
    if (!el("chain-modal").classList.contains("hidden") && currentTChainData) renderTChainModal();
  }
}

function updateLottoWarn(code, qty, price) {
  const w = el("lotto-warn");
  if (!w) return;
  const max = Number(lottoSettings().max_usd || 0);
  const cost = qty * price * 100;
  const show = lottoOn() && max > 0 && ticketSide === "BUY" && cost > max + 1e-9;
  w.classList.toggle("hidden", !show);
  if (show) w.textContent = `⚠ 本单约 ${money(cost)}，超过尾盘建议最大投入 ${money(max)} (仅提醒，不阻止下单)`;
}

// ---------- 设置面板: 风控与目标 / 尾盘模式 ----------
const SET_NUM = (id, v) => { const x = el(id); if (x && document.activeElement !== x) x.value = String(v); };
const SET_CHK = (id, v) => { const x = el(id); if (x && document.activeElement !== x) x.checked = Boolean(v); };
function renderRiskSettings() {
  const rk = latestState.risk, lt = latestState.lotto;
  if (!rk || !el("rk-usd")) return;
  const s = rk.settings;
  el("rk-env-tag").textContent = rk.env === "REAL" ? "实盘 (LIVE)" : "模拟盘 (PAPER)";
  SET_CHK("rk-usd-on", s.max_loss_usd_on); SET_NUM("rk-usd", s.max_loss_usd);
  SET_CHK("rk-pct-on", s.max_loss_pct_on); SET_NUM("rk-pct", s.max_loss_pct);
  SET_CHK("rk-streak-on", rk.streak_on); el("rk-streak-on").disabled = rk.env === "REAL"; SET_NUM("rk-streak-n", s.max_consecutive_losses);
  SET_NUM("rk-tgt-usd", s.daily_profit_target_usd); SET_NUM("rk-tgt-pct", s.daily_profit_target_pct);
  if (document.activeElement !== el("rk-tgt-mode")) el("rk-tgt-mode").value = s.target_display;
  SET_CHK("rk-tgt-alert", s.target_alert);
  el("rk-state").textContent = rk.locked ? `🔒 已锁定：${rk.lock_msg}` : `🟢 未锁定 · 今日初始净值 ${rk.start_equity > 0 ? money(rk.start_equity) : "--"}${rk.calibrated ? " (已校准)" : ""} · 连亏 ${rk.consecutive_losses}/${rk.max_streak}`;
  el("rk-reeval-btn").disabled = !rk.locked; el("rk-unlock-btn").disabled = !rk.locked;
  writeStore(RISK_CFG_KEY, { ...readStore(RISK_CFG_KEY), [rk.env]: s });
  if (!lt) return;
  const t = lt.settings;
  SET_CHK("lt-auto", t.auto); el("lt-manual").checked = lt.active;
  if (document.activeElement !== el("lt-mode")) el("lt-mode").value = t.mode;
  for (const [id, k] of [["lt-qqq-lo", "qqq_lo"], ["lt-qqq-hi", "qqq_hi"], ["lt-iwm-lo", "iwm_lo"], ["lt-iwm-hi", "iwm_hi"], ["lt-spy-lo", "spy_lo"], ["lt-spy-hi", "spy_hi"], ["lt-spx-lo", "spx_lo"], ["lt-spx-hi", "spx_hi"], ["lt-d-lo", "delta_lo"], ["lt-d-hi", "delta_hi"],
    ["lt-tp1", "tp1_pct"], ["lt-ratio", "tp1_ratio"], ["lt-tp2", "tp2_pct"], ["lt-sl", "sl_pct"], ["lt-trail-pct", "trail_pct"], ["lt-max", "max_usd"]]) SET_NUM(id, t[k]);
  SET_CHK("lt-be", t.be); SET_CHK("lt-trail", t.trail);
  if (el("cc-sound") && document.activeElement !== el("cc-sound")) el("cc-sound").value = ccCfg.sound;
  document.querySelectorAll("#lotto-group [data-lotto-und]").forEach((b) => b.classList.toggle("active", b.dataset.lottoUnd === t.underlying));
}

async function saveRiskSettings() {
  const g = (id) => Number(el(id).value);
  const res = await apiPost("/api/risk_settings", { env: curTrdEnv(), settings: {
    max_loss_usd_on: el("rk-usd-on").checked, max_loss_usd: g("rk-usd"), max_loss_pct_on: el("rk-pct-on").checked, max_loss_pct: g("rk-pct"),
    loss_streak_on: el("rk-streak-on").checked, max_consecutive_losses: g("rk-streak-n"),
    daily_profit_target_usd: g("rk-tgt-usd"), daily_profit_target_pct: g("rk-tgt-pct"), target_display: el("rk-tgt-mode").value, target_alert: el("rk-tgt-alert").checked,
  } });
  if (res.ok && res.risk) { latestState.risk = res.risk; applyRiskUi(); }
}
async function saveLottoSettings(extra = {}) {
  const g = (id) => Number(el(id).value);
  const res = await apiPost("/api/lotto_mode", { settings: {
    auto: el("lt-auto").checked, mode: el("lt-mode").value, underlying: lottoSettings().underlying,
    qqq_lo: g("lt-qqq-lo"), qqq_hi: g("lt-qqq-hi"), iwm_lo: g("lt-iwm-lo"), iwm_hi: g("lt-iwm-hi"),
    spy_lo: g("lt-spy-lo"), spy_hi: g("lt-spy-hi"), spx_lo: g("lt-spx-lo"), spx_hi: g("lt-spx-hi"), delta_lo: g("lt-d-lo"), delta_hi: g("lt-d-hi"),
    tp1_pct: g("lt-tp1"), tp1_ratio: g("lt-ratio"), tp2_pct: g("lt-tp2"), sl_pct: g("lt-sl"), be: el("lt-be").checked, trail: el("lt-trail").checked,
    trail_pct: g("lt-trail-pct"), max_usd: g("lt-max"), ...extra } });
  if (res.ok && res.lotto) {
    latestState.lotto = res.lotto;
    applyRiskUi();
    const code = focusedCode();
    if (lottoOn() && code && !exitsPreset.edited) applyDtePreset(code); // 预设数值改动后重新套用
  }
}

function applyRiskUi() {
  renderAccountHud(); renderEnvStrip(); renderRiskHud(); renderRiskLock(); renderLottoUi();
  try { renderBudgetHud(); } catch (err) { console.error("仓位预算胶囊失败:", err); }
  if (!el("ct-modal").classList.contains("hidden")) renderRiskSettings();
}

async function saveLottoMode(on) {
  const res = await apiPost("/api/lotto_mode", { manual: on });
  if (res.ok && res.lotto) { latestState.lotto = res.lotto; applyRiskUi(); }
}

function installRiskUi() {
  const strip = document.createElement("div");
  strip.id = "env-strip";
  document.body.prepend(strip);
  const badge = document.createElement("div");
  badge.id = "env-badge";
  document.querySelector(".brand").after(badge);
  const lb = document.createElement("button");
  lb.type = "button"; lb.id = "lotto-badge"; lb.className = "lotto-badge";
  badge.after(lb);
  lb.addEventListener("click", () => saveLottoMode(!lottoOn()));

  const holder = document.createElement("div");
  holder.className = "risk-stack";
  holder.innerHTML = `
    <div id="risk-banner" class="risk-banner hidden"><span></span><button type="button" class="btn btn-secondary" id="risk-banner-set">风控设置</button></div>
    <div id="lotto-bar" class="lotto-bar hidden"><span class="lotto-msg"></span>
      <span class="seg-group">${PICK_SYMS.map((k) => `<button type="button" class="seg-btn" data-lotto-und="${k}">${k}</button>`).join("")}</span>
      <button type="button" class="btn btn-primary hidden" id="lotto-load-btn"></button>
      <button type="button" class="btn btn-secondary" id="lotto-off-btn">退出尾盘模式</button></div>
    <div id="hud-strip" class="hud-strip">
      <div class="hud-item hud-target" id="hud-target"><div class="hud-track"><i id="hud-target-fill"></i></div><span id="hud-target-txt"></span><span class="goal-badge hidden" id="hud-goal-badge">🎯 已达标</span></div>
      <div class="hud-item hud-loss" id="hud-loss" data-level="safe"><div class="hud-track"><i id="hud-loss-fill"></i></div><span id="hud-loss-txt"></span></div>
      <div class="hud-item hud-wlbox"><span id="hud-wl"></span><span id="hud-dots" class="hud-dots"></span></div>
      <div class="hud-tip hidden" id="hud-tip"></div></div>`;
  document.querySelector(".workspace").before(holder);
  const hs = el("hud-strip"), tip = el("hud-tip");
  hs.addEventListener("mouseenter", () => tip.classList.remove("hidden"));
  hs.addEventListener("mouseleave", () => tip.classList.add("hidden"));
  el("risk-banner-set").addEventListener("click", () => { openSettings("risk-group"); renderRiskSettings(); });
  el("lotto-off-btn").addEventListener("click", () => saveLottoMode(false));
  el("lotto-load-btn").addEventListener("click", () => apiPost("/api/lotto_load"));
  document.querySelectorAll("#lotto-bar [data-lotto-und]").forEach((b) => b.addEventListener("click", () => saveLottoSettings({ underlying: b.dataset.lottoUnd })));

  const modal = document.createElement("div");
  modal.id = "risk-modal";
  modal.className = "modal-backdrop hidden";
  modal.innerHTML = `<div class="ema-dialog risk-dialog"><div class="ema-header"><span class="risk-title">⛔ 风控熔断已触发</span><button type="button" class="btn-close-modal">✕</button></div>
    <div class="ema-body" id="risk-modal-body"></div><div class="ema-footer"><button type="button" class="btn btn-secondary" id="risk-modal-set">风控设置</button><button type="button" class="btn btn-primary" id="risk-modal-ok">我知道了</button></div></div>`;
  document.body.appendChild(modal);
  const hide = () => modal.classList.add("hidden");
  modal.querySelector(".btn-close-modal").addEventListener("click", hide);
  el("risk-modal-ok").addEventListener("click", hide);
  el("risk-modal-set").addEventListener("click", () => { hide(); openSettings("risk-group"); renderRiskSettings(); });

  // Exits 旁的快速 TP1 与尾盘预警
  const quick = document.createElement("div");
  quick.id = "lotto-quick"; quick.className = "lotto-quick hidden";
  quick.innerHTML = `<span>⚡ 尾盘快跑 TP1</span>${[20, 30, 50].map((p) => `<button type="button" class="mini-pill-btn" data-quick-tp="${p}">+${p}%</button>`).join("")}`;
  el("dte-text").parentElement.after(quick);
  quick.addEventListener("click", (e) => {
    const b = e.target.closest("[data-quick-tp]");
    if (!b) return;
    el("tp-mode-select").value = "PCT"; el("tp-enabled-chk").checked = true;
    el("tp-val-input").value = b.dataset.quickTp;
    for (const ev of ["input", "change"]) el("tp-val-input").dispatchEvent(new Event(ev, { bubbles: true }));
  });
  const warn = document.createElement("div");
  warn.id = "lotto-warn"; warn.className = "lotto-warn hidden";
  el("main-submit-btn").before(warn);

  // 设置面板
  const num = (id, label, step = "any", attrs = "") => `<input type="number" id="${id}" step="${step}" ${attrs} aria-label="${label}">`;
  const group = document.createElement("div");
  group.innerHTML = `
    <div class="set-group" id="risk-group"><div class="ema-section-title">⚙ 风控与目标设置 <small id="rk-env-tag"></small></div>
      <div class="study-row"><span>状态<small id="rk-state"></small></span></div>
      <div class="study-row"><span>当日最大亏损 (金额)<small>净资产 − 今日初始净值，含浮亏；金额与百分比任一触及即熔断</small></span><span class="range-row"><input type="checkbox" id="rk-usd-on">$${num("rk-usd", "金额", "10", 'min="1"')}</span></div>
      <div class="study-row"><span>当日最大亏损 (账户 %)</span><span class="range-row"><input type="checkbox" id="rk-pct-on">${num("rk-pct", "百分比", "0.5", 'min="0.1" max="100"')}%</span></div>
      <div class="study-row"><span>连续亏损上限 (笔)<small>实盘强制生效；完整闭环 (买→全部卖出) 净亏损才算 1 笔</small></span><span class="range-row"><label class="rk-sim"><input type="checkbox" id="rk-streak-on"> 模拟盘也启用</label>${num("rk-streak-n", "笔数", "1", 'min="1" max="10"')}</span></div>
      <div class="study-row"><span>校准今日初始净值<small>盘中才打开软件导致基准偏差时使用</small></span><span class="range-row">${num("rk-calib", "初始净值", "0.01", 'min="1" placeholder="如 6500"')}<button type="button" class="btn btn-secondary" id="rk-calib-btn">校准</button></span></div>
      <div class="ema-section-title sub">每日盈利目标</div>
      <div class="study-row"><span>目标金额 / 账户百分比</span><span class="range-row">$${num("rk-tgt-usd", "目标金额", "10", 'min="0"')}<span>/</span>${num("rk-tgt-pct", "目标百分比", "0.5", 'min="0"')}%</span></div>
      <div class="study-row"><span>进度条口径</span><select id="rk-tgt-mode"><option value="usd">按金额</option><option value="pct">按百分比</option><option value="both">两者同时显示</option></select></div>
      <label class="study-row"><span>达标后提醒<small>仅提醒，不会锁仓</small></span><input type="checkbox" id="rk-tgt-alert"></label>
      <div class="set-foot"><button type="button" class="btn btn-secondary" id="rk-reeval-btn">按新阈值重新评估并解除</button><button type="button" class="btn btn-sell" id="rk-unlock-btn">紧急手动解除今日锁定</button></div></div>
    <div class="set-group" id="lotto-group"><div class="ema-section-title">⚡ 尾盘 Lotto 模式 (美东 15:30 ~ 16:00)</div>
      <label class="study-row"><span>尾盘模式开关<small>手动开 / 关，任何时间可测试</small></span><input type="checkbox" id="lt-manual"></label>
      <label class="study-row"><span>15:30 ET 自动开启</span><input type="checkbox" id="lt-auto"></label>
      <div class="study-row"><span>尾盘标的</span><span class="seg-group">${PICK_SYMS.map((k) => `<button type="button" class="seg-btn" data-lotto-und="${k}">${k}</button>`).join("")}</span></div>
      <label class="study-row"><span>筛选方式<small>SPXW 严格当日 0DTE；SPY/QQQ/IWM 严格次日 1DTE，绝不选当天</small></span><select id="lt-mode"><option value="PRICE">按价格 (Mid，无盘口用最新价/昨收)</option><option value="DELTA">按 |Delta|</option></select></label>
      <div class="ema-section-title sub" id="lt-rule-spxw">SPXW 尾盘规则 · <em class="lt-dte">0DTE (当日现金交割)</em></div>
      <div class="study-row"><span>价格区间 Min ~ Max (&lt; Max)<small>0.20 ≤ 价格 &lt; 1.20；盘中要求 bid&gt;0</small></span><span class="range-row">${num("lt-spx-lo", "SPXW 下限", "0.05")}<span>~ &lt;</span>${num("lt-spx-hi", "SPXW 上限", "0.05")}</span></div>
      <div class="ema-section-title sub" id="lt-rule-etf">SPY / QQQ / IWM 尾盘规则 · <em class="lt-dte">1DTE (次日防强平)</em></div>
      <div class="study-row"><span>SPY 价格区间</span><span class="range-row">${num("lt-spy-lo", "SPY 下限", "0.01")}<span>~</span>${num("lt-spy-hi", "SPY 上限", "0.01")}</span></div>
      <div class="study-row"><span>QQQ 价格区间</span><span class="range-row">${num("lt-qqq-lo", "QQQ 下限", "0.01")}<span>~</span>${num("lt-qqq-hi", "QQQ 上限", "0.01")}</span></div>
      <div class="study-row"><span>IWM 价格区间</span><span class="range-row">${num("lt-iwm-lo", "IWM 下限", "0.01")}<span>~</span>${num("lt-iwm-hi", "IWM 上限", "0.01")}</span></div>
      <div class="study-row"><span>|Delta| 区间 (按 Delta 筛选时通用)</span><span class="range-row">${num("lt-d-lo", "Delta 下限", "0.01")}<span>~</span>${num("lt-d-hi", "Delta 上限", "0.01")}</span></div>
      <div class="study-row"><span>快跑预设 TP1 +% / 占比 %</span><span class="range-row">${num("lt-tp1", "TP1", "5")}<span>/</span>${num("lt-ratio", "占比", "5")}</span></div>
      <div class="study-row"><span>TP2 +% (Runner) / SL −%</span><span class="range-row">${num("lt-tp2", "TP2", "5")}<span>/</span>${num("lt-sl", "SL", "5")}</span></div>
      <label class="study-row"><span>TP1 成交后自动保本 (BE)</span><input type="checkbox" id="lt-be"></label>
      <div class="study-row"><span><label><input type="checkbox" id="lt-trail"> Runner 追踪止损</label></span><span class="range-row">${num("lt-trail-pct", "追踪%", "1")}%</span></div>
      <div class="study-row"><span>单笔建议最大投入 ($)<small>下单预览超出时仅黄字提醒</small></span><span class="range-row">${num("lt-max", "最大投入", "10", 'min="0"')}</span></div>
      <label class="study-row"><span>收盘倒计时提示音<small>倒计时 05:00 / 02:00 时提醒</small></span><select id="cc-sound"><option value="pos">仅有持仓时响 (默认)</option><option value="always">始终响</option><option value="off">静音</option></select></label>
      <div class="set-foot"><button type="button" class="btn btn-primary" id="lt-load-btn">加载尾盘 Lotto 合约到 W1/W2 (SPXW 0DTE / ETF 1DTE)</button></div></div>`;
  const anchor = [...document.querySelectorAll("#ct-modal .set-group")].pop();
  anchor.before(...group.children);
  const cm = el("ct-modal");
  cm.addEventListener("change", (e) => {
    if (e.target.id?.startsWith("rk-") && e.target.id !== "rk-calib") saveRiskSettings();
    else if (e.target.id === "lt-manual") saveLottoMode(e.target.checked);
    else if (e.target.id === "cc-sound") { ccCfg.sound = e.target.value; writeStore(CC_KEY, ccCfg); }
    else if (e.target.id?.startsWith("lt-")) saveLottoSettings();
  });
  el("lt-load-btn").addEventListener("click", () => apiPost("/api/lotto_load"));
  installLottoExtras();
  cm.querySelector("#lotto-group").addEventListener("click", (e) => { const b = e.target.closest("[data-lotto-und]"); if (b) saveLottoSettings({ underlying: b.dataset.lottoUnd }); });
  el("rk-calib-btn").addEventListener("click", async () => { const r = await apiPost("/api/risk_calibrate", { value: Number(el("rk-calib").value) }); if (r.ok) { el("rk-calib").value = ""; latestState.risk = r.risk; applyRiskUi(); } });
  el("rk-reeval-btn").addEventListener("click", async () => { const r = await apiPost("/api/risk_unlock", { reeval: true }); if (r.ok) { latestState.risk = r.risk; applyRiskUi(); } });
  el("rk-unlock-btn").addEventListener("click", async () => {
    const t = window.prompt("⚠ 紧急手动解除今日风控锁定将允许继续开仓，并留下警告记录。\n请输入 UNLOCK 确认：", "");
    if (t === null) return;
    const r = await apiPost("/api/risk_unlock", { confirm: t.trim() });
    if (r.ok) { latestState.risk = r.risk; applyRiskUi(); }
  });
  el("ct-gear-btn").addEventListener("click", renderRiskSettings);
  applyRiskUi();
}

// T 型链: 尾盘模式下高亮 SPXW 当日 0DTE (<$1.20) / ETF 次日 1DTE 超低价合约
function lottoChainMode(data) {
  const s = lottoSettings(), m = data?.lotto_meta;
  return lottoOn() && Boolean(m) && String(data.underlying || "").replace("US.", "") === s.underlying && String(data.selected_expiry).slice(0, 10) === m.expiry;
}
function lottoHit(x, kind, strike, data) {
  if (!x.code || !(data.spot > 0)) return false;
  if (kind === "CALL" ? !(strike > data.spot) : !(strike < data.spot)) return false;
  const s = lottoSettings(), m = data.lotto_meta || {}, idx = lottoIsIdx(s.underlying), delta = s.mode === "DELTA";
  if (idx && !String(x.code).includes("SPXW")) return false;
  const v = delta ? Math.abs(Number(x.delta || 0)) : Number(x.ref || 0);
  const [lo, hi] = delta ? [s.delta_lo, s.delta_hi] : [s[s.underlying.toLowerCase() + "_lo"], s[s.underlying.toLowerCase() + "_hi"]];
  if (!m.preview && lottoIntraday() && !(Number(x.bid) > 0)) return false; // 盘中过滤无买盘僵尸单
  return v > 0 && v >= lo - 1e-9 && (idx && !delta ? v < hi - 1e-9 : v <= hi + 1e-9);
}
const lottoTag = (data) => `<em class="lotto-tag">⚡ ${data?.lotto_meta?.dte || "1DTE"} LOTTO</em>`;
const lottoIsIdx = (sym) => String(sym || "").toUpperCase() === "SPX";
const lottoSymName = (sym) => (lottoIsIdx(sym) ? "SPXW" : sym);
function lottoIntraday() {
  const c = clockSync;
  if (!c.ok) return false;
  const rem = (c.closeMs - ccNow()) / 1000;
  return c.weekday < 5 && rem > 0 && rem <= 6.5 * 3600;
}
function lottoDteText(pair) {
  const idx = lottoIsIdx(pair?.und || lottoSettings().underlying);
  return idx ? (pair?.preview ? "0DTE已收盘·预览下日" : "0DTE") : "1DTE";
}
function lottoChipText() {
  const s = lottoSettings(), pair = latestState.lotto?.pair, sym = pairActiveSym() || s.underlying || "SPY", idx = lottoIsIdx(sym);
  const f = (v) => Number(v).toFixed(2);
  const rng = s.mode === "DELTA" ? `|Δ| ${f(s.delta_lo)}–${f(s.delta_hi)}` : idx ? `<$${f(s.spx_hi)}` : `$${f(s[sym.toLowerCase() + "_lo"])}–$${f(s[sym.toLowerCase() + "_hi"])}`;
  const dte = idx ? (pair?.preview && pair.und === "SPX" ? "0DTE已收盘·预览下日" : "0DTE") : "1DTE";
  return `⚡ ${lottoSymName(sym)} · ${dte} ${rng}`;
}
// ================= 7b. 尾盘: 收盘倒计时时钟 / 提前挂单提醒条 / 市价提醒 =================
const CC_KEY = "desk_cc_v1";
const ccCfg = { sound: "pos", ...readStore(CC_KEY) };
if (!["pos", "always", "off"].includes(ccCfg.sound)) ccCfg.sound = "pos";
let clockSync = { ok: false, offset: 0, closeMs: 0, weekday: 0, date: "" };
const ccNow = () => Date.now() + clockSync.offset;
function syncCloseClock() {
  const c = latestState?.lotto?.clock;
  if (c) clockSync = { ok: true, offset: c.now_ms - Date.now(), closeMs: c.close_ms, weekday: c.weekday, date: c.date };
}
// 纯函数: 距收盘秒数 -> 级别与文案 (level: reg 常规 / warn 收口预警 / alert 冲刺警报 / closed 已收盘)
function closeClockInfo(rem) {
  if (!(rem > 0)) return { level: "closed", text: "⏱ 已收盘 (16:00 ET)" };
  const s = Math.ceil(rem), p2 = (n) => String(n).padStart(2, "0");
  const t = s >= 3600 ? `${p2(Math.floor(s / 3600))}:${p2(Math.floor((s % 3600) / 60))}:${p2(s % 60)}` : `${p2(Math.floor(s / 60))}:${p2(s % 60)}`;
  if (rem > 600) return { level: "reg", text: `⏱ 距收盘 ${t}` };
  if (rem > 300) return { level: "warn", text: `⏱ 距收盘 ${t} · 注意平仓` };
  return { level: "alert", text: `🚨 距收盘 ${t} · 尽快平仓` };
}
function etClockText(ms) {
  return new Intl.DateTimeFormat("en-GB", { timeZone: "America/New_York", hour12: false, hour: "2-digit", minute: "2-digit", second: "2-digit" }).format(new Date(ms));
}
function nextTradingDay(dateIso) {
  const d = new Date(`${dateIso}T00:00:00Z`);
  for (let i = 0; i < 12; i++) {
    d.setUTCDate(d.getUTCDate() + 1);
    const iso = d.toISOString().slice(0, 10);
    if (d.getUTCDay() % 6 !== 0 && !holidaysOf(d.getUTCFullYear()).has(iso)) return iso;
  }
  return "";
}
function softBeep() {
  window.__ccBeeps = (window.__ccBeeps || 0) + 1;
  try {
    const ac = (softBeep.ac = softBeep.ac || new (window.AudioContext || window.webkitAudioContext)());
    const o = ac.createOscillator(), g = ac.createGain();
    o.type = "sine"; o.frequency.value = 660; g.gain.value = 0.05;
    o.connect(g); g.connect(ac.destination); o.start(); o.stop(ac.currentTime + 0.18);
  } catch (_) { /* 浏览器未允许音频 */ }
}
const hasLongPos = () => (latestState.positions || []).some((p) => p.qty > 0 && p.side !== "SHORT");
let ccLastRem = null;
function renderCloseClock() {
  const box = el("close-clock");
  if (!box || !clockSync.ok) return;
  const rem = (clockSync.closeMs - ccNow()) / 1000;
  const show = lottoOn() || (clockSync.weekday < 5 && rem > 0 && rem <= 3600);
  box.classList.toggle("hidden", !show);
  if (!show) { ccLastRem = rem; return; }
  const info = closeClockInfo(rem);
  box.className = `close-clock num-crisp cc-${info.level}`;
  if (box.textContent !== info.text) box.textContent = info.text;
  box.dataset.level = info.level;
  const codes = [...(latestState.pane_codes || []).slice(0, 2), ...(latestState.positions || []).filter((p) => p.qty > 0).map((p) => p.code)];
  const spxw0 = codes.some((c) => /SPXW\d{6}[CP]/.test(c || "") && tradingDte(c, clockSync.date || etDate()) === 0);
  if (info.level === "closed") box.title = `美东当前 ${etClockText(ccNow())} ET · 已收盘，下一交易日 ${nextTradingDay(clockSync.date || etDate())}`;
  else box.title = `美东 ${etClockText(ccNow())} ET · 距 16:00:00 ET 收盘${spxw0 ? " · 0DTE SPXW 16:00:00 ET 准点停盘归零/结算" : ""}`;
  if (spxw0 && info.level === "alert") box.dataset.sub = "0DTE SPXW 16:00:00 ET 准点停盘归零/结算"; else delete box.dataset.sub;
  if (ccLastRem !== null && ccCfg.sound !== "off" && (ccCfg.sound === "always" || hasLongPos())) {
    for (const th of [300, 120]) if (ccLastRem > th && rem <= th && rem > 0) softBeep();
  }
  ccLastRem = rem;
}
let lottoHintFold = false;
const lottoWatchCodes = () => (latestState.pane_codes || []).slice(0, Math.max(2, latestState.view_count || 2)).filter(Boolean);
function lottoNakedCodes() {
  return lottoWatchCodes().filter((c) => {
    const pos = (latestState.positions || []).find((p) => p.code === c && p.qty > 0 && p.side !== "SHORT");
    if (!pos) return false;
    return !(latestState.orders || []).some((o) => o.code === c && !o.local && String(o.trd_side).includes("SELL") && o.order_type === "NORMAL"
      && !/FILLED|CANCEL|FAIL|DELETED/.test(String(o.order_status || "")) && Number(o.qty || 0) - Number(o.dealt_qty || 0) > 0);
  });
}
function renderLottoHint() {
  const bar = el("lotto-hint");
  if (!bar) return;
  const on = lottoOn();
  bar.classList.toggle("hidden", !on);
  if (!on) return;
  const sym = pairActiveSym() || lottoSettings().underlying || "SPY", idx = lottoIsIdx(sym);
  const naked = lottoNakedCodes();
  const danger = naked.length > 0;
  bar.dataset.state = danger ? "danger" : "idle";
  bar.classList.toggle("collapsed", lottoHintFold && !danger);
  const badge = idx ? "0DTE 现金交割" : "1DTE 防强平";
  const msg = danger ? "⚠ 尾盘持仓尚未挂止盈单！彩票单拉升回撤仅在数秒内，建议立刻在右侧或图表挂好限价 TP！"
    : idx ? "⚡ 尾盘 SPXW 0DTE 彩票模式：波动极快，请提前在关键价位挂好限价买单，成交后务必挂好 TP1/TP2，切勿暴拉追市价！"
      : "⚡ 尾盘 ETF 1DTE 彩票模式（防0DTE强平）：建议提前挂限价单埋伏与分批止盈，注意 16:00 前主动锁利。";
  el("lotto-hint-msg").textContent = msg;
  el("lotto-hint-badge").textContent = badge;
  el("lotto-hint-tp").classList.toggle("hidden", !danger);
  el("lotto-hint-fold").textContent = lottoHintFold ? "⚡" : "▾";
  bar.dataset.codes = naked.join(",");
}
function updateLottoMktHint() {
  const h = el("lotto-mkt-hint");
  if (h) h.classList.toggle("hidden", !(lottoOn() && ticketOrderType === "MARKET"));
}
function installLottoExtras() {
  if (el("close-clock")) return;
  const clk = document.createElement("span");
  clk.id = "close-clock"; clk.className = "close-clock num-crisp hidden";
  el("lotto-badge").after(clk);
  const hint = document.createElement("div");
  hint.id = "lotto-hint"; hint.className = "lotto-hint hidden";
  hint.innerHTML = `<span id="lotto-hint-msg"></span><em id="lotto-hint-badge" class="lh-badge"></em>
    <button type="button" class="btn btn-secondary hidden" id="lotto-hint-tp">立即按预设挂 TP</button>
    <button type="button" class="lh-fold" id="lotto-hint-fold" title="收起 / 展开提示条">▾</button>`;
  el("lotto-bar").after(hint);
  el("lotto-hint-fold").addEventListener("click", () => { lottoHintFold = !lottoHintFold; renderLottoHint(); });
  el("lotto-hint-tp").addEventListener("click", () => {
    const code = (el("lotto-hint").dataset.codes || "").split(",")[0];
    if (!code) return;
    const idx = (latestState.pane_codes || []).indexOf(code);
    if (idx >= 0) latestState.focused_pane = idx;
    if (!el("tp-enabled-chk").checked) { el("tp-enabled-chk").checked = true; for (const ev of ["input", "change"]) el("tp-enabled-chk").dispatchEvent(new Event(ev, { bubbles: true })); }
    el("attach-bracket-btn").click(); // 复用「挂到当前持仓」安全逻辑
  });
  const mk = document.createElement("div");
  mk.id = "lotto-mkt-hint"; mk.className = "lotto-mkt-hint hidden";
  mk.textContent = "💡 尾盘建议切换 Limit 提前挂单，减少宽点差滑点";
  mk.addEventListener("click", () => setTicketOrderType("NORMAL"));
  el("lotto-warn").before(mk);
  setInterval(renderCloseClock, 1000);
  const sel = el("cc-sound");
  if (sel) sel.value = ccCfg.sound;
}

// ================= 8. ThemeSelect: 全局接管原生 <select> (零依赖，Portal 悬浮层) =================
const TS = { pop: null, open: null, items: [], active: -1, filter: "" };
const TS_PROTO_VALUE = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value");
const TS_PROTO_INDEX = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "selectedIndex");

function tsLabel(sel) {
  const o = sel.options[sel.selectedIndex];
  return o ? o.textContent.trim() : "";
}

// 原生 select 的状态 (选中项 / 选项列表 / 禁用 / 显隐) 同步到触发器
function syncThemeSelect(sel) {
  const btn = sel._tsBtn;
  if (!btn) return;
  btn.querySelector(".ts-label").textContent = tsLabel(sel);
  btn.disabled = sel.disabled;
  btn.title = sel.title || "";
  btn.classList.toggle("hidden", sel.classList.contains("hidden") || sel.hidden || sel.style.display === "none");
  btn.classList.toggle("ts-active", sel.classList.contains("active"));
  if (TS.open === sel) tsRenderList();
}

function enhanceSelect(sel) {
  if (sel._tsBtn || sel.multiple || sel.size > 1) return;
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "ts-btn";
  btn.dataset.tsFor = sel.id || "";
  btn.dataset.tsCls = sel.className;
  btn.innerHTML = '<span class="ts-label"></span><svg class="ts-chev" viewBox="0 0 12 12" aria-hidden="true"><path d="M2.5 4.5 6 8l3.5-3.5"/></svg>';
  const w = getComputedStyle(sel).width;
  if (/px$/.test(w) && sel.offsetWidth === 0) btn.style.width = w; // 在隐藏弹窗内时沿用 CSS 指定的宽度
  sel.after(btn);
  sel._tsBtn = btn;
  sel.classList.add("ts-native");
  sel.tabIndex = -1;
  // 程序化修改 value / selectedIndex 时同步显示
  Object.defineProperty(sel, "value", { configurable: true, get() { return TS_PROTO_VALUE.get.call(this); }, set(v) { TS_PROTO_VALUE.set.call(this, v); syncThemeSelect(this); } });
  Object.defineProperty(sel, "selectedIndex", { configurable: true, get() { return TS_PROTO_INDEX.get.call(this); }, set(v) { TS_PROTO_INDEX.set.call(this, v); syncThemeSelect(this); } });
  sel.addEventListener("change", () => syncThemeSelect(sel));
  new MutationObserver(() => syncThemeSelect(sel)).observe(sel, { childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: ["disabled", "class", "style", "hidden", "title", "selected"] });
  btn.addEventListener("click", (e) => { e.preventDefault(); TS.open === sel ? tsClose() : tsOpen(sel); });
  btn.addEventListener("keydown", (e) => {
    if (["ArrowDown", "ArrowUp", "Enter", " "].includes(e.key)) { e.preventDefault(); if (TS.open !== sel) tsOpen(sel); }
  });
  syncThemeSelect(sel);
}

function tsEnsurePop() {
  if (TS.pop) return TS.pop;
  const pop = document.createElement("div");
  pop.id = "ts-pop";
  pop.className = "ts-pop hidden";
  pop.innerHTML = '<input type="text" class="ts-search hidden" placeholder="搜索…" aria-label="搜索选项"><div class="ts-list" role="listbox"></div>';
  document.body.appendChild(pop);
  pop.addEventListener("mousedown", (e) => { if (!e.target.closest(".ts-search")) e.preventDefault(); });
  pop.querySelector(".ts-list").addEventListener("click", (e) => {
    const it = e.target.closest(".ts-opt");
    if (it && !it.classList.contains("disabled")) tsPick(Number(it.dataset.i));
  });
  pop.querySelector(".ts-list").addEventListener("mousemove", (e) => {
    const it = e.target.closest(".ts-opt");
    if (it && !it.classList.contains("disabled")) tsSetActive(Number(it.dataset.i), false);
  });
  pop.querySelector(".ts-search").addEventListener("input", (e) => { TS.filter = e.target.value.trim().toLowerCase(); tsRenderList(); });
  return (TS.pop = pop);
}

function tsRenderList() {
  const sel = TS.open;
  if (!sel) return;
  const list = TS.pop.querySelector(".ts-list");
  const cur = sel.selectedIndex;
  const rows = [];
  let lastGroup = null;
  [...sel.options].forEach((o, i) => {
    const text = o.textContent.trim();
    if (TS.filter && !text.toLowerCase().includes(TS.filter)) return;
    const g = o.parentElement.tagName === "OPTGROUP" ? o.parentElement.label : "";
    if (g !== lastGroup) { lastGroup = g; if (g) rows.push(`<div class="ts-group">${g}</div>`); }
    rows.push(`<div class="ts-opt${i === cur ? " selected" : ""}${o.disabled ? " disabled" : ""}" role="option" data-i="${i}"><span class="ts-text">${text.replace(/</g, "&lt;")}</span><span class="ts-check">✓</span></div>`);
  });
  list.innerHTML = rows.join("") || '<div class="ts-empty">无匹配项</div>';
  TS.items = [...list.querySelectorAll(".ts-opt:not(.disabled)")];
  const keep = TS.items.find((x) => Number(x.dataset.i) === TS.active);
  tsSetActive(keep ? TS.active : cur >= 0 && TS.items.some((x) => Number(x.dataset.i) === cur) ? cur : Number(TS.items[0]?.dataset.i ?? -1), true);
}

function tsSetActive(i, scroll) {
  TS.active = i;
  for (const it of TS.items) {
    const on = Number(it.dataset.i) === i;
    it.classList.toggle("active", on);
    if (on && scroll) it.scrollIntoView({ block: "nearest" });
  }
}

function tsPlace() {
  const sel = TS.open;
  const pop = TS.pop;
  const r = sel._tsBtn.getBoundingClientRect();
  pop.style.minWidth = `${Math.max(r.width, 150)}px`;
  pop.style.left = "0px";
  pop.style.top = "0px";
  const h = pop.offsetHeight, w = pop.offsetWidth;
  const below = window.innerHeight - r.bottom - 8, above = r.top - 8;
  const up = below < h && above > below;
  const maxH = Math.max(120, Math.min(320 + 40, up ? above : below));
  pop.style.maxHeight = `${maxH}px`;
  const hh = Math.min(h, maxH);
  pop.style.top = `${up ? Math.max(4, r.top - hh - 4) : r.bottom + 4}px`;
  pop.style.left = `${Math.max(4, Math.min(r.left, window.innerWidth - w - 4))}px`;
  pop.classList.toggle("up", up);
}

function tsOpen(sel) {
  if (sel.disabled) return;
  tsClose();
  const pop = tsEnsurePop();
  TS.open = sel;
  TS.filter = "";
  TS.active = -1;
  const search = pop.querySelector(".ts-search");
  search.value = "";
  search.classList.toggle("hidden", sel.options.length <= 10);
  pop.classList.remove("hidden");
  sel._tsBtn.classList.add("open");
  tsRenderList();
  tsPlace();
  if (sel.options.length > 10) search.focus({ preventScroll: true });
}

function tsClose(refocus = false) {
  const sel = TS.open;
  if (!sel) return;
  TS.open = null;
  TS.pop.classList.add("hidden");
  sel._tsBtn?.classList.remove("open");
  if (refocus) sel._tsBtn?.focus({ preventScroll: true });
}

function tsPick(i) {
  const sel = TS.open;
  if (!sel || i < 0) return;
  const changed = sel.selectedIndex !== i;
  sel.selectedIndex = i;
  tsClose(true);
  syncThemeSelect(sel);
  if (changed) sel.dispatchEvent(new Event("change", { bubbles: true }));
}

function installThemeSelect() {
  document.querySelectorAll("select").forEach(enhanceSelect);
  new MutationObserver((muts) => {
    for (const m of muts) {
      m.addedNodes.forEach((n) => {
        if (n.nodeType !== 1) return;
        if (n.tagName === "SELECT") enhanceSelect(n);
        else n.querySelectorAll?.("select").forEach(enhanceSelect);
      });
      m.removedNodes.forEach((n) => {
        if (n.nodeType !== 1) return;
        const gone = n.tagName === "SELECT" ? [n] : [...(n.querySelectorAll?.("select") || [])];
        for (const s of gone) if (s._tsBtn && !s.isConnected) { if (TS.open === s) tsClose(); s._tsBtn.remove(); s._tsBtn = null; }
      });
    }
  }).observe(document.body, { childList: true, subtree: true });
  document.addEventListener("mousedown", (e) => {
    if (TS.open && !e.target.closest("#ts-pop") && !e.target.closest(".ts-btn.open")) tsClose();
  }, true);
  const move = (dir) => {
    const idx = TS.items.findIndex((x) => Number(x.dataset.i) === TS.active);
    const next = TS.items[Math.max(0, Math.min(TS.items.length - 1, idx + dir))];
    if (next) tsSetActive(Number(next.dataset.i), true);
  };
  document.addEventListener("keydown", (e) => {
    if (!TS.open) return;
    if (e.key === "Escape") { e.stopImmediatePropagation(); e.preventDefault(); tsClose(true); }
    else if (e.key === "ArrowDown") { e.preventDefault(); e.stopImmediatePropagation(); move(1); }
    else if (e.key === "ArrowUp") { e.preventDefault(); e.stopImmediatePropagation(); move(-1); }
    else if (e.key === "Enter" || (e.key === " " && !e.target.classList?.contains("ts-search"))) { e.preventDefault(); e.stopImmediatePropagation(); tsPick(TS.active); }
  }, true);
  window.addEventListener("resize", () => tsClose());
  // 滚动时跟随触发器重新定位；触发器已滚出视口则收起
  window.addEventListener("scroll", (e) => {
    if (!TS.open || e.target.closest?.("#ts-pop")) return;
    const r = TS.open._tsBtn.getBoundingClientRect();
    if (r.bottom < 0 || r.top > window.innerHeight) tsClose(); else tsPlace();
  }, true);
}

function safeInit(name, fn) {
  try {
    fn();
  } catch (err) {
    console.error(`[init] ${name} 失败:`, err);
    showLog(`前端初始化 ${name} 失败: ${err.message}`, true);
  }
}

window.addEventListener("DOMContentLoaded", () => {
  safeInit("installThemeSelect", installThemeSelect);
  safeInit("buildPanesDOM", buildPanesDOM);
  safeInit("populateWatchlistControls", () => populateWatchlistControls(FALLBACK_WATCHLIST));
  safeInit("renderViewTabsStrip", renderViewTabsStrip);
  window.addEventListener("error", (e) => showLog(`前端脚本错误: ${e.message} (${(e.filename || "").split("/").pop()}:${e.lineno})`, true));
  safeInit("bindRealModal", bindRealModal);
  safeInit("bindEvents", bindEvents);
  safeInit("installStudyToolbar", installStudyToolbar);
  safeInit("installDeskSplitter", installDeskSplitter);
  safeInit("installChartTrading", installChartTrading);
  safeInit("installRiskUi", installRiskUi);
  safeInit("installBudgetUi", installBudgetUi);
  safeInit("bindFeeUi", bindFeeUi);
  safeInit("bindPositionsPanel", bindPositionsPanel);
  safeInit("fetchInitialState", fetchInitialState);
  safeInit("connectSSE", connectSSE);
});


// ================= 开仓+加仓 账户风险比例 Y% (仓位预算) =================
// 仅前端提示 / 可选硬拦截买入；绝不限制卖出平仓与 Flatten，不改下单、费率与挂单底层
const BUDGET_KEY = "desk_budget_v1";
const BUDGET_DEF = { warn: 10, cap: 12, scope: "SYMBOL", hard: false };
function cleanBudget(raw) {
  const r = raw && typeof raw === "object" ? raw : {};
  const n = (v, d) => (Number.isFinite(Number(v)) && Number(v) > 0 ? Math.min(100, Math.round(Number(v) * 10) / 10) : d);
  const cap = n(r.cap, BUDGET_DEF.cap);
  return { cap, warn: Math.min(n(r.warn, BUDGET_DEF.warn), cap), scope: r.scope === "ACCOUNT" ? "ACCOUNT" : "SYMBOL", hard: r.hard === true };
}
let budgetCfg = cleanBudget(readStore(BUDGET_KEY));
let budgetLast = null; // 最近一次下单面板计算结果 (供拦截判断)

const budgetMult = (code) => (/\d{6}[CP]\d+$/.test(code || "") ? 100 : 1);
function budgetUsed(scope, code) {
  const und = underlyingOf(code);
  const inScope = (c) => scope === "ACCOUNT" || underlyingOf(c) === und;
  let pos = 0, pend = 0;
  for (const p of latestState?.positions || []) {
    if (p.side === "SHORT" || !(Number(p.qty) > 0) || !inScope(p.code)) continue;
    pos += Number(p.qty) * Number(p.cost_price || 0) * budgetMult(p.code);
  }
  for (const o of latestState?.orders || []) {
    if (o.local || !String(o.trd_side).toUpperCase().includes("BUY") || !inScope(o.code)) continue;
    const left = Math.max(0, Number(o.qty || 0) - Number(o.dealt_qty || 0));
    const q = latestState.quotes?.[o.code] || {};
    const px = o.order_type === "MARKET" ? Number(marketOrderRef(o) || q.ask || q.mid || 0) : Number(o.price || 0);
    pend += left * px * budgetMult(o.code);
  }
  return { pos, pend, used: pos + pend };
}

function budgetCalc(code, qty, price, side = ticketSide) {
  const nl = Number(latestState?.account_info?.total_assets || 0);
  const { used, pos, pend } = budgetUsed(budgetCfg.scope, code);
  const unit = Number(price || 0) * budgetMult(code);
  const thisCost = String(side).toUpperCase() === "BUY" ? Math.max(0, Number(qty || 0)) * unit : 0;
  const capUsd = nl * budgetCfg.cap / 100;
  const total = used + thisCost;
  const pct = nl > 0 ? (total / nl) * 100 : 0;
  const left = capUsd - used;
  const maxQty = unit > 0 ? Math.max(0, Math.floor((left + 1e-6) / unit)) : 0;
  const level = !(nl > 0) ? "na" : pct > budgetCfg.cap + 1e-9 ? "over" : pct >= budgetCfg.warn ? "warn" : "ok";
  return { nl, used, pos, pend, thisCost, total, pct, capUsd, left, maxQty, level, over: Math.max(0, total - capUsd), side: String(side).toUpperCase() };
}

const bMoney = (v) => `$${Math.round(Number(v) || 0).toLocaleString()}`;
function budgetBlocked() {
  const b = budgetLast;
  if (!budgetCfg.hard || !b || b.side !== "BUY" || b.level !== "over") return "";
  return `⛔ 超限禁止下单：开仓+加仓占比 ${b.pct.toFixed(1)}% 超出预设 ${budgetCfg.cap}%（多出 ${bMoney(b.over)}），仅限制买入，卖出平仓 / Flatten 不受影响`;
}

function renderBudget(code, qty, price) {
  const box = el("budget-bar");
  if (!box) return;
  const b = budgetCalc(code, qty, price, ticketSide);
  budgetLast = b;
  box.dataset.level = b.level;
  if (b.level === "na") { box.innerHTML = `<div class="budget-txt">开仓+加仓占比 -- / ${budgetCfg.cap}%（等待账户净资产）</div>`; return; }
  const scopeTxt = budgetCfg.scope === "ACCOUNT" ? "全账户" : underlyingOf(code).replace("US.", "");
  const fillW = Math.min(100, (b.pct / Math.max(budgetCfg.cap, 0.1)) * 100);
  const warnX = Math.min(100, (budgetCfg.warn / Math.max(budgetCfg.cap, 0.1)) * 100);
  const maxTxt = b.maxQty > 0 ? `<button type="button" class="budget-max" id="budget-max-btn" data-max="${b.maxQty}" title="一键填入张数">最多 ${b.maxQty} 张</button>` : `<span class="budget-max none">最多 0 张</span>`;
  const msg = b.level === "over" ? `⚠ 已超出预设比例 ${budgetCfg.cap}%（多出 ${bMoney(b.over)}）${budgetCfg.hard && b.side === "BUY" ? " · 已禁止买入" : ""}`
    : b.level === "warn" ? "接近开仓+加仓比例上限" : "";
  box.innerHTML = `<div class="budget-track"><i style="width:${fillW.toFixed(1)}%"></i><b style="left:${warnX.toFixed(1)}%"></b></div>
    <div class="budget-txt num-crisp">开仓+加仓占比 <strong id="budget-pct">${b.pct.toFixed(1)}%</strong> / ${budgetCfg.cap}%<small>（${scopeTxt} · 已用 ${bMoney(b.used)} + 本次 ${bMoney(b.thisCost)} · 剩 ${bMoney(Math.max(0, b.left))} / ${maxTxt}）</small></div>
    ${msg ? `<div class="budget-msg">${msg}</div>` : ""}`;
  // 硬拦截: 只禁用买入 (主按钮为 BUY 时 + 买 @ Bid/Mid/Ask)，卖出按钮一律不碰
  const why = budgetBlocked();
  if (ticketSide === "BUY") {
    const btn = el("main-submit-btn");
    btn.disabled = Boolean(why);
    btn.title = why;
    if (why) { el("submit-main-txt").textContent = "Buy (超限已禁用)"; el("submit-sub-txt").textContent = `超出开仓+加仓上限 ${budgetCfg.cap}%`; }
  }
  document.querySelectorAll('.quick-scalp-strip [data-side="BUY"], [data-side="BUY"].btn').forEach((x) => {
    const q = latestState.quotes?.[code] || {};
    const px = Number({ BID: q.bid, MID: q.mid, ASK: q.ask }[x.dataset.mode] || price || 0);
    const bb = budgetCalc(code, qty, px, "BUY");
    const block = budgetCfg.hard && bb.level === "over";
    x.dataset.budgetBlock = block ? `超限禁止下单：占比 ${bb.pct.toFixed(1)}% > ${budgetCfg.cap}%` : "";
    x.disabled = block || riskLocked();
    x.title = x.dataset.budgetBlock;
  });
}

function renderBudgetHud() {
  const strip = el("hud-strip");
  if (!strip) return;
  let cap = el("hud-budget");
  if (!cap) {
    cap = document.createElement("div");
    cap.className = "hud-item hud-budget";
    cap.id = "hud-budget";
    (el("hud-loss") || strip.firstChild).after(cap);
  }
  const nl = Number(latestState?.account_info?.total_assets || 0);
  const u = budgetUsed("ACCOUNT", "");
  const pct = nl > 0 ? (u.used / nl) * 100 : 0;
  const level = !(nl > 0) ? "na" : pct > budgetCfg.cap + 1e-9 ? "over" : pct >= budgetCfg.warn ? "warn" : "ok";
  cap.dataset.level = level;
  const left = nl * budgetCfg.cap / 100 - u.used;
  cap.innerHTML = `<span class="num-crisp">仓位预算 <b id="hud-budget-pct">${nl > 0 ? pct.toFixed(1) : "--"}%</b> / ${budgetCfg.cap}%</span>`;
  cap.title = nl > 0 ? `今日净资产 ${money(nl)}\n已用 ${money(u.used)}（持仓成本 ${money(u.pos)} + 在途买单 ${money(u.pend)}）\n剩余开仓/加仓额度 ${money(Math.max(0, left))}（上限 ${budgetCfg.cap}% = ${money(nl * budgetCfg.cap / 100)}）`
    : "等待账户净资产";
}

function renderBudgetSettings() {
  if (!el("bg-cap")) return;
  el("bg-warn").value = budgetCfg.warn;
  el("bg-cap").value = budgetCfg.cap;
  el("bg-scope").value = budgetCfg.scope;
  el("bg-hard").value = budgetCfg.hard ? "1" : "0";
}

function saveBudget(patch) {
  budgetCfg = cleanBudget({ ...budgetCfg, ...patch });
  writeStore(BUDGET_KEY, budgetCfg);
  renderBudgetSettings();
  refreshTicketCalculations();
  renderBudgetHud();
}

function installBudgetUi() {
  const bar = document.createElement("div");
  bar.id = "budget-bar";
  bar.className = "budget-bar";
  el("fee-est-line").after(bar);
  bar.addEventListener("click", (e) => {
    const b = e.target.closest("#budget-max-btn");
    if (!b) return;
    const inp = el("qty-input");
    inp.value = b.dataset.max;
    for (const ev of ["input", "change"]) inp.dispatchEvent(new Event(ev, { bubbles: true }));
    refreshTicketCalculations();
    showLog(`已填入最大可买 ${b.dataset.max} 张（开仓+加仓上限 ${budgetCfg.cap}%）`);
  });
  const g = document.createElement("div");
  g.className = "set-group";
  g.id = "budget-group";
  g.innerHTML = `<div class="ema-section-title">📊 开仓+加仓 账户风险比例</div>
    <div class="study-row"><span>开仓+加仓警戒线 (%)<small>达到后琥珀色提醒</small></span><input type="number" id="bg-warn" min="0.5" max="100" step="0.5" aria-label="警戒线"></div>
    <div class="study-row"><span>开仓+加仓上限 Y (%)<small>如 10% ~ 15% 任意值</small></span><input type="number" id="bg-cap" min="0.5" max="100" step="0.5" aria-label="上限"></div>
    <div class="study-row"><span>统计口径</span><select id="bg-scope"><option value="SYMBOL">单标的开仓+加仓</option><option value="ACCOUNT">全账户总持仓+加仓</option></select></div>
    <div class="study-row"><span>超限处理<small>只限制买入开仓/加仓，绝不限制卖出平仓与 Flatten</small></span><select id="bg-hard"><option value="0">仅红色强提示</option><option value="1">超限禁止下单 (防重仓上头)</option></select></div>`;
  const anchor = el("risk-group");
  if (anchor) anchor.after(g);
  else document.querySelector("#ct-modal .set-group")?.before(g);
  g.addEventListener("change", (e) => {
    const id = e.target.id;
    if (id === "bg-warn") saveBudget({ warn: e.target.value });
    else if (id === "bg-cap") saveBudget({ cap: e.target.value });
    else if (id === "bg-scope") saveBudget({ scope: e.target.value });
    else if (id === "bg-hard") saveBudget({ hard: e.target.value === "1" });
  });
  renderBudgetSettings();
}

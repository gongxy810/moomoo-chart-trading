# Moomoo Chart Trading Desk

![python](https://img.shields.io/badge/python-3.10%2B-3776AB) ![broker](https://img.shields.io/badge/broker-Moomoo%20OpenD-ff5c8a) ![mode](https://img.shields.io/badge/default-SIMULATE%20(paper)-2ea043) ![license](https://img.shields.io/badge/license-MIT-green) ![external requests](https://img.shields.io/badge/external%20requests-none-informational)

🌐 **English** | [简体中文](./README.zh-CN.md)

A local, browser-based **options chart-trading desk** for Moomoo OpenD: multi-view candle charts, one-click order desk with TP/SL drag-to-modify, a full T-chain, region-accurate fees and net P&L, and built-in discipline locks. It runs on `127.0.0.1` only, loads **zero** external CDN resources, and defaults to **paper (SIMULATE)** trading.

![hero](docs/assets/hero-dark-pink.png)

## Screenshots

All screenshots are rendered by a headless browser against a pure mock broker (demo equity $25,000; no real account, path or webhook).

| | |
|---|---|
| ![light](docs/assets/theme-light.png)<br>**Light theme** | ![chain](docs/assets/option-chain-highlight.png)<br>**T-chain, ±45 strikes, ATM centered** |
| ![lotto](docs/assets/eod-lotto-mode.png)<br>**EOD Lotto mode (SPXW 0DTE)** | ![settings](docs/assets/settings-risk-fees.png)<br>**Fees, risk breakers & discipline locks** |

## Features

| Area | What you get |
|---|---|
| Multi-view layout & memory | 1/2/3/4-View layouts; view mode, theme, indicators persist across restarts |
| Draggable panes | Drag the sub-pane divider (shared by all panes, double-click to reset) and the right order-desk width |
| Symbols & option chain | SPX / SPY / QQQ / IWM switcher; T-chain with ±45 / ±80 / All strikes, ATM auto-centering, `⌖` back-to-ATM |
| DTE presets & EOD Lotto | DTE presets; 15:30–16:00 ET Lotto mode: SPXW 0DTE < $1.20 or ETF 1DTE, close-clock countdown, pre-order reminder |
| Runner SL & anti-wick chase | Three-stage Runner stop (initial → break-even → trailing); marketable-limit three-hop chase instead of naked market orders |
| Breakers & discipline locks | Daily max-loss / consecutive-loss breakers (lock BUY, allow SELL), no-short ban, 10 s close lock, fat-finger caps |
| Four-region fees | US resident / non-resident / CA / HK fee engine, CBOE surcharge (SPXW $0.14 vs SPX $0.21), net P&L everywhere |

### Runner stop-loss state machine

```mermaid
stateDiagram-v2
    [*] --> INITIAL: entry filled, SL armed
    INITIAL --> BE_PROTECTED: TP1 hit / price >= trigger
    BE_PROTECTED --> TRAILING: trailing activation reached
    TRAILING --> TRAILING: new high -> stop steps up (ticks)
    INITIAL --> [*]: SL hit
    BE_PROTECTED --> [*]: break-even stop hit
    TRAILING --> [*]: trailing stop hit
```

### Anti-wick three-hop chase

```mermaid
flowchart LR
    A[Exit signal] --> B[Hop 1: marketable limit<br/>bid - slip guard]
    B -- not filled --> C[Hop 2: +800 ms<br/>re-price, wider]
    C -- not filled --> D[Hop 3: +1800 ms<br/>final aggressive limit]
    D -- not filled --> E[Alert, cancel 100 ms interval + 300 ms wait]
    B -- filled --> F((Done))
    C -- filled --> F
    D -- filled --> F
```

## Quick Start

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows
pip install -r requirements.txt
# start Moomoo OpenD (paper account), then:
python server.py
```

Open <http://127.0.0.1:8766> and press **Ctrl + F5** after upgrades.

> **Note:** new downloads start with the four indicators (BB·Hull, Volume, WT_X, ES Stoch RSI) **OFF**. Click the indicator chips in the top bar (red = off, green = on) or use "Enable all" in the first-run tip.

`config.py` defaults to `TRD_ENV = "SIMULATE"`. Do not point it at a real account unless you fully understand the risks.

## Disclaimer

This project is for education and research only and is **not** financial advice. Options trading is high-risk and may lose your entire premium. Fee numbers are estimates; broker statements prevail. The software is provided "as is" without warranty; you are solely responsible for any orders sent.

## License

Released under the [MIT License](./LICENSE) © 2026 gongxy810.

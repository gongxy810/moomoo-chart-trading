# Moomoo 图表交易台

![python](https://img.shields.io/badge/python-3.10%2B-3776AB) ![broker](https://img.shields.io/badge/broker-Moomoo%20OpenD-ff5c8a) ![mode](https://img.shields.io/badge/默认-SIMULATE(模拟盘)-2ea043) ![license](https://img.shields.io/badge/license-MIT-green) ![external requests](https://img.shields.io/badge/外部请求-无-informational)

🌐 [English](./README.md) | **简体中文**

基于 Moomoo OpenD 的本地浏览器**期权图表交易台**：多视图 K 线、一键下单台（止盈/止损可拖拽修改）、完整 T 型期权链、分地区精确手续费与净盈亏，以及内置纪律锁。仅监听 `127.0.0.1`，**不加载任何外部 CDN**，默认**模拟盘 (SIMULATE)**。

![hero](docs/assets/hero-dark-pink.png)

## 截图

所有截图均由无头浏览器在纯模拟券商上渲染（演示净资产 $25,000；无真实账户、路径或 webhook）。

| | |
|---|---|
| ![light](docs/assets/theme-light.png)<br>**浅色主题** | ![chain](docs/assets/option-chain-highlight.png)<br>**T 型链 ±45 档，ATM 居中** |
| ![lotto](docs/assets/eod-lotto-mode.png)<br>**尾盘 Lotto 模式 (SPXW 0DTE)** | ![settings](docs/assets/settings-risk-fees.png)<br>**费率、风控熔断与纪律锁** |

## 核心功能

| 模块 | 说明 |
|---|---|
| 多视图布局与状态记忆 | 1/2/3/4 视图；视图模式、主题、指标重启后保留 |
| 可拖拽子图与下单台 | 拖动副图分隔线（所有窗格共享，双击复位）与右侧下单台宽度 |
| 四标的切换与期权链 | SPX / SPY / QQQ / IWM；T 型链 ±45 / ±80 / 全部，ATM 自动居中，`⌖` 一键回到 ATM |
| DTE 预设与尾盘 Lotto | DTE 预设；美东 15:30–16:00 Lotto 模式：SPXW 0DTE <$1.20 或 ETF 1DTE，收盘倒计时，预挂单提醒 |
| 三段 Runner 止损与防插针追单 | 初始 → 保本 → 追踪三段止损；三跳可成交限价追单，取代裸市价 |
| 熔断与纪律锁 | 日最大亏损/连亏双熔断（锁买不锁卖）、禁止裸卖空、10 秒平仓锁、胖手指上限 |
| 四地区手续费 | 美国居民/非居民/加拿大/香港费率，CBOE 附加费 (SPXW $0.14 vs SPX $0.21)，全局净盈亏 |

### Runner 止损状态机

```mermaid
stateDiagram-v2
    [*] --> INITIAL: 开仓成交，挂初始止损
    INITIAL --> BE_PROTECTED: 触发 TP1 / 达到保本触发价
    BE_PROTECTED --> TRAILING: 达到追踪激活条件
    TRAILING --> TRAILING: 新高 → 止损阶梯上移
    INITIAL --> [*]: 止损触发
    BE_PROTECTED --> [*]: 保本止损触发
    TRAILING --> [*]: 追踪止损触发
```

### 防插针三跳追单

```mermaid
flowchart LR
    A[平仓信号] --> B[第 1 跳：可成交限价<br/>带滑点护栏]
    B -- 未成交 --> C[第 2 跳：+800ms<br/>重新定价、放宽]
    C -- 未成交 --> D[第 3 跳：+1800ms<br/>最终激进限价]
    D -- 未成交 --> E[告警；撤单间隔 100ms + 等待 300ms]
    B -- 成交 --> F((完成))
    C -- 成交 --> F
    D -- 成交 --> F
```

## 快速开始

```bash
python -m venv .venv
.venv\Scripts\activate           # Windows
pip install -r requirements.txt
# 先启动 Moomoo OpenD（模拟账户），然后：
python server.py
```

浏览器打开 <http://127.0.0.1:8766>，升级后请按 **Ctrl + F5**。

> **提示：** 新下载的版本默认**关闭**四个指标（BB·Hull、Volume、WT_X、ES Stoch RSI）。点击顶栏指标按钮（红=关，绿=开），或在首次提示条点「一键全部开启」。

`config.py` 默认 `TRD_ENV = "SIMULATE"`，请勿在不了解风险时切换到真实账户。

## 免责声明

本项目仅供学习研究，**不构成投资建议**。期权交易风险极高，可能损失全部权利金。手续费为估算值，以券商账单为准。软件按“现状”提供，不作任何担保，发送的订单由您自行负责。

## 许可证

本项目基于 [MIT License](./LICENSE) 开源，© 2026 gongxy810。

"""
Moomoo OpenD 期权图表交易台配置文件
"""

OPEND_HOST = "127.0.0.1"
OPEND_PORT = 11111

WEB_HOST = "127.0.0.1"
WEB_PORT = 8766

# 默认使用 Paper Trading ("SIMULATE") 进行测试，也可随时在页面切换为 "REAL"
TRD_ENV = "SIMULATE"
TRD_MARKET = "US"
SECURITY_FIRM = ""
TRADE_UNLOCK_PWD = ""

MAX_ORDER_QTY = 10
DEFAULT_QTY = 1
CLOSE_SLIPPAGE = 0.05
DEFAULT_TP_PCT = 0.30
DEFAULT_SL_PCT = 0.20
MAX_OPS_PER_30S = 12

WATCHLIST_INDEX_ETFS = [
    {"symbol": "SPY", "code": "US.SPY", "name": "SPDR 标普500 ETF"},
    {"symbol": "QQQ", "code": "US.QQQ", "name": "纳指100 ETF"},
    {"symbol": "SPX", "code": "US.SPX", "name": "标普500指数 (含SPXW)"},
    {"symbol": "NDQ", "code": "US.NDX", "name": "纳斯达克100指数"},
    {"symbol": "IWM", "code": "US.IWM", "name": "罗素2000 ETF"},
    {"symbol": "VIX", "code": "US.VIX", "name": "恐慌指数"},
]

WATCHLIST_STOCKS = [
    {"symbol": "TSLA", "code": "US.TSLA", "name": "特斯拉"},
    {"symbol": "AAPL", "code": "US.AAPL", "name": "苹果"},
    {"symbol": "AMZN", "code": "US.AMZN", "name": "亚马逊"},
    {"symbol": "META", "code": "US.META", "name": "Meta Platforms"},
    {"symbol": "GOOG", "code": "US.GOOG", "name": "谷歌 C"},
    {"symbol": "MSFT", "code": "US.MSFT", "name": "微软"},
    {"symbol": "INTC", "code": "US.INTC", "name": "英特尔"},
    {"symbol": "AMD", "code": "US.AMD", "name": "AMD"},
    {"symbol": "IGV", "code": "US.IGV", "name": "北美科技软件 ETF"},
    {"symbol": "MU", "code": "US.MU", "name": "美光科技"},
    {"symbol": "SNDK", "code": "US.SNDK", "name": "闪迪 Sandisk"},
    {"symbol": "NOW", "code": "US.NOW", "name": "ServiceNow"},
    {"symbol": "NVDA", "code": "US.NVDA", "name": "英伟达"},
]

DEFAULT_UNDERLYING = "US.SPY"

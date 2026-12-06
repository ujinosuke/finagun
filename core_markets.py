"""市場ごとの決まり(銘柄キー・株価 CSV の名前・Yahoo のティッカー・時間帯・通貨)。

ToreCan の銘柄キーは、市場をプレフィックスで見分ける。
    東証    "7203"・"130A"(プレフィックスなし。前からの形)   株価 CSV は stock_database/T7203.csv
    米国    "U_AAPL"・"U_BRK-B"・"U_GSPC"(U_ + ティッカー)   株価 CSV は stock_database/U_AAPL.csv
米国のキーは株価 CSV の名前(stem)と同じ。指数は ^ を除いた形(U_GSPC = ^GSPC)で、
正式なティッカーとの対応は US_INDICES(と米国の銘柄一覧 U2612.csv の「ティッカー」の列)に持つ。
今後ほかの市場(FX など)を足すときも、プレフィックスを決めて MARKETS に足す。

使い方(他のプログラムから):
    csv_name("7203")        # "T7203.csv"
    csv_name("U_AAPL")      # "U_AAPL.csv"
    yahoo_ticker("U_BRK-B") # "BRK-B"
    market_of("U_GSPC").currency  # "USD"
    display_code("U_GSPC")  # "^GSPC"(画面に出すコード)
    format_price("U_AAPL", 345.87)  # "$345.87"
"""

from dataclasses import dataclass
from zoneinfo import ZoneInfo

US_PREFIX = "U_"
US_INDEX_MARKET = "米国指数"  # 米国の銘柄一覧で、指数の行の「市場・商品区分」

# 米国の指数(銘柄キー -> (Yahoo のティッカー、名前))
US_INDICES = {
    "U_GSPC": ("^GSPC", "S&P 500"),
    "U_IXIC": ("^IXIC", "NASDAQ 総合指数"),
    "U_DJI": ("^DJI", "ダウ工業株 30 種平均"),
    "U_SOX": ("^SOX", "フィラデルフィア半導体株指数"),
    "U_VIX": ("^VIX", "VIX 指数"),
}


@dataclass(frozen=True)
class Market:
    """市場の決まり。"""
    key: str            # "jp"・"us"
    name: str           # 画面に出す名前
    prefix: str         # 銘柄キーのプレフィックス(東証はなし)
    listed_letter: str  # 銘柄一覧の CSV の頭文字(T2611.csv・U2612.csv)
    currency: str       # 通貨("JPY"・"USD")
    timezone: ZoneInfo  # 取引所の時間帯(日足の日付と、当日の足が確定したかの判定に使う)
    ready_hour: int     # 取引所の時刻でこの時より前は、当日の足が未確定とみなして保存しない


JP = Market("jp", "東証", "", "T", "JPY", ZoneInfo("Asia/Tokyo"), 16)
# 米国は 16 時(東部時間)に引ける。少し余裕をみて 17 時から当日の足を保存する
US = Market("us", "米国", US_PREFIX, "U", "USD", ZoneInfo("America/New_York"), 17)
MARKETS = (JP, US)


def market_of(code: str) -> Market:
    """銘柄キーの市場。"""
    return US if code.startswith(US_PREFIX) else JP


def csv_name(code: str) -> str:
    """株価 CSV のファイル名("7203" -> "T7203.csv"、"U_AAPL" -> "U_AAPL.csv")。"""
    return f"{code}.csv" if market_of(code) is US else f"T{code}.csv"


def code_of_csv(stem: str) -> str:
    """株価 CSV の名前(拡張子なし)から銘柄キー("T7203" -> "7203"、"U_AAPL" -> "U_AAPL")。"""
    return stem if stem.startswith(US_PREFIX) else stem[1:]


def csv_pattern(market: Market) -> str:
    """その市場の株価 CSV を探す glob の形。"""
    return "U_*.csv" if market is US else "T*.csv"


def yahoo_ticker(code: str) -> str:
    """yfinance に渡すティッカー("7203" -> "7203.T"、"U_BRK-B" -> "BRK-B"、"U_GSPC" -> "^GSPC")。"""
    if market_of(code) is US:
        return US_INDICES[code][0] if code in US_INDICES else code[len(US_PREFIX):]
    return f"{code}.T"


def us_code(ticker: str) -> str:
    """米国のティッカーを銘柄キーにする。

    Wikipedia の表記(BRK.B)は yfinance の表記(BRK-B)に直す。指数は ^ を除く(^GSPC -> U_GSPC)。
    """
    return US_PREFIX + ticker.strip().upper().replace(".", "-").removeprefix("^")


def is_index(code: str) -> bool:
    """指数か(通貨の値ではなく、ポイント)。"""
    return code in US_INDICES


def display_code(code: str) -> str:
    """画面に出すコード("7203" -> "7203"、"U_AAPL" -> "AAPL"、"U_GSPC" -> "^GSPC")。"""
    return yahoo_ticker(code) if market_of(code) is US else code


def format_price(code: str, value: float) -> str:
    """株価の表示。東証は円(1,234.5)、米国株はドル($345.87)、指数はポイント(7,297.07)。"""
    if market_of(code) is US:
        return f"{value:,.2f}" if is_index(code) else f"${value:,.2f}"
    return f"{value:,.1f}"


def parse_code(text: str) -> str:
    """コマンドなどで入力された銘柄を銘柄キーにする。

    "7203"・"7203.T" -> "7203"(東証)。"U_AAPL"・"^GSPC" -> 米国のキー。
    英字だけのティッカー(AAPL など)は東証のコード(130A など)と見分けられないので、U_ を付けて入力する。
    """
    text = text.strip().upper()
    if text.startswith("^"):
        return us_code(text)
    if text.startswith(US_PREFIX):
        return us_code(text[len(US_PREFIX):])
    return text.removesuffix(".T")

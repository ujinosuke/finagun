"""市場ごとの決まり(銘柄キー・株価 CSV の名前・Yahoo のティッカー・時間帯・通貨)。

ToreCan の銘柄キーは、市場をプレフィックスで見分ける。
    東証    "7203"・"130A"(プレフィックスなし。前からの形)   株価 CSV は stock_database/T7203.csv
    米国    "U_AAPL"・"U_BRK-B"・"U_GSPC"(U_ + ティッカー)   株価 CSV は stock_database/U_AAPL.csv
    金利    "R_US10Y"・"R_JP10Y"(R_ + 国 + 年限)             CSV は stock_database/R_US10Y.csv
米国のキーは株価 CSV の名前(stem)と同じ。指数は ^ を除いた形(U_GSPC = ^GSPC)で、
正式なティッカーとの対応は US_INDICES(と米国の銘柄一覧 U2612.csv の「ティッカー」の列)に持つ。
金利(国債の利回り)は「金利」のカテゴリ(Market.kind == "rate")。Close に利回り(%)を入れる。
米国債は yfinance の金利指数(^TNX など)、日本国債は財務省の国債金利情報の CSV から取る(core_rates.py)。
今後ほかの市場(FX など)を足すときも、プレフィックスを決めて MARKETS に足す。

使い方(他のプログラムから):
    csv_name("7203")        # "T7203.csv"
    csv_name("U_AAPL")      # "U_AAPL.csv"
    yahoo_ticker("U_BRK-B") # "BRK-B"
    market_of("U_GSPC").currency  # "USD"
    display_code("U_GSPC")  # "^GSPC"(画面に出すコード)
    format_price("U_AAPL", 345.87)  # "$345.87"
    format_price("R_US10Y", 5.022)  # "5.022%"
    format_change("R_US10Y", 5.022, 5.076)  # "-5.4bp"(金利は変化幅。株価は騰落率)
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


RATE_PREFIX = "R_"
RATE_MARKET = "金利"  # 金利の行の「市場・商品区分」(検索の一覧に足す行。core_stocks.load_listed)
# 米国債の利回り(キー -> (Yahoo の金利指数、名前))。yfinance の値はすでに % 単位(^TNX 5.022 = 5.022%)
US_RATES = {
    "R_US3M": ("^IRX", "米国債 3か月 利回り"),
    "R_US5Y": ("^FVX", "米国債 5年 利回り"),
    "R_US10Y": ("^TNX", "米国債 10年 利回り"),
    "R_US30Y": ("^TYX", "米国債 30年 利回り"),
}
# 日本国債の利回り(キー -> (財務省の国債金利情報の CSV の列、名前))
JP_RATES = {
    "R_JP2Y": ("2年", "日本国債 2年 利回り"),
    "R_JP5Y": ("5年", "日本国債 5年 利回り"),
    "R_JP10Y": ("10年", "日本国債 10年 利回り"),
    "R_JP20Y": ("20年", "日本国債 20年 利回り"),
    "R_JP30Y": ("30年", "日本国債 30年 利回り"),
}
RATES = {code: name for code, (_, name) in (US_RATES | JP_RATES).items()}  # 金利のキー -> 名前


@dataclass(frozen=True)
class Market:
    """市場の決まり。"""
    key: str            # "jp"・"us"・"rate_us"・"rate_jp"
    name: str           # 画面に出す名前
    prefix: str         # 銘柄キーのプレフィックス(東証はなし)
    listed_letter: str  # 銘柄一覧の CSV の頭文字(T2611.csv・U2612.csv。金利は一覧がないので空)
    currency: str       # 通貨("JPY"・"USD"。金利は空)
    timezone: ZoneInfo  # 取引所の時間帯(日足の日付と、当日の足が確定したかの判定に使う)
    ready_hour: int     # 取引所の時刻でこの時より前は、当日の足が未確定とみなして保存しない
    kind: str = "stock"  # "stock"(株価。ローソク足)・"rate"(金利。折れ線、単位は %)
    lag_days: int = 0   # 公表が遅れる営業日数(データが最新かの判定で、その分だけ前の日まであればよい)


JP = Market("jp", "東証", "", "T", "JPY", ZoneInfo("Asia/Tokyo"), 16)
# 米国は 16 時(東部時間)に引ける。少し余裕をみて 17 時から当日の足を保存する
US = Market("us", "米国", US_PREFIX, "U", "USD", ZoneInfo("America/New_York"), 17)
# 米国債の利回り(yfinance)。米国株と同じ時刻で判定する
RATE_US = Market("rate_us", "米国金利", "R_US", "", "", ZoneInfo("America/New_York"), 17, kind="rate")
# 日本国債の利回り(財務省)。公表は翌営業日になることが多いので、1 営業日の遅れを見込む
RATE_JP = Market("rate_jp", "日本金利", "R_JP", "", "", ZoneInfo("Asia/Tokyo"), 18, kind="rate", lag_days=1)
MARKETS = (JP, US, RATE_US, RATE_JP)
RATE_MARKETS = (RATE_US, RATE_JP)


def market_of(code: str) -> Market:
    """銘柄キーの市場。"""
    if code.startswith(RATE_US.prefix):
        return RATE_US
    if code.startswith(RATE_JP.prefix):
        return RATE_JP
    return US if code.startswith(US_PREFIX) else JP


def is_rate(code: str) -> bool:
    """金利(国債の利回り)のキーか。チャート・サムネイルは折れ線で描き、前日比は変化幅で出す。"""
    return market_of(code).kind == "rate"


def csv_name(code: str) -> str:
    """株価 CSV のファイル名("7203" -> "T7203.csv"、"U_AAPL" -> "U_AAPL.csv"、"R_US10Y" -> "R_US10Y.csv")。"""
    return f"T{code}.csv" if market_of(code) is JP else f"{code}.csv"


def code_of_csv(stem: str) -> str:
    """株価 CSV の名前(拡張子なし)から銘柄キー("T7203" -> "7203"、"U_AAPL" -> "U_AAPL")。"""
    return stem if stem.startswith((US_PREFIX, RATE_PREFIX)) else stem[1:]


def csv_pattern(market: Market) -> str:
    """その市場の株価 CSV を探す glob の形。"""
    return "T*.csv" if market is JP else f"{market.prefix}*.csv"


def market_codes(market: Market) -> list[str]:
    """一覧のファイルを持たない市場(金利)の、決まった銘柄キー。"""
    return list({RATE_US: US_RATES, RATE_JP: JP_RATES}.get(market, {}))


def yahoo_ticker(code: str) -> str:
    """yfinance に渡すティッカー("7203" -> "7203.T"、"U_BRK-B" -> "BRK-B"、"U_GSPC" -> "^GSPC"、"R_US10Y" -> "^TNX")。

    日本国債の利回り(R_JP...)は yfinance にないので ValueError(core_rates.py が財務省から取る)。
    """
    market = market_of(code)
    if market is RATE_US:
        return US_RATES[code][0]
    if market is RATE_JP:
        raise ValueError(f"{code} は yfinance では取得できません(財務省の国債金利情報から取得します)")
    if market is US:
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
    """画面に出すコード("7203" -> "7203"、"U_AAPL" -> "AAPL"、"U_GSPC" -> "^GSPC"、"R_US10Y" -> "US10Y")。"""
    if is_rate(code):
        return code[len(RATE_PREFIX):]
    return yahoo_ticker(code) if market_of(code) is US else code


def format_price(code: str, value: float) -> str:
    """株価の表示。東証は円(1,234.5)、米国株はドル($345.87)、指数はポイント(7,297.07)、金利は %(5.022%)。"""
    if is_rate(code):
        return f"{value:.3f}%"
    if market_of(code) is US:
        return f"{value:,.2f}" if is_index(code) else f"${value:,.2f}"
    return f"{value:,.1f}"


def format_change(code: str, last: float, previous: float) -> str:
    """前日比の表示。株価は騰落率(+1.23%)、金利は変化幅を bp(1bp = 0.01 ポイント)で出す(-5.4bp)。

    計算できない(前日が 0 など)ときは空文字。
    """
    if is_rate(code):
        return f"{(last - previous) * 100:+.1f}bp"
    return f"{(last / previous - 1) * 100:+.2f}%" if previous else ""


def parse_code(text: str) -> str:
    """コマンドなどで入力された銘柄を銘柄キーにする。

    "7203"・"7203.T" -> "7203"(東証)。"U_AAPL"・"^GSPC" -> 米国のキー。
    英字だけのティッカー(AAPL など)は東証のコード(130A など)と見分けられないので、U_ を付けて入力する。
    """
    text = text.strip().upper()
    if text.startswith(RATE_PREFIX):
        return text
    if text.startswith("^"):
        return us_code(text)
    if text.startswith(US_PREFIX):
        return us_code(text[len(US_PREFIX):])
    return text.removesuffix(".T")

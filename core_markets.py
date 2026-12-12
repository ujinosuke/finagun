"""市場ごとの決まり(銘柄キー・株価 CSV の名前・Yahoo のティッカー・時間帯・通貨)。

ToreCan の銘柄キーは、市場をプレフィックスで見分ける。
    東証    "7203"・"130A"(プレフィックスなし。前からの形)   株価 CSV は stock_database/T7203.csv
    米国    "U_AAPL"・"U_BRK-B"・"U_GSPC"(U_ + ティッカー)   株価 CSV は stock_database/U_AAPL.csv
    金利    "R_US10Y"・"R_JP10Y"(R_ + 国 + 年限)             CSV は stock_database/R_US10Y.csv
    FX      "F_USDJPY"(F_ + 基軸通貨 + 決済通貨)              CSV は stock_database/F_USDJPY.csv
    商品    "C_GC"(C_ + 先物の語幹)                           CSV は stock_database/C_GC.csv
    暗号    "K_BTCJPY"(K_ + コイン + 通貨)                    CSV は stock_database/K_BTCJPY.csv
米国のキーは株価 CSV の名前(stem)と同じ。指数は ^ を除いた形(U_GSPC = ^GSPC)で、
正式なティッカーとの対応は US_INDICES(と米国の銘柄一覧 U2612.csv の「ティッカー」の列)に持つ。
金利(国債の利回り)は「金利」のカテゴリ(Market.kind == "rate")。Close に利回り(%)を入れる。
米国債は yfinance の金利指数(^TNX など)、日本国債は財務省の国債金利情報の CSV から取る(core_rates.py)。
FX(外国為替。Market.kind == "fx")は yfinance の USDJPY=X の形で取る。日付はロンドンの日付(Yahoo の FX の日足の区切り)。
ペアの一覧(マスタ)は listed_stocks/F2612.csv(core_listup_fx.py で作る)。出来高はない(0)。
コモディティ(Market.kind == "commodity")は yfinance の GC=F の形(主要な先物の継続価格。限月の乗り換えの調整はしない)。
一覧は決まった表 COMMODITIES(金利と同じく、一覧のファイルは作らない)。値の単位は先物ごとに違う(穀物などはセント建て)。
暗号通貨(Market.kind == "crypto")は yfinance の BTC-JPY の形。日付は UTC の日付で、週末も取引する。
組み合わせの一覧(マスタ)は listed_stocks/K2612.csv(core_listup_crypto.py で作る)。出来高は単位が株と違うので出さない。
今後ほかの市場を足すときも、プレフィックスを決めて MARKETS に足す。

使い方(他のプログラムから):
    csv_name("7203")        # "T7203.csv"
    csv_name("U_AAPL")      # "U_AAPL.csv"
    yahoo_ticker("U_BRK-B") # "BRK-B"
    market_of("U_GSPC").currency  # "USD"
    display_code("U_GSPC")  # "^GSPC"(画面に出すコード)
    format_price("U_AAPL", 345.87)  # "$345.87"
    format_price("R_US10Y", 5.022)  # "5.022%"
    format_change("R_US10Y", 5.022, 5.076)  # "-5.4bp"(金利は変化幅。株価は騰落率)
    display_code("F_USDJPY")  # "USD/JPY"
    format_price("F_EURUSD", 1.081315)  # "1.08132"(円絡みは小数 3 桁、それ以外は 5 桁)
    display_code("C_GC"), display_code("K_BTCJPY")  # "GC"、"BTC/JPY"
    format_price("K_XRPUSD", 0.7757)  # "0.775700"(暗号通貨は有効数字 6 桁)
"""

import math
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
    "U_RUT": ("^RUT", "ラッセル 2000"),
    "U_HSI": ("^HSI", "ハンセン指数(香港)"),
    "U_N225": ("^N225", "日経平均株価"),
}
# 米国の時間帯で扱わない指数(銘柄キー -> (取引所の時間帯、当日の足を保存し始める時刻))。
# 日付は取引所の日付(yfinance が取引所の時間帯で返す)。当日の足が確定したかの判定だけを取引所に合わせる。
# 香港は 16 時、東証は 15 時 30 分に引ける。少し余裕をみる
INDEX_SESSIONS = {
    "U_HSI": (ZoneInfo("Asia/Hong_Kong"), 17),
    "U_N225": (ZoneInfo("Asia/Tokyo"), 16),
}

# 合成の指標(銘柄キー -> (分子のキー、分母のキー、画面に出すコード、名前))。Yahoo からは取らず、
# データ更新(core_gather._gather)で 2 つの保存済みの株価 CSV を割って CSV を作る(両方に値がある日だけ)。
# 米国の銘柄一覧に指数として載せる(検索・ウォッチリスト・チャートは他の指数と同じに扱える)
SYNTHETICS = {
    "U_N225USD": ("U_N225", "F_USDJPY", "N225USD", "日経平均 ドル建て(NIKKEI JPYUSD)"),
}

US_ETF_MARKET = "米国ETF"  # 米国の銘柄一覧で、追加した ETF の行の「市場・商品区分」
US_ADR_MARKET = "ADR"      # 同じく、米国に上場している外国企業の預託証券(ADR)
US_STOCK_MARKET = "米国株"  # 同じく、構成銘柄ではない米国の個別株
# 構成銘柄(S&P 500・Nasdaq-100)とは別に、米国の銘柄一覧に必ず載せる銘柄
# (銘柄キー -> (名前、市場・商品区分、セクター、サブ業種))。core_listup_us.py を実行し直しても消えない。
# 構成銘柄にも入っている銘柄は、構成銘柄の行を残す(区分は S&P 500 などのまま)
US_EXTRAS = {
    "U_TSM": ("Taiwan Semiconductor Manufacturing", US_ADR_MARKET, "Information Technology", "Semiconductors"),
    "U_SPCX": ("Space Exploration Technologies (SpaceX)", US_STOCK_MARKET, "Industrials", "Aerospace & Defense"),
    "U_SOXL": ("Direxion Daily Semiconductor Bull 3X", US_ETF_MARKET, "-", "-"),
    "U_SOXS": ("Direxion Daily Semiconductor Bear 3X", US_ETF_MARKET, "-", "-"),
    "U_HYG": ("iShares iBoxx $ High Yield Corporate Bond ETF", US_ETF_MARKET, "-", "-"),
    "U_XLRE": ("Real Estate Select Sector SPDR Fund", US_ETF_MARKET, "-", "-"),
    "U_VTV": ("Vanguard Value ETF", US_ETF_MARKET, "-", "-"),
    "U_TLT": ("iShares 20+ Year Treasury Bond ETF", US_ETF_MARKET, "-", "-"),
    "U_VTI": ("Vanguard Total Stock Market ETF", US_ETF_MARKET, "-", "-"),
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

FX_PREFIX = "F_"
FX_MARKET = "FX"  # FX の行の「市場・商品区分」(ペアの一覧 F2612.csv)
# 対象の通貨(コード -> 名前)。並びは基軸通貨にする順(前ほど基軸。EUR/USD・USD/JPY・TRY/JPY の向きになる)。
# 円はどの通貨に対しても決済通貨(後ろ)にする(日本で一般的な ○○/円 の向き)
FX_CURRENCIES = {
    "EUR": "ユーロ", "GBP": "英ポンド", "AUD": "豪ドル", "NZD": "NZドル", "USD": "米ドル", "CAD": "カナダドル",
    "CHF": "スイスフラン", "SGD": "シンガポールドル", "HKD": "香港ドル", "CNY": "人民元",
    "SEK": "スウェーデンクローナ", "NOK": "ノルウェークローネ", "DKK": "デンマーククローネ",
    "PLN": "ポーランドズロチ", "HUF": "ハンガリーフォリント", "CZK": "チェココルナ", "TRY": "トルコリラ",
    "ZAR": "南アフリカランド", "MXN": "メキシコペソ", "THB": "タイバーツ", "JPY": "円",
}
# 検索で使う通貨の呼び方(日本での通称)。組み合わせてペアの別名にする("ドル" + "円" -> "ドル円"。fx_aliases)
FX_NICKNAMES = {
    "USD": ("ドル", "米ドル"), "EUR": ("ユーロ",), "GBP": ("ポンド",), "AUD": ("豪ドル", "オージー"),
    "NZD": ("NZドル", "キウイ"), "CAD": ("カナダドル", "カナダ"), "CHF": ("スイスフラン", "スイス", "フラン"),
    "TRY": ("トルコリラ", "リラ"), "ZAR": ("南アフリカランド", "ランド"), "MXN": ("メキシコペソ", "ペソ"),
    "CNY": ("人民元",), "JPY": ("円",),
}

COMMODITY_PREFIX = "C_"
COMMODITY_MARKET = "コモディティ"  # コモディティの行の「市場・商品区分」(検索の一覧に足す行。core_stocks.load_listed)
# コモディティ(キー -> (名前、値の単位、表示の小数の桁、分類))。桁は各先物の呼び値(最小の値動き)に合わせる
COMMODITIES = {
    "C_GC": ("金", "ドル/トロイオンス", 1, "貴金属"),
    "C_SI": ("銀", "ドル/トロイオンス", 3, "貴金属"),
    "C_HG": ("銅", "ドル/ポンド", 4, "貴金属"),
    "C_PL": ("プラチナ", "ドル/トロイオンス", 1, "貴金属"),
    "C_PA": ("パラジウム", "ドル/トロイオンス", 1, "貴金属"),
    "C_CL": ("WTI原油", "ドル/バレル", 2, "エネルギー"),
    "C_BZ": ("ブレント原油", "ドル/バレル", 2, "エネルギー"),
    "C_NG": ("天然ガス", "ドル/百万BTU", 3, "エネルギー"),
    "C_RB": ("ガソリン", "ドル/ガロン", 4, "エネルギー"),
    "C_HO": ("暖房油", "ドル/ガロン", 4, "エネルギー"),
    "C_ZC": ("コーン", "セント/ブッシェル", 2, "農産物"),
    "C_ZS": ("大豆", "セント/ブッシェル", 2, "農産物"),
    "C_ZW": ("小麦", "セント/ブッシェル", 2, "農産物"),
    "C_KC": ("コーヒー", "セント/ポンド", 2, "農産物"),
    "C_SB": ("砂糖", "セント/ポンド", 2, "農産物"),
    "C_CC": ("ココア", "ドル/トン", 0, "農産物"),
    "C_CT": ("綿花", "セント/ポンド", 2, "農産物"),
    "C_LE": ("生牛", "セント/ポンド", 3, "畜産"),
    "C_HE": ("赤身豚", "セント/ポンド", 3, "畜産"),
}

CRYPTO_PREFIX = "K_"
CRYPTO_MARKET = "暗号通貨"  # 暗号通貨の行の「市場・商品区分」(組み合わせの一覧 K2612.csv)
# 対象のコイン(コード -> 名前)と、値の通貨
CRYPTO_COINS = {
    "BTC": "ビットコイン", "ETH": "イーサリアム", "XRP": "エックスアールピー", "SOL": "ソラナ", "DOGE": "ドージコイン",
    "ADA": "カルダノ", "LTC": "ライトコイン", "BCH": "ビットコインキャッシュ", "LINK": "チェーンリンク",
    "XLM": "ステラルーメン", "DOT": "ポルカドット", "AVAX": "アバランチ", "NEAR": "ニア", "ATOM": "コスモス",
    "ETC": "イーサリアムクラシック",
}
CRYPTO_QUOTES = ("USD", "JPY")
CRYPTO_SIGNIFICANT = 6  # 暗号通貨の価格の表示の有効数字(BTC/JPY 7,489,680、XRP/USD 0.775700)


@dataclass(frozen=True)
class Market:
    """市場の決まり。"""
    key: str            # "jp"・"us"・"rate_us"・"rate_jp"・"fx"・"commodity"・"crypto"
    name: str           # 画面に出す名前
    prefix: str         # 銘柄キーのプレフィックス(東証はなし)
    listed_letter: str  # 銘柄一覧の CSV の頭文字(T2611.csv・U2612.csv・F2612.csv・K2612.csv。金利・コモディティは一覧がないので空)
    currency: str       # 通貨("JPY"・"USD"。金利・FX は空。FX の値の通貨はペアの決済通貨)
    timezone: ZoneInfo  # 取引所の時間帯(日足の日付と、当日の足が確定したかの判定に使う)
    ready_hour: int     # 取引所の時刻でこの時より前は、当日の足が未確定とみなして保存しない(24 なら当日の足は保存しない)
    kind: str = "stock"  # "stock"(株価)・"rate"(金利。折れ線、単位は %)・"fx"(為替)・"commodity"(商品先物)・"crypto"(暗号通貨)
    lag_days: int = 0   # 公表が遅れる営業日数(データが最新かの判定で、その分だけ前の日まであればよい)
    weekends: bool = False  # 週末も取引する(暗号通貨)。データが最新かの判定で週末を飛ばさない
    volume: bool = True     # 出来高を出すか(チャート・サムネイルの出来高の段。金利・FX・暗号通貨は出さない)
    start: str | None = None  # 取得の開始日(None は core_gather.START_DATE = 2016-01-01)
    bars_per_year: int = 250  # 1 年の足の数(銘柄比較のボラティリティの年率換算。暗号通貨は 365)


JP = Market("jp", "東証", "", "T", "JPY", ZoneInfo("Asia/Tokyo"), 16)
# 米国は 16 時(東部時間)に引ける。少し余裕をみて 17 時から当日の足を保存する
US = Market("us", "米国", US_PREFIX, "U", "USD", ZoneInfo("America/New_York"), 17)
# 米国債の利回り(yfinance)。米国株と同じ時刻で判定する
RATE_US = Market("rate_us", "米国金利", "R_US", "", "", ZoneInfo("America/New_York"), 17, kind="rate", volume=False)
# 日本国債の利回り(財務省)。公表は翌営業日になることが多いので、1 営業日の遅れを見込む
RATE_JP = Market("rate_jp", "日本金利", "R_JP", "", "", ZoneInfo("Asia/Tokyo"), 18, kind="rate", lag_days=1,
                 volume=False)
# FX。Yahoo の FX の日足はロンドンの日付で区切る(月曜〜金曜。週末の足はない)。その日が終わるまで(日付が変わるまで)は
# 未確定とみなすので、ready_hour は 24(当日の足は保存しない。データが最新かは前の平日まであればよい)
FX = Market("fx", "FX", FX_PREFIX, "F", "", ZoneInfo("Europe/London"), 24, kind="fx", volume=False)
# コモディティ(CME などの先物)。米国株と同じく、東部時間の 17 時から当日の足を保存する。週末の足はない
COMMODITY = Market("commodity", "コモディティ", COMMODITY_PREFIX, "", "USD", ZoneInfo("America/New_York"), 17,
                   kind="commodity")
# 暗号通貨。24 時間 365 日取引で、日足は UTC の日付で区切る(日本時間の 9 時に日が変わる)。UTC の当日の足は保存しない。
# 始まりはコインごとに違う(BTC は 2014 年)ので、ある分だけ取る
CRYPTO = Market("crypto", "暗号通貨", CRYPTO_PREFIX, "K", "", ZoneInfo("UTC"), 24, kind="crypto",
                weekends=True, volume=False, start="2010-01-01", bars_per_year=365)
MARKETS = (JP, US, RATE_US, RATE_JP, FX, COMMODITY, CRYPTO)
RATE_MARKETS = (RATE_US, RATE_JP)


def market_of(code: str) -> Market:
    """銘柄キーの市場。"""
    if code.startswith(RATE_US.prefix):
        return RATE_US
    if code.startswith(RATE_JP.prefix):
        return RATE_JP
    if code.startswith(FX_PREFIX):
        return FX
    if code.startswith(COMMODITY_PREFIX):
        return COMMODITY
    if code.startswith(CRYPTO_PREFIX):
        return CRYPTO
    return US if code.startswith(US_PREFIX) else JP


def is_rate(code: str) -> bool:
    """金利(国債の利回り)のキーか。チャート・サムネイルは折れ線で描き、前日比は変化幅で出す。"""
    return market_of(code).kind == "rate"


def is_fx(code: str) -> bool:
    """FX(通貨ペア)のキーか。"""
    return code.startswith(FX_PREFIX)


def is_commodity(code: str) -> bool:
    """コモディティ(商品先物)のキーか。"""
    return code.startswith(COMMODITY_PREFIX)


def is_crypto(code: str) -> bool:
    """暗号通貨のキーか。"""
    return code.startswith(CRYPTO_PREFIX)


def has_volume(code: str) -> bool:
    """出来高を出すか。金利・FX・暗号通貨は出さない(チャート・サムネイルの出来高の段を出さない。Market.volume)。"""
    return market_of(code).volume


def crypto_pair(code: str) -> tuple[str, str]:
    """暗号通貨のキーを (コイン, 通貨) にする("K_BTCJPY" -> ("BTC", "JPY")。通貨は最後の 3 文字)。"""
    pair = code[len(CRYPTO_PREFIX):]
    return pair[:-3], pair[-3:]


def crypto_code(coin: str, quote: str) -> str:
    """(コイン, 通貨) -> 暗号通貨のキー("BTC", "JPY" -> "K_BTCJPY")。"""
    return f"{CRYPTO_PREFIX}{coin}{quote}"


def crypto_name(code: str) -> str:
    """暗号通貨の名前("K_BTCJPY" -> "ビットコイン/円")。"""
    coin, quote = crypto_pair(code)
    return f"{CRYPTO_COINS.get(coin, coin)}/{FX_CURRENCIES.get(quote, quote)}"


def commodity_unit(code: str) -> str | None:
    """コモディティの値の単位("C_ZC" -> "セント/ブッシェル")。コモディティでなければ None。"""
    return COMMODITIES[code][1] if code in COMMODITIES else None


def fx_pair(code: str) -> tuple[str, str]:
    """通貨ペアのキーを (基軸通貨, 決済通貨) にする("F_USDJPY" -> ("USD", "JPY"))。"""
    pair = code[len(FX_PREFIX):]
    return pair[:3], pair[3:]


def fx_code(base: str, quote: str) -> str:
    """(基軸通貨, 決済通貨) -> 通貨ペアのキー("USD", "JPY" -> "F_USDJPY")。"""
    return f"{FX_PREFIX}{base}{quote}"


def fx_name(code: str) -> str:
    """通貨ペアの名前("F_USDJPY" -> "米ドル/円")。知らない通貨はコードのまま。"""
    return "/".join(FX_CURRENCIES.get(c, c) for c in fx_pair(code))


def fx_aliases(code: str) -> list[str]:
    """通貨ペアの検索用の別名("F_USDJPY" -> ["ドル円", "米ドル円"]、"F_EURUSD" -> ["ユーロドル", "ユーロ米ドル"])。

    先頭が一番よく使う呼び方。通称のない通貨は名前(FX_CURRENCIES)のまま使う。
    """
    base, quote = (FX_NICKNAMES.get(c) or (FX_CURRENCIES.get(c, c),) for c in fx_pair(code))
    return [b + q for b in base for q in quote]


def price_digits(code: str, value: float | None = None) -> int:
    """値を表示するときの小数の桁数。FX は円絡みのペアが 3 桁(159.123)、それ以外は 5 桁(1.08542)。

    東証は 1 桁、米国(株・指数)は 2 桁、金利は 3 桁。コモディティは先物ごと(COMMODITIES。金 1 桁、銅 4 桁 など)。
    暗号通貨は値の大きさで決める(有効数字 CRYPTO_SIGNIFICANT 桁、小数は 0〜8 桁。value がなければ 2 桁)。
    """
    if is_crypto(code):
        if value is None or not math.isfinite(value) or value == 0:
            return 2
        return max(0, min(8, CRYPTO_SIGNIFICANT - 1 - math.floor(math.log10(abs(value)))))
    if is_commodity(code):
        return COMMODITIES[code][2] if code in COMMODITIES else 2
    if is_fx(code):
        return 3 if "JPY" in fx_pair(code) else 5
    if is_rate(code):
        return 3
    return 2 if market_of(code) is US else 1


def csv_name(code: str) -> str:
    """株価 CSV のファイル名("7203" -> "T7203.csv"、"U_AAPL" -> "U_AAPL.csv"、"R_US10Y" -> "R_US10Y.csv")。"""
    return f"T{code}.csv" if market_of(code) is JP else f"{code}.csv"


def code_of_csv(stem: str) -> str:
    """株価 CSV の名前(拡張子なし)から銘柄キー("T7203" -> "7203"、"U_AAPL" -> "U_AAPL")。"""
    return stem if stem.startswith((US_PREFIX, RATE_PREFIX, FX_PREFIX, COMMODITY_PREFIX, CRYPTO_PREFIX)) else stem[1:]


def csv_pattern(market: Market) -> str:
    """その市場の株価 CSV を探す glob の形。"""
    return "T*.csv" if market is JP else f"{market.prefix}*.csv"


def market_codes(market: Market) -> list[str]:
    """一覧のファイルを持たない市場(金利・コモディティ)の、決まった銘柄キー。"""
    return list({RATE_US: US_RATES, RATE_JP: JP_RATES, COMMODITY: COMMODITIES}.get(market, {}))


def yahoo_ticker(code: str) -> str:
    """yfinance に渡すティッカー("7203" -> "7203.T"、"U_BRK-B" -> "BRK-B"、"U_GSPC" -> "^GSPC"、"R_US10Y" -> "^TNX"、
    "F_USDJPY" -> "USDJPY=X")。

    日本国債の利回り(R_JP...)は yfinance にないので ValueError(core_rates.py が財務省から取る)。
    """
    market = market_of(code)
    if market is RATE_US:
        return US_RATES[code][0]
    if market is RATE_JP:
        raise ValueError(f"{code} は yfinance では取得できません(財務省の国債金利情報から取得します)")
    if market is US:
        if code in SYNTHETICS:
            raise ValueError(f"{code} は合成の指標なので、yfinance では取得できません(保存済みの CSV から作ります)")
        return US_INDICES[code][0] if code in US_INDICES else code[len(US_PREFIX):]
    if market is FX:
        return f"{code[len(FX_PREFIX):]}=X"
    if market is COMMODITY:
        return f"{code[len(COMMODITY_PREFIX):]}=F"
    if market is CRYPTO:
        return "-".join(crypto_pair(code))
    return f"{code}.T"


def session_of(code: str) -> tuple[ZoneInfo, int]:
    """当日の足が確定したかの判定に使う (取引所の時間帯、ready_hour)。ふつうは市場の値、香港・東証の指数は取引所の値。"""
    if code in INDEX_SESSIONS:
        return INDEX_SESSIONS[code]
    market = market_of(code)
    return market.timezone, market.ready_hour


def is_synthetic(code: str) -> bool:
    """合成の指標(SYNTHETICS。Yahoo からは取らず、保存済みの CSV から作る)か。"""
    return code in SYNTHETICS


def is_etf(code: str) -> bool:
    """米国の追加銘柄のうちの ETF か(会社指標を取らない)。"""
    return code in US_EXTRAS and US_EXTRAS[code][1] == US_ETF_MARKET


def us_code(ticker: str) -> str:
    """米国のティッカーを銘柄キーにする。

    Wikipedia の表記(BRK.B)は yfinance の表記(BRK-B)に直す。指数は ^ を除く(^GSPC -> U_GSPC)。
    """
    return US_PREFIX + ticker.strip().upper().replace(".", "-").removeprefix("^")


def is_index(code: str) -> bool:
    """指数か(通貨の値ではなく、ポイント)。合成の指標(日経平均 ドル建て)も指数として扱う。"""
    return code in US_INDICES or code in SYNTHETICS


def display_code(code: str) -> str:
    """画面に出すコード("7203" -> "7203"、"U_AAPL" -> "AAPL"、"U_GSPC" -> "^GSPC"、"R_US10Y" -> "US10Y"、
    "F_USDJPY" -> "USD/JPY")。"""
    if is_fx(code):
        return "/".join(fx_pair(code))
    if is_crypto(code):
        return "/".join(crypto_pair(code))
    if is_commodity(code):
        return code[len(COMMODITY_PREFIX):]
    if is_rate(code):
        return code[len(RATE_PREFIX):]
    if code in SYNTHETICS:
        return SYNTHETICS[code][2]
    return yahoo_ticker(code) if market_of(code) is US else code


def format_price(code: str, value: float) -> str:
    """株価の表示。東証は円(1,234.5)、米国株はドル($345.87)、指数はポイント(7,297.07)、金利は %(5.022%)、
    FX はレート(円絡みは小数 3 桁 160.935、それ以外は 5 桁 1.08132)。"""
    if is_fx(code) or is_commodity(code) or is_crypto(code):
        # コモディティは単位が先物ごとに違う(穀物などはセント建て)ので、$ を付けない
        return f"{value:,.{price_digits(code, value)}f}"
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
    FX は "F_USDJPY"・"USD/JPY"・"USDJPY=X" -> "F_USDJPY"。
    コモディティは "C_GC"・"GC=F" -> "C_GC"。暗号通貨は "K_BTCJPY"・"BTC/JPY"・"BTC-JPY" -> "K_BTCJPY"
    (/・- の前がコインなら暗号通貨。FX の / の判定より先に見る)。
    R_・F_・C_・K_ を付けない "US10Y"・"USDJPY"・"GC"・"BTCJPY" は、core_gather.resolve_code が CSV のあるものを選ぶ。
    """
    text = text.strip().upper()
    if text.startswith((RATE_PREFIX, FX_PREFIX, COMMODITY_PREFIX, CRYPTO_PREFIX)):
        return text
    if text.endswith("=F") and text[:-2].isalpha():
        return COMMODITY_PREFIX + text[:-2]
    for separator in ("/", "-"):
        coin, sep, quote = text.partition(separator)
        if sep and coin in CRYPTO_COINS and quote in CRYPTO_QUOTES:
            return crypto_code(coin, quote)
    pair = text.removesuffix("=X").replace("/", "")
    if (text.endswith("=X") or "/" in text) and len(pair) == 6 and pair.isalpha():
        return FX_PREFIX + pair
    if text.startswith("^"):
        return us_code(text)
    if text.startswith(US_PREFIX):
        return us_code(text[len(US_PREFIX):])
    return text.removesuffix(".T")

"""銘柄一覧の読み込みと、銘柄の検索(GUI を含まない部分)。

listed_stocks フォルダの最新の銘柄一覧 CSV(core_listup_stocks.py で生成)を読み込む。
us=True のときは、米国の銘柄一覧(U2612.csv など。core_listup_us.py で生成)も続けて読む
(米国の銘柄キーは U_AAPL の形。core_markets.py)。米国の銘柄一覧がなければ東証だけ。
rates=True のときは、金利(日米の国債の利回り。R_US10Y など)の行も足す(「市場・商品区分」は「金利」)。
スクリーニングは金利を対象にしないので、rates を付けずに読む。
fx=True のときは、FX の通貨ペアの一覧(F2612.csv など。core_listup_fx.py で生成)の行も足す(「市場・商品区分」は「FX」)。
commodities=True のときは、コモディティ(C_GC など。決まった表 core_markets.COMMODITIES)の行を足す
(「市場・商品区分」は「コモディティ」、「33業種区分」は分類(貴金属など))。"gc"・"gc=f"・"金"・"原油" で探せる。
crypto=True のときは、暗号通貨の一覧(K2612.csv など。core_listup_crypto.py で生成)の行を足す。
"btc/jpy"・"btcjpy"・"btc-jpy"・"ビットコイン" で探せる。
FX は "USD/JPY"・"USDJPY" のどちらの形でも、"ドル円"・"ユーロドル" のような日本での呼び方でも探せる
(呼び方が先頭から一致するペアを先に並べる。"ドル円" なら 豪ドル円 などより 米ドル/円 が先)。
銘柄の検索では、銘柄コードまたは銘柄名の一部で銘柄を探す。
全角・半角、大文字・小文字、ひらがな・カタカナは区別しない。

検索の入力欄と候補の一覧(tkinter の部品)は、gui_widgets.py の StockSearchBox にある。

使い方(他のプログラムから):
    listed = load_listed()
    index = stock_index(listed)
    for stock in search_stocks(index, "トヨタ"):
        print(stock.code, stock.name, stock.market)
"""

import unicodedata
from dataclasses import dataclass

import pandas as pd

from core_gather import EXCLUDED_MARKETS, latest_listed_stocks_csv
from core_markets import (
    COMMODITIES, COMMODITY_MARKET, CRYPTO, FX, RATE_MARKET, RATES, US, display_code, fx_aliases, is_commodity, is_crypto,
    is_fx, yahoo_ticker,
)

MAX_CANDIDATES = 50  # 検索で返す銘柄の最大の数

# ひらがな -> カタカナ(銘柄名はカタカナが多いので、ひらがなで入力しても見つかるようにする)
HIRAGANA_TO_KATAKANA = {c: c + 0x60 for c in range(0x3041, 0x3097)}


def _read_listed(market) -> pd.DataFrame | None:
    """米国・FX の最新の一覧。なければ None。"""
    try:
        return pd.read_csv(latest_listed_stocks_csv(market), dtype=str, encoding="utf-8-sig")
    except FileNotFoundError:
        return None


def _read_us_listed() -> pd.DataFrame | None:
    """米国の最新の銘柄一覧。なければ None。"""
    return _read_listed(US)


def _rate_rows() -> pd.DataFrame:
    """金利のキーを、銘柄一覧と同じ列の行にする(検索や銘柄名の表示に使う)。"""
    return pd.DataFrame([{"コード": code, "銘柄名": name, "市場・商品区分": RATE_MARKET, "33業種区分": "-"}
                         for code, name in RATES.items()])


def _commodity_rows() -> pd.DataFrame:
    """コモディティのキーを、銘柄一覧と同じ列の行にする(「33業種区分」は分類)。"""
    return pd.DataFrame([{"コード": code, "銘柄名": name, "市場・商品区分": COMMODITY_MARKET, "33業種区分": group}
                         for code, (name, _, _, group) in COMMODITIES.items()])


def load_listed(us: bool = False, rates: bool = False, fx: bool = False, commodities: bool = False,
                crypto: bool = False) -> pd.DataFrame:
    """最新の銘柄一覧を読み込む(コードが行の名前。core_gather.py が取得しない市場は除く)。

    us=True なら、米国の銘柄一覧も後ろに足す(東証の銘柄の後に、U_AAPL などの行が並ぶ)。
    rates=True なら、金利(R_US10Y など)の行も足す。fx=True なら、FX のペア(F_USDJPY など)の行を後ろに足す。
    commodities=True ならコモディティ(C_GC など)の行を先頭に(金利の次に)、crypto=True なら暗号通貨(K_BTCJPY など)の
    行を後ろに足す。
    """
    listed = pd.read_csv(latest_listed_stocks_csv(), dtype=str, encoding="utf-8-sig")
    listed = listed[~listed["市場・商品区分"].isin(EXCLUDED_MARKETS)].dropna(subset=["コード"])
    if us:
        us_listed = _read_us_listed()
        if us_listed is not None:
            listed = pd.concat([listed, us_listed.dropna(subset=["コード"])], ignore_index=True)
    if fx:
        fx_listed = _read_listed(FX)
        if fx_listed is not None:
            listed = pd.concat([listed, fx_listed.dropna(subset=["コード"])], ignore_index=True)
    if crypto:
        crypto_listed = _read_listed(CRYPTO)
        if crypto_listed is not None:
            listed = pd.concat([listed, crypto_listed.dropna(subset=["コード"])], ignore_index=True)
    if commodities:  # コモディティも数が少ないので先頭に置く(「原油」「金」で探したとき、同じ順位の ETF より先に出す)
        listed = pd.concat([_commodity_rows(), listed], ignore_index=True)
    if rates:  # 金利は数が少ないので先頭に置く(「10年」などで探したとき、同じ順位の ETF より先に出す)
        listed = pd.concat([_rate_rows(), listed], ignore_index=True)
    return listed.set_index("コード")


def load_stock_names() -> dict[str, str]:
    """最新の銘柄一覧(東証・米国・FX・暗号通貨)と金利・コモディティから、コード -> 銘柄名 の辞書を作る。

    銘柄一覧がなければ金利・コモディティだけ。
    """
    names = dict(RATES) | {code: name for code, (name, _, _, _) in COMMODITIES.items()}
    try:
        listed = pd.read_csv(latest_listed_stocks_csv(), dtype=str, encoding="utf-8-sig")
        names.update(zip(listed["コード"], listed["銘柄名"]))
    except FileNotFoundError:
        pass
    for other in (_read_listed(US), _read_listed(FX), _read_listed(CRYPTO)):
        if other is not None:
            names.update(zip(other["コード"], other["銘柄名"]))
    return names


def normalize(text: str) -> str:
    """検索用に文字をそろえる(全角・半角、大文字・小文字、ひらがな・カタカナを区別しない)。"""
    return unicodedata.normalize("NFKC", text).casefold().translate(HIRAGANA_TO_KATAKANA)


@dataclass(frozen=True)
class Stock:
    """検索の対象になる銘柄 1 つ。"""
    code: str
    name: str
    market: str
    code_key: str  # 検索用にそろえたコード
    name_key: str  # 検索用にそろえた銘柄名
    alias_keys: tuple[str, ...] = ()  # 検索用にそろえた別名(FX の "ドル円" など)


def stock_index(listed: pd.DataFrame) -> list[Stock]:
    """銘柄一覧(コードが行の名前。load_listed() の戻り値)から、検索用の一覧を作る。"""
    names = listed["銘柄名"].fillna("")
    markets = listed["市場・商品区分"].fillna("")
    return [
        # 米国の銘柄は、U_ を除いたティッカー(AAPL・^GSPC)で探せるようにする。
        # FX は "usd/jpy" と "usdjpy" のどちらでも当たるよう、2 つの形を並べる
        Stock(code, name, market.split("（")[0], _code_key(code), normalize(name),
              tuple(normalize(a) for a in fx_aliases(code)) if is_fx(code) else ())
        for code, name, market in zip(listed.index, names, markets)
    ]


def _code_key(code: str) -> str:
    """検索用にそろえたコード。"""
    key = normalize(display_code(code))
    if is_fx(code) or is_crypto(code):  # "usd/jpy usdjpy"、暗号通貨は Yahoo の形 "btc-jpy" も
        return " ".join([key, key.replace("/", "")] + ([normalize(yahoo_ticker(code))] if is_crypto(code) else []))
    if is_commodity(code):  # "gc gc=f"
        return f"{key} {normalize(yahoo_ticker(code))}"
    if code.startswith("U_"):  # 米国は銘柄キー "u_brk-b" と、ピリオドの形 "brk.b" でも当たるように
        return " ".join([key, normalize(code)] + ([key.replace("-", ".")] if "-" in key else []))
    return key


def search_stocks(index: list[Stock], query: str, limit: int = MAX_CANDIDATES) -> list[Stock]:
    """銘柄コードまたは銘柄名に query を含む銘柄を返す。

    query を空白で区切り、すべての語をコードか銘柄名に含む銘柄を選ぶ。
    コードが先頭から一致する銘柄、銘柄名(か別名)が先頭から一致する銘柄、それ以外の順に並べる。
    別名(FX の "ドル円" など)も銘柄名と同じに探す。
    """
    words = normalize(query).split()
    if not words:
        return []
    first = words[0]

    def rank(stock: Stock) -> int:
        if stock.code_key.startswith(first):
            return 0
        if stock.name_key.startswith(first) or any(a.startswith(first) for a in stock.alias_keys):
            return 1
        return 2

    def has(stock: Stock, word: str) -> bool:
        return word in stock.code_key or word in stock.name_key or any(word in a for a in stock.alias_keys)

    found = [s for s in index if all(has(s, w) for w in words)]
    return sorted(found, key=rank)[:limit]  # 同じ順位の中は、銘柄一覧の順(コード順)のまま

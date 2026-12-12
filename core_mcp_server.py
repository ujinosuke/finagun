"""ToreCan の株価データを AI(Claude Code / Claude Desktop など)から読めるようにする MCP サーバー(基礎版)。

stock_database の銘柄別 CSV(日足)と、listed_stocks の銘柄一覧、fundamentals_database の決算(会社指標の材料)を
読むだけで、書き込みや新しいデータの取得はしない。
トランスポートは stdio。画面(tkinter)は使わないので、画面のないところでも動く。

起動:
    python core_mcp_server.py

提供するツール:
    get_stock_price   銘柄の最新の終値・前日比・出来高
    get_price_history 直近 N 営業日の日足(古い順)
    search_stock      銘柄名・コードの一部で銘柄を探す(東証・米国・金利・FX・コモディティ・暗号通貨)
    get_data_status   データ全体の最終日と収録銘柄数(東証・米国・金利・FX・コモディティ・暗号通貨)
    get_fundamentals  会社指標(PER・PBR・ROE など)と、直近の年次決算の要約(東証・米国の株式。保存済みの分だけ)
    スクリーニング(Phase 10。非同期ジョブ。判定は画面と同じ core_screening、ジョブは core_jobs):
    list_screening_presets     条件セット(保存・組み込み・ストラテジー)の一覧
    list_screening_conditions  直接指定できる条件(財務の指標・コンディション・市場)の一覧
    start_screening            スクリーニングを裏で始め、ジョブ ID をすぐに返す(同時に 1 つだけ)
    get_job_status             ジョブの状態・全銘柄数・終わった数・%・経過時間
    get_job_result             完了したジョブの結果(該当銘柄。件数の上限つき)
    ジョブはメモリにだけ置く(サーバーが終われば消える。core_jobs.MAX_KEPT 件を超えたら古いものから消す)。
    判定は複数のプロセスで行う(子のプロセスの標準出力は MCP のやり取りとは別)。

東証の銘柄は "7716"、米国株・米国指数は "U_AAPL"・"U_GSPC" の形(core_markets.py の銘柄キー)。
米国は "AAPL"・"^GSPC"・"BRK.B" の形でも受け付ける(同じ形の東証のコードに株価データがあれば東証を優先)。
金利(国債の利回り)は "R_US10Y"・"R_JP10Y" の形。"US10Y"・"JP10Y" の形でも受け付ける。
値は % 単位の利回りで、前日比は変化幅(bp = 0.01%)で返す(変化率は意味がないので返さない)。出来高はない。
FX(通貨ペア)は "F_USDJPY" の形。"USDJPY"・"USD/JPY"・"USDJPY=X" の形でも受け付ける。戻り値の形は株価と同じ
(currency は決済通貨。USD/JPY なら JPY)。出来高はない(null)。
コモディティ(商品先物)は "C_GC" の形。"GC=F" の形と、C_ のない "GC" の形(株価データがあり、同じ名前の東証・米国の
銘柄がなければ)も受け付ける("CL" は米国の Colgate-Palmolive。WTI原油は "C_CL"・"CL=F")。currency は "USD"、
unit に値の単位(穀物などは "セント/ブッシェル" のようにセント建て)。
暗号通貨は "K_BTCJPY" の形。"BTC/JPY"・"BTC-JPY"・"BTCJPY" の形でも受け付ける。currency は決済通貨。出来高は null
(Yahoo の出来高は売買代金で、株の出来高と単位が違うため)。日付は UTC の日付で、週末の足もある。

注意: stdio では標準出力が MCP のやり取り専用になる。ログや確認用の出力は必ず標準エラーに出す
(print を書かない。読み込む部品が print しても混ざらないよう、ツールの中では標準出力を標準エラーへ回す)。
"""

import contextlib
import functools
import json
import logging
import re
import sys
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

import pandas as pd
from mcp.server.mcpserver import MCPServer

from core_condition import CONDITION_TYPES
from core_fundamentals import (
    NOT_SUPPORTED, SOURCES, ev_applicable_code, is_target, load_fundamentals, metrics as fundamental_metrics, supported,
)
from core_gather import STOCK_DATABASE_DIR, csv_path_for, data_status, latest_listed_stocks_csv, load_saved
from core_markets import (
    COMMODITIES, COMMODITY, CRYPTO, FX, JP, RATE_JP, RATE_PREFIX, RATE_US, RATES, US, commodity_unit, crypto_name,
    crypto_pair, display_code, fx_name, fx_pair, has_volume, is_commodity, is_crypto, is_fx, is_index, is_rate, market_of,
    parse_code,
)
from core_jobs import JOBS
from core_screening import (
    KIND_BUILTIN, KIND_STRATEGY, KIND_USER, MARKET_ALIASES, MARKETS, Judgement, hits as screening_hits, market_codes,
    presets as screening_presets, scan, summarize,
)
from core_settings import __version__
from core_stocks import load_listed, load_stock_names, search_stocks, stock_index
from core_strategies import (
    DEFAULT_FRESHNESS, FUNDAMENTAL_METRICS, MAX_FRESHNESS, ConditionRow, ConditionSet, FundamentalRow,
)

HISTORY_DEFAULT = 30   # get_price_history の既定の営業日数
HISTORY_MAX = 120      # get_price_history の上限の営業日数
SEARCH_MAX = 20        # search_stock で返す銘柄の最大の数
CODE_PATTERN = re.compile(r"[0-9A-Z]{4,5}")  # 銘柄コード(7716、130A など)
US_CODE_PATTERN = re.compile(r"U_[A-Z][A-Z0-9\-]{0,9}")  # 米国の銘柄キー(U_AAPL、U_BRK-B、U_GSPC など)
FX_CODE_PATTERN = re.compile(r"F_[A-Z]{6}")  # FX の通貨ペアのキー(F_USDJPY など)
CRYPTO_CODE_PATTERN = re.compile(r"K_[A-Z0-9]{2,6}(USD|JPY)")  # 暗号通貨のキー(K_BTCJPY・K_DOGEUSD など)

logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("torecan.mcp")

server = MCPServer(
    name="ToreCan",
    version=__version__,
    instructions=(
        "ToreCan に保存してある日足データ(終値などは株式分割を調整済み)を読み取るサーバーです。"
        "対象は東証の銘柄(コード例 7716)と、米国株(S&P 500・Nasdaq-100 の構成銘柄と、追加の ETF・ADR"
        "(U_TSM・U_SOXL・U_TLT など)。コード例 U_AAPL)・主な指数(U_GSPC = ^GSPC、U_IXIC、U_DJI、U_SOX、U_VIX、"
        "U_RUT、香港の U_HSI、日経平均 U_N225、日経平均 ドル建て U_N225USD)です。米国は AAPL・^GSPC の形でも指定できます。"
        "日米の国債の利回り(金利)も読めます(米国 R_US3M・R_US5Y・R_US10Y・R_US30Y、日本 R_JP2Y・R_JP5Y・R_JP10Y・"
        "R_JP20Y・R_JP30Y。US10Y の形でも可)。金利の値は % 単位の利回り(unit が \"%\")で、前日比は change_bp(bp)です。"
        "日本国債の利回りは財務省の公表が 1 営業日ほど遅れます。"
        "FX(主要通貨などの通貨ペア。F_USDJPY の形。USDJPY・USD/JPY でも可)も読めます。値はレートで、currency は決済通貨"
        "(USD/JPY なら JPY)、出来高は null です。日付はロンドンの日付です。"
        "コモディティ(金・原油・穀物などの先物 19 本。C_GC・C_CL の形。GC=F でも可)と暗号通貨(K_BTCJPY の形。"
        "BTC/JPY でも可)も読めます。コモディティの値の単位は unit を見てください(穀物などはセント建て)。"
        "暗号通貨は UTC の日付で週末の足もあり、出来高は null です。"
        "銘柄が分からないときは search_stock で探してください。価格の通貨は結果の currency(JPY・USD。指数・金利は null)です。"
        "数字にはいつの値かを表す日付が付いています。最新のデータの日付は get_data_status で確かめられます(市場ごと)。"
        "会社指標(PER・PBR・ROE・自己資本比率など)と直近の年次決算の要約は get_fundamentals で読めます"
        "(東証・米国の株式で、ToreCan に決算が保存してある銘柄だけ)。"
        "スクリーニング(条件に合う銘柄を全銘柄から探す。例: PER 15 倍以下で自己資本比率 50% 以上の東証プライム銘柄)は、"
        "start_screening で始めて(ジョブ ID がすぐ返る)、get_job_status で進み具合を確かめ、"
        "完了したら get_job_result で結果を受け取ります。保存済みの条件セットは list_screening_presets で分かります。"
        # ウォッチリストへの取り込み(pico_26121211。サーバーからは書き込まないので、CSV を作ってもらう運用)
        "このサーバーはウォッチリストに書き込みません。スクリーニング結果などをウォッチリストに入れたいときは、CSV ファイルを作り、"
        "利用者が ToreCan のウォッチリストの画面からインポートします。CSV の形: 1 行目は見出し行で、列は「グループ,コード,銘柄名」"
        "(銘柄名は省いてよい。グループとコードだけでも可)。コードは ToreCan のキーの形のまま(各ツールが返す code。"
        "例 7203、U_AAPL、F_USDJPY、R_US10Y、C_GC、K_BTCJPY、^GSPC)。文字コードは UTF-8(BOM 付きが無難。Excel で開いても"
        "文字化けしない)。グループ名は、利用者の指定がなければ内容の分かる名前(例「スクリーニング結果」、条件の要約"
        "「PER15以下_自己資本比率50以上」)にする。「保有一覧」は固定のグループなので使わない。インポートは足すだけ"
        "(グループがなければ作り、あれば銘柄を足す。登録済みの銘柄は重複させず、既存のグループ・銘柄は消さない)。例:\n"
        "グループ,コード,銘柄名\n"
        "スクリーニング結果,7203,トヨタ自動車\n"
        "スクリーニング結果,U_AAPL,Apple Inc.\n"
    ),
)


# ---- 共通の処理 ----

class ToolFailure(Exception):
    """利用者に伝えるエラー(存在しない銘柄コード、データがない など)。"""


def tool_guard(func: Callable) -> Callable:
    """ツールの共通の包み。標準出力を標準エラーへ回し、例外でサーバーを落とさずエラーの内容を返す。"""
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        try:
            with contextlib.redirect_stdout(sys.stderr):
                return func(*args, **kwargs)
        except ToolFailure as e:
            return {"error": str(e)}
        except Exception as e:  # 想定していない失敗も、サーバーは止めずに内容を返す
            log.exception("%s で失敗しました", func.__name__)
            return {"error": f"{func.__name__} の処理中にエラーが起きました: {type(e).__name__}: {e}"}
    return wrapper


def normalize_code(code: str) -> str:
    """入力された銘柄コードをそろえる(全角→半角、小文字→大文字、"7716.T" や "T7716" の形も受け付ける)。

    米国株・米国指数は "U_AAPL"・"U_BRK-B"・"^GSPC" の形で受け付ける(core_markets.py の銘柄キーにする)。
    U_ のない "AAPL"・"BRK.B" は、同じ形の東証のコードに株価データがなく、米国にあれば米国の銘柄とみなす
    (画面の銘柄の入力と同じ。core_gather.resolve_code)。
    金利は "R_US10Y" の形と、R_ のない "US10Y" の形を受け付ける(キーは core_markets.RATES)。
    FX は "F_USDJPY"・"USD/JPY"・"USDJPY=X" の形と、F_ のない "USDJPY" の形(株価データがあれば)を受け付ける。
    コモディティは "C_GC"・"GC=F" の形と、C_ のない "GC" の形(株価データがあり、東証・米国に同じ名前がなければ)。
    暗号通貨は "K_BTCJPY"・"BTC/JPY"・"BTC-JPY" の形と、K_ のない "BTCJPY" の形(株価データがあれば)。
    """
    text = unicodedata.normalize("NFKC", str(code)).strip().upper()
    key = parse_code(text)  # C_GC・GC=F -> C_GC、K_BTCJPY・BTC/JPY・BTC-JPY -> K_BTCJPY
    if is_commodity(key):
        if key not in COMMODITIES:
            raise ToolFailure(f"コモディティのキーが正しくありません: {code!r}"
                              f"(使えるもの: {'、'.join(COMMODITIES)})")
        return key
    if is_crypto(key):
        if not CRYPTO_CODE_PATTERN.fullmatch(key):
            raise ToolFailure(f"暗号通貨の形が正しくありません: {code!r}(例: K_BTCJPY、BTC/JPY、BTCJPY)")
        return key
    fx = parse_code(text if text.startswith("F_") or "/" in text or text.endswith("=X") else f"F_{text}")
    if text.startswith("F_") or "/" in text or text.endswith("=X"):
        if not FX_CODE_PATTERN.fullmatch(fx):
            raise ToolFailure(f"FX の通貨ペアの形が正しくありません: {code!r}(例: F_USDJPY、USDJPY、USD/JPY)")
        return fx
    if FX_CODE_PATTERN.fullmatch(fx) and csv_path_for(fx).exists():
        return fx
    rate = text if text.startswith(RATE_PREFIX) else RATE_PREFIX + text
    if rate in RATES:
        return rate
    if text.startswith(RATE_PREFIX):
        raise ToolFailure(f"金利のキーが正しくありません: {code!r}(使えるもの: {'、'.join(RATES)})")
    if text.startswith(("U_", "^")):
        key = parse_code(text)
        if not US_CODE_PATTERN.fullmatch(key):
            raise ToolFailure(f"米国の銘柄の形が正しくありません: {code!r}(例: U_AAPL、U_BRK-B、^GSPC)")
        return key
    jp = text.removesuffix(".T")
    if len(jp) == 5 and jp.startswith("T") and CODE_PATTERN.fullmatch(jp[1:]):
        jp = jp[1:]
    is_jp_form = bool(CODE_PATTERN.fullmatch(jp))
    if is_jp_form and csv_path_for(jp).exists():
        return jp
    us = parse_code(f"U_{text}")  # AAPL・BRK.B -> U_AAPL・U_BRK-B
    if US_CODE_PATTERN.fullmatch(us) and csv_path_for(us).exists():
        return us
    # C_・K_ のない "GC"・"BTCJPY"(株価データがあれば。東証・米国に同じ名前があればそちらが先。"CL" は Colgate)
    for other in (f"C_{text}", f"K_{text}"):
        if (other in COMMODITIES or CRYPTO_CODE_PATTERN.fullmatch(other)) and csv_path_for(other).exists():
            return other
    if is_jp_form:
        return jp  # 株価データがないことは load_daily で伝える
    raise ToolFailure(f"銘柄コードの形が正しくありません: {code!r}"
                      "(例: 7716、130A、U_AAPL、^GSPC、R_US10Y、USDJPY、C_GC、BTCJPY)")


def currency_of(code: str) -> str | None:
    """価格の通貨("JPY"・"USD")。指数はポイント、金利は % なので None。FX・暗号通貨は決済通貨(USD/JPY なら "JPY")。

    コモディティは "USD"(穀物などはセント建てなので、単位は unit_of で見る)。
    """
    if is_fx(code):
        return fx_pair(code)[1]
    if is_crypto(code):
        return crypto_pair(code)[1]
    return None if is_index(code) or is_rate(code) else market_of(code).currency


def unit_of(code: str) -> str | None:
    """値の単位。金利は "%"(利回り)、コモディティは先物の単位("ドル/トロイオンス"・"セント/ブッシェル" など)。

    株価・指数・FX・暗号通貨は None(通貨は currency)。
    """
    return "%" if is_rate(code) else commodity_unit(code)


def volume(code: str, value) -> int | None:
    """出来高。金利・FX・暗号通貨は出さないので None(core_markets.has_volume)。"""
    return int(value) if has_volume(code) else None


@functools.lru_cache(maxsize=1)
def _names(listed_csv: Path) -> dict[str, str]:
    """コード -> 銘柄名(銘柄一覧の CSV ごとに 1 回だけ読む)。"""
    return load_stock_names()


@functools.lru_cache(maxsize=1)
def _us_names(listed_csv: Path) -> dict[str, str]:
    """米国の銘柄キー -> 銘柄名(米国の銘柄一覧の CSV ごとに 1 回だけ読む)。"""
    listed = pd.read_csv(listed_csv, dtype=str, encoding="utf-8-sig")
    return dict(zip(listed["コード"], listed["銘柄名"]))


def stock_name(code: str) -> str | None:
    """銘柄名。銘柄一覧がない、または載っていなければ None。"""
    if is_rate(code):
        return RATES.get(code)
    if is_fx(code):
        return fx_name(code)
    if is_commodity(code):
        return COMMODITIES[code][0] if code in COMMODITIES else None
    if is_crypto(code):
        return crypto_name(code)
    try:
        if market_of(code) is US:
            return _us_names(latest_listed_stocks_csv(US)).get(code)
        return _names(latest_listed_stocks_csv()).get(code)
    except FileNotFoundError:
        return None


def load_daily(code: str):
    """銘柄の日足を読む。CSV がない・空なら ToolFailure。"""
    daily = load_saved(csv_path_for(code))
    if daily is None or daily.empty:
        name = stock_name(code)
        if name:
            raise ToolFailure(f"{code}({name})の株価データがありません(データの取得がまだか、失敗しています)")
        raise ToolFailure(f"銘柄コード {code} の株価データがありません(存在しない銘柄コードかもしれません)")
    return daily


def price(value: float) -> float:
    """株価を JSON 用の数値にする(CSV の値のまま。分割調整で小数になることがある)。

    FX(EUR/USD 1.081315 など)は小数 6 桁、暗号通貨(DOGE/USD 0.044501 など)は 8 桁まで保存しているので、
    8 桁で丸める(株価は保存が 4 桁、FX は 6 桁までなので値は変わらない)。
    """
    return round(float(value), 8)


# ---- ツール ----

@server.tool()
@tool_guard
def get_stock_price(code: str) -> dict:
    """銘柄の最新営業日の終値・前日比(値と%)・出来高を返す。価格の通貨は currency(指数・金利は null)。

    金利(国債の利回り)では close が利回り(%)、unit が "%"。前日比は change(%ポイント)と change_bp(bp)で、
    change_percent と volume は null。

    Args:
        code: 銘柄コード(例: "7716"、"130A"。米国は "U_AAPL"・"AAPL"、指数は "^GSPC"、金利は "R_US10Y"・"US10Y"、
            FX は "F_USDJPY"・"USDJPY"・"USD/JPY"、コモディティは "C_GC"・"GC=F"、暗号通貨は "K_BTCJPY"・"BTC/JPY")
    """
    code = normalize_code(code)
    daily = load_daily(code)
    last = daily.iloc[-1]
    result = {
        "code": code,
        "name": stock_name(code),
        "currency": currency_of(code),
        "unit": unit_of(code),
        "date": f"{daily.index[-1]:%Y-%m-%d}",
        "close": price(last["Close"]),
        "volume": volume(code, last["Volume"]),
        "change": None,
        "change_percent": None,
        "previous_date": None,
        "previous_close": None,
    }
    if len(daily) >= 2:
        prev = daily.iloc[-2]["Close"]
        result.update(
            previous_date=f"{daily.index[-2]:%Y-%m-%d}",
            previous_close=price(prev),
            change=price(last["Close"] - prev),
            change_percent=round(float((last["Close"] - prev) / prev * 100), 2) if prev and not is_rate(code) else None,
        )
        if is_rate(code):
            result["change_bp"] = round(float(last["Close"] - prev) * 100, 1)
    return result


@server.tool(description=(
    "直近 days 営業日の日足(日付・始値・高値・安値・終値・出来高)を、古い順(最後が最新営業日)に返す。"
    f"code は銘柄コード(例: \"7716\"。米国は \"U_AAPL\"・\"AAPL\"、指数は \"^GSPC\"、金利は \"R_US10Y\"、"
    "FX は \"F_USDJPY\"・\"USDJPY\"、コモディティは \"C_GC\"、暗号通貨は \"K_BTCJPY\")。"
    f"days は営業日数(既定 {HISTORY_DEFAULT}、上限 {HISTORY_MAX})。価格の通貨は currency(指数・金利は null)。"
    "金利は利回り(%。unit が \"%\")で、出来高は null。日本国債は 1 日 1 値(財務省)なので始値・高値・安値・終値は同じ値。"
    "FX・暗号通貨の出来高も null。コモディティは unit に値の単位。"
))
@tool_guard
def get_price_history(code: str, days: int = HISTORY_DEFAULT) -> dict:
    """直近 days 営業日の日足を、古い順に返す(説明は server.tool の description)。"""
    code = normalize_code(code)
    try:
        days = int(days)
    except (TypeError, ValueError):
        raise ToolFailure(f"days は整数で指定してください: {days!r}") from None
    if not 1 <= days <= HISTORY_MAX:
        raise ToolFailure(f"days は 1 〜 {HISTORY_MAX} で指定してください: {days}")
    daily = load_daily(code).tail(days)
    rows = [
        {
            "date": f"{day:%Y-%m-%d}",
            "open": price(row["Open"]),
            "high": price(row["High"]),
            "low": price(row["Low"]),
            "close": price(row["Close"]),
            "volume": volume(code, row["Volume"]),
        }
        for day, row in daily.iterrows()
    ]
    return {
        "code": code,
        "name": stock_name(code),
        "currency": currency_of(code),
        "unit": unit_of(code),
        "order": "古い順(最後が最新営業日)",
        "count": len(rows),
        "from": rows[0]["date"],
        "to": rows[-1]["date"],
        "prices": rows,
    }


@functools.lru_cache(maxsize=1)
def _index(listed_csv: Path, us_listed_csv: Path | None, fx_listed_csv: Path | None, crypto_listed_csv: Path | None):
    """検索用の銘柄一覧(東証・米国・金利・FX。銘柄一覧の CSV ごとに 1 回だけ作る)。"""
    return stock_index(load_listed(us=True, rates=True, fx=True, commodities=True, crypto=True))


def _listed_csv(market) -> Path | None:
    try:
        return latest_listed_stocks_csv(market)
    except FileNotFoundError:
        return None


@server.tool(description=(
    f"銘柄名またはコードの一部(query)で銘柄を探し、コードと銘柄名を返す(最大 {SEARCH_MAX} 件)。"
    "東証の銘柄と、米国株(S&P 500・Nasdaq-100)・米国の主な指数・日米の国債の利回り(金利)・FX の通貨ペアを探す。"
    "米国は英語の社名かティッカーで探す。金利は \"国債\"・\"10年\"・\"US10Y\" などで探せる。"
    "FX は \"USDJPY\"・\"USD/JPY\"・\"ドル円\"・\"ユーロドル\" などで探せる。"
    "コモディティは \"金\"・\"原油\"・\"GC\" など、暗号通貨は \"ビットコイン\"・\"BTC/JPY\" などで探せる。"
    "全角・半角、大文字・小文字、ひらがな・カタカナは区別しない。空白で区切ると、すべての語を含む銘柄を探す。"
    "返す code を他のツールにそのまま渡す(米国は U_AAPL、金利は R_US10Y、FX は F_USDJPY、コモディティは C_GC、"
    "暗号通貨は K_BTCJPY の形)。"
    "ticker は一般的な表記(AAPL・^GSPC・US10Y・USD/JPY)。"
    "例: \"ナカニシ\"、\"7716\"、\"apple\"、\"AAPL\"。"
))
@tool_guard
def search_stock(query: str) -> dict:
    """銘柄名またはコードの一部で銘柄を探す(説明は server.tool の description)。"""
    if not str(query).strip():
        raise ToolFailure("検索する文字を指定してください")
    try:
        listed_csv = latest_listed_stocks_csv()
    except FileNotFoundError as e:
        raise ToolFailure(str(e)) from None
    us_listed_csv, fx_listed_csv, crypto_listed_csv = _listed_csv(US), _listed_csv(FX), _listed_csv(CRYPTO)
    found = search_stocks(_index(listed_csv, us_listed_csv, fx_listed_csv, crypto_listed_csv), str(query),
                          limit=SEARCH_MAX)
    return {
        "query": query,
        # 使った銘柄一覧(例 "T2611" = 東証の 2026 年 11 月末版、"U2612" = 米国の 2026 年 12 月に作った版、"F2612" = FX)
        "listed": [p.stem for p in (listed_csv, us_listed_csv, fx_listed_csv, crypto_listed_csv) if p is not None],
        "count": len(found),
        "stocks": [{"code": s.code, "ticker": display_code(s.code), "name": s.name, "market": s.market,
                    "currency": currency_of(s.code)} for s in found],
    }


# 会社指標の単位(倍・%。時価総額・EV は決算の通貨の金額)
FUNDAMENTAL_UNITS = {
    "per": "倍", "per_avg3": "倍", "forward_per": "倍", "pbr": "倍", "psr": "倍", "ev_sales": "倍", "ev_ebitda": "倍",
    "roe": "%", "equity_ratio": "%", "operating_margin": "%", "dividend_yield": "%", "revenue_growth": "%",
}
ANNUAL_SUMMARY = ("revenue", "operating_income", "net_income", "equity", "total_assets")  # 決算の要約に出す項目


def _number(value, digits: int = 2):
    """JSON 用の数値(None・NaN は None)。"""
    if value is None or value != value:
        return None
    return round(float(value), digits)


@server.tool(description=(
    "銘柄の会社指標(PER・平均EPS PER(3年)・予想PER・PBR・PSR・EV/売上・EV/EBITDA・ROE・自己資本比率・営業利益率・"
    "配当利回り・売上高成長率・時価総額・EV)と、直近の年次決算の要約(売上高・営業利益・純利益・自己資本・総資産、"
    "決算期末)を返す。対象は東証と米国の株式(指数・ETF・金利・FX などは対象外)。"
    "ToreCan に保存してある決算だけを読み、新しく取得はしない(保存がない銘柄はエラー)。"
    "code は銘柄コード(例: \"7203\"。米国は \"U_AAPL\"・\"AAPL\")。"
    "source は計算方法: \"local\"(既定。保存した年次決算と日足の最新の終値から計算。price・price_date が使った株価)、"
    "\"yahoo\"(決算を取得したときの Yahoo Finance の値。直近 12 か月の利益などによる。平均EPS PER・自己資本比率・"
    "売上高成長率は local と同じ)。単位は metric_units(倍・%)。金額(時価総額・EV・決算)は currency の通貨。"
    "銀行・保険・証券・REIT などは EV 系が null(ev_applicable が false)。値が出せない指標(赤字の PER など)も null。"
    "fetched_at は決算を取得した日時、period_end は使った決算期末。"
))
@tool_guard
def get_fundamentals(code: str, source: str = "local") -> dict:
    """会社指標と直近の年次決算の要約を返す(説明は server.tool の description)。"""
    code = normalize_code(code)
    if source not in SOURCES:
        raise ToolFailure(f"source は {' か '.join(repr(s) for s in SOURCES)} で指定してください: {source!r}")
    if not supported(code):
        raise ToolFailure(f"{code}: {NOT_SUPPORTED}")
    f = load_fundamentals(code)
    if f is None or not f.annual:
        name = stock_name(code)
        if name and not is_target(code):
            raise ToolFailure(f"{code}({name})は会社指標の対象外です(決算書のない ETF・REIT・出資証券などと、"
                              "PRO Market の銘柄)")
        raise ToolFailure(f"{code}{f'({name})' if name else ''}の決算が ToreCan に保存されていません"
                          "(取得はホーム画面の「データの更新」か python core_fundamentals.py で行います)")
    daily = load_saved(csv_path_for(code))
    daily = None if daily is None else daily.dropna(subset=["Close"])
    close, close_date = (None, "") if daily is None or daily.empty else (
        float(daily["Close"].iloc[-1]), f"{daily.index[-1]:%Y-%m-%d}")
    result = fundamental_metrics(f, close, source, close_date)
    values = dict(result.values)
    applicable = ev_applicable_code(code)
    if not applicable:
        values["ev_sales"] = values["ev_ebitda"] = None
    latest = f.latest
    return {
        "code": code,
        "name": stock_name(code),
        "currency": f.currency,
        "price": None if close is None else price(close),
        "price_date": close_date or None,
        "source": result.source,
        "as_of": result.as_of or None,  # local は株価の日付、yahoo は Yahoo の値を取得した日時
        "metrics": {key: _number(values.get(key)) for key in FUNDAMENTAL_UNITS},
        "metric_units": FUNDAMENTAL_UNITS,
        "market_cap": _number(values.get("market_cap"), 0),
        "ev": _number(values.get("ev"), 0) if applicable else None,
        "ev_applicable": applicable,
        "latest_annual": {
            "period_end": latest.end,
            **{key: _number(latest.item(key), 0) for key in ANNUAL_SUMMARY},
        },
        "annual_periods": [p.end for p in f.annual],
        "fetched_at": f.fetched_at,
        "fetch_error": f.error or None,  # 最後の取得で失敗していれば、その理由(値は前回の分)
    }


@server.tool()
@tool_guard
def get_data_status() -> dict:
    """株価データの最終日と収録銘柄数を、市場ごと(東証・米国・金利・FX)に返す(数字の鮮度を判断するため)。数秒かかる。

    上の段の値は東証(前からの形)。米国株・米国指数は "us" の中(米国のデータも一覧もなければ null)。
    金利は "rates" の "us"(米国債)・"jp"(日本国債)の中(データがなければ null。stocks は本数、listed は null)。
    FX は "fx" の中(データも一覧もなければ null。stocks はペア数、日付はロンドンの日付)。
    コモディティは "commodities"、暗号通貨は "crypto" の中(データがなければ null。暗号通貨の日付は UTC)。
    最終日は市場ごとに違う(米国は東部時間の日付。日本国債は財務省の公表が 1 営業日ほど遅れる分を見込む)。
    """
    status = data_status(market=JP)
    us = data_status(market=US)
    rates = {key: data_status(market=market) for key, market in (("us", RATE_US), ("jp", RATE_JP))}
    fx = data_status(market=FX)
    commodities, crypto = data_status(market=COMMODITY), data_status(market=CRYPTO)
    if all(m.files == 0 for m in (status, us, fx, commodities, crypto, *rates.values())):
        raise ToolFailure(f"株価データがありません: {STOCK_DATABASE_DIR}")
    return {
        **_status_dict(status),
        "us": _status_dict(us) if us.files or us.listed_name else None,
        "rates": {key: _status_dict(r) if r.files else None for key, r in rates.items()},
        "fx": _status_dict(fx) if fx.files or fx.listed_name else None,
        "commodities": _status_dict(commodities) if commodities.files else None,
        "crypto": _status_dict(crypto) if crypto.files or crypto.listed_name else None,
        "server_version": __version__,
    }


def _status_dict(status) -> dict:
    """1 つの市場のデータの状態。"""
    return {
        "latest_date": status.latest,           # 一番多くの銘柄がそろっている最終日
        "stocks": status.files,                 # 収録銘柄数
        "stocks_behind": status.behind,         # 最終日が latest_date より古い銘柄数(売買停止・上場廃止など)
        "expected_date": status.expected,       # 本来そろっているはずの最終日
        "up_to_date": status.up_to_date,
        "listed": status.listed_name,           # 最新の銘柄一覧(例 東証 "T2611"、米国 "U2612")
        "listed_without_data": status.listed_missing,
    }


# ---- スクリーニング(非同期ジョブ。Phase 10) ----
# 判定は core_screening(画面の fina_screening.py と同じ)、ジョブは core_jobs。条件セットの保存・変更はしない。

SCREENING_KIND = "screening"     # ジョブの種類
DEFAULT_MARKET = "東証すべて"     # start_screening の既定の市場
RESULT_DEFAULT = 50              # get_job_result で返す銘柄数の既定
RESULT_MAX = 300                 # get_job_result で 1 回に返す銘柄数の上限
# 市場の別名(英語・短い書き方 -> core_screening.MARKETS の名前)
MARKET_NAMES = {
    "prime": "プライム", "standard": "スタンダード", "growth": "グロース",
    "東証": "東証すべて", "tse": "東証すべて", "jp": "東証すべて", "japan": "東証すべて", "日本": "東証すべて",
    "us": "米国すべて", "米国": "米国すべて", "usa": "米国すべて",
    "s&p500": "米国 S&P 500", "sp500": "米国 S&P 500", "s&p 500": "米国 S&P 500", "米国s&p500": "米国 S&P 500",
    "nasdaq-100": "米国 Nasdaq-100", "nasdaq100": "米国 Nasdaq-100", "米国nasdaq-100": "米国 Nasdaq-100",
    "fx": "FX", "commodity": "コモディティ", "commodities": "コモディティ", "crypto": "暗号通貨",
    **MARKET_ALIASES,
}
BOUND_NAMES = {"min": "min", "以上": "min", ">=": "min", "≧": "min", "gte": "min", "下限": "min",
               "max": "max", "以下": "max", "<=": "max", "≦": "max", "lte": "max", "上限": "max"}


def _plain(text) -> str:
    """比べるための文字(全角→半角・小文字・前後の空白なし)。"""
    return unicodedata.normalize("NFKC", str(text)).strip().lower()


def _market_choice(market) -> str:
    """市場の指定を core_screening.MARKETS の名前にする。"""
    text = _plain(market or DEFAULT_MARKET)
    for name in MARKETS:
        if _plain(name) == text:
            return name
    for alias, name in MARKET_NAMES.items():
        if _plain(alias) == text or _plain(alias).replace(" ", "") == text.replace(" ", ""):
            return name
    raise ToolFailure(f"市場の指定が正しくありません: {market!r}(使えるもの: {'、'.join(MARKETS)}。"
                      "prime・us・sp500 などの英語の書き方も可)")


def _rows_arg(value, what: str) -> list:
    """条件の並びの引数(リスト。JSON の文字列で来ても受け付ける)。"""
    if value is None or value == "":
        return []
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            raise ToolFailure(f"{what} は条件のリスト(JSON の配列)で指定してください: {value!r}") from None
    if isinstance(value, dict):
        value = [value]
    if not isinstance(value, list):
        raise ToolFailure(f"{what} は条件のリストで指定してください: {value!r}")
    return value


def _fundamental_row(item) -> FundamentalRow:
    """財務条件 1 つ({"metric": "per", "bound": "max", "value": 15})。指標は表示名("PER")、向きは "以下" でも可。"""
    if not isinstance(item, dict):
        raise ToolFailure(f"財務条件は {{\"metric\": \"per\", \"bound\": \"max\", \"value\": 15}} の形で指定してください: {item!r}")
    metric = _plain(item.get("metric", ""))
    key = next((k for k, spec in FUNDAMENTAL_METRICS.items() if metric in (k, _plain(spec[0]))), None)
    if key is None:
        choices = "、".join(f"{k}({spec[0]})" for k, spec in FUNDAMENTAL_METRICS.items())
        raise ToolFailure(f"財務条件の指標がありません: {item.get('metric')!r}(使えるもの: {choices})")
    bound = BOUND_NAMES.get(_plain(item.get("bound", FUNDAMENTAL_METRICS[key][2])))
    if bound is None:
        raise ToolFailure(f"財務条件の向き(bound)は \"min\"(以上)か \"max\"(以下)で指定してください: {item.get('bound')!r}")
    value = item.get("value")
    if isinstance(value, str):
        try:
            value = float(_plain(value).rstrip("%倍 "))
        except ValueError:
            pass
    try:
        return FundamentalRow(key, bound, value)
    except ValueError as e:
        raise ToolFailure(str(e)) from None


def _condition_row(item, exclude_allowed: bool) -> ConditionRow:
    """シグナル・フィルター 1 つ({"condition": "SMAクロス", "state": "up", "params": {"fast": 5, "slow": 25}})。

    状態は表示名("ゴールデン")でも可。除外("exclude": true)はフィルターだけ。
    """
    if not isinstance(item, dict):
        raise ToolFailure(f"条件は {{\"condition\": \"SMAクロス\", \"state\": \"up\", \"params\": {{...}}}} の形で"
                          f"指定してください: {item!r}")
    condition = str(item.get("condition", "")).strip()
    kind = next((k for k in CONDITION_TYPES if _plain(k) == _plain(condition)), None)
    if kind is None:
        raise ToolFailure(f"コンディションの種類がありません: {condition!r}(使えるもの: {'、'.join(CONDITION_TYPES)}。"
                          "詳しくは list_screening_conditions)")
    params = item.get("params") or {}
    if not isinstance(params, dict):
        raise ToolFailure(f"params は {{\"名前\": 値}} の形で指定してください: {params!r}")
    try:
        built = CONDITION_TYPES[kind](**params)
    except (TypeError, ValueError) as e:
        raise ToolFailure(f"{kind} のパラメータが正しくありません: {e}") from None
    state = _plain(item.get("state", ""))
    state = next((k for k, style in built.states.items() if state in (_plain(k), _plain(style.label))), state)
    exclude = bool(item.get("exclude", False))
    if exclude and not exclude_allowed:
        raise ToolFailure("除外(exclude)はフィルターだけで使えます")
    try:
        return ConditionRow(kind, state, params, exclude)
    except ValueError as e:
        states = "、".join(f"{k}({s.label})" for k, s in built.states.items())
        raise ToolFailure(f"{e}(使える状態: {states})") from None


def _find_preset(name: str):
    """プリセットの名前から、プリセットを探す(保存 → 組み込み → ストラテジーの順。"保存: 名前" の形も可)。"""
    found, problems = screening_presets()
    text = _plain(name)
    kind = None
    for prefix in (KIND_USER, KIND_BUILTIN, KIND_STRATEGY):
        for sep in (":", ":"):
            if text.startswith(_plain(prefix + sep)):
                kind, text = prefix, text.removeprefix(_plain(prefix + sep)).strip()
    for preset in found:
        if _plain(preset.name) == text and (kind is None or preset.kind == kind):
            return preset
    names = "、".join(f"「{p.name}」({p.kind})" for p in found) or "なし"
    extra = f"(読めなかったもの: {' / '.join(problems)})" if problems else ""
    raise ToolFailure(f"条件セット「{name}」がありません。使えるもの: {names}{extra}")


def _row_dict(row: ConditionRow, with_exclude: bool) -> dict:
    data = {"condition": row.condition, "state": row.state, "state_label": row.state_label, "params": dict(row.params),
            "label": row.label}
    if with_exclude:
        data["exclude"] = row.exclude
    return data


def _condition_set_dict(condition_set: ConditionSet) -> dict:
    """条件セットの中身(JSON 用。start_screening の直接指定と同じ形)。"""
    return {
        "summary": condition_set.describe(),
        "signals": [_row_dict(r, False) for r in condition_set.signals],
        "filters": [_row_dict(r, True) for r in condition_set.filters],
        "fundamentals": [{**r.to_json(), "label": r.label} for r in condition_set.fundamentals],
        "freshness_days": condition_set.freshness_days,
    }


@server.tool(description=(
    "スクリーニングの条件セット(プリセット)の一覧を返す。kind が \"保存\" は利用者が画面で名前を付けて保存したもの"
    "(screening_presets.json)、\"組み込み\" は ToreCan に最初からあるもの、\"ストラテジー\" はストラテジーの買い条件。"
    "それぞれ名前(name)・条件の要約(summary)・シグナル・フィルター・財務条件・シグナルの新鮮さ(freshness_days)を返す。"
    "start_screening の preset に name を渡すと、その条件セットでスクリーニングできる。読み取りだけで、保存・変更はしない。"
))
@tool_guard
def list_screening_presets() -> dict:
    """スクリーニングの条件セットの一覧(説明は server.tool の description)。"""
    found, problems = screening_presets()
    saved = sum(p.kind == KIND_USER for p in found)
    return {
        "count": len(found),
        "saved_count": saved,
        "message": None if saved else "保存済みの条件セット(screening_presets.json)はありません。組み込みとストラテジーは使えます。",
        "presets": [{"name": p.name, "kind": p.kind, **_condition_set_dict(p.condition_set),
                     "description": p.description or None} for p in found],
        "problems": problems or None,  # 読めなかった保存の条件セット
    }


@server.tool(description=(
    "start_screening で直接指定できる条件の一覧を返す: 財務条件の指標(fundamental_metrics。key・名前・単位・既定の向き)、"
    "シグナル・フィルターに使うコンディション(conditions。condition・状態(states)・パラメータの名前と既定値と範囲)、"
    "市場(markets)。"
))
@tool_guard
def list_screening_conditions() -> dict:
    """start_screening で指定できる条件の一覧(説明は server.tool の description)。"""
    conditions = []
    for key, cls in CONDITION_TYPES.items():
        built = cls()
        conditions.append({
            "condition": key,
            "states": {k: s.label for k, s in built.states.items()},
            "params": [{"name": p.name, "label": p.label, "default": p.default, "min": p.low, "max": p.high}
                       for p in cls.params],
            "example_name": built.name,
        })
    return {
        "fundamental_metrics": [{"metric": k, "name": spec[0], "unit": spec[1], "default_bound": spec[2]}
                                for k, spec in FUNDAMENTAL_METRICS.items()],
        "bounds": {"min": "以上(下限)", "max": "以下(上限)"},
        "conditions": conditions,
        "markets": list(MARKETS),
        "default_market": DEFAULT_MARKET,
        "freshness_days": {"default": DEFAULT_FRESHNESS, "max": MAX_FRESHNESS},
    }


@dataclass
class ScreeningOutcome:
    """スクリーニングのジョブの結果(get_job_result で、件数を区切って返す)。"""
    condition_set: ConditionSet
    market: str
    total: int
    results: list[Judgement]
    listed: pd.DataFrame


@server.tool(description=(
    "スクリーニングを裏で始め、ジョブ ID(job_id)をすぐに返す(東証すべてで 10 秒前後かかる)。"
    "流れ: start_screening → get_job_status(job_id) で進み具合(全銘柄数 total・終わった数 done・percent・経過時間)を"
    "数秒おきに確かめ、state が \"done\" になったら get_job_result(job_id) で該当銘柄を受け取る。"
    "条件の指定は次のどちらか: "
    "(1) preset に条件セットの名前(list_screening_presets の name。例 \"SMAゴールデンクロス\")。 "
    "(2) 条件の直接指定。fundamentals(財務条件。すべてを満たす): "
    "[{\"metric\": \"per\", \"bound\": \"max\", \"value\": 15}, {\"metric\": \"equity_ratio\", \"bound\": \"min\", \"value\": 50}]"
    "(PER 15 倍以下 かつ 自己資本比率 50% 以上)。metric は per・per_avg3・pbr・psr・ev_ebitda・roe・equity_ratio・"
    "operating_margin・dividend_yield・revenue_growth(表示名の \"PER\"・\"自己資本比率\" も可)、bound は \"max\"(以下)か"
    "\"min\"(以上)、value は倍か %(% の指標は 50 = 50%)。"
    "signals(どれか 1 つが直近 freshness_days 本以内に点灯): [{\"condition\": \"SMAクロス\", \"state\": \"up\", "
    "\"params\": {\"fast\": 5, \"slow\": 25}}]。filters(最新の足ですべて成り立つ。\"exclude\": true で除外): "
    "[{\"condition\": \"終値とSMA\", \"state\": \"up\", \"params\": {\"period\": 200}}]。"
    "使えるコンディション・状態・パラメータは list_screening_conditions で分かる。"
    "freshness_days はシグナルの新鮮さ(既定はプリセットの値か 5)。"
    f"market は市場: {'・'.join(MARKETS)}(既定 \"{DEFAULT_MARKET}\"。\"prime\"・\"us\"・\"sp500\" の書き方も可)。"
    "株価・決算は ToreCan に保存してある分だけで判定し、新しく取得はしない(財務条件は保存した決算と最新の終値でその場計算)。"
    "スクリーニングは同時に 1 つだけ(実行中なら、そのジョブ ID を添えてエラー)。"
))
@tool_guard
def start_screening(preset: str | None = None, fundamentals: list[dict] | str | None = None,
                    signals: list[dict] | str | None = None, filters: list[dict] | str | None = None,
                    freshness_days: int | None = None, market: str = DEFAULT_MARKET) -> dict:
    """スクリーニングのジョブを始める(説明は server.tool の description)。"""
    direct = [_rows_arg(fundamentals, "fundamentals"), _rows_arg(signals, "signals"), _rows_arg(filters, "filters")]
    if preset and any(direct):
        raise ToolFailure("preset と条件の直接指定(fundamentals・signals・filters)は、どちらか一方だけにしてください")
    if preset:
        found = _find_preset(preset)
        condition_set, preset_kind = found.condition_set, found.kind
    else:
        if not any(direct):
            raise ToolFailure("条件がありません。preset(条件セットの名前)か、fundamentals・signals・filters の"
                              "どれかを指定してください")
        condition_set = ConditionSet(
            "",
            tuple(_condition_row(item, False) for item in direct[1]),
            tuple(_condition_row(item, True) for item in direct[2]),
            DEFAULT_FRESHNESS,
            tuple(_fundamental_row(item) for item in direct[0]),
        )
        preset_kind = None
    if freshness_days is not None:
        try:
            freshness = int(freshness_days)
        except (TypeError, ValueError):
            raise ToolFailure(f"freshness_days は整数で指定してください: {freshness_days!r}") from None
        if not 1 <= freshness <= MAX_FRESHNESS:
            raise ToolFailure(f"freshness_days は 1 〜 {MAX_FRESHNESS} で指定してください: {freshness}")
        condition_set = replace(condition_set, freshness_days=freshness)
    choice = _market_choice(market)

    running = JOBS.running(SCREENING_KIND)
    if running:
        raise ToolFailure(f"スクリーニングのジョブ {running[0].id} が実行中です。終わってから始めてください"
                          "(get_job_status で進み具合を確かめられます)")
    try:
        listed = load_listed(us=True, fx=True, commodities=True, crypto=True)
    except FileNotFoundError as e:
        raise ToolFailure(str(e)) from None
    codes = market_codes(listed, choice)
    if not codes:
        raise ToolFailure(f"市場「{choice}」の銘柄が、銘柄一覧にありません(銘柄一覧を作ってから使ってください)")

    description = f"{preset or condition_set.describe()} / {choice}"

    def work(progress):
        progress.set_total(len(codes))
        results = scan(condition_set, codes, on_result=lambda j: progress.advance(), cancel=progress.cancel_event)
        return ScreeningOutcome(condition_set, choice, len(codes), results, listed)

    def finished(job):
        if job.state == "done":
            s = summarize(job.result.results, job.result.total)
            log.info("スクリーニングのジョブ %s 完了: 該当 %d 銘柄 / 判定 %d 銘柄(%s 時点)、%.1f 秒", job.id,
                     s.matched_latest, s.judged, "-" if s.latest is None else f"{s.latest:%Y-%m-%d}", job.elapsed)
        elif job.state == "failed":
            log.error("スクリーニングのジョブ %s 失敗: %s(%.1f 秒)", job.id, job.error, job.elapsed)
        else:
            log.info("スクリーニングのジョブ %s は %s で終わりました", job.id, job.state)

    job = JOBS.start(SCREENING_KIND, work, unit="銘柄", description=description, on_done=finished)
    log.info("スクリーニングのジョブ %s を開始: %s(%d 銘柄)", job.id, description, len(codes))
    return {
        "job_id": job.id,
        "state": job.state,
        "market": choice,
        "total": len(codes),
        "preset": preset or None,
        "preset_kind": preset_kind,
        "conditions": _condition_set_dict(condition_set),
        "next": "get_job_status(job_id) で進み具合を確かめ、state が done になったら get_job_result(job_id) で結果を受け取る",
    }


def _job(job_id: str):
    job = JOBS.get(job_id)
    if job is None:
        known = "、".join(j.id for j in JOBS.jobs()) or "なし"
        raise ToolFailure(f"ジョブ {job_id!r} がありません(覚えているジョブ: {known}。"
                          "ジョブは MCP サーバーを起動し直すと消え、古いものから整理されます)")
    return job


@server.tool(description=(
    "ジョブ(start_screening などで始めたもの)の状態と進み具合を返す: state(\"running\" 実行中・\"done\" 完了・"
    "\"failed\" 失敗)、total(全銘柄数)、done(終わった数)、percent、elapsed_seconds(経過時間)。"
    "done になったら get_job_result で結果を受け取る。存在しない job_id ではエラー。"
))
@tool_guard
def get_job_status(job_id: str) -> dict:
    """ジョブの状態と進み具合(説明は server.tool の description)。"""
    return _job(job_id).snapshot()


def _hit_dict(j: Judgement, listed: pd.DataFrame) -> dict:
    """該当した 1 銘柄(JSON 用)。"""
    def listed_value(column: str) -> str | None:
        value = listed.at[j.code, column] if j.code in listed.index and column in listed.columns else None
        return value if isinstance(value, str) and value not in ("", "-") else None

    return {
        "code": j.code,
        "ticker": display_code(j.code),
        "name": listed_value("銘柄名"),
        "market": listed_value("市場・商品区分"),
        "industry": listed_value("33業種区分"),
        "date": f"{j.date:%Y-%m-%d}",
        "close": price(j.close),
        "currency": currency_of(j.code),
        "change_percent": _number(j.change),
        "signal_date": f"{j.signal_date:%Y-%m-%d}",
        "signals": [{"label": s.label, "date": f"{s.date:%Y-%m-%d}", "note": s.note or None} for s in j.signals],
        "reasons": list(j.reasons),
        "metrics": {key: _number(value) for key, value in j.metric_values} or None,
    }


@server.tool(description=(
    "完了したジョブの結果を返す。スクリーニングでは、該当銘柄の一覧(hits。合図の日の新しい順。コード・銘柄名・市場・業種・"
    "終値・前日比・点灯したシグナル・根拠(reasons)・財務条件の指標の値(metrics))と、まとめ(対象銘柄数 total・"
    "判定できた数 judged・該当数 matched・決算が未保存で外れた数 no_fundamentals・データの最終日 data_date など)。"
    "該当はデータの最終日に足がある銘柄だけ(画面の「最新の取引日の銘柄だけ」と同じ)。"
    f"limit は返す銘柄数(既定 {RESULT_DEFAULT}、上限 {RESULT_MAX})、offset は飛ばす数(続きを読むとき)。"
    "全部返せないときは truncated が true になり、message に件数が出る。"
    "まだ実行中なら、エラーにせず state と進み具合を返す(少し待ってからもう一度呼ぶ)。"
))
@tool_guard
def get_job_result(job_id: str, limit: int = RESULT_DEFAULT, offset: int = 0) -> dict:
    """完了したジョブの結果(説明は server.tool の description)。"""
    job = _job(job_id)
    status = job.snapshot()
    if job.state == "running":
        return {**status, "message": f"まだ実行中です({status['done']} / {status['total']} {job.unit})。"
                                     "少し待ってから、もう一度 get_job_result を呼んでください"}
    if job.state != "done":
        return {**status, "message": f"ジョブは{status['state_label']}しました。結果はありません"}
    try:
        limit, offset = int(limit), int(offset)
    except (TypeError, ValueError):
        raise ToolFailure(f"limit・offset は整数で指定してください: {limit!r}, {offset!r}") from None
    if not 1 <= limit <= RESULT_MAX:
        raise ToolFailure(f"limit は 1 〜 {RESULT_MAX} で指定してください: {limit}")
    if offset < 0:
        raise ToolFailure(f"offset は 0 以上で指定してください: {offset}")
    outcome: ScreeningOutcome = job.result
    s = summarize(outcome.results, outcome.total)
    found = screening_hits(outcome.results)
    page = found[offset:offset + limit]
    truncated = offset + len(page) < len(found)
    if truncated:
        message = (f"該当 {len(found)} 銘柄のうち {offset + 1} 〜 {offset + len(page)} 番目を返しました"
                   f"(続きは offset={offset + len(page)})")
    else:
        message = f"該当 {len(found)} 銘柄" + (f"(全部で {len(found)} 銘柄。{offset + 1} 番目から)" if offset else "")
    result = {
        **status,
        "market": outcome.market,
        "conditions": _condition_set_dict(outcome.condition_set),
        "data_date": None if s.latest is None else f"{s.latest:%Y-%m-%d}",  # 判定に使ったデータの最終日
        "total": s.total,                       # 対象銘柄数(市場の銘柄数)
        "judged": s.judged,                     # 判定できた銘柄数
        "matched": len(found),                  # 該当数(データの最終日に足がある銘柄)
        "matched_stale": s.matched - s.matched_latest,  # 条件には合ったが、データが古い銘柄数(含めていない)
        "no_fundamentals": s.no_fundamentals if outcome.condition_set.fundamentals else None,
        "stale": s.stale,                       # データが古い銘柄数(売買停止・上場廃止など)
        "missing": s.missing,                   # データがない銘柄数
        "failed": s.failed,                     # 判定に失敗した銘柄数
        "offset": offset,
        "returned": len(page),
        "truncated": truncated,
        "message": message,
        "hits": [_hit_dict(j, outcome.listed) for j in page],
    }
    if outcome.condition_set.signals:
        result["freshness_days"] = outcome.condition_set.freshness_days
    return result


def main() -> None:
    import core_log
    core_log.setup("torecan.mcp")  # 標準エラーに加えて、ToreCan のログファイルにも残す(標準出力は使わない)
    log.info("ToreCan MCP サーバー v%s を起動します(データ: %s)", __version__, STOCK_DATABASE_DIR)
    server.run("stdio")


if __name__ == "__main__":
    main()

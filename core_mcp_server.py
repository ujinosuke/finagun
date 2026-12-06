"""ToreCan の株価データを AI(Claude Code / Claude Desktop など)から読めるようにする MCP サーバー(基礎版)。

stock_database の銘柄別 CSV(日足)と、listed_stocks の銘柄一覧を読むだけで、書き込みや新しいデータの取得はしない。
トランスポートは stdio。画面(tkinter)は使わないので、画面のないところでも動く。

起動:
    python core_mcp_server.py

提供するツール:
    get_stock_price   銘柄の最新の終値・前日比・出来高
    get_price_history 直近 N 営業日の日足(古い順)
    search_stock      銘柄名・コードの一部で銘柄を探す
    get_data_status   データ全体の最終日と収録銘柄数

注意: stdio では標準出力が MCP のやり取り専用になる。ログや確認用の出力は必ず標準エラーに出す
(print を書かない。読み込む部品が print しても混ざらないよう、ツールの中では標準出力を標準エラーへ回す)。
"""

import contextlib
import functools
import logging
import re
import sys
import unicodedata
from collections.abc import Callable
from pathlib import Path

import pandas as pd
from mcp.server.mcpserver import MCPServer

from core_gather import STOCK_DATABASE_DIR, csv_path_for, data_status, latest_listed_stocks_csv, load_saved
from core_markets import US, market_of, parse_code
from core_settings import __version__
from core_stocks import load_listed, load_stock_names, search_stocks, stock_index

HISTORY_DEFAULT = 30   # get_price_history の既定の営業日数
HISTORY_MAX = 120      # get_price_history の上限の営業日数
SEARCH_MAX = 20        # search_stock で返す銘柄の最大の数
CODE_PATTERN = re.compile(r"[0-9A-Z]{4,5}")  # 銘柄コード(7716、130A など)
US_CODE_PATTERN = re.compile(r"U_[A-Z][A-Z0-9\-]{0,9}")  # 米国の銘柄キー(U_AAPL、U_BRK-B、U_GSPC など)

logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("torecan.mcp")

server = MCPServer(
    name="ToreCan",
    version=__version__,
    instructions=(
        "ToreCan に保存してある日本株の日足データ(終値などは株式分割を調整済み)を読み取るサーバーです。"
        "数字にはいつの値かを表す日付が付いています。最新のデータの日付は get_data_status で確かめられます。"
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
    """
    text = unicodedata.normalize("NFKC", str(code)).strip().upper()
    if text.startswith(("U_", "^")):
        key = parse_code(text)
        if not US_CODE_PATTERN.fullmatch(key):
            raise ToolFailure(f"米国の銘柄の形が正しくありません: {code!r}(例: U_AAPL、U_BRK-B、^GSPC)")
        return key
    text = text.removesuffix(".T")
    if len(text) == 5 and text.startswith("T") and CODE_PATTERN.fullmatch(text[1:]):
        text = text[1:]
    if not CODE_PATTERN.fullmatch(text):
        raise ToolFailure(f"銘柄コードの形が正しくありません: {code!r}(例: 7716、130A)")
    return text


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
    """株価を JSON 用の数値にする(CSV の値のまま。分割調整で小数になることがある)。"""
    return round(float(value), 4)


# ---- ツール ----

@server.tool()
@tool_guard
def get_stock_price(code: str) -> dict:
    """銘柄の最新営業日の終値・前日比(円と%)・出来高を返す。

    Args:
        code: 銘柄コード(例: "7716"、"130A")
    """
    code = normalize_code(code)
    daily = load_daily(code)
    last = daily.iloc[-1]
    result = {
        "code": code,
        "name": stock_name(code),
        "date": f"{daily.index[-1]:%Y-%m-%d}",
        "close": price(last["Close"]),
        "volume": int(last["Volume"]),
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
            change_percent=round(float((last["Close"] - prev) / prev * 100), 2) if prev else None,
        )
    return result


@server.tool(description=(
    "直近 days 営業日の日足(日付・始値・高値・安値・終値・出来高)を、古い順(最後が最新営業日)に返す。"
    f"code は銘柄コード(例: \"7716\")。days は営業日数(既定 {HISTORY_DEFAULT}、上限 {HISTORY_MAX})。"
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
            "volume": int(row["Volume"]),
        }
        for day, row in daily.iterrows()
    ]
    return {
        "code": code,
        "name": stock_name(code),
        "order": "古い順(最後が最新営業日)",
        "count": len(rows),
        "from": rows[0]["date"],
        "to": rows[-1]["date"],
        "prices": rows,
    }


@functools.lru_cache(maxsize=1)
def _index(listed_csv: Path):
    """検索用の銘柄一覧(銘柄一覧の CSV ごとに 1 回だけ作る)。"""
    return stock_index(load_listed())


@server.tool(description=(
    f"銘柄名またはコードの一部(query)で銘柄を探し、コードと銘柄名を返す(最大 {SEARCH_MAX} 件)。"
    "全角・半角、大文字・小文字、ひらがな・カタカナは区別しない。空白で区切ると、すべての語を含む銘柄を探す。"
    "例: \"ナカニシ\"、\"7716\"。"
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
    found = search_stocks(_index(listed_csv), str(query), limit=SEARCH_MAX)
    return {
        "query": query,
        "listed": listed_csv.stem,  # 使った銘柄一覧(例 "T2612" = 2026 年 12 月版)
        "count": len(found),
        "stocks": [{"code": s.code, "name": s.name, "market": s.market} for s in found],
    }


@server.tool()
@tool_guard
def get_data_status() -> dict:
    """株価データ全体の最終日と収録銘柄数を返す(数字の鮮度を判断するため)。数秒かかる。"""
    status = data_status()
    if status.files == 0:
        raise ToolFailure(f"株価データがありません: {STOCK_DATABASE_DIR}")
    return {
        "latest_date": status.latest,           # 一番多くの銘柄がそろっている最終日
        "stocks": status.files,                 # 収録銘柄数
        "stocks_behind": status.behind,         # 最終日が latest_date より古い銘柄数(売買停止・上場廃止など)
        "expected_date": status.expected,       # 本来そろっているはずの最終日
        "up_to_date": status.up_to_date,
        "listed": status.listed_name,           # 最新の銘柄一覧(例 "T2612")
        "listed_without_data": status.listed_missing,
        "server_version": __version__,
    }


def main() -> None:
    log.info("ToreCan MCP サーバー v%s を起動します(データ: %s)", __version__, STOCK_DATABASE_DIR)
    server.run("stdio")


if __name__ == "__main__":
    main()

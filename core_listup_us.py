"""米国の銘柄一覧(S&P 500・Nasdaq-100 の構成銘柄と、主な指数)を作る。

Wikipedia の構成銘柄の表を読み、listed_stocks フォルダに U2612.csv(U + 取得した年月)として保存する。
列は東証の銘柄一覧(T2611.csv)とそろえ、米国だけの列「ティッカー」(yfinance の表記)を最後に足す。
    日付            取得した日(例 20261206)
    コード          銘柄キー(U_AAPL。core_markets.py)。株価 CSV の名前と同じ
    銘柄名          英語の社名(指数は日本語の名前)
    市場・商品区分  "S&P 500"・"Nasdaq-100"・"S&P 500・Nasdaq-100"(両方)・"米国指数"、
                    追加銘柄は "米国ETF"・"ADR"・"米国株"
    33業種区分      セクター(S&P 500 は GICS、Nasdaq-100 だけの銘柄は ICB の業種)
    17業種区分      サブ業種(同上)
    業種コード・規模は "-"
    ティッカー      yfinance のティッカー(BRK.B -> BRK-B、指数は ^GSPC。合成の指標は "-")

構成銘柄のほかに、決まった追加銘柄(core_markets.US_EXTRAS。TSM・SOXL・HYG など)と、
合成の指標(core_markets.SYNTHETICS。日経平均 ドル建て)も必ず載せる(実行し直しても消えない)。

構成銘柄は毎日は変わらないので、データ更新(core_gather.py)では取りに行かない。必要なときに手で実行する
(同じ月にもう一度実行すると、その月の一覧を作り直す)。構成銘柄の入れ替えの履歴(生存バイアス)は考えない。

使い方:
    python core_listup_us.py
"""

import re
import sys
from datetime import date
from io import StringIO
from pathlib import Path

import pandas as pd
import requests

from core_markets import SYNTHETICS, US, US_EXTRAS, US_INDEX_MARKET, US_INDICES, us_code, yahoo_ticker
from core_settings import data_root

LISTED_STOCKS_DIR = data_root() / "listed_stocks"
SP500_URL = "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"
NASDAQ100_URL = "https://en.wikipedia.org/wiki/List_of_NASDAQ-100_companies"
# Wikipedia は名前のない取得を断るので、プログラムの名前を名乗る
HEADERS = {"User-Agent": "ToreCan/0.1 (stock list updater)"}
TIMEOUT = 30  # 秒
SP500, NASDAQ100, INDEX = "S&P 500", "Nasdaq-100", US_INDEX_MARKET
LISTED_COLUMNS = ["日付", "コード", "銘柄名", "市場・商品区分", "33業種コード", "33業種区分",
                  "17業種コード", "17業種区分", "規模コード", "規模区分", "ティッカー"]
MIN_ROWS = {SP500: 450, NASDAQ100: 90}  # これより少なければ、表の読み違いとみなす


def _column(table: pd.DataFrame, *heads: str) -> str | None:
    """見出しが heads のどれかで始まる列の名前(脚注の [2] などが付いていてもよい)。"""
    for column in table.columns:
        if any(str(column).startswith(head) for head in heads):
            return column
    return None


def fetch_constituents(url: str, label: str) -> pd.DataFrame:
    """Wikipedia の構成銘柄の表を読み、ティッカー・社名・セクター・サブ業種の表にする。"""
    response = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
    response.raise_for_status()
    for table in pd.read_html(StringIO(response.text), flavor="lxml"):
        ticker, name = _column(table, "Symbol", "Ticker"), _column(table, "Security", "Company")
        if ticker is None or name is None:
            continue
        sector = _column(table, "GICS Sector", "ICB Industry")
        sub = _column(table, "GICS Sub-Industry", "ICB Subsector")
        result = pd.DataFrame({
            "ticker": table[ticker].astype(str).str.strip(),
            "name": table[name].astype(str).str.strip(),
            "sector": table[sector].astype(str).str.strip() if sector else "-",
            "sub": table[sub].astype(str).str.strip() if sub else "-",
        })
        result = result[result["ticker"].str.fullmatch(r"[A-Z][A-Z0-9.\-]*")]
        if len(result) < MIN_ROWS[label]:
            raise ValueError(f"{label} の構成銘柄が {len(result)} 銘柄しか読めません(ページの形が変わった可能性)")
        return result
    raise ValueError(f"{label} の構成銘柄の表が見つかりません(ページの形が変わった可能性): {url}")


def build_listed(sp500: pd.DataFrame, nasdaq100: pd.DataFrame, today: date) -> pd.DataFrame:
    """2 つの構成銘柄の表と指数・追加銘柄・合成の指標から、銘柄一覧(東証の一覧と同じ列 + ティッカー)を作る。

    重複は 1 行にまとめる(追加銘柄が構成銘柄にも入っていれば、構成銘柄の行を残す)。
    """
    rows: dict[str, dict] = {}
    for label, table in ((SP500, sp500), (NASDAQ100, nasdaq100)):
        for item in table.itertuples(index=False):
            code = us_code(item.ticker)
            row = rows.get(code)
            if row is not None:  # 両方に入っている銘柄。業種は S&P 500(GICS)のものを残す
                row["市場・商品区分"] += f"・{label}"
                continue
            rows[code] = {"コード": code, "銘柄名": item.name, "市場・商品区分": label,
                          "33業種区分": item.sector, "17業種区分": item.sub}
    for code, (name, market, sector, sub) in US_EXTRAS.items():
        rows.setdefault(code, {"コード": code, "銘柄名": name, "市場・商品区分": market,
                               "33業種区分": sector, "17業種区分": sub})
    for code, (_, name) in US_INDICES.items():
        rows[code] = {"コード": code, "銘柄名": name, "市場・商品区分": INDEX, "33業種区分": "-", "17業種区分": "-"}
    for code, (*_, name) in SYNTHETICS.items():
        rows[code] = {"コード": code, "銘柄名": name, "市場・商品区分": INDEX, "33業種区分": "-", "17業種区分": "-"}
    listed = pd.DataFrame(list(rows.values()))
    listed["日付"] = f"{today:%Y%m%d}"
    for column in ("33業種コード", "17業種コード", "規模コード", "規模区分"):
        listed[column] = "-"
    listed["ティッカー"] = listed["コード"].map(lambda code: "-" if code in SYNTHETICS else yahoo_ticker(code))
    return listed[LISTED_COLUMNS]


def listed_path(today: date) -> Path:
    """米国の銘柄一覧の保存先(U + 年月。例 U2612.csv)。"""
    return LISTED_STOCKS_DIR / f"{US.listed_letter}{today.year % 100:02d}{today.month:02d}.csv"


def update_us_listed(today: date | None = None) -> tuple[Path, pd.DataFrame]:
    """Wikipedia から構成銘柄を取得して、米国の銘柄一覧を保存する。(保存先, 一覧) を返す。

    通信の失敗は requests.RequestException、表が読めないときは ValueError(どちらも何も保存しない)。
    """
    today = today or date.today()
    listed = build_listed(fetch_constituents(SP500_URL, SP500), fetch_constituents(NASDAQ100_URL, NASDAQ100), today)
    path = listed_path(today)
    LISTED_STOCKS_DIR.mkdir(parents=True, exist_ok=True)
    listed.to_csv(path, index=False, encoding="utf-8-sig")  # utf-8-sig: Excel で開いても文字化けしない
    return path, listed


def main() -> int:
    try:
        path, listed = update_us_listed()
    except (requests.RequestException, ValueError) as e:
        print(f"米国の銘柄一覧を作れません: {e}")
        return 1
    markets = listed["市場・商品区分"]
    print(f"{path.name} を作りました: {len(listed)} 銘柄"
          f"(S&P 500 {markets.str.contains(re.escape(SP500)).sum()}、"
          f"Nasdaq-100 {markets.str.contains(NASDAQ100).sum()}、指数 {(markets == INDEX).sum()}、"
          f"追加 {markets.isin({market for _, market, _, _ in US_EXTRAS.values()}).sum()})")
    print("株価の取得: python core_gather.py --us")
    return 0


if __name__ == "__main__":
    sys.exit(main())

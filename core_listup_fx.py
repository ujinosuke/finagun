"""FX(外国為替)の通貨ペアの一覧(マスタ)を作る。

対象の通貨(core_markets.FX_CURRENCIES。主要 8 通貨と、SGD・HKD・CNY・SEK・NOK・DKK・PLN・HUF・CZK・TRY・ZAR・MXN・THB)
のすべての組み合わせについて、yfinance(USDJPY=X の形)で直近 1 か月の日足が取れるかを試し、取れたペアだけを一覧に残す
(平日の日足が MIN_BARS 本より少ないものは取れないとみなす。今の値の 1 本だけで履歴のないペアがあるため)。
向きは core_markets.FX_CURRENCIES の並び(前ほど基軸通貨。円は常に決済通貨)を先に試し、取れなければ逆向きを試す。
どちらの向きでも取れなかった組み合わせは、一覧にして表示する(黙って落とさない)。

listed_stocks フォルダに F2612.csv(F + 作った年月)として保存する。列は米国の銘柄一覧(U2612.csv)とそろえる。
    日付            作った日(例 20261206)
    コード          ペアのキー(F_USDJPY。core_markets.py)。株価 CSV の名前と同じ
    銘柄名          "米ドル/円" の形
    市場・商品区分  "FX"
    33業種区分      決済通貨("JPY" など。値の通貨)
    17業種区分      基軸通貨("USD" など)
    業種コード・規模は "-"
    ティッカー      yfinance のティッカー(USDJPY=X)

ペアは毎日は変わらないので、データ更新(core_gather.py)では作らない。必要なときに手で実行する
(同じ月にもう一度実行すると、その月の一覧を作り直す)。

使い方:
    python core_listup_fx.py
"""

import itertools
import logging
import sys
from datetime import date
from pathlib import Path

import pandas as pd
import yfinance as yf

from core_markets import FX, FX_CURRENCIES, FX_MARKET, fx_code, fx_name, yahoo_ticker
from core_settings import data_root

LISTED_STOCKS_DIR = data_root() / "listed_stocks"
LISTED_COLUMNS = ["日付", "コード", "銘柄名", "市場・商品区分", "33業種コード", "33業種区分",
                  "17業種コード", "17業種区分", "規模コード", "規模区分", "ティッカー"]
TEST_PERIOD = "1mo"  # 取れるかを試す期間
# TEST_PERIOD の間に平日の日足がこれより少なければ、取れないとみなす(SEKNZD=X などは、今の値の 1 本だけで履歴がない)
MIN_BARS = 10
MIN_PAIRS = 20       # これより少なければ、通信の失敗などとみなして保存しない


def candidate_pairs() -> list[tuple[str, str]]:
    """すべての組み合わせを、先に試す向き(基軸通貨, 決済通貨)で返す。"""
    return list(itertools.combinations(FX_CURRENCIES, 2))  # FX_CURRENCIES の並びの前が基軸


def available(pairs: list[tuple[str, str]]) -> set[tuple[str, str]]:
    """yfinance で直近 TEST_PERIOD の日足が取れたペア。"""
    if not pairs:
        return set()
    tickers = {yahoo_ticker(fx_code(*pair)): pair for pair in pairs}
    logging.getLogger("yfinance").setLevel(logging.CRITICAL)  # 取れないペアのエラー表示は抑える(後で一覧にする)
    raw = yf.download(list(tickers), period=TEST_PERIOD, auto_adjust=False, actions=False,
                      group_by="ticker", progress=False, threads=True)
    if raw.empty:
        return set()
    found = set()
    for ticker, pair in tickers.items():
        if ticker not in raw.columns.get_level_values(0):
            continue
        close = raw[ticker]["Close"].dropna()
        if (close.index.dayofweek < 5).sum() >= MIN_BARS:
            found.add(pair)
    return found


def build_listed(pairs: list[tuple[str, str]], today: date) -> pd.DataFrame:
    """取れたペアから、ペアの一覧(銘柄一覧と同じ列 + ティッカー)を作る。"""
    rows = []
    for base, quote in pairs:
        code = fx_code(base, quote)
        rows.append({"コード": code, "銘柄名": fx_name(code), "市場・商品区分": FX_MARKET,
                     "33業種区分": quote, "17業種区分": base, "ティッカー": yahoo_ticker(code)})
    listed = pd.DataFrame(rows)
    listed["日付"] = f"{today:%Y%m%d}"
    for column in ("33業種コード", "17業種コード", "規模コード", "規模区分"):
        listed[column] = "-"
    return listed[LISTED_COLUMNS]


def listed_path(today: date) -> Path:
    """ペアの一覧の保存先(F + 年月。例 F2612.csv)。"""
    return LISTED_STOCKS_DIR / f"{FX.listed_letter}{today.year % 100:02d}{today.month:02d}.csv"


def update_fx_listed(today: date | None = None) -> tuple[Path, pd.DataFrame, list[tuple[str, str]]]:
    """取れるペアを調べて、ペアの一覧を保存する。(保存先, 一覧, どちらの向きでも取れなかった組み合わせ) を返す。

    取れたペアが MIN_PAIRS より少なければ(通信の失敗など)、ValueError(何も保存しない)。
    """
    today = today or date.today()
    candidates = candidate_pairs()
    found = available(candidates)
    reversed_pairs = [(quote, base) for base, quote in candidates if (base, quote) not in found]
    found_reversed = available(reversed_pairs)
    pairs = [pair if pair in found else (pair[1], pair[0]) for pair in candidates
             if pair in found or (pair[1], pair[0]) in found_reversed]
    missing = [pair for pair in candidates if pair not in found and (pair[1], pair[0]) not in found_reversed]
    if len(pairs) < MIN_PAIRS:
        raise ValueError(f"取れたペアが {len(pairs)} しかありません(通信の失敗かもしれません)。一覧は保存しません")
    listed = build_listed(pairs, today)
    path = listed_path(today)
    LISTED_STOCKS_DIR.mkdir(parents=True, exist_ok=True)
    listed.to_csv(path, index=False, encoding="utf-8-sig")  # utf-8-sig: Excel で開いても文字化けしない
    return path, listed, missing


def main() -> int:
    total = len(candidate_pairs())
    print(f"{len(FX_CURRENCIES)} 通貨の {total} の組み合わせを yfinance で試します")
    try:
        path, listed, missing = update_fx_listed()
    except ValueError as e:
        print(e)
        return 1
    flipped = sum(1 for code in listed["コード"]
                  if list(FX_CURRENCIES).index(code[2:5]) > list(FX_CURRENCIES).index(code[5:8]))
    print(f"{path.name} を作りました: {len(listed)} ペア(うち逆向きで取れたもの {flipped})")
    if missing:
        print(f"どちらの向きでも取れず、一覧から外した組み合わせ {len(missing)}:")
        print("  " + " ".join(f"{a}/{b}" for a, b in missing))
    else:
        print("すべての組み合わせが取れました")
    print("価格の取得: python core_gather.py --fx")
    return 0


if __name__ == "__main__":
    sys.exit(main())

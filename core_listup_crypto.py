"""暗号通貨の組み合わせの一覧(マスタ)を作る。

対象のコイン(core_markets.CRYPTO_COINS。BTC・ETH・XRP・SOL・DOGE など 15 種)と通貨(USD・JPY)のすべての組み合わせ
について、yfinance(BTC-JPY の形)で直近 1 か月の日足が取れるかを試し、取れた組み合わせだけを一覧に残す
(日足が MIN_BARS 本より少ないものは取れないとみなす。暗号通貨は 365 日取引なので、FX より本数の基準が多い)。
取れなかった組み合わせは、一覧にして表示する(黙って落とさない)。

listed_stocks フォルダに K2612.csv(K + 作った年月)として保存する。列は FX の一覧(F2612.csv)とそろえる。
    日付            作った日(例 20261206)
    コード          キー(K_BTCJPY。core_markets.py)。価格の CSV の名前と同じ
    銘柄名          "ビットコイン/円" の形
    市場・商品区分  "暗号通貨"
    33業種区分      通貨("JPY" など。値の通貨)
    17業種区分      コイン("BTC" など)
    業種コード・規模は "-"
    ティッカー      yfinance のティッカー(BTC-JPY)

組み合わせは毎日は変わらないので、データ更新(core_gather.py)では作らない。必要なときに手で実行する
(同じ月にもう一度実行すると、その月の一覧を作り直す)。

使い方:
    python core_listup_crypto.py
"""

import logging
import sys
from datetime import date
from pathlib import Path

import pandas as pd
import yfinance as yf

from core_markets import CRYPTO, CRYPTO_COINS, CRYPTO_MARKET, CRYPTO_QUOTES, crypto_code, crypto_name, yahoo_ticker
from core_settings import data_root

LISTED_STOCKS_DIR = data_root() / "listed_stocks"
LISTED_COLUMNS = ["日付", "コード", "銘柄名", "市場・商品区分", "33業種コード", "33業種区分",
                  "17業種コード", "17業種区分", "規模コード", "規模区分", "ティッカー"]
TEST_PERIOD = "1mo"  # 取れるかを試す期間
MIN_BARS = 20        # TEST_PERIOD の間に日足がこれより少なければ、取れないとみなす(365 日取引なので約 30 本ある)
MIN_PAIRS = 5        # これより少なければ、通信の失敗などとみなして保存しない


def candidate_pairs() -> list[tuple[str, str]]:
    """すべての組み合わせ(コイン, 通貨)。コインの順(CRYPTO_COINS)に、USD・JPY の順で並べる。"""
    return [(coin, quote) for coin in CRYPTO_COINS for quote in CRYPTO_QUOTES]


def available(pairs: list[tuple[str, str]]) -> set[tuple[str, str]]:
    """yfinance で直近 TEST_PERIOD の日足が MIN_BARS 本以上取れた組み合わせ。"""
    tickers = {yahoo_ticker(crypto_code(*pair)): pair for pair in pairs}
    logging.getLogger("yfinance").setLevel(logging.CRITICAL)  # 取れない組み合わせのエラー表示は抑える(後で一覧にする)
    raw = yf.download(list(tickers), period=TEST_PERIOD, auto_adjust=False, actions=False,
                      group_by="ticker", progress=False, threads=True)
    if raw.empty:
        return set()
    found = set()
    for ticker, pair in tickers.items():
        if ticker in raw.columns.get_level_values(0) and raw[ticker]["Close"].notna().sum() >= MIN_BARS:
            found.add(pair)
    return found


def build_listed(pairs: list[tuple[str, str]], today: date) -> pd.DataFrame:
    """取れた組み合わせから、一覧(銘柄一覧と同じ列 + ティッカー)を作る。"""
    rows = []
    for coin, quote in pairs:
        code = crypto_code(coin, quote)
        rows.append({"コード": code, "銘柄名": crypto_name(code), "市場・商品区分": CRYPTO_MARKET,
                     "33業種区分": quote, "17業種区分": coin, "ティッカー": yahoo_ticker(code)})
    listed = pd.DataFrame(rows)
    listed["日付"] = f"{today:%Y%m%d}"
    for column in ("33業種コード", "17業種コード", "規模コード", "規模区分"):
        listed[column] = "-"
    return listed[LISTED_COLUMNS]


def listed_path(today: date) -> Path:
    """一覧の保存先(K + 年月。例 K2612.csv)。"""
    return LISTED_STOCKS_DIR / f"{CRYPTO.listed_letter}{today.year % 100:02d}{today.month:02d}.csv"


def update_crypto_listed(today: date | None = None) -> tuple[Path, pd.DataFrame, list[tuple[str, str]]]:
    """取れる組み合わせを調べて、一覧を保存する。(保存先, 一覧, 取れなかった組み合わせ) を返す。

    取れた組み合わせが MIN_PAIRS より少なければ(通信の失敗など)、ValueError(何も保存しない)。
    """
    today = today or date.today()
    candidates = candidate_pairs()
    found = available(candidates)
    pairs = [pair for pair in candidates if pair in found]
    missing = [pair for pair in candidates if pair not in found]
    if len(pairs) < MIN_PAIRS:
        raise ValueError(f"取れた組み合わせが {len(pairs)} しかありません(通信の失敗かもしれません)。一覧は保存しません")
    listed = build_listed(pairs, today)
    path = listed_path(today)
    LISTED_STOCKS_DIR.mkdir(parents=True, exist_ok=True)
    listed.to_csv(path, index=False, encoding="utf-8-sig")  # utf-8-sig: Excel で開いても文字化けしない
    return path, listed, missing


def main() -> int:
    print(f"{len(CRYPTO_COINS)} コイン × {len(CRYPTO_QUOTES)} 通貨の {len(candidate_pairs())} の組み合わせを"
          " yfinance で試します")
    try:
        path, listed, missing = update_crypto_listed()
    except ValueError as e:
        print(e)
        return 1
    print(f"{path.name} を作りました: {len(listed)} 組み合わせ")
    if missing:
        print(f"取れず、一覧から外した組み合わせ {len(missing)}: " + " ".join(f"{c}/{q}" for c, q in missing))
    else:
        print("すべての組み合わせが取れました")
    print("価格の取得: python core_gather.py --crypto")
    return 0


if __name__ == "__main__":
    sys.exit(main())

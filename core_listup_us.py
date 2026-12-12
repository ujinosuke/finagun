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

構成銘柄のほかに、利用者が編集する追加銘柄のファイル listed_stocks/user_symbols.csv(core_user_symbols.py。
ANT・TSM・SOXL・HYG など。構成銘柄と重なったら構成銘柄の行を残す)と、合成の指標(core_markets.SYNTHETICS。
日経平均 ドル建て)も載せる。追加銘柄のファイルがなければ雛形を作る。読めない行は飛ばして知らせる(止めない)。

追加銘柄のファイルを編集したあとは --user で反映できる(Wikipedia には取りに行かず、今の米国の銘柄一覧の
追加銘柄の行だけを入れ替える。ホームの「銘柄設定」→「追加銘柄」→「一覧に反映」と同じ)。

構成銘柄は毎日は変わらないので、データ更新(core_gather.py)では取りに行かない。必要なときに手で実行する
(同じ月にもう一度実行すると、その月の一覧を作り直す)。構成銘柄の入れ替えの履歴(生存バイアス)は考えない。

使い方:
    python core_listup_us.py          # 構成銘柄を取り直して、一覧を作る(追加銘柄も入れる)
    python core_listup_us.py --user   # 追加銘柄のファイルの変更だけを、今の一覧に反映する
"""

import re
import sys
from dataclasses import dataclass
from datetime import date
from io import StringIO
from pathlib import Path

import pandas as pd
import requests

from core_markets import SYNTHETICS, US, US_INDEX_MARKET, US_INDICES, USER_MARKETS, us_code, yahoo_ticker
from core_settings import data_root
from core_user_symbols import USER_SYMBOLS_PATH, UserSymbol, UserSymbols, ensure_file, load_user_symbols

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


def constituent_rows(sp500: pd.DataFrame, nasdaq100: pd.DataFrame) -> dict[str, dict]:
    """2 つの構成銘柄の表を、銘柄キー -> 行 にする。両方に入っている銘柄は 1 行にまとめる。"""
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
    return rows


def finish_listed(rows: dict[str, dict], user: UserSymbols, day: str) -> pd.DataFrame:
    """構成銘柄の行に、追加銘柄・指数・合成の指標の行を足して、銘柄一覧(東証の一覧と同じ列 + ティッカー)にする。

    追加銘柄が構成銘柄にも入っていれば、構成銘柄の行を残す。day は「日付」の列の値(例 20261212)。
    """
    rows = dict(rows)
    for code, symbol in user.symbols.items():
        rows.setdefault(code, {"コード": code, "銘柄名": symbol.name, "市場・商品区分": symbol.market,
                               "33業種区分": symbol.sector, "17業種区分": symbol.sub})
    for code, (_, name) in US_INDICES.items():
        rows[code] = {"コード": code, "銘柄名": name, "市場・商品区分": INDEX, "33業種区分": "-", "17業種区分": "-"}
    for code, (*_, name) in SYNTHETICS.items():
        rows[code] = {"コード": code, "銘柄名": name, "市場・商品区分": INDEX, "33業種区分": "-", "17業種区分": "-"}
    listed = pd.DataFrame(list(rows.values()))
    listed["日付"] = day
    for column in ("33業種コード", "17業種コード", "規模コード", "規模区分"):
        listed[column] = "-"
    listed["ティッカー"] = listed["コード"].map(lambda code: "-" if code in SYNTHETICS else yahoo_ticker(code))
    return listed[LISTED_COLUMNS]


def build_listed(sp500: pd.DataFrame, nasdaq100: pd.DataFrame, today: date,
                 user: UserSymbols | None = None) -> pd.DataFrame:
    """2 つの構成銘柄の表と追加銘柄・指数・合成の指標から、銘柄一覧を作る(user を省くとファイルから読む)。"""
    user = load_user_symbols() if user is None else user
    return finish_listed(constituent_rows(sp500, nasdaq100), user, f"{today:%Y%m%d}")


def listed_path(today: date) -> Path:
    """米国の銘柄一覧の保存先(U + 年月。例 U2612.csv)。"""
    return LISTED_STOCKS_DIR / f"{US.listed_letter}{today.year % 100:02d}{today.month:02d}.csv"


def _load_user() -> UserSymbols:
    """追加銘柄のファイルを読む(なければ雛形を作る。作れなくても止めない)。

    ファイル全体が読めない(壊れている・見出しがない)ときは、今の米国の銘柄一覧に載っている追加銘柄をそのまま使う
    (読めないファイルのせいで、追加銘柄が一覧から消えないように)。error には読めなかった理由を残す。
    """
    try:
        ensure_file()
    except OSError:
        pass
    user = load_user_symbols()
    if user.error:
        user.symbols = _listed_user_symbols()
    return user


def _listed_user_symbols() -> dict[str, UserSymbol]:
    """今の(一番新しい)米国の銘柄一覧に載っている追加銘柄。一覧がなければ空。"""
    from core_gather import latest_listed_stocks_csv  # 一覧を使うときだけ読む
    try:
        listed = pd.read_csv(latest_listed_stocks_csv(US), dtype=str, encoding="utf-8-sig").fillna("-")
    except (FileNotFoundError, OSError, KeyError, ValueError):
        return {}
    rows = listed[listed["市場・商品区分"].isin(USER_MARKETS)]
    return {row["コード"]: UserSymbol(row["コード"], row["銘柄名"], row["市場・商品区分"], row["33業種区分"],
                                      row["17業種区分"]) for _, row in rows.iterrows()}


def _save(listed: pd.DataFrame, path: Path) -> None:
    LISTED_STOCKS_DIR.mkdir(parents=True, exist_ok=True)
    listed.to_csv(path, index=False, encoding="utf-8-sig")  # utf-8-sig: Excel で開いても文字化けしない


def update_us_listed(today: date | None = None) -> tuple[Path, pd.DataFrame, UserSymbols]:
    """Wikipedia から構成銘柄を取得して、米国の銘柄一覧を保存する。(保存先, 一覧, 読んだ追加銘柄) を返す。

    通信の失敗は requests.RequestException、表が読めないときは ValueError(どちらも何も保存しない)。
    """
    today = today or date.today()
    sp500, nasdaq100 = fetch_constituents(SP500_URL, SP500), fetch_constituents(NASDAQ100_URL, NASDAQ100)
    user = _load_user()
    listed = build_listed(sp500, nasdaq100, today, user)
    path = listed_path(today)
    _save(listed, path)
    return path, listed, user


@dataclass
class UserApplyResult:
    """追加銘柄の反映の結果。"""
    path: Path                 # 書き直した米国の銘柄一覧
    added: list[str]           # 一覧に増えた銘柄
    removed: list[str]         # 一覧から消えた銘柄
    user: UserSymbols          # 読んだ追加銘柄(飛ばした行の理由など)

    def message(self) -> str:
        parts = [f"{self.path.name} に追加銘柄 {len(self.user.symbols)} 銘柄を反映しました"
                 f"(増えた銘柄 {len(self.added)}、消えた銘柄 {len(self.removed)})。"]
        if self.added:
            parts.append("増えた銘柄: " + " ".join(code.removeprefix("U_") for code in self.added))
        if self.removed:
            parts.append("消えた銘柄: " + " ".join(code.removeprefix("U_") for code in self.removed))
        if self.user.error:
            parts.append(f"追加銘柄のファイルを読めません({self.user.error})。一覧の追加銘柄は前のままです。")
        if self.user.problems:
            parts.append("飛ばした行:\n" + "\n".join(f"  {p}" for p in self.user.problems))
        return "\n".join(parts)


def apply_user_symbols() -> UserApplyResult:
    """追加銘柄のファイルの変更を、今の(一番新しい)米国の銘柄一覧に反映する(Wikipedia には取りに行かない)。

    一覧の構成銘柄の行(区分が追加銘柄・指数でない行)はそのままにして、追加銘柄の行を入れ替える。
    米国の銘柄一覧がなければ FileNotFoundError、読み書きできないときは OSError。
    """
    from core_gather import latest_listed_stocks_csv  # 一覧を使うときだけ読む
    path = latest_listed_stocks_csv(US)
    before = pd.read_csv(path, dtype=str, encoding="utf-8-sig").fillna("-")
    kinds = before["市場・商品区分"]
    kept = before[~kinds.isin(USER_MARKETS) & (kinds != INDEX)]
    rows = {row["コード"]: {"コード": row["コード"], "銘柄名": row["銘柄名"], "市場・商品区分": row["市場・商品区分"],
                           "33業種区分": row["33業種区分"], "17業種区分": row["17業種区分"]}
            for _, row in kept.iterrows()}
    user = _load_user()
    day = before["日付"].iloc[0] if len(before) else f"{date.today():%Y%m%d}"
    listed = finish_listed(rows, user, day)
    _save(listed, path)
    old, new = set(before["コード"]), set(listed["コード"])
    return UserApplyResult(path, [c for c in listed["コード"] if c not in old],
                           [c for c in before["コード"] if c not in new], user)


def main() -> int:
    if sys.argv[1:] == ["--user"]:
        try:
            result = apply_user_symbols()
        except (FileNotFoundError, OSError, KeyError, ValueError) as e:
            print(f"追加銘柄を反映できません: {e}")
            return 1
        print(result.message())
        print("株価の取得: python core_gather.py --us")
        return 0
    try:
        path, listed, user = update_us_listed()
    except (requests.RequestException, ValueError) as e:
        print(f"米国の銘柄一覧を作れません: {e}")
        return 1
    markets = listed["市場・商品区分"]
    print(f"{path.name} を作りました: {len(listed)} 銘柄"
          f"(S&P 500 {markets.str.contains(re.escape(SP500)).sum()}、"
          f"Nasdaq-100 {markets.str.contains(NASDAQ100).sum()}、指数 {(markets == INDEX).sum()}、"
          f"追加 {markets.isin(USER_MARKETS).sum()}。追加銘柄のファイル {len(user.symbols)} 銘柄)")
    if user.error:
        print(f"  追加銘柄のファイル({USER_SYMBOLS_PATH.name})を読めません({user.error})。前の一覧の追加銘柄を使いました。")
    for problem in user.problems:
        print(f"  追加銘柄のファイル({USER_SYMBOLS_PATH.name}): {problem}")
    print("株価の取得: python core_gather.py --us")
    return 0


if __name__ == "__main__":
    sys.exit(main())

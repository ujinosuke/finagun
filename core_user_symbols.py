"""米国の追加銘柄(利用者が編集するファイル listed_stocks/user_symbols.csv)の読み書き。GUI を含まない部分。

米国の銘柄一覧(U2612.csv など。core_listup_us.py)は、S&P 500・Nasdaq-100 の構成銘柄に、このファイルの銘柄を足して作る
(構成銘柄と重なったら構成銘柄の行を残す)。構成銘柄に入っていない ETF・ADR・新しく上場した会社などを、
コードを変えずに足すためのもの。東証は全銘柄が一覧にあるので対象外。

ファイルの形(見出し行あり。UTF-8(BOM 付きでも)、または Excel で保存した Shift_JIS):
    コード,銘柄名,区分,セクター,サブ業種
    ANT,"Anthropic, PBC",米国株,,
    SOXL,Direxion Daily Semiconductor Bull 3X,米国ETF,,
    コード      ティッカー(AAPL・BRK.B・BRK-B。U_ANT の形でもよい)。必須。指数(^ で始まる)は足せない
    銘柄名      省くとティッカー
    区分        米国株・米国ETF・ADR のどれか。省くと 米国株(ETF・etf → 米国ETF、株・stock → 米国株 も可)。
                米国ETF は会社指標(決算)を取らない。米国株・ADR は取る
    セクター・サブ業種  省いてよい(銘柄一覧の 33業種区分・17業種区分。EV 系の指標を出すかの判定に使う)
読めない行(コードの形が違う・重複など)は飛ばし、problems に理由を残す(止めない)。
ファイルがなければ、雛形(TEMPLATE_ROWS)を作る(ensure_file)。

編集したら、ホームの「銘柄一覧」→「追加銘柄」→「一覧に反映」か、python core_listup_us.py --user で反映する
(構成銘柄の取り直しはせず、今の米国の銘柄一覧の追加銘柄の行だけを入れ替える)。株価は次のデータ更新で取る。

使い方(他のプログラムから):
    user = load_user_symbols()
    for code, symbol in user.symbols.items():
        print(code, symbol.name, symbol.market)
    append_user_symbols([UserSymbol("U_ANT", "Anthropic, PBC")])
"""

import csv
import io
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from core_markets import US_ADR_MARKET, US_ETF_MARKET, US_PREFIX, US_STOCK_MARKET, us_code
from core_settings import data_root

USER_SYMBOLS_PATH = data_root() / "listed_stocks" / "user_symbols.csv"
COLUMNS = ["コード", "銘柄名", "区分", "セクター", "サブ業種"]
DEFAULT_MARKET = US_STOCK_MARKET
# 区分の書き方(大文字・小文字、全角・半角は区別しない) -> 区分
MARKET_WORDS = {
    "米国株": US_STOCK_MARKET, "株": US_STOCK_MARKET, "個別株": US_STOCK_MARKET, "stock": US_STOCK_MARKET,
    "equity": US_STOCK_MARKET,
    "米国etf": US_ETF_MARKET, "etf": US_ETF_MARKET,
    "adr": US_ADR_MARKET,
}
CODE_HEADS = ("コード", "ティッカー", "code", "ticker", "symbol")
TICKER_PATTERN = re.compile(r"[A-Z][A-Z0-9.\-]{0,9}")  # 米国のティッカー(BRK.B・BRK-B も)


@dataclass(frozen=True)
class UserSymbol:
    """追加銘柄 1 つ。"""
    code: str                      # 銘柄キー(U_ANT)
    name: str
    market: str = DEFAULT_MARKET   # 米国株・米国ETF・ADR
    sector: str = "-"
    sub: str = "-"


# ファイルがないときに作る雛形(Phase 8 で固定の追加銘柄だった 9 銘柄と ANT)
TEMPLATE_ROWS = [
    UserSymbol("U_ANT", "Anthropic, PBC", US_STOCK_MARKET),
    UserSymbol("U_TSM", "Taiwan Semiconductor Manufacturing", US_ADR_MARKET, "Information Technology",
               "Semiconductors"),
    UserSymbol("U_SPCX", "Space Exploration Technologies (SpaceX)", US_STOCK_MARKET, "Industrials",
               "Aerospace & Defense"),
    UserSymbol("U_SOXL", "Direxion Daily Semiconductor Bull 3X", US_ETF_MARKET),
    UserSymbol("U_SOXS", "Direxion Daily Semiconductor Bear 3X", US_ETF_MARKET),
    UserSymbol("U_HYG", "iShares iBoxx $ High Yield Corporate Bond ETF", US_ETF_MARKET),
    UserSymbol("U_XLRE", "Real Estate Select Sector SPDR Fund", US_ETF_MARKET),
    UserSymbol("U_VTV", "Vanguard Value ETF", US_ETF_MARKET),
    UserSymbol("U_TLT", "iShares 20+ Year Treasury Bond ETF", US_ETF_MARKET),
    UserSymbol("U_VTI", "Vanguard Total Stock Market ETF", US_ETF_MARKET),
]


@dataclass
class UserSymbols:
    """読み込んだ追加銘柄。"""
    symbols: dict[str, UserSymbol] = field(default_factory=dict)  # 銘柄キー -> 追加銘柄(ファイルの順)
    problems: list[str] = field(default_factory=list)            # 飛ばした行の理由(「3 行目 ^GSPC: …」)
    exists: bool = False      # ファイルがあったか
    error: str = ""           # ファイル全体を読めなかった理由(あれば symbols は空)


def _norm(text: str | None) -> str:
    return unicodedata.normalize("NFKC", text or "").strip()


def ticker_code(text: str) -> str | None:
    """書かれたティッカーを銘柄キーにする("anT" -> "U_ANT"、"BRK.B" -> "U_BRK-B")。形が違えば None。"""
    ticker = _norm(text).upper().removeprefix(US_PREFIX)
    return us_code(ticker) if TICKER_PATTERN.fullmatch(ticker) else None


def market_name(text: str | None) -> str | None:
    """区分の書き方を区分にする。空なら既定(米国株)。知らない書き方は None。"""
    word = _norm(text).casefold()
    return DEFAULT_MARKET if not word else MARKET_WORDS.get(word)


def _decode(data: bytes) -> tuple[str, str]:
    """(文字, 文字コード)。UTF-8(BOM 付きでも)で読めなければ Shift_JIS(Excel の CSV の保存)。"""
    try:
        return data.decode("utf-8-sig"), "utf-8"
    except UnicodeDecodeError:
        return data.decode("cp932"), "cp932"


def parse_user_symbols(text: str) -> UserSymbols:
    """ファイルの文字を読み取る(止めない。読めない行は problems に)。"""
    result = UserSymbols(exists=True)
    reader = csv.reader(io.StringIO(text))
    header = next(reader, None)
    heads = [_norm(h).casefold() for h in header or []]
    column = {name: heads.index(name.casefold()) for name in COLUMNS if name.casefold() in heads}
    code_column = next((heads.index(h.casefold()) for h in CODE_HEADS if h.casefold() in heads), None)
    if code_column is None:
        result.error = "見出し行に「コード」の列がありません"
        return result

    def cell(row: list[str], name: str) -> str:
        i = column.get(name)
        return _norm(row[i]) if i is not None and i < len(row) else ""

    for number, row in enumerate(reader, start=2):
        if not any(c.strip() for c in row):
            continue
        text_code = _norm(row[code_column]) if code_column < len(row) else ""
        if not text_code or text_code.startswith("#"):
            continue
        code = ticker_code(text_code)
        if code is None:
            reason = "指数(^ で始まる)は追加できません" if text_code.startswith("^") else "ティッカーの形が違います"
            result.problems.append(f"{number} 行目 {text_code}: {reason}")
            continue
        if code in result.symbols:
            result.problems.append(f"{number} 行目 {text_code}: 前の行と重複しています")
            continue
        market = market_name(cell(row, "区分"))
        if market is None:
            result.problems.append(f"{number} 行目 {text_code}: 区分「{cell(row, '区分')}」は使えないので、"
                                   f"{DEFAULT_MARKET} として扱います")
            market = DEFAULT_MARKET
        result.symbols[code] = UserSymbol(code, cell(row, "銘柄名") or code[len(US_PREFIX):], market,
                                          cell(row, "セクター") or "-", cell(row, "サブ業種") or "-")
    return result


def load_user_symbols(path: Path | None = None) -> UserSymbols:
    """追加銘柄のファイルを読む。ファイルがない・読めないときも止めない(空の symbols と、error に理由)。"""
    path = path or USER_SYMBOLS_PATH
    if not path.exists():
        return UserSymbols()
    try:
        text, _ = _decode(path.read_bytes())
    except (OSError, UnicodeDecodeError) as e:
        return UserSymbols(exists=True, error=f"読めません: {e}")
    return parse_user_symbols(text)


def _row(symbol: UserSymbol) -> list[str]:
    return [symbol.code[len(US_PREFIX):], symbol.name, symbol.market,
            "" if symbol.sector == "-" else symbol.sector, "" if symbol.sub == "-" else symbol.sub]


def ensure_file(path: Path | None = None) -> bool:
    """ファイルがなければ雛形を作る。作ったら True。書けないときは OSError。"""
    path = path or USER_SYMBOLS_PATH
    if path.exists():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:  # utf-8-sig: Excel で開いても文字化けしない
        writer = csv.writer(f)
        writer.writerow(COLUMNS)
        writer.writerows(_row(s) for s in TEMPLATE_ROWS)
    return True


def append_user_symbols(symbols: list[UserSymbol], path: Path | None = None) -> list[UserSymbol]:
    """追加銘柄をファイルの最後に足す(ファイルがなければ雛形を作ってから)。足したもの(登録済みは除く)を返す。

    ファイルの文字コード(UTF-8・Shift_JIS)はそのまま、行を足すだけ(手で書いた行や列はさわらない)。
    書けないときは OSError。
    """
    path = path or USER_SYMBOLS_PATH
    ensure_file(path)
    data = path.read_bytes()
    text, encoding = _decode(data)
    present = parse_user_symbols(text).symbols
    new = [s for s in dict((s.code, s) for s in symbols).values() if s.code not in present]
    if not new:
        return []
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n")
    writer.writerows(_row(s) for s in new)
    prefix = "" if not text or text.endswith(("\n", "\r")) else "\r\n"
    with open(path, "ab") as f:
        f.write((prefix + out.getvalue()).encode(encoding))
    return new


# 米国の取引所(yfinance の exchange)。OTC(PNK など)は足さない
US_EXCHANGES = {"NMS", "NGM", "NCM", "NAS", "NYQ", "NYS", "ASE", "PCX", "BTS", "CBO"}


def lookup_us_ticker(code: str) -> UserSymbol | None:
    """Yahoo で米国のティッカーを調べ、米国の取引所の株式・ETF なら追加銘柄の形にする。なければ None。

    区分は株式なら米国株、ETF なら米国ETF(ADR かどうかは分からないので、必要ならファイルで ADR に直す)。
    通信の失敗なども None(調べられなかった銘柄は、取り込めない行として残る)。数秒かかる。
    """
    import yfinance as yf  # 調べるときだけ読む
    try:
        info = yf.Ticker(code[len(US_PREFIX):]).info or {}
    except Exception:  # noqa: BLE001  通信の失敗・見つからないなど
        return None
    kind, exchange = info.get("quoteType"), info.get("exchange")
    if kind not in ("EQUITY", "ETF") or exchange not in US_EXCHANGES:
        return None
    name = info.get("longName") or info.get("shortName") or code[len(US_PREFIX):]
    return UserSymbol(code, str(name), US_ETF_MARKET if kind == "ETF" else US_STOCK_MARKET)


def _self_test() -> None:
    import tempfile
    text = ("コード,銘柄名,区分\n"
            "ANT,\"Anthropic, PBC\",\n"
            "u_tsm,TSM,adr\n"
            "SOXL,,ETF\n"
            "^GSPC,S&P,\n"
            "brk.b,Berkshire,株\n"
            "ANT,dup,\n"
            "XYZ,,債券\n"
            "\n"
            "1 2,bad,\n")
    user = parse_user_symbols(text)
    assert list(user.symbols) == ["U_ANT", "U_TSM", "U_SOXL", "U_BRK-B", "U_XYZ"], user.symbols
    assert user.symbols["U_ANT"].name == "Anthropic, PBC" and user.symbols["U_ANT"].market == US_STOCK_MARKET
    assert user.symbols["U_TSM"].market == US_ADR_MARKET and user.symbols["U_SOXL"].market == US_ETF_MARKET
    assert user.symbols["U_SOXL"].name == "SOXL" and user.symbols["U_XYZ"].market == US_STOCK_MARKET
    assert len(user.problems) == 4, user.problems  # ^GSPC・重複・区分・形
    assert parse_user_symbols("名前,区分\nA,B\n").error
    assert load_user_symbols(Path(tempfile.gettempdir()) / "torecan_no_such_file.csv").symbols == {}
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "user_symbols.csv"
        assert ensure_file(path) and not ensure_file(path)
        loaded = load_user_symbols(path)
        assert list(loaded.symbols) == [s.code for s in TEMPLATE_ROWS] and not loaded.problems
        added = append_user_symbols([UserSymbol("U_ANT", "x"), UserSymbol("U_NEW", "New Co")], path)
        assert [s.code for s in added] == ["U_NEW"]
        assert list(load_user_symbols(path).symbols)[-1] == "U_NEW"
        # Shift_JIS で保存したファイル(Excel)にも、同じ文字コードで足す
        sjis = Path(directory) / "sjis.csv"
        sjis.write_bytes("コード,銘柄名,区分\nANT,アンソロピック,米国株".encode("cp932"))
        append_user_symbols([UserSymbol("U_ABC", "エービーシー")], sjis)
        again = load_user_symbols(sjis)
        assert again.symbols["U_ANT"].name == "アンソロピック" and again.symbols["U_ABC"].name == "エービーシー"
        broken = Path(directory) / "broken.csv"
        broken.write_bytes(b"\xff\xfe\x00garbage")
        assert load_user_symbols(broken).symbols == {}
    print("core_user_symbols: すべての確認に通りました。")


if __name__ == "__main__":
    import sys
    if sys.argv[1:] == ["--test"]:
        _self_test()
    else:
        result = load_user_symbols()
        print(f"{USER_SYMBOLS_PATH}: " + ("ありません" if not result.exists else f"{len(result.symbols)} 銘柄"))
        for problem in [result.error, *result.problems]:
            if problem:
                print(f"  {problem}")

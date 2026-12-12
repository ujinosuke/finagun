"""yfinance で銘柄の日足データ(OHLCV)を取得し、CSV に保存する。

listed_stocks フォルダの最新の銘柄一覧 CSV(例: T2610.csv)に載っている全銘柄(PRO Market を除く)について、
2016年1月以降の日足データを stock_database フォルダに保存する。
保存先のファイル名は、例えば 1234.T なら T1234.csv となる。
既にデータがある銘柄は、保存済みの最終日以降の更新分だけを取得して、ファイルの末尾に追記する。

速く取得するため、複数の銘柄をまとめて(BATCH_SIZE 銘柄ずつ)yfinance に問い合わせる。

ToreCan.py(ホーム画面)からも、別スレッドで実行する(進み具合の通知と中止ができる)。
同じ CSV に 2 か所から書き込まないよう、実行中はルートに gather.lock を置き、同時には実行しない。

米国株・米国指数(core_markets.py)も同じ流れで取得する。銘柄キーは U_AAPL・U_GSPC の形で、
保存先は stock_database/U_AAPL.csv。対象は米国の銘柄一覧(U2612.csv など。core_listup_us.py で作る)。
当日の足が確定したかは、市場ごとの時刻(東証は日本時間、米国は東部時間)で判定する。

使い方:
    python core_gather.py              # 東証の銘柄一覧の全銘柄を取得・更新
    python core_gather.py --us         # 米国の銘柄一覧の全銘柄(S&P 500・Nasdaq-100・主な指数)を取得・更新
    python core_gather.py 7203 6758    # 指定した銘柄だけを取得・更新
    python core_gather.py U_AAPL ^GSPC # 米国の銘柄は U_ + ティッカー、指数は ^ 付きでも指定できる
    python core_gather.py --rates      # 日米の国債の利回り(R_US10Y・R_JP10Y など)を取得・更新
    python core_gather.py --fx         # FX のペアの一覧(F2612.csv など)の全ペアを取得・更新
    python core_gather.py --commodities # コモディティ(金・原油などの先物 19 本)を取得・更新
    python core_gather.py --crypto     # 暗号通貨の一覧(K2612.csv など)の全組み合わせを取得・更新

金利(国債の利回り。core_markets.py の「金利」)も同じ CSV の形で保存する(Close に利回り %)。
米国債(R_US...)は yfinance の金利指数(^TNX など)をここで取り、日本国債(R_JP...)は core_rates.py が
財務省の国債金利情報から取る(gather に渡せば振り分ける)。

FX(通貨ペア。F_USDJPY の形。core_markets.py)も同じ流れで取る。対象はペアの一覧(F2612.csv など。
core_listup_fx.py で作る)。日付はロンドンの日付で、当日の足は日付が変わるまで保存しない。週末の足は保存しない。

コモディティ(C_GC の形。決まった表 core_markets.COMMODITIES)と暗号通貨(K_BTCJPY の形。一覧は K2612.csv など。
core_listup_crypto.py で作る)も同じ流れで取る。暗号通貨は UTC の日付で、週末の足もある。UTC の当日の足は保存しない。
取得の開始日は市場ごと(暗号通貨はコインごとにある分だけ。core_markets.Market.start)。
"""

import logging
import sys
import threading
import time
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import yfinance as yf

try:  # 古い yfinance(0.2 系)は、取得できなかった銘柄のエラーを shared._ERRORS に残す
    import yfinance.shared as yf_shared
except ImportError:
    yf_shared = None

from core_markets import (
    COMMODITY, CRYPTO, FX, JP, RATE_JP, RATE_MARKETS, SYNTHETICS, US, Market, code_of_csv, csv_name, csv_pattern, display_code,
    is_synthetic, market_codes, market_of, parse_code, session_of, yahoo_ticker,
)
from core_settings import APP_DIR, acquire_lock, data_root, release_lock

# BASE_DIR は保存ファイル(asset.json など)を置くプログラムのフォルダ。
# 株価データ・銘柄一覧のフォルダは、全体設定(settings.json)のデータフォルダの中(既定はプログラムのフォルダ)
BASE_DIR = APP_DIR
LISTED_STOCKS_DIR = data_root() / "listed_stocks"
STOCK_DATABASE_DIR = data_root() / "stock_database"

START_DATE = "2016-01-01"
COLUMNS = ["Open", "High", "Low", "Close", "Volume"]
PRICE_COLUMNS = ["Open", "High", "Low", "Close"]
JST = JP.timezone
# この時刻(日本時間)より前は、当日の足が未確定とみなして保存しない(市場ごとの値は core_markets.py)
MARKET_DATA_READY_HOUR = JP.ready_hour
# 1 回にまとめて問い合わせる銘柄数
BATCH_SIZE = 100
# Yahoo への連続アクセスを避けるための、まとめた問い合わせの間の待ち時間(秒)
BATCH_INTERVAL = 1.0
# 失敗した銘柄をもう一度試す前の待ち時間(秒)。一時的なエラーやアクセス制限に備える
RETRY_WAIT = 30
# データ更新の実行中に置くロックファイル(同時に 2 か所から更新しないため)
GATHER_LOCK = APP_DIR / "gather.lock"
# 金利がこれより大きい日は、10 倍の表記とみなして 1/10 にする(%)
RATE_SCALE_LIMIT = 20.0
# 取得しない市場。PRO Market はプロ投資家向けで個人は通常売買できず、Yahoo にデータがない銘柄も多い
EXCLUDED_MARKETS = {"PRO Market"}

class _ErrorCollector(logging.Handler):
    """yfinance が出すエラーを、画面に出さずに集める(失敗の理由として結果に出すため)。

    yfinance 1.x は、取得できなかった銘柄を "['7203.T', '6758.T']: 理由" の形でログに出す。
    通信の失敗は "possibly delisted" としか出ないことがあり、本当の原因は銘柄名のない警告
    ("Cookie/crumb fetch failed (ConnectionError)" など)に出るので、警告も集める。
    """

    def __init__(self):
        super().__init__(level=logging.WARNING)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.messages.append(record.getMessage())
        except Exception:  # noqa: BLE001  ログの組み立てに失敗しても、取得は続ける
            pass

    def reasons(self, tickers: list[str]) -> dict[str, str]:
        """集めたエラーから、ティッカー -> 理由 を作る。

        どの銘柄か書いていないエラー・警告(通信の失敗など)は、全銘柄の理由の前に付ける。
        """
        found: dict[str, str] = {}
        general: list[str] = []
        for message in self.messages:
            head, sep, reason = message.partition("]: ")
            if sep and head.lstrip().startswith("["):
                for ticker in tickers:
                    if f"'{ticker}'" in head:
                        found[ticker] = reason
            elif message.strip() and "Failed download" not in message and not message.lstrip().startswith("$"):
                # "$7203.T: ..." は 1 銘柄ごとのエラー(同じ内容が上の形でも出る)なので、全銘柄には広げない
                general.append(message)
        if general:  # 通信のエラー(SSL など)は銘柄名なしで出ることがある
            for ticker in tickers:
                found[ticker] = general[-1] + (f" / {found[ticker]}" if ticker in found else "")
        return found


# 取得できなかった銘柄について yfinance が出すエラー表示を抑え、理由として集める(結果はこのプログラムで表示する)
_yf_errors = _ErrorCollector()
_yf_logger = logging.getLogger("yfinance")
_yf_logger.setLevel(logging.WARNING)
_yf_logger.propagate = False
_yf_logger.addHandler(_yf_errors)


def latest_listed_stocks_csv(market: Market = JP) -> Path:
    """listed_stocks フォルダで一番新しい年月の銘柄一覧 CSV を返す(東証は T2610.csv、米国は U2612.csv など)。"""
    csv_files = sorted(LISTED_STOCKS_DIR.glob(f"{market.listed_letter}[0-9][0-9][0-9][0-9].csv"))
    if not csv_files:
        how = {US: "python core_listup_us.py を実行してください", FX: "python core_listup_fx.py を実行してください",
               CRYPTO: "python core_listup_crypto.py を実行してください"}.get(market, "JPX の data_j.xlsx を置いてください")
        raise FileNotFoundError(f"{market.name}の銘柄一覧の CSV がありません: {LISTED_STOCKS_DIR}({how})")
    return csv_files[-1]


def listed_codes(listed_csv: Path) -> list[str]:
    """銘柄一覧 CSV に載っている銘柄のコードを返す(EXCLUDED_MARKETS の市場は除く)。"""
    df = pd.read_csv(listed_csv, dtype=str, encoding="utf-8-sig")
    df = df[~df["市場・商品区分"].isin(EXCLUDED_MARKETS)]
    return df["コード"].dropna().tolist()


def resolve_code(text: str) -> str:
    """入力された銘柄を銘柄キーにする(core_markets.parse_code)。

    "AAPL" のように U_ を付けずに入れたティッカーは、東証にその CSV がなく米国にあれば、米国の銘柄とみなす。
    "US10Y" のように R_ を付けずに入れた金利、"USDJPY" のように F_ を付けずに入れた FX、"GC" のように C_ を付けずに
    入れたコモディティ、"BTCJPY" のように K_ を付けずに入れた暗号通貨も、その CSV があればそのキーにする。
    探す順は 東証 → 米国 → 金利 → FX → コモディティ → 暗号通貨("CL" は米国の Colgate-Palmolive。WTI原油は CL=F・C_CL)。
    """
    code = parse_code(text)
    if code and not csv_path_for(code).exists():
        for prefix in ("U_", "R_", "F_", "C_", "K_"):
            other = parse_code(f"{prefix}{code}")
            if csv_path_for(other).exists():
                return other
    return code


def rate_codes() -> list[str]:
    """日米の国債の利回りのキー(米国債・日本国債。core_markets の US_RATES・JP_RATES)。"""
    return [code for market in RATE_MARKETS for code in market_codes(market)]


def commodity_codes() -> list[str]:
    """コモディティのキー(core_markets.COMMODITIES)。"""
    return market_codes(COMMODITY)


def csv_path_for(code: str) -> Path:
    """銘柄の株価 CSV("7203" -> T7203.csv、"U_AAPL" -> U_AAPL.csv)。"""
    return STOCK_DATABASE_DIR / csv_name(code)


def load_saved(csv_path: Path) -> pd.DataFrame | None:
    """保存済みの日足データ全体を読み込む(チャート表示などで使う)。"""
    if not csv_path.exists():
        return None
    df = pd.read_csv(csv_path, index_col="Date", parse_dates=["Date"])
    return df if not df.empty else None


def load_last_row(csv_path: Path) -> pd.Series | None:
    """保存済みデータの最終行だけを読み込む。ファイル全体を読まないので速い。"""
    if not csv_path.exists():
        return None
    with open(csv_path, "rb") as f:
        f.seek(0, 2)
        f.seek(max(f.tell() - 1024, 0))
        lines = f.read().decode("utf-8").splitlines()
    fields = lines[-1].split(",") if lines else []
    if len(fields) != len(COLUMNS) + 1 or fields[0] == "Date":
        return None  # 見出ししかない、または壊れている
    values = [float(v) for v in fields[1:]]
    return pd.Series(values, index=COLUMNS, name=pd.Timestamp(fields[0]))


def clean(raw: pd.DataFrame, market: Market = JP, session: tuple[ZoneInfo, int] | None = None) -> pd.DataFrame:
    """yfinance から受け取った 1 銘柄分のデータを、保存する形に整える。

    日付は取引所の時間帯の日付(yfinance が取引所の時間帯で返すので、時間帯を外すだけ)。
    指数は出来高がない(NaN・0)ことがあるので、0 として保存する。
    session: 当日の足が確定したかの判定に使う (時間帯、ready_hour)。なければ市場の値
    (香港・東証の指数は取引所の値。core_markets.session_of)。
    """
    df = raw[COLUMNS].dropna(subset=["Close"]).copy()
    if df.index.tz is not None:
        df.index = df.index.tz_localize(None)
    df.index = df.index.normalize()
    df.index.name = "Date"
    # 1467.4000244140625 のような浮動小数点の誤差を丸める。
    # FX は 1.0813150405883789 のような値で、表示に小数 5 桁を使うので 6 桁まで残す(core_markets.price_digits)。
    # 暗号通貨は DOGE/USD 0.04895 のように安いものがあるので 8 桁まで残す
    df[PRICE_COLUMNS] = df[PRICE_COLUMNS].round({"fx": 6, "crypto": 8}.get(market.kind, 4))
    df["Volume"] = df["Volume"].fillna(0).round().astype("int64")
    if market.kind == "rate":
        # 金利指数は 10 倍の表記(42.5 = 4.25%)で返ることがあるので、% にそろえる(20% を超える利回りはないとみなす)
        scaled = df["Close"] > RATE_SCALE_LIMIT
        df.loc[scaled, PRICE_COLUMNS] = (df.loc[scaled, PRICE_COLUMNS] / 10).round(4)
    if market.kind == "fx":
        df = df[df.index.dayofweek < 5]  # 週末(土・日)の足は作らない(FX の週は月曜の朝から土曜の朝まで)

    # 取引時間中や引け直後は当日の足が未確定なので除く(取引所の時刻で判定する)
    timezone, ready_hour = session or (market.timezone, market.ready_hour)
    now = datetime.now(timezone)
    if now.hour < ready_hour:
        df = df[df.index.date < now.date()]
    return df


def short_reason(message: object) -> str:
    """yfinance のエラーを、画面に出せる長さの 1 行にする。"""
    text = " ".join(str(message).split())
    return text if len(text) <= 120 else text[:117] + "..."


def download(codes: list[str], start: str) -> tuple[dict[str, pd.DataFrame], dict[str, str]]:
    """複数の銘柄の start 以降の日足を、まとめて取得する。取得できない銘柄は空の DataFrame。

    戻り値は (コード -> 日足, コード -> 取得できなかった理由)。理由は yfinance が記録したエラーで、
    通信の失敗(SSL・アクセス制限など)を見分けるのに使う(エラー表示は抑えているため)。

    auto_adjust=False にして、配当で過去の値が変わらない株価を使う
    (株式分割は Yahoo 側で過去分も調整される)。
    """
    tickers = [yahoo_ticker(code) for code in codes]
    _yf_errors.messages.clear()
    raw = yf.download(
        tickers, start=start, auto_adjust=False, actions=False,
        group_by="ticker", progress=False, threads=True,
    )
    # 取得できなかった銘柄の理由。新しい yfinance はログから、古い yfinance は shared._ERRORS から
    errors = _yf_errors.reasons(tickers)
    if yf_shared is not None:
        errors.update(getattr(yf_shared, "_ERRORS", None) or {})
    reasons = {code: short_reason(errors[ticker]) for code, ticker in zip(codes, tickers) if ticker in errors}
    available = set(raw.columns.get_level_values(0)) if not raw.empty else set()
    frames = {
        code: clean(raw[ticker], market_of(code), session_of(code)) if ticker in available
        else pd.DataFrame(columns=COLUMNS)
        for code, ticker in zip(codes, tickers)
    }
    return frames, reasons


def same_prices(a: pd.Series, b: pd.Series) -> bool:
    return all(abs(a[c] - b[c]) <= max(abs(a[c]), 1) * 1e-6 for c in COLUMNS)


def in_batches(codes: list[str]):
    for i in range(0, len(codes), BATCH_SIZE):
        yield codes[i: i + BATCH_SIZE]


class GatherCancelled(Exception):
    """データ更新が中止された。"""


class GatherBusy(Exception):
    """別の画面(ホームやコマンドライン)でデータ更新を実行中。"""


class Gatherer:
    """銘柄の取得・更新をまとめて行い、結果を記録する。

    on_progress を渡すと、まとめた問い合わせのたびに (処理済みの銘柄数, 全体の銘柄数) を渡して呼ぶ
    (渡さなければ、今までどおり進み具合を表示する)。cancel が立っていたら、次の問い合わせの前で止める
    (GatherCancelled)。問い合わせの切れ目で止めるので、CSV の書き込みの途中では止まらない。
    """

    def __init__(self, on_progress: Callable[[int, int], None] | None = None,
                 cancel: threading.Event | None = None, total: int = 0):
        self.results: dict[str, str] = {}  # コード -> 結果のメッセージ
        self.reasons: dict[str, str] = {}  # コード -> 取得できなかった理由(yfinance のエラー。あるときだけ)
        self.requests = 0
        self.on_progress = on_progress
        self.cancel = cancel
        self.total = total

    def check_cancel(self) -> None:
        if self.cancel is not None and self.cancel.is_set():
            raise GatherCancelled()

    def _download(self, codes: list[str], start: str) -> dict[str, pd.DataFrame]:
        self.check_cancel()
        if self.requests:
            time.sleep(BATCH_INTERVAL)
        self.requests += 1
        frames, reasons = download(codes, start)
        for code in codes:  # 取り直した銘柄の古い理由は消す
            self.reasons.pop(code, None)
        self.reasons.update(reasons)
        return frames

    def _fail(self, code: str, message: str) -> None:
        """取得の失敗を記録する。yfinance のエラーがあれば、理由として添える。"""
        reason = self.reasons.get(code)
        self.results[code] = f"[失敗] {message}" + (f"({reason})" if reason else "")

    def fetch_full(self, codes: list[str], reason: str = "新規") -> None:
        """全期間を取得して、ファイルを作る(上書きする)。開始日は市場ごと(core_markets.Market.start)。"""
        by_start = defaultdict(list)
        for code in codes:
            by_start[market_of(code).start or START_DATE].append(code)
        for start, start_codes in by_start.items():
            self._fetch_full(start_codes, start, reason)

    def _fetch_full(self, codes: list[str], start: str, reason: str) -> None:
        for batch in in_batches(codes):
            for code, df in self._download(batch, start).items():
                if df.empty:
                    self._fail(code, "データを取得できません")
                    continue
                df.to_csv(csv_path_for(code))
                self.results[code] = (
                    f"[{reason}] {len(df)} 日分 ({df.index[0]:%Y-%m-%d} - {df.index[-1]:%Y-%m-%d})"
                )
            self._progress()

    def update(self, last_rows: dict[str, pd.Series]) -> None:
        """保存済みの銘柄に、最終日より後の分を追記する。"""
        # 最終日が同じ銘柄どうしを、まとめて問い合わせる
        by_last_date = defaultdict(list)
        for code, last in last_rows.items():
            by_last_date[last.name].append(code)

        refetch = []
        for last_date, codes in sorted(by_last_date.items()):
            for batch in in_batches(codes):
                # 保存済みの最終日から取得し、その日の値が一致するか確かめる
                for code, new in self._download(batch, f"{last_date:%Y-%m-%d}").items():
                    if new.empty or last_date not in new.index:
                        self._fail(code, "更新データを取得できません")
                    elif not same_prices(last_rows[code], new.loc[last_date]):
                        # 株式分割などで過去の値が変わったので、後で全期間を取り直す
                        refetch.append(code)
                    else:
                        added = new[new.index > last_date]
                        if added.empty:
                            self.results[code] = "[最新] 更新分はありません"
                        else:
                            added.to_csv(csv_path_for(code), mode="a", header=False)
                            self.results[code] = f"[更新] {len(added)} 日分を追加 (- {added.index[-1]:%Y-%m-%d})"
                self._progress()

        if refetch:
            self.fetch_full(refetch, reason="再取得")

    def _progress(self) -> None:
        if self.on_progress is not None:
            self.on_progress(len(self.results), self.total)
        else:
            print(f"  ... {len(self.results)} 銘柄 処理済み", flush=True)

    def failed(self) -> list[str]:
        return [code for code, message in self.results.items() if message.startswith("[失敗]")]

    def failure_reasons(self) -> list[tuple[str, int]]:
        """失敗した銘柄の理由と銘柄数を、多い順に返す(理由のわかった銘柄だけ)。"""
        counts = Counter(self.reasons[code] for code in self.failed() if code in self.reasons)
        return counts.most_common()


def gather(codes: list[str], on_progress: Callable[[int, int], None] | None = None,
           cancel: threading.Event | None = None, lock: bool = True) -> Gatherer:
    """銘柄を取得・更新する。失敗した銘柄は、少し待ってからもう一度だけ試す。

    別の画面で実行中なら GatherBusy、中止されたら GatherCancelled を投げる。
    lock=False は、呼び出し側が GATHER_LOCK を持っているとき(core_update.py が何回かに分けて呼ぶ)。
    """
    if not lock:
        return _gather(codes, Gatherer(on_progress, cancel, len(codes)))
    if not acquire_lock(GATHER_LOCK):
        raise GatherBusy("別の画面(ホームやコマンドライン)でデータ更新を実行中です")
    try:
        return _gather(codes, Gatherer(on_progress, cancel, len(codes)))
    finally:
        release_lock(GATHER_LOCK)


def build_synthetic(code: str) -> str:
    """合成の指標(core_markets.SYNTHETICS)の CSV を、保存済みの 2 つの株価 CSV から作り直す。結果のメッセージを返す。

    始値・高値・安値・終値をそれぞれ 分子 ÷ 分母 で計算し、両方に値がある日だけを残す(欠けた日は作らない)。
    割った値では高値・安値の大小が入れ替わることがあるので、4 つの値の最大・最小を高値・安値にする。出来高は 0。
    毎回全期間を作り直す(どちらかの過去の値が取り直されても合う)。
    """
    numerator, denominator = SYNTHETICS[code][:2]
    sources = {source: load_saved(csv_path_for(source)) for source in (numerator, denominator)}
    missing = [display_code(source) for source, df in sources.items() if df is None]
    if missing:
        return f"[失敗] 元の株価データがありません({'・'.join(missing)})"
    a, b = sources[numerator], sources[denominator]
    dates = a.index.intersection(b.index)
    ratio = a.loc[dates, PRICE_COLUMNS] / b.loc[dates, PRICE_COLUMNS]
    ratio = ratio.replace([float("inf"), float("-inf")], float("nan")).dropna()
    if ratio.empty:
        return "[失敗] 両方に値がある日がありません"
    df = pd.DataFrame(index=ratio.index)
    df["Open"], df["Close"] = ratio["Open"], ratio["Close"]
    df["High"], df["Low"] = ratio.max(axis=1), ratio.min(axis=1)
    df = df[PRICE_COLUMNS].round(4)
    df["Volume"] = 0
    df.index.name = "Date"
    path = csv_path_for(code)
    previous = load_last_row(path)
    df.to_csv(path)
    if previous is not None and previous.name == df.index[-1] and same_prices(previous, df.iloc[-1]):
        return "[最新] 更新分はありません"
    return f"[合成] {len(df)} 日分 ({df.index[0]:%Y-%m-%d} - {df.index[-1]:%Y-%m-%d})"


def _gather(codes: list[str], gatherer: Gatherer) -> Gatherer:
    # 合成の指標(日経平均 ドル建て)は Yahoo から取らず、ほかの銘柄を取り終えたあとで保存済みの CSV から作る
    synthetics = [code for code in codes if is_synthetic(code)]
    codes = [code for code in codes if code not in synthetics]
    _gather_prices(codes, gatherer)
    for code in synthetics:
        gatherer.check_cancel()
        try:
            gatherer.results[code] = build_synthetic(code)
        except (OSError, ValueError, KeyError) as e:
            gatherer.results[code] = f"[失敗] 合成できません({short_reason(e)})"
        gatherer._progress()
    return gatherer


def _gather_prices(codes: list[str], gatherer: Gatherer) -> Gatherer:
    # 日本国債の利回りは yfinance にないので、財務省の CSV から取る(core_rates.py。全年限まとめて 1 回)
    jp_rates = [code for code in codes if market_of(code) is RATE_JP]
    if jp_rates:
        import core_rates  # core_rates は core_gather を読み込むので、ここで読み込む
        gatherer.check_cancel()
        gatherer.results.update(core_rates.update_jp_rates(jp_rates))
        gatherer._progress()
        codes = [code for code in codes if code not in jp_rates]
    for attempt in range(2):
        last_rows = {code: load_last_row(csv_path_for(code)) for code in codes}
        new_codes = [code for code, last in last_rows.items() if last is None]
        existing = {code: last for code, last in last_rows.items() if last is not None}
        gatherer.fetch_full(new_codes)
        gatherer.update(existing)

        codes = [code for code in gatherer.failed() if code not in jp_rates]  # 財務省の分は取り直さない
        if not codes or attempt == 1:
            break
        if gatherer.on_progress is None:
            print(f"{len(codes)} 銘柄が失敗したので、{RETRY_WAIT} 秒後にもう一度試します")
        # 待っている間も中止が効くよう、少しずつ待つ
        for _ in range(int(RETRY_WAIT / 0.5)):
            gatherer.check_cancel()
            time.sleep(0.5)
    return gatherer


# ---- データの状態(ToreCan のホーム画面で表示する) ----

@dataclass(frozen=True)
class DataStatus:
    """保存済みの株価データと銘柄一覧の状態。"""
    files: int                 # 収録銘柄数(stock_database の T*.csv の数)
    latest: str | None         # 一番多くの銘柄がそろっている最終日("市場の最終日"とみなす)
    behind: int                # 最終日が latest より古い銘柄数(売買停止・上場廃止・取得失敗など)
    expected: str              # 本来そろっているはずの最終日(expected_last_day)
    listed_name: str | None    # 最新の銘柄一覧(例 "T2610")
    listed_missing: int        # 銘柄一覧にあるのに CSV がない銘柄数

    @property
    def up_to_date(self) -> bool:
        return self.latest is not None and self.latest >= self.expected


def expected_last_day(now: datetime | None = None, market: Market = JP) -> str:
    """データがそろっているはずの最終日。取引所の時刻で ready_hour 時より前なら前の平日まで。

    祝日は考えない(祝日の翌日などは「更新が必要」と出ることがあるが、更新しても「更新分なし」になるだけ)。
    週末も取引する市場(暗号通貨)は、週末も飛ばさない(UTC の前の日まであれば最新)。
    """
    now = (now or datetime.now(market.timezone)).astimezone(market.timezone)
    day = now.date() - timedelta(days=1 if now.hour < market.ready_hour else 0)
    if market.weekends:
        return day.isoformat()
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    for _ in range(market.lag_days):  # 公表の遅れ(日本国債の利回りは翌営業日に出ることが多い)
        day -= timedelta(days=1)
        while day.weekday() >= 5:
            day -= timedelta(days=1)
    return day.isoformat()


def listed_month(name: str) -> tuple[int, int] | None:
    """銘柄一覧の名前 "T2610" -> (2026, 10)。"""
    try:
        return 2000 + int(name[1:3]), int(name[3:5])
    except (ValueError, IndexError):
        return None


def data_status(now: datetime | None = None, market: Market = JP) -> DataStatus:
    """株価データの最終日・銘柄数と、銘柄一覧の状態を、市場ごとに調べる(各 CSV の末尾だけを読む。数秒かかる)。"""
    paths = sorted(STOCK_DATABASE_DIR.glob(csv_pattern(market))) if STOCK_DATABASE_DIR.is_dir() else []
    last_days = Counter()
    for path in paths:
        try:
            last = load_last_row(path)
        except (OSError, ValueError, UnicodeDecodeError):
            last = None
        last_days[f"{last.name:%Y-%m-%d}" if last is not None else ""] += 1
    dated = {day: n for day, n in last_days.items() if day}
    latest = max(dated, key=lambda day: (dated[day], day)) if dated else None
    behind = sum(n for day, n in last_days.items() if latest is None or day < latest)
    saved = {code_of_csv(p.stem) for p in paths}
    if not market.listed_letter:  # 金利・コモディティは銘柄一覧がなく、キーが決まっている(core_markets)
        return DataStatus(len(paths), latest, behind, expected_last_day(now, market), None,
                          sum(1 for code in market_codes(market) if code not in saved))
    try:
        listed_csv = latest_listed_stocks_csv(market)
        missing = sum(1 for code in listed_codes(listed_csv) if code not in saved)
        name = listed_csv.stem
    except (FileNotFoundError, OSError, KeyError):
        name, missing = None, 0
    return DataStatus(len(paths), latest, behind, expected_last_day(now, market), name, missing)


def main() -> int:
    STOCK_DATABASE_DIR.mkdir(exist_ok=True)

    args = sys.argv[1:]
    if args == ["--rates"]:
        codes = rate_codes()
        print(f"日米の国債の利回り {len(codes)} 本を取得します")
    elif args == ["--fx"]:
        listed_csv = latest_listed_stocks_csv(FX)
        codes = listed_codes(listed_csv)
        print(f"{listed_csv.name} に載っている {len(codes)} ペア(FX)を取得します")
    elif args == ["--commodities"]:
        codes = commodity_codes()
        print(f"コモディティ {len(codes)} 本を取得します")
    elif args == ["--crypto"]:
        listed_csv = latest_listed_stocks_csv(CRYPTO)
        codes = listed_codes(listed_csv)
        print(f"{listed_csv.name} に載っている {len(codes)} 銘柄(暗号通貨)を取得します")
    elif args and args != ["--us"]:
        codes = [parse_code(code) for code in args]
    elif args == ["--us"]:
        listed_csv = latest_listed_stocks_csv(US)
        codes = listed_codes(listed_csv)
        print(f"{listed_csv.name} に載っている {len(codes)} 銘柄(米国)を取得します")
    else:
        # listed_stocks に新しい月の data_j.xlsx が置かれていれば、先に銘柄一覧の CSV を作る
        import core_listup_stocks
        for result in core_listup_stocks.update_listed():
            print(result.message())
        listed_csv = latest_listed_stocks_csv()
        codes = listed_codes(listed_csv)
        print(f"{listed_csv.name} に載っている {len(codes)} 銘柄を取得します")

    started = time.time()
    try:
        gatherer = gather(codes)
    except GatherBusy as e:
        print(e)
        return 2
    elapsed = time.time() - started

    # 結果: 銘柄数が少なければ 1 銘柄ずつ、多ければ種類ごとの件数を表示する
    if len(codes) <= 20:
        for code in codes:
            print(f"{display_code(code)}: {gatherer.results[code]}")
    counts = defaultdict(int)
    for message in gatherer.results.values():
        counts[message.split("]")[0] + "]"] += 1
    print("結果: " + "、".join(f"{kind} {n} 銘柄" for kind, n in counts.items()) + f"(所要 {elapsed:.0f} 秒)")

    failed = gatherer.failed()
    if failed:
        print("失敗した銘柄: " + " ".join(failed))
        for reason, n in gatherer.failure_reasons()[:3]:
            print(f"  理由({n} 銘柄): {reason}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

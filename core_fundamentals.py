"""会社指標の材料(決算・株式数・配当など)の保存と、指標(PER・PBR・EV/EBITDA など)の計算。GUI を含まない部分。

計画は pico_doc の fundamentals-store-plan.md、指示は pico_26121200_fundamentals_store_implementation.md(Phase 1)を参照。

保存先と形式
    fundamentals_database/(データフォルダの中。stock_database と並ぶ)に、1 銘柄 1 ファイルの YAML で保存する(例: 7203.yaml)。
    年次の決算(annual。古い順)は 2 層で持つ。
        raw          yfinance の income_stmt・balance_sheet・cashflow で取れた行を全部そのまま(円単位。値のない行は持たない)
        normalized   計算に使う項目だけ名前をそろえたもの(NORMALIZED_ITEMS。取れなければ null)
    quarterly は置き場だけ(今は取得しない)。snapshot は info から取った直近値(発行済株式数・1 株配当・Yahoo の指標)。
    取得できなかった銘柄も error に理由を入れて保存する(前に取れていた決算・直近値は残す)。全体は止めない。
    東証と米国の株式(U_AAPL.yaml など。通貨は USD)が対象。指数・金利・FX・コモディティ・暗号通貨のキーは
    「対象外」として取りに行かない(supported)。米国株の行の名前も東証と同じ(Total Revenue はなく Operating Revenue)。

正規化の行(先にあるものを使う。yfinance の実データで確かめて決めた)
    revenue                売上高      Total Revenue → Operating Revenue(東証の銘柄は Total Revenue がないことが多い)
    operating_income       営業利益    Operating Income(EBIT で代用しない)
    net_income             純利益      Net Income → Net Income Common Stockholders(親会社株主に帰属する純利益)
    equity                 自己資本    Stockholders Equity → Common Stock Equity
    total_assets           総資産      Total Assets
    interest_bearing_debt  有利子負債  Long Term Debt + Current Debt(借入金 + 社債。リース負債を含まない)。
                                       どちらもなければ Total Debt − Capital Lease Obligations
                                       (Yahoo の Total Debt はリース負債を含むので、そのままは使わない)
    cash                   現金等      Cash And Cash Equivalents + Other Short Term Investments
                                       (なければ Cash Cash Equivalents And Short Term Investments)
    depreciation           減価償却費  Depreciation And Amortization → Depreciation Amortization Depletion
                                       → Depreciation(cashflow)→ Reconciled Depreciation(income_stmt)
    shares                 株式数      Ordinary Shares Number(自己株式を除く)→ Share Issued − Treasury Shares Number
                                       (0 以下は取れなかったとみなす。BRK-B は 0 になっている)

指標(metrics)
    source="local"(その場計算)は、保存した材料と、呼び出し側が渡す株価(日足 CSV の最新の終値など)から計算する。
    このモジュールは株価データを読まない。どの期の決算も、直近の期(annual の最後)を使う。
        EPS = 純利益 ÷ その期の株式数、BPS = 自己資本 ÷ その期の株式数(期の株式数がなければ snapshot の発行済株式数)
        PER = 株価 ÷ EPS(EPS が 0 以下なら None)
        平均 EPS PER = 株価 ÷ 直近 3 期の EPS の平均(3 期そろわない、または平均が 0 以下なら None)
        PBR = 株価 ÷ BPS、PSR = 時価総額 ÷ 売上高
        時価総額 = 株価 × 発行済株式数(snapshot。なければ直近の期の株式数)
        EV = 時価総額 + 有利子負債(借入金 + 社債)−(現金・預金 + 短期有価証券)。リース負債は入れない。
             貸借対照表があって有利子負債・現金の行がないときは 0 とみなす
        EV/売上 = EV ÷ 売上高、EV/EBITDA = EV ÷ (営業利益 + 減価償却費)(EBITDA が 0 以下なら None)
        ROE = 純利益 ÷ 自己資本(期末)、自己資本比率 = 自己資本 ÷ 総資産、営業利益率 = 営業利益 ÷ 売上高
        売上高成長率 = 直近の期の売上高 ÷ 1 つ前の期の売上高 − 1(前の期が 0 以下なら None。Yahoo にはない)
        配当利回り = snapshot の 1 株配当 ÷ 株価
    source="yahoo"(ネットの値)は、取得したときの Yahoo の値(snapshot.yahoo_metrics)を返し、as_of に取得日時を入れる。
    Yahoo にない指標(平均 EPS PER・自己資本比率)は、yahoo でもその場計算の値を返す。
    予想 PER は材料(会社予想の利益)を持たないので、local でも Yahoo の値を返す。
EV 系が合わない業種
    銀行・保険・証券(借入や預り金が商売の道具で、EV の「有利子負債 − 現金」が企業価値の意味を持たない)と REIT は、
    EV/売上・EV/EBITDA を出さない(ev_applicable)。東証は銘柄一覧の 33 業種区分・市場・商品区分、米国株は
    銘柄一覧の 17 業種区分の列にある GICS のサブ業種(銀行・保険・証券・REIT・Consumer Finance)で判定する。
    比率(ROE・自己資本比率・営業利益率・配当利回り)は % で返す。
    source を省くと settings.json の fundamentals_source(既定は "local")に従う。

使い方(コマンド):
    python core_fundamentals.py 7203 7716   # 指定した銘柄を取得して保存する
    python core_fundamentals.py U_AAPL      # 米国株は U_ + ティッカー(BRK-B は U_BRK-B)
    python core_fundamentals.py --all       # 東証と米国の全株式。取得日時の古い順(未取得が先)。REFRESH_DAYS 日以内に取った銘柄は飛ばす
    python core_fundamentals.py --status    # 保存済みの件数・鮮度・失敗の件数
    python core_fundamentals.py --test      # 計算の確認(通信しない)

使い方(他のプログラムから):
    f = load_fundamentals("7203")                 # 保存がなければ None
    m = metrics(f, price=3365.0, price_date="2026-12-11")
    m.values["per"], m.values["ev_ebitda"], m.as_of
"""

import argparse
import logging
import math
import os
import sys
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd
import yaml
import yfinance as yf

from core_markets import JP, US, US_ETF_MARKET, is_index, market_of, yahoo_ticker
from core_settings import APP_DIR, acquire_lock, current_settings, data_root, release_lock

FUNDAMENTALS_DIR = data_root() / "fundamentals_database"
SOURCE = "yfinance"
REFRESH_DAYS = 7     # --all で、この日数以内に取得した銘柄は飛ばす(中断したあとの再開にも使う)
WORKERS = 2          # 同時に取得する銘柄数(Yahoo への負荷を考えて控えめにする)
RETRY_WAIT = 60      # Yahoo のアクセス制限に当たったとき、取り直すまで待つ秒数
FETCH_INTERVAL = 1.0  # まとめて取るとき、1 銘柄ごとにあける秒数(同時に取る銘柄ごと。アクセス制限を避けるため)
# まとめて取るときのロック(コマンドラインの --all とホームのデータ更新が、同時に Yahoo に問い合わせないため)
FUNDAMENTALS_LOCK = APP_DIR / "fundamentals.lock"
AVERAGE_EPS_YEARS = 3

NOT_SUPPORTED = "会社指標は東証と米国の株式だけです(指数・金利・FX・コモディティ・暗号通貨は対象外)"

# 取得できなかった銘柄について yfinance が出すエラー表示を抑える(結果はこのプログラムで表示する)
logging.getLogger("yfinance").setLevel(logging.CRITICAL)
log = logging.getLogger("core_fundamentals")
BUSY_MESSAGE = "別の画面(コマンドラインの --all など)で会社指標を取得中のため、今回は取りませんでした"

# 生データ層の決算書(保存する名前 -> yfinance の Ticker の属性。年次)
STATEMENTS = {"income": "income_stmt", "balance": "balance_sheet", "cashflow": "cashflow"}

# 正規化層の項目(保存する順)
NORMALIZED_ITEMS = ("revenue", "operating_income", "net_income", "equity", "total_assets",
                    "interest_bearing_debt", "cash", "depreciation", "shares")

# snapshot.yahoo_metrics の項目 -> info のキー(取ったままの値で保存する。単位の直しは metrics で行う)
YAHOO_METRICS = {
    "per": "trailingPE",
    "forward_per": "forwardPE",
    "pbr": "priceToBook",
    "psr": "priceToSalesTrailing12Months",
    "ev_sales": "enterpriseToRevenue",
    "ev_ebitda": "enterpriseToEbitda",
    "dividend_yield": "dividendYield",      # yfinance はすでに %(2.96 = 2.96%)
    "operating_margin": "operatingMargins",  # 比(0.21 = 21%)
    "roe": "returnOnEquity",                 # 比(0.033 = 3.3%)
    "price": "currentPrice",                 # Yahoo がその指標の計算に使った株価(いつの値かの目安)
    "market_cap": "marketCap",
}
YAHOO_FRACTIONS = ("operating_margin", "roe")  # 比で来るので % にする項目

# 計算する指標(この順で Metrics.values に入る)
METRIC_KEYS = ("per", "per_avg3", "forward_per", "pbr", "psr", "ev_sales", "ev_ebitda",
               "roe", "equity_ratio", "operating_margin", "dividend_yield", "revenue_growth", "market_cap", "ev")
SOURCES = ("local", "yahoo")


@dataclass(frozen=True)
class AnnualPeriod:
    """1 期分の年次決算。"""
    end: str                          # 決算期末 "2026-03-31"
    raw: dict                         # {"income": {行: 値}, "balance": {...}, "cashflow": {...}}
    normalized: dict                  # {NORMALIZED_ITEMS の項目: 値 または None}

    def item(self, name: str) -> float | None:
        return self.normalized.get(name)


@dataclass(frozen=True)
class Fundamentals:
    """1 銘柄の会社指標の材料。"""
    code: str
    currency: str = "JPY"
    source: str = SOURCE
    fetched_at: str = ""              # 最後に取得しようとした日時(失敗しても更新する)
    error: str = ""
    annual: list[AnnualPeriod] = field(default_factory=list)   # 古い順
    quarterly: list = field(default_factory=list)              # 置き場だけ(今は取得しない)
    snapshot: dict = field(default_factory=dict)               # 直近値(fetched_at・shares_outstanding・dividend_per_share・yahoo_metrics)

    @property
    def latest(self) -> AnnualPeriod | None:
        return self.annual[-1] if self.annual else None


@dataclass(frozen=True)
class Metrics:
    """指標の計算結果。values は METRIC_KEYS の項目 -> 値(出せなければ None)。"""
    values: dict
    source: str            # "local"・"yahoo"
    as_of: str = ""        # local: 渡された株価の日付、yahoo: Yahoo の値を取得した日時
    period_end: str = ""   # 使った決算期末
    error: str = ""


# ---- 数値・行の扱い ----

def _number(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _plain(value) -> int | float | None:
    """YAML に書く数値。整数の値は int にする(3848098000000.0 → 3848098000000。読みやすいため)。"""
    number = _number(value)
    if number is None:
        return None
    return int(number) if number.is_integer() and abs(number) < 1e18 else number


def _first(rows: dict, names: tuple[str, ...]) -> float | None:
    """rows の中で、names のうち先にある行の値。"""
    return next((v for name in names if (v := _number(rows.get(name))) is not None), None)


def _total(*values: float | None) -> float | None:
    """値のあるものの合計。どれもなければ None。"""
    present = [v for v in values if v is not None]
    return sum(present) if present else None


def normalize(raw: dict) -> dict:
    """生データ層(1 期分)から正規化層を作る。行の選び方はモジュールの説明を参照。"""
    income = raw.get("income") or {}
    balance = raw.get("balance") or {}
    cashflow = raw.get("cashflow") or {}

    debt = _total(_number(balance.get("Long Term Debt")), _number(balance.get("Current Debt")))
    if debt is None and (total_debt := _number(balance.get("Total Debt"))) is not None:
        debt = total_debt - (_number(balance.get("Capital Lease Obligations")) or 0)

    cash = _number(balance.get("Cash And Cash Equivalents"))
    if cash is not None:
        cash += _number(balance.get("Other Short Term Investments")) or 0
    else:
        cash = _number(balance.get("Cash Cash Equivalents And Short Term Investments"))

    depreciation = _first(cashflow, ("Depreciation And Amortization", "Depreciation Amortization Depletion",
                                     "Depreciation"))
    if depreciation is None:
        depreciation = _first(income, ("Reconciled Depreciation",))

    shares = _first(balance, ("Ordinary Shares Number",))
    if shares is None and (issued := _number(balance.get("Share Issued"))) is not None:
        shares = issued - (_number(balance.get("Treasury Shares Number")) or 0)
    if shares is not None and shares <= 0:
        shares = None  # 取れていない(0 になっている銘柄がある)

    values = {
        "revenue": _first(income, ("Total Revenue", "Operating Revenue")),
        "operating_income": _first(income, ("Operating Income",)),
        "net_income": _first(income, ("Net Income", "Net Income Common Stockholders")),
        "equity": _first(balance, ("Stockholders Equity", "Common Stock Equity")),
        "total_assets": _first(balance, ("Total Assets",)),
        "interest_bearing_debt": debt,
        "cash": cash,
        "depreciation": depreciation,
        "shares": shares,
    }
    return {name: _plain(values[name]) for name in NORMALIZED_ITEMS}


def annual_from_statements(statements: dict[str, pd.DataFrame | None]) -> list[AnnualPeriod]:
    """yfinance の年次の決算書(income・balance・cashflow)を、期ごとの AnnualPeriod(古い順)にする。"""
    periods: dict[str, dict] = {}
    for name in STATEMENTS:
        frame = statements.get(name)
        if frame is None or frame.empty:
            continue
        for column in frame.columns:
            try:
                end = f"{pd.Timestamp(column):%Y-%m-%d}"
            except (TypeError, ValueError):
                continue
            rows = {str(row): v for row, value in frame[column].items() if (v := _plain(value)) is not None}
            if rows:
                periods.setdefault(end, {})[name] = rows
    annual = []
    for end in sorted(periods):
        raw = {name: periods[end].get(name, {}) for name in STATEMENTS}
        normalized = normalize(raw)
        if all(v is None for v in normalized.values()):
            continue  # 古い期は、関係ない行が少し残っているだけのことがある
        annual.append(AnnualPeriod(end, raw, normalized))
    return annual


# ---- 取得 ----

class RateLimited(Exception):
    """Yahoo のアクセス制限に当たった(時間をおいて取り直す)。"""


def _is_rate_limited(error: Exception) -> bool:
    return type(error).__name__ == "YFRateLimitError" or "Too Many Requests" in str(error)


def _info_blocked(info: dict) -> bool:
    """info が中身のない形か。アクセス制限中は、例外にならずに {'trailingPegRatio': None} だけが返る。"""
    return not any(info.get(key) for key in ("symbol", "quoteType", "shortName", "longName"))


def fetch_fundamentals(code: str, previous: "Fundamentals | None" = None) -> Fundamentals:
    """yfinance から 1 銘柄の材料を取得する(例外は出さない)。

    取れなかったときは error に理由を入れ、previous(前に保存したもの)の決算・直近値を残して返す。
    Yahoo のアクセス制限に当たったときだけは RateLimited を出す(保存せず、時間をおいて取り直すため)。
    """
    now = datetime.now().isoformat(timespec="seconds")
    if not supported(code):
        return Fundamentals(code, market_of(code).currency, fetched_at=now, error=NOT_SUPPORTED)

    def failed(reason: str) -> Fundamentals:
        if previous is None:
            return Fundamentals(code, fetched_at=now, error=reason)
        return Fundamentals(code, previous.currency, SOURCE, now, reason, previous.annual, previous.quarterly,
                            previous.snapshot)

    ticker = yf.Ticker(f"{code}.T" if market_of(code) is JP else yahoo_ticker(code))
    statements = {}
    errors = []
    for name, attribute in STATEMENTS.items():
        try:
            statements[name] = getattr(ticker, attribute)
        except Exception as e:  # noqa: BLE001  通信の失敗など
            if _is_rate_limited(e):
                raise RateLimited(str(e)) from e  # 呼び出し側で待って取り直す
            statements[name] = None
            errors.append(f"{name}: {type(e).__name__}: {e}")
    try:
        info = ticker.info or {}
    except Exception as e:  # noqa: BLE001
        if _is_rate_limited(e):
            raise RateLimited(str(e)) from e
        info = {}
        errors.append(f"info: {type(e).__name__}: {e}")

    annual = annual_from_statements(statements)
    if not annual:
        return failed("; ".join(errors) or "財務諸表のデータがありません")
    if _info_blocked(info) and not errors:
        # 決算書はあるのに info だけが空なのは、info の認証(crumb)がアクセス制限で取れていないとき
        raise RateLimited("Yahoo の直近値(info)が取れません(アクセス制限の可能性)")

    yahoo = {key: _plain(info.get(info_key)) for key, info_key in YAHOO_METRICS.items()}
    if yahoo["price"] is None:
        yahoo["price"] = _plain(info.get("regularMarketPrice"))
    dividend = _number(info.get("dividendRate"))
    if dividend is None:
        dividend = _number(info.get("trailingAnnualDividendRate"))
    snapshot = {
        "fetched_at": now,
        "shares_outstanding": _plain(info.get("sharesOutstanding")),
        "dividend_per_share": _plain(dividend),   # 年間の 1 株配当(会社予想。なければ過去 12 か月の実績)
        "yahoo_metrics": yahoo,
    }
    currency = info.get("financialCurrency")
    if not isinstance(currency, str) or not currency:
        currency = market_of(code).currency
    error = "; ".join(errors)
    if not error and all(v is None for v in yahoo.values()):
        error = "Yahoo の直近値(info)が取れません"
    return Fundamentals(code, currency, SOURCE, now, error, annual, [], snapshot)


# ---- 保存・読み込み(YAML) ----

_Loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)   # C 版があれば速い方を使う
_Dumper = getattr(yaml, "CSafeDumper", yaml.SafeDumper)


def path_for(code: str) -> Path:
    """銘柄の保存ファイル("7203" -> fundamentals_database/7203.yaml)。"""
    return FUNDAMENTALS_DIR / f"{code}.yaml"


def to_dict(f: Fundamentals) -> dict:
    return {
        "code": f.code,
        "currency": f.currency,
        "source": f.source,
        "fetched_at": f.fetched_at,
        "error": f.error,
        "annual": [{"end": p.end, "raw": p.raw, "normalized": p.normalized} for p in f.annual],
        "quarterly": list(f.quarterly),
        "snapshot": f.snapshot,
    }


def _text(value) -> str:
    """文字列で持つ項目。YAML が日付・数に読んだもの(引用符のない 2026-03-31 や 7203)も文字列に戻す。"""
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return "" if value is None else str(value)


def from_dict(data) -> Fundamentals | None:
    """読み込んだ YAML を Fundamentals に直す。形がおかしければ None。"""
    if not isinstance(data, dict) or data.get("code") is None:
        return None
    annual = []
    for item in data.get("annual") if isinstance(data.get("annual"), list) else []:
        if not isinstance(item, dict) or item.get("end") is None:
            continue
        raw = item.get("raw") if isinstance(item.get("raw"), dict) else {}
        raw = {name: {str(k): v for k, v in rows.items() if _number(v) is not None}
               for name, rows in raw.items() if isinstance(rows, dict)}
        normalized = item.get("normalized") if isinstance(item.get("normalized"), dict) else {}
        normalized = {name: _plain(normalized.get(name)) for name in NORMALIZED_ITEMS}
        annual.append(AnnualPeriod(_text(item["end"])[:10], raw, normalized))
    snapshot = data.get("snapshot") if isinstance(data.get("snapshot"), dict) else {}
    if "fetched_at" in snapshot:
        snapshot = {**snapshot, "fetched_at": _text(snapshot["fetched_at"])}
    return Fundamentals(
        code=_text(data["code"]),
        currency=_text(data.get("currency")) or "JPY",
        source=_text(data.get("source")) or SOURCE,
        fetched_at=_text(data.get("fetched_at")),
        error=_text(data.get("error")),
        annual=sorted(annual, key=lambda p: p.end),
        quarterly=data.get("quarterly") if isinstance(data.get("quarterly"), list) else [],
        snapshot=snapshot,
    )


def save_fundamentals(f: Fundamentals, directory: Path | None = None) -> Path:
    """1 銘柄を保存する。途中で止まっても元のファイルが壊れないよう、別のファイルから置き換える。"""
    directory = directory or FUNDAMENTALS_DIR
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{f.code}.yaml"
    temporary = path.with_name(path.name + ".tmp")
    with open(temporary, "w", encoding="utf-8") as file:
        yaml.dump(to_dict(f), file, Dumper=_Dumper, allow_unicode=True, sort_keys=False,
                  default_flow_style=False, width=1000)
    os.replace(temporary, path)
    return path


def load_fundamentals(code: str, directory: Path | None = None) -> Fundamentals | None:
    """保存した 1 銘柄を読む。ない・壊れているときは None。"""
    path = (directory or FUNDAMENTALS_DIR) / f"{code}.yaml"
    try:
        with open(path, encoding="utf-8") as file:
            return from_dict(yaml.load(file, Loader=_Loader))
    except (OSError, yaml.YAMLError):
        return None


@dataclass(frozen=True)
class Header:
    """保存ファイルの先頭の項目(取得日時と失敗の有無)。一覧の集計用に、ファイルの先頭の数行だけを読む。"""
    fetched_at: str
    failed: bool


def read_header(code: str, directory: Path | None = None) -> Header | None:
    """保存ファイルの fetched_at と error を、先頭の行だけから読む(annual より前。to_dict の並び)。なければ None。"""
    path = (directory or FUNDAMENTALS_DIR) / f"{code}.yaml"
    values = {}
    try:
        with open(path, encoding="utf-8") as file:
            for line in file:
                if line.startswith(("annual:", "quarterly:", "snapshot:")):
                    break
                key, _, value = line.partition(":")
                if key in ("fetched_at", "error"):
                    values[key] = value.strip().strip("'\"")
    except OSError:
        return None
    if "fetched_at" not in values:  # 形の違うファイルは、全体を読んで確かめる
        loaded = load_fundamentals(code, directory)
        return Header(loaded.fetched_at, bool(loaded.error)) if loaded else None
    return Header(values["fetched_at"], bool(values.get("error")))


def saved_codes(directory: Path | None = None) -> list[str]:
    """保存してある銘柄のキー。"""
    directory = directory or FUNDAMENTALS_DIR
    return sorted(p.stem for p in directory.glob("*.yaml")) if directory.exists() else []


# ---- 指標 ----

def _ratio(numerator: float | None, denominator: float | None, positive: bool = True) -> float | None:
    """numerator ÷ denominator。positive なら分母が 0 以下のとき None(マイナスの PER などは出さない)。"""
    if numerator is None or denominator is None or denominator == 0 or (positive and denominator < 0):
        return None
    return numerator / denominator


def _percent(value: float | None) -> float | None:
    return None if value is None else value * 100


SHARES_MISMATCH = 5  # 期の株式数が今の発行済株式数の 1/5 未満・5 倍超なら、数え方が違うとみなす


def _period_shares(f: Fundamentals, period: AnnualPeriod) -> float | None:
    """その期の株式数。期の値がなければ snapshot の発行済株式数。

    期の株式数が今の発行済株式数と桁違いなら、今の発行済株式数を使う(BRK-B は決算書の株式数が A 株換算で、
    B 株の株価と単位が合わない)。株式分割は yfinance が過去の期も調整しているので、この判定には掛からない。
    """
    shares = period.item("shares")
    current = _number(f.snapshot.get("shares_outstanding"))
    if shares is None or (current and not current / SHARES_MISMATCH <= shares <= current * SHARES_MISMATCH):
        return current
    return shares


def eps_of(f: Fundamentals, period: AnnualPeriod) -> float | None:
    """その期の EPS(純利益 ÷ 株式数)。"""
    return _ratio(period.item("net_income"), _period_shares(f, period))


def local_metrics(f: Fundamentals, price: float | None) -> dict:
    """その場計算の指標(METRIC_KEYS -> 値)。予想 PER だけは Yahoo の値(材料を持てないため)。"""
    values = dict.fromkeys(METRIC_KEYS)
    values["forward_per"] = yahoo_values(f)["forward_per"]
    latest = f.latest
    if latest is None:
        return values
    get = latest.item
    revenue, operating_income, net_income = get("revenue"), get("operating_income"), get("net_income")
    equity, total_assets = get("equity"), get("total_assets")

    values["roe"] = _percent(_ratio(net_income, equity))
    values["equity_ratio"] = _percent(_ratio(equity, total_assets))
    values["operating_margin"] = _percent(_ratio(operating_income, revenue))
    if len(f.annual) >= 2 and (growth := _ratio(revenue, f.annual[-2].item("revenue"))) is not None:
        values["revenue_growth"] = (growth - 1) * 100

    price = _number(price)
    if price is None or price <= 0:
        return values
    if f.currency != market_of(f.code).currency:
        # 決算の通貨が株価の通貨と違う(ADR の TSM は台湾ドル、ASML はユーロ、PDD は人民元 など)ときは、
        # 株価で割る指標(PER・PBR・時価総額・EV 系・配当利回り)は出さない。為替と ADR の比率
        # (TSM は 1 ADR = 普通株 5 株)をそろえられず、桁違いの値になるため。ROE・利益率などの比率は通貨によらないので出す
        return values
    values["per"] = _ratio(price, eps_of(f, latest))
    recent = f.annual[-AVERAGE_EPS_YEARS:]
    # 赤字の期(EPS がマイナス)も平均に入れる(eps_of は分母の株式数だけを見るので、純利益のマイナスは残る)
    eps_list = [eps_of(f, p) for p in recent]
    if len(eps_list) == AVERAGE_EPS_YEARS and all(e is not None for e in eps_list):
        values["per_avg3"] = _ratio(price, sum(eps_list) / AVERAGE_EPS_YEARS)
    values["pbr"] = _ratio(price, _ratio(equity, _period_shares(f, latest)))

    shares_now = _number(f.snapshot.get("shares_outstanding")) or get("shares")
    market_cap = None if shares_now is None else price * shares_now
    values["market_cap"] = market_cap
    values["psr"] = _ratio(market_cap, revenue)
    if market_cap is not None and total_assets is not None:  # 貸借対照表があれば、負債・現金の行がないのは 0 とみなす
        ev = market_cap + (get("interest_bearing_debt") or 0) - (get("cash") or 0)
        values["ev"] = ev
        values["ev_sales"] = _ratio(ev, revenue)
        depreciation = get("depreciation")
        if operating_income is not None and depreciation is not None:
            values["ev_ebitda"] = _ratio(ev, operating_income + depreciation)
    values["dividend_yield"] = _percent(_ratio(_number(f.snapshot.get("dividend_per_share")), price))
    return values


def yahoo_values(f: Fundamentals) -> dict:
    """snapshot に保存した Yahoo の値(METRIC_KEYS -> 値。比率は %)。Yahoo にない項目は None。"""
    saved = f.snapshot.get("yahoo_metrics") if isinstance(f.snapshot.get("yahoo_metrics"), dict) else {}
    values = dict.fromkeys(METRIC_KEYS)
    for key in YAHOO_METRICS:
        if key in values:
            value = _number(saved.get(key))
            values[key] = _percent(value) if key in YAHOO_FRACTIONS else value
    return values


def metrics(f: Fundamentals | None, price: float | None = None, source: str | None = None,
            price_date: str = "") -> Metrics:
    """指標を計算する。source は "local"(その場計算)・"yahoo"(ネットの値)。省くと settings.json の設定。

    price は呼び出し側が渡す株価(日足 CSV の最新の終値など)。price_date はその日付(as_of に入れる)。
    """
    source = source or current_settings().fundamentals_source
    if source not in SOURCES:
        source = "local"
    if f is None:
        return Metrics(dict.fromkeys(METRIC_KEYS), source, error="会社指標のデータがありません")
    local = local_metrics(f, price)
    period_end = f.latest.end if f.latest else ""
    if source == "yahoo":
        values = yahoo_values(f)
        for key in ("per_avg3", "equity_ratio", "revenue_growth"):  # Yahoo にない指標は、その場計算の値を使う
            values[key] = local[key]
        return Metrics(values, source, f.snapshot.get("fetched_at", "") or f.fetched_at, period_end, f.error)
    return Metrics(local, source, price_date, period_end, f.error)


# EV 系(EV/売上・EV/EBITDA)を出さない業種(東証の 33 業種区分)と、市場・商品区分の頭(REIT)
EV_EXCLUDED_SECTORS = ("銀行業", "保険業", "証券、商品先物取引業")
EV_EXCLUDED_MARKET_PREFIXES = ("REIT",)
# 米国株は、銘柄一覧の 17 業種区分の列にある GICS のサブ業種で判定する(小文字にして、この語を含むか)。
# 銀行(Diversified・Regional・Asset Management & Custody Banks)・保険(損保・生保・再保険など)・
# 証券(Investment Banking & Brokerage)・REIT・Consumer Finance(COF・AXP・SYF など。預金で貸すカード会社で、
# 中身は銀行に近い)。保険の仲介(Insurance Brokers)は手数料の商売なので出す
EV_EXCLUDED_US_WORDS = ("banks", "insurance", "investment banking & brokerage", "reits", "consumer finance")
EV_INCLUDED_US_INDUSTRIES = ("Insurance Brokers",)


def ev_applicable(sector33: str | None, market: str | None = None, industry: str | None = None) -> bool:
    """EV 系の指標が意味を持つ業種か(銀行・保険・証券・REIT は False)。業種が分からなければ True。

    東証は 33 業種区分(sector33)と市場・商品区分(market)、米国株は GICS のサブ業種(industry。一覧の 17 業種区分)。
    """
    if isinstance(sector33, str) and sector33 in EV_EXCLUDED_SECTORS:
        return False
    if isinstance(market, str) and market.startswith(EV_EXCLUDED_MARKET_PREFIXES):
        return False
    if isinstance(industry, str) and industry not in EV_INCLUDED_US_INDUSTRIES:
        return not any(word in industry.lower() for word in EV_EXCLUDED_US_WORDS)
    return True


_EV_FLAGS: dict[str, bool] | None = None


def ev_applicable_code(code: str) -> bool:
    """銘柄キーで ev_applicable を判定する(東証・米国の銘柄一覧を 1 回だけ読んで覚えておく)。一覧になければ True。"""
    global _EV_FLAGS
    if _EV_FLAGS is None:
        from core_gather import latest_listed_stocks_csv  # 一覧を使うときだけ読む
        flags = {}
        for market in (JP, US):
            try:
                listed = pd.read_csv(latest_listed_stocks_csv(market), dtype=str, encoding="utf-8-sig")
            except (FileNotFoundError, OSError, ValueError):
                continue
            listed = listed.astype(object).where(listed.notna(), None)  # 空欄は None にする
            for code_, sector, segment, industry in zip(listed["コード"], listed["33業種区分"],
                                                        listed["市場・商品区分"], listed["17業種区分"]):
                flags[code_] = (ev_applicable(sector, segment) if market is JP
                                else ev_applicable(None, segment, industry))
        _EV_FLAGS = flags
    return _EV_FLAGS.get(code, True)


_TARGETS: frozenset[str] | None = None


def is_target(code: str) -> bool:
    """会社指標を取る銘柄(listed_stock_codes に入る株式)か。ETF・REIT・指数などは False。一覧は 1 回だけ読む。"""
    global _TARGETS
    if _TARGETS is None:
        _TARGETS = frozenset(listed_stock_codes())
    return code in _TARGETS


def screening_values(code: str, price: float | None, directory: Path | None = None) -> dict | None:
    """スクリーニングに使う指標(その場計算。METRIC_KEYS -> 値)。保存がない・決算がなければ None。

    計算方法の設定(fundamentals_source)は使わない(いつの株価・決算で割った値かを、そろえて比べるため)。
    銀行・保険・証券・REIT などの EV 系は None にする。
    """
    if not supported(code):
        return None
    f = load_fundamentals(code, directory)
    if f is None or not f.annual:
        return None
    values = local_metrics(f, price)
    if not ev_applicable_code(code):
        values["ev_sales"] = values["ev_ebitda"] = None
    return values


_ETFS: frozenset[str] | None = None


def is_etf(code: str) -> bool:
    """米国の銘柄一覧で区分が「米国ETF」の銘柄(追加銘柄のファイルで ETF にした銘柄)か。一覧は 1 回だけ読む。"""
    global _ETFS
    if _ETFS is None:
        from core_gather import latest_listed_stocks_csv  # 一覧を使うときだけ読む
        try:
            listed = pd.read_csv(latest_listed_stocks_csv(US), dtype=str, encoding="utf-8-sig")
            _ETFS = frozenset(listed.loc[listed["市場・商品区分"] == US_ETF_MARKET, "コード"].dropna())
        except (FileNotFoundError, OSError, KeyError, ValueError):
            _ETFS = frozenset()
    return code in _ETFS


def forget_listed() -> None:
    """覚えておいた銘柄一覧の判定(ETF・会社指標の対象・EV 系)を忘れる。米国の銘柄一覧を作り直したあとに呼ぶ。"""
    global _ETFS, _TARGETS, _EV_FLAGS
    _ETFS = _TARGETS = _EV_FLAGS = None


def supported(code: str) -> bool:
    """会社指標を取る銘柄か(東証の銘柄と、指数・ETF を除く米国の銘柄。ADR の TSM は取る)。"""
    market = market_of(code)
    return market is JP or (market is US and not is_index(code) and not is_etf(code))


# ---- まとめて取得・状況 ----

def jp_listed_codes() -> list[str]:
    """東証の銘柄一覧(listed_stocks の最新の T????.csv)のうち、株式(内国株式・外国株式)のコード。

    ETF・REIT・出資証券などは決算書がないので除く(PRO Market も除く。core_gather.EXCLUDED_MARKETS)。
    """
    from core_gather import EXCLUDED_MARKETS, latest_listed_stocks_csv  # 一覧を使うときだけ読む
    listed = pd.read_csv(latest_listed_stocks_csv(JP), dtype=str, encoding="utf-8-sig")
    market = listed["市場・商品区分"].fillna("")
    stocks = listed[market.str.contains("株式") & ~market.isin(EXCLUDED_MARKETS)]
    return stocks["コード"].dropna().tolist()


def us_listed_codes() -> list[str]:
    """米国の銘柄一覧(U2612.csv など)のうち、株式(指数・追加の ETF を除く)のキー。一覧がなければ空。"""
    from core_gather import latest_listed_stocks_csv, listed_codes  # 一覧を使うときだけ読む
    try:
        return [code for code in listed_codes(latest_listed_stocks_csv(US)) if supported(code)]
    except FileNotFoundError:
        return []


def listed_stock_codes() -> list[str]:
    """会社指標を取る全銘柄(東証の株式のあとに米国の株式)。"""
    return jp_listed_codes() + us_listed_codes()


def refresh_order(codes: list[str], directory: Path | None = None, refresh_days: int = REFRESH_DAYS,
                  now: datetime | None = None) -> list[str]:
    """取得する銘柄を、取得日時の古い順(未取得が先頭)に並べる。

    refresh_days 日以内に取得した銘柄は除く。ただし失敗した銘柄(error あり)は、日時によらず取り直す。
    """
    limit = ((now or datetime.now()) - timedelta(days=refresh_days)).isoformat(timespec="seconds")
    fetched, failed = {}, set()
    for code in dict.fromkeys(codes):
        header = read_header(code, directory)
        fetched[code] = header.fetched_at if header else ""
        if header is not None and header.failed:
            failed.add(code)
    targets = [c for c, at in fetched.items() if at < limit or c in failed]
    return sorted(targets, key=lambda c: fetched[c])  # sorted は安定なので、同じ日時(未取得)は一覧の順


def fetch_with_retry(code: str, directory: Path | None = None, wait: float = RETRY_WAIT) -> Fundamentals:
    """1 銘柄を取得する。アクセス制限に当たったら wait 秒待って 1 回だけ取り直し、それでもだめなら RateLimited を出す。"""
    previous = load_fundamentals(code, directory)
    try:
        return fetch_fundamentals(code, previous)
    except RateLimited:
        print(f"  {code}: Yahoo のアクセス制限に当たりました。{wait:.0f} 秒待って取り直します", flush=True)
        time.sleep(wait)
    return fetch_fundamentals(code, previous)


@dataclass(frozen=True)
class FetchResult:
    """まとめて取得した結果。"""
    saved: int = 0                                     # 保存した銘柄数(失敗して error を入れて保存したものも含む)
    failures: list = field(default_factory=list)       # 失敗した銘柄(Fundamentals)
    stopped: str = ""                                  # 途中で止めた・取らなかった理由(アクセス制限・別の画面で実行中)
    cancelled: bool = False                            # 中止された


def fetch_and_save(codes: list[str], workers: int = WORKERS, directory: Path | None = None,
                   on_progress: Callable[[int, int], None] | None = None,
                   cancel: threading.Event | None = None) -> FetchResult:
    """銘柄をまとめて取得し、1 銘柄ずつすぐ保存する(中断しても、それまでの分は残る)。結果はログにも残す。

    くわしくは _fetch_and_save。
    """
    try:
        result = _fetch_and_save(codes, workers, directory, on_progress, cancel)
    except KeyboardInterrupt:
        log.warning("会社指標の取得を中断しました(%s 銘柄の途中)", f"{len(codes):,}")
        raise
    log_fetch_result(result, len(codes))
    return result


def log_fetch_result(result: FetchResult, total: int) -> None:
    """会社指標の取得の結果をログに残す。失敗は理由ごとにまとめる(銘柄は理由ごとに 10 個まで)。"""
    if not total:
        return
    if result.cancelled:
        log.info("会社指標の取得を中止: %s 銘柄中 %s 銘柄を保存", f"{total:,}", f"{result.saved:,}")
    elif result.stopped:  # アクセス制限などは WARNING。別の取得(--all など)が動いていて取らなかっただけなら INFO
        level = logging.INFO if result.stopped.startswith(BUSY_MESSAGE) else logging.WARNING
        log.log(level, "会社指標の取得を止めました: %s(%s 銘柄中 %s 銘柄を保存)", result.stopped, f"{total:,}",
                f"{result.saved:,}")
    else:
        log.info("会社指標を取得: %s 銘柄中 %s 銘柄を保存、失敗 %s", f"{total:,}", f"{result.saved:,}",
                 f"{len(result.failures):,}")
    if result.failures:
        by_reason: dict[str, list[str]] = {}
        for f in result.failures:
            by_reason.setdefault(f.error or "理由不明", []).append(f.code)
        parts = [f"{reason}({len(found):,}): {' '.join(found[:10])}{' ほか' if len(found) > 10 else ''}"
                 for reason, found in sorted(by_reason.items(), key=lambda item: -len(item[1]))]
        log.warning("会社指標の取得に失敗 %s 銘柄 — %s", f"{len(result.failures):,}", " / ".join(parts))


def _fetch_and_save(codes: list[str], workers: int = WORKERS, directory: Path | None = None,
                    on_progress: Callable[[int, int], None] | None = None,
                    cancel: threading.Event | None = None) -> FetchResult:
    """銘柄をまとめて取得し、1 銘柄ずつすぐ保存する(中断しても、それまでの分は残る)。

    アクセス制限が続いたら、残りは取らずに止める(stopped に理由)。制限で取れなかった銘柄は保存しないので、
    もう一度実行すると続きから取る。cancel が立ったら、取得中の銘柄が終わったところで止める(cancelled)。
    on_progress を渡すと、1 銘柄ごとに (処理済みの銘柄数, 全体の銘柄数) を渡して呼ぶ(渡さなければ 1 行ずつ表示する)。
    別の画面(--all など)が取得中なら、何も取らずに stopped に理由を入れて返す(FUNDAMENTALS_LOCK)。
    """
    if not codes:
        return FetchResult()
    if not acquire_lock(FUNDAMENTALS_LOCK):
        return FetchResult(stopped=BUSY_MESSAGE)
    saved, failures, total = 0, [], len(codes)
    pool = ThreadPoolExecutor(max_workers=max(1, workers))

    def cancelled() -> bool:
        return cancel is not None and cancel.is_set()

    def paced(code: str) -> Fundamentals | None:
        if cancelled():
            return None
        try:
            return fetch_with_retry(code, directory)
        finally:
            time.sleep(FETCH_INTERVAL)

    try:
        futures = {pool.submit(paced, code): code for code in codes}
        for done, future in enumerate(as_completed(futures), 1):
            try:
                f = future.result()
            except RateLimited as e:
                pool.shutdown(wait=True, cancel_futures=True)  # 取得中の銘柄は終わるのを待つ(保存はしない)
                return FetchResult(saved, failures, (
                    f"Yahoo のアクセス制限が続くため、{done - 1} / {total} 銘柄で止めました({e})。"
                    "時間をおいて(30 分〜数時間)もう一度実行すると、続きから取得します。"))
            if f is None or cancelled():
                if f is not None:  # 中止の前に取り終えていた分は保存する
                    save_fundamentals(f, directory)
                    saved += 1
                pool.shutdown(wait=True, cancel_futures=True)
                return FetchResult(saved, failures, "中止しました", cancelled=True)
            if f.error and not supported(f.code):
                failures.append(f)  # 未対応の市場は保存しない
            else:
                save_fundamentals(f, directory)
                saved += 1
                if f.error:
                    failures.append(f)
            if on_progress is not None:
                on_progress(done, total)
            else:
                latest = f.latest.end if f.latest else "—"
                print(f"[{done}/{total}] {f.code}: {'失敗 ' + f.error if f.error else '保存'}"
                      f"(年次 {len(f.annual)} 期、直近 {latest})", flush=True)
    except KeyboardInterrupt:
        print("中断しました。もう一度実行すると、続きから取得します。", flush=True)
        pool.shutdown(wait=False, cancel_futures=True)
        raise
    finally:
        release_lock(FUNDAMENTALS_LOCK)
    pool.shutdown()
    return FetchResult(saved, failures)


@dataclass(frozen=True)
class StoreStatus:
    """東証の株式のうち、会社指標を保存している銘柄の状態(ホームのデータの状態に出す)。"""
    listed: int          # 銘柄一覧の株式の数(東証または米国)
    saved: int           # そのうち保存してある銘柄数
    oldest: str          # 一番古い取得日時(保存がなければ "")
    failed: int          # 失敗(error あり)の銘柄数


def store_status(directory: Path | None = None, codes: list[str] | None = None) -> StoreStatus:
    """会社指標のストアの状態を、各ファイルの先頭だけを読んで集計する(codes を省くと東証の株式)。"""
    listed = jp_listed_codes() if codes is None else codes
    headers = [h for code in listed if (h := read_header(code, directory))]
    return StoreStatus(len(listed), len(headers), min((h.fetched_at for h in headers), default=""),
                       sum(h.failed for h in headers))


def print_failures(failures: list[Fundamentals]) -> None:
    if not failures:
        print("失敗した銘柄はありません。")
        return
    print(f"失敗した銘柄({len(failures)} 件):")
    for f in sorted(failures, key=lambda f: f.code):
        print(f"  {f.code}: {f.error}")


def status(directory: Path | None = None, now: datetime | None = None) -> str:
    """保存済みの件数・鮮度・失敗の件数を文字にする。"""
    directory = directory or FUNDAMENTALS_DIR
    now = now or datetime.now()
    items = [f for code in saved_codes(directory) if (f := load_fundamentals(code, directory))]
    lines = [f"保存先: {directory}", f"保存済み: {len(items)} 銘柄"]
    buckets = {"1 日以内": 1, "7 日以内": 7, "30 日以内": 30, "90 日以内": 90}
    counts = dict.fromkeys([*buckets, "それより前"], 0)
    for f in items:
        try:
            age = now - datetime.fromisoformat(f.fetched_at)
        except ValueError:
            counts["それより前"] += 1
            continue
        name = next((n for n, days in buckets.items() if age <= timedelta(days=days)), "それより前")
        counts[name] += 1
    lines.append("取得日時: " + "、".join(f"{name} {count}" for name, count in counts.items()))
    if items:
        oldest = min(items, key=lambda f: f.fetched_at)
        lines.append(f"一番古い取得: {oldest.fetched_at}({oldest.code})")
    failed = [f for f in items if f.error]
    no_data = [f for f in items if not f.annual]
    lines.append(f"失敗(error あり): {len(failed)} 銘柄(うち決算が 1 期もない: {len(no_data)} 銘柄)")
    try:
        saved = {f.code for f in items}
        for name, listed in (("東証", jp_listed_codes()), ("米国", us_listed_codes())):
            lines.append(f"{name}の銘柄一覧のうち未取得: {sum(c not in saved for c in listed)} / {len(listed)} 銘柄")
    except (OSError, ValueError, KeyError) as e:
        lines.append(f"東証の銘柄一覧が読めません: {e}")
    return "\n".join(lines)


# ---- 確認 ----

def _self_test() -> None:
    """計算と保存を確かめる(通信しない)。python core_fundamentals.py --test"""
    import tempfile

    index = ["Total Revenue", "Operating Income", "Net Income"]
    income = pd.DataFrame({pd.Timestamp("2025-03-31"): [1000.0, 100.0, 60.0],
                           pd.Timestamp("2024-03-31"): [900.0, 80.0, -30.0],
                           pd.Timestamp("2023-03-31"): [800.0, 70.0, 90.0],
                           pd.Timestamp("2022-03-31"): [float("nan")] * 3}, index=index)
    balance = pd.DataFrame({pd.Timestamp("2025-03-31"): [500.0, 2000.0, 150.0, 50.0, 0.0, 120.0, 30.0, 10.0],
                            pd.Timestamp("2024-03-31"): [450.0, 1900.0, None, None, 160.0, 100.0, None, 10.0]},
                           index=["Stockholders Equity", "Total Assets", "Long Term Debt", "Current Debt",
                                  "Total Debt", "Cash And Cash Equivalents", "Other Short Term Investments",
                                  "Ordinary Shares Number"])
    balance.loc["Capital Lease Obligations"] = [5.0, 10.0]
    cashflow = pd.DataFrame({pd.Timestamp("2025-03-31"): [40.0]}, index=["Depreciation And Amortization"])
    annual = annual_from_statements({"income": income, "balance": balance, "cashflow": cashflow})
    assert [p.end for p in annual] == ["2023-03-31", "2024-03-31", "2025-03-31"], [p.end for p in annual]
    latest = annual[-1].normalized
    assert latest["interest_bearing_debt"] == 200 and latest["cash"] == 150 and latest["depreciation"] == 40
    assert annual[1].normalized["interest_bearing_debt"] == 150  # Total Debt − リース負債
    assert annual[0].normalized["shares"] is None                 # 株式数の取れない期

    f = Fundamentals("7203", fetched_at="2026-12-12T11:30:00", annual=annual,
                     snapshot={"fetched_at": "2026-12-12T11:30:00", "shares_outstanding": 10,
                               "dividend_per_share": 3,
                               "yahoo_metrics": {"per": 9.5, "roe": 0.12, "dividend_yield": 2.5}})
    v = metrics(f, price=120.0, source="local").values
    assert abs(v["per"] - 120 / 6) < 1e-9                       # EPS = 60 ÷ 10
    assert abs(v["per_avg3"] - 120 / ((90 / 10 + -30 / 10 + 60 / 10) / 3)) < 1e-9
    assert abs(v["pbr"] - 120 / 50) < 1e-9 and abs(v["psr"] - 1200 / 1000) < 1e-9
    assert v["ev"] == 1200 + 200 - 150 and abs(v["ev_ebitda"] - 1250 / 140) < 1e-9
    assert abs(v["roe"] - 12) < 1e-9 and abs(v["equity_ratio"] - 25) < 1e-9
    assert abs(v["operating_margin"] - 10) < 1e-9 and abs(v["dividend_yield"] - 2.5) < 1e-9
    assert v["forward_per"] is None  # Yahoo の予想 PER がない
    growth = annual[-1].item("revenue") / annual[-2].item("revenue") - 1  # 売上高成長率は直近期の前期比
    assert abs(v["revenue_growth"] - growth * 100) < 1e-9
    assert metrics(Fundamentals("1", annual=annual[-1:]), 100.0, "local").values["revenue_growth"] is None
    assert metrics(f, 120.0, "yahoo").values["revenue_growth"] == v["revenue_growth"]  # Yahoo にないので local の値
    assert metrics(Fundamentals("1", annual=annual, snapshot={"yahoo_metrics": {"forward_per": 8.0}}),
                   100.0, "local").values["forward_per"] == 8.0  # 予想 PER は local でも Yahoo の値
    assert not ev_applicable("銀行業") and not ev_applicable("-", "REIT・ベンチャーファンド・カントリーファンド・インフラファンド")
    assert ev_applicable("輸送用機器", "プライム（内国株式）") and ev_applicable(None)
    assert not ev_applicable("Financials", "S&P 500", "Diversified Banks")
    assert not ev_applicable("Financials", "S&P 500", "Reinsurance") and not ev_applicable("Real Estate", "S&P 500", "Retail REITs")
    assert ev_applicable("Financials", "S&P 500", "Insurance Brokers") and ev_applicable("Information Technology", "S&P 500", "Semiconductors")
    assert not ev_applicable("Financials", "S&P 500", "Consumer Finance")
    odd = Fundamentals("U_BRK-B", "USD", annual=[AnnualPeriod("2025-12-31", {}, {"net_income": 1000.0, "shares": 1.0})],
                       snapshot={"shares_outstanding": 1000})
    assert metrics(odd, 10.0, "local").values["per"] == 10  # 期の株式数が桁違いなら、今の発行済株式数で割る
    # 決算の通貨が株価の通貨と違う(ADR など)ときは、株価で割る指標を出さない(比率は出す)
    adr = Fundamentals("U_TSM", "TWD", annual=annual)
    assert metrics(adr, 120.0, "local").values["per"] is None and metrics(adr, 120.0, "local").values["roe"] is not None
    assert supported("7203") and supported("U_AAPL") and not supported("U_GSPC") and not supported("F_USDJPY")
    global _ETFS
    saved_etfs, _ETFS = _ETFS, frozenset({"U_SOXL"})  # 一覧の区分が「米国ETF」の銘柄
    assert supported("U_TSM") and not supported("U_SOXL") and not supported("U_N225USD")  # ETF・合成の指標は取らない
    _ETFS = saved_etfs
    assert normalize({"balance": {"Ordinary Shares Number": 0}})["shares"] is None
    # 赤字の直近期は PER を出さない。平均 EPS が 0 以下なら平均 EPS PER も出さない
    loss = Fundamentals("1", annual=[AnnualPeriod(p.end, p.raw, {**p.normalized, "net_income": -1, "shares": 10})
                                     for p in annual])
    lv = metrics(loss, 100.0, "local").values
    assert lv["per"] is None and lv["per_avg3"] is None
    y = metrics(f, price=120.0, source="yahoo")
    assert y.values["per"] == 9.5 and abs(y.values["roe"] - 12) < 1e-9 and y.values["dividend_yield"] == 2.5
    assert y.values["per_avg3"] == v["per_avg3"] and y.as_of == "2026-12-12T11:30:00"
    assert metrics(None, 100.0, "local").error

    with tempfile.TemporaryDirectory() as directory:
        directory = Path(directory)
        save_fundamentals(f, directory)
        text = (directory / "7203.yaml").read_text(encoding="utf-8")
        assert "code: '7203'" in text and "end: '2025-03-31'" in text, text[:300]
        assert load_fundamentals("7203", directory) == f
        # 引用符のない日付・数のコードも文字列として読む
        (directory / "0001.yaml").write_text("code: 0001A\nfetched_at: 2026-12-01\nannual:\n- end: 2025-03-31\n",
                                             encoding="utf-8")
        loaded = load_fundamentals("0001", directory)
        assert loaded.fetched_at == "2026-12-01" and loaded.annual[0].end == "2025-03-31", loaded
        order = refresh_order(["9999", "0001", "7203"], directory, now=datetime(2026, 12, 12, 12))
        assert order == ["9999", "0001"], order  # 未取得が先、7203 は REFRESH_DAYS 以内なので飛ばす
        save_fundamentals(Fundamentals("1111", fetched_at="2026-12-12T11:00:00", error="取れません"), directory)
        order = refresh_order(["1111", "7203"], directory, now=datetime(2026, 12, 12, 12))
        assert order == ["1111"], order  # 失敗した銘柄は、最近でも取り直す
        assert read_header("1111", directory) == Header("2026-12-12T11:00:00", True)
        assert read_header("7203", directory) == Header("2026-12-12T11:30:00", False)
        assert read_header("0001", directory).fetched_at == "2026-12-01" and read_header("9999", directory) is None
        assert _info_blocked({"trailingPegRatio": None}) and not _info_blocked({"symbol": "7203.T"})
    print("core_fundamentals: すべての確認に通りました。")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="会社指標の材料(決算・株式数・配当)を yfinance から取得して保存する")
    parser.add_argument("codes", nargs="*", help="銘柄コード(例: 7203 7716)")
    parser.add_argument("--all", action="store_true",
                        help="東証と米国の全株式(取得日時の古い順。中断しても続きから)")
    parser.add_argument("--days", type=int, default=REFRESH_DAYS,
                        help=f"--all で、この日数以内に取得した銘柄は飛ばす(既定 {REFRESH_DAYS})")
    parser.add_argument("--status", action="store_true", help="保存済みの件数・鮮度・失敗の件数を表示する")
    parser.add_argument("--test", action="store_true", help="計算の確認(通信しない)")
    args = parser.parse_args(argv)

    if args.test:
        _self_test()
        return 0
    if args.status:
        print(status())
        return 0
    import core_log  # コマンドラインで取得するときは、ログにも残す
    core_log.setup("core_fundamentals")
    if args.all:
        codes = refresh_order(listed_stock_codes(), refresh_days=args.days)
        log.info("コマンドラインの --all で会社指標を取得: %s 銘柄", f"{len(codes):,}")
        print(f"取得する銘柄: {len(codes)} 件(同時に {WORKERS} 銘柄)", flush=True)
    elif args.codes:
        codes = list(dict.fromkeys(args.codes))
    else:
        parser.print_help()
        return 1
    try:
        result = fetch_and_save(codes)
    except KeyboardInterrupt:
        return 130
    print_failures(result.failures)
    if result.stopped:
        print(result.stopped)
        return 2
    return 1 if result.failures else 0


if __name__ == "__main__":
    sys.exit(main())

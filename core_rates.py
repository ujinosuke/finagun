"""日本国債の利回り(金利)を、財務省の「国債金利情報」の CSV から取得して保存する。

指示は pico_26120605_bond_yield_implementation.md。米国債の利回りは yfinance の金利指数(^TNX など)を
株価と同じ流れ(core_gather.py)で取る。日本国債は yfinance にないので、ここで財務省の公式データを読む。

    全期間  https://www.mof.go.jp/jgbs/reference/interest_rate/data/jgbcm_all.csv (前月末まで。約 1.2MB)
    今月    https://www.mof.go.jp/jgbs/reference/interest_rate/jgbcm.csv          (今月の分。数百バイト)
形式: Shift-JIS。1 行目は表題、2 行目が見出し(基準日,1年,2年,…,40年)。基準日は和暦(R8.12.3 = 2026-12-03)。
休日などで値がないところは "-" か空欄。

保存は stock_database/R_JP10Y.csv など(キーは core_markets.JP_RATES)。列は株価の CSV と同じ
(Date,Open,High,Low,Close,Volume)で、1 日 1 値なので Open・High・Low・Close はすべて同じ利回り(%)、
Volume は 0。期間は株価と同じ 2016 年以降(core_gather.START_DATE)。

差分更新: 保存済みの最終日が前月末以降なら、今月の CSV だけを読んで最終日より後を追記する。
そうでなければ(初めて・久しぶり)全期間の CSV も読み、ファイルを作り直す。

使い方:
    python core_rates.py          # 日本国債の利回り(2・5・10・20・30 年)を取得・更新
"""

import re
import sys
from datetime import date, datetime, timedelta
from io import StringIO

import pandas as pd
import requests

from core_gather import COLUMNS, START_DATE, csv_path_for, load_last_row
from core_markets import JP_RATES, RATE_JP

ALL_URL = "https://www.mof.go.jp/jgbs/reference/interest_rate/data/jgbcm_all.csv"
MONTH_URL = "https://www.mof.go.jp/jgbs/reference/interest_rate/jgbcm.csv"
HEADERS = {"User-Agent": "ToreCan/0.1 (rate updater)"}
TIMEOUT = 30  # 秒
# 和暦の元号 -> 元年の前の年(西暦 = これ + 和暦の年)
ERAS = {"M": 1867, "T": 1911, "S": 1925, "H": 1988, "R": 2018}
WAREKI = re.compile(r"([MTSHR])(\d+|元)\.(\d+)\.(\d+)")


def wareki_to_date(text: str) -> pd.Timestamp | None:
    """和暦の基準日("R8.12.3"・"H31.4.26"・"R元.5.7")を日付にする。読めなければ None。"""
    match = WAREKI.fullmatch(text.strip())
    if not match:
        return None
    era, year, month, day = match.groups()
    year = 1 if year == "元" else int(year)
    try:
        return pd.Timestamp(ERAS[era] + year, int(month), int(day))
    except ValueError:
        return None


def parse_jgb_csv(content: bytes) -> pd.DataFrame:
    """国債金利情報の CSV を、日付を行・年限("10年" など)を列にした表にする(値は %、ないところは NaN)。"""
    text = content.decode("cp932")
    lines = text.splitlines()
    header = next((i for i, line in enumerate(lines) if line.startswith("基準日")), None)
    if header is None:
        raise ValueError("国債金利情報の CSV の形が違います(「基準日」の見出しがありません)")
    table = pd.read_csv(StringIO("\n".join(lines[header:])), dtype=str)
    dates = table["基準日"].fillna("").map(wareki_to_date)
    table = table[dates.notna()].copy()  # 末尾の注意書きや空行を除く
    table.index = pd.DatetimeIndex(dates[dates.notna()], name="Date")
    values = table.drop(columns="基準日").apply(lambda column: pd.to_numeric(column.str.strip(), errors="coerce"))
    return values[~values.index.duplicated(keep="last")].sort_index()


def fetch(url: str) -> pd.DataFrame:
    response = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
    response.raise_for_status()
    return parse_jgb_csv(response.content)


def to_daily(series: pd.Series) -> pd.DataFrame:
    """利回りの列を、株価の CSV と同じ形(Open・High・Low・Close は同じ値、Volume は 0)にする。"""
    series = series.dropna().round(4)
    daily = pd.DataFrame({column: series for column in ("Open", "High", "Low", "Close")})
    daily["Volume"] = 0
    daily.index.name = "Date"
    return daily[COLUMNS]


def update_jp_rates(codes: list[str] | None = None, today: date | None = None) -> dict[str, str]:
    """日本国債の利回りを取得・更新する。コード -> 結果のメッセージ(core_gather.Gatherer と同じ形)を返す。

    通信の失敗などは、全コードを "[失敗] …" にして返す(例外は出さない)。
    """
    codes = [c for c in (codes or list(JP_RATES)) if c in JP_RATES]
    today = today or datetime.now(RATE_JP.timezone).date()
    previous_month_end = pd.Timestamp(today.replace(day=1) - timedelta(days=1))
    last_rows = {code: load_last_row(csv_path_for(code)) for code in codes}
    full = any(last is None or last.name < previous_month_end for last in last_rows.values())
    try:
        table = fetch(MONTH_URL)
        if full:
            table = pd.concat([fetch(ALL_URL), table])
            table = table[~table.index.duplicated(keep="last")].sort_index()
    except (requests.RequestException, ValueError, UnicodeDecodeError) as e:
        return {code: f"[失敗] 財務省の国債金利情報を取得できません({type(e).__name__}: {e})" for code in codes}
    table = table[table.index >= pd.Timestamp(START_DATE)]

    results = {}
    for code in codes:
        column = JP_RATES[code][0]
        if column not in table.columns:
            results[code] = f"[失敗] 国債金利情報に「{column}」の列がありません"
            continue
        daily = to_daily(table[column])
        path, last = csv_path_for(code), last_rows[code]
        if full:  # 全期間を読んだときは作り直す(財務省の訂正も反映される)
            if daily.empty:
                results[code] = "[失敗] データがありません"
                continue
            daily.to_csv(path)
            kind = "新規" if last is None else "再取得"
            results[code] = f"[{kind}] {len(daily)} 日分 ({daily.index[0]:%Y-%m-%d} - {daily.index[-1]:%Y-%m-%d})"
            continue
        added = daily[daily.index > last.name]
        if added.empty:
            results[code] = "[最新] 更新分はありません"
        else:
            added.to_csv(path, mode="a", header=False)
            results[code] = f"[更新] {len(added)} 日分を追加 (- {added.index[-1]:%Y-%m-%d})"
    return results


def main() -> int:
    results = update_jp_rates()
    for code, message in results.items():
        print(f"{code}: {message}")
    return 1 if any(m.startswith("[失敗]") for m in results.values()) else 0


if __name__ == "__main__":
    sys.exit(main())

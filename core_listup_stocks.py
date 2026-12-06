"""銘柄一覧の Excel ファイル(JPX の「東証上場銘柄一覧」)を CSV に変換する。

JPX からダウンロードした data_j.xlsx を、名前を変えずに listed_stocks フォルダに置けばよい
(毎月、同じ名前で上書きする)。CSV の名前は、Excel の「日付」の列(例 20261130)から決める
→ T2611.csv(2026 年 11 月末時点の一覧)。ファイル名に年月がなくても、中身でいつの一覧かが分かる。

listed_stocks にある Excel ファイル(data_j.xlsx・旧形式の data_j.xls・以前の T2610.xlsx など)は、
どれも同じように「日付」の列から CSV の名前を決める。その年月の CSV が既にあれば何もしない
(上書きしない)。元の Excel ファイルは、名前を変えずにそのまま残す。

ホーム画面(ToreCan.py)を開いたときと、データを更新するとき(core_gather.py)に、自動で変換する。

使い方:
    python core_listup_stocks.py              # listed_stocks 内の全 Excel ファイルを変換
    python core_listup_stocks.py data_j.xlsx  # 指定したファイルだけを変換
"""

import re
import sys
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from core_settings import data_root

# 銘柄一覧のフォルダ(全体設定のデータフォルダの中。core_gather.py と同じ場所)
LISTED_STOCKS_DIR = data_root() / "listed_stocks"
EXCEL_SUFFIXES = (".xls", ".xlsx")
DATE_COLUMN = "日付"                             # JPX の一覧の、いつ時点の一覧かを表す列
DATE_PATTERN = re.compile(r"(\d{4})(\d{2})\d{2}")  # 20261130 など


class ListedFileError(ValueError):
    """銘柄一覧として読めない Excel ファイル(「日付」の列がない・日付が混ざっている など)。"""


@dataclass
class ConvertResult:
    """1 つの Excel ファイルを変換した結果。"""
    excel: Path
    csv: Path | None = None   # 作った(または既にあった)CSV
    created: bool = False     # 今回 CSV を作ったら True
    error: str | None = None  # 変換できなかった理由

    def message(self) -> str:
        if self.error:
            return f"[失敗] {self.excel.name}: {self.error}"
        if self.created:
            return f"[完了] {self.excel.name} -> {self.csv.name}"
        return f"[スキップ] {self.excel.name}: {self.csv.name} が既にあります"


def read_listed_excel(excel_path: Path) -> pd.DataFrame:
    """Excel ファイルの先頭シートを読む。"""
    # コード(例: "130A")や業種コードの "-" を崩さないよう、すべて文字列として読み込む
    return pd.read_excel(excel_path, sheet_name=0, dtype=str)


def listed_name_of(df: pd.DataFrame) -> str:
    """銘柄一覧の「日付」の列から、CSV の名前を決める(20261130 -> "T2611")。"""
    if DATE_COLUMN not in df.columns:
        raise ListedFileError(f"「{DATE_COLUMN}」の列がありません(JPX の東証上場銘柄一覧ではないようです)")
    dates = set(df[DATE_COLUMN].dropna().str.strip())
    if len(dates) != 1:
        raise ListedFileError(f"「{DATE_COLUMN}」の列の値が 1 つにそろっていません({', '.join(sorted(dates)[:3])} など)")
    date = dates.pop()
    match = DATE_PATTERN.fullmatch(date)
    if not match:
        raise ListedFileError(f"「{DATE_COLUMN}」の値が年月日(例 20261130)ではありません: {date}")
    year, month = int(match[1]), int(match[2])
    if not 1 <= month <= 12:
        raise ListedFileError(f"「{DATE_COLUMN}」の月が正しくありません: {date}")
    return f"T{year % 100:02d}{month:02d}"


def convert_to_csv(excel_path: Path) -> ConvertResult:
    """Excel ファイルを、「日付」の年月の名前の CSV(T2611.csv など)に書き出す。既にあれば書かない。"""
    result = ConvertResult(excel_path)
    try:
        df = read_listed_excel(excel_path)
        result.csv = excel_path.with_name(f"{listed_name_of(df)}.csv")
        if result.csv.exists():
            return result
        # utf-8-sig にすると、Excel で開いても日本語が文字化けしない
        df.to_csv(result.csv, index=False, encoding="utf-8-sig")
        result.created = True
    except ImportError as e:
        # 旧形式の .xls には xlrd が必要
        result.error = f"{e}(旧形式の .xls には pip install xlrd が必要です)"
    except FileNotFoundError:
        result.error = "ファイルが見つかりません"
    except PermissionError:
        result.error = "ファイルを開けません(Excel で開いている場合は閉じてください)"
    except (OSError, ValueError) as e:
        result.error = str(e)
    return result


def find_excel_files(names: list[str] | None = None) -> list[Path]:
    """変換対象の Excel ファイルを返す。names が空なら listed_stocks 内の全ファイル。"""
    if names:
        return [LISTED_STOCKS_DIR / name for name in names]
    if not LISTED_STOCKS_DIR.is_dir():
        return []
    return sorted(
        p for p in LISTED_STOCKS_DIR.iterdir()
        if p.suffix.lower() in EXCEL_SUFFIXES and not p.name.startswith("~$")  # ~$ は Excel の作業中のファイル
    )


def update_listed(names: list[str] | None = None) -> list[ConvertResult]:
    """listed_stocks の Excel ファイルのうち、CSV がまだない年月のものを変換する。

    names を指定しないときは、その Excel より新しい CSV(T*.csv)が既にあるファイルは読まない
    (変換済みとみなす。ホームを開くたびに Excel を読み直すと時間がかかるため)。
    data_j.xlsx を新しい月のものに上書きすると、どの CSV よりも新しくなるので読み直す。
    """
    paths = find_excel_files(names)
    if not names:
        csv_times = [p.stat().st_mtime for p in LISTED_STOCKS_DIR.glob("T[0-9][0-9][0-9][0-9].csv")]
        newest_csv = max(csv_times, default=0.0)
        paths = [p for p in paths if p.stat().st_mtime > newest_csv]
    return [convert_to_csv(path) for path in paths]


def main() -> int:
    if not LISTED_STOCKS_DIR.is_dir():
        print(f"フォルダが見つかりません: {LISTED_STOCKS_DIR}")
        return 1

    # コマンドからはファイルを指定しなくても全ファイルを確かめる(変換済みの年月はスキップと出る)
    results = update_listed(sys.argv[1:] or [p.name for p in find_excel_files()])
    if not results:
        print(f"Excel ファイルがありません: {LISTED_STOCKS_DIR}")
        return 1
    for result in results:
        print(result.message())
    return 1 if any(r.error for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())

"""ToreCan 全体のログ(いつ・何が起きたか)。標準の logging を使う。GUI を含まない部分。

指示は pico_doc の pico_26121206_logging_implementation.md(Phase 7)。

出力先    logs/torecan_YYYYMMDD.log(日付ごと。UTF-8)。画面(ホーム・各プログラム)もコマンドライン
          (core_update.py --stage jp など)も、同じファイルに書く
書式      2026-12-12 07:02:15 INFO core_update 自動取得(us)完了 ...
          (日時・レベル・モジュール名・メッセージ。モジュール名はロガーの名前)
レベル    INFO / WARNING / ERROR(DEBUG は使わない)
整理      保持日数(settings.json の log_retention_days。既定 30 日)より古いファイルは、setup() のときに消す

複数のプロセスが同時に書いても行が混ざらないよう、1 行ごとにファイルを開き、先頭の 1 バイトをロックしてから
末尾に書いて閉じる(Windows の追記は「末尾に移動 → 書く」の 2 段なので、ロックなしでは重なることがある)。
日付が変わったら、次の行から新しい日付のファイルに書く(開いたままの画面でも)。
ログが書けない(フォルダに書けない・ディスクがいっぱいなど)ときは、黙って捨てる。アプリの動作は止めない。

ToreCan のモジュール(core_・fina_・gui_・usr_・ToreCan・torecan.)のログだけをファイルに書く
(yfinance などのライブラリのログは混ぜない)。

使い方:
    import core_log
    core_log.setup("ToreCan")                    # プログラムの最初に 1 回(何度呼んでもよい)
    log = logging.getLogger("core_update")       # 各モジュールでは logging だけを使う
    log.info("自動取得(%s)を開始", stage)
"""

import logging
import os
import re
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

from core_settings import APP_DIR, load_settings

LOG_DIR = APP_DIR / "logs"
FILE_PREFIX = "torecan_"
FILE_PATTERN = re.compile(r"torecan_(\d{8})\.log")
FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"
OUR_PREFIXES = ("core_", "fina_", "gui_", "usr_", "ToreCan", "torecan")  # ファイルに書くロガーの名前の頭
LOCK_TRIES = 50       # ロックを取れないときに待つ回数(0.02 秒ずつ。合わせて 1 秒)
LOCK_WAIT = 0.02

_configured = False


def log_path(day: date | None = None, directory: Path | None = None) -> Path:
    """その日のログファイル。"""
    return (directory or LOG_DIR) / f"{FILE_PREFIX}{(day or date.today()):%Y%m%d}.log"


def log_files(directory: Path | None = None) -> list[tuple[date, Path]]:
    """ログファイルの一覧(新しい日付の順)。"""
    found = []
    try:
        for path in (directory or LOG_DIR).glob(f"{FILE_PREFIX}*.log"):
            match = FILE_PATTERN.fullmatch(path.name)
            if match:
                try:
                    found.append((datetime.strptime(match.group(1), "%Y%m%d").date(), path))
                except ValueError:
                    continue
    except OSError:
        return []
    return sorted(found, reverse=True)


def cleanup(days: int, directory: Path | None = None, today: date | None = None) -> list[Path]:
    """保持日数より古いログファイルを消す(今日を含めて days 日分を残す)。消したファイルを返す。"""
    limit = (today or date.today()) - timedelta(days=days - 1)
    removed = []
    for day, path in log_files(directory):
        if day < limit:
            try:
                path.unlink()
                removed.append(path)
            except OSError:
                continue
    return removed


def _lock(handle) -> bool:
    """ファイルの先頭 1 バイトをロックする(Windows だけ。ほかでは何もしない)。取れなければ False。"""
    if sys.platform != "win32":
        return True
    import msvcrt
    for _ in range(LOCK_TRIES):
        try:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            time.sleep(LOCK_WAIT)
    return False


def _unlock(handle) -> None:
    if sys.platform != "win32":
        return
    import msvcrt
    try:
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    except OSError:
        pass


class DailyFileHandler(logging.Handler):
    """日付ごとのファイルに 1 行ずつ追記する(行ごとに開いてロックし、閉じる)。書けなくても例外を出さない。"""

    def __init__(self, directory: Path | None = None):
        super().__init__(level=logging.INFO)
        self.directory = directory or LOG_DIR

    def emit(self, record: logging.LogRecord) -> None:
        try:
            line = (self.format(record) + "\n").encode("utf-8")
            self.directory.mkdir(parents=True, exist_ok=True)
            with open(log_path(datetime.fromtimestamp(record.created).date(), self.directory), "ab") as handle:
                locked = _lock(handle)
                try:
                    handle.seek(0, os.SEEK_END)
                    handle.write(line)
                    handle.flush()
                finally:
                    if locked:
                        _unlock(handle)
        except Exception:  # noqa: BLE001  ログが書けなくても、アプリは止めない
            pass

    def handleError(self, record: logging.LogRecord) -> None:  # 標準の「標準エラーに書く」もしない
        pass


class _OursOnly(logging.Filter):
    """ToreCan のモジュールのログだけを通す。"""

    def filter(self, record: logging.LogRecord) -> bool:
        return record.name.startswith(OUR_PREFIXES)


def setup(program: str = "", directory: Path | None = None, retention_days: int | None = None) -> logging.Logger:
    """ログの出力先を用意し、古いファイルを整理する。何度呼んでも 1 回だけ設定する。program のロガーを返す。

    捕まえていない例外も ERROR で残す(sys.excepthook)。
    """
    global _configured
    logger = logging.getLogger(program or "ToreCan")
    if _configured:
        return logger
    _configured = True
    try:
        handler = DailyFileHandler(directory)
        handler.setFormatter(logging.Formatter(FORMAT, DATE_FORMAT))
        handler.addFilter(_OursOnly())
        root = logging.getLogger()
        root.addHandler(handler)
        if root.level > logging.INFO or root.level == logging.NOTSET:
            root.setLevel(logging.INFO)
        days = retention_days if retention_days is not None else load_settings().log_retention_days
        cleanup(days, directory)
    except Exception:  # noqa: BLE001  ログの準備に失敗しても、アプリは動かす
        pass

    previous = sys.excepthook

    def excepthook(kind, value, traceback):
        if not issubclass(kind, KeyboardInterrupt):
            logger.error("予期しないエラー: %s: %s", kind.__name__, value, exc_info=(kind, value, traceback))
        previous(kind, value, traceback)

    sys.excepthook = excepthook
    return logger


def read_lines(path: Path) -> list[str]:
    """ログファイルの行(読めなければ空)。例外の行(Traceback の続き)は、前の行に付けて 1 つの項目にする。"""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    entries: list[str] = []
    for line in text.splitlines():
        if entries and not re.match(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} ", line):
            entries[-1] += "\n" + line  # 例外の詳細など、日時で始まらない行
        elif line:
            entries.append(line)
    return entries


def level_of(entry: str) -> str:
    """ログの項目のレベル("INFO" など。分からなければ "")。"""
    parts = entry.split(" ", 3)
    return parts[2] if len(parts) >= 3 else ""


def _self_test() -> None:
    import tempfile
    from concurrent.futures import ProcessPoolExecutor

    with tempfile.TemporaryDirectory() as directory:
        folder = Path(directory)
        today = date(2026, 12, 12)
        for n in range(40):
            log_path(today - timedelta(days=n), folder).write_text("x\n", encoding="utf-8")
        (folder / "compare.log").write_text("x", encoding="utf-8")  # ほかのログは消さない
        removed = cleanup(30, folder, today)
        assert len(removed) == 10 and len(log_files(folder)) == 30 and (folder / "compare.log").exists()
        assert log_files(folder)[0][0] == today

        # 複数のプロセスから同時に書いても、行が壊れない
        target = folder / "multi"
        with ProcessPoolExecutor(max_workers=4) as pool:
            list(pool.map(_write_many, [str(target)] * 4, range(4)))
        lines = read_lines(log_path(None, target))
        assert len(lines) == 4 * 200, len(lines)
        assert all(re.fullmatch(r"\S+ \S+ INFO core_test 書き手 \d 行 \d+ " + "あ" * 50, l) for l in lines)

        # 書けないフォルダでも例外を出さない
        blocked = folder / "file_not_dir"
        blocked.write_text("", encoding="utf-8")
        handler = DailyFileHandler(blocked / "sub")
        handler.emit(logging.LogRecord("core_x", logging.INFO, "", 0, "テスト", None, None))

        entries = read_lines(_sample(folder))
        assert len(entries) == 2 and "Traceback" in entries[1] and level_of(entries[1]) == "ERROR"
    print("core_log: すべての確認に通りました。")


def _write_many(directory: str, writer: int) -> None:
    """自己テスト用: 別のプロセスから 200 行書く。"""
    handler = DailyFileHandler(Path(directory))
    handler.setFormatter(logging.Formatter(FORMAT, DATE_FORMAT))
    for n in range(200):
        handler.emit(logging.LogRecord("core_test", logging.INFO, "", 0, f"書き手 {writer} 行 {n} " + "あ" * 50,
                                       None, None))


def _sample(folder: Path) -> Path:
    path = folder / "sample.log"
    path.write_text("2026-12-12 07:00:00 INFO core_update 開始\n"
                    "2026-12-12 07:00:01 ERROR core_update 失敗\nTraceback (most recent call last):\n  File x\n",
                    encoding="utf-8")
    return path


if __name__ == "__main__":
    _self_test()

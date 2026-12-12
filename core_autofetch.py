"""自動取得(毎日決まった時刻のデータ更新)を、Windows のタスクスケジューラに登録・削除する。GUI を含まない部分。

指示は pico_doc の pico_26121205_auto_fetch_setup.md(Phase 6)。
ホーム画面の設定(settings.json の auto_fetch・auto_fetch_jp_time・auto_fetch_us_time)を保存したときに apply() を呼び、
タスクスケジューラの中身を設定に合わせる(設定と登録を二重に管理しない。時刻を変えたら登録し直す)。

登録するタスク(タスクスケジューラの「ToreCan」フォルダ。ほかのタスクは触らない):
    \\ToreCan\\AutoFetchJP   毎日 auto_fetch_jp_time に  pythonw core_update.py --stage jp --auto
    \\ToreCan\\AutoFetchUS   毎日 auto_fetch_us_time に  pythonw core_update.py --stage us --auto
(--auto はログに「自動」と書くための印)。登録・削除の結果はログ(core_log)にも残す。
条件: スリープを解除して実行する。AC 電源につながっているときだけ始める(途中で外れても続ける)。
ネットにつながっているときだけ。時刻に動けなかったら(電源が切れていたなど)、動けるようになったらすぐ動く。
同じタスクが動いていれば新しく始めない。2 時間で打ち切る。pythonw で動かすので画面(コンソール)は出ない。
ログオンしているときだけ動く(パスワードを保存しない登録のため。画面のロック中・スリープ中は動く)。

使い方:
    python core_autofetch.py           # 登録の状態を表示する
    python core_autofetch.py --apply   # settings.json の設定どおりに登録・削除する
    python core_autofetch.py --run jp  # 登録したタスクを今すぐ動かす(確認用)
"""

import logging
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from xml.sax.saxutils import escape

from core_settings import APP_DIR, Settings, load_settings

TASK_FOLDER = "\\ToreCan\\"
TASKS = {"jp": TASK_FOLDER + "AutoFetchJP", "us": TASK_FOLDER + "AutoFetchUS"}  # 段階 -> タスクの名前
STAGE_NAMES = {"jp": "日本分(東証の株価と会社指標)", "us": "米国分(米国株・金利・FX・コモディティ・暗号通貨と米国の会社指標)"}
SCRIPT = APP_DIR / "core_update.py"
TIME_LIMIT = "PT2H"  # 打ち切るまでの時間(ISO 8601)
NAMESPACE = "http://schemas.microsoft.com/windows/2004/02/mit/task"
log = logging.getLogger("core_autofetch")
NOT_AVAILABLE = "この環境ではタスクスケジューラが使えないため、自動取得は登録できません(Windows だけ)。設定は保存しました。"


class AutoFetchError(Exception):
    """登録・削除に失敗した(理由を画面に出す)。"""


@dataclass(frozen=True)
class TaskState:
    """登録されているタスクの中身(登録がなければ None で表す)。"""
    time: str          # 毎日の時刻 "HH:MM"
    enabled: bool
    command: str       # 動かすプログラム
    arguments: str


def available() -> bool:
    """タスクスケジューラが使えるか(Windows だけ)。"""
    return sys.platform == "win32"


def pythonw() -> str:
    """画面(コンソール)を出さずに動かす Python。今の Python の隣の pythonw.exe(なければ今の Python)。"""
    path = Path(sys.executable)
    candidate = path.with_name("pythonw.exe")
    return str(candidate if candidate.exists() else path)


def task_xml(stage: str, time: str, python: str | None = None) -> str:
    """タスクの定義(タスクスケジューラの XML)。time は "HH:MM"。"""
    python = python or pythonw()
    arguments = f'"{SCRIPT}" --stage {stage} --auto'
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="{NAMESPACE}">
  <RegistrationInfo>
    <Author>ToreCan</Author>
    <Description>{escape(f"ToreCan の自動取得: {STAGE_NAMES[stage]}。ホーム画面の設定で変更・削除します。")}</Description>
  </RegistrationInfo>
  <Triggers>
    <CalendarTrigger>
      <StartBoundary>{date.today():%Y-%m-%d}T{time}:00</StartBoundary>
      <Enabled>true</Enabled>
      <ScheduleByDay>
        <DaysInterval>1</DaysInterval>
      </ScheduleByDay>
    </CalendarTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>true</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>true</RunOnlyIfNetworkAvailable>
    <IdleSettings>
      <StopOnIdleEnd>false</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>true</WakeToRun>
    <ExecutionTimeLimit>{TIME_LIMIT}</ExecutionTimeLimit>
    <Priority>7</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{escape(python)}</Command>
      <Arguments>{escape(arguments)}</Arguments>
      <WorkingDirectory>{escape(str(APP_DIR))}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def _schtasks(*args: str) -> subprocess.CompletedProcess:
    """schtasks を動かす(コンソールの窓は出さない)。"""
    return subprocess.run(["schtasks", *args], capture_output=True, text=True, encoding="oem", errors="replace",
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=60)


def _message(done: subprocess.CompletedProcess) -> str:
    return " ".join((done.stderr or done.stdout or "").split()) or f"終了コード {done.returncode}"


def query(stage: str) -> TaskState | None:
    """登録されているタスクの中身。登録がなければ None。"""
    if not available():
        return None
    done = _schtasks("/Query", "/TN", TASKS[stage], "/XML")
    if done.returncode != 0:
        return None
    try:
        root = ET.fromstring(done.stdout.strip().replace('encoding="UTF-16"', ""))
    except ET.ParseError:
        return None
    ns = {"t": NAMESPACE}
    start = root.findtext("t:Triggers/t:CalendarTrigger/t:StartBoundary", "", ns)
    return TaskState(
        time=start[11:16],
        enabled=root.findtext("t:Settings/t:Enabled", "true", ns) == "true",
        command=root.findtext("t:Actions/t:Exec/t:Command", "", ns),
        arguments=root.findtext("t:Actions/t:Exec/t:Arguments", "", ns),
    )


def register(stage: str, time: str) -> None:
    """タスクを登録する(あれば置き換える)。失敗したら AutoFetchError。"""
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / f"torecan_{stage}.xml"
        path.write_text(task_xml(stage, time), encoding="utf-16")
        done = _schtasks("/Create", "/TN", TASKS[stage], "/XML", str(path), "/F")
    if done.returncode != 0:
        raise AutoFetchError(f"{STAGE_NAMES[stage]}のタスクを登録できません: {_message(done)}")


def unregister(stage: str) -> bool:
    """タスクを削除する。登録がなければ何もしない(False)。失敗したら AutoFetchError。"""
    if query(stage) is None:
        return False
    done = _schtasks("/Delete", "/TN", TASKS[stage], "/F")
    if done.returncode != 0:
        raise AutoFetchError(f"{STAGE_NAMES[stage]}のタスクを削除できません: {_message(done)}")
    return True


def apply(settings: Settings | None = None) -> str:
    """設定どおりに、タスクを登録・削除する。結果の文を返す。失敗したら AutoFetchError。

    タスクスケジューラが使えない環境では何もせず、その旨の文を返す(設定の保存はできている)。
    """
    settings = settings or load_settings()
    if not available():
        if settings.auto_fetch:
            log.warning("自動取得: タスクスケジューラが使えない環境のため、登録しませんでした")
        return NOT_AVAILABLE if settings.auto_fetch else ""
    times = {"jp": settings.auto_fetch_jp_time, "us": settings.auto_fetch_us_time}
    try:
        if settings.auto_fetch:
            for stage, time in times.items():
                register(stage, time)
            log.info("タスクスケジューラに登録: %s 毎日 %s、%s 毎日 %s", TASKS["jp"], times["jp"], TASKS["us"], times["us"])
            return f"自動取得を登録しました(毎日 日本分 {times['jp']}、米国分 {times['us']})。"
        removed = [stage for stage in TASKS if unregister(stage)]
    except (AutoFetchError, OSError, subprocess.SubprocessError) as e:
        log.error("タスクスケジューラへの反映に失敗: %s", e)
        raise
    if removed:
        log.info("タスクスケジューラから削除: %s", "、".join(TASKS[stage] for stage in removed))
    return "自動取得の登録を削除しました。" if removed else ""


def status_text() -> str:
    """登録の状態の文(設定画面に出す)。"""
    if not available():
        return "タスクスケジューラが使えない環境です(Windows だけ)。"
    parts = []
    for stage in TASKS:
        state = query(stage)
        name = "日本分" if stage == "jp" else "米国分"
        if state is None:
            parts.append(f"{name}: 登録なし")
        else:
            parts.append(f"{name}: 毎日 {state.time}{'' if state.enabled else '(無効)'}")
    return "タスクスケジューラ — " + "、".join(parts)


def run_now(stage: str) -> None:
    """登録したタスクを今すぐ動かす(確認用)。失敗したら AutoFetchError。"""
    done = _schtasks("/Run", "/TN", TASKS[stage])
    log.info("タスク %s を手動で起動%s", TASKS[stage], "" if done.returncode == 0 else f"できず: {_message(done)}")
    if done.returncode != 0:
        raise AutoFetchError(f"{STAGE_NAMES[stage]}のタスクを動かせません: {_message(done)}")


def main() -> int:
    import core_log
    core_log.setup("core_autofetch")
    args = sys.argv[1:]
    try:
        if args[:1] == ["--apply"]:
            print(apply() or "変更はありません(自動取得はオフで、登録もありません)。")
        elif args[:1] == ["--run"] and len(args) == 2 and args[1] in TASKS:
            run_now(args[1])
            print(f"{TASKS[args[1]]} を動かしました。結果は logs/last_auto_fetch.json とホーム画面に出ます。")
        elif not args:
            print(status_text())
        else:
            print(__doc__)
            return 1
    except AutoFetchError as e:
        print(e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

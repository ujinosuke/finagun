"""時間のかかる計算を、裏(別のスレッド)で動かすジョブの基盤。画面(tkinter)は使わない。

指示は pico_doc の pico_26121209_mcp_screening.md(Phase 10)。MCP サーバー(core_mcp_server.py)から使う。
開始するとジョブ ID をすぐに返し、計算は裏で進む。呼び出し側は ID で、状態・進み具合・結果を確かめる。

ジョブの種類(kind)は文字列で、今はスクリーニング("screening")だけ。相関の計算など、別の種類を足すときは
「進み具合を報告しながら計算して、結果を返す関数」を作って start() に渡すだけでよい(このファイルは変えない)。

    def work(progress: Progress):
        progress.set_total(len(codes))           # 全体の数(分かった時点で。単位は unit で決める)
        for code in codes:
            if progress.cancelled:                # 中止の合図(今は使う場所がないが、備えておく)
                break
            ...
            progress.advance()                    # 1 つ終わるごとに
        return 結果(何でもよい。get() で取り出す)

    job = JOBS.start("screening", work, unit="銘柄", description="PER 15 倍以下 / 東証すべて")
    JOBS.get(job.id).snapshot()                   # 状態・全体の数・終わった数・%・経過時間

結果はメモリに置くだけ(プロセスが終われば消える)。古いジョブは、終わったものから保持数(MAX_KEPT)を超えた分を消す。
"""

import itertools
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

log = logging.getLogger("core_jobs")

MAX_KEPT = 20  # 覚えておくジョブの数(実行中のものは消さない)

RUNNING = "running"
DONE = "done"
FAILED = "failed"
CANCELLED = "cancelled"
STATE_LABELS = {RUNNING: "実行中", DONE: "完了", FAILED: "失敗", CANCELLED: "中止"}


class Progress:
    """ジョブの進み具合(計算する関数が書き、呼び出し側が読む)。スレッドをまたいで使うので、ロックで守る。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._total: int | None = None
        self._done = 0
        self._cancel = threading.Event()

    def set_total(self, total: int) -> None:
        with self._lock:
            self._total = int(total)

    def advance(self, count: int = 1) -> None:
        with self._lock:
            self._done += count

    def counts(self) -> tuple[int | None, int]:
        """(全体の数、終わった数)。全体の数がまだ分からなければ None。"""
        with self._lock:
            return self._total, self._done

    def cancel(self) -> None:
        self._cancel.set()

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    @property
    def cancel_event(self) -> threading.Event:
        """中止の合図(threading.Event。止める処理に直接渡したいとき)。"""
        return self._cancel


@dataclass(eq=False)
class Job:
    """ジョブ 1 つ。"""
    id: str
    kind: str                 # ジョブの種類("screening" など)
    description: str          # 何を計算しているか(人が読む 1 行)
    unit: str                 # 進み具合の数の単位("銘柄" など)
    started: float = field(default_factory=time.time)
    finished: float | None = None
    state: str = RUNNING
    result: Any = None
    error: str = ""
    progress: Progress = field(default_factory=Progress)

    @property
    def elapsed(self) -> float:
        """経過時間(秒)。終わったジョブは、終わるまでにかかった時間。"""
        return (self.finished or time.time()) - self.started

    def snapshot(self) -> dict:
        """状態・進み具合の JSON 用の形。"""
        total, done = self.progress.counts()
        if self.state == DONE and total is not None:
            done = total if done > total else done
        percent = None if not total else round(done / total * 100, 1)
        if self.state == DONE and total == 0:
            percent = 100.0
        return {
            "job_id": self.id,
            "kind": self.kind,
            "description": self.description,
            "state": self.state,
            "state_label": STATE_LABELS[self.state],
            "total": total,
            "done": done,
            "unit": self.unit,
            "percent": percent,
            "elapsed_seconds": round(self.elapsed, 1),
            "started_at": f"{datetime.fromtimestamp(self.started):%Y-%m-%d %H:%M:%S}",
            "finished_at": None if self.finished is None else f"{datetime.fromtimestamp(self.finished):%Y-%m-%d %H:%M:%S}",
            "error": self.error or None,
        }


class JobManager:
    """ジョブの一覧。開始・取り出し・古いジョブの整理をする。"""

    def __init__(self, max_kept: int = MAX_KEPT):
        self.max_kept = max_kept
        self._jobs: dict[str, Job] = {}  # 開始した順
        self._lock = threading.Lock()
        self._numbers = itertools.count(1)

    def start(self, kind: str, work: Callable[[Progress], Any], *, unit: str = "件", description: str = "",
              on_done: Callable[[Job], None] | None = None) -> Job:
        """work(progress) を裏のスレッドで動かし、ジョブをすぐに返す。

        work の戻り値が結果になる。例外を投げたら失敗(error に理由)。progress.cancelled で止めたら中止。
        on_done は終わったとき(成功・失敗・中止)に、裏のスレッドで呼ぶ(ログなど)。
        """
        with self._lock:
            job_id = f"{kind}-{datetime.now():%H%M%S}-{next(self._numbers)}"
            job = Job(job_id, kind, description, unit)
            self._jobs[job_id] = job
            self._prune()

        def run():
            try:
                job.result = work(job.progress)
                job.state = CANCELLED if job.progress.cancelled else DONE
            except Exception as e:  # noqa: BLE001  どんな失敗でも、ジョブの失敗として残す(サーバーは止めない)
                job.error = f"{type(e).__name__}: {e}"
                job.state = FAILED
                log.exception("ジョブ %s(%s)が失敗しました", job.id, job.description)
            finally:
                job.finished = time.time()
                if on_done is not None:
                    try:
                        on_done(job)
                    except Exception:  # noqa: BLE001
                        log.exception("ジョブ %s の終わりの処理で失敗しました", job.id)

        threading.Thread(target=run, name=f"job-{job_id}", daemon=True).start()
        return job

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(str(job_id).strip())

    def running(self, kind: str | None = None) -> list[Job]:
        """実行中のジョブ(kind を指定すれば、その種類だけ)。"""
        with self._lock:
            return [j for j in self._jobs.values() if j.state == RUNNING and (kind is None or j.kind == kind)]

    def jobs(self) -> list[Job]:
        """覚えているジョブ(開始した順)。"""
        with self._lock:
            return list(self._jobs.values())

    def _prune(self) -> None:
        """保持数を超えたら、終わったジョブを古い順に消す(実行中のジョブは残す)。ロックの中で呼ぶ。"""
        extra = len(self._jobs) - self.max_kept
        for job_id in [j.id for j in self._jobs.values() if j.state != RUNNING]:
            if extra <= 0:
                break
            del self._jobs[job_id]
            extra -= 1


JOBS = JobManager()  # プロセスに 1 つのジョブの一覧


def _selftest() -> None:
    """簡単なセルフテスト(python core_jobs.py)。"""
    manager = JobManager(max_kept=3)

    def work(progress: Progress):
        progress.set_total(5)
        for _ in range(5):
            time.sleep(0.01)
            progress.advance()
        return "ok"

    job = manager.start("test", work, unit="個", description="テスト")
    assert manager.get(job.id) is job
    for _ in range(200):
        if job.state != RUNNING:
            break
        time.sleep(0.01)
    snap = job.snapshot()
    assert snap["state"] == DONE and snap["done"] == 5 and snap["percent"] == 100.0, snap
    assert job.result == "ok"

    def broken(progress: Progress):
        raise ValueError("壊れた")

    failed = manager.start("test", broken)
    for _ in range(200):
        if failed.state != RUNNING:
            break
        time.sleep(0.01)
    assert failed.state == FAILED and "壊れた" in failed.error

    for _ in range(5):
        manager.start("test", lambda p: None)
    time.sleep(0.1)
    assert len(manager.jobs()) <= 3
    assert manager.get("ない") is None
    print("core_jobs: セルフテスト OK")


if __name__ == "__main__":
    _selftest()

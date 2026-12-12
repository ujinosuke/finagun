"""足りない銘柄マスタ(listed_stocks の銘柄一覧)を調べて、自動で作る。GUI を含まない部分。

新しい PC で使い始めたときに、一覧を作るコマンドを知らなくても、米国株・FX・暗号通貨を探せるようにするためのもの。
ホーム画面(ToreCan.py)が起動のときに呼ぶ。一覧の作り方は、手で実行するときと同じ(core_listup_*.py の関数を呼ぶ)。
    東証        T2611.csv  listed_stocks にある JPX の data_j.xlsx を変換する(ネットには取りに行かない。
                           data_j.xlsx がなければ作れないので、置き方を案内する)
    米国        U2612.csv  Wikipedia から。追加銘柄のファイル(user_symbols.csv)も一緒に取り込む
    FX          F2612.csv  yfinance で試して、取れたペア
    暗号通貨    K2612.csv  yfinance で試して、取れた組み合わせ
金利・コモディティは決まった表(core_markets.py)なので、一覧のファイルはない。

「足りない」は、その市場の一覧のファイルが 1 つもないこと。古いかどうかは見ない(定期の更新は、これまでどおり手で行う)。
1 つ失敗しても残りは続ける。失敗したものはファイルができないので、次の起動でもう一度試すことになる。
開始・完了(件数)・失敗は、全体のログ(core_log.py)に残す。

使い方(他のプログラムから):
    missing = missing_masters()
    for outcome in build_masters(missing, on_start=lambda master, n, total: print(master.label)):
        print(outcome.master.label, outcome.count, outcome.error)
"""

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass

import pandas as pd
import requests

import core_listup_crypto
import core_listup_fx
import core_listup_stocks
import core_listup_us
from core_gather import latest_listed_stocks_csv
from core_markets import CRYPTO, FX, JP, US, Market

logger = logging.getLogger("core_masters")


@dataclass(frozen=True)
class Built:
    """作った一覧。"""
    name: str        # ファイルの名前(U2612.csv)
    count: int       # 載っている銘柄(ペア)の数
    note: str = ""   # ログに残す補足(取れなかった組み合わせ・追加銘柄のファイルの読めない行)


@dataclass(frozen=True)
class Master:
    """銘柄マスタ 1 つ。"""
    market: Market
    label: str                    # 画面・ログに出す名前
    manual: str                   # 自動で作れなかったときに案内する、手での作り方
    build: Callable[[], Built]    # 作る関数。作れなければ例外


@dataclass(frozen=True)
class Outcome:
    """マスタ 1 つを作った結果。"""
    master: Master
    built: Built | None = None
    error: str = ""               # 作れなかった理由

    @property
    def count(self) -> int:
        return self.built.count if self.built else 0


def _build_jp() -> Built:
    """listed_stocks にある data_j.xlsx を変換する(ホーム・データ更新で行う変換と同じ)。"""
    results = core_listup_stocks.update_listed()
    errors = " / ".join(f"{r.excel.name}: {r.error}" for r in results if r.error)
    try:
        path = latest_listed_stocks_csv(JP)
    except FileNotFoundError:
        raise ValueError(errors or "JPX の data_j.xlsx が listed_stocks フォルダにありません") from None
    return Built(path.name, len(pd.read_csv(path, dtype=str, encoding="utf-8-sig")), errors)


def _build_us() -> Built:
    path, listed, user = core_listup_us.update_us_listed()
    notes = [f"追加銘柄 {len(user.symbols)}"]
    if user.error:
        notes.append(f"追加銘柄のファイルを読めません: {user.error}")
    return Built(path.name, len(listed), "、".join(notes + user.problems))


def _pairs_note(missing: list[tuple[str, str]]) -> str:
    return f"取れなかった組み合わせ {len(missing)}: " + " ".join(f"{a}/{b}" for a, b in missing) if missing else ""


def _build_fx() -> Built:
    path, listed, missing = core_listup_fx.update_fx_listed()
    return Built(path.name, len(listed), _pairs_note(missing))


def _build_crypto() -> Built:
    path, listed, missing = core_listup_crypto.update_crypto_listed()
    return Built(path.name, len(listed), _pairs_note(missing))


MASTERS = [
    Master(JP, "東証", "「銘柄設定」の「JPX 更新手順」を見て、data_j.xlsx を置いてください", _build_jp),
    Master(US, "米国", "python core_listup_us.py", _build_us),
    Master(FX, "FX", "python core_listup_fx.py", _build_fx),
    Master(CRYPTO, "暗号通貨", "python core_listup_crypto.py", _build_crypto),
]


def missing_masters(masters: list[Master] | None = None) -> list[Master]:
    """一覧のファイルが 1 つもないマスタ(古いだけのものは含めない)。"""
    missing = []
    for master in MASTERS if masters is None else masters:
        try:
            latest_listed_stocks_csv(master.market)
        except FileNotFoundError:
            missing.append(master)
    return missing


def build_masters(masters: list[Master],
                  on_start: Callable[[Master, int, int], None] | None = None) -> list[Outcome]:
    """マスタを順に作る。1 つ失敗しても残りは続ける(例外は出さず、理由を Outcome.error に入れる)。

    on_start(マスタ, 何番目か(1 から), 全部の数) を、1 つ作り始めるたびに呼ぶ。数十秒かかることがある。
    """
    if not masters:
        return []
    logger.info("足りない銘柄マスタの自動生成を開始: %s", "・".join(m.label for m in masters))
    # core_listup_fx・core_listup_crypto は yfinance のログを止めたままにする。同じプロセスで続けてデータ更新をすると、
    # 失敗の理由(core_gather が yfinance のログから集める)が出なくなるので、終わったら元に戻す
    yf_logger = logging.getLogger("yfinance")
    level = yf_logger.level
    outcomes = []
    try:
        for number, master in enumerate(masters, start=1):
            if on_start:
                on_start(master, number, len(masters))
            started = time.time()
            try:
                built = master.build()
            except Exception as e:  # noqa: BLE001  通信の失敗・ページの形の変化・書き込みの失敗など。起動は止めない
                error = str(e) if isinstance(e, ValueError) else f"{type(e).__name__}: {e}"
                logger.warning("銘柄マスタ(%s)を作れません: %s", master.label, error)
                if isinstance(e, (requests.ConnectionError, requests.Timeout)):  # 原文は長いので、全文はログだけに残す
                    error = "通信できません(インターネットの接続を確かめてください)"
                outcomes.append(Outcome(master, error=error))
                continue
            logger.info("銘柄マスタ(%s)を作成: %s %s 件、所要 %.0f 秒%s", master.label, built.name,
                        f"{built.count:,}", time.time() - started, f"({built.note})" if built.note else "")
            outcomes.append(Outcome(master, built))
    finally:
        yf_logger.setLevel(level)
    failed = [o.master.label for o in outcomes if o.error]
    logger.info("銘柄マスタの自動生成を終了: 作成 %d、失敗 %d%s", len(outcomes) - len(failed), len(failed),
                f"({'・'.join(failed)}。次の起動でもう一度試します)" if failed else "")
    return outcomes


def _self_test() -> None:
    """ネットにつながずに、失敗しても続けること・ログの設定を戻すことを確かめる。"""
    def fail() -> Built:
        logging.getLogger("yfinance").setLevel(logging.CRITICAL)
        raise OSError("つながりません")

    logger.disabled = True
    before = logging.getLogger("yfinance").level
    started = []
    outcomes = build_masters([Master(US, "失敗", "", fail), Master(FX, "成功", "", lambda: Built("F2612.csv", 3))],
                             on_start=lambda master, n, total: started.append((master.label, n, total)))
    assert started == [("失敗", 1, 2), ("成功", 2, 2)], started
    assert outcomes[0].error == "OSError: つながりません" and outcomes[0].count == 0
    assert not outcomes[1].error and outcomes[1].count == 3
    assert logging.getLogger("yfinance").level == before
    assert build_masters([]) == []
    print("core_masters: すべての確認に通りました。")


if __name__ == "__main__":
    _self_test()

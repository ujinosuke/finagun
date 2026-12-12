"""データ更新の流れ(株価と会社指標)。ホーム画面(ToreCan.py)の「データを更新」から使う。GUI を含まない部分。

指示は pico_doc の pico_26121202_fundamentals_update_implementation.md(Phase 3)を参照。

順番(株価と会社指標は同時に取らない。どちらも Yahoo を使うので、アクセス制限を踏みにくくするため):
    1. 優先の銘柄の株価      ウォッチリストの全グループの銘柄 + 保有資産の日本株(重複なし。更新の対象にある銘柄だけ)
    2. 優先の銘柄の会社指標  そのうち東証・米国の株式で、未取得・取得から refresh_days 日より古い・失敗した銘柄
    3. 残りの株価            プライム → 残りの東証 → 米国・金利・FX・コモディティ・暗号通貨(渡された順)
    4. 残りの会社指標        東証の株式(ETF・REIT などを除く)と米国の株式(指数を除く)のうち、未取得・古い・
                             失敗した銘柄を、取得日時の古い順に update_limit 銘柄まで(東証・米国あわせて。
                             日時が同じ未取得の銘柄は東証が先。続きは次の更新で)
    refresh_days・update_limit は settings.json の fundamentals_refresh_days・fundamentals_update_limit。
株価のロック(gather.lock)は最初から最後まで持つ。会社指標は core_fundamentals の fundamentals.lock も持つ
(コマンドラインの --all が動いていれば、会社指標は取らずに理由を返す)。
会社指標がアクセス制限で止まったら、その回の会社指標(残りの分も)は取らない。株価の扱いは core_gather のまま。
中止すると、取り終えた分は保存したまま GatherCancelled を出す(次の更新で続きから取る)。

使い方(他のプログラムから):
    result = run_update(codes, on_progress=lambda stage, done, total: ..., cancel=event,
                        on_priority_done=lambda: ...)
    result.prices.results, result.fund_priority.saved, result.fund_rest.stopped
"""

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

import pandas as pd

import core_fundamentals
from core_asset_value import load_holdings
from core_fundamentals import FetchResult
from core_gather import (
    GATHER_LOCK, GatherBusy, GatherCancelled, Gatherer, gather, latest_listed_stocks_csv,
)
from core_markets import JP
from core_settings import acquire_lock, load_settings, release_lock
from core_watchlist import load_groups

# 進み具合の段階の名前(画面に出す)
PRICE_PRIORITY = "株価(ウォッチリスト・保有)"
FUND_PRIORITY = "会社指標(ウォッチリスト・保有)"
PRICE_REST = "株価(残り)"
FUND_REST = "会社指標(残り)"
PRIME_PREFIX = "プライム"  # 銘柄一覧の「市場・商品区分」(プライム(内国株式)・プライム(外国株式))


@dataclass
class UpdateResult:
    """データ更新の結果。"""
    prices: Gatherer = field(default_factory=Gatherer)         # 株価(優先と残りをまとめたもの)
    priority: list[str] = field(default_factory=list)          # 先に更新した銘柄(株価)
    fund_priority: FetchResult = field(default_factory=FetchResult)
    fund_rest: FetchResult = field(default_factory=FetchResult)
    fund_planned: tuple[int, int] = (0, 0)                     # 会社指標を取る予定だった銘柄数(優先, 残り)
    fund_remaining: int = 0                                    # 上限を超えて、次の更新に回した銘柄数
    elapsed: float = 0.0


def priority_codes() -> list[str]:
    """ウォッチリストの全グループの銘柄と、保有資産の日本株(重複なし。ウォッチリストの順、そのあと評価額の大きい順)。"""
    codes = []
    try:
        for group in load_groups():
            codes += group["codes"]
    except (OSError, ValueError):  # ウォッチリストが読めなくても、更新は続ける
        pass
    codes += list(load_holdings())
    return list(dict.fromkeys(codes))


def prime_codes() -> set[str]:
    """東証の銘柄一覧のうち、プライム市場の銘柄。"""
    listed = pd.read_csv(latest_listed_stocks_csv(JP), dtype=str, encoding="utf-8-sig")
    market = listed["市場・商品区分"].fillna("")
    return set(listed.loc[market.str.startswith(PRIME_PREFIX), "コード"].dropna())


def split_codes(codes: list[str], priority: list[str], prime: set[str]) -> tuple[list[str], list[str]]:
    """更新する銘柄を (優先, 残り) に分ける。優先は codes にある銘柄だけ。残りはプライムを先に、あとは渡された順。"""
    targets = list(dict.fromkeys(codes))
    included = set(targets)
    first = [c for c in priority if c in included]
    taken = set(first)
    rest = [c for c in targets if c not in taken]
    return first, [c for c in rest if c in prime] + [c for c in rest if c not in prime]


def fund_plan(priority: list[str], refresh_days: int, limit: int,
              stocks: list[str] | None = None) -> tuple[list[str], list[str], int]:
    """会社指標を取る銘柄 (優先, 残り(上限まで), 上限で次に回した数)。対象は東証と米国の株式。"""
    stocks = core_fundamentals.listed_stock_codes() if stocks is None else stocks
    stock_set = set(stocks)
    first = core_fundamentals.refresh_order([c for c in priority if c in stock_set], refresh_days=refresh_days)
    taken = set(priority)
    rest = core_fundamentals.refresh_order([c for c in stocks if c not in taken], refresh_days=refresh_days)
    return first, rest[:limit], max(len(rest) - limit, 0)


def run_update(codes: list[str], on_progress: Callable[[str, int, int], None] | None = None,
               cancel: threading.Event | None = None,
               on_priority_done: Callable[[], None] | None = None) -> UpdateResult:
    """株価と会社指標を、優先の銘柄から順に更新する(モジュールの説明の順番)。

    on_progress には (段階の名前, 処理済みの数, その段階の数) を渡す。優先の銘柄の株価と会社指標が終わったら
    on_priority_done を呼ぶ。別の画面で株価を更新中なら GatherBusy、中止されたら GatherCancelled を投げる。
    """
    started = time.time()
    settings = load_settings()  # ホームで設定を変えていることがあるので、読み直す
    if not acquire_lock(GATHER_LOCK):
        raise GatherBusy("別の画面(ホームやコマンドライン)でデータ更新を実行中です")
    try:
        result = UpdateResult()

        def progress(stage: str) -> Callable[[int, int], None] | None:
            if on_progress is None:
                return None
            return lambda done, total: on_progress(stage, done, total)

        def prices(stage: str, stage_codes: list[str]) -> None:
            if not stage_codes:
                return
            if on_progress is not None:
                on_progress(stage, 0, len(stage_codes))
            done = gather(stage_codes, on_progress=progress(stage), cancel=cancel, lock=False)
            result.prices.results.update(done.results)
            result.prices.reasons.update(done.reasons)

        def fundamentals(stage: str, stage_codes: list[str]) -> FetchResult:
            if not stage_codes:
                return FetchResult()
            if on_progress is not None:
                on_progress(stage, 0, len(stage_codes))
            fetched = core_fundamentals.fetch_and_save(stage_codes, on_progress=progress(stage), cancel=cancel)
            if fetched.cancelled:
                raise GatherCancelled()
            return fetched

        try:
            prime = prime_codes()
        except (OSError, KeyError, ValueError):  # 銘柄一覧が読めなければ、渡された順のまま
            prime = set()
        first, rest = split_codes(codes, priority_codes(), prime)
        result.priority = first
        try:
            fund_first, fund_rest, remaining = fund_plan(
                first, settings.fundamentals_refresh_days, settings.fundamentals_update_limit)
        except (OSError, KeyError, ValueError) as e:  # 東証の銘柄一覧が読めない
            fund_first, fund_rest, remaining = [], [], 0
            result.fund_priority = FetchResult(stopped=f"東証の銘柄一覧が読めないため、会社指標は取りません: {e}")
        result.fund_planned = (len(fund_first), len(fund_rest))
        result.fund_remaining = remaining

        prices(PRICE_PRIORITY, first)
        if fund_first:
            result.fund_priority = fundamentals(FUND_PRIORITY, fund_first)
        if on_priority_done is not None:
            on_priority_done()
        prices(PRICE_REST, rest)
        if result.fund_priority.stopped:  # アクセス制限・別の画面で取得中なら、残りの会社指標も取らない
            result.fund_rest = FetchResult(stopped=result.fund_priority.stopped)
        else:
            result.fund_rest = fundamentals(FUND_REST, fund_rest)
        result.elapsed = time.time() - started
        return result
    finally:
        release_lock(GATHER_LOCK)


def _self_test() -> None:
    """銘柄の並べ方を確かめる(通信しない)。python core_update.py"""
    first, rest = split_codes(["1301", "7203", "1305", "6758", "U_AAPL", "7203"], ["6758", "9999", "7203"],
                              {"7203", "1301"})
    assert first == ["6758", "7203"], first            # 更新の対象にない 9999 は入れない
    assert rest == ["1301", "1305", "U_AAPL"], rest    # プライム(1301)が先
    print("core_update: すべての確認に通りました。")


if __name__ == "__main__":
    _self_test()

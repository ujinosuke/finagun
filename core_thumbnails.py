"""スクリーニングのヒット銘柄の、ミニチャート(サムネイル)の PNG を作ってキャッシュする(GUI を含まない部分)。

指示は pico_261206_thumbnail-implementation-note.md。fina_screening.py のサムネイル一覧が使う。
core_chartstore.py はチャートの「状態」(表示の設定と図形)の JSON を扱うモジュールで、画像は扱わないので、
役割を分けてこのモジュールに置く。

描き方:
    詳細チャート(gui_chart.py の ChartFrame)の既定の表示の縮小版。
        価格の段   日足ローソク足 + SMA 5/25/75/200(常に表示)。チャートの既定でボリンジャーバンドが
                   オンなら重ねる。凡例は付けない(小さい絵では形を隠すので)
        出来高の段 出来高 + 20 本移動平均(価格:出来高 = 4:1 の高さ。詳細チャートと同じ比率)
                   FX は出来高がないので、この段を出さない(価格の段だけ。core_markets.has_volume)
    期間は直近 PERIOD_BARS 本(全銘柄で同じ)。縦軸は銘柄ごとに自動(形だけを見るので、絶対価格は比べない)
    縦横比は詳細チャートと同じ(11 : 6.5)。幅は WIDTH_PX(表示側で縮小する前提)
    シグナル発生日(合図の日)の足の上に ▼ の印を付ける。期間の外なら付けない
    色は全体設定(settings.json)の色の決まりに従う(core_settings.market_colors)
    ハートなどの印は焼き込まない(画面の側で重ねる)

キャッシュ:
    保存先は cache/thumbnails/(git 管理外)。ファイル名は
        <コード>_<データの最終日>_<合図の日>_<描き方のハッシュ>.png
    描き方のハッシュは、期間・色・ボリンジャーの有無・描き方の版(STYLE_VERSION)・株価 CSV の更新時刻から作る。
    データを更新したり設定を変えたりすると名前が変わるので、古い PNG は使われない。
    新しく作ったときは、同じ銘柄の古い PNG(データの最終日か描き方が違うもの)を消す(フォルダが増え続けないように)。
    合図の日だけが違うもの(スクリーニングの ▼ あり と、ウォッチリストの印なし など)は残す(互いに消し合わないように)。
    並べ替えや再表示では作り直さない(同じ名前のファイルがあればそれを返す)。

matplotlib は pyplot を使わず、Agg のキャンバスに直接描く(tkinter に依存しない。ヘッドレスで動く)。
描き終えたら Figure を片付け、メモリを溜めない。

使い方(他のプログラムから):
    path = make_thumbnail("7716", pd.Timestamp("2026-11-27"))
    paths = make_thumbnails([("7716", date1), ("7203", date2)], progress=lambda done, total, code: ...)
    make_thumbnails_parallel(items, style, on_result=lambda code, path: ..., cancel=event.is_set)  # 複数のプロセスで

確かめ方:
    python core_thumbnails.py 7716 7203 6758     # 作って出力先を表示する。2 回目はキャッシュを使う
"""

import hashlib
import math
import os
import sys
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ProcessPoolExecutor
from functools import partial
from dataclasses import dataclass
from pathlib import Path

import pandas as pd
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.collections import LineCollection, PolyCollection
from matplotlib.colors import to_rgba
from matplotlib.figure import Figure
from matplotlib.ticker import FuncFormatter, MaxNLocator

from core_gather import csv_path_for, load_last_row, load_saved
from core_indicators import BollingerBands, SMAEssential4, VolumeMA
from core_markets import has_volume, is_rate
from core_settings import APP_DIR, Settings, current_settings, market_colors

THUMBNAIL_DIR = APP_DIR / "cache" / "thumbnails"
STYLE_VERSION = 2      # 描き方を変えたら上げる(古い PNG を使わないように)
PERIOD_BARS = 120      # 描く足の本数(直近。約半年)
WIDTH_PX = 640         # PNG の幅(ピクセル)
ASPECT = 6.5 / 11      # 高さ ÷ 幅。詳細チャート(gui_chart の Figure(figsize=(11, 6.5)))と同じ
DPI = 100
BODY_HALF_WIDTH = 0.35  # ローソク足の実体の半分の幅(gui_chart と同じ)
PANE_HEIGHTS = (4, 1)   # 価格の段 : 出来高の段(gui_chart と同じ)
MARK_COLOR = "#2962ff"  # 合図の日の印(▼)。上昇・下落の意味の色ではないので market_colors には従わない
MARK_BAND = "#2962ff"   # 合図の日の足の後ろに敷く薄い帯
GRID_COLOR = "#e6e6e6"
# 金利(国債の利回り)の折れ線。gui_theme.ACCENT と同じ色(core_ からは gui_theme を読み込めないので値を写す)
RATE_LINE_COLOR = "#2563EB"
# まとめて作るときに同時に動かすプロセスの数と、1 つのプロセスにまとめて渡す銘柄数
WORKERS = max(1, min((os.cpu_count() or 2) - 1, 8))
CHUNK_SIZE = 4


@dataclass(frozen=True)
class ThumbnailStyle:
    """サムネイルの描き方。どれかが変わると、別のファイル名になる(作り直す)。"""
    period: int = PERIOD_BARS
    up_color: str = "#26a69a"
    down_color: str = "#ef5350"
    bollinger: bool = False

    def digest(self) -> str:
        text = f"{STYLE_VERSION}|{self.period}|{self.up_color}|{self.down_color}|{self.bollinger}|{WIDTH_PX}"
        return hashlib.sha1(text.encode()).hexdigest()[:8]


def current_style(settings: Settings | None = None) -> ThumbnailStyle:
    """全体設定(settings.json)から描き方を決める。色の決まりと、チャートの既定のボリンジャーバンド。"""
    settings = settings or current_settings()
    up, down = market_colors(settings)
    bollinger = settings.chart_defaults.get("bollinger") is True
    return ThumbnailStyle(up_color=up, down_color=down, bollinger=bollinger)


def _file_name(code: str, last_date: pd.Timestamp, signal_date: pd.Timestamp | None, style: ThumbnailStyle,
               data_mtime: int) -> str:
    signal = f"{signal_date:%Y%m%d}" if signal_date is not None else "none"
    # CSV の更新時刻も混ぜる(同じ最終日のまま、データを取り直したときにも作り直す)
    digest = hashlib.sha1(f"{style.digest()}|{data_mtime}".encode()).hexdigest()[:10]
    return f"{code}_{last_date:%Y%m%d}_{signal}_{digest}.png"


def cached_path(code: str, signal_date: pd.Timestamp | None, style: ThumbnailStyle | None = None) -> Path | None:
    """今のデータと描き方で使うファイルの場所(まだ作っていなくても返す)。データがない銘柄は None。

    株価 CSV の最後の行だけを読むので速い。
    """
    csv_path = csv_path_for(code)
    last = load_last_row(csv_path)
    if last is None:
        return None
    style = style or current_style()
    return THUMBNAIL_DIR / _file_name(code, last.name, _day(signal_date), style, csv_path.stat().st_mtime_ns)


def make_thumbnail(code: str, signal_date: pd.Timestamp | None, style: ThumbnailStyle | None = None,
                   force: bool = False) -> Path | None:
    """1 銘柄のサムネイルを作り、PNG の場所を返す。同じ条件のファイルがあれば作らずにそれを返す。

    データがない銘柄は None。force なら、あっても作り直す。
    """
    style = style or current_style()
    path = cached_path(code, signal_date, style)
    if path is None:
        return None
    if path.exists() and not force:
        return path
    daily = load_saved(csv_path_for(code))
    if daily is None or daily.dropna().empty:
        return None
    THUMBNAIL_DIR.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.stem + ".tmp.png")
    if is_rate(code):  # 金利は折れ線(出来高の段・合図の印なし)。描き分けは core_markets のカテゴリで決める
        render_rate(daily.dropna(), style, temporary)
    else:
        render(daily.dropna(), _day(signal_date), style, temporary, with_volume=has_volume(code))
    temporary.replace(path)
    _remove_old(code, keep=path)
    return path


def thumbnail_job(style: ThumbnailStyle, item: tuple[str, pd.Timestamp | None]) -> tuple[str, str | None]:
    """1 銘柄のサムネイルを作り、(コード, PNG の場所) を返す。作れなければ場所は None。

    make_thumbnails_parallel が別のプロセスで動かすので、例外は外に出さない。
    """
    code, signal_date = item
    try:
        path = make_thumbnail(code, signal_date, style)
    except Exception:  # noqa: BLE001  壊れた CSV など。その銘柄は画像なしにして次へ進む
        path = None
    return code, None if path is None else str(path)


def make_thumbnails_parallel(items: Iterable[tuple[str, pd.Timestamp | None]], style: ThumbnailStyle,
                             on_result: Callable[[str, Path | None], None],
                             cancel: Callable[[], bool] | None = None) -> None:
    """(銘柄コード, 合図の日) のリストのサムネイルを、複数のプロセスで作る。1 銘柄ごとに on_result(コード, 場所) を呼ぶ。

    作ってあるもの(キャッシュ)はその場で返し、残りだけをプロセスに渡す(全部キャッシュならプロセスを起動しない)。
    cancel() が True を返したら、そこで止める。画面のプログラムが、別のスレッドから呼ぶ想定。
    """
    missing = []
    for code, signal_date in items:
        if cancel is not None and cancel():
            return
        path = cached_path(code, signal_date, style)
        if path is not None and path.exists():
            on_result(code, path)
        else:
            missing.append((code, signal_date))
    if not missing:
        return
    with ProcessPoolExecutor(max_workers=min(WORKERS, len(missing))) as pool:
        for code, path in pool.map(partial(thumbnail_job, style), missing, chunksize=CHUNK_SIZE):
            if cancel is not None and cancel():
                pool.shutdown(wait=False, cancel_futures=True)
                return
            on_result(code, None if path is None else Path(path))


def make_thumbnails(items: Iterable[tuple[str, pd.Timestamp | None]],
                    progress: Callable[[int, int, str], None] | None = None,
                    cancel: Callable[[], bool] | None = None,
                    style: ThumbnailStyle | None = None) -> dict[str, Path]:
    """(銘柄コード, 合図の日) のリストのサムネイルをまとめて作り、{コード: PNG の場所} を返す。

    1 銘柄ごとに progress(作り終えた数, 全体の数, コード) を呼ぶ。cancel() が True を返したら、そこで止める。
    データがない・描けなかった銘柄は、戻り値に入れない(1 銘柄の失敗で全体を止めない)。
    """
    items = list(items)
    style = style or current_style()
    paths: dict[str, Path] = {}
    for done, (code, signal_date) in enumerate(items, 1):
        if cancel is not None and cancel():
            break
        try:
            path = make_thumbnail(code, signal_date, style)
        except Exception:  # noqa: BLE001  壊れた CSV など。その銘柄は画像なしにして次へ進む
            path = None
        if path is not None:
            paths[code] = path
        if progress is not None:
            progress(done, len(items), code)
    return paths


def render(daily: pd.DataFrame, signal_date: pd.Timestamp | None, style: ThumbnailStyle, path: Path,
           with_volume: bool = True) -> None:
    """日足の直近 style.period 本を描いて、PNG に保存する。with_volume が False なら出来高の段を出さない(FX)。"""
    # 移動平均は期間より前の足も使って計算し、描くのは直近の分だけにする(左端で線が切れないように)
    sma = SMAEssential4().compute(daily)
    bands = BollingerBands().compute(daily) if style.bollinger else None
    volume_ma = VolumeMA().compute(daily)
    bars = daily.iloc[-style.period:]
    rows = slice(len(daily) - len(bars), None)
    n = len(bars)
    x = range(n)
    colors = [style.up_color if c >= o else style.down_color for o, c in zip(bars["Open"], bars["Close"])]

    width_in = WIDTH_PX / DPI
    fig = Figure(figsize=(width_in, width_in * ASPECT), dpi=DPI)
    FigureCanvasAgg(fig)
    try:
        if with_volume:
            grid = fig.add_gridspec(2, 1, height_ratios=PANE_HEIGHTS, hspace=0.04)
            ax = fig.add_subplot(grid[0])
            ax_vol = fig.add_subplot(grid[1], sharex=ax)
            panes = (ax, ax_vol)
        else:
            ax = fig.add_subplot(1, 1, 1)
            ax_vol = None
            panes = (ax,)
        bottom = panes[-1]  # 日付を出す段
        fig.subplots_adjust(left=0.06, right=0.89, top=0.97, bottom=0.08)
        for a in panes:
            a.yaxis.tick_right()
            a.grid(True, color=GRID_COLOR, linewidth=0.5)
            a.set_axisbelow(True)
            a.tick_params(labelsize=7, length=2, pad=2)
        if ax_vol is not None:
            ax.tick_params(labelbottom=False)

        # ローソク足
        w = BODY_HALF_WIDTH
        wicks = [((i, lo), (i, hi)) for i, (lo, hi) in enumerate(zip(bars["Low"], bars["High"]))]
        bodies = [((i - w, o), (i - w, c), (i + w, c), (i + w, o)) for i, (o, c) in enumerate(zip(bars["Open"], bars["Close"]))]
        ax.add_collection(LineCollection(wicks, colors=colors, linewidths=0.7))
        ax.add_collection(PolyCollection(bodies, facecolors=colors, edgecolors=colors, linewidths=0.5))

        # 移動平均線(・ボリンジャーバンド)
        lines = [sma.iloc[rows]]
        if bands is not None:
            visible = bands.iloc[rows]
            for fill in BollingerBands.fills:
                ax.fill_between(x, visible[fill.upper], visible[fill.lower], color=to_rgba(fill.color, fill.alpha),
                                linewidth=0, zorder=0.8)
            for column, s in BollingerBands.lines.items():
                ax.plot(x, visible[column], color=s.color, linewidth=s.width * 0.8, zorder=1.5)
            lines.append(visible)
        for column, s in SMAEssential4.lines.items():
            ax.plot(x, sma[column].iloc[rows], color=s.color, linewidth=s.width * 0.8, zorder=1.5)

        # 縦軸は見えている足と線に合わせる(gui_chart の _set_view と同じ考え方)
        low, high = bars["Low"].min(), bars["High"].max()
        values = pd.concat(lines, axis=1).to_numpy().ravel()
        values = values[~pd.isna(values)]
        if values.size:
            low, high = min(low, values.min()), max(high, values.max())
        pad = (high - low) * 0.05 or high * 0.01 or 1
        ax.set_xlim(-1, n + 1)
        ax.set_ylim(low - pad, high + pad * 2.5)  # 上は ▼ の印の分だけ広めに空ける

        # 出来高
        if ax_vol is not None:
            volumes = [((i - w, 0), (i - w, v), (i + w, v), (i + w, 0)) for i, v in enumerate(bars["Volume"])]
            ax_vol.add_collection(PolyCollection(volumes, facecolors=colors, edgecolors=colors, linewidths=0.5))
            for column, s in VolumeMA.lines.items():
                ax_vol.plot(x, volume_ma[column].iloc[rows], color=s.color, linewidth=s.width * 0.8, zorder=1.5)
            ax_vol.set_ylim(0, max(bars["Volume"].max(), 1) * 1.1)
            ax_vol.yaxis.set_major_locator(MaxNLocator(nbins=2))
            ax_vol.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v / 1e6:g}M"))
            if bars["Volume"].max() <= 0:  # 出来高のない指数(^VIX など)は、目盛りを出さない
                ax_vol.set_yticks([])
        ax.yaxis.set_major_locator(MaxNLocator(nbins=5))
        if high >= 1e6:  # BTC/JPY のように大きい値は、軸の外の「1e7」の表記にせず、100 万単位(12.5M)で出す
            ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v / 1e6:g}M"))

        # 横軸は足の番号(休日の隙間を作らない)。日付は下の段にだけ出す
        dates = bars.index
        bottom.xaxis.set_major_locator(MaxNLocator(nbins=5, integer=True))
        bottom.xaxis.set_major_formatter(FuncFormatter(
            lambda v, _: f"{dates[round(v)]:%Y/%m/%d}" if 0 <= round(v) < n else ""))

        # 合図の日の印(足の上に ▼。後ろに薄い帯を敷いて、出来高の段でも位置が分かるようにする)
        if signal_date is not None and signal_date in dates:
            i = dates.get_loc(signal_date)
            for a in panes:
                a.axvspan(i - 0.5, i + 0.5, color=MARK_BAND, alpha=0.12, linewidth=0, zorder=0.5)
            ax.plot([i], [bars["High"].iloc[i] + pad * 0.9], marker="v", markersize=8, color=MARK_COLOR,
                    markeredgecolor="white", markeredgewidth=0.6, linestyle="none", zorder=3)

        fig.savefig(path, dpi=DPI, format="png", facecolor="white")
    finally:
        fig.clear()  # pyplot を使わないので登録はされないが、線などをすぐに手放す
        del fig


def render_rate(daily: pd.DataFrame, style: ThumbnailStyle, path: Path) -> None:
    """金利(利回り %)の直近 style.period 本を、終値の折れ線で描いて PNG に保存する。

    ローソク足・移動平均・出来高の段・合図の印は描かない。大きさと余白は株価のサムネイルと同じ。
    """
    bars = daily.iloc[-style.period:]
    n = len(bars)
    width_in = WIDTH_PX / DPI
    fig = Figure(figsize=(width_in, width_in * ASPECT), dpi=DPI)
    FigureCanvasAgg(fig)
    try:
        ax = fig.add_subplot()
        fig.subplots_adjust(left=0.06, right=0.89, top=0.97, bottom=0.08)
        ax.yaxis.tick_right()
        ax.grid(True, color=GRID_COLOR, linewidth=0.5)
        ax.set_axisbelow(True)
        ax.tick_params(labelsize=7, length=2, pad=2)
        ax.plot(range(n), bars["Close"], color=RATE_LINE_COLOR, linewidth=1.2)
        low, high = bars["Close"].min(), bars["Close"].max()
        pad = (high - low) * 0.08 or abs(high) * 0.02 or 0.05
        ax.set_xlim(-1, n + 1)
        ax.set_ylim(low - pad, high + pad)
        ax.yaxis.set_major_locator(MaxNLocator(nbins=5))
        ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:.2f}%"))
        dates = bars.index
        ax.xaxis.set_major_locator(MaxNLocator(nbins=5, integer=True))
        ax.xaxis.set_major_formatter(FuncFormatter(
            lambda v, _: f"{dates[round(v)]:%Y/%m/%d}" if 0 <= round(v) < n else ""))
        fig.savefig(path, dpi=DPI, format="png", facecolor="white")
    finally:
        fig.clear()
        del fig


def _day(date) -> pd.Timestamp | None:
    """日付を日の始まりにそろえる(ファイル名と、足の日付との突き合わせのため)。"""
    if date is None or (isinstance(date, float) and math.isnan(date)):
        return None
    return pd.Timestamp(date).normalize()


def _remove_old(code: str, keep: Path) -> None:
    """同じ銘柄の古い PNG を消す(データの更新や設定の変更で、使われなくなったもの)。

    ファイル名は <コード>_<最終日>_<合図の日>_<ハッシュ>.png。最終日とハッシュが keep と同じもの
    (合図の日だけが違う、今も使うもの)は残す。
    米国の銘柄はコードに _ を含む(U_AAPL)ので、コードの後ろだけを _ で分ける。
    """
    def parts_of(path: Path) -> list[str]:
        return path.stem[len(code) + 1:].split("_")  # [最終日, 合図の日, ハッシュ]

    last, _, digest = parts_of(keep)
    for old in THUMBNAIL_DIR.glob(f"{code}_*.png"):
        parts = parts_of(old)
        current = len(parts) == 3 and parts[0] == last and parts[2] == digest
        if old != keep and not current:
            try:
                old.unlink()
            except OSError:
                pass  # ほかのプログラムが開いているなど。次の機会に消す


def _main(codes: list[str]) -> None:
    """確かめ用: 各銘柄の 5 本前の足を合図の日として作り、出力先と時間を表示する。2 回作ってキャッシュを確かめる。"""
    items = []
    for code in codes:
        daily = load_saved(csv_path_for(code))
        if daily is None:
            print(f"{code}: データがありません")
            continue
        items.append((code, daily.dropna().index[-6]))
    for attempt in ("1 回目", "2 回目"):
        start = time.perf_counter()
        paths = make_thumbnails(items)
        elapsed = time.perf_counter() - start
        print(f"{attempt}: {len(paths)} 枚 {elapsed:.2f} 秒({elapsed / max(len(items), 1):.3f} 秒/枚)")
    for code, signal_date in items:
        print(f"  {code} 合図の日 {signal_date:%Y-%m-%d} -> {paths.get(code)}")


if __name__ == "__main__":
    _main(sys.argv[1:] or ["7716"])

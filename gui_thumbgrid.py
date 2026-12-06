"""サムネイル(ミニチャートの PNG)を、縦にスクロールする格子に並べる部品。

指示は pico_26120600_thumbnail-implementation-note.md(Phase 2)と
pico_26120601_watchlist-thumbnail-implementation-note.md。
fina_screening.py のサムネイル一覧と、fina_watchlist.py のグループ表示が使う。
PNG は core_thumbnails.py が作ったものを読み、セルの幅に合わせて縮小して表示する(元の PNG は作り直さない)。
PNG を作るのも、この部品が別のスレッドで進める(generate。進み具合は呼ぶ側に知らせる)。

1 つのセル:
    チャートの画像    クリックで on_open(コード)。付いている印を左上に重ねて出す(PNG には焼き込まない)
    銘柄名・コード
    説明の行          点灯したシグナルと合図の日など(呼ぶ側が決める文字)
    印のボタン        ♥ ハート / ✔ いいね / ▲ 上げ / ▼ 下げ。クリックで on_toggle(コード, 印)。
                      付いている印は色付き、付いていない印は灰色
    「チャートへ」    on_open(コード)
    右クリック        on_menu(event, コード)

出す印と「チャートへ」のボタンは、コンストラクタの引数で決める(呼ぶ側ごとの分岐はこの部品に作らない):
    ThumbnailGrid(..., marks=("heart", "up", "down"), chart_button=True)   # ウォッチリスト(いいねを出さない)
印の状態は呼ぶ側が持つ(一覧と共有したり、保存したりするため)。この部品は表示するだけで、
変わったら update_marks() で知らせてもらう。付け外しの決まり(上げと下げはどちらか 1 つ)は toggled() にまとめる。

いいねの印は ✔(U+2714)。👍 は Tcl 8.6 では BMP の外の文字で、環境によって出ないことがあるので使わない。
"""

import queue
import threading
import tkinter as tk
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from tkinter import ttk

from PIL import Image, ImageTk

from core_settings import market_colors
from core_thumbnails import ThumbnailStyle, make_thumbnails_parallel
from gui_theme import BORDER, CARD, DISABLED, PAD, TEXT_MUTED, fonts

# 印の名前 -> (記号, 説明)。並びはボタンの並び
MARKS = {
    "heart": ("♥", "ハート(本命)"),
    "like": ("✔", "いいね(悪くない)"),
    "up": ("▲", "上げ(上がりそう)"),
    "down": ("▼", "下げ(下がりそう)"),
}
HEART_COLOR = "#e91e63"
LIKE_COLOR = "#f59e0b"
ASPECT = 6.5 / 11          # 画像の高さ ÷ 幅(core_thumbnails.ASPECT と同じ)
MIN_IMAGE_WIDTH = 160
RELAYOUT_DELAY = 150       # 幅が変わってから並べ直すまでの待ち時間(ミリ秒)
POLL_INTERVAL = 100        # 作った画像を画面に反映する間隔(ミリ秒)


def toggled(on: set[str], mark: str) -> set[str]:
    """印 mark を付け外ししたあとの印の集まり(on は変えない)。

    ハート・いいねは別々に付け外しする。上げ・下げはどちらか 1 つ(片方を付けるともう片方は外れる)。
    付いている印をもう一度押すと外れる。
    """
    result = set(on)
    if mark in result:
        result.discard(mark)
    else:
        result.add(mark)
        if mark in ("up", "down"):
            result.discard("down" if mark == "up" else "up")
    return result


def mark_colors() -> dict[str, str]:
    """印の色。上げ・下げは全体設定の上昇・下落の色(core_settings.market_colors)。"""
    up, down = market_colors()
    return {"heart": HEART_COLOR, "like": LIKE_COLOR, "up": up, "down": down}


@dataclass
class ThumbItem:
    """格子に並べる 1 銘柄。"""
    code: str
    title: str                 # 銘柄名・コード
    detail: str = ""           # 説明の行(シグナルと合図の日など)
    image: Path | None = None  # PNG の場所。まだなければ None(「作成中」と出す)


@dataclass
class _Cell:
    frame: ttk.Frame
    canvas: tk.Canvas
    detail: ttk.Label
    buttons: dict[str, tk.Label] = field(default_factory=dict)
    photo: ImageTk.PhotoImage | None = None  # 表示中の画像(参照を持っていないと消える)
    photo_key: tuple | None = None           # (PNG の場所, 幅)。同じなら縮小し直さない


class ThumbnailGrid(ttk.Frame):
    """サムネイルを columns 列の格子に並べ、縦にスクロールする部品。"""

    def __init__(self, master, *, on_open: Callable[[str], None], on_toggle: Callable[[str, str], None],
                 on_menu: Callable[[object, str], None] | None = None, columns: int = 2,
                 marks: Sequence[str] = tuple(MARKS), chart_button: bool = True):
        """marks: 出す印(MARKS の名前。並びは MARKS の順)。chart_button: 「チャートへ」のボタンを出すか。"""
        super().__init__(master)
        self.on_open, self.on_toggle, self.on_menu = on_open, on_toggle, on_menu
        self.columns = columns
        self.shown_marks = tuple(m for m in MARKS if m in marks)
        self.chart_button = chart_button
        self.images: dict[str, Path | None] = {}  # 作った画像(コード -> 場所。作れなかった銘柄は None)
        self._job = None                         # 作成中の印(止めたら None)
        self._cancel: threading.Event | None = None
        self.items: list[ThumbItem] = []
        self.marks: dict[str, set[str]] = {}
        self.cells: dict[str, _Cell] = {}
        self.selected: str | None = None
        self.colors = mark_colors()
        self.font = fonts(self)
        self._width = 0          # 今の並びを作ったときの幅
        self._relayout_job = None

        self.canvas = tk.Canvas(self, highlightthickness=0, background=CARD)
        scrollbar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.inner = ttk.Frame(self.canvas, style="CardInner.TFrame")
        self.window = self.canvas.create_window(0, 0, window=self.inner, anchor="nw")
        self.inner.bind("<Configure>", lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", self._on_resize)
        self.message = ttk.Label(self.inner, style="CardMuted.TLabel")
        self._bind_wheel(self.canvas)
        self._bind_wheel(self.inner)

    # ---- 外から使う ----

    def set_items(self, items: list[ThumbItem], marks: dict[str, set[str]], message: str = "") -> None:
        """並べる銘柄を入れ替える(並び順もこの順)。items が空なら message を出す。"""
        self.items, self.marks = list(items), marks
        for item in self.items:  # 作ってある画像があれば使う
            if item.image is None and self.images.get(item.code) is not None:
                item.image = self.images[item.code]
        for cell in self.cells.values():
            cell.frame.destroy()
        self.cells = {}
        self.message.grid_forget()
        if not self.items:
            self.message.configure(text=message)
            self.message.grid(row=0, column=0, padx=PAD * 2, pady=PAD * 2, sticky="w")
        for item in self.items:
            self.cells[item.code] = self._make_cell(item)
        self._layout()
        self.canvas.yview_moveto(0)

    def set_columns(self, columns: int) -> None:
        if columns != self.columns:
            self.columns = columns
            self._layout()

    def set_image(self, code: str, path: Path | None) -> None:
        """画像ができたら呼ぶ。並べている銘柄なら、その場で差し替える。"""
        for item in self.items:
            if item.code == code:
                item.image = path
                if code in self.cells:
                    self._draw_image(item, self.cells[code], self._image_width())
                return

    # ---- 画像の作成 ----

    @property
    def generating(self) -> bool:
        return self._job is not None

    def missing(self, codes) -> list[str]:
        """codes のうち、まだ画像を作っていない(作ろうとしていない)銘柄。"""
        return [c for c in codes if c not in self.images]

    def generate(self, items: list[tuple[str, object]], style: ThumbnailStyle,
                 on_progress: Callable[[int, int], None] | None = None,
                 on_done: Callable[[], None] | None = None) -> None:
        """(コード, 合図の日) の画像を別のスレッドで作り始める。作っている途中のものは止める。

        1 枚できるごとに格子の画像を差し替え、on_progress(できた数, 全体の数) を呼ぶ。終わったら on_done()。
        作ってあるもの(キャッシュ)はすぐに返る(core_thumbnails.make_thumbnails_parallel)。
        """
        self.cancel_generation()
        if not items:
            if on_done is not None:
                on_done()
            return
        job, cancel, results = object(), threading.Event(), queue.Queue()
        self._job, self._cancel = job, cancel

        def work():
            try:
                make_thumbnails_parallel(items, style, lambda code, path: results.put((code, path)), cancel.is_set)
            except Exception:  # noqa: BLE001  プロセスを起動できないなど。画像なしのまま使える
                pass
            finally:
                results.put(None)

        threading.Thread(target=work, daemon=True).start()
        self.after(POLL_INTERVAL, self._poll, job, results, len(items), 0, on_progress, on_done)

    def cancel_generation(self) -> None:
        """作っている途中の画像を止める(作り終えた分は残す)。"""
        if self._cancel is not None:
            self._cancel.set()
        self._job = self._cancel = None

    def clear_images(self) -> None:
        """作った画像の記録を消す(別の結果を並べるとき。ファイルのキャッシュは残る)。"""
        self.cancel_generation()
        self.images = {}

    def _poll(self, job, results: queue.Queue, total: int, done: int, on_progress, on_done) -> None:
        if job is not self._job:  # 止めた、または新しく作り始めた
            return
        finished = False
        while True:
            try:
                result = results.get_nowait()
            except queue.Empty:
                break
            if result is None:
                finished = True
                break
            code, path = result
            self.images[code] = path
            self.set_image(code, path)
            done += 1
        if on_progress is not None:
            on_progress(done, total)
        if finished:
            self._job = self._cancel = None
            if on_done is not None:
                on_done()
        else:
            self.after(POLL_INTERVAL, self._poll, job, results, total, done, on_progress, on_done)

    # ---- 印 ----

    def update_marks(self, code: str) -> None:
        """銘柄の印が変わったら呼ぶ(ボタンの色と、画像に重ねた印を直す)。"""
        cell = self.cells.get(code)
        if cell is None:
            return
        on = self.marks.get(code, set())
        for mark, button in cell.buttons.items():
            button.configure(foreground=self.colors[mark] if mark in on else DISABLED)
        self._draw_overlay(code, cell)

    def select(self, code: str | None, see: bool = True) -> None:
        """選んでいる銘柄の枠を目立たせる。see なら、見える位置までスクロールする。"""
        if self.selected in self.cells:
            self.cells[self.selected].frame.configure(style="Card.TFrame")
        self.selected = code
        cell = self.cells.get(code)
        if cell is None:
            return
        cell.frame.configure(style="SelectedCard.TFrame")
        if see:
            self.after_idle(lambda: self._see(cell.frame))

    # ---- セル ----

    def _make_cell(self, item: ThumbItem) -> _Cell:
        frame = ttk.Frame(self.inner, style="Card.TFrame", padding=4)
        canvas = tk.Canvas(frame, highlightthickness=0, background=CARD, cursor="hand2")
        canvas.pack(side="top", fill="x")
        title = ttk.Label(frame, text=item.title, style="Card.TLabel", font=self.font["body_bold"], anchor="w")
        title.pack(side="top", fill="x", pady=(4, 0))
        detail = ttk.Label(frame, text=item.detail, style="CardMuted.TLabel", justify="left", anchor="w")
        detail.pack(side="top", fill="x")
        bar = ttk.Frame(frame, style="CardInner.TFrame")
        bar.pack(side="top", fill="x", pady=(4, 0))
        cell = _Cell(frame, canvas, detail)
        on = self.marks.get(item.code, set())
        for mark in self.shown_marks:
            symbol = MARKS[mark][0]
            button = tk.Label(bar, text=symbol, font=(self.font["body"][0], 14), background=CARD, cursor="hand2",
                              foreground=self.colors[mark] if mark in on else DISABLED, padx=4)
            button.pack(side="left")
            button.bind("<Button-1>", lambda e, c=item.code, m=mark: self.on_toggle(c, m))
            cell.buttons[mark] = button
        if self.chart_button:
            ttk.Button(bar, text="チャートへ", command=lambda c=item.code: self.on_open(c)).pack(side="right")

        canvas.bind("<Button-1>", lambda e, c=item.code: self.on_open(c))
        for widget in (frame, canvas, title, detail, bar, *cell.buttons.values()):
            self._bind_wheel(widget)
            if self.on_menu is not None:
                widget.bind("<Button-3>", lambda e, c=item.code: self.on_menu(e, c))
        return cell

    def _image_width(self) -> int:
        width = self.canvas.winfo_width()
        gaps = PAD * (self.columns + 1) + 12 * self.columns  # セルの間の余白と、セルの枠・内側の余白
        return max((width - gaps) // self.columns, MIN_IMAGE_WIDTH)

    def _layout(self) -> None:
        """セルを columns 列に並べ直し、画像をセルの幅に合わせる。"""
        self._width = self.canvas.winfo_width()
        image_width = self._image_width()
        for column in range(3):
            self.inner.columnconfigure(column, weight=1 if column < self.columns else 0, uniform="cell"
                                       if column < self.columns else "")
        for i, item in enumerate(self.items):
            cell = self.cells[item.code]
            cell.frame.grid(row=i // self.columns, column=i % self.columns, padx=(PAD, 0), pady=(PAD, 0),
                            sticky="nsew")
            cell.detail.configure(wraplength=image_width)
            self._draw_image(item, cell, image_width)
        self.inner.update_idletasks()
        self.canvas.itemconfigure(self.window, width=self.canvas.winfo_width())
        if self.selected in self.cells:
            self.cells[self.selected].frame.configure(style="SelectedCard.TFrame")

    def _draw_image(self, item: ThumbItem, cell: _Cell, width: int) -> None:
        height = round(width * ASPECT)
        cell.canvas.configure(width=width, height=height)
        key = (item.image, width)
        if key != cell.photo_key:
            cell.canvas.delete("all")
            cell.photo, cell.photo_key = None, key
            if item.image is not None:
                try:
                    with Image.open(item.image) as image:
                        cell.photo = ImageTk.PhotoImage(image.resize((width, height), Image.Resampling.LANCZOS))
                except OSError:
                    cell.photo = None
            if cell.photo is not None:
                cell.canvas.create_image(0, 0, image=cell.photo, anchor="nw")
            else:
                cell.canvas.create_rectangle(0, 0, width, height, fill="#F9FAFB", outline=BORDER)
                text = "チャートを作成中…" if item.image is None else "画像を読めません"
                cell.canvas.create_text(width // 2, height // 2, text=text, fill=TEXT_MUTED, font=self.font["small"])
        self._draw_overlay(item.code, cell)

    def _draw_overlay(self, code: str, cell: _Cell) -> None:
        """付いている印を、画像の左上に重ねて出す。"""
        cell.canvas.delete("overlay")
        on = [mark for mark in self.shown_marks if mark in self.marks.get(code, set())]
        if not on:
            return
        x = 6
        for mark in on:
            text = cell.canvas.create_text(x + 4, 6, text=MARKS[mark][0], anchor="nw", fill=self.colors[mark],
                                           font=(self.font["body"][0], 13, "bold"), tags="overlay")
            x1, y0, x2, y1 = cell.canvas.bbox(text)
            back = cell.canvas.create_rectangle(x1 - 3, y0 - 1, x2 + 3, y1 + 1, fill="white", outline=BORDER,
                                                tags="overlay")
            cell.canvas.tag_lower(back, text)
            x = x2 + 6

    # ---- スクロールと大きさの変化 ----

    def _on_resize(self, event) -> None:
        self.canvas.itemconfigure(self.window, width=event.width)
        if abs(event.width - self._width) < 8:
            return
        if self._relayout_job is not None:
            self.after_cancel(self._relayout_job)
        self._relayout_job = self.after(RELAYOUT_DELAY, self._relayout)

    def _relayout(self) -> None:
        self._relayout_job = None
        self._layout()

    def _bind_wheel(self, widget: tk.Misc) -> None:
        widget.bind("<MouseWheel>", self._on_wheel)

    def _on_wheel(self, event) -> None:
        if self.inner.winfo_height() > self.canvas.winfo_height():
            self.canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")

    def _see(self, widget: tk.Misc) -> None:
        """widget が見える位置までスクロールする。"""
        total = self.inner.winfo_height()
        if total <= 0:
            return
        top, height = widget.winfo_y(), widget.winfo_height()
        view_top, view_bottom = (f * total for f in self.canvas.yview())
        if top < view_top:
            self.canvas.yview_moveto(max(top - PAD, 0) / total)
        elif top + height > view_bottom:
            self.canvas.yview_moveto((top + height + PAD - (view_bottom - view_top)) / total)

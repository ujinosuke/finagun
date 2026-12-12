"""ウォッチリストのエクスポート・インポート(CSV。GUI を含まない部分)。

画面(ファイルの選択・取り込みの確認)は fina_watchlist.py。保存ファイルの読み書きは core_watchlist.py。

エクスポートの形(UTF-8 BOM 付き。Excel で開いても文字化けしない):
    グループ,コード,銘柄名,ハート,上げ,下げ
    半導体,8035,東京エレクトロン,1,,
    米国,U_AAPL,Apple Inc.,,1,
コードは ToreCan の銘柄キー(7203・U_AAPL・F_USDJPY など。取り込み直したときに取り違えない形)。
印の列は付いていれば 1、なければ空。保有一覧(固定のグループ)は書き出さない(呼び出し側が渡さない)。

インポートで受け付ける形:
    - エクスポートした CSV(見出し行に「コード」がある CSV)。「グループ」の列があればそのグループに
      (なければ作る)、なければ取り込み先に選んだグループに入れる。「ハート」「上げ」「下げ」の列があれば印も取り込む
    - コードだけが並んだ CSV・テキスト(1 行 1 コード、カンマ・タブ・空白区切りでも可。見出し行はあってもなくてもよい)
コードは 7203・7203.T・AAPL・U_AAPL・^GSPC・USDJPY・USD/JPY・F_USDJPY・BTC/JPY・GC=F の形を受け付ける
(core_markets.parse_code と、銘柄検索・入力と同じ順で探す。東証 → 米国 → 金利 → FX → コモディティ → 暗号通貨)。
登録済みの銘柄は重複させない。見つからないコードや読めない行は、行番号と内容を記録して飛ばす(止めない)。
見つからないコードのうち米国のティッカーの形のもの(unknown_tickers)は、画面で選べば Yahoo で調べて
米国の追加銘柄(core_user_symbols.py)に登録してから取り込める(fina_watchlist.py)。
印は足すだけ(CSV で空でも、付いている印は外さない)。上げと下げはどちらか 1 つなので、CSV の向きを優先する。

使い方(他のプログラムから):
    write_export(path, groups, marks, names)
    items, problems = parse_import(read_import_text(path))
    plan = plan_import(items, problems, load_groups(), load_marks(), "ウォッチリスト", code_resolver(known))
    apply_import(plan)
"""

import csv
import io
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from core_markets import parse_code
from core_watchlist import (
    FORMAT_VERSION, MARK_NAMES, RESERVED_NAMES, parse_groups, parse_marks, read_watchlist, write_watchlist,
)

EXPORT_COLUMNS = ["グループ", "コード", "銘柄名", "ハート", "上げ", "下げ"]
MARK_COLUMNS = {"ハート": "heart", "上げ": "up", "下げ": "down"}  # 印の列 -> 印の名前(core_watchlist.MARK_NAMES)
OPPOSITE = {"up": "down", "down": "up"}  # どちらか 1 つしか付けない印
# 見出しの名前(大文字・小文字、全角・半角は区別しない)
GROUP_HEADS = ("グループ", "グループ名", "group")
CODE_HEADS = ("コード", "銘柄コード", "code", "ticker", "symbol", "ティッカー")
MARK_HEADS = {"ハート": "heart", "heart": "heart", "上げ": "up", "up": "up", "下げ": "down", "down": "down"}
OFF_WORDS = {"", "0", "false", "no", "off", "-", "×", "x", "なし"}  # 印の列で「付いていない」とみなす値
# コードの前に付けて探す順(core_gather.resolve_code と同じ。"CL" は米国の Colgate-Palmolive。WTI原油は C_CL)
PREFIX_ORDER = ("U_", "R_", "F_", "C_", "K_")
NOT_FOUND = "銘柄が見つかりません"  # 見つからなかった行の理由(米国のティッカーの形なら、追加銘柄として登録できる)


def _norm(text: str) -> str:
    """見出し・コードの比べ方をそろえる(全角・半角、前後の空白)。"""
    return unicodedata.normalize("NFKC", text).strip()


# ---- エクスポート ----

def export_rows(groups: list[dict], marks: dict[str, set[str]], names: Callable[[str], str]) -> list[list[str]]:
    """書き出す行(見出しを除く)。groups の順・グループの中の並びのまま。names はコード -> 銘柄名。"""
    rows = []
    for group in groups:
        for code in group["codes"]:
            on = marks.get(code, set())
            rows.append([group["name"], code, names(code)] + ["1" if MARK_COLUMNS[c] in on else ""
                                                               for c in EXPORT_COLUMNS[3:]])
    return rows


def write_export(path: Path, groups: list[dict], marks: dict[str, set[str]], names: Callable[[str], str]) -> int:
    """グループを CSV に書き出す。書いた行数(銘柄の数)を返す。書けないときは OSError。"""
    rows = export_rows(groups, marks, names)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:  # utf-8-sig: Excel で開いても文字化けしない
        writer = csv.writer(f)
        writer.writerow(EXPORT_COLUMNS)
        writer.writerows(rows)
    return len(rows)


# ---- インポート ----

@dataclass(frozen=True)
class ImportItem:
    """読み込んだ 1 銘柄(コードはまだ解釈していない文字)。"""
    line: int                    # ファイルの行番号(1 から)
    text: str                    # コードとして書かれていた文字
    group: str | None = None     # グループの列の値(なければ取り込み先のグループ)
    marks: frozenset[str] | None = None  # 印の列があればその値(付いている印)。列がなければ None


@dataclass(frozen=True)
class ImportProblem:
    """取り込めなかった行。"""
    line: int
    text: str
    reason: str


@dataclass
class ImportPlan:
    """取り込みの予定(確認に出す内容と、apply_import に渡す内容)。"""
    additions: dict[str, list[str]] = field(default_factory=dict)  # グループ -> 足す銘柄(並びは CSV の順)
    new_groups: list[str] = field(default_factory=list)            # 新しく作るグループ
    marks: dict[str, set[str]] = field(default_factory=dict)       # 印を変える銘柄 -> 変えたあとの印
    duplicates: int = 0          # 登録済み(またはファイルの中で重なった)ので飛ばす銘柄の数
    problems: list[ImportProblem] = field(default_factory=list)

    @property
    def added(self) -> int:
        """足す銘柄の数(グループごとに数える)。"""
        return sum(len(codes) for codes in self.additions.values())

    @property
    def empty(self) -> bool:
        """何も変わらないか。"""
        return not self.added and not self.new_groups and not self.marks

    def summary(self, limit: int = 10) -> str:
        """確認に出す文(グループごとの数・作るグループ・印・飛ばす行)。飛ばす行は limit 行まで。"""
        lines = []
        for name, codes in self.additions.items():
            if codes or name in self.new_groups:
                lines.append(f"・{name}{'(新しく作る)' if name in self.new_groups else ''}: {len(codes)} 銘柄を追加")
        if not lines:
            lines.append("追加する銘柄はありません。")
        if self.marks:
            lines.append(f"・印を付ける銘柄: {len(self.marks)}")
        if self.duplicates:
            lines.append(f"・登録済みなので飛ばす銘柄: {self.duplicates}")
        if self.problems:
            lines.append(f"・取り込めない行: {len(self.problems)}(飛ばします)")
            lines += [f"    {p.line} 行目 {p.text}: {p.reason}" for p in self.problems[:limit]]
            if len(self.problems) > limit:
                lines.append(f"    ほか {len(self.problems) - limit} 行")
        return "\n".join(lines)


def read_import_text(path: Path) -> str:
    """取り込むファイルの文字。UTF-8(BOM 付きでも)で読めなければ Shift_JIS(Excel の CSV の保存)で読む。"""
    data = Path(path).read_bytes()
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp932")


def _header(row: list[str]) -> dict | None:
    """見出し行なら {"code": 列, "group": 列 or None, "marks": {列: 印}}。見出し行でなければ None。"""
    heads = [_norm(cell).casefold() for cell in row]
    code = next((i for i, h in enumerate(heads) if h in {c.casefold() for c in CODE_HEADS}), None)
    if code is None:
        return None
    group = next((i for i, h in enumerate(heads) if h in {g.casefold() for g in GROUP_HEADS}), None)
    marks = {i: MARK_HEADS[h] for i, h in enumerate(heads) if h in MARK_HEADS}
    return {"code": code, "group": group, "marks": marks}


def parse_import(text: str) -> tuple[list[ImportItem], list[ImportProblem]]:
    """取り込むファイルの文字を、銘柄の一覧と読めなかった行にする(コードの解釈は plan_import)。

    最初の空でない行に「コード」(code など)の見出しがあれば、見出し付きの CSV として列を読む。
    なければ、すべての欄(カンマ・タブ・空白で区切る)をコードとみなす。# で始まる行は飛ばす。
    """
    first = next((line for line in text.splitlines() if line.strip()), "")
    delimiter = "\t" if "\t" in first and "," not in first else ","
    rows = list(csv.reader(io.StringIO(text), delimiter=delimiter))
    items, problems = [], []
    header = None
    for number, row in enumerate(rows, start=1):
        cells = [cell.strip() for cell in row]
        if not any(cells) or cells[0].startswith("#"):
            continue
        if header is None and not items and not problems:
            header = _header(cells)
            if header is not None:
                continue
        if header is None:  # コードだけ(1 行に何個でも)
            items += [ImportItem(number, token) for cell in cells for token in cell.split()]
            continue
        code = cells[header["code"]] if header["code"] < len(cells) else ""
        if not code:
            problems.append(ImportProblem(number, ",".join(cells), "コードがありません"))
            continue
        group = cells[header["group"]] if header["group"] is not None and header["group"] < len(cells) else ""
        marks = None
        if header["marks"]:
            marks = frozenset(name for i, name in header["marks"].items()
                              if i < len(cells) and _norm(cells[i]).casefold() not in OFF_WORDS)
        items.append(ImportItem(number, code, _norm(group) or None, marks))
    return items, problems


def code_resolver(known: set[str], exists: Callable[[str], bool] = lambda code: False) -> Callable[[str], str | None]:
    """書かれたコードを銘柄キーにする関数を作る。見つからなければ None。

    known は銘柄一覧にあるキー(東証・米国・金利・FX・コモディティ・暗号通貨)。exists は一覧にない銘柄
    (上場廃止など)でも株価 CSV があれば認めるためのもの。
    "AAPL" のように U_ などを付けずに書いたコードは、東証 → 米国 → 金利 → FX → コモディティ → 暗号通貨 の順に探す。
    """
    def found(code: str) -> bool:
        return code in known or exists(code)

    def resolve(text: str) -> str | None:
        text = _norm(text)
        if not text:
            return None
        code = parse_code(text)
        if code and found(code):
            return code
        for prefix in PREFIX_ORDER:
            other = parse_code(prefix + code)
            if found(other):
                return other
        return None
    return resolve


def plan_import(items: list[ImportItem], problems: list[ImportProblem], groups: list[dict],
                marks: dict[str, set[str]], default_group: str,
                resolve: Callable[[str], str | None]) -> ImportPlan:
    """取り込みの予定を作る(ファイルはまだ変えない)。

    groups・marks は今のウォッチリスト(保有一覧を含めない)。グループの列がない行は default_group に入れる。
    """
    plan = ImportPlan(problems=list(problems))
    current = {g["name"]: set(g["codes"]) for g in groups}
    incoming: dict[str, set[str]] = {}  # 印の列がある銘柄 -> CSV で付いている印(複数行あれば合わせる)
    for item in items:
        code = resolve(item.text)
        if code is None:
            plan.problems.append(ImportProblem(item.line, item.text, NOT_FOUND))
            continue
        group = item.group or default_group
        if group in RESERVED_NAMES:
            plan.problems.append(ImportProblem(item.line, item.text, f"「{group}」は固定のグループなので取り込めません"))
            continue
        if group not in current and group not in plan.new_groups:
            plan.new_groups.append(group)
        added = plan.additions.setdefault(group, [])
        if code in current.get(group, set()) or code in added:
            plan.duplicates += 1
        else:
            added.append(code)
        if item.marks is not None:
            incoming.setdefault(code, set()).update(item.marks)
    for code, on in incoming.items():
        before = set(marks.get(code, set()))
        after = before | on
        for mark in on:  # 上げ・下げは CSV の向きを優先する(両方付いていたら、今の印のまま)
            if OPPOSITE.get(mark) in after and OPPOSITE[mark] not in on:
                after.discard(OPPOSITE[mark])
        if after != before:
            plan.marks[code] = after
    plan.additions = {name: codes for name, codes in plan.additions.items() if codes or name in plan.new_groups}
    plan.problems.sort(key=lambda problem: problem.line)  # 読めなかった行と見つからなかった銘柄を、行の順に
    return plan


def unknown_tickers(plan: ImportPlan) -> list[str]:
    """見つからなかったコードのうち、米国のティッカーの形のもの(銘柄キー U_ANT の形。重複なし、行の順)。

    追加銘柄(core_user_symbols.py)として登録できる候補。Yahoo で調べるまで、本当にあるかは分からない。
    """
    from core_user_symbols import ticker_code  # 候補を出すときだけ読む
    codes = (ticker_code(p.text) for p in plan.problems if p.reason == NOT_FOUND)
    return list(dict.fromkeys(code for code in codes if code))


def apply_import(plan: ImportPlan) -> list[dict]:
    """取り込みの予定どおりに watchlist.json を変えて保存する。変えたあとのグループの一覧を返す。

    ファイルを読み直してから変えるので、確認の間に他のプログラムで変わっていても消さない(重複も足さない)。
    ファイルが壊れているときは ValueError、読み書きできないときは OSError。
    """
    data = read_watchlist()
    groups = parse_groups(data.get("groups"))
    for name, codes in plan.additions.items():
        group = next((g for g in groups if g["name"] == name), None)
        if group is None:
            group = {"name": name, "codes": []}
            groups.append(group)
        group["codes"].extend(c for c in codes if c not in group["codes"])
    all_marks = parse_marks(data.get("marks"))
    for code, on in plan.marks.items():
        if on:
            all_marks[code] = set(on)
        else:
            all_marks.pop(code, None)
    data["version"] = FORMAT_VERSION
    data["groups"] = groups
    if all_marks or "marks" in data:
        data["marks"] = {c: [m for m in MARK_NAMES if m in names] for c, names in all_marks.items()}
    write_watchlist(data)
    return groups

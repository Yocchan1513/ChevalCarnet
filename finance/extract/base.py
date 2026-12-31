import copy
from dataclasses import dataclass, field

from core.formats import format_yen


@dataclass
class ParseResult:
    parser: str
    fields: dict = field(default_factory=dict)
    checks: list = field(default_factory=list)   # [{"name", "ok", "detail", "diff"}]。diff は計算の検算の「左辺−右辺」
    raw_text: str = ""                            # 画像から読んだ時の、読み取り内容の控え

    REQUIRED = ("billing_month", "billed_total")

    @property
    def has_required(self):
        return all(self.fields.get(k) is not None for k in self.REQUIRED) and bool(
            self.fields.get("horses") or self.fields.get("club_lines"))

    @property
    def ok(self):
        return self.has_required and all(c["ok"] for c in self.checks)

    @property
    def score(self):
        """読み取れた項目の多さ(どちらの方式の結果を採るか選ぶため)"""
        return sum(v is not None and v != [] for v in self.fields.values()) + sum(c["ok"] for c in self.checks)

    def check(self, name, ok, detail="", diff=None):
        item = {"name": name, "ok": bool(ok), "detail": detail}
        if diff is not None:
            item["diff"] = diff
        self.checks.append(item)

    def equal(self, name, left, right, detail=""):
        """計算の検算(左辺 == 右辺)。合わない時は差を残す(1か所の直し方を探すのに使う)"""
        self.check(name, left == right, "" if left == right else detail or f"{format_yen(left)} / {format_yen(right)}", diff=left - right)

    def to_json(self):
        return {**self.fields, "parser": self.parser, "checks": self.checks}


# --- 1か所だけ直せば検算がすべて合う、直し方を探す ---------------------------------------------

def get_path(data, path):
    for key in path:
        data = data[key]
    return data


def set_path(data, path, value):
    for key in path[:-1]:
        data = data[key]
    data[path[-1]] = value


def find_single_fix(fields, recheck, cells):
    """検算が合わない時、「この1か所をこの値にすれば、すべての計算の検算が合う」直し方が1通りに決まるなら返す。

    recheck(fields) → 計算の検算のリスト(diff 付き)。cells → [(path, ラベル)]: 直してよい数字の場所。
    候補の値は、合わない検算の差(diff)を、その場所の今の値に足す・引くことで作る(読み落とした桁、読み違えた数字)。
    1通りに決まらない(候補が無い、または複数ある)時は None。自動では直さない(画面に出して、押したら反映する)。
    """
    checks = recheck(fields)
    failed = [c for c in checks if not c["ok"]]
    if not failed or any("diff" not in c for c in failed):
        return None
    deltas = {abs(c["diff"]) for c in failed if c["diff"]}
    found = {}
    for path, label in cells:
        try:
            current = get_path(fields, path)
        except (KeyError, IndexError, TypeError):
            continue
        if not isinstance(current, int):
            continue
        for d in deltas:
            for value in (current + d, current - d):
                if value == current or (current >= 0) != (value >= 0):   # 符号は変えない(割引などのマイナスはマイナスのまま)
                    continue
                trial = copy.deepcopy(fields)
                set_path(trial, path, value)
                if all(c["ok"] for c in recheck(trial)):
                    found[(tuple(path), value)] = {"path": list(path), "label": label, "from": current, "to": value}
    return next(iter(found.values())) if len(found) == 1 else None

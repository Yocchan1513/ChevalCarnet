"""CSV からのまとめて登録: 馬。登録画面と同じ検査(HorseForm)を通す"""
from collections import Counter

from django.utils import timezone

from ..models import HORSE_STATUSES, STABLE_AREAS, Club, Horse
from .base import Field, Kind
from .table import plain, to_date, to_int

_SEXES = {"牡": "牡", "牝": "牝", "セン": "セン", "せん": "セン", "騸": "セン", "騙": "セン", "セ": "セン", "せ": "セン",
          "オス": "牡", "メス": "牝", "♂": "牡", "♀": "牝", "牡馬": "牡", "牝馬": "牝", "セン馬": "セン", "せん馬": "セン"}


def _year(text):
    year = to_int(text, "年")
    if not 1980 <= year <= timezone.localdate().year + 1:
        raise ValueError("生まれた年(西暦4桁)を入れてください")
    return year


def _shares(text):
    value = to_int(text, "口")
    if not 1 <= value <= 1_000_000:
        raise ValueError("1以上の数を入れてください")
    return value


def club_field(required=True):
    return Field("club", "クラブ", names=("クラブ名", "所属クラブ"), required=required, sample="見本ホースクラブ",
                 choices=lambda ctx, row: ctx["clubs"], match=lambda ctx, text, row: ctx["club_names"].get(plain(text)))


def club_context():
    """クラブの選択肢と、名前・略称からの引き方(2つのクラブに当たる名前では決めない)"""
    clubs, names = list(Club.objects.all()), {}
    for club in clubs:
        for name in {plain(club.name), plain(club.short_name)} - {""}:
            names[name] = None if name in names else club.pk
    return {"clubs": [(c.pk, c.name) for c in clubs], "club_names": names}


# --- 馬の記録(馬体重など)で使う「どの馬か」。名前・別名・募集馬名が同じ時だけ当て、2頭に当たる名前では決めない ---
HORSE_NAMES = ("馬名", "名前", "競走馬名", "出資馬", "出資馬名")


def horse_field():
    return Field("horse", "馬", names=HORSE_NAMES, required=True, sample="ミホンノヒカリ", match=_match_horse, scope=_club_name,
                 choices=lambda ctx, row: [(pk, name) for pk, club, name in ctx["horses"] if row is None or club == row.values.get("club", club)])


def horse_context():
    horses, names = list(Horse.objects.select_related("club")), {}
    for horse in horses:
        for key in horse_keys(horse.name, horse.recruit_name, horse.aliases):
            names.setdefault(key, []).append((horse.club_id, horse.pk))
    same = Counter(h.name for h in horses)
    return {**club_context(), "horse_names": names,
            "horses": [(h.pk, h.club_id, h.name if same[h.name] == 1 else f"{h.name}({h.club.label_short})") for h in horses]}


def _match_horse(ctx, text, row):
    club = row.values.get("club")
    found = [pk for club_id, pk in ctx["horse_names"].get(plain(text), []) if club in (None, club_id)]
    return found[0] if len(found) == 1 else None


def _club_name(ctx, row):
    return dict(ctx["clubs"]).get(row.values.get("club"), "")


def horse_keys(name, recruit_name="", aliases=""):
    return {plain(n or "") for n in (name, recruit_name, *(aliases or "").replace("，", ",").replace("、", ",").split(","))} - {""}


def _text(key, *names, sample=""):
    return Field(key, str(Horse._meta.get_field(key).verbose_name), names=names, sample=sample)


class HorseKind(Kind):
    key, label = "horses", "馬"
    volatile = ("last_checked_at",)              # 「確認した」を押しただけでは、手を入れたとみなさない
    fields = (
        club_field(),
        Field("name", "馬名", names=("馬", "名前", "競走馬名", "出資馬", "出資馬名"), required=True, sample="ミホンノヒカリ"),
        _text("recruit_name", "募集名", sample="見本の25"),
        Field("aliases", "別名", names=("別名(募集名など)",)),
        Field("sex", "性別", names=("性",), sample="牡", choices=lambda ctx, row: [(s, s) for s in ("牡", "牝", "セン")],
              match=lambda ctx, text, row: _SEXES.get(plain(text))),
        Field("birth_year", "生年", _year, names=("生まれ年", "誕生年"), sample="2025"),
        Field("birth_date", "生年月日", to_date, names=("誕生日", "生日"), sample="2025/3/14"),
        _text("coat", sample="鹿毛"),
        _text("sire", "父馬", "父名", sample="サンプルサイアー"),
        _text("dam", "母馬", "母名"),
        _text("dam_sire", "母父", "母父馬", "bms"),
        Field("stable_area", "所属", names=("東西", "美浦/栗東"), sample="美浦", choices=lambda ctx, row: STABLE_AREAS,
              match=lambda ctx, text, row: next((v for v, _ in STABLE_AREAS if v in text), None)),
        Field("stable_track", "競馬場", names=("競馬場(地方)",)),
        _text("stable", "厩舎名", "調教師", "預託厩舎", "予定厩舎", sample="見本厩舎"),
        _text("location", "在厩場所", "現在地", "滞在先"),
        Field("status", "ステータス", names=("状態", "状況"), sample="育成中", choices=lambda ctx, row: [(s, s) for s in HORSE_STATUSES],
              match=lambda ctx, text, row: next((s for s in HORSE_STATUSES if plain(s) == plain(text)), None)),
        Field("shares", "持口", _shares, names=("口数", "出資口数", "持ち口", "持ち口数", "持口数"), sample="1"),
        Field("total_shares", "総口数", _shares, names=("募集口数",), sample="400"),
        _text("club_horse_no", "馬番号"),
        _text("race_class"),
        _text("cross"),
        _text("breeder", "生産者", "生産"),
        _text("rearing_farm"),
        _text("english_name"),
        _text("name_meaning", "馬名意味", "由来"),
        _text("report_url"),
        _text("purchase_note"),
        _text("memo", "備考", "コメント"),
    )

    def start(self, batch):
        known = {}
        for horse in Horse.objects.all():
            for key in horse_keys(horse.name, horse.recruit_name, horse.aliases):
                known.setdefault((horse.club_id, key), horse.name)
        return {**club_context(), "known": known, "seen": {}}

    def check(self, row, ctx):
        v, club = row.values, row.values["club"]
        keys = horse_keys(v["name"], v.get("recruit_name"), v.get("aliases"))
        same = next((ctx["known"][club, k] for k in keys if (club, k) in ctx["known"]), None)
        if same:
            row.exists = f"「{same}」が登録済み"
            return
        before = next((ctx["seen"][club, k] for k in keys if (club, k) in ctx["seen"]), None)
        if before:
            row.errors.append(f"{before}行目と同じ馬です")
            return
        form = self._form(row)
        if not form.is_valid():
            for name, errors in form.errors.items():
                label = form.fields[name].label if name in form.fields else ""
                row.errors += [f"{label}: {e}" if label else str(e) for e in errors]
            return
        ctx["seen"].update({(club, k): row.n for k in keys})

    @staticmethod
    def _form(row):
        from ..forms import HorseForm
        return HorseForm({"status": HORSE_STATUSES[0], "shares": 1, **row.values})

    def create(self, row, ctx):
        form = self._form(row)
        form.is_valid()
        return form.save()

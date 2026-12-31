"""近況のまとめて登録: 1つのクラブの馬を1画面に並べ、何頭分もの近況を1回で保存する。

1頭ぶんの欄は、ふつうの登録と同じ ReportForm(拾われる馬体重・調教時計・出走予定の候補も同じ)。
近況は全頭そろって保存するか、1つも保存しないか。写真は時間がかかるので、近況を保存したあとに取り込む。
"""
import logging
import re
import unicodedata

from django import forms
from django.db import transaction
from django.utils import timezone

from core.forms import NoColonMixin

from . import photos as photo_utils
from .forms import ReportForm
from .models import REPORT_KINDS, Club, ClubCheck, Horse, Report, active_q

logger = logging.getLogger(__name__)

# 本文の初めの「〇〇で調整されています」「〇〇で休養中です」の〇〇
_PLACE = re.compile(r"^\s*(?:(?:引き続き|中間も|現在)、?)?([^\s、。「」]{2,30}?)で(?:調整|休養|乗り込|乗られ|管理|育成)")


def _norm(text):
    return re.sub(r"[\s・･]", "", unicodedata.normalize("NFKC", text or ""))


def opening_place(body):
    m = _PLACE.match(body or "")
    return m.group(1) if m else ""


def _names(horse):
    return [n for n in (_norm(x) for x in [horse.name, *horse.aliases.split(",")]) if len(n) >= 3]


def notes(horse, body, location, horses):
    """貼った本文について、保存の前に知らせること。[{"kind", "text", "place"}]。horses: 自分の馬の全部"""
    out, text = [], _norm(body)
    if not text:
        return out
    if not any(n in text for n in _names(horse)):
        others = [h.name for h in horses if h.pk != horse.pk and any(n in text for n in _names(h))]
        if others:
            out.append({"kind": "horse", "text": f"本文に{horse.name}の名前が無く、{'、'.join(others)}の名前があります。貼る欄を確かめてください。"})
    place, now = opening_place(body), _norm(location)
    if place and _norm(place) not in now and (not now or now not in _norm(place)):
        out.append({"kind": "place", "place": place, "text": f"本文では「{place}」です。在厩場所が変わったかもしれません。"})
    return out


class BatchHeadForm(NoColonMixin, forms.Form):
    """全頭に共通の日付と種類(馬ごとに変えることもできる)"""
    date = forms.DateField(label="日付", widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))
    kind = forms.ChoiceField(label="種類", choices=[(k, k) for k in REPORT_KINDS])


class BatchReportForm(ReportForm):
    """1頭ぶんの欄。本文も写真も無い欄は登録しない"""
    nochange = forms.BooleanField(label="更新なし(確認だけ)", required=False)

    def __init__(self, *args, horse, **kwargs):
        self.horse = horse
        self.last = horse.reports.first()                                   # 新しい順
        placed = horse.reports.exclude(location="").first()
        kwargs["initial"] = {"location": placed.location if placed else horse.location, "date": None, "kind": ""}
        super().__init__(*args, prefix=f"h{horse.pk}", **kwargs)
        for name in ("horse", "checked"):
            del self.fields[name]
        self.instance.horse, self.instance.checked = horse, True
        self.fields["date"].required = self.fields["kind"].required = False
        self.fields["date"].help_text = self.fields["kind"].help_text = "空なら、上で選んだものと同じ"
        self.fields["kind"].choices = [("", "(上と同じ)")] + [(k, k) for k in REPORT_KINDS]
        self.fields["body"].widget.attrs.update(rows=4, placeholder="本文を貼り付け")
        self.fields["weight_kg"].help_text = self.fields["location"].help_text = ""
        self.fields["update_location"].label = "馬の在厩地も更新する"
        self.notes, self.duplicate, self.head = [], False, {}

    @property
    def filled(self):
        data = getattr(self, "cleaned_data", {})
        return bool(data.get("body", "").strip() or data.get("photos"))

    @property
    def open_details(self):
        """中の欄に誤りがある時は、開いた状態で出す"""
        return any(name in self.errors for name in ("date", "kind", "note", "new_status", "photos", "photo_taken_on")) if self.is_bound else False

    def clean(self):
        data = forms.ModelForm.clean(self)          # 本文が空の欄は、誤りではない(登録しないだけ)
        if not self.filled and "photos" not in self.errors:
            left = [str(self.fields[n].label) for n in ("weight_kg", "note", "new_status", "update_location") if data.get(n)]
            if left:
                self.add_error("body", f"本文がありません({'・'.join(left)}が入っています)。")
        if self.filled and data.get("nochange"):
            self.add_error("nochange", "本文か写真があります。どちらかにしてください。")
        data["date"] = data.get("date") or self.head.get("date")
        data["kind"] = data.get("kind") or self.head.get("kind") or REPORT_KINDS[0]
        return data

    def _get_validation_exclusions(self):
        # 日付が決まらないのは、上の共通の日付が誤っている時だけ(そちらに誤りが出る)
        return super()._get_validation_exclusions() | {"date"}

    def save_photos(self, horse, report=None):
        return []                                    # あとで store_photos で取り込む

    def store_photos(self):
        return super().save_photos(self.horse, self.instance)


class Batch:
    """画面1枚ぶん。head(共通の欄)と rows(馬ごとの欄)"""

    def __init__(self, club, data=None, files=None):
        self.club, self.bound = club, data is not None
        horses = Horse.objects.filter(club=club)
        if self.bound:
            # 開いたあとに引退などにした馬の欄も、黙って捨てない
            horses = horses.filter(pk__in=[k for k in data.getlist("horse") if k.isdigit()])
        else:
            horses = horses.filter(active_q())
        self.head = BatchHeadForm(data, initial={"date": timezone.localdate(), "kind": REPORT_KINDS[0]})
        if self.bound:
            self.head.is_valid()
        head = self.head.cleaned_data if self.bound else {}
        self.rows = []
        for horse in horses.order_by("name"):
            row = BatchReportForm(data, files, horse=horse)
            row.head = head
            self.rows.append(row)
        self.error, self.needs_confirm = "", False

    def is_valid(self, confirmed=False):
        ok = all([self.head.is_valid(), *[row.is_valid() for row in self.rows]])
        if not ok:
            self.error = "入力を確かめてください。まだ何も保存していません。"
            return False
        if not any(r.filled or r.cleaned_data["nochange"] for r in self.rows):
            self.error = "本文を貼った馬も、「更新なし」に印を付けた馬もありません。"
            return False
        horses = list(Horse.objects.all())
        for row in self.rows:
            data = row.cleaned_data
            if not row.filled:
                continue
            row.notes = [n for n in notes(row.horse, data["body"], data["location"], horses) if n["kind"] == "horse"]
            if data["body"] and any(_same(b, data["body"]) for b in Report.objects.filter(
                    horse=row.horse, date=data["date"]).values_list("body", flat=True)):
                row.notes.append({"kind": "duplicate", "text": "同じ日付・同じ本文の近況が、もう登録されています。"})
        self.needs_confirm = any(row.notes for row in self.rows)
        if self.needs_confirm and not confirmed:
            self.error = "保存の前に確かめてほしい馬があります。まだ何も保存していません。"
            return False
        return True

    def save(self):
        """(登録した近況の数, 更新なしの数, 写真を取り込めなかった馬名)"""
        filled = [r for r in self.rows if r.filled]
        same = [r for r in self.rows if not r.filled and r.cleaned_data["nochange"]]
        with transaction.atomic():
            for row in filled:
                row.save()
            Horse.objects.filter(pk__in=[r.horse.pk for r in same]).update(last_checked_at=timezone.now())
        failed = []
        for row in filled:
            try:
                row.store_photos()
            except (photo_utils.PhotoError, OSError, ValueError):
                logger.exception("batch: photos of report %s failed", row.instance.pk)
                failed.append(row.horse.name)
        return len(filled), len(same), failed


def _same(a, b):
    return a.replace("\r\n", "\n").strip() == b.replace("\r\n", "\n").strip()


def default_club(clubs, today):
    """初めに開くクラブ: 今日が確認日でまだ確認していないクラブ、無ければ初めのクラブ"""
    done = set(ClubCheck.objects.filter(check_date=today).values_list("club_id", flat=True))
    return next((c for c in clubs if c.is_check_day(today) and c.pk not in done), clubs[0] if clubs else None)


def clubs_with_horses():
    return list(Club.objects.filter(pk__in=Horse.objects.filter(active_q()).values("club")))

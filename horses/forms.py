import re
import unicodedata
from decimal import Decimal

from django import forms
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from core.files import extension
from core.forms import EMPTY_CHOICE, NoColonMixin

from .discord import is_valid_webhook
from . import photos as photo_utils
from .models import (DEADLINE, MoveCandidate, NOTICE_KINDS, OUTLOOK_KINDS, TimelineEntry, DEFAULT_CLUB_COLOR, EVENT_KINDS, HORSE_STATUSES, RACE_OUTCOMES, REPORT_KINDS, STABLE_AREAS, WEEKDAYS, Club, Event, Horse,
                     HorseStatusChange, HorseWeight, Photo, Race, Report, TrainingTime, active_q, format_race_time, is_active_status)
from .periods import parse_period
from .weights import MAX_KG, MIN_KG


class ClubForm(NoColonMixin, forms.ModelForm):
    weekdays = forms.MultipleChoiceField(
        label="更新を確認する曜日", required=False,
        choices=[(str(i), n) for i, n in WEEKDAYS], widget=forms.CheckboxSelectMultiple,
    )

    class Meta:
        model = Club
        fields = ["name", "short_name", "color", "login_url", "check_time", "notify_chat", "notify_push", "maintenance_mode", "debit_lag_months", "debit_day", "debit_payee_names", "invoice_parser", "paperless_correspondent",
                  "mail_senders", "mail_subject_include", "mail_subject_exclude", "invoice_mail_subject", "invoice_mail_month_offset", "memo"]
        widgets = {
            "mail_senders": forms.Textarea(attrs={"rows": 2}),
            "check_time": forms.TimeInput(attrs={"type": "time"}, format="%H:%M"),
            "color": forms.TextInput(attrs={"type": "color"}),
            "memo": forms.Textarea(attrs={"rows": 3}),
        }

    field_order = ["name", "short_name", "color", "login_url", "weekdays", "check_time", "notify_chat", "notify_push", "maintenance_mode", "debit_lag_months", "debit_day", "debit_payee_names", "invoice_parser", "paperless_correspondent",
                   "mail_senders", "mail_subject_include", "mail_subject_exclude", "invoice_mail_subject", "invoice_mail_month_offset", "memo"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from finance.extract.pipeline import PARSER_CHOICES
        self.fields["invoice_parser"] = forms.ChoiceField(
            label="請求書の読み取りルール", required=False, choices=[("", "自動で判別")] + PARSER_CHOICES,
            help_text="PDF・画像から候補を読み取る時の形式です",
        )
        self.fields["color"].required = False
        self.fields["invoice_mail_month_offset"].required = False
        if self.instance.pk:
            self.fields["weekdays"].initial = [str(d) for d in self.instance.weekday_list()]

    # 初めて使う人には要らない項目は、画面でたたんでおく(club_form.html)
    FOLDS = (
        ("通知の切り替え", ("notify_chat", "notify_push")),
        ("請求書の読み取りと取り込み", ("maintenance_mode", "invoice_parser", "debit_payee_names", "paperless_correspondent")),
        ("メールの見張り", ("mail_senders", "mail_subject_include", "mail_subject_exclude", "invoice_mail_subject", "invoice_mail_month_offset")),
        ("メモ", ("memo",)),
    )

    def main_fields(self):
        folded = {name for _, names in self.FOLDS for name in names}
        return [f for f in self.visible_fields() if f.name not in folded]

    def fold_groups(self):
        """たたむ項目。入力の誤りか、初めの値と違う値があれば開いておく"""
        def used(field):
            default = Club._meta.get_field(field.name).get_default()
            value = field.value()
            return bool(field.errors) or (bool(value) != default if isinstance(default, bool) else str(value or "") != str(default or ""))
        groups = [(label, [self[name] for name in names]) for label, names in self.FOLDS]
        return [{"label": label, "fields": fields, "open": any(map(used, fields))} for label, fields in groups]

    def clean_invoice_mail_month_offset(self):
        return self.cleaned_data.get("invoice_mail_month_offset") or 0     # 空欄は 0(ずれなし)

    def clean_invoice_mail_subject(self):
        value = self.cleaned_data.get("invoice_mail_subject", "").strip()
        if value and (value.count("{年}") != 1 or value.count("{月}") != 1):
            raise forms.ValidationError("{年} と {月} を1つずつ入れてください(例: {年}年{月}月分 ご請求のご案内)")
        return value

    def clean_color(self):
        return self.cleaned_data.get("color") or DEFAULT_CLUB_COLOR

    def save(self, commit=True):
        self.instance.check_weekdays = ",".join(sorted(self.cleaned_data["weekdays"]))
        club = super().save(commit)
        if commit:
            from finance import debits
            debits.recheck_unknown()        # 振替先の名前を足したら、クラブの決まらなかった知らせを照合し直す
        return club


class HorseForm(NoColonMixin, forms.ModelForm):
    class Meta:
        model = Horse
        exclude = ["last_checked_at"]
        widgets = {
            "memo": forms.Textarea(attrs={"rows": 3}),
            "birth_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "coat": forms.TextInput(attrs={"list": "coat-list"}),
        }

    # 入力しやすいように、項目をまとまりに分けて並べる
    GROUPS = [
        ("基本", ["club", "name", "recruit_name", "club_horse_no", "aliases", "sex", "birth_year", "birth_date", "coat",
                  "race_class", "status", "is_active"]),
        ("預け先・在厩地", ["stable_area", "stable_track", "stable", "stable_planned", "location", "report_url"]),
        ("血統", ["sire", "dam", "dam_sire", "cross"]),
        ("牧場・名前", ["breeder", "rearing_farm", "english_name", "name_meaning"]),
        ("出資", ["shares", "total_shares", "payment_mode", "purchase_note"]),
        ("メモ", ["memo"]),
    ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["stable_area"].choices = [("", "未定")] + STABLE_AREAS
        self.fields["is_active"].help_text = "ステータスを変えると、自動で合わせます(引退・出資終了で外れ、ほかに戻すと付く)"
        self.fields["aliases"].help_text = ("請求書の馬名との照合に使います。カンマ区切り。請求書の読み取り候補で「別名として覚える」にした名前も"
                                            "ここに入ります。間違えて覚えた名前は、ここから消して保存してください")

    def clean(self):
        data = super().clean()
        if data.get("stable_area") != "地方":
            data["stable_track"] = ""     # 競馬場名は地方のときだけ持つ
        return data

    def save(self, commit=True):
        before = self.initial.get("status") if self.instance.pk else None
        if "status" in self.changed_data or not self.instance.pk:
            # ステータスを変えた時(新しく登録する時も)は、「現役(一覧に表示)」をステータスに合わせる。変えない時は手で付け外しできる
            self.instance.is_active = is_active_status(self.instance.status)
        horse = super().save(commit)
        # 手で変えた時は今日の日付で残す(あとから直せる)
        if commit and before and "status" in self.changed_data:
            HorseStatusChange.objects.create(horse=horse, date=timezone.localdate(), from_status=before, to_status=horse.status)
        return horse

    def grouped(self):
        return [(title, [self[name] for name in names]) for title, names in self.GROUPS]


class MultipleFileInput(forms.ClearableFileInput):
    allow_multiple_selected = True


class MultipleFileField(forms.FileField):
    def __init__(self, *args, **kwargs):
        kwargs.setdefault("widget", MultipleFileInput(attrs={"accept": "image/*,.heic,.heif"}))
        super().__init__(*args, **kwargs)

    def clean(self, data, initial=None):
        single = super().clean
        if isinstance(data, (list, tuple)):
            return [single(d, initial) for d in data if d]
        return [single(data, initial)] if data else []


class PhotoFieldsMixin(NoColonMixin, forms.Form):
    """写真をまとめて取り込む時の入力(撮影日・場所・出典・キャプションは、全部の写真に同じ値を入れる)。"""
    MAX_BYTES = 15 * 1024 * 1024

    photos = MultipleFileField(label="写真(複数選べます)", required=False)
    photo_taken_on = forms.DateField(label="撮影日", required=False, widget=forms.DateInput(attrs={"type": "date"}))
    photo_taken_at = forms.CharField(label="撮影場所", required=False, max_length=100)
    photo_source = forms.ChoiceField(label="出典", required=False,
                                     choices=[(Photo.CLUB, "クラブ提供"), (Photo.SELF, "自分で撮影")], initial=Photo.CLUB)
    DEFAULT_SOURCE = Photo.CLUB   # 近況に添える写真は、クラブ提供のことが多い
    photo_caption = forms.CharField(label="キャプション", required=False, max_length=200)

    def clean_photos(self):
        files = self.cleaned_data["photos"]
        for f in files:
            if f.size > self.MAX_BYTES:
                raise forms.ValidationError(f"{f.name}: ファイルが大きすぎます(15MBまで)")
            if extension(f.name) not in photo_utils.ALLOWED_EXTENSIONS:
                raise forms.ValidationError(f"{f.name}: JPEG・PNG・WebP・HEICの画像を選んでください")
            try:
                photo_utils.validate(f)
            except photo_utils.PhotoError as e:
                raise forms.ValidationError(f"{f.name}: {e}")
        return files

    def save_photos(self, horse, report=None):
        meta = {"taken_on": self.cleaned_data.get("photo_taken_on"), "taken_at": self.cleaned_data.get("photo_taken_at", ""),
                "source": self.cleaned_data.get("photo_source") or self.DEFAULT_SOURCE, "caption": self.cleaned_data.get("photo_caption", "")}
        return [photo_utils.add_photo(horse, f, report=report, **meta) for f in self.cleaned_data.get("photos", [])]


class ReportForm(PhotoFieldsMixin, forms.ModelForm):
    weight_kg = forms.IntegerField(label="馬体重(kg)", required=False, min_value=MIN_KG, max_value=MAX_KG,
                                   help_text="本文に「馬体重は447kg」などがあれば、自動で入ります(違えば直せます)")
    new_status = forms.ChoiceField(
        label="馬のステータスも更新する", required=False,
        choices=[("", "(変更しない)")] + [(s, s) for s in HORSE_STATUSES],
    )
    update_location = forms.BooleanField(label="馬の在厩地も、この在厩場所に更新する", required=False)

    field_order = ["horse", "date", "kind", "location", "update_location", "body", "weight_kg", "note", "checked", "new_status",
                   "photos", "photo_taken_on", "photo_taken_at", "photo_source", "photo_caption"]

    class Meta:
        model = Report
        fields = ["horse", "date", "kind", "location", "body", "note", "checked"]
        widgets = {
            "date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "body": forms.Textarea(attrs={"rows": 10}),
            "note": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # 選べるのは現役の馬。馬の詳細から開いた時(初期値)と、編集中の近況の馬は、現役でなくても選べる
        keep = [str(k) for k in (self.instance.horse_id, self.initial.get("horse"), self.data.get("horse")) if k]
        qs = Horse.objects.filter(active_q() | Q(pk__in=[k for k in keep if k.isdigit()]))
        if self.instance.pk:
            record = HorseWeight.objects.filter(report=self.instance).first()
            self.fields["weight_kg"].initial = record.kg if record else None
        self.fields["horse"].queryset = qs.select_related("club")

    def clean(self):
        data = super().clean()
        if not data.get("body") and not data.get("photos") and data.get("kind") != "写真" and not self.instance.pk:
            self.add_error("body", "本文を入力するか、写真を選んでください。")
        return data

    def save(self, commit=True):
        report = super().save(commit)
        if commit:
            updates = {}
            if self.cleaned_data.get("new_status"):
                report.horse.change_status(self.cleaned_data["new_status"], report.date, report)
            if "date" in self.changed_data:
                HorseStatusChange.objects.filter(report=report).update(date=report.date)
            if self.cleaned_data.get("update_location") and report.location:
                updates["location"] = report.location
            if updates:
                Horse.objects.filter(pk=report.horse_id).update(**updates)
            kg = self.cleaned_data.get("weight_kg")
            if kg:
                HorseWeight.objects.update_or_create(report=report, defaults={
                    "horse": report.horse, "date": report.date, "kg": kg, "source": HorseWeight.REPORT})
            else:
                HorseWeight.objects.filter(report=report).delete()
            self.save_photos(report.horse, report)
            scan_report_extras(report)
        return report


def scan_report_extras(report):
    """近況から調教時計と、出走予定・移動の候補を拾い直す。拾い方の不具合で近況の保存を止めないよう、失敗は記録だけ"""
    import logging
    from . import moves, raceplans, training
    try:
        for scan in (training.sync_report, raceplans.scan_report, moves.scan_report):
            with transaction.atomic():              # まとめて登録のトランザクションの中で失敗しても、近況の保存に響かせない
                scan(report)
    except Exception:
        logging.getLogger(__name__).exception("scan report %s failed", report.pk)


class PhotoAddForm(PhotoFieldsMixin):
    horse = forms.ModelChoiceField(label="馬", queryset=Horse.objects.filter(active_q()))
    photo_source = forms.ChoiceField(label="出典", required=False,
                                     choices=[(Photo.CLUB, "クラブ提供"), (Photo.SELF, "自分で撮影")], initial=Photo.SELF)
    DEFAULT_SOURCE = Photo.SELF

    field_order = ["horse", "photos", "photo_taken_on", "photo_taken_at", "photo_source", "photo_caption"]

    def clean_photos(self):
        files = super().clean_photos()
        if not files:
            raise forms.ValidationError("写真を選んでください。")
        return files


class PhotoEditForm(NoColonMixin, forms.ModelForm):
    class Meta:
        model = Photo
        fields = ["taken_on", "taken_at", "source", "caption"]
        widgets = {"taken_on": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")}


class RaceTimeField(forms.CharField):
    """タイム。1:34.5 の形(秒だけの 58.3 も可)で入れ、秒で保存する"""

    def prepare_value(self, value):
        return format_race_time(value) if isinstance(value, Decimal) else value

    def clean(self, value):
        value = unicodedata.normalize("NFKC", super().clean(value) or "").strip()
        if not value:
            return None
        m = re.fullmatch(r"(?:(\d{1,2}):([0-5]\d(?:\.\d)?)|(\d{1,3}(?:\.\d)?))", value)
        if not m:
            raise forms.ValidationError("1:34.5 の形で入力してください。")
        return Decimal(m.group(3)) if m.group(3) else int(m.group(1)) * 60 + Decimal(m.group(2))


class RaceForm(NoColonMixin, forms.ModelForm):
    time_seconds = RaceTimeField(label="タイム", required=False, help_text="例: 1:34.5")

    class Meta:
        model = Race
        fields = ["horse", "kind", "circuit", "date", "race_name", "venue", "plan_status", "planned_on", "confirmed_on", "outcome", "finish", "memo",
                  "distance", "surface", "going", "weather", "carried_weight", "jockey", "horse_number", "gate_number",
                  "field_size", "popularity", "win_odds", "time_seconds", "margin", "last_3f", "passing",
                  "weight_kg", "weight_diff"]
        widgets = {name: forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d") for name in ("date", "planned_on", "confirmed_on")}

    # 入力しやすいように、項目をまとまりに分けて並べる(詳しい項目はすべて任意)
    GROUPS = [
        ("基本", ["horse", "kind", "circuit", "date", "race_name", "venue", "plan_status", "planned_on", "confirmed_on", "outcome", "finish", "memo"]),
        ("コース", ["distance", "surface", "going", "weather"]),
        ("出走", ["jockey", "carried_weight", "gate_number", "horse_number", "field_size", "popularity", "win_odds"]),
        ("結果の詳細", ["time_seconds", "margin", "last_3f", "passing"]),
        ("馬体重", ["weight_kg", "weight_diff"]),
    ]

    def grouped(self):
        return [(title, [self[name] for name in names]) for title, names in self.GROUPS]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["plan_status"].required = False          # 空欄は「予定」(結果のレースでは使わない)

    def clean_plan_status(self):
        return self.cleaned_data.get("plan_status") or "予定"

    def clean_passing(self):
        value = unicodedata.normalize("NFKC", self.cleaned_data.get("passing") or "").strip()
        if value and not re.fullmatch(r"\d{1,2}(-\d{1,2})*", value):
            raise forms.ValidationError("3-3-2-1 の形で入力してください。")
        return value

    def clean(self):
        data = super().clean()
        if data.get("kind") == Race.PLAN and data.get("weight_kg"):
            self.add_error("weight_kg", "当日の馬体重は、結果のレースにだけ入力できます。")
        kind, outcome, finish = data.get("kind"), data.get("outcome"), data.get("finish")
        if kind == Race.PLAN:
            if finish:
                self.add_error("finish", "着順は、結果のレースにだけ入力できます。")
            data["outcome"] = RACE_OUTCOMES[0]       # 予定には結果区分が無い(既定値のまま)
            return data
        data["planned_on"] = data["confirmed_on"] = None        # 結果のレースでは使わない
        if outcome == "完走" and not finish:
            self.add_error("finish", "結果が「完走」の時は、着順を入力してください。")
        elif outcome and outcome != "完走" and finish:
            self.add_error("finish", f"結果が「{outcome}」の時は、着順を入力できません。")
        return data


class ReportFilterForm(NoColonMixin, forms.Form):
    horse = forms.ModelChoiceField(label="馬", queryset=Horse.objects.all(), required=False, empty_label="すべて")
    kind = forms.ChoiceField(label="種別", required=False, choices=[("", "すべて")] + [(k, k) for k in REPORT_KINDS])
    date_from = forms.DateField(label="期間(から)", required=False, widget=forms.DateInput(attrs={"type": "date"}))
    date_to = forms.DateField(label="期間(まで)", required=False, widget=forms.DateInput(attrs={"type": "date"}))
    q = forms.CharField(label="キーワード", required=False)
    unchecked = forms.BooleanField(label="未確認のみ", required=False)


class SettingsForm(NoColonMixin, forms.Form):
    discord_webhook_url = forms.CharField(
        label="Discord Webhook URL", required=False, widget=forms.PasswordInput(render_value=False),
        help_text="空欄のままなら、設定済みの値を変更しません。",
    )
    clear_webhook = forms.BooleanField(label="Webhook URLを削除する", required=False)
    stale_days = forms.IntegerField(label="最終確認から何日で警告するか", min_value=1, max_value=365)
    notify_time = forms.TimeField(label="予定・出走・引落の通知時刻", widget=forms.TimeInput(attrs={"type": "time"}, format="%H:%M"))
    event_notify_days = forms.CharField(label="予定の通知タイミング(何日前か)", help_text="カンマ区切り。例: 7,1,0(0は当日)")

    def clean_event_notify_days(self):
        raw = self.cleaned_data["event_notify_days"]
        try:
            days = sorted({int(x) for x in raw.replace("、", ",").split(",") if x.strip()}, reverse=True)
        except ValueError:
            raise forms.ValidationError("数字をカンマで区切って入力してください。")
        if not days or min(days) < 0 or max(days) > 365:
            raise forms.ValidationError("0〜365の数字を入力してください。")
        return ",".join(str(d) for d in days)

    def clean_discord_webhook_url(self):
        url = self.cleaned_data["discord_webhook_url"].strip()
        if url and not is_valid_webhook(url):
            raise forms.ValidationError("DiscordのWebhook URL(https://discord.com/api/webhooks/…)を入力してください。")
        return url


class HorseWeightForm(NoColonMixin, forms.ModelForm):
    """手入力の馬体重"""

    class Meta:
        model = HorseWeight
        fields = ["date", "kg"]
        widgets = {"date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")}


class ReportChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, r):
        return f"{r.date:%Y/%m/%d} {r.kind} {r.location} {r.body[:20]}".strip()


class StatusChangeForm(NoColonMixin, forms.ModelForm):
    """ステータスの移り変わりを、手で足す・直す。ここでは馬の今のステータスは変えない"""
    report = ReportChoiceField(label="元の近況", queryset=Report.objects.none(), required=False, empty_label="(なし)",
                               help_text="選ぶと、日付が空の時はこの近況の日付になります")

    class Meta:
        model = HorseStatusChange
        fields = ["date", "from_status", "to_status", "reason", "report"]
        widgets = {"date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")}

    def __init__(self, *args, horse=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["date"].required = False
        self.fields["report"].queryset = horse.reports.all() if horse else Report.objects.none()
        # 理由は API・MCP(Claude)からも読める
        self.fields["reason"].help_text = "例: 募集取り下げ。Claude(MCP)からも読めるので、金額などお金のことは書かない"

    def clean(self):
        data = super().clean()
        if not data.get("date"):
            if data.get("report"):
                data["date"] = data["report"].date
            elif not self.has_error("date"):
                self.add_error("date", "日付を入れるか、元の近況を選んでください。")
        if data.get("from_status") and data["from_status"] == data.get("to_status"):
            self.add_error("to_status", "変更前と同じです。")
        return data


class EventForm(NoColonMixin, forms.ModelForm):
    class Meta:
        model = Event
        fields = ["kind", "title", "club", "horse", "when_text", "date", "end_date", "memo", "pinned", "done"]
        widgets = {"date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
                   "end_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
                   "memo": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, **kwargs):
        # source: 元の近況(近況の「見込みを足す」から開いた時)。年の無い時期は、この日付から見て次に来る年にする
        self.source = kwargs.pop("source", None)
        super().__init__(*args, **kwargs)
        self.fields["horse"].empty_label = "(選択しない)"
        self.fields["club"].empty_label = "(選択しない)"
        self.fields["date"].required = False          # 時期から決められる時は空欄でよい(clean で確かめる)
        if self.source:
            self.fields["kind"].choices = [("", EMPTY_CHOICE)] + [(k, k) for k in OUTLOOK_KINDS] + [(DEADLINE, DEADLINE)]
            for name in ("club", "end_date", "pinned"):      # 近況は1頭のことなので、クラブ全体のお知らせの欄は出さない
                del self.fields[name]
        else:
            self.fields["kind"].required = False      # 空なら「期限」
        if not self.instance.pk:
            del self.fields["done"]       # 「完了」は編集のときだけ

    def clean_kind(self):
        return self.cleaned_data.get("kind") or DEADLINE

    def _clean_notice(self, data):
        """クラブ全体のお知らせだけが持てるもの・持てないもの"""
        notice, start, end = data.get("kind") in NOTICE_KINDS, data.get("date"), data.get("end_date")
        if notice and data.get("horse"):
            self.add_error("horse", "クラブ全体のお知らせには、馬を選べません。")
        if notice and data.get("when_text"):
            self.add_error("when_text", "お知らせは、始まりの日と終わりの日で入れてください。")
        if not notice and end:
            self.add_error("end_date", "終わりの日は、お知らせ・休業・メンテ・募集の時だけ入れられます。")
        elif start and end and end < start:
            self.add_error("end_date", "終わりの日が、始まりの日より前です。")
        if not notice and "pinned" in self.fields:
            data["pinned"] = False

    def clean(self):
        data = super().clean()
        self._clean_notice(data)
        if "date" in self.errors:
            return data
        text, day = data.get("when_text", ""), data.get("date")
        same_day = self.instance.pk and "date" not in self.changed_data
        if text:
            period = parse_period(text, self.source.date if self.source else timezone.localdate())
            if period:
                data["when_text"], end = period
                # 時期だけを直した時は、前の時期の日付を残さない
                if not day or (same_day and "when_text" in self.changed_data):
                    data["date"] = end
            elif not day:
                self.add_error("date", "この時期の書き方からは日付を決められません。期間の終わりの日を入れてください。")
            elif same_day and "when_text" in self.changed_data:
                self.add_error("date", "この時期の書き方からは日付を決められません。期間の終わりの日に直してください。")
        elif not day:
            self.add_error("date", "日付か時期のどちらかを入れてください。")
        elif same_day and self.initial.get("when_text"):
            self.add_error("date", "時期を消す時は、決まった日付に直してください(今の日付は、時期の終わりの日です)。")
        return data


class TimelineEntryForm(NoColonMixin, forms.ModelForm):
    class Meta:
        model = TimelineEntry
        fields = ["date", "kind", "title", "memo"]
        widgets = {"date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"), "memo": forms.Textarea(attrs={"rows": 3})}


class MoveCandidateForm(NoColonMixin, forms.ModelForm):
    """移動の候補を直して歩みに反映する。馬のほうを変えるかは、毎回選ぶ"""
    new_status = forms.ChoiceField(label="馬のステータスも更新する", required=False, choices=[("", "(変更しない)")] + [(s, s) for s in HORSE_STATUSES])
    update_location = forms.BooleanField(label="馬の在厩地も、この行き先に更新する", required=False)

    class Meta:
        model = MoveCandidate
        fields = ["date", "kind", "place"]
        widgets = {"date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")}

    def clean_date(self):
        if self.cleaned_data["date"] > timezone.localdate():
            raise forms.ValidationError("これからの移動は、予定の「復帰」に入れてください。")
        return self.cleaned_data["date"]


class TrainingTimeForm(NoColonMixin, forms.ModelForm):
    class Meta:
        model = TrainingTime
        fields = ["date", "course", "splits", "workout", "rider", "strength", "partner"]
        widgets = {"date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")}

    def clean_splits(self):
        value = re.sub(r"\s+", "", unicodedata.normalize("NFKC", self.cleaned_data.get("splits") or ""))
        if not re.fullmatch(r"\d{2,3}\.\d(-\d{2,3}\.\d){1,7}", value):
            raise forms.ValidationError("52.8-38.4-25.1-12.6 の形(ハイフン区切り、小数1桁)で入力してください。")
        return value

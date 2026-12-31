import re
from io import BytesIO
from pathlib import Path

from django import forms
from django.core.files.uploadedfile import SimpleUploadedFile
from django.forms import inlineformset_factory

from core.forms import EMPTY_CHOICE, NoColonMixin
from horses.models import Club, Horse

from .drafts import parse_segments
from .months import month_of
from .models import FeeTemplate, Installment, Invoice, InvoiceLine, Prize, Refund, month_validator

MONTH_WIDGET = forms.TextInput(attrs={"type": "month", "placeholder": "2026-09"})
DATE_WIDGET = forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")
YEN_WIDGET = forms.NumberInput(attrs={"data-yen": "1"})     # 入力は数字のまま、下に ¥12,345 の形で出す(yen-echo.js)


class InvoiceNewForm(NoColonMixin, forms.Form):
    club = forms.ModelChoiceField(label="クラブ", queryset=Club.objects.all())
    billing_month = forms.CharField(label="請求の対象月", validators=[month_validator], widget=MONTH_WIDGET)


class InvoiceForm(NoColonMixin, forms.ModelForm):
    class Meta:
        model = Invoice
        fields = ["issue_date", "debit_date", "billed_total", "payout_total", "carryover", "net_total", "paid", "memo"]
        widgets = {"issue_date": DATE_WIDGET, "debit_date": DATE_WIDGET, "memo": forms.Textarea(attrs={"rows": 2}),
                   "billed_total": YEN_WIDGET, "payout_total": YEN_WIDGET, "carryover": YEN_WIDGET, "net_total": YEN_WIDGET}
        help_texts = {"net_total": "空欄なら「請求金額 − お支払額 + 前回繰越」で計算します"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["net_total"].required = False

    def clean(self):
        data = super().clean()
        if data.get("net_total") is None:
            data["net_total"] = (data.get("billed_total") or 0) - (data.get("payout_total") or 0) + (data.get("carryover") or 0)
        return data


class LineHorseField(forms.ModelChoiceField):
    """明細の馬。「（選択）」(未選択)と「クラブ共通」を分ける。クラブ共通は馬なしで保存する"""
    CLUB = "club"

    def to_python(self, value):
        return None if value == self.CLUB else super().to_python(value)


class InvoiceLineForm(NoColonMixin, forms.ModelForm):
    horse = LineHorseField(label="馬", queryset=Horse.objects.none(), required=False)

    class Meta:
        model = InvoiceLine
        fields = ["horse", "category", "amount", "memo"]
        widgets = {"amount": YEN_WIDGET}

    def __init__(self, *args, club=None, **kwargs):
        super().__init__(*args, **kwargs)
        qs = Horse.objects.filter(club=club) if club else Horse.objects.all()
        field = self.fields["horse"]
        field.queryset = qs
        field.widget.choices = [("", EMPTY_CHOICE), (LineHorseField.CLUB, "クラブ共通")] + [(h.pk, str(h)) for h in qs]
        if self.instance.pk and self.instance.horse_id is None:
            self.initial["horse"] = LineHorseField.CLUB
        # 表の中の欄はラベルを出さないので、読み上げ用の名前を付ける
        for name, f in self.fields.items():
            f.widget.attrs["aria-label"] = f.label

    def clean(self):
        data = super().clean()
        if not self.data.get(self.add_prefix("horse")):
            self.add_error("horse", "馬かクラブ共通を選んでください。")
        return data


InvoiceLineFormSet = inlineformset_factory(
    Invoice, InvoiceLine, form=InvoiceLineForm, extra=1, can_delete=True,
)


class AttachmentForm(NoColonMixin, forms.Form):
    file = forms.FileField(label="原本(PDF・画像)", help_text="紙の請求書は、iPhone・iPad で撮った写真でもかまいません。机に置いて、紙全体が入るように撮ります。")

    def clean_file(self):
        from django.conf import settings
        from core.files import extension
        from .models import attachment_type
        f = self.cleaned_data["file"]
        heic = extension(f.name) in (".heic", ".heif")
        if attachment_type(f.name) is None and not heic:
            raise forms.ValidationError("PDF、PNG、JPEG、HEICのファイルを選んでください。")
        if f.size > settings.MAX_UPLOAD_BYTES:
            raise forms.ValidationError("ファイルが大きすぎます(20MBまで)。")
        return self._to_jpeg(f) if heic else f

    @staticmethod
    def _to_jpeg(f):
        """iPhone・iPad の写真(HEIC)を JPEG にする(ブラウザで開けるように)。撮影場所などの情報は入れない"""
        from horses.photos import PhotoError, _open
        try:
            image = _open(f)
        except PhotoError as e:
            raise forms.ValidationError(f"{e}。") from e
        out = BytesIO()
        image.save(out, "JPEG", quality=92)
        return SimpleUploadedFile(Path(f.name).stem + ".jpg", out.getvalue(), "image/jpeg")


class RefundUploadForm(AttachmentForm):
    """返金の通知。書面が無い時は、ファイルなしで手で入れる"""
    club = forms.ModelChoiceField(label="クラブ", queryset=Club.objects.all())
    file = forms.FileField(label="通知(PDF・画像)", required=False, help_text="スマホの写真でもかまいません。空のままなら、手で入れる欄だけを作ります。")
    field_order = ["club", "file"]

    def clean_file(self):
        return super().clean_file() if self.cleaned_data.get("file") else None


class RefundForm(NoColonMixin, forms.ModelForm):
    remember = forms.BooleanField(label="通知の名前を、この馬の別名として覚える", required=False, initial=True)

    class Meta:
        model = Refund
        fields = ["horse", "amount", "paid_on", "billing_month", "reason"]
        widgets = {"amount": YEN_WIDGET, "paid_on": DATE_WIDGET, "billing_month": MONTH_WIDGET}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["horse"].queryset = Horse.objects.filter(club=self.instance.club)
        for name in ("horse", "amount", "paid_on"):
            self.fields[name].required = True
        if self.instance.name:
            # 名前を読み違えていそうな時は、間違った別名を覚えないように、初めは外しておく
            self.fields["remember"].initial = all(c["ok"] for c in self.instance.checks if "名前" in c["name"])
            self.fields["horse"].help_text = f"通知の名前: {self.instance.name}"
        else:
            del self.fields["remember"]

    def clean_amount(self):
        if not self.cleaned_data["amount"]:
            raise forms.ValidationError("戻る金額を、1円以上で入れてください。")
        return self.cleaned_data["amount"]

    def clean(self):
        data = super().clean()
        if data.get("paid_on") and not data.get("billing_month") and "billing_month" not in self.errors:
            data["billing_month"] = month_of(data["paid_on"])
        same = Refund.objects.filter(horse=data.get("horse"), amount=data.get("amount"), paid_on=data.get("paid_on"),
                                     confirmed_at__isnull=False, resolved_at__isnull=True).exclude(pk=self.instance.pk)
        if data.get("horse") and data.get("amount") and data.get("paid_on") and same.exists():
            raise forms.ValidationError("同じ馬・同じ額・同じ振込日の返金が、もう登録されています。同じ通知なら、こちらは削除してください。")
        return data


class PrizeForm(NoColonMixin, forms.ModelForm):
    class Meta:
        model = Prize
        fields = ["horse", "date", "race_name", "amount", "withholding", "kind", "invoice", "memo"]
        widgets = {"date": DATE_WIDGET, "amount": YEN_WIDGET, "withholding": YEN_WIDGET}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["invoice"].required = False
        self.fields["withholding"].required = False   # 空欄は 0

    def clean_withholding(self):
        return self.cleaned_data.get("withholding") or 0


class PrizeFilterForm(NoColonMixin, forms.Form):
    horse = forms.ModelChoiceField(label="馬", queryset=Horse.objects.all(), required=False, empty_label="すべて")
    year = forms.IntegerField(label="年", required=False, min_value=2000, max_value=2100)


class FeeTemplateForm(NoColonMixin, forms.ModelForm):
    class Meta:
        model = FeeTemplate
        fields = ["club", "horse", "category", "amount", "valid_from", "valid_to"]
        widgets = {"valid_from": MONTH_WIDGET, "valid_to": MONTH_WIDGET, "amount": YEN_WIDGET}

    def clean(self):
        data = super().clean()
        club, horse = data.get("club"), data.get("horse")
        if club and horse and horse.club_id != club.id:
            self.add_error("horse", "選んだクラブの馬ではありません。")
        return data


class InstallmentForm(NoColonMixin, forms.ModelForm):
    class Meta:
        model = Installment
        fields = ["due_month", "amount"]
        widgets = {"due_month": MONTH_WIDGET, "amount": YEN_WIDGET}


class InstallmentSetForm(NoColonMixin, forms.Form):
    start_month = forms.CharField(label="最初の引落月", validators=[month_validator], widget=MONTH_WIDGET)
    segments = forms.CharField(
        label="金額×回数", widget=forms.Textarea(attrs={"rows": 2, "placeholder": "5000×1, 3000×6, 2500×10"}),
        help_text="額が変わる区切りごとに『金額×回数』をカンマで並べます。一括なら『50000×1』。",
    )

    def clean_segments(self):
        try:
            return parse_segments(self.cleaned_data["segments"])
        except ValueError as e:
            raise forms.ValidationError(str(e))

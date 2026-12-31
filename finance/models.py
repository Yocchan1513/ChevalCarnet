from django.core.validators import RegexValidator
from django.db import models

from horses.models import Club, Horse

# 入会費: 入会した月の請求書に出るクラブ共通の費用(「入 会 費 (10%)」のように書かれる)
LINE_CATEGORIES = ["出資金", "維持費", "保険料", "月会費", "入会費", "遡り維持費", "補助金", "割引", "返金", "その他"]
TEMPLATE_CATEGORIES = ["維持費", "保険料", "月会費", "その他"]
PRIZE_KINDS = ["賞金", "分配金", "出資返戻", "その他"]
# 回収率の分母の区分。割引(ポイント等の割引充当)と返金(ファンド解散などで戻る出資金。マイナスで入れる)は出資金から引く。
# 返金は回収(賞金・分配金・出資返戻)には数えない
INVEST_CATEGORIES = {"出資金", "割引", "返金"}

month_validator = RegexValidator(r"^\d{4}-(0[1-9]|1[0-2])$", "YYYY-MM の形式で入力してください")


def _choices(values):
    return [(v, v) for v in values]


class FeeTemplate(models.Model):
    """毎月の定額費用(維持費・保険料・月会費など)。出資金は Installment で管理する。"""
    club = models.ForeignKey(Club, verbose_name="クラブ", on_delete=models.CASCADE, related_name="fee_templates")
    horse = models.ForeignKey(Horse, verbose_name="馬", null=True, blank=True, on_delete=models.CASCADE,
                              help_text="空欄ならクラブ共通(月会費など)")
    category = models.CharField("区分", max_length=20, choices=_choices(TEMPLATE_CATEGORIES))
    amount = models.IntegerField("金額(円・税込)")
    valid_from = models.CharField("適用開始(YYYY-MM)", max_length=7, validators=[month_validator])
    valid_to = models.CharField("適用終了(YYYY-MM)", max_length=7, blank=True, validators=[month_validator],
                                help_text="空欄なら継続")

    class Meta:
        ordering = ["club__name", "horse__name", "category", "valid_from"]

    def is_valid_for(self, month):
        return self.valid_from <= month and (not self.valid_to or self.valid_to >= month)


class Invoice(models.Model):
    DRAFT, CONFIRMED = "draft", "confirmed"
    club = models.ForeignKey(Club, verbose_name="クラブ", on_delete=models.PROTECT, related_name="invoices")
    billing_month = models.CharField("請求の対象月", max_length=7, validators=[month_validator])
    issue_date = models.DateField("発行日", null=True, blank=True)
    debit_date = models.DateField("引落(振替)日", null=True, blank=True)
    billed_total = models.IntegerField("請求金額(当月発生分)", default=0)
    payout_total = models.IntegerField("お支払額(分配金)", default=0)
    carryover = models.IntegerField("前回繰越", default=0)
    net_total = models.IntegerField("引落額(差引)", default=0)
    expected_total = models.IntegerField("想定額(下書き作成時)", null=True, blank=True)
    status = models.CharField(max_length=10, default=DRAFT,
                              choices=[(DRAFT, "下書き"), (CONFIRMED, "確定")])
    paid = models.BooleanField("引落を確認した", default=False)
    source = models.CharField(max_length=20, default="manual")
    memo = models.TextField("メモ", blank=True)

    class Meta:
        ordering = ["-billing_month", "club__name"]
        constraints = [models.UniqueConstraint(fields=["club", "billing_month"], name="uniq_invoice_month")]

    @property
    def is_confirmed(self):
        return self.status == self.CONFIRMED

    def lines_total(self):
        return sum(l.amount for l in self.lines.all())


class InvoiceLine(models.Model):
    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, related_name="lines")
    horse = models.ForeignKey(Horse, verbose_name="馬", null=True, blank=True, on_delete=models.PROTECT,
                              help_text="空欄ならクラブ共通")
    category = models.CharField("区分", max_length=20, choices=_choices(LINE_CATEGORIES))
    amount = models.IntegerField("金額(円)")
    expected_amount = models.IntegerField(null=True, blank=True)  # 下書き作成時の想定額
    memo = models.CharField("メモ", max_length=200, blank=True)
    # 引落(口座振替)が請求書の引落額と一致した時に付く(finance/debits.py)。画面の明細の表に印が出る
    checked_at = models.DateTimeField("確認した日時", null=True, blank=True)

    class Meta:
        ordering = ["horse__name", "id"]


class Installment(models.Model):
    """出資金の支払予定。一括は1行、分割は引落月ごとに1行。"""
    horse = models.ForeignKey(Horse, verbose_name="馬", on_delete=models.CASCADE, related_name="installments")
    due_month = models.CharField("引落月", max_length=7, validators=[month_validator])
    amount = models.IntegerField("金額(円)")
    invoice_line = models.OneToOneField(InvoiceLine, null=True, blank=True, on_delete=models.SET_NULL,
                                        related_name="installment")

    class Meta:
        ordering = ["horse__name", "due_month"]


def upload_path(instance, filename):
    import uuid
    from pathlib import Path
    return f"invoices/{uuid.uuid4().hex}{Path(filename).suffix.lower()}"


# 請求書の原本として受け付けるファイル(拡張子 → 種類)。画面の添付・Paperless の取り込み・ダウンロードで共通
ATTACHMENT_TYPES = {".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}


def attachment_type(name):
    """ファイル名から原本の種類(MIME)。受け付けない拡張子なら None"""
    from core.files import extension
    return ATTACHMENT_TYPES.get(extension(name))


class Attachment(models.Model):
    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, related_name="attachments")
    file = models.FileField(upload_to=upload_path)
    original_name = models.CharField(max_length=200)
    mime = models.CharField(max_length=100, blank=True)
    sha256 = models.CharField(max_length=64, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


class Prize(models.Model):
    horse = models.ForeignKey(Horse, verbose_name="馬", on_delete=models.CASCADE, related_name="prizes")
    date = models.DateField("日付", help_text="受け取った日(支払日)。年間の収支は、この日付で年を区切ります")
    race_name = models.CharField("レース名", max_length=100, blank=True)
    amount = models.IntegerField("金額(円・口数按分後の実受取額)")
    withholding = models.IntegerField("源泉徴収税額(円)", default=0,
                                      help_text="差し引かれた源泉徴収の税額。金額(実受取額)には含めない。無ければ 0")
    kind = models.CharField("種別", max_length=20, choices=_choices(PRIZE_KINDS), default=PRIZE_KINDS[0])
    invoice = models.ForeignKey(Invoice, null=True, blank=True, on_delete=models.SET_NULL, related_name="prizes",
                                verbose_name="請求書")
    memo = models.CharField("メモ", max_length=200, blank=True)

    class Meta:
        ordering = ["-date", "-id"]


class ExtractionCandidate(models.Model):
    """請求書の原本から読み取った「候補」。確認して反映するまで、請求書の数字は変わらない。"""
    attachment = models.ForeignKey(Attachment, on_delete=models.CASCADE, related_name="candidates")
    method = models.CharField(max_length=20)  # pdf_text / ocr_local
    raw_text = models.TextField(blank=True)
    fields_json = models.JSONField(default=dict)
    ok = models.BooleanField(default=False)  # 必須項目を読めて、検算がすべて合った
    created_at = models.DateTimeField(auto_now_add=True)
    applied_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    @property
    def method_label(self):
        return {"pdf_text": "PDFのテキスト", "ocr_local": "OCR(この端末内で処理)"}.get(self.method, self.method)


class InvoiceLabel(models.Model):
    """汎用の読み取りで、請求書の見出しが何を表すかを、クラブごとに覚えたもの(候補の画面の「見出しの読み方」で選ぶ)"""
    # 明細の区分のほかに選べる意味(finance/extract/generic.py の KINDS と同じ名前)
    SPECIAL = [("total", "小計・合計"), ("payout", "お支払額(分配金)"), ("ignore", "金額ではない(口数・累計など)")]
    club = models.ForeignKey(Club, on_delete=models.CASCADE, related_name="invoice_labels")
    key = models.CharField("そろえた見出し", max_length=100)      # generic.label_key を通したもの
    label = models.CharField("見出し", max_length=100)
    kind = models.CharField("意味", max_length=20, choices=_choices(LINE_CATEGORIES) + SPECIAL)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["club", "key"], name="unique_invoice_label")]

    def __str__(self):
        return f"{self.label} → {self.get_kind_display()}"


class PaperlessDocument(models.Model):
    """Paperless-ngx の請求書の書類を、取り込んだ(または試した)記録。記録のある書類は二度と試さない(やり直す時は消して読み直す)"""
    # 発信元に当たるクラブが無い書類は記録しない(クラブの「Paperless の発信元」を設定すれば、次の回に取り込まれる)
    # 解決済み: 読めなかった書類を、手で入れたなどの理由で「確認が必要なもの」から外したもの(理由は読めなかった時のまま残す)
    IMPORTED, ATTACHED, EXISTS, FAILED, RESOLVED = "imported", "attached", "exists", "failed", "resolved"
    RESULTS = [(IMPORTED, "下書きを作った"), (ATTACHED, "下書きに原本を付けた"), (EXISTS, "既にある"), (FAILED, "読めなかった"),
               (RESOLVED, "解決済み")]
    doc_id = models.PositiveIntegerField("Paperless の書類ID", unique=True)
    title = models.CharField("タイトル", max_length=300, blank=True)
    correspondent = models.CharField("発信元", max_length=200, blank=True)
    club = models.ForeignKey(Club, null=True, blank=True, on_delete=models.SET_NULL, related_name="paperless_documents")
    billing_month = models.CharField("請求の対象月", max_length=7, blank=True)
    result = models.CharField("結果", max_length=10, choices=RESULTS)
    reason = models.CharField("理由", max_length=300, blank=True)
    invoice = models.ForeignKey(Invoice, null=True, blank=True, on_delete=models.SET_NULL, related_name="paperless_documents")
    checked_at = models.DateTimeField("試した日時")

    class Meta:
        ordering = ["-doc_id"]

    def __str__(self):
        return f"Paperless #{self.doc_id} {self.title}"

    @property
    def url(self):
        """Paperless の書類の画面(PAPERLESS_URL が無ければ空)"""
        from django.conf import settings
        return f"{settings.PAPERLESS_URL}/documents/{self.doc_id}/details" if settings.PAPERLESS_URL else ""


class DebitNotice(models.Model):
    """口座振替(引落)の知らせ。外部のアシスタントが、家計簿アプリの明細から見つけて API(POST /api/v1/debits)で送る(振替先の名前・振替日・金額)。

    振替先の名前からクラブを決め、振替日・金額で請求書を探し(finance/debits.py)、確定済みで引落額が同じなら「引落を確認した」と明細の確認を付ける。
    下書き・金額の違い・見つからない時は印を付けず、ホームの「確認が必要なもの」に出す(照合し直すか、対応済みにするまで)。"""
    MATCHED, ALREADY, DRAFT, MISMATCH, NOT_FOUND = "matched", "already_paid", "draft", "mismatch", "not_found"
    UNKNOWN_PAYEE = "unknown_payee"
    RESULTS = [(MATCHED, "一致(引落を確認した)"), (ALREADY, "一致(確認済み)"), (DRAFT, "請求書が下書き"),
               (MISMATCH, "金額が違う"), (NOT_FOUND, "請求書が見つからない"), (UNKNOWN_PAYEE, "振替先が分からない")]
    PENDING = (DRAFT, MISMATCH, NOT_FOUND, UNKNOWN_PAYEE)
    # 振替先の名前(payee)からクラブが決まらない時は空(UNKNOWN_PAYEE)。「確認が必要なもの」でクラブを選ぶと決まる
    club = models.ForeignKey(Club, verbose_name="クラブ", null=True, blank=True, on_delete=models.CASCADE, related_name="debit_notices")
    payee = models.CharField("振替先の名前", max_length=100, blank=True, help_text="送り手が送った名前(そのまま)")
    date = models.DateField("振替日")
    amount = models.IntegerField("金額(円)")
    transaction_id = models.CharField("明細のID", max_length=100, blank=True, db_index=True,
                                      help_text="送り手(マネーフォワード)の明細のID。同じIDの知らせは1件にまとめる")
    sender = models.CharField("送り手", max_length=100, blank=True, help_text="API トークンの名前")
    invoice = models.ForeignKey(Invoice, null=True, blank=True, on_delete=models.SET_NULL, related_name="debit_notices",
                                verbose_name="請求書")
    result = models.CharField("結果", max_length=20, choices=RESULTS)
    received_at = models.DateTimeField("受け取った日時", auto_now_add=True)
    last_received_at = models.DateTimeField("最後に届いた日時", null=True, blank=True)
    receive_count = models.PositiveIntegerField("届いた回数", default=1)
    # 同じ明細IDで、日付か金額が違う知らせが来た時: 前の値は上書きせず、届いた値をここに残して「確認が必要なもの」に出す
    conflict_date = models.DateField("違う知らせの振替日", null=True, blank=True)
    conflict_amount = models.IntegerField("違う知らせの金額(円)", null=True, blank=True)
    conflict_at = models.DateTimeField("違う知らせが届いた日時", null=True, blank=True)
    checked_at = models.DateTimeField("照合した日時", null=True, blank=True)
    # 照合で「一致(引落を確認した)」になった日時。定期処理がこれを見て「引落を確認しました」を知らせる(horses/reminders.py)
    matched_at = models.DateTimeField("一致した日時", null=True, blank=True)
    resolved_at = models.DateTimeField("対応済み", null=True, blank=True)

    class Meta:
        ordering = ["-date", "-id"]

    @property
    def pending(self):
        return (self.result in self.PENDING or self.conflict_at is not None) and self.resolved_at is None


class Refund(models.Model):
    """出資金の返金(募集の取り下げ・ファンドの解散など)。通知から読んだ値を自分で確かめて「予定」にし、
    その月の請求書に区分「返金」のマイナスの行として足す(finance/refunds.py)。行を消すと予定に戻る。"""
    club = models.ForeignKey(Club, verbose_name="クラブ", on_delete=models.PROTECT, related_name="refunds")
    horse = models.ForeignKey(Horse, verbose_name="馬", null=True, blank=True, on_delete=models.SET_NULL, related_name="refunds")
    name = models.CharField("通知の馬の名前", max_length=100, blank=True)
    amount = models.PositiveIntegerField("振り込まれる額(円)", null=True, blank=True)
    paid_on = models.DateField("振込日", null=True, blank=True)
    billing_month = models.CharField("入れる月(請求の対象月)", max_length=7, blank=True, validators=[month_validator],
                                     help_text="書面に対象月があればその月。無ければ、振り込まれた月")
    reason = models.CharField("理由", max_length=100, blank=True, help_text="例: 募集取り下げ")
    file = models.FileField("通知の原本", upload_to=upload_path, blank=True)
    original_name = models.CharField(max_length=200, blank=True)
    raw_text = models.TextField(blank=True)
    checks = models.JSONField(default=list, blank=True)
    line = models.OneToOneField(InvoiceLine, null=True, blank=True, on_delete=models.SET_NULL, related_name="refund")
    created_at = models.DateTimeField(auto_now_add=True)
    confirmed_at = models.DateTimeField("内容を確かめた日時", null=True, blank=True)
    resolved_at = models.DateTimeField("対応済み", null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    @property
    def is_planned(self):
        """確かめてあって、まだ請求書に入っていない"""
        return bool(self.confirmed_at and self.horse_id and self.amount and not self.line_id and not self.resolved_at)

    @property
    def needs_review(self):
        """まだ確かめていない(確かめたあとに馬を消した時も)"""
        return not self.line_id and not self.resolved_at and not self.is_planned

    @property
    def state_label(self):
        return "請求書に入れた" if self.line_id else "対応済み" if self.resolved_at else "予定" if self.is_planned else "未確認"

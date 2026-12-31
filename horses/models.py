import re
import threading
import unicodedata
from contextlib import contextmanager
from datetime import date, time
from decimal import Decimal

from django.core.validators import MaxValueValidator, MinValueValidator, RegexValidator
from django.db import models
from django.db.models.functions import Coalesce
from django.db.models.signals import post_delete
from django.dispatch import receiver
from django.utils import timezone

from .weights import DAYS_PER_MONTH, GROWTH_MIN_DAYS, MAX_KG, MIN_KG, SMOOTH_WINDOW, weight_flags

WEEKDAYS = [(0, "月"), (1, "火"), (2, "水"), (3, "木"), (4, "金"), (5, "土"), (6, "日")]

# 流れに沿った順。新しく登録する馬の初期値は先頭の「育成中」
# 乗り出し間近: 休養・放牧中で、乗り出しの再開が近い(まだ乗り出していない)
HORSE_STATUSES = ["育成中", "入厩", "デビュー予定", "出走済み", "放牧中", "休養", "乗り出し間近", "乗り出し再開", "引退", "出資終了"]
# ステータスのバッジの色分け: デビューまで(prep)/ 出走している(racing)/ 休んでいる(rest)/ 引退・出資終了(retired。控えめ)
STATUS_GROUPS = {"育成中": "prep", "入厩": "prep", "デビュー予定": "prep", "出走済み": "racing",
                 "放牧中": "rest", "休養": "rest", "乗り出し間近": "rest", "乗り出し再開": "rest", "引退": "retired", "出資終了": "retired"}
# 現役でないステータス。ステータスを変えると「現役(一覧に表示)」もこれに合わせる(Horse.change_status・HorseForm)
# 出資終了: ファンド解散(募集取り下げ)など、引退ではないが出資が終わった馬
INACTIVE_STATUSES = ("引退", "出資終了")


def is_active_status(status):
    return status not in INACTIVE_STATUSES


def active_q():
    """現役の馬の絞り込み(一覧・API・馬体重の比べで共通)。「現役(一覧に表示)」が付いていて、現役でないステータスでない"""
    return models.Q(is_active=True) & ~models.Q(status__in=INACTIVE_STATUSES)


# 厩舎の所属。空は「未定」(表示は厩舎名だけ)。地方は競馬場名(大井、園田など)を別に持つ
ASSUMED_BIRTHDAY = (4, 1)
STABLE_AREAS = [("美浦", "美浦"), ("栗東", "栗東"), ("地方", "地方")]
RACE_SURFACES = ["芝", "ダート"]
RACE_GOINGS = ["良", "稍重", "重", "不良"]
REPORT_KINDS = ["週報", "月報", "調教時計", "レース結果", "写真", "その他"]
SEXES = ["牡", "牝", "セン"]
# レースの結果区分。戦数・着外に数えるのは、完走(着順あり)・競走中止・失格だけ
RACE_OUTCOMES = ["完走", "競走中止", "失格", "出走取消", "競走除外", "開催中止"]
COUNTED_OUTCOMES = {"完走", "競走中止", "失格"}
# 出走予定の状態。Home には「予定」だけを出す。回避・除外も記録として残す(馬の画面の「出走予定」で見られる)
PLAN_STATUSES = ["予定", "出走", "回避", "除外"]


DEFAULT_CLUB_COLOR = "#8A94A6"


def _no_space(text):
    return "".join(unicodedata.normalize("NFKC", text).split())


class Club(models.Model):
    name = models.CharField("クラブ名", max_length=100)
    short_name = models.CharField("略称", max_length=4, blank=True,
                                  help_text="スマホの一覧で、クラブ名の代わりに出す(4文字まで)。空欄ならクラブ名を出します")
    color = models.CharField("色", max_length=7, default=DEFAULT_CLUB_COLOR,
                             validators=[RegexValidator(r"^#[0-9A-Fa-f]{6}$", "#RRGGBB の形で指定してください")],
                             help_text="一覧や詳細で、クラブ名の前に出す丸の色")
    login_url = models.URLField("会員ページのURL", blank=True)
    check_weekdays = models.CharField(max_length=20, blank=True)
    check_time = models.TimeField("確認の時刻", default=time(18, 30))
    notify_chat = models.BooleanField("Discordで通知する", default=True)
    notify_push = models.BooleanField("Web Pushで通知する", default=True)
    maintenance_mode = models.CharField(
        "維持費の請求方式", max_length=10, default="fixed",
        choices=[("fixed", "固定額"), ("variable", "毎月変動(実費按分)")],
        help_text="毎月変動なら、請求書の下書きは前月の額で作ります",
    )
    invoice_parser = models.CharField(
        "請求書の読み取りルール", max_length=20, blank=True,
        help_text="PDF・画像から候補を読み取る時の形式。空欄なら自動で判別します",
    )
    debit_lag_months = models.PositiveSmallIntegerField("引落月のずれ(か月)", default=1,
                                                         help_text="請求の対象月から引落月まで。例: 9月分が11月に引き落とされるなら2")
    debit_day = models.PositiveSmallIntegerField("引落日(日)", default=27)
    # 口座振替の知らせ(外部のアシスタントから。finance/debits.py)の振替先の名前がこれを含めば、このクラブの引落とみる
    debit_payee_names = models.CharField("口座振替の振替先の名前", max_length=200, blank=True,
                                         help_text="家計簿の明細に出る振替先の名前(カンマ区切りで複数。一部でよい)。"
                                                   "知らせのクラブを決めるのに使う。空欄でも、クラブ名・略称と同じ名前なら当たる")
    # クラブから届くメールの見張り(horses/mailwatch.py)。差出人が一致し、件名の条件にも合えば知らせる
    mail_senders = models.TextField("差出人のメールアドレス", blank=True,
                                    help_text="1行に1つ(カンマ区切りも可)。「@example.com」と書くと、そのドメインからのメールすべて")
    mail_subject_include = models.CharField("件名にこの語を含むものだけ", max_length=200, blank=True,
                                            help_text="カンマ区切りで複数(どれか1つを含めば対象)。空ならすべて")
    mail_subject_exclude = models.CharField("件名にこの語を含むものは除く", max_length=200, blank=True,
                                            help_text="カンマ区切りで複数(どれか1つでも含めば除く)。例: 追加募集")
    # 請求書の発行のお知らせのメール: 件名がこの形なら、件名の条件に関係なく拾い、「確認が必要なもの」に請求書を入れる作業を出す
    invoice_mail_subject = models.CharField(
        "請求書のお知らせの件名", max_length=200, blank=True,
        help_text="年と月の所に {年} {月} と書く(例: 「{年}年{月}月分 ご請求のご案内」)。件名にこの形が含まれれば当たり。空欄なら使わない")
    invoice_mail_month_offset = models.PositiveSmallIntegerField(
        "お知らせの月と請求書の月のずれ(か月)", default=0,
        help_text="件名の月から何か月前の請求書か。例: 「11月度」のお知らせが10月分の請求書なら 1")
    # Paperless-ngx から請求書を取り込む時(finance/paperless.py)、書類の発信元の名前がこれと同じならこのクラブ
    paperless_correspondent = models.CharField("Paperless の発信元", max_length=100, blank=True,
                                               help_text="Paperless-ngx で請求書に付けている発信元の名前(そのまま同じに)。空欄なら取り込まない")
    memo = models.TextField("メモ", blank=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name

    @property
    def label_short(self):
        return self.short_name or self.name

    @property
    def css_color(self):
        """style属性に入れる色。バックアップの復元などで形式外の値が入っても既定色にする"""
        return self.color if re.fullmatch(r"#[0-9A-Fa-f]{6}", self.color or "") else DEFAULT_CLUB_COLOR

    def sender_list(self):
        return [s.strip().lower() for s in self.mail_senders.replace(",", "\n").splitlines() if s.strip()]

    def mail_from_me(self, address):
        """差出人がこのクラブか(完全一致。「@ドメイン」ならドメインの一致)"""
        address = (address or "").strip().lower()
        return bool(address) and any(address == s or (s.startswith("@") and address.endswith(s)) for s in self.sender_list())

    def mail_subject_ok(self, subject):
        words = lambda text: [w.strip() for w in text.split(",") if w.strip()]
        subject = subject or ""
        include, exclude = words(self.mail_subject_include), words(self.mail_subject_exclude)
        if include and not any(w in subject for w in include):
            return False
        return not any(w in subject for w in exclude)

    def invoice_mail_month(self, subject):
        """件名が請求書のお知らせの形なら、請求書の対象月(YYYY-MM。ずれを引いた月)。違えば None。
        全角・半角はそろえ(NFKC)、空白は無視して比べる"""
        pattern = _no_space(self.invoice_mail_subject)
        if "{年}" not in pattern or "{月}" not in pattern:
            return None
        regex = "".join({"{年}": r"(?P<y>\d{4})", "{月}": r"(?P<m>\d{1,2})"}.get(part, re.escape(part))
                        for part in re.split(r"(\{年\}|\{月\})", pattern))
        try:
            m = re.search(regex, _no_space(subject or ""))
        except re.error:              # {年} {月} が2回ずつある時など(設定の画面では入れられない)
            return None
        if not m or not 1 <= int(m.group("m")) <= 12:
            return None
        index = int(m.group("y")) * 12 + int(m.group("m")) - 1 - self.invoice_mail_month_offset
        return f"{index // 12:04d}-{index % 12 + 1:02d}"

    def weekday_list(self):
        return [int(x) for x in self.check_weekdays.split(",") if x]

    def weekday_display(self):
        names = dict(WEEKDAYS)
        return "・".join(names[d] for d in self.weekday_list()) or "未設定"

    def is_check_day(self, day):
        return day.weekday() in self.weekday_list()


class Horse(models.Model):
    club = models.ForeignKey(Club, verbose_name="クラブ", on_delete=models.PROTECT, related_name="horses")
    name = models.CharField("馬名", max_length=100)
    club_horse_no = models.CharField("愛馬番号", max_length=50, blank=True)
    aliases = models.CharField("別名(募集名など)", max_length=200, blank=True,
                               help_text="請求書の馬名との照合に使います。カンマ区切り")
    shares = models.PositiveIntegerField("持口", default=1)
    total_shares = models.PositiveIntegerField("総口数", null=True, blank=True)
    birth_year = models.PositiveSmallIntegerField("生年", null=True, blank=True)
    sire = models.CharField("父", max_length=100, blank=True)
    dam = models.CharField("母", max_length=100, blank=True)
    dam_sire = models.CharField("母の父", max_length=100, blank=True)
    stable = models.CharField("厩舎", max_length=100, blank=True)
    stable_area = models.CharField("所属", max_length=4, blank=True, default="", choices=STABLE_AREAS)
    stable_track = models.CharField("競馬場(地方)", max_length=20, blank=True, help_text="所属が地方のとき。例: 大井、園田")
    status = models.CharField("ステータス", max_length=20, choices=[(s, s) for s in HORSE_STATUSES],
                              default=HORSE_STATUSES[0])
    payment_mode = models.CharField("出資金の払い方", max_length=12, blank=True,
                                    choices=[("lump", "一括"), ("installment", "分割")])
    purchase_note = models.CharField("出資金のメモ", max_length=200, blank=True,
                                     help_text="申込月・回数・割引の条件など")
    report_url = models.URLField("近況ページのURL", blank=True)
    # 馬の基本情報(表示用)
    sex = models.CharField("性別", max_length=2, choices=[(s, s) for s in SEXES], blank=True)
    coat = models.CharField("毛色", max_length=20, blank=True, help_text="例: 鹿毛、黒鹿毛、栗毛")
    birth_date = models.DateField("生年月日", null=True, blank=True)
    location = models.CharField("在厩地", max_length=100, blank=True, help_text="例: 栗東トレセン、NF早来")
    stable_planned = models.BooleanField("厩舎は入厩予定", default=False)
    race_class = models.CharField("クラス", max_length=30, blank=True, help_text="例: 新馬、未勝利、1勝クラス")
    recruit_name = models.CharField("募集馬名", max_length=100, blank=True, help_text="例: 〇〇の25")
    cross = models.CharField("クロス", max_length=200, blank=True, help_text="例: 4S×4D Halo")
    breeder = models.CharField("生産牧場", max_length=100, blank=True)
    rearing_farm = models.CharField("育成牧場", max_length=100, blank=True)
    english_name = models.CharField("英語名", max_length=100, blank=True)
    name_meaning = models.CharField("馬名の意味", max_length=200, blank=True)
    last_checked_at = models.DateTimeField("最終確認", null=True, blank=True)
    is_active = models.BooleanField("現役(一覧に表示)", default=True)
    memo = models.TextField("メモ", blank=True)

    class Meta:
        ordering = ["club__name", "name"]

    def __str__(self):
        return self.name

    def age(self, today=None):
        """馬齢(今年 − 生年)。クラブのサイトと同じ数え方。"""
        year = self.birth_date.year if self.birth_date else self.birth_year
        return (today or timezone.localdate()).year - year if year else None

    def birth_for_months(self):
        """月齢を数える起点。生年月日が無ければ、生年の4月1日とみなす(age_is_assumed)。"""
        if self.birth_date:
            return self.birth_date
        return date(self.birth_year, *ASSUMED_BIRTHDAY) if self.birth_year else None

    @property
    def age_is_assumed(self):
        return not self.birth_date and bool(self.birth_year)

    def months_old(self, on):
        """その日の月齢(小数1桁)。生年が分からなければ None"""
        birth = self.birth_for_months()
        return round((on - birth).days / DAYS_PER_MONTH, 1) if birth else None

    def change_status(self, new_status, on, report=None):
        """ステータスを変えて、移り変わりに残す。「現役(一覧に表示)」もステータスに合わせる。同じステータスなら何もしない。"""
        if new_status == self.status:
            return None
        change = HorseStatusChange.objects.create(horse=self, date=on, from_status=self.status, to_status=new_status, report=report)
        self.status, self.is_active = new_status, is_active_status(new_status)
        Horse.objects.filter(pk=self.pk).update(status=new_status, is_active=self.is_active)
        return change

    def sex_age(self, today=None):
        age = self.age(today)
        return f"{self.sex}{age}" if age is not None else self.sex

    def record(self):
        """成績(中央・地方をすべて含む)。結果として登録したレースの着順から数える。"""
        counted = self.races.filter(kind=Race.RESULT, outcome__in=COUNTED_OUTCOMES)
        # 完走は着順があるものだけ。競走中止・失格は着順が無く、着外として数える
        finishes = [f for o, f in counted.values_list("outcome", "finish") if o != "完走" or f is not None]
        first = sum(1 for f in finishes if f == 1)
        second = sum(1 for f in finishes if f == 2)
        third = sum(1 for f in finishes if f == 3)
        return {"starts": len(finishes), "wins": first, "text": f"{first}-{second}-{third}-{len(finishes) - first - second - third}",
                "summary": f"{len(finishes)}戦{first}勝"}

    @property
    def is_current(self):
        """現役か(active_q と同じ判断)"""
        return self.is_active and is_active_status(self.status)

    @property
    def status_group(self):
        return STATUS_GROUPS.get(self.status, "rest")

    def stable_label(self):
        """「美浦 〇〇」「栗東 〇〇」「大井 〇〇」。所属が未定なら厩舎名だけ"""
        if not self.stable:
            return ""
        prefix = (self.stable_track or "地方") if self.stable_area == "地方" else self.stable_area
        return f"{prefix} {self.stable}" if prefix else self.stable

    def days_since_check(self, today=None):
        if not self.last_checked_at:
            return None
        today = today or timezone.localdate()
        return (today - timezone.localtime(self.last_checked_at).date()).days


class Race(models.Model):
    """出走予定・結果。成績は、結果の着順から数える(中央・地方を区別して登録し、成績にはどちらも含める)。"""
    PLAN, RESULT = "plan", "result"
    JRA, NAR = "jra", "nar"
    horse = models.ForeignKey(Horse, verbose_name="馬", on_delete=models.CASCADE, related_name="races")
    kind = models.CharField("種別", max_length=10, choices=[(PLAN, "予定"), (RESULT, "結果")], default=PLAN)
    circuit = models.CharField("中央/地方", max_length=3, choices=[(JRA, "中央"), (NAR, "地方")], default=JRA)
    date = models.DateField("日付")
    race_name = models.CharField("レース名", max_length=100, blank=True)
    venue = models.CharField("場所", max_length=50, blank=True, help_text="例: 東京、大井")
    outcome = models.CharField("結果区分", max_length=10, choices=[(o, o) for o in RACE_OUTCOMES], default=RACE_OUTCOMES[0],
                               help_text="結果のレースだけ。出走取消・競走除外・開催中止は成績に数えません")
    finish = models.PositiveSmallIntegerField("着順", null=True, blank=True, help_text="結果が「完走」の時だけ")
    memo = models.CharField("メモ", max_length=200, blank=True)
    plan_status = models.CharField("予定の状態", max_length=5, choices=[(s, s) for s in PLAN_STATUSES], default=PLAN_STATUSES[0],
                                   help_text="予定のレースだけ。結果を登録すると「出走」になります")
    planned_on = models.DateField("予定が分かった日", null=True, blank=True, help_text="予定のレースだけ。空欄なら登録した日。「歩み」に使います")
    confirmed_on = models.DateField("出走が確定した日", null=True, blank=True, help_text="予定のレースだけ。確定したら入れる")
    # レースの詳しい記録(すべて任意)
    distance = models.PositiveSmallIntegerField("距離(m)", null=True, blank=True)
    surface = models.CharField("芝/ダート", max_length=5, blank=True, choices=[(s, s) for s in RACE_SURFACES])
    going = models.CharField("馬場状態", max_length=5, blank=True, choices=[(s, s) for s in RACE_GOINGS])
    weather = models.CharField("天気", max_length=10, blank=True, help_text="例: 晴、曇、雨")
    carried_weight = models.DecimalField("斤量(kg)", max_digits=4, decimal_places=1, null=True, blank=True)
    jockey = models.CharField("騎手", max_length=50, blank=True)
    horse_number = models.PositiveSmallIntegerField("馬番", null=True, blank=True)
    gate_number = models.PositiveSmallIntegerField("枠番", null=True, blank=True)
    field_size = models.PositiveSmallIntegerField("頭数", null=True, blank=True)
    popularity = models.PositiveSmallIntegerField("人気", null=True, blank=True)
    win_odds = models.DecimalField("単勝オッズ", max_digits=6, decimal_places=1, null=True, blank=True)
    time_seconds = models.DecimalField("タイム(秒)", max_digits=6, decimal_places=1, null=True, blank=True)
    margin = models.CharField("着差", max_length=20, blank=True, help_text="例: クビ、1 1/2")
    last_3f = models.DecimalField("上がり3F", max_digits=4, decimal_places=1, null=True, blank=True, help_text="例: 34.2")
    passing = models.CharField("通過順", max_length=30, blank=True, help_text="例: 3-3-2-1")
    weight_kg = models.PositiveSmallIntegerField("当日の馬体重(kg)", null=True, blank=True,
                                                 validators=[MinValueValidator(MIN_KG), MaxValueValidator(MAX_KG)],
                                                 help_text="結果のレースだけ。馬体重の記録にも残ります")
    weight_diff = models.SmallIntegerField("増減(kg)", null=True, blank=True, help_text="空欄なら前走の体重から自動で出します")

    class Meta:
        ordering = ["-date", "-id"]

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if self.kind == self.RESULT:
            # 同じ日の予定は「出走」にする(Home の予定と「結果を入れる」から外れる)
            Race.objects.filter(horse_id=self.horse_id, date=self.date, kind=self.PLAN, plan_status="予定").update(plan_status="出走")
        # 当日の馬体重を、馬体重の記録にも残す(結果のレースだけ)
        if self.kind == self.RESULT and self.weight_kg:
            HorseWeight.objects.update_or_create(race=self, defaults={
                "horse": self.horse, "date": self.date, "kg": self.weight_kg, "source": HorseWeight.RACE})
        else:
            HorseWeight.objects.filter(race=self).delete()

    @property
    def time_display(self):
        """タイム(秒)を 1:34.5 の形で"""
        return format_race_time(self.time_seconds)

    @property
    def course_display(self):
        """「芝1600m」の形"""
        return f"{self.surface}{self.distance}m" if self.distance else self.surface

    @property
    def counts_in_record(self):
        return self.kind == self.RESULT and self.outcome in COUNTED_OUTCOMES and (self.outcome != "完走" or self.finish is not None)

    def result_label(self):
        """一覧に出す結果: 完走なら着順、それ以外は区分名をそのまま。"""
        if self.kind != self.RESULT:
            return ""
        return str(self.finish) if self.outcome == "完走" and self.finish is not None else self.outcome


def format_race_time(seconds):
    if seconds is None:
        return ""
    minutes, rest = divmod(Decimal(seconds), 60)
    return f"{int(minutes)}:{rest:04.1f}" if minutes else f"{rest:.1f}"


def with_weight_changes(races):
    """レースの一覧(同じ馬)に weight_change を付ける。手で入れた増減があればそれ、無ければ前走(体重のある結果)との差。

    保存せず毎回計算するので、過去のレースを後から入れても、ずれない。"""
    races = list(races)
    previous = None
    for race in sorted(races, key=lambda r: (r.date, r.id)):
        race.weight_change = race.weight_diff
        if race.kind == Race.RESULT and race.weight_kg:
            if race.weight_change is None and previous is not None:
                race.weight_change = race.weight_kg - previous
            previous = race.weight_kg
    return races


def with_weight_flags(records):
    """馬体重の記録の一覧(同じ馬)に flags(怪しいと思う理由)を付ける。保存せず毎回判定する。

    印を付けるのは近況から入った記録だけで、確認済みの値には付けない。前の記録としては、どの出どころも使う。"""
    records = list(records)
    previous = None
    for w in sorted(records, key=lambda w: (w.date, w.id or float("inf"))):
        w.flags = []
        if w.source == HorseWeight.REPORT and w.checked_kg != w.kg:
            w.flags = weight_flags(w.kg, previous.kg if previous else None, (w.date - previous.date).days if previous else None,
                                   w.report.body if w.report else "")
        previous = w
    return records


def with_weight_growth(records):
    """馬体重の記録の一覧(同じ馬)に、flags に加えて増え方(monthly_change)と、ならした線の値(smooth)を付ける。

    確認していない ⚠ の値と、レースの当日の体重(輸送のあとの値で性格が違う)は、どちらの計算にも使わない。
    レースどうしの増減は、レースの記録の「増減」で見る。"""
    records = with_weight_flags(records)
    previous, window = None, []
    for w in sorted(records, key=lambda w: (w.date, w.id or float("inf"))):
        w.monthly_change, w.smooth = None, None
        if w.flags or w.source == HorseWeight.RACE:
            continue
        if previous and (w.date - previous.date).days >= GROWTH_MIN_DAYS:
            w.monthly_change = round((w.kg - previous.kg) / (w.date - previous.date).days * DAYS_PER_MONTH)
        previous = w
        window = (window + [w.kg])[-SMOOTH_WINDOW:]
        w.smooth = round(sum(window) / len(window), 1)
    return records


class Report(models.Model):
    horse = models.ForeignKey(Horse, verbose_name="馬", on_delete=models.CASCADE, related_name="reports")
    date = models.DateField("日付", default=timezone.localdate)
    kind = models.CharField("種別", max_length=20, choices=[(k, k) for k in REPORT_KINDS], default=REPORT_KINDS[0])
    location = models.CharField("在厩場所", max_length=100, blank=True, help_text="例: 栗東トレセン")
    body = models.TextField("原文(貼り付け)", blank=True)
    note = models.TextField("自分用メモ", blank=True)
    checked = models.BooleanField("確認済み", default=False)
    checked_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date", "-id"]

    def save(self, *args, **kwargs):
        if self.checked and not self.checked_at:
            self.checked_at = timezone.now()
        elif not self.checked:
            self.checked_at = None
        super().save(*args, **kwargs)
        if self.checked:
            horse = self.horse
            if not horse.last_checked_at or horse.last_checked_at < self.checked_at:
                horse.last_checked_at = self.checked_at
                horse.save(update_fields=["last_checked_at"])


    def youtube_videos(self):
        """本文の YouTube の動画(ID だけ。horses/youtube.py)"""
        from .youtube import videos
        return videos(self.body)

    def oneword(self):
        """カードの一言: 「週報:栗東トレセン」。在厩場所が無ければ本文の先頭。"""
        tail = self.location or " ".join(self.body.split())[:24]
        return f"{self.kind}:{tail}" if tail else self.kind


def photo_path(instance, filename):
    import uuid
    return f"photos/{uuid.uuid4().hex}.jpg"


def thumb_path(instance, filename):
    """旧サムネイル(480pxのJPEG)の置き場。項目は消したが、古いマイグレーション(0001)が参照するので残す"""
    import uuid
    return f"photos/thumbs/{uuid.uuid4().hex}.jpg"


class Photo(models.Model):
    """馬の写真。クラブ提供のものと自分で撮ったものの両方を登録する。"""
    CLUB, SELF = "club", "self"
    horse = models.ForeignKey(Horse, verbose_name="馬", on_delete=models.CASCADE, related_name="photos")
    report = models.ForeignKey("Report", verbose_name="近況", null=True, blank=True, on_delete=models.SET_NULL,
                               related_name="photos")
    image = models.FileField(upload_to=photo_path)      # 元の画像(長辺3200pxのJPEG。位置情報などは除去済み)
    # 表示用WebP(小・大)を作った版。0は未作成。作り方を変えたら photos.VARIANTS_VERSION を上げると作り直される
    variants = models.PositiveSmallIntegerField("表示用の版", default=0)
    width = models.PositiveIntegerField("幅", null=True, blank=True)     # 元の画像の大きさ(表示の縦横比に使う)
    height = models.PositiveIntegerField("高さ", null=True, blank=True)
    taken_on = models.DateField("撮影日", null=True, blank=True)
    taken_at = models.CharField("撮影場所", max_length=100, blank=True)
    source = models.CharField("出典", max_length=5, choices=[(CLUB, "クラブ提供"), (SELF, "自分で撮影")], default=SELF)
    caption = models.CharField("キャプション", max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        # 撮影日の新しい順。撮影日が無ければ、添えた近況の日付で並べる。同じ日なら後から登録した方を先に
        ordering = [Coalesce("taken_on", "report__date").desc(nulls_last=True), "-id"]

    # 画面で使うURL。表示用は版の番号を付けるので、作り直すとURLが変わり、古いキャッシュは使われない
    def _variant_url(self, size):
        from django.urls import reverse
        return f"{reverse('photo_variant', args=[self.pk, size])}?v={self.variants}"

    @property
    def small_url(self):
        return self._variant_url("small")

    @property
    def large_url(self):
        return self._variant_url("large")

    @property
    def original_url(self):
        from django.urls import reverse
        return reverse("photo_file", args=[self.pk, "full"])


_photo_files = threading.local()


@contextmanager
def keep_photo_files():
    """この中では、写真の行を消してもファイルは消さない(バックアップからの復元用。DB が巻き戻った時にファイルだけ消えないように。
    復元はファイルを自分で片づける)"""
    _photo_files.keep = True
    try:
        yield
    finally:
        _photo_files.keep = False


@receiver(post_delete, sender=Photo)
def delete_photo_files(sender, instance, **kwargs):
    if getattr(_photo_files, "keep", False):
        return
    from .photos import delete_variants
    delete_variants(instance)          # 表示用の名前は元の画像の名前から決まるので、先に消す
    instance.image.delete(save=False)


class ClubMail(models.Model):
    """クラブから届いたメールの記録(差出人と件名の条件に合ったものだけ)。Message-ID で二重の通知を防ぐ"""
    message_id = models.CharField(max_length=500, unique=True)
    club = models.ForeignKey(Club, verbose_name="クラブ", null=True, on_delete=models.SET_NULL, related_name="mails")
    sender = models.CharField("差出人", max_length=300)
    subject = models.CharField("件名", max_length=500, blank=True)
    received_at = models.DateTimeField("受信日時")
    archive_name = models.CharField("保存したファイル", max_length=200, blank=True)   # MAIL_ARCHIVE_DIR からの相対パス
    # 請求書の発行のお知らせだった時: 請求書の対象月(YYYY-MM)。その月の請求書に原本が付くか、「対応済みにする」まで「確認が必要なもの」に出す
    invoice_month = models.CharField("請求書の月", max_length=7, blank=True)
    resolved_at = models.DateTimeField("対応済みにした日時", null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-received_at", "-id"]


class HorseWeight(models.Model):
    """馬体重の記録。近況・レースから入ったものは元と結び付けて、元を直す・消すと一緒に変わる"""
    REPORT, RACE, MANUAL = "report", "race", "manual"
    horse = models.ForeignKey(Horse, verbose_name="馬", on_delete=models.CASCADE, related_name="weights")
    date = models.DateField("日付")
    kg = models.PositiveSmallIntegerField("馬体重(kg)", validators=[MinValueValidator(MIN_KG), MaxValueValidator(MAX_KG)])
    source = models.CharField("出どころ", max_length=10, default=MANUAL,
                              choices=[(REPORT, "近況"), (RACE, "レース"), (MANUAL, "手入力")])
    report = models.OneToOneField(Report, null=True, blank=True, on_delete=models.CASCADE, related_name="weight")
    race = models.OneToOneField(Race, null=True, blank=True, on_delete=models.CASCADE, related_name="weight_record")
    # 「確認した」を押した時の値。値を直すと一致しなくなり、新しい値はまた判定する
    checked_kg = models.PositiveSmallIntegerField("確認済みの値", null=True, blank=True, editable=False)

    class Meta:
        ordering = ["date", "id"]

    @property
    def monthly_text(self):
        change = getattr(self, "monthly_change", None)
        return "" if change is None else f"1か月あたり {change:+d}kg".replace("-", "−")


class HorseStatusChange(models.Model):
    """ステータスの移り変わり。馬の今のステータスは Horse.status で、ここを直しても変わらない(記録だけ)"""
    horse = models.ForeignKey(Horse, verbose_name="馬", on_delete=models.CASCADE, related_name="status_changes")
    date = models.DateField("日付")
    from_status = models.CharField("変更前", max_length=20, blank=True, choices=[(s, s) for s in HORSE_STATUSES])
    to_status = models.CharField("変更後", max_length=20, choices=[(s, s) for s in HORSE_STATUSES])
    report = models.ForeignKey(Report, verbose_name="元の近況", null=True, blank=True, on_delete=models.SET_NULL, related_name="status_changes")
    reason = models.CharField("理由", max_length=100, blank=True, help_text="例: 募集取り下げ")

    class Meta:
        ordering = ["date", "id"]


TIMELINE_KINDS = ["放牧", "帰厩", "入厩", "移動", "出走予定", "出走確定", "出走結果", "次走想定", "その他"]


class TimelineEntry(models.Model):
    """「歩み」に手で足したできごと。自動の分(horses/timeline.py)は保存しない"""
    horse = models.ForeignKey(Horse, verbose_name="馬", on_delete=models.CASCADE, related_name="timeline_entries")
    date = models.DateField("日付")
    kind = models.CharField("種別", max_length=10, choices=[(k, k) for k in TIMELINE_KINDS], default=TIMELINE_KINDS[0])
    title = models.CharField("内容", max_length=100, blank=True, help_text="例: 放牧先、厩舎、想定しているレース")
    memo = models.TextField("メモ", blank=True)

    class Meta:
        ordering = ["date", "id"]


class ClubCheck(models.Model):
    """クラブの確認日ごとの確認記録([確認した]を押した)"""
    club = models.ForeignKey(Club, on_delete=models.CASCADE, related_name="checks")
    check_date = models.DateField()
    done_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["club", "check_date"], name="uniq_club_check")]


class NotificationLog(models.Model):
    """通知の送信記録。key と channel が同じものは二重に送らない。"""
    key = models.CharField(max_length=100, default="")  # 例: check:3:2026-10-27 / event:5:7 / debit:12
    channel = models.CharField(max_length=20, default="discord")  # discord / push
    attempts = models.PositiveSmallIntegerField(default=0)
    last_attempt_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    result = models.CharField(max_length=300, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["key", "channel"], name="uniq_notification")]


class PushSubscription(models.Model):
    endpoint = models.TextField(unique=True)
    p256dh = models.CharField(max_length=200)
    auth = models.CharField(max_length=100)
    user_agent = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


DEADLINE = "期限"
OUTLOOK_KINDS = ["検査", "復帰", "目標"]              # 見込み(近況に書かれた、検査・復帰・使いたいレースの時期)
RECRUIT = "募集"
NOTICE_KINDS = ["お知らせ", "休業", "メンテ", RECRUIT]  # クラブ全体のお知らせ(馬に結び付かない。期間を持てる)
EVENT_KINDS = [DEADLINE, *OUTLOOK_KINDS, *NOTICE_KINDS]
CLOSED_LABELS = {"休業": "休業中", "メンテ": "メンテ中"}   # 期間中に「今日確認するクラブ」へ添える
NOTICE_DAYS_BEFORE = 14                               # お知らせをホームに出すのは、始まりの何日前からか


class Event(models.Model):
    """期限・予定(番組発表、未勝利戦の期限、出走予定日など)、見込み(検査・復帰・目標)、クラブ全体のお知らせ(休業・メンテなど)。

    when_text(「2027年1月ごろ」)があるものは1日に決まっていない。date には期間の終わりの日が入り、並びと通知にだけ使う。"""
    kind = models.CharField("種類", max_length=5, choices=[(k, k) for k in EVENT_KINDS], default=DEADLINE)
    title = models.CharField("タイトル", max_length=100)
    when_text = models.CharField("時期", max_length=30, blank=True,
                                 help_text="日付が決まっていない時だけ。例: 1月ごろ、2027年2月下旬")
    date = models.DateField("日付", help_text="お知らせは始まりの日。時期を書いた時は空欄でよい(期間の終わりの日が入り、並びと通知に使います)")
    end_date = models.DateField("終わりの日", null=True, blank=True, help_text="お知らせ・休業・メンテ・募集だけ。空欄なら1日だけ")
    club = models.ForeignKey(Club, verbose_name="クラブ", null=True, blank=True, on_delete=models.SET_NULL, related_name="events",
                             help_text="馬に結び付かない、クラブ全体の予定・お知らせの時に選ぶ")
    horse = models.ForeignKey(Horse, verbose_name="関連する馬", null=True, blank=True,
                              on_delete=models.SET_NULL, related_name="events")
    report = models.ForeignKey(Report, verbose_name="元の近況", null=True, blank=True, editable=False,
                               on_delete=models.SET_NULL, related_name="events")
    mail = models.ForeignKey("ClubMail", verbose_name="元のメール", null=True, blank=True, editable=False,
                             on_delete=models.SET_NULL, related_name="events")
    memo = models.TextField("メモ", blank=True)
    pinned = models.BooleanField("ピン留め", default=False, help_text="お知らせだけ。外すまでホームに出します")
    done = models.BooleanField("完了", default=False)

    class Meta:
        ordering = ["date", "id"]

    def days_left(self, today=None):
        return (self.date - (today or timezone.localdate())).days

    @property
    def is_outlook(self):
        return self.kind in OUTLOOK_KINDS

    @property
    def is_notice(self):
        return self.kind in NOTICE_KINDS

    @property
    def last_day(self):
        return self.end_date or self.date

    def is_on(self, today):
        """期間中か(お知らせ)"""
        return self.date <= today <= self.last_day

    def is_over(self, today):
        """終わったお知らせか。期限・見込みは、過ぎても「完了」にするまで残す"""
        return self.is_notice and self.last_day < today

    @property
    def when_label(self):
        """いつか。時期に年が書かれていなければ(「春ごろ」)、いつまでかを添える"""
        if not self.when_text:
            days = [f"{d:%Y/%m/%d} ({'月火水木金土日'[d.weekday()]})" for d in (self.date, self.end_date) if d]
            return " 〜 ".join(days)
        return self.when_text if re.search(r"\d{4}年", self.when_text) else f"{self.when_text}({self.date:%Y/%m/%d}まで)"


class AppSetting(models.Model):
    key = models.CharField(max_length=50, unique=True)
    value = models.TextField(blank=True)


DEFAULT_SETTINGS = {
    "discord_webhook_url": "",
    "stale_days": "14",
    "notify_time": "18:30",
    "event_notify_days": "7,1,0",
}


def get_setting(key):
    row = AppSetting.objects.filter(key=key).first()
    return row.value if row else DEFAULT_SETTINGS.get(key, "")


def set_setting(key, value):
    AppSetting.objects.update_or_create(key=key, defaults={"value": value})


class RaceCandidate(models.Model):
    """近況から拾った出走予定の「候補」(horses/raceplans.py)。確定はせず、見てから「予定に登録」する。

    plan: 日付・競馬場・距離などが書かれた予定。race があれば、同じ日の予定と中身が違うもの(予定と違います)。
    change: 先の予定がある馬の近況に「回避」「除外」などがあったもの。race はその予定。"""
    PLAN, CHANGE = "plan", "change"
    NEW, DONE, IGNORED = "new", "done", "ignored"
    horse = models.ForeignKey(Horse, on_delete=models.CASCADE, related_name="race_candidates")
    report = models.ForeignKey(Report, on_delete=models.CASCADE, related_name="race_candidates")
    kind = models.CharField(max_length=10, choices=[(PLAN, "出走予定"), (CHANGE, "予定の変更")], default=PLAN)
    date = models.DateField(null=True, blank=True)
    venue = models.CharField(max_length=20, blank=True)
    race_name = models.CharField(max_length=100, blank=True)
    surface = models.CharField(max_length=5, blank=True)
    distance = models.PositiveSmallIntegerField(null=True, blank=True)
    jockey = models.CharField(max_length=50, blank=True)
    carried_weight = models.DecimalField(max_digits=4, decimal_places=1, null=True, blank=True)
    field_size = models.PositiveSmallIntegerField(null=True, blank=True)
    lottery = models.BooleanField(default=False)          # 抽選・除外の可能性が書かれている
    sentence = models.CharField(max_length=300, blank=True)
    race = models.ForeignKey(Race, null=True, blank=True, on_delete=models.SET_NULL, related_name="candidates")
    status = models.CharField(max_length=10, choices=[(NEW, "未確認"), (DONE, "登録した"), (IGNORED, "無視")], default=NEW)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["date", "id"]

    def summary(self):
        """「2026/10/12 (月) 京都 2歳新馬 ダ1800 〇〇騎手」"""
        weekday = "月火水木金土日"[self.date.weekday()] if self.date else ""
        parts = [f"{self.date:%Y/%m/%d} ({weekday})" if self.date else "", self.venue, self.race_name,
                 f"{'ダ' if self.surface == 'ダート' else self.surface}{self.distance or ''}" if (self.surface or self.distance) else "",
                 f"{self.jockey}騎手" if self.jockey else ""]
        return " ".join(p for p in parts if p)


class MoveCandidate(models.Model):
    """近況から拾った移動の「候補」(horses/moves.py)。反映した(done)ものだけが「歩み」に出て、自動で決めた日付と場所を直す。

    planned: 「〇日に帰厩する予定」。歩みには出さず、見込みに足す入口だけを出す(その日まで)"""
    KINDS = ["入厩", "帰厩", "放牧", "移動"]
    NEW, DONE, IGNORED = "new", "done", "ignored"
    horse = models.ForeignKey(Horse, verbose_name="馬", on_delete=models.CASCADE, related_name="move_candidates")
    report = models.ForeignKey(Report, verbose_name="元の近況", on_delete=models.CASCADE, related_name="move_candidates")
    kind = models.CharField("種別", max_length=10, choices=[(k, k) for k in KINDS], help_text="牧場から牧場へ移った時は「移動」")
    date = models.DateField("移動した日")
    place = models.CharField("行き先", max_length=100, blank=True)
    planned = models.BooleanField(default=False)
    sentence = models.CharField(max_length=300, blank=True)
    status = models.CharField(max_length=10, choices=[(NEW, "未確認"), (DONE, "反映した"), (IGNORED, "無視")], default=NEW)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["date", "id"]


TRAINING_COURSES = ["坂路", "ウッド", "芝", "ダート", "ポリトラック", "その他"]


class TrainingTime(models.Model):
    """調教時計。近況から入ったもの(horses/training.py)は元の近況と結び付き、近況を直す・消すと一緒に変わる。

    splits は書かれたとおりの時計の並び(「52.8-38.4-25.1-12.6」)。何ハロンからかは並びから決める(furlongs)。"""
    REPORT, MANUAL = "report", "manual"
    horse = models.ForeignKey(Horse, verbose_name="馬", on_delete=models.CASCADE, related_name="training_times")
    date = models.DateField("日付")
    course = models.CharField("コース", max_length=10, choices=[(c, c) for c in TRAINING_COURSES], default="その他")
    course_text = models.CharField("コース(書かれたとおり)", max_length=50, blank=True)
    splits = models.CharField("時計", max_length=60, help_text="例: 52.8-38.4-25.1-12.6(ハイフン区切り)")
    workout = models.BooleanField("追い切り", default=True, help_text="外すと乗り込み(追い切りでない時計)")
    # 区分(追い切り/乗り込み)を画面で手で切り替えたか。近況を読み直しても、手で決めた区分は上書きしない
    workout_manual = models.BooleanField(default=False, editable=False)
    rider = models.CharField("騎乗者", max_length=50, blank=True)
    strength = models.CharField("強さ", max_length=20, blank=True, help_text="例: 馬なり、強め、一杯")
    partner = models.CharField("併せ", max_length=200, blank=True, help_text="例: 併せ馬で先着")
    source = models.CharField("出どころ", max_length=10, default=MANUAL, choices=[(REPORT, "近況"), (MANUAL, "手入力")])
    report = models.ForeignKey(Report, null=True, blank=True, on_delete=models.CASCADE, related_name="training_times")
    # 「確認した」を押した時の時計。直すと一致しなくなり、また判定する
    checked_splits = models.CharField(max_length=60, blank=True, editable=False)

    class Meta:
        ordering = ["date", "id"]

    def values(self):
        out = []
        for part in self.splits.split("-"):
            try:
                out.append(float(part))
            except ValueError:
                return []
        return out

    def furlongs(self):
        """[(何ハロンからか, 秒)](ゴールまでの累計)。
        1ハロンごとのラップ(値がすべて10.5〜20秒)なら、後ろから足していく(全体時計は合計、何ハロンかは値の数)。
        累計の時計は、後ろから2つめがラスト1F のおよそ2倍なら1ハロンずつ並んだもの(…-2F-1F)、
        そうでなければ 3F のあとにラスト1F が続くもの(…-3F-1F。ウッドでよくある書き方)"""
        from .training import is_laps
        v = self.values()
        if len(v) < 2 or v[-1] <= 0:
            return []
        if is_laps(self.splits):
            return [(len(v) - i, round(sum(v[i:]), 1)) for i in range(len(v))]
        if v[-2] / v[-1] < 2.6:
            return [(len(v) - i, x) for i, x in enumerate(v)]
        return [(len(v) + 1 - i, x) for i, x in enumerate(v[:-1])] + [(1, v[-1])]

    @property
    def total(self):
        f = self.furlongs()
        return f[0] if f else None

    @property
    def last_1f(self):
        v = self.values()
        return v[-1] if v else None

    @property
    def last_3f(self):
        return next((x for n, x in self.furlongs() if n == 3), None)

    @property
    def total_text(self):
        t = self.total
        return f"{t[0]}F {t[1]:.1f}" if t else ""


class ImportBatch(models.Model):
    """CSV からのまとめて登録の1回分(horses/importing/)。登録するまでは元の行を持ち、登録したあとは、取り消すために作ったものの一覧を持つ"""
    DRAFT, DONE, UNDONE = "draft", "done", "undone"
    kind = models.CharField("種類", max_length=20)
    state = models.CharField("状態", max_length=10, default=DRAFT, choices=[(DRAFT, "確認中"), (DONE, "登録した"), (UNDONE, "取り消した")])
    source = models.CharField("元のファイル", max_length=200, blank=True)
    default_club = models.ForeignKey(Club, verbose_name="クラブ", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    headers = models.JSONField(default=list)
    rows = models.JSONField(default=list, blank=True)            # [{"n": 行番号, "cells": […]}]。1日で消す
    mapping = models.JSONField(default=list, blank=True)         # 列ごとの項目
    choices = models.JSONField(default=dict, blank=True)         # 分からない値の選び直し {項目: {元の文字: 値}}
    created = models.JSONField(default=list, blank=True)         # [[モデル, ID, 中身の印], …]
    exists_count = models.PositiveIntegerField(default=0)
    fix_count = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    done_at = models.DateTimeField(null=True, blank=True)
    undone_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]


class ImportColumns(models.Model):
    """CSV の見出しの並びごとに、どの列を何に使うかを覚えたもの"""
    kind = models.CharField(max_length=20)
    signature = models.CharField(max_length=64)
    mapping = models.JSONField(default=list)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["kind", "signature"], name="unique_import_columns")]

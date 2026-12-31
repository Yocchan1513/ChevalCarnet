"""お試しデータ: 架空のクラブと馬を入れて、使うとどうなるかを見てもらう。見終わったら1回で消す。

入れられるのは、クラブも馬も1つも無い時だけ。作ったものの ID を AppSetting に残し、消すのは
「お試しのクラブ・馬」と「それに付いた記録」だけ(名前では決めない)。中身は demo_data.py。"""
import json
import logging
from dataclasses import dataclass, field

from django.db import transaction
from django.db.models import Q

from core.backup import backup_db
from finance.models import (Attachment, DebitNotice, ExtractionCandidate, FeeTemplate, Installment, Invoice, InvoiceLabel, InvoiceLine, Prize,
                            Refund)

from .models import (AppSetting, Club, ClubCheck, Event, Horse, HorseStatusChange, HorseWeight, MoveCandidate, Photo, Race, RaceCandidate, Report,
                     TimelineEntry, TrainingTime, get_setting, keep_photo_files, set_setting)

logger = logging.getLogger(__name__)
KEY = "demo_state"              # {"表の名前": [ID, …]}。空ならお試し中ではない

# お試しのクラブ・馬に付いた記録: (表, 画面での名前, クラブ・馬からの引き方)
_BY_HORSE = [(Report, "近況"), (Race, "出走予定・結果"), (Photo, "写真"), (HorseWeight, "馬体重"), (TrainingTime, "調教時計"), (HorseStatusChange, "ステータスの履歴"),
             (TimelineEntry, "歩み"), (RaceCandidate, "出走予定の候補"), (MoveCandidate, "移動の候補"), (Installment, "出資金の予定"), (Prize, "賞金・分配金")]
_BY_CLUB = [(ClubCheck, "確認の記録"), (Invoice, "請求書"), (Refund, "返金"), (InvoiceLabel, "見出しの読み方"), (DebitNotice, "口座振替の知らせ")]


class DemoError(Exception):
    pass


def _state():
    value = get_setting(KEY)
    return json.loads(value) if value else {}


def is_on():
    return bool(get_setting(KEY))


def club_ids():
    return _state().get(Club._meta.label_lower, [])


def available():
    """入れられるか(クラブも馬も1つも無い)"""
    return not is_on() and not Club.objects.exists() and not Horse.objects.exists()


def _attached(clubs, horses):
    """クラブ・馬と、それに付いた記録。[(画面での名前, 問い合わせ)]"""
    invoices = Invoice.objects.filter(club__in=clubs)
    return [("クラブ", Club.objects.filter(pk__in=clubs)), ("馬", Horse.objects.filter(pk__in=horses)),
            *((label, model.objects.filter(horse__in=horses)) for model, label in _BY_HORSE),
            *((label, model.objects.filter(club__in=clubs)) for model, label in _BY_CLUB),
            ("定額費用", FeeTemplate.objects.filter(Q(horse__in=horses) | Q(club__in=clubs))),
            ("請求書の明細", InvoiceLine.objects.filter(invoice__in=invoices)),
            ("請求書の原本", Attachment.objects.filter(invoice__in=invoices)),
            ("読み取り候補", ExtractionCandidate.objects.filter(attachment__invoice__in=invoices)),
            # 自分の馬の予定は、お試しのクラブを選んであっても残す
            ("予定・お知らせ", Event.objects.filter(Q(horse__in=horses) | Q(horse__isnull=True, club__in=clubs)))]


def _remember(clubs, horses):
    set_setting(KEY, json.dumps({qs.model._meta.label_lower: list(qs.values_list("pk", flat=True)) for _, qs in _attached(clubs, horses)}))


def _lock():
    """先に書き込みの錠を取る(2つ同時に押されても、あとの方は前の方が終わってから中身を見る)"""
    AppSetting.objects.filter(key=f"{KEY}_lock").delete()


def start(today=None):
    from . import demo_data
    with transaction.atomic():
        _lock()
        if not available():
            raise DemoError("お試しデータは、クラブも馬も1つも無い時だけ入れられます。")
        clubs, horses = demo_data.create(today)
        ids = [c.pk for c in clubs], [h.pk for h in horses]
        _remember(*ids)
    try:
        demo_data.add_photos(horses, today)         # ファイルを書くので、データベースの錠を放してから
    except Exception:
        logger.exception("demo photos failed")      # 写真が無くても、お試しはできる
    _remember(*ids)


@dataclass
class Plan:
    clubs: list
    horses: list
    made: int = 0                                   # お試しで作った記録(クラブと馬を除く)
    added: list = field(default_factory=list)       # 自分で足した記録 [(画面での名前, 件数)]
    kept_clubs: int = 0
    kept_horses: int = 0
    problems: list = field(default_factory=list)    # あると消せない


def plan():
    """終えると何が消えて、何が残るか(何も変えない)"""
    state = _state()
    clubs, horses = state.get(Club._meta.label_lower, []), state.get(Horse._meta.label_lower, [])
    out = Plan(clubs=list(Club.objects.filter(pk__in=clubs)), horses=list(Horse.objects.filter(pk__in=horses).select_related("club")),
               kept_clubs=Club.objects.exclude(pk__in=clubs).count(), kept_horses=Horse.objects.exclude(pk__in=horses).count())
    for label, qs in _attached(clubs, horses)[2:]:
        now, made = set(qs.values_list("pk", flat=True)), set(state.get(qs.model._meta.label_lower, []))
        out.made += len(now & made)
        if now - made:
            out.added.append((label, len(now - made)))
    # 自分のものと混ざっている所。消すと自分の記録がこわれるので、先に直してもらう
    for h in Horse.objects.filter(club__in=clubs).exclude(pk__in=horses).select_related("club"):
        out.problems.append(f"「{h.name}」が、お試しのクラブ「{h.club.name}」に入っています。馬の編集で、自分のクラブに変えてください。")
    for line in InvoiceLine.objects.filter(horse__in=horses).exclude(invoice__club__in=clubs).select_related("horse", "invoice__club"):
        out.problems.append(f"「{line.invoice.club.name}」の {line.invoice.billing_month} の請求書に、お試しの馬「{line.horse.name}」の明細があります。明細の馬を変えるか、行を消してください。")
    for line in InvoiceLine.objects.filter(invoice__club__in=clubs, horse__isnull=False).exclude(horse__in=horses).select_related("horse", "invoice__club"):
        out.problems.append(f"お試しのクラブ「{line.invoice.club.name}」の {line.invoice.billing_month} の請求書に、「{line.horse.name}」の明細があります。自分のクラブの請求書に入れ直して、行を消してください。")
    for label, model in (("返金", Refund), ("定額費用", FeeTemplate)):
        for r in model.objects.filter(club__in=clubs, horse__isnull=False).exclude(horse__in=horses).select_related("horse", "club"):
            out.problems.append(f"お試しのクラブ「{r.club.name}」の{label}に、「{r.horse.name}」の分があります。自分のクラブで入れ直して、消してください。")
    out.problems = list(dict.fromkeys(out.problems))
    return out


def end():
    """お試しのクラブ・馬と、それに付いた記録だけを消す。全部か無しか"""
    from . import photos
    if is_on():
        backup_db(before_demo=True)
    with transaction.atomic(), keep_photo_files():
        _lock()
        if not is_on():
            raise DemoError("お試しは、もう終わっています。")
        found = plan()
        if found.problems:
            raise DemoError("自分の記録と混ざっている所があるので、何も消していません。")
        clubs, horses = [c.pk for c in found.clubs], [h.pk for h in found.horses]
        groups = {qs.model: qs for _, qs in _attached(clubs, horses)}
        pictures = list(groups[Photo])
        files = [a.file for a in groups[Attachment]] + [r.file for r in groups[Refund] if r.file]
        for model in (Event, Refund, Invoice, FeeTemplate, Horse, Club):        # 残りは、馬・クラブ・請求書と一緒に消える
            groups[model].delete()
        AppSetting.objects.filter(key=KEY).delete()
    # ファイルは、データベースから消えたことが決まってから
    for remove in [*(lambda p=p: (photos.delete_variants(p), p.image.storage.delete(p.image.name)) for p in pictures),
                   *(lambda f=f: f.storage.delete(f.name) for f in files)]:
        try:
            remove()
        except OSError:
            logger.exception("demo: deleting a file failed")

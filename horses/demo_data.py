"""お試しデータの中身(demo.py)。クラブ・馬・人の名前、文、時計、金額はすべて架空。

日付は、入れた日から数えて作る。メールの差出人・Paperless・振替先の名前は空のまま(本物の書類やメールが、お試しのクラブに入らないように)。"""
import io
from datetime import date, time, timedelta
from decimal import Decimal
from pathlib import Path

from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from PIL import Image, ImageDraw

from finance.drafts import generate_draft
from finance.models import FeeTemplate, Installment, Invoice, InvoiceLine, Prize
from finance.months import add_months, month_of

from .forms import scan_report_extras
from .models import Club, Event, Horse, HorseStatusChange, HorseWeight, Race, Report, TimelineEntry
from .periods import parse_period
from .photos import add_photo

ICON = Path(__file__).resolve().parent.parent / "core" / "static" / "core" / "icons" / "icon-512.png"


def _next_saturday(today):
    return today + timedelta(days=(5 - today.weekday()) % 7 or 7)


def create(today=None):
    """クラブ・馬と記録を作る。戻り値: ([クラブ], [馬])"""
    today = today or timezone.localdate()
    ago = lambda days: today - timedelta(days=days)
    clubs = [Club.objects.create(name="見本ホースクラブ", short_name="見本", color="#4C8DD6", check_weekdays=str(today.weekday()), check_time=time(18, 30)),
             Club.objects.create(name="お試し愛馬会", short_name="お試し", color="#E07A2F", check_weekdays=str((today.weekday() + 3) % 7), check_time=time(18, 30))]
    horse = lambda club, name, sex, age, **extra: Horse.objects.create(
        club=clubs[club], name=name, sex=sex, birth_year=today.year - age, birth_date=date(today.year - age, 3, 10 + age), shares=1, total_shares=400, **extra)
    runner = horse(0, "ミナトノヒカリ", "牝", 4, status="出走済み", stable_area="栗東", stable="見本厩舎", location="栗東トレセン", race_class="2勝クラス",
                   coat="鹿毛", sire="サンプルパパ", dam="ミナトノユメ", dam_sire="ミホンオジイ")
    resting = horse(0, "ソラノカナタ", "牡", 3, status="放牧中", stable_area="美浦", stable="お試し厩舎", location="見本牧場", race_class="1勝クラス",
                    coat="栗毛", sire="サンプルパパ", dam="ソラノミホン", dam_sire="ミホンオジイ")
    young = horse(1, "ハナノミホンの子", "牝", 1, status="育成中", location="見本牧場", race_class="", coat="芦毛", sire="オタメシダディ", dam="ハナノミホン")
    retired = horse(1, "ハルカゼレイナ", "牝", 6, status="引退", is_active=False, stable_area="地方", stable_track="大井", stable="見本厩舎",
                    location="", race_class="", coat="黒鹿毛", sire="オタメシダディ", dam="ハルカゼノウタ")
    horses = [runner, resting, young, retired]
    _races(runner, resting, retired, today, ago)
    _reports(runner, resting, young, retired, today, ago)
    for h, steps in ((runner, ((420, "育成中", "入厩"), (350, "入厩", "デビュー予定"), (330, "デビュー予定", "出走済み"))),
                     (resting, ((300, "育成中", "入厩"), (170, "入厩", "出走済み"), (1, "出走済み", "放牧中"))), (retired, ((240, "出走済み", "引退"),))):
        for days, before, after in steps:
            HorseStatusChange.objects.create(horse=h, date=ago(days), from_status=before, to_status=after)
    TimelineEntry.objects.create(horse=runner, date=ago(380), kind="その他", title="ゲート試験に合格")
    Event.objects.create(club=clubs[1], title="追加募集の締切(見本)", date=today + timedelta(days=10))
    later = parse_period(f"{(today + timedelta(days=75)).month}月ごろ", today)
    Event.objects.create(horse=resting, kind="復帰", title="見本牧場で休ませてから戻す予定", when_text=later[0], date=later[1])
    _money(clubs, horses, today, ago)
    return clubs, horses


def _races(runner, resting, retired, today, ago):
    race = lambda horse, days, name, venue, finish, distance, surface, seconds, kg, **extra: Race.objects.create(
        horse=horse, kind=Race.RESULT, date=ago(days), race_name=name, venue=venue, finish=finish, distance=distance, surface=surface, going="良", weather="晴",
        time_seconds=Decimal(seconds), weight_kg=kg, field_size=16, jockey="見本 太郎", carried_weight=Decimal("55.0"), **extra)
    race(runner, 330, "未勝利", "阪神", 3, 1600, "芝", "95.8", 452, popularity=6, last_3f=Decimal("34.9"), passing="8-8")
    race(runner, 290, "未勝利", "京都", 1, 1600, "芝", "94.6", 454, popularity=2, last_3f=Decimal("34.1"), passing="5-4", margin="クビ")
    race(runner, 160, "1勝クラス", "中京", 1, 1600, "芝", "93.9", 460, popularity=3, last_3f=Decimal("33.8"), passing="6-5", margin="1/2")
    race(runner, 45, "見本特別", "京都", 2, 1800, "芝", "107.2", 464, popularity=4, last_3f=Decimal("34.0"), passing="7-7-6", margin="ハナ")
    race(resting, 170, "未勝利", "福島", 1, 1700, "ダート", "106.4", 498, popularity=1, last_3f=Decimal("37.2"), passing="2-2-1-1", margin="2")
    race(resting, 3, "1勝クラス", "中山", 5, 1800, "ダート", "114.0", 502, popularity=5, last_3f=Decimal("38.1"), passing="4-4-5-5")
    race(retired, 260, "見本賞", "大井", 4, 1400, "ダート", "88.5", 471, circuit=Race.NAR, popularity=7)
    Race.objects.create(horse=runner, kind=Race.PLAN, date=_next_saturday(today), race_name="2勝クラス", venue="京都", distance=1600, surface="芝", jockey="見本 太郎",
                        planned_on=ago(12))


def _reports(runner, resting, young, retired, today, ago):
    def report(horse, days, kind, place, body, kg=None):
        r = Report.objects.create(horse=horse, date=ago(days), kind=kind, location=place, body=body, checked=True)
        if kg:
            HorseWeight.objects.create(horse=horse, date=r.date, kg=kg, source=HorseWeight.REPORT, report=r)
        scan_report_extras(r)
    trecen, farm = "栗東トレセン", "見本牧場"
    report(runner, 400, "月報", farm, "坂路で軽めの調整を続けています。現在の馬体重は448kgです。", 448)
    report(runner, 360, "週報", trecen, f"{ago(360).day}日に坂路にて調教助手が騎乗して追い切りが行われて、55.2-40.3-26.4-13.1を馬なりで計時しました。")
    report(runner, 240, "月報", farm, "見本牧場でゆっくり過ごしています。食欲も十分です。現在の馬体重は462kgです。", 462)
    report(runner, 175, "週報", trecen, f"{ago(175).day}日にウッドチップコースにて見本騎手が騎乗して2頭併せの内で追い切りが行われて、83.4-67.2-52.3-37.7-11.9を強めで計時し、"
                                        "併せた相手に先着しました。")
    report(runner, 110, "月報", farm, "暑さが落ち着き、動きが良くなってきました。現在の馬体重は468kgです。", 468)
    report(runner, 55, "週報", trecen, f"{ago(55).day}日に坂路にて調教助手が騎乗して追い切りが行われて、53.6-39.0-25.4-12.7を馬なりで計時しました。")
    report(runner, 45, "レース結果", trecen, "見本特別(京都・芝1800m)は2着でした。最後までよく伸びていました。")
    report(runner, 9, "週報", trecen, f"{ago(9).day}日に坂路にて見本騎手が騎乗して追い切りが行われて、52.9-38.5-25.0-12.4を強めで計時しました。現在の馬体重は470kgです。", 470)
    # 「確認が必要なもの」の見本: 本文に書かれた、まだ登録していない先の予定
    after = _next_saturday(today) + timedelta(days=28)
    report(runner, 1, "週報", trecen, f"体調は変わりなく、順調です。そのあとは、{after.month}月{after.day}日東京、2勝クラス・芝1600mに見本騎手で出走を予定しています。")
    report(resting, 330, "月報", farm, "基礎の体力づくりを進めています。現在の馬体重は482kgです。", 482)
    report(resting, 200, "週報", "美浦トレセン", f"{ago(200).day}日に坂路にて調教助手が騎乗して追い切りが行われて、54.8-40.0-26.1-12.9を馬なりで計時しました。")
    report(resting, 90, "月報", farm, "夏の疲れを取っています。現在の馬体重は506kgです。", 506)
    report(resting, 20, "週報", "美浦トレセン", f"{ago(20).day}日にウッドチップコースにて調教助手が騎乗して追い切りが行われて、84.1-67.9-52.8-38.1-12.2を馬なりで計時しました。")
    report(resting, 3, "レース結果", "美浦トレセン", "1勝クラス(中山・ダート1800m)は5着でした。")
    report(resting, 1, "週報", farm, "レースのあとも変わりありません。しばらく休ませます。")
    for days, kg, body in ((210, 372, "広い放牧地で、ほかの1歳馬と元気に過ごしています。"), (150, 391, "ひと回り大きくなりました。"), (95, 408, "人を乗せる練習を始めました。"),
                           (40, 421, "ハロン20秒ほどのゆっくりしたペースで走っています。"), (6, 429, "少しずつ走る距離を伸ばしています。")):
        report(young, days, "月報", farm, f"{body}現在の馬体重は{kg}kgです。", kg)
    report(retired, 240, "その他", "", "このたび引退しました。これまでのご声援をありがとうございました。")


def _money(clubs, horses, today, ago):
    runner, resting, young, retired = horses
    this = month_of(today)
    last, first = add_months(this, -1), add_months(this, -13)
    for club, h, category, amount, since in ((0, None, "月会費", 3000, first), (0, runner, "維持費", 3200, first), (0, resting, "維持費", 3100, first),
                                             (1, None, "月会費", 1100, first), (1, young, "維持費", 1500, add_months(this, -6))):
        FeeTemplate.objects.create(club=clubs[club], horse=h, category=category, amount=amount, valid_from=since)
    for n in range(-5, 5):
        Installment.objects.create(horse=young, due_month=add_months(this, n), amount=4000)
    for club in clubs:
        for n in range(-13, 0):
            month = add_months(this, n)
            invoice, _ = generate_draft(club, month)
            if month == first and club == clubs[0]:             # 出資した時の分
                for h, amount in ((runner, 48000), (resting, 40000)):
                    InvoiceLine.objects.create(invoice=invoice, horse=h, category="出資金", amount=amount)
            if month < last:                                     # 先月の分だけは下書きのまま
                invoice.billed_total = invoice.net_total = sum(line.amount for line in invoice.lines.all())
                invoice.status, invoice.paid = Invoice.CONFIRMED, bool(invoice.debit_date and invoice.debit_date < today)
                invoice.save()
    for h, days, name, amount, kind in ((runner, 300, "未勝利", 3400, "分配金"), (runner, 260, "未勝利", 13800, "分配金"), (runner, 130, "1勝クラス", 19200, "分配金"),
                                        (runner, 15, "見本特別", 14600, "分配金"), (resting, 140, "未勝利", 13500, "分配金"), (retired, 200, "", 9000, "出資返戻")):
        Prize.objects.create(horse=h, date=ago(days), race_name=name, amount=amount, kind=kind)


def _picture(sky, grass):
    """写真の代わりの絵(空と丘に、アプリの馬の絵)"""
    img = Image.new("RGB", (1200, 900), sky)
    d = ImageDraw.Draw(img)
    d.ellipse([-300, 520, 900, 1300], fill=tuple(int(c * .85) for c in grass))
    d.ellipse([300, 580, 1700, 1500], fill=grass)
    icon = Image.open(ICON).convert("RGBA").resize((360, 360))
    img.paste(icon, (420, 270), icon)
    out = io.BytesIO()
    img.save(out, "JPEG", quality=85)
    return SimpleUploadedFile("demo.jpg", out.getvalue(), content_type="image/jpeg")


def add_photos(horses, today=None):
    today = today or timezone.localdate()
    runner, resting, young, _ = horses
    for horse, days, place, sky, grass in ((runner, 9, "栗東トレセン", (150, 190, 222), (104, 142, 84)), (runner, 110, "見本牧場", (236, 196, 150), (120, 130, 78)),
                                           (resting, 90, "見本牧場", (164, 204, 214), (92, 146, 96)), (young, 6, "見本牧場", (190, 206, 230), (128, 156, 92))):
        taken = today - timedelta(days=days)
        report = horse.reports.filter(date=taken).first()
        add_photo(horse, _picture(sky, grass), report=report, taken_on=taken, taken_at=place, source="club", caption="見本の絵")

"""画面の確認・スクショ用の架空のサンプルデータを入れる。クラブ・馬・近況・写真・出走・予定はすべて架空。

    docker run --rm -e DJANGO_SECRET_KEY=t -e DJANGO_DEBUG=1 -e DATA_DIR=/tmp/sample \
      -e ADMIN_USERNAME=admin -e ADMIN_PASSWORD=admin -p 8000:8000 horse-web-console:dev \
      sh -c "python manage.py migrate -v0 && python manage.py init_admin && python manage.py sample_data \
             && gunicorn config.wsgi:application --bind 0.0.0.0:8000"

    (http://localhost:8000 に admin / admin でログイン。コンテナを止めればデータは消える)

実データと混ざらないよう、馬が1頭でも登録されているDBでは動かない。
"""
import io
from datetime import date, time, timedelta
from decimal import Decimal

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from PIL import Image, ImageDraw

from finance.models import Attachment, ExtractionCandidate, FeeTemplate, Installment, Invoice, InvoiceLine, PaperlessDocument, Prize, Refund
from finance.months import add_months, month_of
from horses.models import Club, ClubCheck, ClubMail, Event, Horse, HorseStatusChange, HorseWeight, Race, Report, TimelineEntry, TrainingTime, set_setting
from horses.periods import parse_period
from horses.photos import add_photo

CLUBS = [
    dict(name="見本ホースクラブ", short_name="見本", color="#4C8DD6", check_weekdays="1,4", paperless_correspondent="見本ホースクラブ",
         mail_senders="info@example.com", invoice_mail_subject="【見本】{年}年{月}月 ご請求のご案内", invoice_mail_month_offset=1),
    dict(name="サンプル愛馬会", short_name="サンプル", color="#E07A2F", check_weekdays="3", paperless_correspondent="サンプル愛馬会"),
]
# (クラブ, 馬名, 性, 生年の差, 在厩地, クラス, 追加の項目)
HORSES = [
    (0, "ミナトノヒカリ", "牡", 2, "見本トレーニングセンター", "新馬",
     dict(recruit_name="ミナトノユメの24", club_horse_no="90001", coat="鹿毛", sire="サンプルパパ", dam="ミナトノユメ",
          dam_sire="ミホンオジイ", cross="4S×4D 見本の祖", stable_area="栗東", stable="見本厩舎", stable_planned=True,
          breeder="見本ファーム", rearing_farm="サンプル育成牧場", english_name="Minato Light", name_meaning="港の光")),
    (0, "ソラノカナタ", "牡", 2, "サンプル育成牧場", "未勝利", dict(club_horse_no="90019", coat="栗毛", stable_area="美浦", stable="サンプル厩舎", status="入厩")),
    (1, "ハルカゼレイナ", "牝", 3, "見本トレーニングセンター", "1勝クラス", dict(coat="黒鹿毛", stable_area="地方", stable_track="大井", stable="見本厩舎", status="出走済み")),
    (1, "アオバトン", "牡", 3, "サンプル育成牧場・名前の長い在厩地(省略表示の確認用)", "未勝利", dict(coat="芦毛", status="放牧中")),
    (1, "Sample-03", "牝", 1, "見本ファーム", "募集中", dict(aliases="Sample-03")),
    (1, "Sample-11", "牝", 1, "サンプル育成牧場", "募集中", dict(recruit_name="ユキミザクラの25", aliases="Sample-11")),
]
REPORTS = [
    (0, 2, "週報", "見本トレーニングセンター",
     "2日に見本トレーニングセンターへ入厩しました。\n移動後も飼い葉はしっかり食べており、馬体の張りも良好です。\n\n"
     "今週から坂路で軽めのキャンターを始めています。ゲート試験の合格を目標に進めていきます。", True),
    (0, 26, "月報", "サンプル育成牧場", "坂路で15-15を乗っています。現在の馬体重は450kgです。", True),
    (1, 5, "月報", "サンプル育成牧場", "ゲート練習を始めました。素直な気性で、覚えも早いとのことです。", False),
    (2, 1, "調教時計", "見本トレーニングセンター", "坂路 4F 53.2 - 1F 12.6(馬なり)", True),
    (3, 9, "週報", "サンプル育成牧場", "脚元に疲れが出たため、今週は軽めの調整です。", False),
    (4, 12, "写真", "見本ファーム", "募集時の写真が届きました。", True),
]


def photo_bytes(bg, fg):
    """写真の代わりの画像(縞の背景に、丸い頭と首の形)"""
    img = Image.new("RGB", (1200, 900), bg)
    d = ImageDraw.Draw(img)
    for y in range(0, 900, 36):
        d.rectangle([0, y, 1200, y + 14], fill=tuple(max(0, c - 18) for c in bg))
    d.ellipse([430, 330, 770, 670], fill=fg)
    d.rectangle([560, 130, 640, 360], fill=fg)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85)
    return SimpleUploadedFile("sample.jpg", buf.getvalue(), content_type="image/jpeg")


class Command(BaseCommand):
    help = "画面の確認用に、架空のサンプルデータを入れる(空のDBだけ)"

    def handle(self, *args, **options):
        if Horse.objects.exists():
            raise CommandError("馬が登録されているDBには入れません(実データと混ざらないように)。空のDBで実行してください。")
        today = timezone.localdate()
        now = timezone.now()
        clubs = [Club.objects.create(check_time=time(18, 30), **c) for c in CLUBS]
        horses = []
        for club, name, sex, age, location, race_class, extra in HORSES:
            horses.append(Horse.objects.create(club=clubs[club], name=name, sex=sex, birth_year=today.year - age,
                                               location=location, race_class=race_class, shares=1, last_checked_at=now,
                                               **extra))
        Horse.objects.create(club=clubs[0], name="ミホンノキセキ", sex="セン", birth_year=today.year - 7, is_active=False,
                             status="引退", location="引退", race_class="引退")
        for i, days, kind, location, body, checked in REPORTS:
            r = Report.objects.create(horse=horses[i], date=today - timedelta(days=days), kind=kind, location=location,
                                      body=body, checked=checked, checked_at=now if checked else None)
            if i == 0 and days == 2:
                add_photo(horses[0], photo_bytes((122, 140, 82), (44, 34, 30)), report=r, taken_on=r.date - timedelta(days=1),
                          taken_at="見本トレーニングセンター", source="club", caption="入厩翌日")
        for bg in ((88, 110, 160), (176, 120, 96)):
            add_photo(horses[0], photo_bytes(bg, (44, 34, 30)), taken_on=today - timedelta(days=30),
                      taken_at="サンプル育成牧場", source="self", caption="見学ツアー")
        Race.objects.create(horse=horses[2], kind=Race.RESULT, date=today - timedelta(days=40), race_name="見本特別",
                            venue="東京", finish=1, distance=1600, surface="芝", going="良", weather="晴", carried_weight=Decimal("55.0"),
                            jockey="見本 太郎", gate_number=3, horse_number=5, field_size=16, popularity=2, win_odds=Decimal("4.8"),
                            time_seconds=Decimal("94.5"), margin="クビ", last_3f=Decimal("34.2"), passing="5-5-3", weight_kg=462)
        Race.objects.create(horse=horses[2], kind=Race.RESULT, date=today - timedelta(days=80), race_name="サンプル賞",
                            venue="大井", circuit=Race.NAR, finish=4, distance=1400, surface="ダート", going="稍重", weather="曇",
                            carried_weight=Decimal("54.0"), jockey="架空 次郎", gate_number=6, horse_number=11, field_size=12, popularity=5,
                            win_odds=Decimal("12.3"), time_seconds=Decimal("88.1"), margin="1 1/2", last_3f=Decimal("38.0"),
                            passing="7-6-5-4", weight_kg=456)
        # 馬体重の記録(近況から2件、手入力1件)。レースの2件は上の当日の馬体重から入る
        older = Report.objects.create(horse=horses[2], date=today - timedelta(days=60), kind="月報", location="サンプル育成牧場",
                                      body="放牧先で順調です。現在の馬体重は458kgです。", checked=True, checked_at=now)
        HorseWeight.objects.create(horse=horses[2], date=older.date, kg=458, source=HorseWeight.REPORT, report=older)
        latest = horses[2].reports.order_by("-date").first()
        HorseWeight.objects.create(horse=horses[2], date=latest.date, kg=464, source=HorseWeight.REPORT, report=latest)
        HorseWeight.objects.create(horse=horses[2], date=today - timedelta(days=100), kg=450, source=HorseWeight.MANUAL)
        # 怪しい値の例: 急な変化(ミナトノヒカリ)、文に「目標」「〜台」(同)、ありえない範囲(アオバトン)
        first = horses[0].reports.get(kind="月報")
        HorseWeight.objects.create(horse=horses[0], date=first.date, kg=450, source=HorseWeight.REPORT, report=first)
        for horse, days, kg, body in ((horses[0], 12, 426, "現在の馬体重は426kgです。"), (horses[0], 6, 430, "馬体重は430kg台で、目標は460kgです。"),
                                      (horses[3], 20, 290, "現在の馬体重は290kgです。")):
            report = Report.objects.create(horse=horse, date=today - timedelta(days=days), kind="週報", location=horse.location,
                                           body=body, checked=True, checked_at=now)
            HorseWeight.objects.create(horse=horse, date=report.date, kg=kg, source=HorseWeight.REPORT, report=report)
        # 比べる相手: 同じ世代の馬と、引退した馬(月齢で重ねる)。ハルカゼレイナだけ生年月日あり
        horses[2].birth_date = today.replace(year=today.year - 3, month=3, day=15)
        horses[2].save(update_fields=["birth_date"])
        for days, kg in ((150, 418), (110, 428), (70, 436), (30, 444)):
            HorseWeight.objects.create(horse=horses[1], date=today - timedelta(days=days), kg=kg, source=HorseWeight.MANUAL)
        retired = Horse.objects.get(name="ミホンノキセキ")
        for months, kg in ((16, 405), (20, 432), (24, 455), (28, 470), (34, 482)):
            HorseWeight.objects.create(horse=retired, date=date(retired.birth_year, 4, 1) + timedelta(days=int(months * 30.4)), kg=kg, source=HorseWeight.MANUAL)
        # ステータスの移り変わりの例
        steps = [(300, "育成中", "入厩"), (140, "入厩", "デビュー予定"), (80, "デビュー予定", "出走済み"), (60, "出走済み", "放牧中"), (20, "放牧中", "乗り出し再開"), (5, "乗り出し再開", "出走済み")]
        for days, before, after in steps:
            HorseStatusChange.objects.create(horse=horses[2], date=today - timedelta(days=days), from_status=before, to_status=after, report=older if days == 60 else None)
        Race.objects.create(horse=horses[1], kind=Race.PLAN, date=today + timedelta(days=17), race_name="2歳未勝利", venue="京都")
        self._races_training(horses, today, now)
        Event.objects.create(date=today + timedelta(days=5), title="見本ホースクラブ 追加募集の締切")
        # 見込み(1日に決まっていない時期)。1つは時期を過ぎていて「確認が必要なもの」に出る
        later, before = parse_period(f"{(today + timedelta(days=50)).month}月下旬", today), today - timedelta(days=3)
        Event.objects.create(kind="復帰", when_text=later[0], date=later[1], title="休養は3か月の予定", horse=horses[1])
        Event.objects.create(kind="検査", when_text=f"{before.year}年{before.month}月初め", date=before, title="エコーの再検査", horse=horses[0])
        # クラブ全体のお知らせ: 休業(これから)・メンテ(期間中)・規約変更(終わったがピン留め)・終わったもの
        Event.objects.create(kind="休業", club=clubs[0], title="年末年始の休業", date=today + timedelta(days=6), end_date=today + timedelta(days=11),
                             memo="最終営業日の翌日から休みです。問い合わせの返事は、休み明けになります。")
        Event.objects.create(kind="メンテ", club=clubs[1], title="会員ページのメンテナンス", date=today - timedelta(days=1), end_date=today + timedelta(days=1))
        Event.objects.create(kind="お知らせ", club=clubs[0], title="会員規約の変更", date=today - timedelta(days=30), pinned=True, memo="見本の文です。")
        Event.objects.create(kind="募集", club=clubs[1], title="見本の募集", date=today - timedelta(days=60), end_date=today - timedelta(days=40))
        # 歩みの例: トレセンへの入厩 → 放牧 → 帰厩、確定した予定、手で足したもの、次走想定
        for days, place in ((290, "栗東トレセン"), (47, "栗東トレセン")):
            Report.objects.create(horse=horses[2], date=today - timedelta(days=days), kind="週報", location=place, body="見本の近況です。", checked=True, checked_at=now)
        Race.objects.filter(horse=horses[2], kind=Race.PLAN, date=today + timedelta(days=3)).update(planned_on=today - timedelta(days=9), confirmed_on=today - timedelta(days=1))
        TimelineEntry.objects.create(horse=horses[2], date=today - timedelta(days=200), kind="その他", title="ゲート試験に合格")
        period = parse_period(f"{(today + timedelta(days=60)).month}月中旬", today)
        Event.objects.create(kind="目標", when_text=period[0], date=period[1], title="中山の芝1800mを予定", horse=horses[2])
        self._money(clubs, horses, today, now)
        ClubCheck.objects.create(club=clubs[1], check_date=today)
        ClubMail.objects.create(message_id="<sample-1@example.com>", club=clubs[0], sender="info@example.com", subject="【見本】ご請求のお知らせ",
                                received_at=now - timedelta(days=2))
        # 請求書の発行のお知らせ(架空の件名)。2か月前の分は原本が無いので「確認が必要なもの」に出る。先月の分は原本があるので出ない
        for months_ago, days in ((2, 40), (1, 10)):
            billing = add_months(month_of(today), -months_ago)
            notice = add_months(billing, 1)
            ClubMail.objects.create(message_id=f"<sample-invoice-{billing}@example.com>", club=clubs[0], sender="info@example.com",
                                    subject=f"【見本】{notice[:4]}年{int(notice[5:])}月 ご請求のご案内", received_at=now - timedelta(days=days),
                                    invoice_month=billing)
        self.stdout.write(self.style.SUCCESS(f"サンプルデータを入れました(クラブ{len(clubs)}・馬{len(horses) + 1}頭)"))

    def _races_training(self, horses, today, now):
        """出走予定・結果(Home)、近況から拾う調教時計と出走予定の候補の例。文・時計・騎手はすべて架空"""
        from horses.forms import scan_report_extras
        Race.objects.create(horse=horses[2], kind=Race.PLAN, date=today + timedelta(days=3), race_name="見本ステークス", venue="東京",
                            distance=1600, surface="芝", jockey="見本 太郎")
        Race.objects.create(horse=horses[3], kind=Race.RESULT, date=today - timedelta(days=1), race_name="2歳未勝利", venue="新潟", finish=3,
                            distance=1800, surface="ダート", field_size=15, popularity=4, time_seconds=Decimal("114.2"))
        Race.objects.create(horse=horses[3], kind=Race.PLAN, date=today - timedelta(days=8), race_name="2歳未勝利", venue="福島")  # 結果がまだ
        Race.objects.create(horse=horses[2], kind=Race.PLAN, date=today - timedelta(days=30), race_name="サンプルカップ", venue="中山",
                            plan_status="回避")
        d = lambda days: today - timedelta(days=days)
        plan_day = today + timedelta(days=5)
        texts = [
            # 文の形: 追い切りと乗り込み
            (1, 9, "週報", f"{d(12).day}日に坂路にて調教助手が騎乗して併せ馬で追い切りが行われて、53.8-39.2-25.6-12.9を馬なりで計時し、"
                          f"併せた相手に先着しました。{d(9).day}日現在、坂路にて調教助手が騎乗して、64.2-47.8-31.5-15.6の時計で乗られています。"),
            # 文の形の追い切りと、抽選の書かれた出走予定
            (1, 2, "調教時計", f"{d(2).day}日にウッドチップコースにて見本騎手が騎乗して3頭併せの最内で追い切りが行われて、"
                             f"83.2-67.0-52.1-37.6-11.8を強めで計時し、併せた2頭に同入しています。"
                             f"{plan_day.month}月{plan_day.day}日中山、2歳未勝利・芝1600mに見本騎手で出走を予定していますが、"
                             f"抽選となる見込みで、除外の可能性があります。"),
            # コースの書かれていない時計(⚠ で確認に回る)
            (1, 16, "週報", f"{d(16).day}日に追い切りが行われて、55.0-40.1-26.0-11.9を馬なりで計時しました。"),
            # まとまりの形
            (0, 11, "週報", "今朝はウッドで併せ馬の追い切りでした。\n\n栗東CW\n見本　82.0-66.1-51.2-36.8-22.9-11.6　強め\n"
                           "内ミホンボーイ一杯と併せ0秒2先着\n\n「しっかり動けていました」(見本師)"),
            (0, 4, "週報", "今朝は坂路で単走の追い切りでした。\n\n栗東坂路\n助手　52.9-38.6-25.2-12.5　馬也\n外サンプルスター強めと併入\n\n"
                          "「状態は良好です」(見本師)"),
            # 牧場の1ハロンごとのラップ(乗り込み)
            (3, 6, "週報", f"{d(6).day}日に見本育成場の坂路で、16.4-15.7-15.1のラップで乗られています。"),
            # 終わったレースの予定(同じ日に結果があるので、候補にしない)
            (3, 5, "週報", f"{d(1).month}月{d(1).day}日新潟、2歳未勝利・ダート1800mに出走を予定しています。"),
            # 移動の候補(済んだ移動)と、帰厩の予定
            (1, 1, "週報", f"{d(3).month}月{d(3).day}日に見本ヒルズへ放牧に出ました。"),
            (3, 0, "週報", f"{plan_day.month}月{plan_day.day}日の検疫で美浦・見本厩舎へ帰厩する予定です。"),
            # 予定が変わったかもしれない近況
            (2, 0, "週報", "脚元に疲れが見られるため、今週のレースは回避します。"),
        ]
        for i, days, kind, body in texts:
            report = Report.objects.create(horse=horses[i], date=d(days), kind=kind, location=horses[i].location, body=body,
                                           checked=True, checked_at=now)
            scan_report_extras(report)
        TrainingTime.objects.create(horse=horses[0], date=d(18), course="坂路", splits="54.6-39.8-26.0-13.1", rider="助手", strength="馬なり")

    def _money(self, clubs, horses, today, now):
        """収支の画面の確認用: 確定した請求書、読み取り候補つきの下書き、賞金、定額費用、出資金の予定表。金額はすべて架空"""
        last, before = add_months(month_of(today), -1), add_months(month_of(today), -2)
        # 返金の通知を確かめて、先月分の下書きに足す前の状態(「確認が必要なもの」に出る)
        Refund.objects.create(club=clubs[0], horse=horses[1], name=horses[1].name, amount=24000, paid_on=today - timedelta(days=3), billing_month=last,
                              reason="募集取り下げ", confirmed_at=now, checks=[{"name": "内訳と合計が合う", "ok": True, "detail": ""}])
        FeeTemplate.objects.create(club=clubs[0], horse=None, category="月会費", amount=3000, valid_from=before)
        FeeTemplate.objects.create(club=clubs[0], horse=horses[0], category="維持費", amount=12000, valid_from=before)
        done = Invoice.objects.create(club=clubs[0], billing_month=before, status=Invoice.CONFIRMED, billed_total=15000, net_total=15000,
                                      issue_date=today - timedelta(days=45), debit_date=today - timedelta(days=15))
        InvoiceLine.objects.create(invoice=done, horse=None, category="月会費", amount=3000)
        InvoiceLine.objects.create(invoice=done, horse=horses[0], category="維持費", amount=12000, expected_amount=12000)
        draft = Invoice.objects.create(club=clubs[0], billing_month=last, billed_total=22500, payout_total=1000, net_total=21500,
                                       issue_date=today - timedelta(days=14), debit_date=today + timedelta(days=16))
        InvoiceLine.objects.create(invoice=draft, horse=None, category="月会費", amount=3000)
        InvoiceLine.objects.create(invoice=draft, horse=horses[0], category="維持費", amount=13500, expected_amount=12000)
        InvoiceLine.objects.create(invoice=draft, horse=horses[1], category="出資金", amount=6000, expected_amount=6000)
        Prize.objects.create(horse=horses[0], date=today - timedelta(days=20), race_name="見本特別", amount=1000, withholding=200, kind="分配金", invoice=draft)
        # 年間の収支の確認用: 出資終了・引退の馬の出資返戻(賞金・分配金とは別の列)
        Prize.objects.create(horse=Horse.objects.get(name="ミホンノキセキ"), date=today - timedelta(days=40), amount=2500, kind="出資返戻")
        Installment.objects.create(horse=horses[1], due_month=last, amount=6000)
        Installment.objects.create(horse=horses[1], due_month=month_of(today), amount=6000)
        # 支払いの見通しの確認用: 途中で終わる出資金と、維持費だけのクラブ
        for n in range(1, 5):
            Installment.objects.create(horse=horses[1], due_month=add_months(month_of(today), n), amount=6000)
        FeeTemplate.objects.create(club=clubs[1], horse=horses[3], category="維持費", amount=8000, valid_from=last)
        attachment = Attachment.objects.create(invoice=draft, original_name="見本の請求書.pdf", mime="application/pdf",
                                               file=SimpleUploadedFile("sample.pdf", b"%PDF-1.4 sample"))
        ExtractionCandidate.objects.create(attachment=attachment, method="ocr_local", ok=False, fields_json={
            "parser": "generic",           # 無いと「候補をこの値に直す」が動かない(検算をやり直す読み取り方式の名前)
            "billing_month": last, "issue_date": (today - timedelta(days=14)).isoformat(), "debit_date": (today + timedelta(days=16)).isoformat(),
            "billed_total": 22500, "payout_total": 1000, "carryover": 0, "net_total": 21500,
            # 2頭目は募集名のままで、登録した馬に結び付かない例(「この馬として扱う」の確認用)
            "horses": [{"club_horse_no": None, "name": horses[0].name, "total": 13500, "payout": 0, "lines": [{"category": "維持費", "amount": 13000}]},
                       {"club_horse_no": None, "name": "Hero-99", "total": 6000, "payout": 0, "lines": [{"category": "出資金", "amount": 6000}]}],
            "club_lines": [{"category": "月会費", "amount": 3000}],
            "fix": {"path": ["horses", 0, "lines", 0, "amount"], "label": f"{horses[0].name}の維持費", "from": 13000, "to": 13500},
            "checks": [{"name": "請求の対象月を読めた", "ok": True, "detail": ""},
                       {"name": f"{horses[0].name}: 各金額の合計が小計と一致", "ok": False, "detail": "合計 ¥13,000 / 小計 ¥13,500", "diff": -500}]})
        # Paperless から: 手で入れてあった確定済みの請求書と重なった書類(請求書の詳細にリンク)と、対象月を読めなかった書類(確認が必要なもの)
        PaperlessDocument.objects.create(doc_id=9001, title=f"見本ホースクラブ {before} 請求書", correspondent="見本ホースクラブ", club=clubs[0],
                                         billing_month=before, result=PaperlessDocument.EXISTS, reason="確定済みの請求書がある", invoice=done, checked_at=now)
        PaperlessDocument.objects.create(doc_id=9002, title="サンプル愛馬会 ご請求書(スキャン)", correspondent="サンプル愛馬会", club=clubs[1],
                                         result=PaperlessDocument.FAILED, reason="請求の対象月を読めなかった(必要な項目を読めなかった)", checked_at=now)
        # Paperless の取り込みの画面: 最後に動いた定期の取り込みの例
        import json
        from finance import paperless
        set_setting(paperless.LAST_RUN, json.dumps({
            "at": (now - timedelta(hours=2)).isoformat(), "finished_at": (now - timedelta(hours=2) + timedelta(minutes=1)).isoformat(),
            "trigger": "auto", "counts": {"imported": 0, "attached": 0, "skipped": 1, "failed": 1, "no_club": 0}, "error": ""}))

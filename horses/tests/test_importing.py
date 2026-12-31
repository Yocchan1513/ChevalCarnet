"""CSV からのまとめて登録。馬名・クラブ名はすべて架空"""
from datetime import timedelta
from io import BytesIO
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from horses.importing import base
from horses.importing.table import TableError, decode, read_table, to_date, to_int
from horses.models import Club, Horse, HorseWeight, ImportBatch, ImportColumns, Race, Report

CSV = "クラブ,馬名,性別,生年,父,厩舎,持口\n見本ホースクラブ,ミホンノヒカリ,牡,2025,サンプルサイアー,見本厩舎,2口\n見本ホースクラブ,ミホンノカゼ,牝,2024年,,,1\n"


class TableTests(SimpleTestCase):
    def test_encodings_and_paste(self):
        for data in (CSV.encode(), CSV.encode("utf-8-sig"), CSV.encode("cp932"), CSV.replace(",", "\t").encode("utf-16")):
            header, rows = read_table(decode(data))
            self.assertEqual((header[1], rows[0]["cells"][1], rows[1]["n"]), ("馬名", "ミホンノヒカリ", 3))

    def test_blank_lines_quotes_and_formula_mark(self):
        _, rows = read_table('馬名,メモ,\n\n"ミホン, A","1行目\n2行目"\nミホンB,\'=1+1\n')
        self.assertEqual([(r["n"], r["cells"]) for r in rows], [(3, ["ミホン, A", "1行目\n2行目"]), (4, ["ミホンB", "=1+1"])])

    def test_refused(self):
        for text in ("", "馬名\n", "馬名\nA,B\n", "馬名\n" + "A\n" * 5001):
            with self.assertRaises(TableError):
                read_table(text)
        for data in (b"PK\x03\x04xxxx", b"\x81\xff\xff"):
            with self.assertRaises(TableError):
                decode(data)

    def test_values(self):
        for text in ("2026/9/1", "2026-09-01", "2026年9月1日", "２０２６/９/１", "2026/9/1 0:00"):
            self.assertEqual(str(to_date(text)), "2026-09-01")
        for text in ("9/1", "9月1日", "2026/13/1", "2026/2/30", "26/9/1", "2026/9/1 12:30"):
            with self.assertRaises(ValueError):
                to_date(text)
        self.assertEqual((to_int("１,234"), to_int("2口", "口")), (1234, 2))
        for text in ("1.5", "-1", "1/400", "12,34", "口"):
            with self.assertRaises(ValueError):
                to_int(text, "口")


class Base(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("u", password="pw-12345-xyz"))
        self.club = Club.objects.create(name="見本ホースクラブ", short_name="見本")
        patch = mock.patch("core.backup.backup_db")          # sqlite の backup は TestCase の中では終わらない(BackupTests で確かめる)
        self.backup = patch.start()
        self.addCleanup(patch.stop)

    def send(self, text=CSV, **data):
        return self.client.post(reverse("import_start"), {"kind": "horses", "text": text, **data}, follow=True)

    def run_it(self, res, **data):
        batch = ImportBatch.objects.first()
        return self.client.post(reverse("import_run", args=[batch.pk]), {"digest": res.context["digest"], **data}, follow=True)

    def undo(self):
        return self.client.post(reverse("import_undo", args=[ImportBatch.objects.first().pk]), follow=True)


class HorseTests(Base):
    def test_from_paste_to_undo(self):
        res = self.send()
        self.assertContains(res, "2件を登録する")
        self.assertEqual(Horse.objects.count(), 0)                       # 確かめるだけでは登録しない
        self.assertContains(self.run_it(res), "馬を2件登録しました")
        self.assertTrue(self.backup.called)
        h = Horse.objects.get(name="ミホンノヒカリ")
        self.assertEqual((h.club, h.sex, h.birth_year, h.sire, h.stable, h.shares, h.status, h.is_active),
                         (self.club, "牡", 2025, "サンプルサイアー", "見本厩舎", 2, "育成中", True))
        self.assertEqual(ImportBatch.objects.get().rows, [])             # 元の行は残さない
        res = self.send()
        self.assertEqual((res.context["new_count"], res.context["exists_count"]), (0, 2))       # 2回入れても増えない
        self.client.post(reverse("import_cancel", args=[ImportBatch.objects.first().pk]))
        self.assertContains(self.undo(), "馬を2件消しました")
        self.assertEqual(Horse.objects.count(), 0)

    def test_file_in_shift_jis(self):
        res = self.client.post(reverse("import_start"), {"kind": "horses", "file": SimpleUploadedFile("馬.csv", CSV.encode("cp932"))}, follow=True)
        self.assertEqual(res.context["new_count"], 2)

    def test_file_or_paste(self):
        self.assertContains(self.client.post(reverse("import_start"), {"kind": "horses"}), "どちらか1つ")
        res = self.client.post(reverse("import_start"), {"kind": "horses", "file": SimpleUploadedFile("a.xlsx", b"PK\x03\x04xx")})
        self.assertContains(res, "貼り付けてください")

    def test_columns_are_asked_once(self):
        text = "お馬さん,なぞの列\nミホンノヒカリ,x\n"
        res = self.send(text)
        self.assertContains(res, "分からない列", count=2)
        url = reverse("import_columns", args=[ImportBatch.objects.get().pk])
        self.assertContains(self.client.post(url, {"col-0": "-", "col-1": "-"}), "「馬名」の列を選んでください")
        self.assertContains(self.client.post(url, {"col-0": "name", "col-1": "name"}), "2つ以上")
        self.assertContains(self.client.post(url, {"col-0": "name", "col-1": "-"}), "クラブを1つ選んでください")
        res = self.client.post(url, {"col-0": "name", "col-1": "-", "club": self.club.pk}, follow=True)
        self.assertEqual(res.context["new_count"], 1)
        self.assertEqual(ImportColumns.objects.count(), 1)
        self.assertEqual(self.send(text, club=self.club.pk).context["new_count"], 1)     # 次は聞かない

    def test_unknown_values_are_chosen_once_for_all_rows(self):
        text = "クラブ,馬名,ステータス\nなぞのクラブ,ミホンA,現役\nなぞのクラブ,ミホンB,現役\n"
        res = self.send(text)
        self.assertEqual((res.context["new_count"], res.context["fix_count"], [u["count"] for u in res.context["unknown"]]), (0, 2, [2, 2]))
        res = self.client.post(res.request["PATH_INFO"], {"value-0": self.club.pk, "value-1": "出走済み"}, follow=True)
        self.assertEqual(res.context["new_count"], 2)
        res = self.client.post(res.request["PATH_INFO"], {"value-0": "-", "value-1": "-"}, follow=True)      # 必須のクラブは空にできない
        self.assertEqual(res.context["fix_count"], 2)

    def test_rows_that_need_fixing(self):
        text = ("クラブ,馬名,生年月日,持口,近況ページのURL\n見本,ミホンA,3/14,1,\n見本,,2025/3/14,1,\n見本,ミホンB,2025/3/14,1/400,\n"
                "見本,ミホンC,2025/3/14,1,\n見本,ミホン Ｃ,2025/3/14,1,\n見本,ミホンD,2025/3/14,1,javascript:x\n")
        res = self.send(text)
        self.assertEqual([r.n for r in res.context["fix"]], [2, 3, 4, 6, 7])
        self.assertContains(res, "5行目と同じ馬です")
        rest = self.client.get(reverse("import_rest", args=[ImportBatch.objects.get().pk])).content.decode("utf-8-sig")
        self.assertIn("直す理由", rest.splitlines()[0])
        self.run_it(res)
        self.assertEqual(list(Horse.objects.values_list("name", flat=True)), ["ミホンC"])
        self.assertEqual(self.client.get(reverse("import_rest", args=[ImportBatch.objects.get().pk])).status_code, 200)
        again = self.send(rest)                                           # 「直す理由」の列は聞かれない。登録済みになった馬の行は「もうある」
        self.assertEqual((again.context["fix_count"], again.context["exists_count"]), (4, 1))

    def test_existing_horse_is_never_changed_and_similar_name_is_new(self):
        Horse.objects.create(club=self.club, name="Mihon-01", aliases="ミホンノヒカリ", sire="もとの父")
        Horse.objects.create(club=self.club, name="ミホンノカセ")
        other = Club.objects.create(name="サンプル愛馬会")
        Horse.objects.create(club=other, name="ミホンノカゼ")
        res = self.send()
        self.assertEqual((res.context["new_count"], res.context["exists_count"]), (1, 1))
        self.run_it(res)
        self.assertEqual(Horse.objects.get(name="Mihon-01").sire, "もとの父")

    def test_changed_after_review_or_pressed_twice(self):
        res = self.send()
        Horse.objects.create(club=self.club, name="ミホンノカゼ")
        self.assertContains(self.run_it(res), "アプリの中身が変わりました")
        self.assertEqual((Horse.objects.count(), ImportBatch.objects.get().state), (1, "draft"))
        res = self.client.get(reverse("import_review", args=[ImportBatch.objects.get().pk]))
        self.run_it(res)
        self.assertEqual(self.run_it(res).status_code, 404)
        self.assertEqual(Horse.objects.count(), 2)

    def test_failure_leaves_nothing(self):
        res, real = self.send(), Horse.save

        def broken(horse, *args, **kwargs):
            if horse.name == "ミホンノカゼ":
                raise RuntimeError
            return real(horse, *args, **kwargs)
        with mock.patch.object(Horse, "save", broken), self.assertRaises(RuntimeError):
            self.run_it(res)
        self.assertEqual((Horse.objects.count(), ImportBatch.objects.get().state), (0, "draft"))

    def test_undo_stops_when_something_was_added(self):
        self.run_it(self.send())
        h = Horse.objects.get(name="ミホンノヒカリ")
        Horse.objects.filter(pk=h.pk).update(last_checked_at=timezone.now())      # 「確認した」だけなら取り消せる(下で確かめる)
        report = Report.objects.create(horse=h, date=timezone.localdate(), body="元気です")
        self.assertContains(self.undo(), "ほかの記録が付いている")
        self.assertEqual((Horse.objects.count(), ImportBatch.objects.get().state), (2, "done"))
        report.delete()
        Horse.objects.filter(pk=h.pk).update(memo="直した")
        self.assertContains(self.undo(), "あとから直した")
        Horse.objects.filter(pk=h.pk).update(memo="")
        Horse.objects.get(name="ミホンノカゼ").delete()                            # 自分で消したものは、そのまま
        self.assertContains(self.undo(), "馬を1件消しました")

    def test_exported_csv_and_sample_are_read_back(self):
        Horse.objects.create(club=self.club, name="ミホンノヒカリ", recruit_name="見本の25", sex="セン", birth_date=timezone.localdate(), stable_area="地方",
                             stable_track="見本競馬場", stable="見本厩舎", status="出資終了", is_active=False, shares=3, total_shares=400, memo="=式に見える\n2行目")
        from horses.importing.horse import HorseKind
        fields = [f.key for f in HorseKind.fields] + ["is_active"]
        before = Horse.objects.values(*fields).get()
        data = self.client.get(reverse("horse_export", args=["horses"])).content
        Horse.objects.all().delete()
        self.run_it(self.client.post(reverse("import_start"), {"kind": "horses", "file": SimpleUploadedFile("h.csv", data)}, follow=True))
        self.assertEqual(Horse.objects.values(*fields).get(), before)
        sample = self.client.get(reverse("import_sample", args=["horses"])).content
        res = self.client.post(reverse("import_start"), {"kind": "horses", "file": SimpleUploadedFile("s.csv", sample)}, follow=True)
        self.assertEqual(res.context["fix_count"], 0)

    def test_leftovers_are_purged(self):
        self.send()
        base.purge(timezone.now() + timedelta(hours=23))
        self.assertEqual(ImportBatch.objects.count(), 1)
        base.purge(timezone.now() + timedelta(hours=25))
        self.assertEqual(ImportBatch.objects.count(), 0)

    def test_login_is_required(self):
        self.client.logout()
        for name, args in (("import_start", []), ("import_review", [1]), ("import_rest", [1]), ("import_sample", ["horses"])):
            self.assertEqual(self.client.get(reverse(name, args=args)).status_code, 302)


class WeightTests(Base):
    def setUp(self):
        super().setUp()
        self.other = Club.objects.create(name="サンプル愛馬会")
        self.a = Horse.objects.create(club=self.club, name="Mihon-01", aliases="ミホンノヒカリ")
        self.b = Horse.objects.create(club=self.club, name="ミホンノカゼ")
        self.c = Horse.objects.create(club=self.other, name="ミホンノカゼ")

    def send(self, rows, header="馬名,計測日,体重", **data):
        return super().send(f"{header}\n{rows}\n", kind="weights", **data)

    def test_register_and_undo(self):
        rows = "ミホンノヒカリ,2026/9/1,474kg\nMihon-01,2026年10月1日,４８０\nMihon-01,2026/10/1,480"
        res = self.send(rows)
        self.assertEqual((res.context["new_count"], res.context["exists_count"]), (2, 1))
        self.assertContains(self.run_it(res), "馬体重を2件登録しました")
        self.assertEqual(list(self.a.weights.values_list("kg", "source")), [(474, "manual"), (480, "manual")])
        self.assertEqual(self.send(rows).context["exists_count"], 3)
        self.client.post(reverse("import_cancel", args=[ImportBatch.objects.first().pk]))
        w = self.a.weights.first()
        HorseWeight.objects.filter(pk=w.pk).update(kg=475)
        self.assertContains(self.undo(), "Mihon-01 2026/09/01 475kg(あとから直した)")
        HorseWeight.objects.filter(pk=w.pk).update(kg=474)
        self.assertContains(self.undo(), "馬体重を2件消しました")

    def test_same_name_in_two_clubs(self):
        res = self.send("ミホンノカゼ,2026/9/1,474")
        self.assertEqual((res.context["new_count"], [n for _, n in res.context["unknown"][0]["options"]][-1]), (0, "ミホンノカゼ(見本)"))
        res = self.send("ミホンノカゼ,2026/9/1,474", club=self.other.pk)
        self.run_it(res)
        self.assertEqual((self.b.weights.count(), self.c.weights.count()), (0, 1))
        res = self.send("見本,ミホンノカゼ,2026/9/1,474", "クラブ,馬,日付,馬体重(kg)")
        self.run_it(res)
        self.assertEqual(self.b.weights.count(), 1)

    def test_unknown_horse_is_chosen_per_club(self):
        res = self.send("見本,なぞ,2026/9/1,474\nサンプル愛馬会,なぞ,2026/9/1,480", "クラブ,馬,日付,馬体重")
        self.assertEqual([(u["scope"], len(u["options"])) for u in res.context["unknown"]], [("見本ホースクラブ", 2), ("サンプル愛馬会", 1)])
        res = self.client.post(res.request["PATH_INFO"], {"value-0": self.a.pk, "value-1": self.c.pk}, follow=True)
        self.run_it(res)
        self.assertEqual((self.a.weights.get().kg, self.c.weights.get().kg), (474, 480))

    def test_rows_that_need_fixing(self):
        HorseWeight.objects.create(horse=self.a, date="2026-09-01", kg=470)
        Race.objects.create(horse=self.a, kind=Race.RESULT, date="2026-09-20", race_name="見本特別", venue="見本")
        res = self.send("Mihon-01,2026/9/1,474,\nMihon-01,2026/9/20,474,\nMihon-01,2026/9/21,474,レース\nMihon-01,2099/1/1,474,\n"
                        "Mihon-01,2026/9/5,47,\nMihon-01,2026/9/6,474,\nMihon-01,2026/9/6,480,\nMihon-1,2026/9/7,474,", "馬,日付,馬体重,出どころ")
        self.assertEqual(([r.n for r in res.context["fix"]], res.context["new_count"]), ([2, 3, 4, 5, 6, 8, 9], 1))
        for text in ("470kg で登録済み", "レース結果に入れてください", "先の日付", "200〜800kg", "7行目と同じ日", "Mihon-1」が分かりません"):
            self.assertContains(res, text)

    def test_exported_csv_and_sample(self):
        for day, kg in (("2026-09-01", 470), ("2026-10-01", 476)):
            HorseWeight.objects.create(horse=self.b, date=day, kg=kg)
        before = list(HorseWeight.objects.values("horse", "date", "kg", "source"))
        data = self.client.get(reverse("horse_export", args=["weights"])).content
        HorseWeight.objects.all().delete()
        self.run_it(self.client.post(reverse("import_start"), {"kind": "weights", "file": SimpleUploadedFile("w.csv", data)}, follow=True))
        self.assertEqual(list(HorseWeight.objects.values("horse", "date", "kg", "source")), before)
        self.assertContains(self.client.get(reverse("import_sample", args=["weights"])), "馬体重")


class BackupTests(TransactionTestCase):
    def test_copy_before_import_and_restore_keeps_undo(self):
        from django.conf import settings
        from core.backup_io import export_zip, import_zip
        self.client.force_login(get_user_model().objects.create_user("u", password="pw-12345-xyz"))
        Club.objects.create(name="見本ホースクラブ")
        res = self.client.post(reverse("import_start"), {"kind": "horses", "text": CSV}, follow=True)
        self.client.post(reverse("import_run", args=[ImportBatch.objects.get().pk]), {"digest": res.context["digest"]})
        self.assertTrue(list(settings.BACKUP_DIR.glob("db-before-import-*.sqlite3")))
        import_zip(BytesIO(export_zip()))
        from horses.importing.horse import HorseKind
        self.assertEqual(base.undo(ImportBatch.objects.get(), HorseKind()), 2)

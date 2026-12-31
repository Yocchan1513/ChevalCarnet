"""Paperless-ngx(書類の管理)から請求書の原本を取り込み、請求書の下書きにする。読むだけ(Paperless には書き込まない)。

流れ(書類1件ごと):
  発信元 → クラブ(クラブの「Paperless の発信元」)。当たるクラブが無ければ飛ばす(記録しない。設定すれば次の回に取り込む)
  → 原本(original)をダウンロード → 今の読み取り(pipeline.extract)で対象月を読む
  → 同じクラブ・対象月の請求書が
      無い: 下書きを作り(generate_draft)、原本と読み取り候補を付ける。検算がすべて合えば候補を下書きに反映する
      下書きで原本が無い: 原本と読み取り候補を付けるだけ(数字は変えない)
      確定済み・原本の付いた下書き: 何もしない(「既にある」)
  対象月を読めなければ「読めなかった」。どの結果も PaperlessDocument に残し、記録のある書類は二度と試さない(やり直しは retry)。
確定はしない。届かない・ダウンロードできない時は記録を残さず、次の回にまた試す(状態は AppSetting、毎朝の知らせに出す)。
トークンはログ・画面・記録に出さない。
"""
import hashlib
import json
import logging
import ssl
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from django.conf import settings
from django.core.files.base import ContentFile
from django.db import connections, transaction
from django.utils import timezone

from horses.models import AppSetting, Club, get_setting, set_setting

from .drafts import generate_draft
from .extract import pipeline
from .extract.apply import apply_candidate
from .models import Attachment, ExtractionCandidate, Invoice, PaperlessDocument, attachment_type

logger = logging.getLogger(__name__)

OK_AT, ERROR_AT, ERROR_TEXT, LAST_COUNT = "paperless_ok_at", "paperless_error_at", "paperless_error", "paperless_last_count"
LAST_RUN = "paperless_last_run"   # 最後に動いた取り込みの時刻・きっかけ(定期/手動)・件数・エラー(JSON。画面に出す)
RUN_MINUTE = 10          # 定期処理で動かす分(3:00 のバックアップ、1日 6:00 の下書きの作成と重ならないように)
PAGE_SIZE = 100
# 原本の中身の先頭(拡張子と中身が合っているかを確かめる)
MAGIC = {"application/pdf": (b"%PDF",), "image/png": (b"\x89PNG",), "image/jpeg": (b"\xff\xd8",)}

# 結果の書き方(--dry-run は「これからすること」、本番は「したこと」)
NO_CLUB, ERROR = "no_club", "error"
LABELS = {
    PaperlessDocument.IMPORTED: ("作る", "下書きを作った"),
    PaperlessDocument.ATTACHED: ("原本を付ける", "下書きに原本を付けた"),
    PaperlessDocument.EXISTS: ("飛ばす(既にある)", "飛ばした(既にある)"),
    PaperlessDocument.FAILED: ("読めない", "読めなかった"),
    NO_CLUB: ("飛ばす(対象外)", "飛ばした(対象外)"),
    ERROR: ("エラー", "エラー(次の回にまた試す)"),
}


class PaperlessError(Exception):
    """Paperless に届かない・答えがおかしい(接続の失敗。書類の記録は残さない)"""


class ManualRunning(Exception):
    """画面の「今すぐ取り込む」が予約済み・実行中(コマンドや「やり直す」を同時に動かさない)"""


def configured():
    return bool(settings.PAPERLESS_URL and settings.PAPERLESS_TOKEN)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """リダイレクトには付いて行かない(urllib は行き先が別のサーバーでも Authorization を付けたまま送るので)"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise PaperlessError(f"HTTP {code} でリダイレクトされたので止めました(PAPERLESS_URL が正しいか、http と https を確かめてください)")


class Client:
    """Paperless-ngx の REST API(読むだけ)。トークンは Authorization ヘッダーにだけ載せる。
    リダイレクトには付いて行かない。1回に読む量は PAPERLESS_MAX_BYTES まで"""

    def __init__(self, base_url, token, timeout=60, max_bytes=None):
        self.base, self._token, self.timeout = base_url.rstrip("/"), token, timeout
        self.max_bytes = max_bytes or settings.PAPERLESS_MAX_BYTES
        self._opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=ssl.create_default_context()), _NoRedirect())

    def __repr__(self):
        return f"Client({self.base!r})"   # トークンを出さない

    def _get(self, path, params=None):
        url = f"{self.base}{path}" + ("?" + urllib.parse.urlencode(params) if params else "")
        req = urllib.request.Request(url, headers={"Authorization": f"Token {self._token}", "Accept": "application/json"})
        try:
            with self._opener.open(req, timeout=self.timeout) as res:
                body = res.read(self.max_bytes + 1)
        except urllib.error.HTTPError as e:
            raise PaperlessError(f"HTTP {e.code}({path})") from None
        except (urllib.error.URLError, OSError) as e:
            raise PaperlessError(f"接続できません: {getattr(e, 'reason', e)}") from None
        if len(body) > self.max_bytes:
            raise PaperlessError(f"答えが大きすぎます({self.max_bytes // (1024 * 1024)}MB まで。{path})")
        return body

    def _json(self, path, params=None):
        try:
            return json.loads(self._get(path, params))
        except ValueError:
            raise PaperlessError(f"答えを読めません({path})") from None

    def _pages(self, path, params):
        page = 1
        while True:
            data = self._json(path, {**params, "page": page, "page_size": PAGE_SIZE})
            yield from data.get("results", [])
            if not data.get("next"):
                return
            page += 1

    def document_type_id(self, name):
        for t in self._pages("/api/document_types/", {"name__iexact": name}):
            if t.get("name", "").strip() == name:
                return t["id"]
        return None

    def correspondents(self):
        return {c["id"]: c.get("name", "") for c in self._pages("/api/correspondents/", {})}

    def documents(self, type_id):
        return self._pages("/api/documents/", {"document_type__id": type_id, "ordering": "id",
                                               "fields": "id,title,correspondent,original_file_name,mime_type"})

    def original(self, doc_id):
        return self._get(f"/api/documents/{doc_id}/download/", {"original": "true"})


def client_from_settings():
    return Client(settings.PAPERLESS_URL, settings.PAPERLESS_TOKEN)


@dataclass
class Outcome:
    doc_id: int
    title: str
    result: str
    month: str = ""
    reason: str = ""
    invoice: Invoice = None

    def label(self, dry_run):
        return LABELS[self.result][0 if dry_run else 1]


def _read(content, filename, club):
    """原本を一時ファイルに書いて、今の読み取りに通す。戻り値: (method, pages, ParseResult)"""
    suffix = Path(filename).suffix.lower() or ".pdf"
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / f"original{suffix}"
        path.write_bytes(content)
        return pipeline.extract(path, club)


def _attach(invoice, content, filename, mime, method, pages, result):
    att = Attachment.objects.create(
        invoice=invoice, file=ContentFile(content, name=filename), original_name=filename[:200],
        mime=attachment_type(filename), sha256=hashlib.sha256(content).hexdigest())
    return ExtractionCandidate.objects.create(
        attachment=att, method=method, ok=result.ok, fields_json=result.to_json(),
        raw_text="\n\n".join(f"--- ページ{i + 1} ---\n{p}" for i, p in enumerate(pages)))


def _decide(club, month):
    """同じクラブ・対象月の請求書に対して何をするか: (結果, 請求書, 理由)"""
    existing = Invoice.objects.filter(club=club, billing_month=month).first()
    if existing is None:
        return PaperlessDocument.IMPORTED, None, ""
    if existing.is_confirmed:
        return PaperlessDocument.EXISTS, existing, "確定済みの請求書がある"
    if existing.attachments.exists():
        return PaperlessDocument.EXISTS, existing, "原本の付いた下書きがある"
    return PaperlessDocument.ATTACHED, existing, ""


def _unsupported(filename, mime, content=None):
    """取り込めない原本なら理由(PDF・PNG・JPEG だけ。拡張子・Paperless の MIME・中身の先頭がそろっていること)"""
    kind = attachment_type(filename)
    if kind is None or (mime and mime != kind):
        return f"対応していないファイルの種類({Path(filename).suffix or '拡張子なし'}・{mime or '種類不明'})。PDF・PNG・JPEG だけ取り込みます"
    if content is not None and not content.startswith(MAGIC[kind]):
        return f"ファイルの中身が {Path(filename).suffix} ではありません"
    return ""


def _may_apply(club, cand):
    """自動で下書きに反映してよいか。汎用の読み取りは、金額が合っても区分(出資金か維持費かなど)を取り違えうるので、
    そのクラブで一度は自分で見て反映していて、PDFの文字のデータから読めた時だけ"""
    if not cand.ok:
        return False
    if cand.fields_json.get("parser") != pipeline.GENERIC.name:
        return True
    return cand.method == "pdf_text" and ExtractionCandidate.objects.filter(
        attachment__invoice__club=club, fields_json__parser=pipeline.GENERIC.name, applied_at__isnull=False).exists()


def _process(client, doc, club, dry_run, now):
    doc_id, title = doc["id"], (doc.get("title") or "")[:300]
    filename = doc.get("original_file_name") or f"paperless-{doc_id}.pdf"
    problem = _unsupported(filename, doc.get("mime_type"))
    if problem:                              # ダウンロードもしない
        return _record(Outcome(doc_id, title, PaperlessDocument.FAILED, reason=problem), doc, club, dry_run, now)
    content = client.original(doc_id)        # 届かなければ PaperlessError(記録は残さない)
    problem = _unsupported(filename, doc.get("mime_type"), content)
    if problem:
        return _record(Outcome(doc_id, title, PaperlessDocument.FAILED, reason=problem), doc, club, dry_run, now)
    try:
        method, pages, result = _read(content, filename, club)
    except Exception as e:
        logger.exception("paperless: extraction failed for document %s", doc_id)
        return _record(Outcome(doc_id, title, PaperlessDocument.FAILED, reason=f"読み取りでエラー({type(e).__name__})"), doc, club, dry_run, now)
    month = result.fields.get("billing_month") or ""
    if not month:
        notes = [a.get("note", "") for a in result.fields.get("attempts", [])]
        reason = "請求の対象月を読めなかった" + (f"({notes[-1]})" if notes and notes[-1] else "")
        return _record(Outcome(doc_id, title, PaperlessDocument.FAILED, reason=reason[:300]), doc, club, dry_run, now)
    kind, invoice, reason = _decide(club, month)
    out = Outcome(doc_id, title, kind, month=month, reason=reason, invoice=invoice)
    if dry_run:
        return out
    with transaction.atomic():
        if kind == PaperlessDocument.IMPORTED:
            invoice, _ = generate_draft(club, month)
            invoice.source = "paperless"
            invoice.save(update_fields=["source"])
            out.invoice = invoice
        if kind in (PaperlessDocument.IMPORTED, PaperlessDocument.ATTACHED):
            cand = _attach(invoice, content, filename, doc.get("mime_type"), method, pages, result)
            if kind == PaperlessDocument.IMPORTED and _may_apply(club, cand):
                # 作ったばかりの下書きにだけ反映する(賞金・分配金は作らない)。確定はしない
                notes = apply_candidate(invoice, cand.fields_json, create_prizes=False)
                out.reason = "".join(notes)   # 未登録の馬、請求書に無い明細(下書きの想定分)など
                invoice.source = cand.method
                invoice.save(update_fields=["source"])
                cand.applied_at = timezone.now()
                cand.save(update_fields=["applied_at"])
            elif kind == PaperlessDocument.IMPORTED and cand.ok:
                out.reason = "汎用の読み取りなので、候補を確認してから反映してください"
            if not result.ok:
                out.reason = "読み取りの検算が合わない" if result.has_required else "読み取りで必要な項目を読めなかった"
        _record(out, doc, club, dry_run, now)
    return out


def _record(out, doc, club, dry_run, now):
    if not dry_run:
        PaperlessDocument.objects.update_or_create(doc_id=out.doc_id, defaults={
            "title": out.title, "correspondent": doc.get("_correspondent", "")[:200], "club": club,
            "billing_month": out.month, "result": out.result, "reason": out.reason[:300], "invoice": out.invoice,
            "checked_at": now})
    return out


def run(client=None, dry_run=False, now=None, only=None, limit=None):
    """まだ記録の無い請求書の書類を取り込む。戻り値: [Outcome]。Paperless に届かなければ PaperlessError。

    only: 書類IDの集まり(やり直しで、その書類だけを試す)。1件のダウンロードに失敗しても、ほかの書類は続ける。
    limit: ダウンロードする書類の数の上限(定期処理用。残りは記録が無いので次の回に回る)
    """
    client = client or client_from_settings()
    now = now or timezone.now()
    type_id = client.document_type_id(settings.PAPERLESS_DOCUMENT_TYPE)
    if type_id is None:
        raise PaperlessError(f"ドキュメントタイプ「{settings.PAPERLESS_DOCUMENT_TYPE}」が見つかりません")
    names = client.correspondents()
    clubs = {c.paperless_correspondent.strip(): c for c in Club.objects.exclude(paperless_correspondent="")}
    done = set(PaperlessDocument.objects.values_list("doc_id", flat=True))
    outcomes = []
    for doc in client.documents(type_id):
        if (only is not None and doc["id"] not in only) or doc["id"] in done:
            continue
        doc["_correspondent"] = names.get(doc.get("correspondent"), "")
        title = (doc.get("title") or "")[:300]
        club = clubs.get(doc["_correspondent"].strip())
        if club is None:
            outcomes.append(Outcome(doc["id"], title, NO_CLUB, reason=f"発信元「{doc['_correspondent'] or 'なし'}」のクラブが無い"))
            continue
        if limit is not None and limit <= 0:
            logger.info("paperless: reached the limit for this run, the rest is left for the next run")
            break
        if limit is not None:
            limit -= 1
        try:
            outcomes.append(_process(client, doc, club, dry_run, now))
        except PaperlessError as e:
            logger.warning("paperless: document %s: %s", doc["id"], e)
            outcomes.append(Outcome(doc["id"], title, ERROR, reason=str(e)))
        except Exception as e:
            # 取り込みの途中のエラー(書き込みは巻き戻る)。同じ失敗を繰り返さないよう「読めなかった」として残す
            logger.exception("paperless: import failed for document %s", doc["id"])
            outcomes.append(_record(Outcome(doc["id"], title, PaperlessDocument.FAILED, reason=f"取り込みでエラー({type(e).__name__})"),
                                    doc, club, dry_run, now))
    return outcomes


def retry(doc_id, client=None, now=None):
    """記録を消して、その書類だけ読み直す。戻り値: Outcome。届かなければ PaperlessError(記録は消さない)。
    画面の「今すぐ取り込む」が予約済み・実行中なら ManualRunning(何もしない)。

    やり直せるのは「読めなかった」「解決済み」の書類と、結び付いた請求書を消した書類(間違えた月の下書きを消して取り込み直す時)。
    書類がもう「請求書」のドキュメントタイプでなければ None を返し、記録は消したままにする(試す対象ではなくなったので)。
    """
    if manual_busy():
        raise ManualRunning("取り込み中です")
    with transaction.atomic():
        record = PaperlessDocument.objects.select_for_update().filter(doc_id=doc_id).first()
        if record is not None and record.result != PaperlessDocument.FAILED and record.invoice_id is not None:
            raise ValueError("読めなかった書類と、請求書を消した書類だけ、やり直せます")
        backup = None
        if record is not None:
            backup = {f.attname: getattr(record, f.attname) for f in record._meta.concrete_fields}
            record.delete()
    try:
        outcomes = run(client=client, now=now, only={doc_id})
    except PaperlessError:
        if backup is not None:
            PaperlessDocument.objects.create(**backup)
        raise
    found = next((o for o in outcomes if o.doc_id == doc_id), None)
    if found is not None and found.result in (NO_CLUB, ERROR) and backup is not None:
        PaperlessDocument.objects.create(**backup)     # 試せなかった時は、元の記録に戻す
    return found


def resolve(doc_id):
    """読めなかった書類を「解決済み」にする(確認が必要なものから外す。二度と試さない。読み直す時は retry)。戻り値: 変えたか"""
    return bool(PaperlessDocument.objects.filter(doc_id=doc_id, result=PaperlessDocument.FAILED).update(result=PaperlessDocument.RESOLVED))


def record_health(now, ok, error="", count=0):
    if ok:
        set_setting(OK_AT, now.isoformat())
        set_setting(LAST_COUNT, str(count))
    else:
        set_setting(ERROR_AT, now.isoformat())
        set_setting(ERROR_TEXT, error[:200])


def _counts(outcomes):
    """画面に出す件数: 作った・原本を付けた・飛ばした(既にある)・読めなかった(ダウンロードできないも)・対象外"""
    def n(*results):
        return sum(o.result in results for o in outcomes)
    return {"imported": n(PaperlessDocument.IMPORTED), "attached": n(PaperlessDocument.ATTACHED),
            "skipped": n(PaperlessDocument.EXISTS), "failed": n(PaperlessDocument.FAILED, ERROR), "no_club": n(NO_CLUB)}


def _record_last_run(now, trigger, outcomes, error):
    set_setting(LAST_RUN, json.dumps({"at": now.isoformat(), "finished_at": timezone.now().isoformat(), "trigger": trigger,
                                      "counts": _counts(outcomes), "error": error[:200]}, ensure_ascii=False))


def run_and_record(now, limit="default", trigger="auto"):
    """定期処理(と「今すぐ取り込む」)から呼ぶ。届かなくても例外で止めず、記録だけ残す。取り込んだ・原本を付けた件数を返す

    limit: 1回にダウンロードする書類の数。既定は PAPERLESS_PER_RUN、None なら上限なし(手で動かした時)
    """
    if not configured():
        return 0
    limit = settings.PAPERLESS_PER_RUN if limit == "default" else limit
    try:
        outcomes = run(now=now, limit=limit)
    except PaperlessError as e:
        logger.warning("paperless: %s", e)
        record_health(now, False, str(e))
        _record_last_run(now, trigger, [], str(e))
        return 0
    except Exception as e:
        logger.exception("paperless import failed")
        record_health(now, False, type(e).__name__)
        _record_last_run(now, trigger, [], f"エラー({type(e).__name__})")
        return 0
    errors = [o for o in outcomes if o.result == ERROR]
    done = sum(o.result in (PaperlessDocument.IMPORTED, PaperlessDocument.ATTACHED) for o in outcomes)
    if errors:
        record_health(now, False, f"{len(errors)}件ダウンロードできない: {errors[0].reason}")
    else:
        record_health(now, True, count=done)
    _record_last_run(now, trigger, outcomes, f"{len(errors)}件ダウンロードできない: {errors[0].reason}" if errors else "")
    if outcomes:
        logger.info("paperless: %s", ", ".join(f"#{o.doc_id} {o.result}" for o in outcomes))
    return done


# --- 画面の「今すぐ取り込む」 ---
# 画面では取り込みを動かさない(OCR に時間がかかり、タイムアウトする)。押すと「予約」だけを記録し、
# scheduler の毎分の処理が気づいて、別のスレッドで取り込む。毎分の処理そのものは待たずに先へ進むので、
# 取り込みが長くかかっても、バックアップ・通知・死活監視(health_tick_at)は止まらない。
# 手で動かした時は、1回の件数の上限(PAPERLESS_PER_RUN)を外して、残りを全部取り込む。
# 手で動かしている間は、定期の取り込みを飛ばす(同じ書類を二重に取り込まない)。
MANUAL_STATE, MANUAL_REQUESTED_AT, MANUAL_STARTED_AT = "paperless_manual_state", "paperless_manual_requested_at", "paperless_manual_started_at"
RESERVED, RUNNING, DONE, FAILED_RUN = "reserved", "running", "done", "failed"
STATE_LABELS = {RESERVED: "予約済み", RUNNING: "実行中", DONE: "完了", FAILED_RUN: "失敗"}
_manual_thread = None


def manual_busy():
    """画面の「今すぐ取り込む」が予約済みか実行中か。予約済みも含める(1分以内に始まり、同時に動いてしまうため)"""
    return get_setting(MANUAL_STATE) in (RESERVED, RUNNING)


def request_manual(now=None):
    """「今すぐ取り込む」の予約。予約済み・実行中なら何もしない。戻り値: 予約したか"""
    now = now or timezone.now()
    AppSetting.objects.get_or_create(key=MANUAL_STATE)
    # 状態を1回の UPDATE で変える(続けて押しても、予約は1つだけ)
    if not AppSetting.objects.filter(key=MANUAL_STATE).exclude(value__in=[RESERVED, RUNNING]).update(value=RESERVED):
        return False
    set_setting(MANUAL_REQUESTED_AT, now.isoformat())
    return True


def _start(fn, *args):
    """別のスレッドで動かす。終わったら、そのスレッドの DB 接続を閉じる"""
    def target():
        try:
            fn(*args)
        finally:
            connections.close_all()
    thread = threading.Thread(target=target, name="paperless-manual", daemon=True)
    thread.start()
    return thread


def _run_manual(now):
    try:
        if not configured():
            _record_last_run(now, "manual", [], "Paperless の設定(PAPERLESS_URL・PAPERLESS_TOKEN)がありません")
        else:
            run_and_record(now, limit=None, trigger="manual")
    except Exception as e:
        logger.exception("paperless manual import failed")
        _record_last_run(now, "manual", [], f"エラー({type(e).__name__})")
    last = last_run() or {}
    set_setting(MANUAL_STATE, FAILED_RUN if last.get("error") else DONE)


def scheduler_tick(now):
    """毎分の定期処理から呼ぶ。予約があれば別のスレッドで取り込み、無ければ決まった時刻に定期の取り込み"""
    global _manual_thread
    busy = _manual_thread is not None and _manual_thread.is_alive()
    if busy:
        return
    if get_setting(MANUAL_STATE) == RUNNING:
        # この scheduler で動いていない「実行中」は、途中で止まったもの(コンテナの再起動など)
        _record_last_run(_time(MANUAL_STARTED_AT) or now, "manual", [], "途中で止まりました(scheduler の再起動など)。もう一度押してください")
        set_setting(MANUAL_STATE, FAILED_RUN)
    if AppSetting.objects.filter(key=MANUAL_STATE, value=RESERVED).update(value=RUNNING):
        set_setting(MANUAL_STARTED_AT, now.isoformat())
        _manual_thread = _start(_run_manual, now)
        return
    if now.hour in settings.PAPERLESS_HOURS and now.minute == RUN_MINUTE:
        run_and_record(now)


def _time(key):
    from datetime import datetime
    value = get_setting(key)
    return datetime.fromisoformat(value) if value else None


def last_run():
    """最後に動いた取り込み(定期・手動): {"at", "finished_at"(datetime), "trigger", "counts", "error"} か None"""
    from datetime import datetime
    value = get_setting(LAST_RUN)
    if not value:
        return None
    data = json.loads(value)
    for key in ("at", "finished_at"):
        data[key] = datetime.fromisoformat(data[key]) if data.get(key) else None
    return data


def manual_status(now=None):
    """画面に出す状態"""
    from core.health import scheduler_alive
    now = now or timezone.now()
    state = get_setting(MANUAL_STATE)
    return {"state": state, "label": STATE_LABELS.get(state, ""), "busy": state in (RESERVED, RUNNING),
            "requested_at": _time(MANUAL_REQUESTED_AT), "started_at": _time(MANUAL_STARTED_AT),
            "last": last_run(), "scheduler_alive": scheduler_alive(now), "configured": configured()}


def health_line(text):
    """毎朝の知らせの1行。text は時刻を書く関数(core.health の _text)"""
    if not configured():
        return "Paperless の取り込み: 未設定"
    from datetime import datetime
    ok_at = datetime.fromisoformat(get_setting(OK_AT)) if get_setting(OK_AT) else None
    error_at = datetime.fromisoformat(get_setting(ERROR_AT)) if get_setting(ERROR_AT) else None
    if error_at and (not ok_at or error_at > ok_at):
        return f"Paperless の取り込み: ⚠ {text(error_at)} に失敗({get_setting(ERROR_TEXT)}。最後の成功 {text(ok_at)})"
    if not ok_at:
        return "Paperless の取り込み: まだ動いていません"
    count = get_setting(LAST_COUNT)
    return f"Paperless の取り込み: {text(ok_at)} 成功" + (f"(下書き {count}件)" if count and count != "0" else "")

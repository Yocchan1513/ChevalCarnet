"""クラブから届くメールを IMAP で見張り、差出人と件名の条件に合ったものを Discord・Web Push で知らせる(仮の仕組み)。

- 読むだけ: フォルダは読み取り専用で開き、本文は BODY.PEEK で取る(既読にも削除にもしない。普段のメールソフトに影響しない)
- 新しいメールは UID(フォルダの中の通し番号)で見分ける。最後に見た UID と UIDVALIDITY を AppSetting に記録する
- 初めて動かした時(と UIDVALIDITY が変わった時)は、その時点の最後の UID を起点にするだけで、過去のメールは知らせない
- 同じメールは Message-ID の記録(ClubMail)で二重に知らせない
- 一致したメールの本体(.eml)は MAIL_ARCHIVE_DIR に保存する(メールの読み取りを作る時のサンプル用)
- クラブの「請求書のお知らせの件名」に当たったメールは、件名の条件に関係なく拾い、請求書の月(ずれを引いた月)を記録する。
  知らせに「請求書をダウンロードして入れてください」を添え、「確認が必要なもの」に出す(その月の請求書に原本が付くまで)
メールの中身の読み取り(請求書の金額など)は、まだしない。「お知らせにする」を押した時に、本文の文字を登録画面に写すだけ(body_text)。
"""
import email
import hashlib
import imaplib
import logging
import re
import ssl
from datetime import datetime, timedelta
from email import policy
from email.utils import getaddresses, parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path

from django.conf import settings
from django.utils import timezone

from .models import Club, ClubMail, get_setting, set_setting

logger = logging.getLogger(__name__)

HEADER_FIELDS = "FROM SUBJECT DATE MESSAGE-ID"
INTERNALDATE = re.compile(rb'INTERNALDATE "([^"]+)"')
STATE_UIDVALIDITY = "mail_uidvalidity"
STATE_LAST_UID = "mail_last_uid"
STATE_STARTED = "mail_started_at"


def configured():
    return all([settings.MAIL_IMAP_HOST, settings.MAIL_IMAP_USER, settings.MAIL_IMAP_PASSWORD])


class Mailbox:
    """imaplib を包む。テストでは同じ形の偽物と差し替える"""

    def __init__(self, conn):
        self.conn = conn

    @classmethod
    def open(cls):
        # 証明書を必ず検証する(imaplib の既定は検証しないので、そのままだと、なりすましたサーバーにもパスワードを送ってしまう)
        conn = imaplib.IMAP4_SSL(settings.MAIL_IMAP_HOST, settings.MAIL_IMAP_PORT, timeout=30,
                                 ssl_context=ssl.create_default_context())
        conn.login(settings.MAIL_IMAP_USER, settings.MAIL_IMAP_PASSWORD)
        typ, _ = conn.select(settings.MAIL_IMAP_FOLDER, readonly=True)   # EXAMINE: 読み取り専用
        if typ != "OK":
            raise imaplib.IMAP4.error(f"フォルダ {settings.MAIL_IMAP_FOLDER} を開けませんでした")
        return cls(conn)

    def close(self):
        try:
            self.conn.logout()
        except Exception:                    # 閉じる時の失敗は気にしない
            pass

    def uidvalidity(self):
        _, data = self.conn.response("UIDVALIDITY")
        return int(data[0]) if data and data[0] else 0

    def uids(self, after=0):
        """UID が after より大きいメール(古い順)。after=0 なら全部"""
        criteria = f"UID {after + 1}:*" if after else "ALL"
        typ, data = self.conn.uid("search", None, criteria)
        if typ != "OK":
            raise imaplib.IMAP4.error("メールの一覧を取れませんでした")
        found = sorted(int(u) for u in (data[0] or b"").split())
        return [u for u in found if u > after]   # 「n:*」は、新しいメールが無くても最後の1通を返すので除く

    def headers(self, uid):
        """(受信日時, ヘッダーのバイト列)。BODY.PEEK なので既読にならない"""
        typ, data = self.conn.uid("fetch", str(uid), f"(INTERNALDATE BODY.PEEK[HEADER.FIELDS ({HEADER_FIELDS})])")
        part = next((d for d in data or [] if isinstance(d, tuple)), None)
        if typ != "OK" or part is None:
            raise imaplib.IMAP4.error(f"UID {uid} のヘッダーを取れませんでした")
        return _internaldate(part[0]), part[1]

    def raw(self, uid):
        """メール本体(.eml にそのまま保存できるバイト列)。BODY.PEEK なので既読にならない"""
        typ, data = self.conn.uid("fetch", str(uid), "(BODY.PEEK[])")
        part = next((d for d in data or [] if isinstance(d, tuple)), None)
        if typ != "OK" or part is None:
            raise imaplib.IMAP4.error(f"UID {uid} の本体を取れませんでした")
        return part[1]


def _internaldate(response_line):
    """サーバーが受け取った日時。時差付きのまま読む(imaplib.Internaldate2tuple はコンテナの時刻設定で変換してしまう)"""
    m = INTERNALDATE.search(response_line or b"")
    try:
        return datetime.strptime(m.group(1).decode(), "%d-%b-%Y %H:%M:%S %z") if m else None
    except ValueError:
        return None


def _parse(header_bytes):
    msg = email.message_from_bytes(header_bytes, policy=policy.default)
    senders = [addr.lower() for _, addr in getaddresses([str(msg.get("From", ""))]) if addr]
    subject = str(msg.get("Subject", "") or "").strip()
    message_id = str(msg.get("Message-ID", "") or "").strip()
    try:
        sent = parsedate_to_datetime(str(msg.get("Date")))
    except (TypeError, ValueError):
        sent = None
    return senders, subject, message_id, sent


def _archive(raw, received, message_id):
    """メール本体を MAIL_ARCHIVE_DIR/年/月/ に保存し、相対パスを返す"""
    digest = hashlib.sha256(message_id.encode()).hexdigest()[:12]
    local = timezone.localtime(received)
    rel = f"{local:%Y/%m}/{local:%Y%m%d-%H%M%S}-{digest}.eml"
    path = settings.MAIL_ARCHIVE_DIR / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return rel


BODY_LIMIT = 4000


class _Text(HTMLParser):
    """HTML のメールを文字だけにする(画像・リンク先は使わない)"""
    BREAK, SKIP = {"br", "p", "div", "tr", "li", "h1", "h2", "h3", "h4", "table"}, {"style", "script", "head", "title"}

    def __init__(self):
        super().__init__()
        self.parts, self.skipping = [], 0

    def handle_starttag(self, tag, attrs):
        self.skipping += tag in self.SKIP
        if tag in self.BREAK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skipping:
            self.skipping -= 1

    def handle_data(self, data):
        if not self.skipping:
            self.parts.append(re.sub(r"\s+", " ", data))


def body_text(record):
    """保存してあるメール(.eml)の本文の文字。お知らせの登録画面に入れる時だけ読む(メールのサーバーには触らない)。無い・読めない時は空"""
    base = Path(settings.MAIL_ARCHIVE_DIR).resolve()
    path = (base / record.archive_name).resolve()
    if not record.archive_name or base not in path.parents or not path.is_file():
        return ""
    try:
        part = email.message_from_bytes(path.read_bytes(), policy=policy.default).get_body(preferencelist=("plain", "html"))
        text = part.get_content() if part else ""
    except (OSError, LookupError, ValueError, KeyError):         # 知らない文字コード・壊れたメール
        logger.warning("mail body could not be read: id=%s", record.pk)
        return ""
    if part and part.get_content_subtype() == "html":
        parser = _Text()
        parser.feed(text)
        text = "".join(parser.parts)
    lines = "\n".join(line.strip() for line in text.replace("\r\n", "\n").split("\n"))
    return re.sub(r"\n{3,}", "\n\n", lines).strip()[:BODY_LIMIT]


def _notify(record, now):
    from .notify import Notice, deliver
    local = timezone.localtime(record.received_at)
    when = f"{local:%Y/%m/%d} {local:%H:%M}"
    club = record.club
    text = f"件名: {record.subject or '(件名なし)'}\n受信: {when}"
    if record.invoice_month:
        from core.formats import format_month
        text += f"\n{format_month(record.invoice_month)}分の請求書をダウンロードして入れてください(Paperless か、請求書に原本を添付)"
    deliver(Notice(key=f"mail:{hashlib.sha256(record.message_id.encode()).hexdigest()[:24]}",
                   title=f"{club.name}からメール", body=text,
                   discord=f"**{club.name}からメールが届きました**\n{text}", url="/mail/", club=club), now)


def check(now=None, mailbox=None):
    """新しいメールを見て、一致したものを記録・保存・通知する。戻り値: 知らせた ClubMail のリスト"""
    if not configured():
        return []
    now = now or timezone.now()
    clubs = [c for c in Club.objects.all() if c.sender_list()]
    own = mailbox is None
    box = mailbox or Mailbox.open()
    try:
        validity = box.uidvalidity()
        last = int(get_setting(STATE_LAST_UID) or 0)
        if not get_setting(STATE_STARTED) or str(validity) != get_setting(STATE_UIDVALIDITY):
            # 初めて(またはフォルダが作り直された): 今ある最後の UID を起点にして、過去のメールは知らせない
            uids = box.uids()
            set_setting(STATE_UIDVALIDITY, str(validity))
            set_setting(STATE_LAST_UID, str(uids[-1] if uids else 0))
            if not get_setting(STATE_STARTED):
                set_setting(STATE_STARTED, now.isoformat())
            logger.info("mail watch: started at UID %s", uids[-1] if uids else 0)
            return []
        started = datetime.fromisoformat(get_setting(STATE_STARTED))
        found = []
        for uid in box.uids(after=last)[: settings.MAIL_FETCH_LIMIT]:
            received, header_bytes = box.headers(uid)
            senders, subject, message_id, sent = _parse(header_bytes)
            received = received or sent or now
            club = next((c for c in clubs if any(c.mail_from_me(s) for s in senders)), None)
            invoice_month = club.invoice_mail_month(subject) if club else None   # 請求書のお知らせは、件名の条件に関係なく拾う
            if club and (invoice_month or club.mail_subject_ok(subject)) and received >= started:
                message_id = message_id or f"<uid-{validity}-{uid}@{settings.MAIL_IMAP_HOST}>"
                if not ClubMail.objects.filter(message_id=message_id).exists():
                    record = ClubMail.objects.create(message_id=message_id, club=club, sender=senders[0],
                                                     subject=subject[:500], received_at=received, invoice_month=invoice_month or "")
                    record.archive_name = _archive(box.raw(uid), received, message_id)
                    record.save(update_fields=["archive_name"])
                    _notify(record, now)
                    found.append(record)
            set_setting(STATE_LAST_UID, str(uid))     # 1通ずつ進める(途中で失敗しても、済んだ分はくり返さない)
        return found
    finally:
        if own:
            box.close()


def prune_archive(now=None):
    """保存期間(MAIL_ARCHIVE_DAYS)を過ぎた .eml を消す。一覧の記録は残す。消した件数を返す"""
    now = now or timezone.now()
    limit = (now - timedelta(days=settings.MAIL_ARCHIVE_DAYS)).timestamp()
    removed = 0
    base = settings.MAIL_ARCHIVE_DIR
    if not base.exists():
        return 0
    for path in base.rglob("*.eml"):
        if path.stat().st_mtime < limit:
            path.unlink()
            removed += 1
    ClubMail.objects.filter(received_at__lt=now - timedelta(days=settings.MAIL_ARCHIVE_DAYS)).exclude(
        archive_name="").update(archive_name="")
    return removed


def check_and_notify(now=None):
    """定期処理から呼ぶ。失敗しても、ほかの定期処理は止めない。結果は、毎朝の知らせと遅れの確認に使う"""
    from core import health
    now = now or timezone.now()
    try:
        found = check(now)
    except Exception:
        logger.exception("mail watch failed")
        if configured():
            health.record_mail(now, False)
        return []
    if configured():
        health.record_mail(now, True)
    return found

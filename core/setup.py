"""最初のユーザーを画面で作る(/setup/)。ユーザーが1人もいない時だけ使える。

開いている間は、先に来た人のものになってしまう画面なので、サーバーのログに出る確認コードを必ず求める。
コードは DATA_DIR のファイルに置く(データベースに置くと、バックアップに入る)。ユーザーができたら消す。"""
import os
import secrets
import unicodedata

from django import forms
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import PasswordChangeForm, UserCreationForm
from django.contrib.auth.signals import user_login_failed

from .forms import NoColonMixin

ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"        # 見間違えやすい I・L・O・0・1 を除く
LENGTH = 12


class SetupForm(NoColonMixin, UserCreationForm):
    """最初のユーザー。確認コードは、ほかの項目より先にビューで確かめる"""
    code = forms.CharField(label="確認コード", max_length=40, help_text="サーバーのログに出ています(例: ABCD-EFGH-JKMN)",
                           widget=forms.TextInput(attrs={"autocomplete": "off", "autocapitalize": "characters", "spellcheck": "false"}))
    field_order = ["code", "username", "password1", "password2"]


class ChangeForm(NoColonMixin, PasswordChangeForm):
    """パスワードの変更"""


def needed():
    return not get_user_model().objects.exists()


def _path():
    return settings.DATA_DIR / "setup-code"


def _plain(text):
    return "".join(c for c in unicodedata.normalize("NFKC", text or "").upper() if c.isalnum())


def read_code():
    try:
        return _plain(_path().read_text(encoding="ascii"))
    except (FileNotFoundError, UnicodeDecodeError):
        return ""


def issue_code():
    """確認コード。もう出してあれば同じもの(起動し直しても変わらない)"""
    code = read_code()
    if len(code) != LENGTH:
        code = "".join(secrets.choice(ALPHABET) for _ in range(LENGTH))
        _path().unlink(missing_ok=True)
        fd = os.open(_path(), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="ascii") as f:
            f.write(code)
    return "-".join(code[i:i + 4] for i in range(0, LENGTH, 4))


def code_matches(text):
    code = read_code()
    return len(code) == LENGTH and secrets.compare_digest(code.encode(), _plain(text).encode())


def drop_code():
    _path().unlink(missing_ok=True)


def record_failure(request):
    """コードの間違いを、ログインの失敗として数える(同じ回数で、同じ時間だけ止まる)"""
    user_login_failed.send(sender=__name__, credentials={"username": "(setup)"}, request=request)


def create_user(form):
    """最初のユーザーを作る。同時に送られても1人だけ: コードのファイルの名前を変えられた方だけが先へ進む。負けた方は None"""
    claimed = _path().with_name(f"setup-code.{secrets.token_hex(8)}")
    try:
        os.rename(_path(), claimed)
    except FileNotFoundError:
        return None
    try:
        if not needed():
            return None
        user = form.save(commit=False)
        user.is_staff = user.is_superuser = True
        user.save()
    except BaseException:
        os.rename(claimed, _path())         # 作れなかった時は、同じコードでやり直せるように戻す
        raise
    finally:
        claimed.unlink(missing_ok=True)
    return user

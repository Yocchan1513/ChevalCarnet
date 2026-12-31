"""アップロードされたファイルの読み書きの共通部品。すべて Django のストレージ(default_storage)を通す。
保存先をローカルから S3 互換(RustFS など)に切り替えても、そのまま動くようにするため。"""
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage


def extension(name):
    """ファイル名の拡張子(小文字、. 付き)。無ければ空"""
    return ("." + name.rsplit(".", 1)[-1].lower()) if "." in name else ""


def save_exact(name, data):
    """決まった名前で保存する(同じ名前があれば置き換える)。ストレージが別の名前にしたら失敗にする"""
    if default_storage.exists(name):
        default_storage.delete(name)
    saved = default_storage.save(name, ContentFile(data))
    if saved != name:
        default_storage.delete(saved)
        raise OSError(f"{name} に保存できませんでした")


def walk(prefix):
    """prefix の下にあるファイル名を、下の階層までたどって返す"""
    try:
        dirs, files = default_storage.listdir(prefix)
    except FileNotFoundError:
        return
    for f in files:
        yield f"{prefix}/{f}"
    for d in dirs:
        yield from walk(f"{prefix}/{d}")


def delete_tree(prefix):
    for name in list(walk(prefix)):
        default_storage.delete(name)

"""バージョンの表示。番号は VERSION ファイル、コミットと作成日時はイメージを作る時に埋め込む(tools/write_build_info.py)。"""
import json
from datetime import datetime
from functools import lru_cache
from pathlib import Path

from django.conf import settings
from django.utils import timezone

BUILD_INFO_PATH = Path("/etc/horse-console-build.json")     # 開発用の compose は /app を重ねるので、外に置く
UNKNOWN = "不明"


@lru_cache(maxsize=1)
def version_info(build_info_path=BUILD_INFO_PATH):
    """{"version", "commit", "built_at", "label"}。読めないものは「不明」で、エラーにしない"""
    try:
        version = (Path(settings.BASE_DIR) / "VERSION").read_text(encoding="utf-8").strip() or UNKNOWN
    except OSError:
        version = UNKNOWN
    try:
        build = json.loads(Path(build_info_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        build = {}
    commit = str(build.get("commit") or "") or UNKNOWN
    try:
        built_at = f"{timezone.localtime(datetime.fromisoformat(build['built_at'])):%Y/%m/%d %H:%M}"
    except (KeyError, TypeError, ValueError):
        built_at = UNKNOWN
    number = f"v{version}" if version != UNKNOWN else UNKNOWN
    return {"version": number, "commit": commit, "built_at": built_at, "label": f"{number}({commit}・{built_at})"}

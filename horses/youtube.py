"""近況の本文から YouTube の動画を拾う。

使うのは動画の ID(英数字・-・_ の11文字)だけで、URL のほかの部分(si= など)は捨てる。
画面では ID から サムネイル(i.ytimg.com)・埋め込み(youtube-nocookie.com)・「YouTube で開く」の URL を作り直す。
"""
import re

_ID = r"([A-Za-z0-9_-]{11})(?![A-Za-z0-9_-])"
_PATTERNS = [
    # https://youtu.be/ID
    (re.compile(r"https?://youtu\.be/" + _ID), False),
    # https://www.youtube.com/watch?v=ID(v= は後ろの方にあってもよい)
    (re.compile(r"https?://(?:www\.|m\.)?youtube\.com/watch\?(?:[^\s#]*&)?v=" + _ID), False),
    # https://youtube.com/shorts/ID, /live/ID, /embed/ID
    (re.compile(r"https?://(?:www\.|m\.)?youtube(?:-nocookie)?\.com/(shorts|live|embed)/" + _ID), None),
]


def videos(text):
    """本文の中の動画を、出てきた順に1つずつ: [{"id": ..., "short": bool}]"""
    found = []
    for pattern, short in _PATTERNS:
        for m in pattern.finditer(text or ""):
            if short is None:
                kind, vid = m.group(1), m.group(2)
                found.append((m.start(), vid, kind == "shorts"))
            else:
                found.append((m.start(), m.group(1), short))
    result, seen = [], set()
    for _, vid, short in sorted(found):
        if vid not in seen:
            seen.add(vid)
            result.append({"id": vid, "short": short})
    return result

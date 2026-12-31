"""イメージを作る時に、コミットの短いハッシュと作成日時を書き出す(Dockerfile から呼ぶ)。

    python tools/write_build_info.py <ハッシュ> [書き出す先]

ハッシュが空なら空のまま書く(画面には「不明」と出る)。
"""
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

commit = sys.argv[1] if len(sys.argv) > 1 else ""
dest = Path(sys.argv[2] if len(sys.argv) > 2 else "/etc/horse-console-build.json")
dest.write_text(json.dumps({"commit": commit.strip()[:12], "built_at": datetime.now(timezone.utc).isoformat()}), encoding="utf-8")

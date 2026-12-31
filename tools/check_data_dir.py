"""起動の前に、データの置き場(DATA_DIR)を読み書きできるかを確かめる。できなければ、直し方を出して止まる。

コンテナは一般ユーザーで動く。root で動いていた前の版(v1.34.0 まで)のファイルや、sudo で戻したファイルが残っていると書けない。
そのまま起動すると、画面は開くのに保存だけ失敗する、といった分かりにくい壊れ方をするので、1つでもあれば先に知らせる。"""
import os
import sys
from pathlib import Path

SHOW = 3


def unusable(root):
    """読み書きできないファイル・フォルダを順に返す"""
    def problem(path, need):
        return not os.path.islink(path) and not os.access(path, need)
    if not os.path.isdir(root) or problem(root, os.R_OK | os.W_OK | os.X_OK):
        yield str(root)
        return
    for folder, dirs, files in os.walk(root):
        for name in dirs:
            if problem(path := os.path.join(folder, name), os.R_OK | os.W_OK | os.X_OK):
                yield path
        for name in files:
            if problem(path := os.path.join(folder, name), os.R_OK | os.W_OK):
                yield path


def main():
    root = Path(os.environ.get("DATA_DIR", "data"))
    found = list(unusable(root))
    if not found:
        return 0
    owner = f"{os.getuid()}:{os.getgid()}"
    line = "=" * 60
    shown = "\n".join(f"    {p}" for p in found[:SHOW]) + (f"\n    ほか {len(found) - SHOW}件" if len(found) > SHOW else "")
    print(f"{line}\nデータの置き場に書き込めないので、起動しません(このコンテナのユーザー {owner})。\n{shown}\n\n"
          f"compose.yaml のあるフォルダで、アプリを止めてから持ち主を変えてください(中身は変わりません):\n\n"
          f"    docker compose down\n    sudo chown -R {owner} data\n    docker compose up -d\n\n"
          f"(データの置き場を data 以外にしている時は、そのフォルダ。開発用は data-dev)\n{line}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())

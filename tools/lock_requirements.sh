#!/bin/sh
# requirements.in(直接使うライブラリと版の範囲)から、すべての版を固定した requirements.txt を書き出す。
# Dockerfile と同じ Python のイメージの中で入れてから書き出すので、手元と本番で同じ版になる。
#   使い方(リポジトリの直下で): sh tools/lock_requirements.sh
# 書き出したら、イメージを作り直してテストを流す(実物のPDFのテストも: -v "$PWD/pdf":/app/pdf:ro)
set -eu
IMAGE=$(sed -n 's/^FROM \(python:[^ ]*\).*/\1/p' Dockerfile | head -1)
{
  echo "# 版を固定したもの(requirements.in から書き出した。手で直さない)。手元と本番で同じ版になるように、イメージはこれから作る"
  echo "# 作り直し方は tools/lock_requirements.sh"
  docker run --rm -v "$PWD":/w -w /w "$IMAGE" sh -c "pip install -q --disable-pip-version-check --root-user-action=ignore -r requirements.in >/dev/null && pip freeze"
} > requirements.txt.new
mv requirements.txt.new requirements.txt
echo "requirements.txt を書き出しました($IMAGE): $(grep -c '==' requirements.txt) 個"

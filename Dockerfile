# 手元と本番で同じ版にするため、Python と Debian の版を固定する(ライブラリの版は requirements.txt で固定)
FROM python:3.13.18-slim-trixie

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATA_DIR=/data

RUN apt-get update \
    && apt-get install -y --no-install-recommends libpango-1.0-0 libpangoft2-1.0-0 fonts-noto-cjk tesseract-ocr tesseract-ocr-jpn \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
RUN DJANGO_SECRET_KEY=build python manage.py collectstatic --noinput
# コミットの短いハッシュと作成日時を埋め込む(イメージの中に .git は無い)。GIT_COMMIT が無ければ画面に「不明」と出る
ARG GIT_COMMIT=
RUN python tools/write_build_info.py "$GIT_COMMIT"

# root では動かさない。書けるのは /data と /tmp だけ(アプリのファイルは root のもので、書き換えられない)。
# 番号は compose の user(.env の APP_UID・APP_GID)で変えられるので、名前の付いたユーザーは作らない
RUN mkdir -p /data && chown 1000:1000 /data
ENV HOME=/tmp
USER 1000:1000

EXPOSE 8000
CMD ["sh", "-c", "python tools/check_data_dir.py && python manage.py migrate --noinput && python manage.py init_admin && exec gunicorn config.wsgi:application --bind 0.0.0.0:8000 --workers 2 --timeout 180 --access-logfile -"]

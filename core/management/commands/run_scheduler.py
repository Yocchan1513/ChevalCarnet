import logging
import time
from datetime import datetime

from django.core.management.base import BaseCommand

from core.scheduler import tick


class Command(BaseCommand):
    help = "定期処理を毎分実行する(scheduler コンテナ用)"

    def handle(self, *args, **options):
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
        while True:
            try:
                tick()
            except Exception:
                logging.exception("scheduler error")
            now = datetime.now()
            time.sleep(60 - now.second - now.microsecond / 1e6)

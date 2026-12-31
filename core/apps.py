from django.apps import AppConfig


class CoreConfig(AppConfig):
    name = "core"

    def ready(self):
        from . import security  # noqa: F401  ログインのロック時の通知(シグナル)を登録する

"""api コンテナ(APP_ROLE=api)の URL。画面とログインは持たない。"""
from django.urls import path

from core.views import healthz

from . import views

urlpatterns = [
    path("healthz", healthz, name="healthz"),
    path("api/v1/info", views.info, name="api_info"),
    path("api/v1/horses", views.horses, name="api_horses"),
    path("api/v1/horses/<int:pk>/summary", views.horse_summary, name="api_horse_summary"),
    path("api/v1/horses/<int:pk>/weights", views.weights, name="api_weights"),
    path("api/v1/horses/<int:pk>/races", views.races, name="api_races"),
    path("api/v1/horses/<int:pk>/status-changes", views.status_changes, name="api_status_changes"),
    path("api/v1/horses/<int:pk>/training", views.training, name="api_training"),
    path("api/v1/reports", views.reports, name="api_reports"),
    path("api/v1/clubs", views.clubs, name="api_clubs"),
    path("api/v1/debits", views.debits, name="api_debits"),          # 書く API(POST。範囲 debits:write のトークンだけ)
]

handler404 = "api.views.not_found"
handler500 = "api.views.server_error"

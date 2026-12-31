"""アプリ用 API の URL(/app/v1/ の下)。足したら docs/app-api.md と mobile/tests/test_api.py の一覧にも足す。"""
from django.urls import path, re_path

from . import views

urlpatterns = [
    path("ping", views.ping, name="app_ping"),
    path("login", views.login, name="app_login"),
    path("logout", views.logout, name="app_logout"),
    path("me", views.me, name="app_me"),
    path("home", views.home, name="app_home"),
    path("attention", views.attention_items, name="app_attention"),
    path("clubs", views.clubs, name="app_clubs"),
    path("clubs/<int:pk>/check", views.club_check, name="app_club_check"),
    path("horses", views.horses, name="app_horses"),
    path("horses/<int:pk>", views.horse, name="app_horse"),
    path("horses/<int:pk>/checked", views.horse_checked, name="app_horse_checked"),
    path("horses/<int:pk>/timeline", views.horse_timeline, name="app_timeline"),
    path("horses/<int:pk>/photos", views.horse_photos, name="app_horse_photos"),
    path("horses/<int:pk>/races", views.races, name="app_races"),
    path("horses/<int:pk>/weights", views.weights, name="app_weights"),
    path("horses/<int:pk>/training", views.training, name="app_training"),
    path("horses/<int:pk>/status-changes", views.status_changes, name="app_status_changes"),
    path("weights/<int:pk>/confirm", views.weight_confirm, name="app_weight_confirm"),
    path("training/<int:pk>/confirm", views.training_confirm, name="app_training_confirm"),
    path("reports", views.reports, name="app_reports"),
    path("reports/weight-guess", views.weight_guess, name="app_weight_guess"),
    path("reports/<int:pk>", views.report, name="app_report"),
    path("photos/<int:pk>/<str:size>", views.photo_file, name="app_photo_file"),
    path("events", views.events, name="app_events"),
    path("events/<int:pk>/done", views.event_done, name="app_event_done"),
    path("money/invoices", views.invoices, name="app_invoices"),
    path("money/invoices/<int:pk>", views.invoice, name="app_invoice"),
    path("money/yearly", views.yearly, name="app_yearly"),
    path("money/forecast", views.money_forecast, name="app_forecast"),
    re_path(r"^(?P<path>.*)$", views.not_found, name="app_not_found"),
]

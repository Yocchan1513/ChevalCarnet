from django.contrib.auth import views as auth_views
from django.urls import path

from . import views

urlpatterns = [
    path("more/", views.more, name="more"),
    path("backup/export/", views.backup_export, name="backup_export"),
    path("backup/import/", views.backup_import, name="backup_import"),
    path("healthz", views.healthz, name="healthz"),
    path("healthz/scheduler", views.healthz_scheduler, name="healthz_scheduler"),
    path("manifest.webmanifest", views.manifest, name="manifest"),
    path("favicon.ico", views.favicon, name="favicon"),
    path("sw.js", views.service_worker, name="service_worker"),
    path("login/", views.Login.as_view(), name="login"),
    path("setup/", views.setup_user, name="setup"),
    path("password/", views.PasswordChange.as_view(), name="password_change"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
]

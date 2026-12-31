"""web 側の画面の URL(QRコードを出す・端末をログアウトさせる)。"""
from django.urls import path

from . import manage_views

urlpatterns = [
    path("more/app-devices/", manage_views.device_list, name="app_device_list"),
    path("more/app-devices/codes/<int:pk>/", manage_views.code_status, name="app_code_status"),
    path("more/app-devices/<int:pk>/revoke/", manage_views.device_revoke, name="app_device_revoke"),
]

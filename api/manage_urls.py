"""web 側のトークンの画面の URL(API そのものは api/urls.py で、api コンテナだけが持つ)。"""
from django.urls import path

from . import manage_views

urlpatterns = [
    path("more/api-tokens/", manage_views.token_list, name="api_token_list"),
    path("more/api-tokens/<int:pk>/revoke/", manage_views.token_revoke, name="api_token_revoke"),
]

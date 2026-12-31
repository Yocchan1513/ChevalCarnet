from django.urls import include, path

urlpatterns = [
    path("", include("core.urls")),
    path("", include("horses.urls")),
    path("", include("finance.urls")),
    path("", include("api.manage_urls")),
    path("", include("mobile.manage_urls")),
    path("app/v1/", include("mobile.urls")),          # iOS・Android のアプリ用の API(docs/app-api.md)
]

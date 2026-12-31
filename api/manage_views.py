"""トークンの発行・取り消しの画面(web 側。ログインが必要)。"""
from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from core.forms import NoColonMixin

from .models import READ, SCOPES, ApiToken


class TokenForm(NoColonMixin, forms.Form):
    name = forms.CharField(label="名前", max_length=100, help_text="例: メインPCの Claude")
    # 範囲は1つだけ選ぶ(読むトークンと、知らせを送るトークンを分ける)
    scope = forms.ChoiceField(label="使える入口", choices=SCOPES, initial=READ, widget=forms.RadioSelect,
                              help_text="MCP サーバーには「読む」。引落の知らせを送る外部のアシスタントには「口座振替の知らせを送るだけ」(馬や近況は読めない)")


@login_required
def token_list(request):
    form = TokenForm(request.POST or None)
    issued = None
    if request.method == "POST" and form.is_valid():
        token, issued = ApiToken.issue(form.cleaned_data["name"], scope=form.cleaned_data["scope"])
        form = TokenForm()
    return render(request, "api/token_list.html", {"form": form, "tokens": ApiToken.objects.all(), "issued": issued})


@login_required
@require_POST
def token_revoke(request, pk):
    token = get_object_or_404(ApiToken, pk=pk, revoked_at__isnull=True)
    token.revoked_at = timezone.now()
    token.save(update_fields=["revoked_at"])
    messages.success(request, f"「{token.name}」のトークンを取り消しました。")
    return redirect("api_token_list")

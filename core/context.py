from .version import version_info

SECTIONS = [
    ("home", ("home", "event")),
    ("reports", ("report",)),
    ("money", ("summary", "annual_report", "export_csv", "invoice", "attachment", "prize", "fee")),
    ("horses", ("horse", "installment", "photo", "race")),
    ("more", ("more", "club", "settings", "backup", "push", "mail", "api_token")),
]


def _demo_on():
    """お試し中か。画面の上の1行を出す所で呼ばれた時だけ調べる"""
    from horses import demo
    return demo.is_on()


def nav(request):
    name = getattr(request.resolver_match, "url_name", "") or ""
    section = next((section for section, prefixes in SECTIONS if name.startswith(prefixes)), "")
    return {"nav_section": section, "app_version": version_info(), "demo_on": _demo_on}

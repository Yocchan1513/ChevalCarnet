import json
import urllib.request

ALLOWED_PREFIXES = ("https://discord.com/api/webhooks/", "https://discordapp.com/api/webhooks/")


def is_valid_webhook(url):
    return url.startswith(ALLOWED_PREFIXES)


def post_discord(webhook_url, content):
    req = urllib.request.Request(
        webhook_url,
        # メールの件名などに @everyone や @名前 が入っていても、だれも呼び出さない
        data=json.dumps({"content": content[:1900], "allowed_mentions": {"parse": []}}).encode(),
        headers={"Content-Type": "application/json", "User-Agent": "horse-console/1.0"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10):
        pass

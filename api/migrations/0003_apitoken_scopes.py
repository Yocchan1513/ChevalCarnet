"""「書き込みも許す」(can_write)を、トークンの範囲(scopes)に置き換える。今の動きは変えない:
読むだけ → read、書き込みも許す → read,debits:write(読むことも書くこともできたので、両方)"""
from django.db import migrations, models


def forwards(apps, schema_editor):
    ApiToken = apps.get_model("api", "ApiToken")
    ApiToken.objects.filter(can_write=True).update(scopes="read,debits:write")
    ApiToken.objects.filter(can_write=False).update(scopes="read")


def backwards(apps, schema_editor):
    ApiToken = apps.get_model("api", "ApiToken")
    for token in ApiToken.objects.all():
        token.can_write = "debits:write" in token.scopes.split(",")
        token.save(update_fields=["can_write"])


class Migration(migrations.Migration):

    dependencies = [
        ("api", "0002_apitoken_can_write"),
    ]

    operations = [
        migrations.AddField(
            model_name="apitoken",
            name="scopes",
            field=models.CharField(default="read", max_length=100, verbose_name="範囲"),
        ),
        migrations.RunPython(forwards, backwards),
        migrations.RemoveField(
            model_name="apitoken",
            name="can_write",
        ),
    ]

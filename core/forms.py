"""フォームの共通部品。"""


from django.db.models.fields import BLANK_CHOICE_DASH

EMPTY_CHOICE = "（選択）"
_DASHES = BLANK_CHOICE_DASH[0][1]


class NoColonMixin:
    """ラベルの末尾に「:」を付けず(Djangoの既定は「日付:」)、空の選択肢の「---------」を「（選択）」にする"""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("label_suffix", "")
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            if getattr(field, "empty_label", None) == _DASHES:
                field.empty_label = EMPTY_CHOICE
            elif getattr(field, "choices", None) and not hasattr(field, "empty_label"):
                field.choices = [(v, EMPTY_CHOICE if v == "" and label == _DASHES else label) for v, label in field.choices]

"""CSV からのまとめて登録"""


def kinds():
    from finance.importing import LineKind, PrizeKind

    from .horse import HorseKind
    from .weight import WeightKind
    return {k.key: k for k in (HorseKind(), WeightKind(), LineKind(), PrizeKind())}

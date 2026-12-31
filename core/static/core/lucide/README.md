# Lucide アイコン

[Lucide](https://lucide.dev/)(lucide-static v1.63.0)から、使うアイコンだけを取り込んだもの。ライセンスは同じフォルダの `LICENSE`(ISC。一部はFeather由来でMIT)。

- テンプレートからは `{% icon "house" %}` で呼び出す(`{% load %}` は不要。settings の `builtins` に登録済み)(`core/templatetags/icons.py`。SVGをインラインで出力し、`aria-hidden="true"` を付ける)
- 追加する時は、lucide-static の `icons/<名前>.svg` をこのフォルダにそのまま置く
- 「馬」(`{% icon "horse" %}`)だけは Lucide ではなく、自作の塗りのシルエット(`core/static/core/brand/horse-head.svg`。`tools/make_icons.py` で作る)

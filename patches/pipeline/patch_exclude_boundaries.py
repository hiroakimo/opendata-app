"""build_boundary_keys.py が towns.json の exclude_boundaries を読むようにする

置き場所  pipeline/boundaries/patch_exclude_boundaries.py（適用後は消してよい）
実行      python pipeline/boundaries/patch_exclude_boundaries.py
何度流しても同じ結果になる

なぜ必要か
  町丁・字等（hcode=8101）の境界は、どれかの町丁目から参照されていることを検査している。
  江東区の 131089990（中央防波堤内側埋立地、414.0ha、国勢調査人口0）のように、
  国勢調査の時点で町名が未反映で、対応する町丁目を置けない境界がある。
  towns.json に {"exclude_boundaries": {"131089990": "理由"}} と書いてあれば、
  その境界は「参照しない境界」として INFO に出し、エラーにしない。

変更点
  1. towns.json を丸ごと読み、exclude_boundaries を取り出す（BOM付きでも読めるようにする）
  2. 参照されていない境界が exclude_boundaries にあれば INFO にする
"""
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
P = Path("pipeline/boundaries/build_boundary_keys.py")

EDITS = [
    ("towns.json から exclude_boundaries を読む",
     '''        towns = json.loads(w["towns"].read_text(encoding="utf-8"))["towns"]''',
     '''        doc = json.loads(w["towns"].read_text(encoding="utf-8-sig"))
        towns, excl = doc["towns"], doc.get("exclude_boundaries", {})'''),
    ("宣言された境界はエラーにしない",
     '''            if int(a["hcode"]) == HCODE_TOWN and k not in used:
                errs.append(f"{w['name']}: 境界 {k} {a['s_name']} を参照する町丁目がない")''',
     '''            if int(a["hcode"]) == HCODE_TOWN and k not in used:
                if k in excl:
                    info.append(f"{w['name']}: 参照しない境界 {k}「{a['s_name']}」（{excl[k]}）")
                else:
                    errs.append(f"{w['name']}: 境界 {k} {a['s_name']} を参照する町丁目がない")'''),
]


def main() -> int:
    if not P.exists():
        sys.exit(f"中止: {P} がありません（リポジトリ直下で実行してください）")
    s = P.read_text(encoding="utf-8")
    before = s
    applied, skipped = [], []
    for label, old, new in EDITS:
        if new in s:
            skipped.append(label)
            continue
        if s.count(old) != 1:
            sys.exit(f"中止: 「{label}」の当て先が {s.count(old)} 件見つかりました。手で確認してください")
        s = s.replace(old, new)
        applied.append(label)
    if s == before:
        print("変更なし（すべて適用済み）")
        return 0
    compile(s, str(P), "exec")
    P.with_suffix(".py.bak2").write_text(before, encoding="utf-8")
    P.write_text(s, encoding="utf-8")
    for a in applied:
        print(f"  適用: {a}")
    for k in skipped:
        print(f"  そのまま: {k}（適用済み）")
    print(f"書き換え: {P}（元は {P.with_suffix('.py.bak2')}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())

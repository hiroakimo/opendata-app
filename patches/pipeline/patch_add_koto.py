"""build_boundary_keys.py に江東区を足し、「境界なしの町丁目」を認めるようにする

置き場所  pipeline/boundaries/patch_add_koto.py（適用後は消してよい）
実行      python pipeline/boundaries/patch_add_koto.py
何度流しても同じ結果になる（適用済みなら何もしない）

変更点
  1. WARDS に江東区（131083 / 13108）を足す
  2. towns.json に "boundary": [] と書かれた町丁目を「境界なし」として飛ばす
     （今は空リストが偽値のため、既定の規則に落ちてしまう）
  3. key_code が null の町丁目も飛ばす（境界なしの宣言とセットで使う）
"""
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
P = Path("pipeline/boundaries/build_boundary_keys.py")

EDITS = [
    ("江東区をWARDSに追加",
     '''    dict(muni="131091", city5="13109", name="品川区", towns=Path("pipeline/wards/shinagawa/towns.json")),
]''',
     '''    dict(muni="131091", city5="13109", name="品川区", towns=Path("pipeline/wards/shinagawa/towns.json")),
    dict(muni="131083", city5="13108", name="江東区", towns=Path("pipeline/wards/koto/towns.json")),
]'''),
    ("境界なしの町丁目を飛ばす",
     '''        for t in towns:
            kc, name = t.get("key_code"), t.get("area_name", "")
            if not kc or len(kc) != 11 or not kc.startswith(w["city5"]):''',
     '''        for t in towns:
            kc, name = t.get("key_code"), t.get("area_name", "")
            if "boundary" in t and not t["boundary"]:
                # 境界なしと宣言された町丁目（国勢調査より後にできた区域など）
                info.append(f"{w['name']}: 境界なしの町丁目「{name}」{t.get('note') or ''}".rstrip())
                continue
            if not kc or len(kc) != 11 or not kc.startswith(w["city5"]):'''),
    ("primaryの検査からも外す",
     '''        for t in towns:
            if t.get("key_code") and prim[t["key_code"]] != 1:''',
     '''        for t in towns:
            if "boundary" in t and not t["boundary"]:
                continue
            if t.get("key_code") and prim[t["key_code"]] != 1:'''),
]


def main() -> int:
    if not P.exists():
        sys.exit(f"中止: {P} がありません（リポジトリ直下で実行してください）")
    s = P.read_text(encoding="utf-8")
    before = s
    applied, skipped = [], []
    for label, old, new in EDITS:
        if new in s:
            skipped.append(f"{label}（適用済み）")
            continue
        if s.count(old) != 1:
            sys.exit(f"中止: 「{label}」の当て先が {s.count(old)} 件見つかりました。手で確認してください")
        s = s.replace(old, new)
        applied.append(label)
    if s == before:
        print("変更なし（すべて適用済み）")
        return 0
    bak = P.with_suffix(".py.bak")
    bak.write_text(before, encoding="utf-8")
    P.write_text(s, encoding="utf-8")
    compile(s, str(P), "exec")   # 構文チェック
    for a in applied:
        print(f"  適用: {a}")
    for k in skipped:
        print(f"  そのまま: {k}")
    print(f"書き換え: {P}（元は {bak}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())

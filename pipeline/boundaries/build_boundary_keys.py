"""境界ポリゴンとの対応表（area_boundary_keys）と境界属性（boundary_units）の投入SQLを作る

このスクリプトは D1 に接続しない。取得データ（観測値・areas）は書き換えない。

入力
  pipeline/boundaries/estat_r2_ka13_attrs.csv  e-Stat 令和2年 小地域境界（r2ka13）の属性。KEY_CODE単位に集約
  各区の towns.json（key_code / area_name。必要なら boundary の明示指定）
出力 work/boundaries/load/
  00_units.sql / 10_keys.sql / 99_verify.sql / verify.ps1 / run_load.ps1

対応づけの規則（境界の KEY_CODE）
  key_code が11桁で下3桁が 000（丁目なし）→ 先頭8桁＋"0" の9桁（13103012000 → 131030120）
  それ以外 → key_code と同じ11桁
  さらに町丁目名が一致すること（NFKC＋漢数字の丁目を算用数字にそろえて比較）
  towns.json に "boundary": [{"boundary_key", "role", "matched_by", "note"}] があればそれを使う
検証
  - 対応先が境界属性に存在し、同じ区である
  - key_code ごとに primary がちょうど1つ
  - 境界側：その区の町丁・字等（hcode=8101）がすべて primary か merged で参照される
    （水面などは対象外として一覧に出す）
実行: リポジトリ直下で  python pipeline/boundaries/build_boundary_keys.py
"""
from __future__ import annotations

import csv
import json
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
ATTRS = HERE / "estat_r2_ka13_attrs.csv"
OUT = Path("work/boundaries/load")
DB = "tokyo-population"
SOURCE = "estat_r2_ka"
SOURCE_META = dict(
    title="e-Stat 令和2年国勢調査 小地域（町丁・字等）境界データ 東京都 世界測地系緯度経度 Shapefile",
    vintage="2020-10-01", datum="JGD2000", archive="A002005212020DDSWC13.zip",
    file_sha256=json.dumps({
        "dbf": "198aa78419301579c5d6333883ed4fbc793f383d914524f367ce4596a9482e81",
        "shp": "b582065c424508d97f59b65d0b248b4c373e2676f0ccea37a3a6b9a1a86bc397"}),
    license="政府標準利用規約（第2.0版）に準拠（CC BY 4.0 互換）。出典：政府統計の総合窓口(e-Stat)",
    notes="KEY_CODE は丁目あり11桁・丁目なし9桁。hcode 8154 は水面。複数パートは KEY_CODE 単位に集約",
)
WARDS = [
    dict(muni="131032", city5="13103", name="港区", towns=Path("pipeline/wards/minato/towns.json")),
    dict(muni="131199", city5="13119", name="板橋区", towns=Path("pipeline/wards/itabashi/towns.json")),
    dict(muni="131091", city5="13109", name="品川区", towns=Path("pipeline/wards/shinagawa/towns.json")),
    dict(muni="131083", city5="13108", name="江東区", towns=Path("pipeline/wards/koto/towns.json")),
]
HCODE_TOWN = 8101
BATCH = 200
KANSUJI = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def kansuji_to_int(s: str) -> int:
    if s.isdigit():
        return int(s)
    n, cur = 0, 0
    for ch in s:
        if ch == "十":
            n += (cur or 1) * 10
            cur = 0
        else:
            cur = KANSUJI[ch]
    return n + cur


def norm_name(s: str) -> str:
    s = unicodedata.normalize("NFKC", s).strip()
    return re.sub(r"([0-9一二三四五六七八九十]+)丁目$", lambda m: f"{kansuji_to_int(m.group(1))}丁目", s)


def rule_key(key_code: str) -> str:
    return key_code[:8] + "0" if len(key_code) == 11 and key_code.endswith("000") else key_code


def q(v):
    if v is None or v == "":
        return "NULL"
    if isinstance(v, (int, float)):
        return str(v)
    return "'" + str(v).replace("'", "''") + "'"


def inserts(table, cols, rows):
    out = []
    for i in range(0, len(rows), BATCH):
        vals = ",\n".join("(" + ",".join(q(v) for v in r) + ")" for r in rows[i:i + BATCH])
        out.append(f"INSERT OR REPLACE INTO {table} ({', '.join(cols)}) VALUES\n{vals};")
    return out


def main() -> int:
    if not Path("pipeline").is_dir():
        sys.exit("中止: リポジトリ直下で実行してください")
    with ATTRS.open(encoding="utf-8", newline="") as f:
        attrs = {r["boundary_key"]: r for r in csv.DictReader(f)}
    errs, info = [], []
    unit_rows, key_rows = [], []
    counts = {}
    for w in WARDS:
        if not w["towns"].exists():
            errs.append(f"{w['name']}: {w['towns']} がない")
            continue
        doc = json.loads(w["towns"].read_text(encoding="utf-8-sig"))
        towns, excl = doc["towns"], doc.get("exclude_boundaries", {})
        units = {k: a for k, a in attrs.items() if a["city5"] == w["city5"]}
        if not units:
            errs.append(f"{w['name']}: 境界属性に {w['city5']} がない")
            continue
        for k, a in sorted(units.items()):
            unit_rows.append((SOURCE, k, w["muni"], a["s_area"], a["s_name"], int(a["hcode"]),
                              int(a["parts"]), int(a["jinko"]), int(a["setai"]), float(a["area_m2"])))
        rows = []
        for t in towns:
            kc, name = t.get("key_code"), t.get("area_name", "")
            if "boundary" in t and not t["boundary"]:
                # 境界なしと宣言された町丁目（国勢調査より後にできた区域など）
                info.append(f"{w['name']}: 境界なしの町丁目「{name}」{t.get('note') or ''}".rstrip())
                continue
            if not kc or len(kc) != 11 or not kc.startswith(w["city5"]):
                errs.append(f"{w['name']}: key_code が11桁・{w['city5']}始まりでない: {kc} {name}")
                continue
            specs = t.get("boundary") or [dict(boundary_key=rule_key(kc), role="primary",
                                               matched_by="key_rule+name")]
            for s in specs:
                bk = s["boundary_key"]
                a = units.get(bk)
                if not a:
                    errs.append(f"{w['name']}: {kc} {name} の対応先 {bk} が境界にない")
                    continue
                if s["matched_by"] == "key_rule+name" and norm_name(a["s_name"]) != norm_name(name):
                    errs.append(f"{w['name']}: {kc} 名称不一致 データ「{name}」/ 境界「{a['s_name']}」")
                    continue
                rows.append((kc, SOURCE, bk, w["muni"], s["role"], s["matched_by"], s.get("note")))
        prim = Counter(r[0] for r in rows if r[4] == "primary")
        for t in towns:
            if "boundary" in t and not t["boundary"]:
                continue
            if t.get("key_code") and prim[t["key_code"]] != 1:
                errs.append(f"{w['name']}: {t['key_code']} の primary が {prim[t['key_code']]} 件")
        used = Counter(r[2] for r in rows)
        for k, a in units.items():
            if int(a["hcode"]) == HCODE_TOWN and k not in used:
                if k in excl:
                    info.append(f"{w['name']}: 参照しない境界 {k}「{a['s_name']}」（{excl[k]}）")
                else:
                    errs.append(f"{w['name']}: 境界 {k} {a['s_name']} を参照する町丁目がない")
            if used[k] > 1:
                errs.append(f"{w['name']}: 境界 {k} が {used[k]} 回参照されている")
            if int(a["hcode"]) != HCODE_TOWN:
                info.append(f"{w['name']}: 対象外の境界 {k}「{a['s_name']}」hcode={a['hcode']} パート{a['parts']}")
        for k, a in units.items():
            if int(a["parts"]) > 1 and int(a["hcode"]) == HCODE_TOWN:
                info.append(f"{w['name']}: 複数パートの境界 {k} {a['s_name']}（{a['parts']}パート。描画時は KEY_CODE で集約）")
        n9 = sum(len(r[2]) == 9 for r in rows)
        counts[w["muni"]] = dict(primary=sum(prim.values()), merged=sum(r[4] == "merged" for r in rows),
                                 units=len(units), n9=n9)
        info.append(f"{w['name']}: 町丁目 {len(towns)} / primary {counts[w['muni']]['primary']}"
                    f" / merged {counts[w['muni']]['merged']} / 9桁の境界 {n9} / 境界 {len(units)}")
        key_rows += rows

    if errs:
        print("検証エラー（SQL は生成しません）")
        for e in errs:
            print("  " + e)
        return 1

    OUT.mkdir(parents=True, exist_ok=True)
    for p in OUT.glob("*"):
        p.unlink()
    munis = ", ".join(q(w["muni"]) for w in WARDS)
    S = ["-- 境界の版と属性",
         "INSERT OR REPLACE INTO boundary_sources (boundary_source, " + ", ".join(SOURCE_META)
         + ") VALUES (" + q(SOURCE) + ", " + ", ".join(q(v) for v in SOURCE_META.values()) + ");",
         f"DELETE FROM boundary_units WHERE boundary_source = {q(SOURCE)} AND muni_code IN ({munis});"]
    S += inserts("boundary_units", ["boundary_source", "boundary_key", "muni_code", "s_area", "s_name",
                                    "hcode", "parts", "census_pop", "census_hh", "area_m2"], unit_rows)
    (OUT / "00_units.sql").write_text("\n".join(S) + "\n", encoding="utf-8")
    K = [f"DELETE FROM area_boundary_keys WHERE boundary_source = {q(SOURCE)} AND muni_code IN ({munis});"]
    K += inserts("area_boundary_keys", ["key_code", "boundary_source", "boundary_key", "muni_code",
                                        "role", "matched_by", "note"], key_rows)
    (OUT / "10_keys.sql").write_text("\n".join(K) + "\n", encoding="utf-8")

    checks = []
    for w in WARDS:
        c, M = counts[w["muni"]], q(w["muni"])
        base = f"FROM area_boundary_keys WHERE boundary_source = {q(SOURCE)} AND muni_code = {M}"
        tag = w["city5"]
        checks += [
            (f"p{tag}", f"SELECT COUNT(*) {base} AND role = 'primary'", c["primary"]),
            (f"m{tag}", f"SELECT COUNT(*) {base} AND role = 'merged'", c["merged"]),
            (f"u{tag}", f"SELECT COUNT(*) FROM boundary_units WHERE boundary_source = {q(SOURCE)} AND muni_code = {M}", c["units"]),
        ]
    checks += [
        ("no_unit", f"SELECT COUNT(*) FROM area_boundary_keys k LEFT JOIN boundary_units u"
                    f" ON u.boundary_source = k.boundary_source AND u.boundary_key = k.boundary_key"
                    f" WHERE k.boundary_source = {q(SOURCE)} AND u.boundary_key IS NULL", 0),
        ("minato_not_in_areas", f"SELECT COUNT(*) FROM area_boundary_keys k LEFT JOIN areas a ON a.key_code = k.key_code"
                                f" WHERE k.boundary_source = {q(SOURCE)} AND k.muni_code = '131032' AND a.key_code IS NULL", 0),
    ]
    got = ", ".join(f"({s}) AS {n}" for n, s, _ in checks)
    shown = ", ".join(f"CASE WHEN {n} = {e} THEN 'OK ' ELSE 'NG expected {e}: ' END || {n} AS {n}"
                      for n, _, e in checks)
    (OUT / "99_verify.sql").write_text(f"WITH g AS (SELECT {got}) SELECT {shown} FROM g;\n", encoding="utf-8")
    VP = ['$ErrorActionPreference = "Stop"', '[Console]::OutputEncoding = [Text.Encoding]::UTF8',
          f'$sql = (Get-Content "{OUT / "99_verify.sql"}" -Raw -Encoding UTF8).Trim()',
          f'npx wrangler d1 execute {DB} --remote --json --command $sql']
    (OUT / "verify.ps1").write_text("\n".join(VP) + "\n", encoding="utf-8-sig")
    X = ['$ErrorActionPreference = "Stop"', '[Console]::OutputEncoding = [Text.Encoding]::UTF8']
    for f in ["migrations/0009_boundary_keys.sql", str(OUT / "00_units.sql"), str(OUT / "10_keys.sql")]:
        X.append(f'Write-Host "D1: {f}"')
        X.append(f'npx wrangler d1 execute {DB} --remote --file "{f}" -y')
        X.append(f'if ($LASTEXITCODE -ne 0) {{ throw "D1 failed: {f}" }}')
    X += ['Write-Host "D1: 検算"', f'& "{OUT / "verify.ps1"}"']
    (OUT / "run_load.ps1").write_text("\n".join(X) + "\n", encoding="utf-8-sig")

    for s in info:
        print("  " + s)
    print(f"[OK] 生成: {OUT}（境界 {len(unit_rows)} / 対応 {len(key_rows)}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
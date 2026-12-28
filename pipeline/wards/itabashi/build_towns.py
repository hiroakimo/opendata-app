"""板橋区の町丁目対応表 towns.json を作る（地域コード → key_code）

入力
  pipeline/wards/itabashi/estat_r2_towns.csv
      e-Stat 令和2年国勢調査 小地域境界（r2ka13.shp）から板橋区134件の属性を抜き出したもの
  work/itabashi/web/manifest.csv, work/itabashi/web/raw/{sha256}.csv
      区の町丁目別年齢別人口表（全57か月×1歳・5歳）
出力（検証をすべて通過した場合のみ）
  pipeline/wards/itabashi/towns.json

key_code の決め方
  区の「地域コード」と e-Stat の S_AREA（町4桁の上3桁＋丁目2桁）は
    地域コード = int(S_AREA[:3]) * 10 + int(S_AREA[3:])
  の関係にある（例: 541 ↔ 054001 桜川一丁目、30 ↔ 003000 大山東町）。
  key_code は港区・目黒区と同じ11桁（市区町村5桁＋S_AREA 6桁。丁目なしは末尾000）。
  境界ポリゴンの KEY_CODE（丁目なしは9桁）との対応は area_boundary_keys で持つ
  （pipeline/boundaries/build_boundary_keys.py）。ここでは規則で導けない分だけ "boundary" に書く。
  このコード規則と町丁目名の完全一致の「両方」で同じ key_code になることを確認する。
  どちらか一方だけの一致は採用せずエラーにする。

桜川（方針・2026-09 決定）
  原本は 541 行に一丁目＋二丁目の合算値、542 行は全空欄。
  データは原本どおり 541 → 桜川一丁目（key_code 13119054001）。これは変えない。
  地図上で値を描く境界は SAKURAGAWA_TARGET（既定は一丁目）。もう一方は role=merged。
  二丁目に描く場合は SAKURAGAWA_TARGET を "13119054002" に変えて、
  このスクリプトと build_boundary_keys.py を再実行する（観測値の再取り込みは不要）。
  542 は観測値なし（欠測）として excluded に置く。

実行: リポジトリ直下で  python pipeline/wards/itabashi/build_towns.py
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import sys
import unicodedata
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ESTAT = HERE / "estat_r2_towns.csv"
OUT = HERE / "towns.json"
MANIFEST = Path("work/itabashi/web/manifest.csv")
RAW = Path("work/itabashi/web/raw")

MUNI = "131199"
CITY5 = "13119"
N_ESTAT = 134
MERGED_CODE = "541"            # 一丁目＋二丁目の合算行
BLANK_CODE = "542"             # 全空欄行（二丁目）
SAKURAGAWA_1 = "13119054001"
SAKURAGAWA_2 = "13119054002"
SAKURAGAWA_TARGET = SAKURAGAWA_1   # 付け替える場合は SAKURAGAWA_2
BOUNDARY_SOURCE = {
    "name": "e-Stat 令和2年国勢調査 小地域（町丁・字等）境界データ 東京都 世界測地系緯度経度 Shapefile",
    "archive": "A002005212020DDSWC13.zip",
    "file": "r2ka13.shp",
    "dbf_sha256": "198aa78419301579c5d6333883ed4fbc793f383d914524f367ce4596a9482e81",
    "shp_sha256": "b582065c424508d97f59b65d0b248b4c373e2676f0ccea37a3a6b9a1a86bc397",
    "datum": "JGD2000",
}


def nfkc(s: str) -> str:
    return unicodedata.normalize("NFKC", s).strip()


def estat_key(s_area: str) -> str:
    """e-Stat の KEY_CODE。丁目のない町（S_AREA 下3桁が000）は丁目部を持たず9桁になる"""
    return CITY5 + (s_area[:3] + "0" if s_area[3:] == "000" else s_area)


def code_of(s_area: str) -> str:
    return str(int(s_area[:3]) * 10 + int(s_area[3:]))


def ward_areas():
    """全ファイルの (地域コード, 地域名) と、行が全空欄かどうか"""
    with MANIFEST.open(encoding="utf-8-sig", newline="") as f:
        man = list(csv.DictReader(f))
    seen = defaultdict(set)            # code -> {name}
    blank = defaultdict(lambda: [0, 0])  # code -> [空欄の回数, 出現回数]
    per_file = {}
    for m in man:
        b = (RAW / f"{m['sha256']}.csv").read_bytes()
        if hashlib.sha256(b).hexdigest() != m["sha256"]:
            sys.exit(f"中止: raw の sha256 不一致 {m['sha256']}")
        rows = [r for r in csv.reader(io.StringIO(b.decode("cp932"))) if any(c.strip() for c in r)]
        codes = []
        for r in rows[1:]:
            code, name = r[1].strip(), r[5].strip()
            seen[code].add(name)
            blank[code][1] += 1
            if all(not c.strip() for c in r[6:]):
                blank[code][0] += 1
            codes.append(code)
        per_file[(m["series"], m["ref_date"])] = codes
    return man, seen, blank, per_file


def main() -> int:
    if not Path("pipeline").is_dir():
        sys.exit("中止: リポジトリ直下で実行してください")
    if not MANIFEST.exists():
        sys.exit(f"中止: {MANIFEST} がありません")
    with ESTAT.open(encoding="utf-8", newline="") as f:
        estat = list(csv.DictReader(f))
    errs = []
    if len(estat) != N_ESTAT or len({e["key_code"] for e in estat}) != N_ESTAT:
        errs.append(f"estat_r2_towns.csv が {N_ESTAT} 件・重複なしでない")
    bad = [e["key_code"] for e in estat if e["key_code"] != estat_key(e["s_area"])]
    if bad:
        errs.append(f"estat_r2_towns.csv の key_code が S_AREA から導けない: {bad[:5]}")
    by_code = {code_of(e["s_area"]): e for e in estat}
    by_name = {nfkc(e["s_name"]): e for e in estat}
    if len(by_code) != N_ESTAT or len(by_name) != N_ESTAT:
        errs.append("e-Stat 側でコード規則または名称が一意にならない")

    man, seen, blank, per_file = ward_areas()
    print(f"[OK] 区の原本 {len(man)} ファイル / 地域コード {len(seen)} 種類")
    layouts = {tuple(v) for v in per_file.values()}
    if len(layouts) != 1:
        errs.append(f"ファイルによって地域の並びが違う（{len(layouts)} 通り）")

    towns, excluded = [], []
    for code in sorted(seen, key=int):
        names = seen[code]
        if len(names) != 1:
            errs.append(f"地域コード {code} の名称が月によって違う: {sorted(names)}")
            continue
        name = next(iter(names))
        nb, nt = blank[code]
        if code == BLANK_CODE:
            if nb != nt:
                errs.append(f"{code} {name} が全空欄でない月がある（{nt - nb}/{nt}）")
            excluded.append({"area_code": code, "area_name": name,
                             "key_code_estat": by_code.get(code, {}).get("key_code"),
                             "reason": "全月空欄。値は地域コード541（桜川一丁目）に合算されている",
                             "merged_into_area_code": MERGED_CODE})
            continue
        if nb:
            errs.append(f"{code} {name} に全空欄の月がある（{nb}/{nt}）")
        e_code, e_name = by_code.get(code), by_name.get(nfkc(name))
        if not e_code or not e_name or e_code["key_code"] != e_name["key_code"]:
            errs.append(f"{code} {name}: コード規則 {e_code and e_code['key_code']} / "
                        f"名称 {e_name and e_name['key_code']} が一致しない")
            continue
        t = {"area_code": code, "area_name": name, "key_code": CITY5 + e_code["s_area"],
             "estat_name": e_code["s_name"], "estat_key": e_code["key_code"],
             "matched_by": "code_rule+name"}
        if code == MERGED_CODE:
            if e_code["key_code"] != SAKURAGAWA_1:
                errs.append(f"{code} が桜川一丁目（{SAKURAGAWA_1}）に対応しない")
            if SAKURAGAWA_TARGET not in (SAKURAGAWA_1, SAKURAGAWA_2):
                errs.append(f"SAKURAGAWA_TARGET が不正: {SAKURAGAWA_TARGET}")
            other = SAKURAGAWA_2 if SAKURAGAWA_TARGET == SAKURAGAWA_1 else SAKURAGAWA_1
            census = (f"令和2年国勢調査では一丁目 {by_code[MERGED_CODE]['jinko']}人 / "
                      f"二丁目 {by_code[BLANK_CODE]['jinko']}人")
            t["note"] = "原本は桜川一丁目と二丁目の合算値。データは原本どおり一丁目として保持。" + census
            t["boundary"] = [
                dict(boundary_key=SAKURAGAWA_TARGET, role="primary",
                     matched_by="key_rule+name" if SAKURAGAWA_TARGET == SAKURAGAWA_1 else "manual_reassign",
                     note="桜川一・二丁目の合算値を描く"),
                dict(boundary_key=other, role="merged", matched_by="merged_area",
                     note="値は桜川一丁目（地域コード541）の合算値に含まれる"),
            ]
        towns.append(t)

    keys = [t["key_code"] for t in towns]
    if any(len(k) != 11 for k in keys) or len(keys) != len(set(keys)):
        errs.append("key_code が11桁でない、または重複している")
    covered = {t["estat_key"] for t in towns} | {b["boundary_key"] for t in towns for b in t.get("boundary", [])}
    missing = sorted({e["key_code"] for e in estat} - covered)
    if missing:
        errs.append(f"区の原本に対応しない境界ポリゴン: {missing}")
    if errs:
        print("検証エラー（towns.json は書き込みません）")
        for e in errs:
            print("  " + e)
        return 1

    doc = {
        "muni_code": MUNI, "muni_name": "板橋区",
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "key_code_scheme": "市区町村5桁＋S_AREA 6桁の11桁（丁目なしは末尾000）。境界の KEY_CODE は estat_key",
        "area_code_rule": "地域コード = int(S_AREA[:3]) * 10 + int(S_AREA[3:])",
        "boundary_source": BOUNDARY_SOURCE,
        "sakuragawa_target": SAKURAGAWA_TARGET,
        "towns": towns, "excluded": excluded,
    }
    tmp = OUT.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    tmp.replace(OUT)
    s1 = next(t for t in towns if t["area_code"] == MERGED_CODE)
    n9 = sum(len(t["estat_key"]) == 9 for t in towns)
    print(f"[OK] key_code はすべて11桁 / 境界の KEY_CODE が9桁（丁目なし）の町 {n9} 件")
    print(f"[OK] towns {len(towns)} 件 / excluded {len(excluded)} 件 / 境界ポリゴン {N_ESTAT} 件をすべて対応づけ")
    print(f"[OK] 桜川: 地域コード{MERGED_CODE} → key_code {s1['key_code']} / 地図は "
          f"{SAKURAGAWA_TARGET} に描画（{s1['note']}）")
    print(f"[OK] 出力: {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
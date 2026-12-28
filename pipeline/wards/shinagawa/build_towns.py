"""品川区の町丁目対応表 towns.json を作る（町丁字コード → key_code）

置き場所: pipeline/wards/shinagawa/build_towns.py
実行: リポジトリ直下で  python pipeline/wards/shinagawa/build_towns.py

入力
  pipeline/boundaries/estat_r2_ka13_attrs.csv   e-Stat 令和2年 小地域境界（r2ka13）の属性（13109 分を使う）
  work/shinagawa/web1y/check_raw.json           check_raw 済みの町丁目一覧（全105か月で名称・コード不変）
  work/shinagawa/web1y/raw/manifest.json, raw/202010_jinkou.csv  国勢調査との人口比較用
出力（検証をすべて通過した場合のみ）
  pipeline/wards/shinagawa/towns.json

key_code の決め方
  区の町丁字コード（例 60000100 北品川1丁目）と e-Stat の S_AREA の間の計算規則は未確認。
  そのため町丁目名の完全一致（NFKC＋丁目の漢数字→算用数字）で対応づけ、次の「構造」でも裏付ける。
    - 区コードの末尾2桁は 00
    - 丁目番号 = (区コード // 100) % 1000 が、名称の丁目番号・S_AREA 下3桁と一致（丁目なしは 0 / 000）
    - 町部分 = 区コード // 100 − 丁目番号 と S_AREA 上3桁が一対一
  さらに 2020年10月の住基人口と令和2年国勢調査人口の比が極端でないこと。
  key_code は他区と同じ11桁（市区町村5桁＋S_AREA 6桁。丁目なしは末尾000）。
  境界の KEY_CODE（丁目なしは9桁）は estat_key に記録し、build_boundary_keys.py の規則で結ぶ。
"""
from __future__ import annotations

import csv
import hashlib
import json
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE / "towns.json"
ATTRS = Path("pipeline/boundaries/estat_r2_ka13_attrs.csv")
WORK = Path("work/shinagawa/web1y")
CHECK = WORK / "check_raw.json"
RAW = WORK / "raw"
CENSUS_YM = 202010

MUNI = "131091"
CITY5 = "13109"
N_WARD = 130
HCODE_TOWN = 8101
RATIO_ERR = (0.5, 2.0)      # 住基/国調 がこの外で、人口 >= MIN_POP ならエラー
RATIO_WARN = (0.8, 1.25)
MIN_POP = 100
KANSUJI = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
BOUNDARY_SOURCE = {
    "name": "e-Stat 令和2年国勢調査 小地域（町丁・字等）境界データ 東京都 世界測地系緯度経度 Shapefile",
    "archive": "A002005212020DDSWC13.zip",
    "file": "r2ka13.shp",
    "dbf_sha256": "198aa78419301579c5d6333883ed4fbc793f383d914524f367ce4596a9482e81",
    "shp_sha256": "b582065c424508d97f59b65d0b248b4c373e2676f0ccea37a3a6b9a1a86bc397",
    "datum": "JGD2000",
}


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


CHOME_RE = re.compile(r"^(.*?)([0-9一二三四五六七八九十]+)丁目$")


def split_name(s: str) -> tuple[str, int]:
    """NFKC にそろえ、(町名, 丁目番号) に分ける。丁目なしは 0"""
    s = unicodedata.normalize("NFKC", s).strip()
    m = CHOME_RE.match(s)
    return (m.group(1), kansuji_to_int(m.group(2))) if m else (s, 0)


def rule_key(key_code: str) -> str:
    return key_code[:8] + "0" if key_code.endswith("000") else key_code


def ward_pop(ym: int) -> dict[str, int]:
    man = json.loads((RAW / "manifest.json").read_text(encoding="utf-8"))
    p = RAW / f"{ym}_jinkou.csv"
    b = p.read_bytes()
    if hashlib.sha256(b).hexdigest() != man[str(ym)]["sha256"]:
        sys.exit(f"中止: {p} の sha256 が manifest と不一致")
    pop = Counter()
    rows = csv.DictReader(b.decode("utf-8-sig").splitlines())
    for r in rows:
        pop[r["町丁字コード"].strip()] += int(r["人口"])
    return pop


def main() -> int:
    if not Path("pipeline").is_dir():
        sys.exit("中止: リポジトリ直下で実行してください")
    for p in (ATTRS, CHECK):
        if not p.exists():
            sys.exit(f"中止: {p} がありません")
    chk = json.loads(CHECK.read_text(encoding="utf-8"))
    if chk["errors"] or chk["warnings"]:
        sys.exit("中止: check_raw.json に ERROR/WARN が残っています")
    ward = chk["towns"]

    with ATTRS.open(encoding="utf-8", newline="") as f:
        units = [r for r in csv.DictReader(f) if r["city5"] == CITY5]
    estat = [u for u in units if int(u["hcode"]) == HCODE_TOWN]
    others = [u for u in units if int(u["hcode"]) != HCODE_TOWN]

    errs, warns = [], []
    if len(ward) != N_WARD or len({t["code"] for t in ward}) != N_WARD:
        errs.append(f"区の町丁目が {N_WARD} 件・重複なしでない（{len(ward)} 件）")
    for u in units:
        if u["boundary_key"] != rule_key(CITY5 + u["s_area"]):
            errs.append(f"境界 {u['boundary_key']} が S_AREA {u['s_area']} から導けない")

    by_name = defaultdict(list)
    for u in estat:
        by_name[split_name(u["s_name"])].append(u)
    dup = {k: len(v) for k, v in by_name.items() if len(v) > 1}
    if dup:
        errs.append(f"e-Stat 側で名称が一意でない: {dup}")

    pop = ward_pop(CENSUS_YM)
    towns, pairs = [], []
    town_map = defaultdict(set)     # 区の町部分 -> {S_AREA上3桁}
    s3_map = defaultdict(set)       # S_AREA上3桁 -> {区の町部分}
    ratios = []
    for t in sorted(ward, key=lambda t: int(t["code"])):
        code = t["code"]
        name = unicodedata.normalize("NFKC", t["town"] + t["chome"]).strip()
        tn, ch = split_name(name)
        c = int(code)
        if c % 100 != 0:
            errs.append(f"{code} {name}: 区コードの末尾2桁が00でない")
            continue
        c_ch = (c // 100) % 1000
        if c_ch != ch:
            errs.append(f"{code} {name}: 区コードの丁目 {c_ch} と名称の丁目 {ch} が違う")
            continue
        cand = by_name.get((tn, ch), [])
        if len(cand) != 1:
            errs.append(f"{code} {name}: e-Stat に同名の町丁目が {len(cand)} 件")
            continue
        u = cand[0]
        if int(u["s_area"][3:]) != ch:
            errs.append(f"{code} {name}: S_AREA {u['s_area']} の丁目が名称と違う")
            continue
        tp = c // 100 - c_ch
        town_map[tp].add(u["s_area"][:3])
        s3_map[u["s_area"][:3]].add(tp)

        jk, cz = pop.get(code, 0), int(u["jinko"])
        ratio = (jk / cz) if cz else None
        if ratio is not None:
            ratios.append((ratio, code, name, jk, cz))
        if max(jk, cz) >= MIN_POP and (ratio is None or not RATIO_ERR[0] <= ratio <= RATIO_ERR[1]):
            errs.append(f"{code} {name}: 住基{jk} / 国調{cz} が離れすぎ")
        elif ratio is not None and not RATIO_WARN[0] <= ratio <= RATIO_WARN[1]:
            warns.append(f"{code} {name}: 住基{jk} / 国調{cz}（比 {ratio:.2f}）")

        towns.append({"area_code": code, "area_name": name, "district": t["district"],
                      "key_code": CITY5 + u["s_area"], "estat_name": u["s_name"],
                      "estat_key": u["boundary_key"], "matched_by": "name+code_structure"})
        pairs.append((code, u["boundary_key"]))

    for tp, s in town_map.items():
        if len(s) != 1:
            errs.append(f"区コードの町部分 {tp} が複数の S_AREA 町 {sorted(s)} に分かれる")
    for s3, tps in s3_map.items():
        if len(tps) != 1:
            errs.append(f"S_AREA 町 {s3} に区コードの町部分が複数 {sorted(tps)}")

    keys = [t["key_code"] for t in towns]
    if any(len(k) != 11 for k in keys) or len(keys) != len(set(keys)):
        errs.append("key_code が11桁でない、または重複している")
    used = {t["estat_key"] for t in towns}
    unmatched = [u for u in estat if u["boundary_key"] not in used]
    for u in unmatched:
        errs.append(f"区の原本に対応しない境界 {u['boundary_key']} {u['s_name']}"
                    f"（国調 人口{u['jinko']} 世帯{u['setai']}）")

    print(f"[..] 区の町丁目 {len(ward)} / e-Stat 町丁・字等 {len(estat)}（対象外 hcode {len(others)} 件）")
    for u in others:
        print(f"     対象外: {u['boundary_key']} {u['s_name']} hcode={u['hcode']}")
    if ratios:
        rs = sorted(ratios)
        print(f"[..] 住基(2020-10)/国調 の比: 最小 {rs[0][0]:.2f}（{rs[0][2]}） 中央 {rs[len(rs)//2][0]:.2f}"
              f" 最大 {rs[-1][0]:.2f}（{rs[-1][2]}）")
    for w in warns:
        print("  WARN " + w)
    if errs:
        print("検証エラー（towns.json は書き込みません）")
        for e in errs:
            print("  " + e)
        return 1

    doc = {
        "muni_code": MUNI, "muni_name": "品川区",
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "key_code_scheme": "市区町村5桁＋S_AREA 6桁の11桁（丁目なしは末尾000）。境界の KEY_CODE は estat_key",
        "area_code_rule": "計算規則は未確認。名称一致＋丁目番号＝(code//100)%1000＋町部分とS_AREA上3桁の一対一で対応づけ",
        "town_part_to_s_area3": {str(k): next(iter(v)) for k, v in sorted(town_map.items())},
        "boundary_source": BOUNDARY_SOURCE,
        "census_check": {"ym": CENSUS_YM, "ratio_error": RATIO_ERR, "ratio_warn": RATIO_WARN,
                         "warnings": warns},
        "towns": towns, "excluded": [],
    }
    tmp = OUT.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    tmp.replace(OUT)
    n9 = sum(len(t["estat_key"]) == 9 for t in towns)
    print(f"[OK] towns {len(towns)} 件 / 境界 {len(estat)} 件をすべて対応づけ / 丁目なし（9桁）{n9} 件")
    print(f"[OK] 区コードの町部分 {len(town_map)} 種類 ↔ S_AREA 町 {len(s3_map)} 種類（一対一）")
    print(f"[OK] 出力: {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

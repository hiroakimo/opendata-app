"""江東区の大字（159件）と e-Stat 小地域境界を名称で突き合わせ、towns.json を作る

置き場所  pipeline/wards/koto/ckan1y/build_towns.py
前提      parse.py 実行済み（work/koto/ckan1y/parsed/*.csv.gz）
          pipeline/boundaries/estat_r2_ka13_attrs.csv
実行      python pipeline/wards/koto/ckan1y/build_towns.py
出力      pipeline/wards/koto/towns.json        build_boundary_keys.py の入力
                                                （exclude_boundaries もここに書き出す）
          work/koto/ckan1y/towns_report.csv     突き合わせの一覧（未一致もここに出る）

key_code の作り方（既存の規則の逆向き）
  境界が11桁                → key_code はその11桁
  境界が9桁（丁目なし）      → key_code = 先頭8桁 + "000"
名称の比較
  NFKC で正規化し、丁目の漢数字・全角数字を算用数字にそろえる

手で直したいとき
  pipeline/wards/koto/towns_overrides.json に書く
    {"大字コード": {"boundary_key": "131080123", "note": "…"}}   その境界を使う（名称の検査はしない）
    {"大字コード": {"boundary_key": null, "note": "…"}}          境界なしとして扱う
    {"_exclude_boundaries": {"131089990": "…"}}                  対応する町丁目がない境界を認める
"""
from __future__ import annotations

import csv
import gzip
import json
import re
import sys
import unicodedata
from collections import defaultdict
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

PARSED = Path("work/koto/ckan1y/parsed")
ATTRS = Path("pipeline/boundaries/estat_r2_ka13_attrs.csv")
OUT_JSON = Path("pipeline/wards/koto/towns.json")
OVERRIDES = Path("pipeline/wards/koto/towns_overrides.json")
REPORT = Path("work/koto/ckan1y/towns_report.csv")
CITY5, MUNI, HCODE_TOWN = "13108", "131083", 8101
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


def key_code_of(bk: str) -> str:
    return bk[:8] + "000" if len(bk) == 9 else bk


def read_towns():
    """整形済みデータから 大字コード -> {名称: [月]}, 最新月の総数 を取る"""
    files = sorted(PARSED.glob("*.csv.gz"))
    if not files:
        sys.exit(f"中止: {PARSED} に整形済みデータがありません")
    names, pop = defaultdict(lambda: defaultdict(list)), {}
    for i, p in enumerate(files):
        last = i == len(files) - 1
        with gzip.open(p, "rt", encoding="utf-8", newline="") as f:
            for r in csv.DictReader(f):
                if r["level"] != "town":
                    continue
                names[r["oaza_code"]][r["name"]].append(r["ym"])
                if last and r["nationality"] == "total":
                    pop[r["oaza_code"]] = pop.get(r["oaza_code"], 0) + sum(
                        int(r[f"age_{i}"]) for i in range(121))
    return names, pop, files[-1].name.split(".")[0]


def main() -> int:
    if not Path("pipeline").is_dir():
        sys.exit("中止: リポジトリ直下で実行してください")
    if not ATTRS.exists():
        sys.exit(f"中止: {ATTRS} がありません")
    names, pop, last_ym = read_towns()
    with ATTRS.open(encoding="utf-8", newline="") as f:
        units = [r for r in csv.DictReader(f) if r["city5"] == CITY5]
    if not units:
        sys.exit(f"中止: 境界属性に {CITY5} がありません")
    towns_b = [u for u in units if int(u["hcode"]) == HCODE_TOWN]
    by_name = defaultdict(list)
    for u in towns_b:
        by_name[norm_name(u["s_name"])].append(u)
    # 手書きのJSONはBOM付きで保存されることがあるので utf-8-sig で読む
    ov = json.loads(OVERRIDES.read_text(encoding="utf-8-sig")) if OVERRIDES.exists() else {}
    excl = ov.pop("_exclude_boundaries", {})
    by_key = {u["boundary_key"]: u for u in units}

    rows, out, errs, warns = [], [], [], []
    for code in sorted(names, key=lambda c: (int(c) if c.isdigit() else 10**9, c)):
        variants = names[code]
        # 改称に追随するため、最新月に出ている名称を採る
        name = max(variants, key=lambda n: (max(variants[n]), len(variants[n])))
        if len(variants) > 1:
            warns.append(f"大字{code}: 名称が月で違う（最新の「{name}」を採用） " +
                         " / ".join(f"{n}（{min(v)}〜{max(v)}）" for n, v in variants.items()))
        spec = ov.get(code)
        if spec and spec.get("boundary_key") is None:
            out.append({"key_code": None, "area_name": name, "oaza_code": code,
                        "muni_code": MUNI, "boundary": [], "note": spec.get("note")})
            rows.append([code, name, pop.get(code, 0), "", "", "境界なし（手当て）", 0])
            continue
        if spec:
            u = by_key.get(spec["boundary_key"])
            if not u:
                errs.append(f"大字{code} {name}: 手当ての境界 {spec['boundary_key']} が属性にない")
                continue
            matched_by, note = "manual_reassign", spec.get("note")
        else:
            cand = by_name.get(norm_name(name), [])
            if len(cand) != 1:
                errs.append(f"大字{code} {name}: 境界の候補が {len(cand)} 件"
                            + (f"（{', '.join(c['boundary_key'] for c in cand)}）" if cand else ""))
                rows.append([code, name, pop.get(code, 0), "", "", "未一致", len(cand)])
                continue
            u, matched_by, note = cand[0], "key_rule+name", None
        kc = key_code_of(u["boundary_key"])
        entry = {"key_code": kc, "area_name": name, "oaza_code": code, "muni_code": MUNI}
        if matched_by == "manual_reassign":
            entry["boundary"] = [{"boundary_key": u["boundary_key"], "role": "primary",
                                  "matched_by": matched_by, "note": note}]
        out.append(entry)
        rows.append([code, name, pop.get(code, 0), kc, u["boundary_key"], u["s_name"], 1])

    # 境界側から見た取りこぼし
    used = {r[4] for r in rows if r[4]}
    for u in towns_b:
        if u["boundary_key"] in used:
            continue
        desc = (f"境界 {u['boundary_key']}「{u['s_name']}」S_AREA={u['s_area']} "
                f"国勢調査人口 {u['jinko']} 面積 {float(u['area_m2']) / 10000:,.1f}ha")
        if u["boundary_key"] in excl:
            print(f"[INFO] 対応する大字がない境界として認める: {desc}"
                  f"（{excl[u['boundary_key']]}）")
        else:
            errs.append(f"{desc} に対応する大字がない")
    for u in units:
        if int(u["hcode"]) != HCODE_TOWN:
            print(f"[INFO] 対象外の境界 {u['boundary_key']}「{u['s_name']}」hcode={u['hcode']}")
    for k in {k for k in used if sum(1 for r in rows if r[4] == k) > 1}:
        errs.append(f"境界 {k} を複数の大字が参照している")
    for kc in {e["key_code"] for e in out if e["key_code"]}:
        same = [e for e in out if e["key_code"] == kc]
        if len(same) > 1:
            errs.append(f"key_code {kc} が {len(same)} 件と重なる: "
                        + " / ".join(f"{e['area_name']}({e['oaza_code']})" for e in same))

    print(f"大字 {len(names)} / 境界（町丁・字等）{len(towns_b)} / 一致 {len(out)}"
          f" / 最新月 {last_ym}")
    zero = [r for r in rows if r[2] == 0]
    if zero:
        print(f"[INFO] 人口0の町丁目 {len(zero)}件: " +
              ", ".join(f"{r[1]}({r[0]})" for r in zero[:10]))
    for w in warns:
        print(f"[WARN] {w}")
    for e in errs:
        print(f"[ERROR] {e}")

    REPORT.parent.mkdir(parents=True, exist_ok=True)
    with REPORT.open("w", encoding="utf-8-sig", newline="") as f:
        wr = csv.writer(f)
        wr.writerow(["大字コード", "大字名称", f"総数({last_ym})", "key_code", "boundary_key",
                     "境界の名称", "候補数"])
        wr.writerows(rows)
    print(f"書き出し: {REPORT}")
    if errs:
        print("towns.json は作っていません。未一致を towns_overrides.json で手当てしてください")
        return 1
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps({"muni_code": MUNI, "city5": CITY5, "ward": "江東区",
                                    "source": "町丁別・年齢別・男女別人口",
                                    "exclude_boundaries": excl, "towns": out},
                                   ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"書き出し: {OUT_JSON}（町丁目 {len(out)}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())

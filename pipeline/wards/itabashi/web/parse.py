"""板橋区「町丁目別年齢別人口表」（1歳刻み・5歳刻み、月次CSV）パーサー

入力  work/itabashi/web/manifest.csv, raw/{sha256}.csv, links.csv（fetch_raw.py / probe_links.py）
      pipeline/wards/itabashi/towns.json（build_towns.py）
      pipeline/wards/itabashi/exceptions.json
出力  work/itabashi/web/parsed/（検証をすべて通過した場合のみ。途中で失敗したら何も書かない）
      age1.csv / age5.csv / noage.csv / anomalies.csv / files.csv / areas.csv / summary.md

原本の構造（自治体標準オープンデータセット「地域・年齢別人口」形式、cp932）
  固定9列（市区町村コード, 地域コード, …, 調査年月日, 地域名, 総人口, 男性, 女性）
  1歳: 0〜104歳・105歳以上 × 男女（212列）、5歳: 0-4〜80-84歳・85歳以上 × 男女（36列）
  末尾に 世帯数・備考。日本人と外国人の合計。性別不明なし（男+女=総人口）。

検証（1つでも失敗したら出力しない）
  L0 ファイル : 57か月×2系列がそろう / sha256 / ヘッダーが完全一致 / 地域の並びが全ファイル同一
  L1 行       : 非負整数 / 年齢計=男・女 / 男+女=総人口 / 調査年月日=基準日の前日（例外は登録値と一致）
  L2 地域     : 地域コード集合 = towns.json の towns + excluded / 除外行は全空欄・それ以外に空欄なし
  L3 系列間   : 同じ月の 1歳 と 5歳 で 総人口・男女・世帯数が一致 / 1歳を5歳に集計した値が5歳と一致
保存するもの
  age1  : itabashi_1y  男・女の配列（y0-104_105p）。原本に計の年齢別はない
  age5  : itabashi_5y  5歳18区分×男女、合計行（total×男・女・計）。nationality=all
  noage : itabashi_noage  世帯数（1歳刻みの原本から。5歳刻みと一致を確認）
  桜川一丁目（地域コード541）は二丁目との合算値。全観測に anomaly_id を付け、data_anomalies に記録
実行: リポジトリ直下で  python pipeline/wards/itabashi/web/parse.py
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import shutil
import sys
import unicodedata
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path

WEB = Path("work/itabashi/web")
MANIFEST, RAW, LINKS = WEB / "manifest.csv", WEB / "raw", WEB / "links.csv"
OUT = WEB / "parsed"
HERE = Path(__file__).resolve().parent
TOWNS = HERE.parent / "towns.json"
EXCEPTIONS = HERE.parent / "exceptions.json"

MUNI = "131199"
DK1, DK5, DKN = "itabashi_1y", "itabashi_5y", "itabashi_noage"
SCHEME1 = "y0-104_105p"
START, N_MONTHS = (2022, 1), 57
FIXED = ["都道府県コード又は市区町村コード", "地域コード", "都道府県名", "市区町村名",
         "調査年月日", "地域名", "総人口", "男性", "女性"]
TAIL = ["世帯数", "備考"]
AGES1 = [str(a) for a in range(105)] + ["105+"]
LABEL1 = [f"{a}歳" for a in range(105)] + ["105歳以上"]
BINS5 = [(a, a + 4) for a in range(0, 85, 5)]
AGES5 = [f"{lo}-{hi}" for lo, hi in BINS5] + ["85+"]
LABEL5 = [f"{lo}-{hi}歳" for lo, hi in BINS5] + ["85歳以上"]
HEADER = {
    "1歳": FIXED + [f"{l}の{s}" for l in LABEL1 for s in ("男性", "女性")] + TAIL,
    "5歳": FIXED + [f"{l}の{s}" for l in LABEL5 for s in ("男性", "女性")] + TAIL,
}
N_AGE = {"1歳": len(AGES1), "5歳": len(AGES5)}
# data_anomalies の主キーは (anomaly_id, key_code, reference_date) なので系列ごとに別IDにする
MERGED_ID = {DK1: "itabashi-sakuragawa-merged-1y", DK5: "itabashi-sakuragawa-merged-5y",
             DKN: "itabashi-sakuragawa-merged-hh"}
WAREKI = re.compile(r"令和(元|\d+)年(\d+)月(\d+)日")


def nfkc_nospace(s: str) -> str:
    return re.sub(r"\s", "", unicodedata.normalize("NFKC", s))


def parse_survey(v: str):
    v = v.strip()
    m = re.fullmatch(r"(\d{4})/(\d{1,2})/(\d{1,2})", v)
    if m:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3))), "iso"
    m = WAREKI.fullmatch(nfkc_nospace(v))
    if m:
        y = 2018 + (1 if m.group(1) == "元" else int(m.group(1)))
        return date(y, int(m.group(2)), int(m.group(3))), "wareki"
    return None, None


def to_int(v: str):
    v = v.strip()
    if v == "":
        return None
    if not re.fullmatch(r"\d+", v):
        raise ValueError(f"非負整数でない値: {v!r}")
    return int(v)


def month_list():
    y, m = START
    out = []
    for _ in range(N_MONTHS):
        out.append(f"{y:04d}-{m:02d}-01")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def main() -> int:
    for p in (MANIFEST, LINKS, TOWNS):
        if not p.exists():
            sys.exit(f"中止: {p} がありません")
    towns_doc = json.loads(TOWNS.read_text(encoding="utf-8"))
    towns = {t["area_code"]: t for t in towns_doc["towns"]}
    excluded = {x["area_code"]: x for x in towns_doc.get("excluded", [])}
    exc = json.loads(EXCEPTIONS.read_text(encoding="utf-8")).get("web", {}) if EXCEPTIONS.exists() else {}
    date_exc = {(x["series"], x["reference_date"]): x for x in exc.get("survey_date_exceptions", [])}
    used_exc = set()
    with MANIFEST.open(encoding="utf-8-sig", newline="") as f:
        man = {(r["series"], r["ref_date"]): r for r in csv.DictReader(f)}
    with LINKS.open(encoding="utf-8-sig", newline="") as f:
        links = {(r["series"], r["ref_date"]): r for r in csv.DictReader(f) if r["ref_date"]}

    E, W = [], []
    months = month_list()
    for s in ("1歳", "5歳"):
        got = sorted(d for (x, d) in man if x == s)
        if got != months:
            E.append(f"[L0] {s}: 月がそろわない（{len(got)}か月。期待 {months[0]}〜{months[-1]} の{N_MONTHS}か月）")

    data = {}      # (series, ref) -> {code: {"name","base":[t,m,f],"ages":[[m...],[f...]],"hh","note"}}
    order = {}
    notes = Counter()
    for (s, ref), m in sorted(man.items()):
        b = (RAW / f"{m['sha256']}.csv").read_bytes()
        if hashlib.sha256(b).hexdigest() != m["sha256"]:
            E.append(f"[L0] {s} {ref}: raw の sha256 不一致")
            continue
        rows = [r for r in csv.reader(io.StringIO(b.decode("cp932"))) if any(c.strip() for c in r)]
        if rows[0] != HEADER[s]:
            diff = [i for i, (a, b_) in enumerate(zip(rows[0], HEADER[s])) if a != b_][:3]
            E.append(f"[L0] {s} {ref}: ヘッダー不一致（列数 {len(rows[0])}/{len(HEADER[s])}、最初の相違 {diff}）")
            continue
        want = date.fromisoformat(ref) - timedelta(days=1)
        per, codes = {}, []
        for r in rows[1:]:
            if len(r) != len(HEADER[s]):
                E.append(f"[L1] {s} {ref}: 列数 {len(r)} の行がある")
                continue
            code, name = r[1].strip(), r[5].strip()
            codes.append(code)
            if r[0].strip() != MUNI:
                E.append(f"[L1] {s} {ref} {name}: 市区町村コード {r[0]}")
            try:
                nums = [to_int(v) for v in r[6:-1]]
            except ValueError as e:
                E.append(f"[L1] {s} {ref} {name}: {e}")
                continue
            if r[-1].strip():
                notes[r[-1].strip()] += 1
            if all(v is None for v in nums):
                per[code] = {"name": name, "blank": True}
                continue
            if any(v is None for v in nums):
                E.append(f"[L1] {s} {ref} {name}: 一部だけ空欄")
                continue
            sd, kind = parse_survey(r[4])
            if sd != want:
                E.append(f"[L1] {s} {ref} {name}: 調査年月日 {r[4]!r}（期待 {want}）")
            elif kind == "wareki":
                x = date_exc.get((s, ref))
                if not x or nfkc_nospace(x["reported"]) != nfkc_nospace(r[4]):
                    E.append(f"[L1] {s} {ref}: 調査年月日が和暦表記 {r[4]!r}（例外未登録）")
                else:
                    used_exc.add(x["id"])
            n = N_AGE[s]
            t, mm, ff = nums[0:3]
            ages = nums[3:3 + 2 * n]
            am, af = ages[0::2], ages[1::2]
            hh = nums[3 + 2 * n]
            if sum(am) != mm or sum(af) != ff:
                E.append(f"[L1] {s} {ref} {name}: 年齢計≠男女（男 {sum(am)}/{mm} 女 {sum(af)}/{ff}）")
            if mm + ff != t:
                E.append(f"[L1] {s} {ref} {name}: 男+女≠総人口（{mm}+{ff}≠{t}）")
            if code in per:
                E.append(f"[L1] {s} {ref}: 地域コード {code} が重複")
            per[code] = {"name": name, "base": [t, mm, ff], "ages": [am, af], "hh": hh}
        order[(s, ref)] = tuple(codes)
        data[(s, ref)] = per
        # L2 地域
        got_codes = set(per)
        want_codes = set(towns) | set(excluded)
        if got_codes != want_codes:
            E.append(f"[L2] {s} {ref}: 地域コードの集合が towns.json と違う"
                     f"（原本のみ {sorted(got_codes - want_codes)[:5]} / 対応表のみ {sorted(want_codes - got_codes)[:5]}）")
        for code, v in per.items():
            if code in excluded and not v.get("blank"):
                E.append(f"[L2] {s} {ref}: 除外行 {code} {v['name']} に値がある")
            if code in towns and v.get("blank"):
                E.append(f"[L2] {s} {ref}: {code} {v['name']} が全空欄")
            if code in towns and v["name"] != towns[code]["area_name"]:
                E.append(f"[L2] {s} {ref}: {code} の名称 {v['name']} ≠ towns.json {towns[code]['area_name']}")
    if len(set(order.values())) > 1:
        E.append(f"[L0] 地域の並びがファイルによって違う（{len(set(order.values()))}通り）")

    # L3 系列間
    n_cells = 0
    for ref in months:
        a, b = data.get(("1歳", ref)), data.get(("5歳", ref))
        if not a or not b:
            continue
        for code in towns:
            x, y = a.get(code), b.get(code)
            if not x or not y or x.get("blank") or y.get("blank"):
                continue
            if x["base"] != y["base"] or x["hh"] != y["hh"]:
                E.append(f"[L3] {ref} {x['name']}: 総人口・男女・世帯数が1歳と5歳で違う")
            for k in (0, 1):
                agg = [sum(x["ages"][k][lo:hi + 1]) for lo, hi in BINS5] + [sum(x["ages"][k][85:])]
                n_cells += len(agg)
                if agg != y["ages"][k]:
                    E.append(f"[L3] {ref} {x['name']} {'男女'[k]}: 1歳の集計≠5歳")
    for xid in {x["id"] for x in date_exc.values()} - used_exc:
        E.append(f"[例外] {xid} が一度も適用されなかった（登録内容を確認）")
    for note, c in notes.items():
        W.append(f"備考列に値あり: {note!r} × {c}行")

    if E:
        rep = WEB / "parse_errors.md"
        rep.write_text("# 検証エラー（出力は書き込んでいません）\n\n" + "\n".join(f"- {e}" for e in E)
                       + "\n\n## 警告\n\n" + "\n".join(f"- {w}" for w in W) + "\n", encoding="utf-8")
        print(f"検証エラー {len(E)}件。出力は書き込みません → {rep}")
        for e in E[:20]:
            print("  " + e)
        return 1

    # ---- 出力
    merged_code = next((c for c, t in towns.items() if t.get("boundary")), None)
    rows1, rows5, rowsn, anoms, files = [], [], [], [], []
    for ref in months:
        for s, dk in (("1歳", DK1), ("5歳", DK5)):
            m = man[(s, ref)]
            per = data[(s, ref)]
            n_rows = 0
            for code, t in sorted(towns.items(), key=lambda kv: kv[1]["key_code"]):
                v = per[code]
                key = t["key_code"]
                merged = code == merged_code
                if s == "1歳":
                    for sex, arr in (("male", v["ages"][0]), ("female", v["ages"][1])):
                        rows1.append(dict(dataset_key=DK1, key_code=key, muni_code=MUNI, reference_date=ref,
                                          sex=sex, age_scheme=SCHEME1,
                                          ages=json.dumps(arr, separators=(",", ":")), total=sum(arr),
                                          is_derived=0, anomaly_id=MERGED_ID[DK1] if merged else "",
                                          source_sha256=m["sha256"]))
                        n_rows += 1
                    rowsn.append(dict(key_code=key, muni_code=MUNI, reference_date=ref, measure="households",
                                      sex="total", value=v["hh"], is_derived=0,
                                      anomaly_id=MERGED_ID[DKN] if merged else "",
                                      source_sha256=m["sha256"]))
                else:
                    base = dict(dataset_key=DK5, key_code=key, muni_code=MUNI, reference_date=ref,
                                measure="population", nationality="all", is_derived=0,
                                anomaly_id=MERGED_ID[DK5] if merged else "", source_sha256=m["sha256"])
                    for k, sex in ((0, "male"), (1, "female")):
                        for ac, val in zip(AGES5, v["ages"][k]):
                            rows5.append(dict(base, age_class=ac, sex=sex, value=val))
                    for sex, val in zip(("total", "male", "female"), v["base"]):
                        rows5.append(dict(base, age_class="total", sex=sex, value=val))
                    n_rows += 2 * len(AGES5) + 3
                if merged:
                    for d in ((DK1, DKN) if s == "1歳" else (DK5,)):
                        anoms.append(dict(anomaly_id=MERGED_ID[d], dataset_key=d, key_code=key, reference_date=ref,
                                          kind="merged_area", treatment="keep_reported_flag",
                                          reported=json.dumps({"area_code": code, "area_name": v["name"],
                                                               "merged": [x["area_code"] for x in excluded.values()]},
                                                              ensure_ascii=False),
                                          note=t.get("note", ""), source_sha256=m["sha256"]))
            lk = links[(s, ref)]
            files.append(dict(series=s, reference_date=ref, file_name=lk["file_name"], url=lk["url"],
                              link_text=lk["link_text"], file_name_date=lk["file_name_date"],
                              sha256=m["sha256"], bytes=m["bytes"], fetched_at=m["fetched_at"],
                              obs_rows=n_rows))
    areas = [dict(key_code=t["key_code"], muni_code=MUNI, area_code=c, area_name=t["area_name"],
                  first_seen=months[0], last_seen=months[-1])
             for c, t in sorted(towns.items(), key=lambda kv: kv[1]["key_code"])]

    tmp = OUT.with_name(OUT.name + ".tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    for name, rows in (("age1", rows1), ("age5", rows5), ("noage", rowsn), ("anomalies", anoms),
                       ("files", files), ("areas", areas)):
        with open(tmp / f"{name}.csv", "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
    tot = {ref: sum(data[("1歳", ref)][c]["base"][0] for c in towns) for ref in months}
    L = ["# 板橋区 町丁目別年齢別人口表 取込結果\n",
         f"- 期間: {months[0]} 〜 {months[-1]}（{N_MONTHS}か月）/ 原本 {len(files)} ファイル",
         f"- 町丁目 {len(towns)}（除外 {len(excluded)}: " + ", ".join(f"{c} {x['area_name']}" for c, x in excluded.items()) + "）",
         f"- 出力: age1 {len(rows1):,}行 / age5 {len(rows5):,}行 / noage {len(rowsn):,}行 / 例外 {len(anoms)}行",
         f"- 1歳→5歳の照合 {n_cells:,}セル すべて一致",
         f"- 適用した調査年月日の例外: {sorted(used_exc)}",
         f"- 区全体の人口: {months[0]} {tot[months[0]]:,} → {months[-1]} {tot[months[-1]]:,}",
         "\n## 警告\n"] + [f"- {w}" for w in W or ["なし"]]
    (tmp / "summary.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    shutil.rmtree(OUT, ignore_errors=True)
    tmp.rename(OUT)
    print("\n".join(L))
    print(f"[OK] 出力: {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
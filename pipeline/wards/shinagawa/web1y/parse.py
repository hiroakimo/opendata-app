"""品川区「人口-例月表【町丁別、男女別、年齢別】」（1歳刻み、月次CSV）パーサー

入力  work/shinagawa/web1y/links.json, raw/manifest.json, raw/{ym}_jinkou.csv（probe_links.py / fetch_raw.py）
      pipeline/wards/shinagawa/towns.json（build_towns.py）
出力  work/shinagawa/web1y/parsed/（検証をすべて通過した場合のみ。途中で失敗したら何も書かない）
      age1.csv / [age5.csv] / anomalies.csv / files.csv / areas.csv / summary.md
      ※ 世帯数は原本にないので noage.csv は出さない

原本の構造（UTF-8 BOM付き、縦持ち）
  調査年,標準地域コード(13109),町丁字コード,都道府県名,市区町村名,行政区名,大字・町名,字・丁目名,
  最小年齢,最大年齢,人口,男性人口,女性人口,備考
  1丁目あたり 0〜120歳（最小=最大）121行 ＋ 年齢不詳1行（年齢空欄・備考=不詳）
  日本人と外国人の合計。性別不明なし（人口=男+女）。基準日は「各月1日現在」。
  中身に月の情報がないため、対象月はリンク文字列（YYYY年M月1日現在）で決める。

検証（1つでも失敗したら出力しない）
  L0 ファイル : 201801〜の連続した月がそろう / links・manifest と一致 / sha256 / BOM・ヘッダー完全一致
               / 町丁目の並びが全ファイル同一 / 前月と中身が同一でない
  L1 行       : 非負整数 / 人口=男+女 / 調査年=対象年 / 標準地域コード・市区町村名 / 年齢122区分が欠けなく1回ずつ
  L2 地域     : 町丁字コード集合 = towns.json / 名称（町名+丁目名 NFKC）= area_name
  L3 集計     : 配列の和 = 男・女の人口 / 公表値のある月は区全体の人口が一致
保存するもの
  age1 : shinagawa_1y  男・女の配列（y0-120_unk、122要素）。原本に計の年齢別はない（男+女で出る）
  age5 : shinagawa_5y  EMIT_AGE5=True のときだけ。1歳から集計した導出値（is_derived=1）
         区切りは板橋区と同じ 0-4〜80-84・85+、年齢不詳は 85+ に含めず total にのみ含める → 検証で不詳=0 を要求
実行: リポジトリ直下で  python pipeline/wards/shinagawa/web1y/parse.py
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
from pathlib import Path
from urllib.parse import unquote, urlparse

WEB = Path("work/shinagawa/web1y")
LINKS, RAW = WEB / "links.json", WEB / "raw"
MANIFEST = RAW / "manifest.json"
OUT = WEB / "parsed"
HERE = Path(__file__).resolve().parent
TOWNS = HERE.parent / "towns.json"

MUNI, CITY5, MUNI_NAME = "131091", "13109", "品川区"
DK1, DK5 = "shinagawa_1y", "shinagawa_5y"
SCHEME1 = "y0-120_unk"
EMIT_AGE5 = False                 # (B) にするなら True
START = 201801
MAX_AGE = 120
N1 = MAX_AGE + 2                  # 0..120 + 不詳
UNK = N1 - 1
HEADER = ["調査年", "標準地域コード", "町丁字コード", "都道府県名", "市区町村名", "行政区名",
          "大字・町名", "字・丁目名", "最小年齢", "最大年齢", "人口", "男性人口", "女性人口", "備考"]
BINS5 = [(a, a + 4) for a in range(0, 85, 5)]
AGES5 = [f"{lo}-{hi}" for lo, hi in BINS5] + ["85+"]
PUBLISHED = {"2026-09-01": (418666, 205340, 213326)}   # 区の公表値（総数, 男, 女）


def nint(v: str) -> int:
    v = v.strip()
    if not re.fullmatch(r"\d+", v):
        raise ValueError(f"非負整数でない値: {v!r}")
    return int(v)


def month_list(last: int) -> list[int]:
    out, y, m = [], START // 100, START % 100
    while y * 100 + m <= last:
        out.append(y * 100 + m)
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def ref_of(ym: int) -> str:
    return f"{ym // 100:04d}-{ym % 100:02d}-01"


def main() -> int:
    for p in (LINKS, MANIFEST, TOWNS):
        if not p.exists():
            sys.exit(f"中止: {p} がありません")
    towns_doc = json.loads(TOWNS.read_text(encoding="utf-8"))
    towns = {t["area_code"]: t for t in towns_doc["towns"]}
    links = {l["ym"]: l for l in json.loads(LINKS.read_text(encoding="utf-8"))["links"]}
    man = {int(k): v for k, v in json.loads(MANIFEST.read_text(encoding="utf-8")).items()}

    E, W = [], []
    last = max(links) if links else START
    months = month_list(last)
    if sorted(links) != months or sorted(man) != months:
        E.append(f"[L0] 月がそろわない（links {len(links)} / manifest {len(man)} / 期待 {len(months)}か月"
                 f" {START}〜{last}）")
    for ym in months:
        l, m = links.get(ym), man.get(ym)
        if l and m and l["url"] != m["url"]:
            E.append(f"[L0] {ym}: links と manifest の URL が違う")
        if l:
            mt = re.search(r"(\d{4})年(\d{1,2})月1日現在", l["link_text"])
            if not mt or int(mt.group(1)) * 100 + int(mt.group(2)) != ym:
                E.append(f"[L0] {ym}: リンク文字列 {l['link_text']!r} と月が合わない")

    data = {}        # ym -> {code: {"name", "sex": [male[122], female[122]], "base": (t, m, f)}}
    orders, shas = {}, {}
    for ym in months:
        if ym not in man:
            continue
        p = RAW / f"{ym}_jinkou.csv"
        b = p.read_bytes()
        sha = hashlib.sha256(b).hexdigest()
        if sha != man[ym]["sha256"]:
            E.append(f"[L0] {ym}: raw の sha256 が manifest と不一致")
            continue
        shas[ym] = sha
        if not b.startswith(b"\xef\xbb\xbf"):
            E.append(f"[L0] {ym}: BOM がない")
        rows = [r for r in csv.reader(io.StringIO(b.decode("utf-8-sig"), newline=""))
                if any(c.strip() for c in r)]
        if rows[0] != HEADER:
            E.append(f"[L0] {ym}: ヘッダー不一致 {rows[0]}")
            continue
        per, order, n_err = {}, [], 0
        for ln, r in enumerate(rows[1:], start=2):
            def err(msg):
                nonlocal n_err
                n_err += 1
                if n_err <= 5:
                    E.append(f"[L1] {ym} L{ln}: {msg}")
            if len(r) != len(HEADER):
                err(f"列数 {len(r)}")
                continue
            d = dict(zip(HEADER, r))
            if d["調査年"].strip() != str(ym // 100):
                err(f"調査年 {d['調査年']}")
            if d["標準地域コード"].strip() != CITY5 or d["市区町村名"].strip() != MUNI_NAME:
                err(f"市区町村 {d['標準地域コード']} {d['市区町村名']}")
            code = d["町丁字コード"].strip()
            name = unicodedata.normalize("NFKC", d["大字・町名"] + d["字・丁目名"]).strip()
            if code not in per:
                per[code] = {"name": name, "sex": [[None] * N1, [None] * N1], "base": [0, 0, 0]}
                order.append(code)
            v = per[code]
            if name != v["name"]:
                err(f"{code} の名称が行によって違う（{v['name']} / {name}）")
            try:
                t, mm, ff = nint(d["人口"]), nint(d["男性人口"]), nint(d["女性人口"])
            except ValueError as e:
                err(str(e))
                continue
            if t != mm + ff:
                err(f"人口≠男+女（{t}≠{mm}+{ff}）")
            lo, hi, note = d["最小年齢"].strip(), d["最大年齢"].strip(), d["備考"].strip()
            if lo == "" and hi == "":
                if note != "不詳":
                    err(f"年齢空欄で備考 {note!r}")
                idx = UNK
            else:
                try:
                    a, z = nint(lo), nint(hi)
                except ValueError as e:
                    err(str(e))
                    continue
                if a != z or a > MAX_AGE or note:
                    err(f"年齢 {lo}-{hi} 備考 {note!r}")
                    continue
                idx = a
            if v["sex"][0][idx] is not None:
                err(f"{code} の年齢区分 {idx} が重複")
                continue
            v["sex"][0][idx], v["sex"][1][idx] = mm, ff
            for i, x in enumerate((t, mm, ff)):
                v["base"][i] += x
        if n_err > 5:
            E.append(f"[L1] {ym}: ほかに {n_err - 5} 件")
        for code, v in per.items():
            miss = [i for i, x in enumerate(v["sex"][0]) if x is None]
            if miss:
                E.append(f"[L1] {ym} {code} {v['name']}: 年齢区分の欠け {miss[:5]}")
        # L2
        got, want = set(per), set(towns)
        if got != want:
            E.append(f"[L2] {ym}: 町丁字コードの集合が towns.json と違う"
                     f"（原本のみ {sorted(got - want)[:5]} / 対応表のみ {sorted(want - got)[:5]}）")
        for code in got & want:
            if per[code]["name"] != towns[code]["area_name"]:
                E.append(f"[L2] {ym} {code}: 名称 {per[code]['name']} ≠ towns.json {towns[code]['area_name']}")
        orders[ym] = tuple(order)
        data[ym] = per

    if len(set(orders.values())) > 1:
        E.append(f"[L0] 町丁目の並びがファイルによって違う（{len(set(orders.values()))}通り）")
    for a, b in zip(months, months[1:]):
        if a in shas and shas.get(a) == shas.get(b):
            E.append(f"[L0] {a} と {b} の中身が同一")

    # L3
    unk_total = 0
    for ym, per in data.items():
        for code, v in per.items():
            if None in v["sex"][0]:
                continue
            if sum(v["sex"][0]) != v["base"][1] or sum(v["sex"][1]) != v["base"][2]:
                E.append(f"[L3] {ym} {code}: 配列の和 ≠ 男・女の人口")
            unk_total += v["sex"][0][UNK] + v["sex"][1][UNK]
        ref = ref_of(ym)
        if ref in PUBLISHED:
            tot = tuple(sum(v["base"][i] for v in per.values()) for i in range(3))
            if tot != PUBLISHED[ref]:
                E.append(f"[L3] {ref}: 区全体 {tot} ≠ 公表値 {PUBLISHED[ref]}")
    if unk_total:
        W.append(f"年齢不詳が全期間で延べ {unk_total} 人")
        if EMIT_AGE5:
            E.append("[L3] 年齢不詳があるため、5歳階級の導出方法（不詳の扱い）を決める必要がある")

    if E:
        rep = WEB / "parse_errors.md"
        rep.write_text("# 検証エラー（出力は書き込んでいません）\n\n" + "\n".join(f"- {e}" for e in E)
                       + "\n\n## 警告\n\n" + "\n".join(f"- {w}" for w in W) + "\n", encoding="utf-8")
        print(f"検証エラー {len(E)}件。出力は書き込みません → {rep}")
        for e in E[:20]:
            print("  " + e)
        return 1

    # ---- 出力
    rows1, rows5, files = [], [], []
    anoms: list[dict] = []
    for ym in months:
        ref, sha, per = ref_of(ym), shas[ym], data[ym]
        n_rows = 0
        for code, t in sorted(towns.items(), key=lambda kv: kv[1]["key_code"]):
            v, key = per[code], t["key_code"]
            for k, sex in ((0, "male"), (1, "female")):
                arr = v["sex"][k]
                rows1.append(dict(dataset_key=DK1, key_code=key, muni_code=MUNI, reference_date=ref,
                                  sex=sex, age_scheme=SCHEME1,
                                  ages=json.dumps(arr, separators=(",", ":")), total=sum(arr),
                                  is_derived=0, anomaly_id="", source_sha256=sha))
                n_rows += 1
            if EMIT_AGE5:
                base = dict(dataset_key=DK5, key_code=key, muni_code=MUNI, reference_date=ref,
                            measure="population", nationality="all", is_derived=1,
                            anomaly_id="", source_sha256=sha)
                for k, sex in ((0, "male"), (1, "female")):
                    arr = v["sex"][k]
                    agg = [sum(arr[lo:hi + 1]) for lo, hi in BINS5] + [sum(arr[85:MAX_AGE + 1])]
                    for ac, val in zip(AGES5, agg):
                        rows5.append(dict(base, age_class=ac, sex=sex, value=val))
                for sex, val in zip(("total", "male", "female"), v["base"]):
                    rows5.append(dict(base, age_class="total", sex=sex, value=val))
        l, m = links[ym], man[ym]
        fname = unquote(urlparse(l["url"]).path).rsplit("/", 1)[-1]
        mt = re.match(r"(\d{4})(\d{2})", fname)
        files.append(dict(series="1歳", reference_date=ref, file_name=fname, url=l["url"],
                          link_text=l["link_text"],
                          file_name_date=f"{mt.group(1)}-{mt.group(2)}-01" if mt else "",
                          sha256=sha, bytes=m["bytes"], fetched_at=m["fetched_at"], obs_rows=n_rows))
    areas = [dict(key_code=t["key_code"], muni_code=MUNI, area_code=c, area_name=t["area_name"],
                  first_seen=ref_of(months[0]), last_seen=ref_of(months[-1]))
             for c, t in sorted(towns.items(), key=lambda kv: kv[1]["key_code"])]
    n_fn = sum(1 for f in files if f["file_name_date"] != f["reference_date"])

    tmp = OUT.with_name(OUT.name + ".tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    outputs = [("age1", rows1, list(rows1[0])), ("files", files, list(files[0])),
               ("areas", areas, list(areas[0])),
               ("anomalies", anoms, ["anomaly_id", "dataset_key", "key_code", "reference_date", "kind",
                                     "treatment", "reported", "note", "source_sha256"])]
    if EMIT_AGE5:
        outputs.append(("age5", rows5, list(rows5[0])))
    for name, rows, cols in outputs:
        with open(tmp / f"{name}.csv", "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=cols)
            w.writeheader()
            w.writerows(rows)
    tot = {ym: sum(v["base"][0] for v in data[ym].values()) for ym in (months[0], months[-1])}
    L = ["# 品川区 人口-例月表【町丁別、男女別、年齢別】 取込結果\n",
         f"- 期間: {ref_of(months[0])} 〜 {ref_of(months[-1])}（{len(months)}か月）/ 原本 {len(files)} ファイル",
         f"- 町丁目 {len(towns)}（除外なし）/ age_scheme {SCHEME1}（{N1}要素）",
         f"- 出力: age1 {len(rows1):,}行" + (f" / age5（導出）{len(rows5):,}行" if EMIT_AGE5 else " / age5 なし")
         + " / 世帯数なし（原本にない）",
         "- 公表値との照合: " + (", ".join(f"{k} 一致" for k in PUBLISHED if int(k[:4] + k[5:7]) in data)
                                 or "対象月なし"),
         f"- ファイル名の年月と対象月が違う: {n_fn} 件（リンク文字列で決定）",
         f"- 区全体の人口: {ref_of(months[0])} {tot[months[0]]:,} → {ref_of(months[-1])} {tot[months[-1]]:,}",
         "\n## 警告\n"] + [f"- {w}" for w in W or ["なし"]]
    (tmp / "summary.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    shutil.rmtree(OUT, ignore_errors=True)
    tmp.rename(OUT)
    print("\n".join(L))
    print(f"[OK] 出力: {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

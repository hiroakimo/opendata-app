"""品川区 原本CSV（raw/{ym}_jinkou.csv）を全件検査する。DBには何も書かない。

置き場所（案）: pipeline/wards/shinagawa/web1y/check_raw.py
実行: python pipeline/wards/shinagawa/web1y/check_raw.py
出力: work/shinagawa/web1y/check_raw.json   （月ごとの要約・町丁目の一覧と増減）
終了コード: ERROR が1件でもあれば 1

ERROR（取り込み不可）
  文字コード/ヘッダー/列数、標準地域コード・市区町村名、年齢欄、数値、人口≠男+女、
  町丁目ごとの年齢の欠け・重複、コード↔名称の食い違い（月内・月間）、
  manifest の sha256 不一致、前月と中身が完全に同じ
WARN（要確認）
  調査年が対象月の年と違う、BOM の有無が月によって違う、町丁目の増減、公表値との不一致
"""
import csv
import hashlib
import io
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

BASE = Path("work/shinagawa/web1y")
RAW = BASE / "raw"
OUT = BASE / "check_raw.json"
HEADER = ["調査年", "標準地域コード", "町丁字コード", "都道府県名", "市区町村名", "行政区名",
          "大字・町名", "字・丁目名", "最小年齢", "最大年齢", "人口", "男性人口", "女性人口", "備考"]
AGES = set(range(0, 121))
MUNI_CODES = {"13109", "131091"}   # 実データは検査数字なしの 13109
MUNI_NAME = "品川区"
MAX_PER_FILE = 10
# 区の公表値（統計トップ「今月の世帯と人口」）。分かった月を足していく
PUBLISHED = {202609: (418666, 205340, 213326)}
MAX_SHOW = 10


def to_int(s):
    s = s.strip()
    if not s or not s.lstrip("-").isdigit():
        raise ValueError(s)
    return int(s)


def check_file(ym, path, errors, warns):
    n_err = [0]

    def err(msg):
        n_err[0] += 1
        if n_err[0] <= MAX_PER_FILE:
            errors.append(f"{ym}: {msg}")

    b = path.read_bytes()
    bom = b.startswith(b"\xef\xbb\xbf")
    try:
        text = b.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        err(f"UTF-8 で読めない ({e})")
        return None

    rows = list(csv.reader(io.StringIO(text, newline="")))
    if not rows or rows[0] != HEADER:
        err(f"ヘッダー不一致: {rows[0] if rows else '(空)'}")
        return None

    years = Counter()
    muni = Counter()
    towns = {}                       # code -> (町名, 丁目名, 行政区名)
    ages = defaultdict(Counter)      # code -> Counter(age or 'unk')
    tot = [0, 0, 0]
    unk = [0, 0, 0]
    shown = 0
    for ln, r in enumerate(rows[1:], start=2):
        if not any(c.strip() for c in r):
            continue
        if len(r) != len(HEADER):
            err(f"L{ln} 列数 {len(r)}")
            continue
        d = dict(zip(HEADER, r))
        years[d["調査年"]] += 1
        muni[(d["標準地域コード"], d["市区町村名"])] += 1
        code = d["町丁字コード"].strip()
        if not code.isdigit():
            err(f"L{ln} 町丁字コード '{code}'")
            continue
        name = (d["大字・町名"], d["字・丁目名"], d["行政区名"])
        if towns.setdefault(code, name) != name:
            err(f"L{ln} コード{code} の名称が月内で不一致 {towns[code]} / {name}")
        try:
            pop, m, f = to_int(d["人口"]), to_int(d["男性人口"]), to_int(d["女性人口"])
        except ValueError as e:
            err(f"L{ln} 数値でない '{e}'")
            continue
        if min(pop, m, f) < 0 or pop != m + f:
            if shown < MAX_SHOW:
                err(f"L{ln} 人口{pop}≠男{m}+女{f} または負")
            shown += 1
        lo, hi, note = d["最小年齢"].strip(), d["最大年齢"].strip(), d["備考"].strip()
        if lo == "" and hi == "":
            if note != "不詳":
                err(f"L{ln} 年齢空欄なのに備考 '{note}'")
            key = "unk"
            for i, v in enumerate((pop, m, f)):
                unk[i] += v
        else:
            try:
                a, z = to_int(lo), to_int(hi)
            except ValueError:
                err(f"L{ln} 年齢 '{lo}'-'{hi}'")
                continue
            if a != z or a not in AGES:
                err(f"L{ln} 年齢 {a}-{z}（1歳刻み0〜120以外）")
            if note:
                warns.append(f"{ym}: L{ln} 備考 '{note}'")
            key = a
        ages[code][key] += 1
        for i, v in enumerate((pop, m, f)):
            tot[i] += v

    bad_muni = {k: v for k, v in muni.items() if k[0] not in MUNI_CODES or k[1] != MUNI_NAME}
    if bad_muni:
        n_err[0] += 1
        errors.append(f"{ym}: 市区町村が想定外 {bad_muni}")
    if shown > MAX_SHOW:
        err(f"人口≠男+女 などが他に {shown - MAX_SHOW} 行")

    expect = AGES | {"unk"}
    for code, c in ages.items():
        missing = expect - set(c)
        dup = [k for k, v in c.items() if v > 1]
        if missing or dup:
            err(f"{code}{towns[code][0]}{towns[code][1]} 欠け{sorted(map(str, missing))[:5]} 重複{dup[:5]}")

    if set(years) != {str(ym // 100)}:
        warns.append(f"{ym}: 調査年 {dict(years)}（対象年 {ym // 100}）")

    pub = PUBLISHED.get(ym)
    if pub and tuple(tot) != pub:
        warns.append(f"{ym}: 合計{tuple(tot)} ≠ 公表値{pub}")

    if n_err[0] > MAX_PER_FILE:
        errors.append(f"{ym}: ほかに ERROR {n_err[0] - MAX_PER_FILE} 件（表示省略）")

    return {"bom": bom, "muni_codes": sorted({k[0] for k in muni}), "rows": len(rows) - 1, "towns": towns, "total": tot,
            "unknown_age": unk, "sha256": hashlib.sha256(b).hexdigest(),
            "published_match": (tuple(tot) == pub) if pub else None}


def main():
    manifest = json.loads((RAW / "manifest.json").read_text(encoding="utf-8"))
    files = sorted(RAW.glob("*_jinkou.csv"))
    errors, warns = [], []
    months = {}
    for p in files:
        ym = int(p.name[:6])
        res = check_file(ym, p, errors, warns)
        if res is None:
            continue
        rec = manifest.get(str(ym))
        if not rec or rec["sha256"] != res["sha256"]:
            errors.append(f"{ym}: manifest の sha256 と不一致")
        months[ym] = res

    if len(files) != len(manifest):
        errors.append(f"ファイル数 {len(files)} ≠ manifest {len(manifest)}")

    # 月をまたいだ確認
    names_all = {}
    bom_set = Counter(r["bom"] for r in months.values())
    code_set = Counter(tuple(r["muni_codes"]) for r in months.values())
    if len(code_set) > 1:
        warns.append(f"標準地域コードの形が混在 {dict((','.join(k), v) for k, v in code_set.items())}")
    if len(bom_set) > 1:
        warns.append(f"BOM の有無が混在 {dict(bom_set)}")
    changes = []
    prev = None
    by_sha = defaultdict(list)
    for ym in sorted(months):
        r = months[ym]
        by_sha[r["sha256"]].append(ym)
        for code, nm in r["towns"].items():
            if names_all.setdefault(code, nm) != nm:
                errors.append(f"{ym}: コード{code} の名称が変化 {names_all[code]} → {nm}")
        if prev:
            pc, cc = set(months[prev]["towns"]), set(r["towns"])
            if pc != cc:
                ch = {"ym": ym, "added": sorted(cc - pc), "removed": sorted(pc - cc)}
                changes.append(ch)
                warns.append(f"{ym}: 町丁目 +{len(ch['added'])} -{len(ch['removed'])}")
        prev = ym
    for sha, yms in by_sha.items():
        if len(yms) > 1:
            errors.append(f"中身が完全に同じ月: {yms}")

    all_codes = sorted(names_all, key=lambda c: (len(c), c))
    report = {
        "files": len(files),
        "range": [min(months), max(months)] if months else None,
        "errors": errors,
        "warnings": warns,
        "town_count_by_month": {ym: len(r["towns"]) for ym, r in sorted(months.items())},
        "town_changes": changes,
        "towns": [{"code": c, "town": names_all[c][0], "chome": names_all[c][1],
                   "district": names_all[c][2],
                   "months": sum(1 for r in months.values() if c in r["towns"])}
                  for c in all_codes],
        "months": {ym: {k: r[k] for k in ("rows", "bom", "muni_codes", "total", "unknown_age", "published_match")}
                   for ym, r in sorted(months.items())},
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")

    counts = Counter(len(r["towns"]) for r in months.values())
    print(f"files={len(files)} range={report['range']} towns(全期間)={len(all_codes)} "
          f"町丁目数/月={dict(counts)}")
    print(f"rows/月={dict(Counter(r['rows'] for r in months.values()))}  "
          f"標準地域コード={dict(Counter(','.join(r['muni_codes']) for r in months.values()))}  "
          f"BOM={dict(Counter(r['bom'] for r in months.values()))}")
    for ym in (min(months), max(months)) if months else ():
        t = months[ym]["total"]
        print(f"  {ym} 合計 {t[0]:,}（男{t[1]:,} 女{t[2]:,}） 不詳 {months[ym]['unknown_age'][0]}")
    for ym, r in months.items():
        if r["published_match"] is not None:
            print(f"  {ym} 公表値との一致: {r['published_match']}")
    print(f"ERROR={len(errors)} WARN={len(warns)}")
    for e in errors[:30]:
        print("  ERROR", e)
    for w in warns[:30]:
        print("  WARN ", w)
    if len(errors) > 30 or len(warns) > 30:
        print(f"  （全件は {OUT}）")
    print(f"-> {OUT}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())

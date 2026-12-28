"""江東区の原本を、街区と町丁目の2階層に整形する（DB投入はまだ行わない）

置き場所  pipeline/wards/koto/ckan1y/parse.py
前提      fetch_raw.py 実行済み（work/koto/ckan1y/manifest.json、HOLDなし）
実行      python pipeline/wards/koto/ckan1y/parse.py [--only 2026-09] [--no-japanese]
出力      work/koto/ckan1y/parsed/{ym}.csv.gz  街区行（原本値）と町丁目行（街区の合計）
          work/koto/ckan1y/parsed/summary.json 月ごとの合計・単位数・異常
          work/koto/ckan1y/exceptions.json     数値でないセルの一覧（原本値のまま記録）

出力の列
  ym, ref_date, level(block/town), oaza_code, hon, name,
  nationality(total/foreign/japanese), sex(male/female),
  is_derived, is_anomaly, note, age_0 … age_120

方針
  街区   原本の値をそのまま入れる（total と foreign）
  町丁目 街区を足し上げた値（is_derived=1）。本番0も街区の一つとして足す
  日本人 total − foreign（is_derived=1）。--no-japanese で作らない
  数値でないセルは補正せず、そのセルを0として扱い、その行と町丁目行に異常フラグと原本値を残す
検証（失敗したら書き込まない）
  基準日が1ファイル1種類・列数一定・年齢121列
  街区の合計＝町丁目の合計＝区の合計（男女・国籍ごと）
  foreign ≤ total（超えたら異常フラグ）
  japanese ＝ total − foreign（要素ごと）
"""
import argparse, csv, gzip, io, json, sys
from collections import defaultdict
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

BASE = Path("work/koto/ckan1y")
MAN, RAW, OUT = BASE / "manifest.json", BASE / "raw", BASE / "parsed"
NAGES = 121
FIXED = ["基準日", "人口", "男女", "大字コード", "本番", "大字名称"]
NAT = {"総人口": "total", "外国人人口": "foreign"}
SEX = {"男": "male", "女": "female"}
COLS = (["ym", "ref_date", "level", "oaza_code", "hon", "name", "nationality", "sex",
         "is_derived", "is_anomaly", "note"] + [f"age_{i}" for i in range(NAGES)])


def load(m, enc):
    b = (RAW / f"{m['adopted_sha256']}.csv").read_bytes()
    t = b.decode("utf-8-sig" if enc.startswith("utf-8") else "cp932")
    return list(csv.reader(io.StringIO(t)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only")
    ap.add_argument("--no-japanese", action="store_true")
    args = ap.parse_args()
    if not MAN.exists():
        sys.exit(f"中止: {MAN} がありません")
    man = json.loads(MAN.read_text(encoding="utf-8"))
    enc_of = {f["sha256"]: f["encoding"] for f in man["files"]}
    months = [m for m in man["months"] if not args.only or m["ym"] == args.only]
    if any(m["adopted_role"] == "HOLD" for m in months):
        sys.exit("中止: 採用が決まっていない月があります")

    OUT.mkdir(parents=True, exist_ok=True)
    errors, exceptions, summary = [], [], []

    for m in months:
        ym = m["ym"]
        rows = load(m, enc_of[m["adopted_sha256"]])
        head, body = rows[0], [r for r in rows[1:] if r]
        if head[:6] != FIXED or len(head) != 6 + NAGES:
            errors.append(f"{ym}: ヘッダが想定と違う（列{len(head)}）")
            continue
        refs = {r[0] for r in body}
        if len(refs) != 1:
            errors.append(f"{ym}: 基準日が複数 {sorted(refs)}")
            continue
        ref = refs.pop()

        blocks = defaultdict(dict)      # (code, hon) -> (nat, sex) -> [値]
        names, flags, notes = {}, defaultdict(int), defaultdict(list)
        for r in body:
            if len(r) != len(head):
                errors.append(f"{ym}: 列数が合わない行 {r[3]}-{r[4]}")
                continue
            nat, sex = NAT.get(r[1]), SEX.get(r[2])
            if not nat or not sex:
                errors.append(f"{ym}: 未知の区分 {r[1]}/{r[2]}")
                continue
            key = (r[3].strip(), r[4].strip())
            names[key] = r[5]
            vals, bad = [], []
            for i, v in enumerate(r[6:]):
                s = v.strip()
                try:
                    n = int(s)
                    if n < 0:
                        raise ValueError
                except ValueError:
                    bad.append(f"age_{i}={s!r}")
                    n = 0
                vals.append(n)
            if bad:
                flags[key] = 1
                notes[key] += bad
                exceptions.append({"ym": ym, "oaza_code": key[0], "hon": key[1], "name": r[5],
                                   "nationality": nat, "sex": sex, "cells": bad,
                                   "raw_line": ",".join(r)[:500]})
            if (nat, sex) in blocks[key]:
                errors.append(f"{ym}: 重複 {key} {nat}/{sex}")
            blocks[key][(nat, sex)] = vals

        combos = [(n, s) for n in ("total", "foreign") for s in ("male", "female")]
        for key, v in blocks.items():
            miss = [c for c in combos if c not in v]
            if miss:
                errors.append(f"{ym}: {key} に {miss} が無い")
                for c in miss:
                    v[c] = [0] * NAGES
                    flags[key] = 1
                    notes[key].append(f"missing:{c[0]}/{c[1]}")

        # 外国人 ≤ 総数
        for key, v in blocks.items():
            over = sum(1 for a, b in zip(v[("total", "male")], v[("foreign", "male")]) if b > a)
            over += sum(1 for a, b in zip(v[("total", "female")], v[("foreign", "female")]) if b > a)
            if over:
                flags[key] = 1
                notes[key].append(f"foreign>total:{over}cell")

        # 日本人
        if not args.no_japanese:
            for key, v in blocks.items():
                for sex in ("male", "female"):
                    v[("japanese", sex)] = [a - b for a, b in
                                            zip(v[("total", sex)], v[("foreign", sex)])]
        nats = ("total", "foreign") if args.no_japanese else ("total", "foreign", "japanese")

        # 町丁目に集約
        towns = defaultdict(lambda: defaultdict(lambda: [0] * NAGES))
        tflag, tnote, tname = defaultdict(int), defaultdict(list), {}
        for (code, hon), v in blocks.items():
            tname[code] = names[(code, hon)]
            if flags[(code, hon)]:
                tflag[code] = 1
                tnote[code].append(f"本番{hon}")
            for combo, vals in v.items():
                t = towns[code][combo]
                for i, x in enumerate(vals):
                    t[i] += x

        # 検証：街区合計＝町丁目合計
        for nat in nats:
            for sex in ("male", "female"):
                a = sum(sum(v[(nat, sex)]) for v in blocks.values())
                b = sum(sum(v[(nat, sex)]) for v in towns.values())
                if a != b:
                    errors.append(f"{ym}: 集約が合わない {nat}/{sex} 街区{a} 町丁目{b}")
        # 検証：japanese = total - foreign
        if not args.no_japanese:
            for code, v in towns.items():
                for sex in ("male", "female"):
                    if v[("japanese", sex)] != [a - b for a, b in
                                                zip(v[("total", sex)], v[("foreign", sex)])]:
                        errors.append(f"{ym}: 日本人の導出が合わない 大字{code}/{sex}")

        if errors:
            continue

        out = OUT / f"{ym}.csv.gz"
        n = 0
        with gzip.open(out, "wt", encoding="utf-8", newline="") as fp:
            w = csv.writer(fp)
            w.writerow(COLS)
            def sk(x):
                return (int(x) if x.isdigit() else 10**9, x)

            for (code, hon) in sorted(blocks, key=lambda k: (sk(k[0]), sk(k[1]))):
                v = blocks[(code, hon)]
                for nat in nats:
                    for sex in ("male", "female"):
                        w.writerow([ym, ref, "block", code, hon, names[(code, hon)], nat, sex,
                                    1 if nat == "japanese" else 0, flags[(code, hon)],
                                    ";".join(notes[(code, hon)])] + v[(nat, sex)])
                        n += 1
            for code in sorted(towns, key=sk):
                v = towns[code]
                for nat in nats:
                    for sex in ("male", "female"):
                        w.writerow([ym, ref, "town", code, "", tname[code], nat, sex,
                                    1, tflag[code], ";".join(tnote[code])] + v[(nat, sex)])
                        n += 1

        tot = {f"{nat}_{sex}": sum(sum(v[(nat, sex)]) for v in towns.values())
               for nat in nats for sex in ("male", "female")}
        summary.append({"ym": ym, "ref_date": ref, "blocks": len(blocks), "towns": len(towns),
                        "rows": n, "anomaly_blocks": sum(flags.values()), "totals": tot,
                        "file": str(out)})
        print(f"{ym} {ref}  街区{len(blocks):>5}  町丁目{len(towns):>4}  行{n:>6}  "
              f"総数{tot['total_male'] + tot['total_female']:>7,}  "
              f"外国人{tot['foreign_male'] + tot['foreign_female']:>6,}  "
              f"異常{sum(flags.values())}")

    for e in errors:
        print(f"[ERROR] {e}")
    if errors:
        sys.exit("中止: 検証に失敗したため書き出していない月があります")

    (BASE / "exceptions.json").write_text(json.dumps(exceptions, ensure_ascii=False, indent=2),
                                          encoding="utf-8")
    (OUT / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2),
                                      encoding="utf-8")
    if exceptions:
        print(f"\n[WARN] 数値でないセル {len(exceptions)}行（exceptions.json）")
        for x in exceptions[:5]:
            print(f"  {x['ym']} 大字{x['oaza_code']} 本番{x['hon']} {x['name']} "
                  f"{x['nationality']}/{x['sex']} {x['cells']}")
    print(f"\n書き出し: {OUT}  {len(summary)}か月")


if __name__ == "__main__":
    main()

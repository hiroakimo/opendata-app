"""江東区の採用原本（manifest.json の months）を検査する（書き込みは work/ のみ）

置き場所  pipeline/wards/koto/ckan1y/check_raw.py
前提      fetch_raw.py 実行済み（HOLD なし）
実行      python pipeline/wards/koto/ckan1y/check_raw.py
出力      work/koto/ckan1y/check_raw.json   月ごとの検査結果と全体の要約
          work/koto/ckan1y/units.csv        大字コード×本番ごとの名称と出現期間
確かめること
  ERROR  文字コードが読めない／列数の不揃い／年齢セルが非負整数でない／基準日が1ファイル1種類でない
         ／ヘッダが月で違う／1単位が4行（人口区分×男女）でない
  WARN   基準日が対象月の1日でない／外国人＞総人口のセル／同じコードで名称が月により違う
  INFO   本番の分布、本番=0 が同じ大字コードの他の本番の合計になっているか、単位の増減
"""
import csv, io, json, sys
from collections import Counter, defaultdict
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

BASE = Path("work/koto/ckan1y")
MAN, RAW = BASE / "manifest.json", BASE / "raw"
OUT_JSON, OUT_UNITS = BASE / "check_raw.json", BASE / "units.csv"
FIXED = ["基準日", "人口", "男女", "大字コード", "本番", "大字名称"]
ALLOW_REF = {"2024-04": "2024-03-30"}   # 原本どおりの基準日として認める


def decode(b, enc):
    if enc == "utf-8-sig":
        return b.decode("utf-8-sig")
    return b.decode("utf-8" if enc == "utf-8" else "cp932")


def main():
    if not MAN.exists():
        sys.exit(f"中止: {MAN} がありません")
    man = json.loads(MAN.read_text(encoding="utf-8"))
    by_sha = {f["sha256"]: f for f in man["files"]}
    months = man["months"]
    hold = [m["ym"] for m in months if m["adopted_role"] == "HOLD"]
    if hold:
        sys.exit(f"中止: 採用が決まっていない月があります {hold}")

    errors, warns, results = [], [], []
    headers = {}
    unit_names = defaultdict(lambda: defaultdict(list))   # (code, hon) -> name -> [ym]
    unit_months = {}
    combos_all = Counter()

    for m in months:
        ym, sha = m["ym"], m["adopted_sha256"]
        f = by_sha[sha]
        enc = f.get("encoding") or "utf-8-sig"
        path = RAW / f"{sha}.csv"
        try:
            text = decode(path.read_bytes(), enc)
        except UnicodeDecodeError as e:
            errors.append(f"{ym}: 文字コード {enc} で読めない {e}")
            continue
        rows = list(csv.reader(io.StringIO(text)))
        head, body = rows[0], [r for r in rows[1:] if r]
        headers[ym] = head
        if head[:6] != FIXED:
            errors.append(f"{ym}: 先頭6列が想定と違う {head[:6]}")
            continue
        ages = head[6:]
        nc = len(head)
        bad_len = sum(1 for r in body if len(r) != nc)
        if bad_len:
            errors.append(f"{ym}: 列数が合わない行 {bad_len}")
        refs = Counter(r[0] for r in body)
        pops = Counter(r[1] for r in body)
        sexes = Counter(r[2] for r in body)
        hons = Counter()
        bad_cell = 0
        units = defaultdict(dict)
        for r in body:
            if len(r) != nc:
                continue
            key = (r[3].strip(), r[4].strip())
            try:
                vals = [int(v) for v in r[6:]]
                if any(v < 0 for v in vals):
                    raise ValueError
            except ValueError:
                bad_cell += 1
                continue
            combo = (r[1], r[2])
            if combo in units[key]:
                errors.append(f"{ym}: 重複 {key} {combo}")
            units[key][combo] = vals
            unit_names[key][r[5]].append(ym)
        if bad_cell:
            errors.append(f"{ym}: 非負整数でないセルを含む行 {bad_cell}")
        if len(refs) != 1:
            errors.append(f"{ym}: 基準日が複数 {dict(refs)}")
        ref = next(iter(refs)) if refs else None
        if ref and not (ref == f"{ym}-01" or ALLOW_REF.get(ym) == ref):
            warns.append(f"{ym}: 基準日 {ref}")
        elif ref and ref != f"{ym}-01":
            warns.append(f"{ym}: 基準日 {ref}（原本どおり認める）")

        combos = Counter(frozenset(v) for v in units.values())
        combos_all.update(combos)
        not4 = [k for k, v in units.items() if len(v) != 4]
        if not4:
            errors.append(f"{ym}: 4行そろわない単位 {len(not4)} 例 {not4[:3]}")

        # 外国人 <= 総人口
        pop_labels = sorted(pops)
        tot = next((p for p in pop_labels if "総" in p), None)
        fo = next((p for p in pop_labels if "外国" in p), None)
        over = 0
        if tot and fo:
            for v in units.values():
                for s in sexes:
                    a, b = v.get((tot, s)), v.get((fo, s))
                    if a and b:
                        over += sum(1 for x, y in zip(a, b) if y > x)
        if over:
            warns.append(f"{ym}: 外国人＞総人口のセル {over}")

        # 本番の構造
        for k in units:
            hons[k[1]] += 1
        by_code = defaultdict(dict)
        for (code, hon), v in units.items():
            by_code[code][hon] = v
        zero_is_sum = zero_not_sum = only_zero = no_zero = 0
        for code, hv in by_code.items():
            if "0" not in hv:
                no_zero += 1
                continue
            others = {h: v for h, v in hv.items() if h != "0"}
            if not others:
                only_zero += 1
                continue
            ok = True
            for combo, z in hv["0"].items():
                s = [sum(x) for x in zip(*(o[combo] for o in others.values() if combo in o))]
                if s != z:
                    ok = False
                    break
            zero_is_sum += ok
            zero_not_sum += (not ok)

        unit_months[ym] = set(units)
        total_by_combo = {}
        for combo in (next(iter(units.values())) if units else {}):
            total_by_combo[" ".join(combo)] = sum(sum(v[combo]) for v in units.values() if combo in v)
        results.append({
            "ym": ym, "ref_date": ref, "encoding": enc, "rows": len(body), "units": len(units),
            "codes": len(by_code), "age_cols": len(ages), "age_first": ages[0] if ages else None,
            "age_last": ages[-3:], "pop_labels": dict(pops), "sex_labels": dict(sexes),
            "hon_top": hons.most_common(8), "hon_values": len(hons),
            "codes_zero_is_sum": zero_is_sum, "codes_zero_not_sum": zero_not_sum,
            "codes_only_zero": only_zero, "codes_without_zero": no_zero,
            "sum_all_units": total_by_combo})

    # ヘッダの一致
    hs = Counter(tuple(h) for h in headers.values())
    if len(hs) > 1:
        errors.append(f"ヘッダが{len(hs)}種類: " + "; ".join(
            f"{[y for y, h in headers.items() if tuple(h) == k][:3]}… 列{len(k)}" for k in hs))
    # 名称のゆれ
    name_var = {k: v for k, v in unit_names.items() if len(v) > 1}
    for k, v in list(name_var.items())[:20]:
        warns.append(f"名称が月で違う {k}: " + " / ".join(f"{n}({min(y)}〜{max(y)})" for n, y in v.items()))
    if len(name_var) > 20:
        warns.append(f"名称が月で違う単位 ほか {len(name_var) - 20}件")
    # 単位の増減
    changes = []
    yms = [m["ym"] for m in months if m["ym"] in unit_months]
    for a, b in zip(yms, yms[1:]):
        add, rem = unit_months[b] - unit_months[a], unit_months[a] - unit_months[b]
        if add or rem:
            changes.append({"from": a, "to": b, "added": sorted(add), "removed": sorted(rem)})

    # 表示
    if results:
        h0 = headers[results[0]["ym"]]
        print(f"ヘッダ（{len(h0)}列）: {', '.join(h0[:8])} … {', '.join(h0[-4:])}")
        r0 = results[0]
        print(f"人口区分 {r0['pop_labels']}  男女 {r0['sex_labels']}  組合せ {len(combos_all)}種類")
    print("\n月       基準日      文字コード  行      単位   大字  本番種類  0=合計  0≠合計  0のみ  0なし")
    for r in results:
        print(f"{r['ym']}  {r['ref_date']}  {r['encoding']:<10}  {r['rows']:>6}  {r['units']:>5}  "
              f"{r['codes']:>4}  {r['hon_values']:>8}  {r['codes_zero_is_sum']:>6}  "
              f"{r['codes_zero_not_sum']:>6}  {r['codes_only_zero']:>5}  {r['codes_without_zero']:>5}")
    if results:
        print(f"\n本番の上位（{results[-1]['ym']}）: {results[-1]['hon_top']}")
        print(f"区全体の合計（{results[-1]['ym']}、全単位を単純合計）: {results[-1]['sum_all_units']}")
    for c in changes:
        print(f"[INFO] 単位の増減 {c['from']}→{c['to']}: 追加 {c['added'][:5]} 削除 {c['removed'][:5]}")
    for w in warns:
        print(f"[WARN] {w}")
    for e in errors:
        print(f"[ERROR] {e}")

    # 例：本番=0 と他の本番を持つ大字を3つ
    if results:
        last = months[-1]
        f = by_sha[last["adopted_sha256"]]
        text = decode((RAW / f"{last['adopted_sha256']}.csv").read_bytes(), f["encoding"])
        rows = list(csv.reader(io.StringIO(text)))[1:]
        hon_by_code = defaultdict(set)
        for r in rows:
            if r:
                hon_by_code[r[3]].add(r[4])
        ex = [c for c, h in hon_by_code.items() if len(h) > 1][:3]
        print("\n例（本番が複数ある大字、最新月の先頭4行ずつ、年齢は先頭3列と合計）")
        for c in ex:
            for r in [r for r in rows if r and r[3] == c][:4 * 3]:
                print(f"  {r[3]} 本番{r[4]:>4} {r[5]} {r[1]} {r[2]}  {r[6:9]} 計{sum(map(int, r[6:]))}")

    BASE.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps({"results": results, "changes": changes, "warn": warns,
                                    "error": errors}, ensure_ascii=False, indent=2), encoding="utf-8")
    with OUT_UNITS.open("w", encoding="utf-8-sig", newline="") as fp:
        wr = csv.writer(fp)
        wr.writerow(["大字コード", "本番", "大字名称", "最初の月", "最後の月", "月数"])
        for (code, hon), names in sorted(unit_names.items(), key=lambda x: (int(x[0][0] or 0), int(x[0][1] or 0))):
            for n, ys in names.items():
                wr.writerow([code, hon, n, min(ys), max(ys), len(ys)])
    print(f"\n書き出し: {OUT_JSON} / {OUT_UNITS}")
    if errors:
        sys.exit(1)
    print("[OK] ERROR なし")


if __name__ == "__main__":
    main()

"""e-Stat 令和2年 小地域境界（r2ka13）の属性CSVを、東京都の全区市町村分で作り直す。

置き場所: pipeline/boundaries/build_estat_attrs.py
実行: リポジトリ直下で
  python pipeline/boundaries/build_estat_attrs.py <A002005212020DDSWC13.zip または r2ka13.dbf のパス>
入力: r2ka13.dbf（zip の中でもよい。sha256 を確認）
      pipeline/boundaries/estat_r2_ka13_attrs.csv（今の版。正解データとして使う）
出力（検証をすべて通過した場合のみ）
  pipeline/boundaries/estat_r2_ka13_attrs.csv を全区市町村分で置き換え
  旧版は work/boundaries/estat_r2_ka13_attrs.prev.csv に退避

元の作成スクリプトが不明なため、複数パートの KEY_CODE での集約方法（人口・世帯・面積を
合計するか、最大パートの値か など）を候補の中から選ぶ。今の CSV の全行を
完全に再現できる方法が一つに決まらなければ中止する。
"""
from __future__ import annotations

import csv
import hashlib
import io
import shutil
import struct
import sys
import zipfile
from collections import defaultdict
from pathlib import Path

ATTRS = Path("pipeline/boundaries/estat_r2_ka13_attrs.csv")
PREV = Path("work/boundaries/estat_r2_ka13_attrs.prev.csv")
DBF_NAME = "r2ka13.dbf"
DBF_SHA256 = "198aa78419301579c5d6333883ed4fbc793f383d914524f367ce4596a9482e81"
COLS = ["boundary_key", "city5", "s_area", "s_name", "hcode", "parts", "jinko", "setai", "area_m2"]
AREA_TOL = 0.0501   # m²。今の CSV は AREA 合計を小数第1位に丸めた値


def load_dbf_bytes(p: Path) -> bytes:
    if p.suffix.lower() == ".zip":
        with zipfile.ZipFile(p) as z:
            names = [n for n in z.namelist() if n.lower().endswith("/" + DBF_NAME) or n.lower() == DBF_NAME]
            if len(names) != 1:
                sys.exit(f"中止: zip 内に {DBF_NAME} が1つではない: {names}")
            b = z.read(names[0])
    else:
        b = p.read_bytes()
    h = hashlib.sha256(b).hexdigest()
    if h != DBF_SHA256:
        sys.exit(f"中止: dbf の sha256 が既知の値と違う（{h}）")
    return b


def read_dbf(b: bytes) -> list[dict]:
    n, hlen, rlen = struct.unpack("<IHH", b[4:12])
    fields, pos = [], 32
    while b[pos] != 0x0D:
        name = b[pos:pos + 11].split(b"\0")[0].decode("ascii")
        fields.append((name, chr(b[pos + 11]), b[pos + 16]))
        pos += 32
    rows = []
    for i in range(n):
        rec = b[hlen + i * rlen: hlen + (i + 1) * rlen]
        if rec[:1] == b"*":
            continue
        off, r = 1, {}
        for name, typ, ln in fields:
            r[name] = rec[off:off + ln].decode("cp932").strip()
            off += ln
        rows.append(r)
    return rows


def num(s: str) -> float:
    return float(s) if s else 0.0


AGG = {
    "sum": lambda ps, k: sum(num(p[k]) for p in ps),
    "max_part": lambda ps, k: num(max(ps, key=lambda p: num(p["AREA"]))[k]),
    "flag_M": lambda ps, k: num(next((p for p in ps if p.get("AREA_MAX_F") == "M"), ps[0])[k]),
    "first": lambda ps, k: num(ps[0][k]),
    "max_value": lambda ps, k: max(num(p[k]) for p in ps),
}


def diagnose_area(parts, old):
    print("  面積の診断（今の CSV との差）:")
    for name, fn in AGG.items():
        ab, rel = 0.0, 0.0
        for k, o in old.items():
            if k not in parts:
                continue
            v, ov = fn(parts[k], "AREA"), float(o["area_m2"])
            ab = max(ab, abs(v - ov))
            rel = max(rel, abs(v - ov) / ov if ov else 0.0)
        print(f"    {name:10s} 最大差 {ab:,.4f} m² / 最大比 {rel:.2e}")
    for k in list(old)[:3] + [k for k in old if len(parts.get(k, [])) > 1][:2]:
        o = old[k]
        ps = parts.get(k, [])
        print(f"    {k} {o['s_name']}: CSV={o['area_m2']} / AREA各パート="
              f"{[p['AREA'] for p in ps]}")


def main() -> int:
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    if not Path("pipeline").is_dir():
        sys.exit("中止: リポジトリ直下で実行してください")
    src = Path(sys.argv[1])
    recs = read_dbf(load_dbf_bytes(src))
    need = {"KEY_CODE", "PREF", "CITY", "S_AREA", "S_NAME", "HCODE", "AREA", "JINKO", "SETAI"}
    miss = need - set(recs[0])
    if miss:
        sys.exit(f"中止: dbf に列がない {sorted(miss)}（ある列: {sorted(recs[0])}）")

    with ATTRS.open(encoding="utf-8", newline="") as f:
        rd = csv.DictReader(f)
        header = rd.fieldnames
        old = {r["boundary_key"]: r for r in rd}
    if header != COLS:
        sys.exit(f"中止: 今の CSV の列が想定と違う {header}")

    parts = defaultdict(list)
    skipped = []
    for r in recs:
        k = r["KEY_CODE"]
        if len(k) not in (9, 11) or not k.startswith(r["PREF"] + r["CITY"]):
            skipped.append(r)
            continue
        parts[k].append(r)
    if skipped:
        print(f"[..] KEY_CODE が不正なレコードを除外 {len(skipped)} 件:")
        for r in skipped[:10]:
            print(f"     KEY_CODE='{r['KEY_CODE']}' {r['PREF']}{r['CITY']} {r['S_AREA']} "
                  f"'{r['S_NAME']}' hcode={r['HCODE']} JINKO={r['JINKO']}")
        bad_old = [r for r in skipped if r["PREF"] + r["CITY"] in {o["city5"] for o in old.values()}]
        if bad_old:
            errs_pre = [f"除外レコードに既存区のものがある: {len(bad_old)} 件"]
        else:
            errs_pre = []
    else:
        errs_pre = []
    errs = list(errs_pre)
    base = {}
    for k, ps in parts.items():
        vals = {c: {p[c] for p in ps} for c in ("PREF", "CITY", "S_AREA", "S_NAME", "HCODE")}
        bad = {c: v for c, v in vals.items() if len(v) != 1}
        if bad:
            errs.append(f"{k}: パート間で属性が違う {bad}")
            continue
        base[k] = {c: next(iter(v)) for c, v in vals.items()}

    multi = [k for k in old if len(parts.get(k, [])) > 1]
    print(f"[..] dbf {len(recs)} レコード / KEY_CODE {len(parts)} / 今の CSV {len(old)} 行"
          f"（うち複数パート {len(multi)}）")

    def pick(field, compare):
        ok = [name for name, fn in AGG.items()
              if all(k in parts and compare(fn(parts[k], field), old[k]) for k in old)]
        vals = {}
        for name in ok:
            vals.setdefault(tuple(fn_v for fn_v in
                                  (round(AGG[name](parts[k], field), 3) for k in sorted(parts))), []).append(name)
        return ok, vals

    choice = {}
    for field, col, cmp in (
        ("JINKO", "jinko", lambda v, o: int(round(v)) == int(o["jinko"])),
        ("SETAI", "setai", lambda v, o: int(round(v)) == int(o["setai"])),
        ("AREA", "area_m2", lambda v, o: abs(v - float(o["area_m2"])) <= AREA_TOL),
    ):
        ok, groups = pick(field, cmp)
        sum_grp = next((g for g in groups.values() if "sum" in g), [])
        if not ok:
            errs.append(f"{col}: 今の CSV を再現できる集約方法がない")
            if field == "AREA":
                diagnose_area(parts, old)
        elif len(groups) > 1 and field != "AREA" and "max_value" in sum_grp:
            choice[col] = "sum"
            diff = [k for k in sorted(parts) if len(parts[k]) > 1
                    and AGG["sum"](parts[k], field) != AGG["max_part"](parts[k], field)]
            print(f"[OK] {col}: 合計（全キーで 合計＝パート最大値 なので重複記録なし）")
            print(f"     面積最大パート以外に値があるキー {len(diff)} 件: "
                  + ", ".join(f"{k}{base.get(k, {}).get('S_NAME', '')}" for k in diff[:8]))
        elif len(groups) > 1:
            errs.append(f"{col}: 今の CSV は再現できるが、他区で結果が変わる方法が複数ある "
                        f"{list(groups.values())}")
        else:
            choice[col] = ok[0]
            print(f"[OK] {col}: 集約方法 {ok}（全区で同じ結果）")
    if errs:
        print("検証エラー（CSV は書き換えません）")
        for e in errs[:30]:
            print("  " + e)
        return 1

    out = []
    for k in sorted(parts):
        b, ps = base[k], parts[k]
        out.append({
            "boundary_key": k, "city5": b["PREF"] + b["CITY"], "s_area": b["S_AREA"],
            "s_name": b["S_NAME"], "hcode": str(int(num(b["HCODE"]))), "parts": str(len(ps)),
            "jinko": str(int(round(AGG[choice["jinko"]](ps, "JINKO")))),
            "setai": str(int(round(AGG[choice["setai"]](ps, "SETAI")))),
            "area_m2": None,
        })
        out[-1]["_area"] = AGG[choice["area_m2"]](ps, "AREA")

    new = {r["boundary_key"]: r for r in out}
    for k, o in old.items():
        n = new.get(k)
        if not n:
            errs.append(f"{k}: 新しい CSV にない")
            continue
        for c in COLS:
            if c == "area_m2":
                if abs(n["_area"] - float(o[c])) > AREA_TOL:
                    errs.append(f"{k} area_m2: {o[c]} → {n['_area']}")
                n[c] = o[c]          # 既存行は文字列ごとそのまま
            elif n[c] != o[c]:
                errs.append(f"{k} {c}: {o[c]} → {n[c]}")
    if errs:
        print("検証エラー（既存行が再現できない。CSV は書き換えません）")
        for e in errs[:30]:
            print("  " + e)
        return 1
    for r in out:
        if r["area_m2"] is None:
            r["area_m2"] = repr(round(r["_area"], 1))
        del r["_area"]

    PREV.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ATTRS, PREV)
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=COLS, lineterminator="\n")
    w.writeheader()
    w.writerows(out)
    tmp = ATTRS.with_suffix(".csv.tmp")
    tmp.write_text(buf.getvalue(), encoding="utf-8")
    tmp.replace(ATTRS)

    cities = defaultdict(lambda: [0, 0])
    for r in out:
        cities[r["city5"]][0] += 1
        cities[r["city5"]][1] += r["hcode"] == "8101"
    print(f"[OK] 既存 {len(old)} 行を完全に再現")
    print(f"[OK] 出力 {len(out)} 行 / 区市町村 {len(cities)}（旧版は {PREV}）")
    for c in ("13103", "13109", "13110", "13119"):
        if c in cities:
            print(f"     {c}: {cities[c][0]} 行（うち町丁・字等 {cities[c][1]}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())

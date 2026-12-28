# patch_itabashi_check.ps1
# 板橋区 町丁目別年齢別人口表：取得済み原本の点検（読み取りのみ・再取得なし）
# 実行: リポジトリ直下（opendata-app）で  powershell -ExecutionPolicy Bypass -File .\patch_itabashi_check.ps1
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$env:PYTHONIOENCODING = 'utf-8'

# --- 適用前チェック ---
if (-not (Test-Path .\pipeline -PathType Container)) { throw '[NG] リポジトリ直下で実行してください（pipeline\ がありません）' }
if (-not (Test-Path .\work\itabashi\web\manifest.csv)) { throw '[NG] work\itabashi\web\manifest.csv がありません（先に patch_itabashi_fetch.ps1 を実行）' }
$nRaw = (Get-ChildItem .\work\itabashi\web\raw -Filter *.csv).Count
Write-Host "[OK] 適用前チェック: manifest あり / raw $nRaw 件"

$dir  = 'pipeline\wards\itabashi\web'
$path = Join-Path $dir 'check_raw.py'
if (Test-Path $path) { Write-Host "[INFO] 既存の $path を上書きします（冪等）" }

$code = @'
"""板橋区 町丁目別年齢別人口表：取得済み原本の点検（読み取りのみ・再取得なし）

入力: work/itabashi/web/manifest.csv, work/itabashi/web/raw/{sha256}.csv
出力: work/itabashi/web/check_summary.txt, work/itabashi/web/check_detail.csv
終了コード: 0=問題なし / 3=要確認の差異あり / 1,2=実行エラー
実行: リポジトリ直下で  python pipeline/wards/itabashi/web/check_raw.py
"""
from __future__ import annotations

import csv
import hashlib
import io
import re
import sys
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path

BASE = Path("work/itabashi/web")
MANIFEST = BASE / "manifest.csv"
RAW = BASE / "raw"
SUMMARY = BASE / "check_summary.txt"
DETAIL = BASE / "check_detail.csv"
FIXED = ["都道府県コード又は市区町村コード", "地域コード", "都道府県名", "市区町村名",
         "調査年月日", "地域名", "総人口", "男性", "女性"]
RE_AGE1 = re.compile(r"^(\d+)歳(以上)?の(男性|女性)$")
RE_BIN = re.compile(r"^(\d+)-(\d+)歳の(男性|女性)$")
RE_PLUS = re.compile(r"^(\d+)歳以上の(男性|女性)$")
SEX = {"男性": "M", "女性": "F"}

details: list[dict] = []


def note(kind, series, ref, area, msg):
    details.append({"kind": kind, "series": series, "ref_date": ref, "area": area, "detail": msg})


def to_int(v: str):
    v = v.strip().replace(",", "")
    if v == "":
        return None
    if v in ("-", "－", "―"):
        return 0
    return int(v)


def parse_header(header: list[str], series: str):
    """年齢列 {(lo, hi|None, sex): idx}, その他列 [(idx, name)] を返す"""
    ages, extra, bad = {}, [], []
    if header[:9] != FIXED:
        bad.append(f"固定9列が想定と違う: {header[:9]}")
    for i, h in enumerate(header[9:], start=9):
        h = h.strip()
        if series == "1歳" and (m := RE_AGE1.match(h)):
            a = int(m.group(1))
            ages[(a, None if m.group(2) else a, SEX[m.group(3)])] = i
        elif series == "5歳" and (m := RE_BIN.match(h)):
            ages[(int(m.group(1)), int(m.group(2)), SEX[m.group(3)])] = i
        elif series == "5歳" and (m := RE_PLUS.match(h)):
            ages[(int(m.group(1)), None, SEX[m.group(2)])] = i
        else:
            extra.append((i, h))
    return ages, extra, bad


def classes_ok(ages) -> str:
    """区分が0歳から隙間なく「◯歳以上」まで続くか"""
    msgs = []
    for sx in "MF":
        ks = sorted((lo, hi) for lo, hi, s in ages if s == sx)
        expect = 0
        for lo, hi in ks:
            if lo != expect:
                msgs.append(f"{sx}: {expect}歳の後が{lo}歳から（隙間/重複）")
            if hi is None:
                if (lo, hi) != ks[-1]:
                    msgs.append(f"{sx}: 以上区分が末尾でない")
                break
            expect = hi + 1
        else:
            msgs.append(f"{sx}: 「以上」区分がない")
    return "; ".join(msgs)


def load(sha: str):
    b = (RAW / f"{sha}.csv").read_bytes()
    if hashlib.sha256(b).hexdigest() != sha:
        raise IOError(f"raw の sha256 不一致: {sha}")
    try:
        text = b.decode("cp932")
    except UnicodeDecodeError:
        text = b.decode("utf-8-sig")
    rows = [r for r in csv.reader(io.StringIO(text)) if any(c.strip() for c in r)]
    return rows[0], rows[1:]


def main() -> int:
    if not Path("pipeline").is_dir():
        print("[NG] リポジトリ直下で実行してください")
        return 2
    if not MANIFEST.exists():
        print(f"[NG] {MANIFEST} がありません（先に fetch_raw.py）")
        return 2
    with MANIFEST.open(encoding="utf-8-sig", newline="") as f:
        man = sorted(csv.DictReader(f), key=lambda r: (r["series"], r["ref_date"]))
    print(f"[OK] manifest {len(man)} 件")

    L: list[str] = []
    headers = defaultdict(Counter)
    data = {}          # (series, ref) -> {area_key: {"base":..., "ages":{...}, "extra":{...}}}
    classes = {}       # series -> ages dict（最初のもの）
    extras_name = {}
    stats = Counter()

    for m in man:
        s, ref = m["series"], m["ref_date"]
        header, body = load(m["sha256"])
        headers[s][tuple(header)] += 1
        ages, extra, bad = parse_header(header, s)
        for b in bad:
            note("ヘッダー", s, ref, "", b)
        if s not in classes:
            classes[s] = ages
            extras_name[s] = extra
            c = classes_ok(ages)
            if c:
                note("年齢区分", s, ref, "", c)
        ref_d = date.fromisoformat(ref)
        expect_survey = ref_d - timedelta(days=1)
        per = {}
        surveys = Counter()
        for r in body:
            r = r + [""] * (len(header) - len(r))
            code, name = r[1].strip(), r[5].strip()
            key = (code, name)
            if key in per:
                note("重複行", s, ref, name, f"地域コード{code}")
            try:
                base = {k: to_int(r[i]) for i, k in ((6, "total"), (7, "M"), (8, "F"))}
                av = {k: to_int(r[i]) for k, i in ages.items()}
            except ValueError as e:
                note("数値でない値", s, ref, name, str(e))
                continue
            ex = {h: r[i].strip() for i, h in extra}
            surveys[r[4].strip()] += 1
            per[key] = {"base": base, "ages": av, "extra": ex}
            nums = list(base.values()) + list(av.values())
            if all(v is None for v in nums):
                stats[f"{s}:空欄行"] += 1
                per[key]["blank"] = True
                continue
            if any(v is None for v in nums):
                note("一部空欄", s, ref, name, f"{sum(v is None for v in nums)}セル")
                continue
            stats[f"{s}:行"] += 1
            for sx in "MF":
                sm = sum(v for (lo, hi, x), v in av.items() if x == sx)
                if sm != base[sx]:
                    note("年齢計≠男女計", s, ref, name, f"{sx}: 年齢計{sm} / 列{base[sx]}")
            if base["M"] + base["F"] != base["total"]:
                note("男+女≠総人口", s, ref, name, f"{base['M']}+{base['F']}≠{base['total']}")
        # 調査年月日
        for sv, n in surveys.items():
            try:
                y, mo, d = (int(x) for x in re.split(r"[/\-.]", sv))
                ok = date(y, mo, d) == expect_survey
            except Exception:  # noqa: BLE001
                ok = False
            if not ok:
                note("調査年月日", s, ref, "", f"{sv}（期待 {expect_survey.isoformat()}）×{n}行")
        data[(s, ref)] = per

    # ---- ヘッダー ----
    for s in ("1歳", "5歳"):
        if s not in classes:
            continue
        ages = classes[s]
        L.append(f"===== {s}刻み =====")
        L.append(f"ヘッダーの種類: {len(headers[s])}（{sum(headers[s].values())}ファイル）")
        ks = sorted({(lo, hi) for lo, hi, _ in ages})
        fmt = lambda k: f"{k[0]}歳以上" if k[1] is None else (f"{k[0]}歳" if k[0] == k[1] else f"{k[0]}-{k[1]}歳")
        L.append(f"年齢区分: {len(ks)}区分×男女（{fmt(ks[0])}, {fmt(ks[1])}, …, {fmt(ks[-2])}, {fmt(ks[-1])}）")
        L.append("年齢以外の追加列: " + (", ".join(f"[{i}]{h or '(空)'}" for i, h in extras_name[s]) or "なし"))
        L.append(f"点検行数: {stats[f'{s}:行']} / 全空欄行: {stats[f'{s}:空欄行']}")

    # ---- 地域の出入り ----
    L.append("===== 地域（地域コード＋地域名）の出入り =====")
    for s in ("1歳", "5歳"):
        refs = sorted(r for (x, r) in data if x == s)
        cnt = Counter(len(data[(s, r)]) for r in refs)
        L.append(f"[{s}] 行数分布: " + ", ".join(f"{k}地域×{v}" for k, v in sorted(cnt.items())))
        prev = None
        for r in refs:
            cur = set(data[(s, r)])
            if prev is not None and cur != prev[1]:
                add = sorted(f"{c}:{n}" for c, n in cur - prev[1])
                rem = sorted(f"{c}:{n}" for c, n in prev[1] - cur)
                L.append(f"  {prev[0]}→{r}: 追加{add} 削除{rem}")
            prev = (r, cur)
        blanks = sorted({f"{c}:{n}" for r in refs for (c, n), v in data[(s, r)].items() if v.get("blank")})
        if blanks:
            L.append(f"  全空欄の地域: {blanks}")
    refs_both = sorted({r for (x, r) in data if x == "1歳"} & {r for (x, r) in data if x == "5歳"})
    diff_months = []
    for r in refs_both:
        a, b = set(data[("1歳", r)]), set(data[("5歳", r)])
        if a != b:
            diff_months.append(f"{r}: 1歳のみ{sorted(f'{c}:{n}' for c, n in a - b)} 5歳のみ{sorted(f'{c}:{n}' for c, n in b - a)}")
    L.append(f"1歳と5歳で地域が食い違う月: {len(diff_months)}")
    L += ["  " + x for x in diff_months]

    # ---- 1歳→5歳 集計照合 ----
    L.append("===== 1歳を5歳に集計した値と od ファイルの照合 =====")
    if "1歳" in classes and "5歳" in classes:
        plus1 = min((lo for lo, hi, _ in classes["1歳"] if hi is None), default=10**9)
        bins = sorted({(lo, hi) for lo, hi, _ in classes["5歳"]})
        comparable = [b for b in bins if (b[1] is None and b[0] <= plus1) or (b[1] is not None and b[1] < plus1)]
        if len(comparable) != len(bins):
            L.append(f"  照合できない区分: {[b for b in bins if b not in comparable]}（1歳側の以上区分 {plus1}歳）")
        n_cell = n_bad = n_base_bad = n_extra_bad = 0
        for r in refs_both:
            d1, d5 = data[("1歳", r)], data[("5歳", r)]
            for key in set(d1) & set(d5):
                x, y = d1[key], d5[key]
                if x.get("blank") or y.get("blank"):
                    continue
                if x["base"] != y["base"]:
                    n_base_bad += 1
                    note("総人口/男女が1歳と5歳で不一致", "", r, key[1], f"{x['base']} / {y['base']}")
                if x["extra"] and y["extra"] and list(x["extra"].values()) != list(y["extra"].values()):
                    n_extra_bad += 1
                    note("追加列が1歳と5歳で不一致", "", r, key[1], f"{x['extra']} / {y['extra']}")
                for lo, hi in comparable:
                    for sx in "MF":
                        want = y["ages"].get((lo, hi, sx))
                        if want is None:
                            continue
                        got = sum(v for (a, h, s2), v in x["ages"].items()
                                  if s2 == sx and v is not None and a >= lo and (hi is None or a <= hi))
                        n_cell += 1
                        if got != want:
                            n_bad += 1
                            note("1歳集計≠5歳", "", r, key[1], f"{lo}-{hi if hi is not None else ''}歳{sx}: 1歳集計{got} / 5歳{want}")
        L.append(f"  照合セル {n_cell} / 不一致 {n_bad}")
        L.append(f"  総人口・男女の不一致行 {n_base_bad} / 追加列の不一致行 {n_extra_bad}")

    # ---- 差異のまとめ ----
    kinds = Counter(d["kind"] for d in details)
    L.append("===== 要確認の差異 =====")
    L.append("なし" if not kinds else ", ".join(f"{k}×{v}" for k, v in kinds.most_common()))
    for k in kinds:
        for d in [d for d in details if d["kind"] == k][:5]:
            L.append(f"  [{k}] {d['series']} {d['ref_date']} {d['area']} {d['detail']}")

    with DETAIL.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["kind", "series", "ref_date", "area", "detail"])
        w.writeheader()
        w.writerows(details)
    SUMMARY.write_text("\n".join(L) + "\n", encoding="utf-8")
    print("----- check -----")
    print("\n".join(L))
    print(f"[OK] 出力: {SUMMARY} / {DETAIL}（{len(details)} 行）")
    return 3 if details else 0


if __name__ == "__main__":
    sys.exit(main())
'@

[System.IO.File]::WriteAllText((Resolve-Path -LiteralPath $dir).Path + '\check_raw.py', $code, (New-Object System.Text.UTF8Encoding $false))

# --- 適用後チェック ---
& python -m py_compile $path
if ($LASTEXITCODE -ne 0) { throw "[NG] 構文チェック失敗: $path" }
if (-not (Select-String -Path $path -Pattern 'def main\(\)' -Quiet)) { throw "[NG] 書き込み内容が不完全です: $path" }
Write-Host "[OK] 適用後チェック: $path（構文OK）"

# --- 実行 ---
& python $path
switch ($LASTEXITCODE) {
  0 { Write-Host '[OK] 差異なし' }
  3 { Write-Host '[WARN] 要確認の差異あり（work\itabashi\web\check_detail.csv を参照）' }
  default { throw "[NG] 点検が異常終了しました（exit $LASTEXITCODE）" }
}

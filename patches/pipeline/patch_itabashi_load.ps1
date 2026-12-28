# patch_itabashi_load.ps1
# 板橋区の取り込み（parse → D1投入SQL生成）
#   pipeline\wards\_common\d1gen.py              区共通：D1 投入SQL・検算・実行スクリプトの部品
#   pipeline\wards\itabashi\exceptions.json      調査年月日の和暦表記（令和7年2月・5歳）の例外
#   pipeline\wards\itabashi\web\parse.py         検証つきパーサー（失敗したら出力しない）
#   pipeline\wards\itabashi\web\build_load.py    R2/D1 投入SQL・検算・実行スクリプトの生成
# このパッチは D1 / R2 に書き込まない。投入は最後に表示する run_load.ps1 で行う。
# 実行: リポジトリ直下（opendata-app）で  powershell -ExecutionPolicy Bypass -File .\patch_itabashi_load.ps1
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$env:PYTHONIOENCODING = 'utf-8'
$utf8 = New-Object System.Text.UTF8Encoding $false
function Save($rel, $text) {
  $full = Join-Path (Get-Location).Path $rel
  New-Item -ItemType Directory -Force -Path (Split-Path $full) | Out-Null
  [System.IO.File]::WriteAllText($full, $text, $utf8)
}

# --- 適用前チェック ---
if (-not (Test-Path .\pipeline -PathType Container)) { throw '[NG] リポジトリ直下で実行してください' }
foreach ($p in '.\migrations\0010_age1_unified.sql', '.\work\itabashi\web\manifest.csv', '.\work\itabashi\web\links.csv', '.\pipeline\wards\itabashi\towns.json') {
  if (-not (Test-Path $p)) { throw "[NG] $p がありません" }
}
$towns = Get-Content .\pipeline\wards\itabashi\towns.json -Raw -Encoding UTF8 | ConvertFrom-Json
if (-not ($towns.towns[0].PSObject.Properties.Name -contains 'estat_key')) {
  throw '[NG] towns.json が旧形式です。先に patch_boundary_keys.ps1 を適用してください（key_code を11桁にそろえた版）'
}
$bad = @($towns.towns | Where-Object { $_.key_code.Length -ne 11 })
if ($bad.Count -gt 0) { throw "[NG] towns.json に11桁でない key_code が $($bad.Count) 件あります" }
Write-Host "[OK] 適用前チェック（towns.json $($towns.towns.Count) 件・11桁）"

$f0 = @'
"""区ごとの取込で共通に使う D1 投入SQL・実行スクリプトの生成部品

D1 の制限（実測・公式）
  - 1文 100KB まで                    → insert_batches が文ごとの大きさを確認
  - 式の入れ子 100段、集約関数 100個    → 長い連結や多数の MAX を1文に書かない
  - 関数の引数 32個まで
  - 1クエリ 30秒まで                   → 投入は年・月単位に分ける
  - Windows の npx は cmd.exe を2回経由し、括弧・引用符に ^ を付け足すため
    --command に渡すSQLは1行・約3,000バイト以下にする → write_checks が分割
"""
from __future__ import annotations

import sys
from pathlib import Path

DB = "tokyo-population"
BUCKET = "opendata-lake"
MAX_STMT_BYTES = 90_000
MAX_CMD_BYTES = 3_000


def q(v) -> str:
    if v is None or v == "":
        return "NULL"
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, (int, float)):
        return str(v)
    return "'" + str(v).replace("'", "''") + "'"


def insert_batches(table, cols, rows, verb="INSERT", batch=200):
    """rows を複数の INSERT 文に分ける。1文が上限を超えれば batch を自動で下げる"""
    out, i = [], 0
    while i < len(rows):
        n = batch
        while True:
            chunk = rows[i:i + n]
            vals = ",\n".join("(" + ",".join(q(v) for v in r) + ")" for r in chunk)
            stmt = f"{verb} INTO {table} ({', '.join(cols)}) VALUES\n{vals};"
            if len(stmt.encode("utf-8")) <= MAX_STMT_BYTES:
                break
            if n == 1:
                sys.exit(f"中止: 1行で {MAX_STMT_BYTES} バイトを超える（{table}）")
            n = max(1, n // 2)
        out.append(stmt)
        i += len(chunk)
    return out


def upsert(table, row: dict, key_cols, keep_cols=()):
    cols = list(row)
    upd = ", ".join(f"{c} = excluded.{c}" for c in cols if c not in key_cols and c not in keep_cols)
    return (f"INSERT INTO {table} ({', '.join(cols)}) VALUES (" + ", ".join(q(row[c]) for c in cols)
            + f")\n  ON CONFLICT({', '.join(key_cols)}) DO UPDATE SET {upd};")


def _check_sql(checks):
    got = ", ".join(f"({s}) AS {n}" for n, s, _ in checks)
    shown = ", ".join(
        f"CASE WHEN {n} IS {q(e) if isinstance(e, str) else e} THEN 'OK ' ELSE 'NG expected {e}: ' END"
        f" || COALESCE({n}, 'NULL') AS {n}" for n, _, e in checks)
    return f"WITH g AS (SELECT {got}) SELECT {shown} FROM g;"


def write_checks(out_dir: Path, stem: str, checks):
    """[(name, sql, expected)] を1行SQLのファイルに分けて書き、ファイル名の一覧を返す"""
    names = [c[0] for c in checks]
    if len(names) != len(set(names)):
        sys.exit(f"中止: 検査名が重複している（{stem}）")
    parts, cur = [], []
    for c in checks:
        if cur and len(_check_sql(cur + [c]).encode("utf-8")) > MAX_CMD_BYTES:
            parts.append(cur)
            cur = []
        cur.append(c)
    if cur:
        parts.append(cur)
    files = []
    for i, part in enumerate(parts, 1):
        sql = _check_sql(part)
        if len(sql.encode("utf-8")) > MAX_CMD_BYTES:
            sys.exit(f"中止: 検査 {part[0][0]} が1つで {MAX_CMD_BYTES} バイトを超える")
        name = f"{stem}_{i}.sql"
        (out_dir / name).write_text(sql + "\n", encoding="utf-8")
        files.append(name)
    return files


PS_HEAD = r'''$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$DB = "__DB__"
$OUT = "__OUT__"
function Invoke-D1File($f) {
  Write-Host "D1: $f"
  # PowerShell 5.1 は Stop のまま stderr を 2>&1 で受けると警告行で止まるため、この間だけ Continue
  $prev = $ErrorActionPreference; $ErrorActionPreference = "Continue"
  $raw = npx wrangler d1 execute $DB --remote --file $f -y 2>&1 | ForEach-Object { "$_" }
  $code = $LASTEXITCODE; $ErrorActionPreference = $prev
  if ($code -ne 0) { $raw | Out-Host; throw "D1 failed: $f" }
  $line = $raw | Select-String "Executed" | Select-Object -First 1
  if ($line) { Write-Host "  $($line.Line.Trim())" }
}
function Invoke-D1Json($sql) {
  $raw = npx wrangler d1 execute $DB --remote --json --command $sql
  if ($LASTEXITCODE -ne 0) { throw "D1 query failed" }
  $text = ($raw -join "`n"); $text = $text.Substring($text.IndexOf("["))
  return ($text | ConvertFrom-Json)[0]
}
function Show-D1Size($label) {
  try { $r = Invoke-D1Json "SELECT 1 AS ok"; $mb = [math]::Round($r.meta.size_after / 1MB, 1); Write-Host "=== 容量（$label）: $mb MB ===" }
  catch { Write-Host "[WARN] 容量を取得できませんでした" }
}
function Invoke-D1Check($f, $label) {
  Write-Host "D1: $label ($f)"
  $sql = (Get-Content $f -Raw -Encoding UTF8).Trim()
  $row = (Invoke-D1Json $sql).results[0]
  $ng = @()
  foreach ($p in $row.PSObject.Properties) {
    Write-Host ("  {0,-24} {1}" -f $p.Name, $p.Value)
    if ("$($p.Value)" -notlike "OK*") { $ng += $p.Name }
  }
  if ($ng.Count -gt 0) { throw "$label で NG: $($ng -join ", ")" }
}
'''


def ps_head(out_dir: Path) -> str:
    return PS_HEAD.replace("__DB__", DB).replace("__OUT__", out_dir.as_posix())


def write_ps(path: Path, body_lines):
    path.write_text("\n".join(body_lines) + "\n", encoding="utf-8-sig")
'@
Save 'pipeline\wards\_common\d1gen.py' $f0

$f1 = @'
{
 "web": {
  "survey_date_exceptions": [
   {
    "id": "itabashi-survey-date-wareki-2025-02",
    "series": "5歳",
    "reference_date": "2025-02-01",
    "reported": "令和7年1月31日",
    "treatment": "accept_equivalent_date",
    "note": "5歳刻み令和7年2月分のみ調査年月日が和暦表記（令和 7年 1月31日）。日付は基準日の前日で他の月と同じ。比較は空白を除いて行う"
   }
  ]
 }
}
'@
Save 'pipeline\wards\itabashi\exceptions.json' $f1

$f2 = @'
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
'@
Save 'pipeline\wards\itabashi\web\parse.py' $f2

$f3 = @'
"""板橋区「町丁目別年齢別人口表」を D1 / R2 に載せる SQL と実行スクリプトを作る（D1 には接続しない）

前提
  migrations/0006_age5_unified.sql, 0010_age1_unified.sql 適用済み
  pipeline/wards/itabashi/web/parse.py が成功し work/itabashi/web/parsed/ がある
生成物（work/itabashi/web/load/）
  r2_upload.ps1          原本114ファイルを R2 raw/{sha256} に置く
  00_meta.sql            datasets / dataset_traits / dataset_sources / areas / area_aliases /
                         source_files / data_anomalies
  10_age1_YYYY.sql       1歳（配列）      年ごとに DELETE → INSERT
  20_age5_YYYY.sql       5歳              年ごとに DELETE → INSERT
  30_noage.sql           世帯数
  40_agg_age1_YYYY.sql   区×月×性別×年齢の前計算
  05_preflight_N.sql / 90_verify_N.sql / 91_cross_YYYY_N.sql   事前検査・検算（1行SQL）
  run_load.ps1           事前検査 → R2 → 投入 → 検算。-SkipR2 で R2 を飛ばす
  verify.ps1             検算だけ
実行: リポジトリ直下で  python pipeline/wards/itabashi/web/build_load.py
"""
from __future__ import annotations

import csv
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))
from pipeline.wards._common import d1gen as G  # noqa: E402

PARSED = Path("work/itabashi/web/parsed")
RAW = Path("work/itabashi/web/raw")
OUT = Path("work/itabashi/web/load")
MUNI, MUNI_NAME = "131199", "板橋区"
DK1, DK5, DKN = "itabashi_1y", "itabashi_5y", "itabashi_noage"
SRC1, SRC5 = "itabashi_web:chocho_nenrei_1y", "itabashi_web:chocho_nenrei_5y"
SCHEME1, N_SLOTS = "y0-104_105p", 106
INDEX_URL = "https://www.city.itabashi.tokyo.jp/kusei/shiryo/toukei/jinko/1038099/index.html"
BINS5 = [(a, a + 4) for a in range(0, 85, 5)]
N_TOWNS, N_MONTHS = 133, 57


def read(name):
    with open(PARSED / f"{name}.csv", encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def ival(v):
    return None if v == "" else int(v)


def main() -> int:
    if not Path("pipeline").is_dir():
        sys.exit("中止: リポジトリ直下で実行してください")
    if not (PARSED / "summary.md").exists():
        sys.exit(f"中止: {PARSED} がありません（先に parse.py）")
    a1, a5, nh = read("age1"), read("age5"), read("noage")
    anoms, files, areas = read("anomalies"), read("files"), read("areas")
    dates = sorted({r["reference_date"] for r in a1})
    years = sorted({d[:4] for d in dates})

    # ---- 事前チェック（ローカル）
    errs = []
    if len(areas) != N_TOWNS:
        errs.append(f"areas が {len(areas)} 件（{N_TOWNS} のはず）")
    if len(dates) != N_MONTHS or len(files) != 2 * N_MONTHS:
        errs.append(f"基準日 {len(dates)} / 原本 {len(files)}（{N_MONTHS} / {2 * N_MONTHS} のはず）")
    if len(a1) != N_TOWNS * N_MONTHS * 2:
        errs.append(f"age1 が {len(a1)} 行")
    if len(a5) != N_TOWNS * N_MONTHS * (2 * (len(BINS5) + 1) + 3):
        errs.append(f"age5 が {len(a5)} 行")
    if len(nh) != N_TOWNS * N_MONTHS:
        errs.append(f"noage が {len(nh)} 行")
    for f in files:
        if not (RAW / f"{f['sha256']}.csv").exists():
            errs.append(f"原本がない: {f['series']} {f['reference_date']}")
    if errs:
        sys.exit("中止:\n  " + "\n  ".join(errs))

    OUT.mkdir(parents=True, exist_ok=True)
    for p in OUT.glob("*"):
        p.unlink()
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")
    q, D1, D5 = G.q, G.q(DK1), G.q(DK5)
    rows_by_sha = defaultdict(int)
    for r in a1 + a5:
        rows_by_sha[r["source_sha256"]] += 1

    # ---- 00_meta.sql
    S = [f"-- 生成: build_load.py {now}", "-- 板橋区 町丁目別年齢別人口表（itabashi_1y / itabashi_5y / itabashi_noage）"]
    ds_cols = ["dataset_key", "muni_code", "muni_name", "domain", "title", "granularity", "grain_label",
               "source_site", "source_url", "license", "attribution", "is_public", "notes", "license_url"]
    period = f"{dates[0]}〜{dates[-1]} の毎月1日現在（住民基本台帳、日本人と外国人の合計）。"
    common = ("桜川一丁目（地域コード541）は二丁目との合算値で、二丁目の行は空欄（data_anomalies に記録）。"
              "Final Stage 終了まで is_public=0。")
    ds_rows = [
        (DK1, MUNI, MUNI_NAME, "population", "町丁目別 年齢1歳階級別人口（男女別）", "age1",
         "1歳階級（105歳以上まで）", "板橋区ホームページ", INDEX_URL, None, None, 0,
         period + "1歳刻みCSVはページの添付ファイル（CC BY 表示はオープンデータ欄の5歳刻みに付いている）。"
         "利用条件を区に確認するまで license は NULL。5歳刻みと全セル一致を取込時に検証。" + common, None),
        (DK5, MUNI, MUNI_NAME, "population", "町丁目別 年齢5歳階級別人口（男女別）", "age5",
         "5歳階級（85歳以上まで）", "板橋区ホームページ", INDEX_URL, "CC BY 4.0", "板橋区", 0,
         period + "オープンデータ（od*.csv）。" + common, "https://creativecommons.org/licenses/by/4.0/deed.ja"),
        (DKN, MUNI, MUNI_NAME, "population", "町丁目別 世帯数", "noage",
         "年齢区分なし", "板橋区ホームページ", INDEX_URL, None, None, 0,
         period + "1歳刻みCSVの世帯数列。5歳刻みCSVの世帯数と一致を取込時に検証。" + common, None),
    ]
    S += G.insert_batches("datasets", ds_cols, ds_rows, "INSERT OR REPLACE")
    S.append("INSERT OR REPLACE INTO dataset_traits (dataset_key, age_top_lo, nationality_semantics, time_pattern, notes) VALUES\n"
             f"  ({D1}, 105, 'none', 'monthly', {q('age_scheme=' + SCHEME1 + '（0〜104歳・105歳以上）。性別不明なし（男+女=総人口を検証）')}),\n"
             f"  ({D5}, 85, 'none', 'monthly', '合計行（total×男・女・計）あり。性別不明なし'),\n"
             f"  ({q(DKN)}, NULL, 'none', 'monthly', '世帯数のみ');")
    S += G.insert_batches("dataset_sources", ["dataset_key", "dataset", "granularity", "role"],
                          [(DK1, SRC1, "age1", "archive"), (DK5, SRC5, "age5", "archive"),
                           (DKN, SRC1, "age1", "archive")], "INSERT OR REPLACE")
    S += G.insert_batches("areas", ["key_code", "muni_code", "area_code", "area_name", "first_seen", "last_seen"],
                          [(a["key_code"], MUNI, a["area_code"], a["area_name"], a["first_seen"], a["last_seen"])
                           for a in areas], "INSERT OR REPLACE")
    S += G.insert_batches("area_aliases", ["muni_code", "alias_name", "key_code", "resolved_by", "first_seen", "last_seen"],
                          [(MUNI, a["area_name"], a["key_code"], "source", a["first_seen"], a["last_seen"])
                           for a in areas], "INSERT OR REPLACE")
    for f in files:
        is1 = f["series"] == "1歳"
        S.append(G.upsert("source_files", dict(
            sha256=f["sha256"], r2_key=f"raw/{f['sha256']}", dataset=SRC1 if is1 else SRC5,
            source_file=f["file_name"], muni_code=MUNI, granularity="age1" if is1 else "age5",
            reference_date=f["reference_date"], content_bytes=int(f["bytes"]), status="ingested",
            skip_reason=None, row_count=rows_by_sha[f["sha256"]], ingested_at=now,
            granularity_source="parser", distributable=0 if is1 else 1,
            hold_reason="1歳刻みCSVの利用条件を区に確認中" if is1 else None, resource_id=None,
            source_last_modified=None, supersedes=None, is_current=1,
            filename_date=f["file_name_date"], date_source="link_text"), ["sha256"], ["ingested_at"]))
        S.append(f"UPDATE source_files SET is_current = 0 WHERE dataset = {q(SRC1 if is1 else SRC5)}"
                 f" AND reference_date = {q(f['reference_date'])} AND sha256 <> {q(f['sha256'])};")
    S.append(f"DELETE FROM data_anomalies WHERE dataset_key IN ({D1}, {D5}, {q(DKN)});")
    S += G.insert_batches("data_anomalies",
                          ["anomaly_id", "dataset_key", "key_code", "reference_date", "kind", "treatment",
                           "reported", "note", "source_sha256"],
                          [(a["anomaly_id"], a["dataset_key"], a["key_code"], a["reference_date"], a["kind"],
                            a["treatment"], a["reported"], a["note"], a["source_sha256"]) for a in anoms])
    (OUT / "00_meta.sql").write_text("\n".join(S) + "\n", encoding="utf-8")

    # ---- 観測値（年ごと）
    c1 = ["dataset_key", "key_code", "muni_code", "reference_date", "sex", "age_scheme", "ages", "total",
          "is_derived", "anomaly_id", "source_sha256"]
    c5 = ["dataset_key", "key_code", "muni_code", "reference_date", "measure", "nationality", "age_class",
          "sex", "value", "is_derived", "anomaly_id", "source_sha256"]
    cn = ["key_code", "muni_code", "reference_date", "measure", "sex", "value", "is_derived", "anomaly_id",
          "source_sha256"]
    tup = lambda r, cols, ints: tuple(ival(r[c]) if c in ints else (r[c] or None) for c in cols)
    obs_files = []
    for y in years:
        rng = f"reference_date BETWEEN '{y}-01-01' AND '{y}-12-31'"
        for stem, table, dk, cols, ints, rows in (
                ("10_age1", "observations_age1", DK1, c1, {"total", "is_derived"}, a1),
                ("20_age5", "observations_age5", DK5, c5, {"value", "is_derived"}, a5)):
            body = [f"DELETE FROM {table} WHERE dataset_key = {q(dk)} AND {rng};"]
            body += G.insert_batches(table, cols, [tup(r, cols, ints) for r in rows
                                                   if r["reference_date"].startswith(y)])
            name = f"{stem}_{y}.sql"
            (OUT / name).write_text("\n".join(body) + "\n", encoding="utf-8")
            obs_files.append(name)
    body = [f"DELETE FROM observations_noage WHERE muni_code = {q(MUNI)} AND measure = 'households';"]
    body += G.insert_batches("observations_noage", cn, [tup(r, cn, {"value", "is_derived"}) for r in nh])
    (OUT / "30_noage.sql").write_text("\n".join(body) + "\n", encoding="utf-8")
    obs_files.append("30_noage.sql")
    for y in years:
        rng = f"reference_date BETWEEN '{y}-01-01' AND '{y}-12-31'"
        (OUT / f"40_agg_age1_{y}.sql").write_text("\n".join([
            f"DELETE FROM agg_age1_muni_month WHERE dataset_key = {D1} AND {rng};",
            "INSERT INTO agg_age1_muni_month (dataset_key, muni_code, reference_date, sex, idx, value)"
            " SELECT o.dataset_key, o.muni_code, o.reference_date, o.sex, j.key, SUM(j.value)"
            f" FROM observations_age1 o, json_each(o.ages) j WHERE o.dataset_key = {D1} AND o.{rng}"
            " GROUP BY o.dataset_key, o.muni_code, o.reference_date, o.sex, j.key;"]) + "\n", encoding="utf-8")
        obs_files.append(f"40_agg_age1_{y}.sql")

    # ---- 事前検査（D1 側・読み取りのみ）
    pre = [
        ("p_scheme", f"SELECT COUNT(*) FROM age1_schemes WHERE age_scheme = {q(SCHEME1)}", N_SLOTS),
        ("p_traits_table", "SELECT COUNT(*) >= 0 FROM dataset_traits", 1),
        ("p_key_conflict", f"SELECT COUNT(*) FROM areas WHERE key_code LIKE '13119%' AND muni_code <> {q(MUNI)}", 0),
        ("p_demo_1y", f"SELECT COUNT(*) FROM observations_1y WHERE muni_code = {q(MUNI)}", 0),
        ("p_demo_5y", f"SELECT COUNT(*) FROM observations_5y WHERE muni_code = {q(MUNI)}", 0),
        ("p_noage_other", f"SELECT COUNT(*) FROM observations_noage WHERE muni_code = {q(MUNI)} AND measure <> 'households'", 0),
    ]
    pre_files = G.write_checks(OUT, "05_preflight", pre)

    # ---- 検算
    sum1 = sum(int(r["total"]) for r in a1)
    sum5t = sum(int(r["value"]) for r in a5 if r["age_class"] == "total" and r["sex"] == "total")
    sumh = sum(int(r["value"]) for r in nh)
    A1 = f"observations_age1 WHERE dataset_key = {D1}"
    A5 = f"observations_age5 WHERE dataset_key = {D5}"
    ver = [
        ("a1_rows", f"SELECT COUNT(*) FROM {A1}", len(a1)),
        ("a1_dates", f"SELECT COUNT(DISTINCT reference_date) FROM {A1}", len(dates)),
        ("a1_towns", f"SELECT COUNT(DISTINCT key_code) FROM {A1}", N_TOWNS),
        ("a1_len_ng", f"SELECT COUNT(*) FROM {A1} AND (json_array_length(ages) <> {N_SLOTS} OR age_scheme <> {q(SCHEME1)})", 0),
        ("a1_total_ng", f"SELECT COUNT(*) FROM (SELECT total t, (SELECT SUM(j.value) FROM json_each(ages) j) s FROM {A1}) WHERE t IS NOT s", 0),
        ("a1_sum", f"SELECT SUM(total) FROM {A1}", sum1),
        ("a5_rows", f"SELECT COUNT(*) FROM {A5}", len(a5)),
        ("a5_bad_class", f"SELECT COUNT(*) FROM {A5} AND age_class NOT IN (SELECT age_class FROM age_classes)", 0),
        ("a5_total_sum", f"SELECT SUM(value) FROM {A5} AND age_class = 'total' AND sex = 'total'", sum5t),
        ("a5_leaf_ng", "SELECT COUNT(*) FROM (SELECT o.key_code, o.reference_date, o.sex,"
                       " SUM(CASE WHEN c.is_total = 0 THEN o.value END) l, SUM(CASE WHEN c.is_total = 1 THEN o.value END) t"
                       f" FROM observations_age5 o JOIN age_classes c ON c.age_class = o.age_class WHERE o.dataset_key = {D5}"
                       " AND o.sex IN ('male','female') GROUP BY 1, 2, 3) WHERE l IS NOT t", 0),
        ("a1_vs_a5_total_ng", f"SELECT COUNT(*) FROM observations_age1 o WHERE o.dataset_key = {D1} AND NOT EXISTS (SELECT 1 FROM observations_age5 f"
                              f" WHERE f.dataset_key = {D5} AND f.key_code = o.key_code AND f.reference_date = o.reference_date"
                              " AND f.age_class = 'total' AND f.sex = o.sex AND f.value = o.total)", 0),
        ("nh_rows", f"SELECT COUNT(*) FROM observations_noage WHERE muni_code = {q(MUNI)} AND measure = 'households'", len(nh)),
        ("nh_sum", f"SELECT SUM(value) FROM observations_noage WHERE muni_code = {q(MUNI)} AND measure = 'households'", sumh),
        ("areas", f"SELECT COUNT(*) FROM areas WHERE muni_code = {q(MUNI)}", N_TOWNS),
        ("orphan_keys", f"SELECT COUNT(*) FROM (SELECT DISTINCT key_code FROM {A5}) o LEFT JOIN areas a ON a.key_code = o.key_code WHERE a.key_code IS NULL", 0),
        ("files", f"SELECT COUNT(*) FROM source_files WHERE dataset IN ({q(SRC1)}, {q(SRC5)}) AND is_current = 1", len(files)),
        ("anomalies", f"SELECT COUNT(*) FROM data_anomalies WHERE dataset_key IN ({D1}, {D5}, {q(DKN)})", len(anoms)),
        ("anomaly_obs", f"SELECT COUNT(*) FROM {A1} AND anomaly_id IS NOT NULL", sum(1 for r in a1 if r["anomaly_id"])),
        ("datasets", f"SELECT COUNT(*) FROM datasets WHERE dataset_key IN ({D1}, {D5}, {q(DKN)}) AND is_public = 0", 3),
        ("traits", f"SELECT COUNT(*) FROM dataset_traits WHERE dataset_key IN ({D1}, {D5}, {q(DKN)})", 3),
        ("agg_rows", f"SELECT COUNT(*) FROM agg_age1_muni_month WHERE dataset_key = {D1}", len(dates) * 2 * N_SLOTS),
        ("agg_sum", f"SELECT SUM(value) FROM agg_age1_muni_month WHERE dataset_key = {D1}", sum1),
        ("demo_1y", f"SELECT COUNT(*) FROM observations_1y WHERE muni_code = {q(MUNI)}", 0),
        ("demo_5y", f"SELECT COUNT(*) FROM observations_5y WHERE muni_code = {q(MUNI)}", 0),
    ]
    ver_files = G.write_checks(OUT, "90_verify", ver)
    # 1歳を5歳に集計した値と5歳の照合（重いので年ごと）
    bin_case = " ".join(f"WHEN j.key BETWEEN {lo} AND {hi} THEN '{lo}-{hi}'" for lo, hi in BINS5)
    cross_files = []
    for y in years:
        chk = [(f"cross_{y}_ng",
                "SELECT COUNT(*) FROM (SELECT o.key_code, o.reference_date, o.sex,"
                f" CASE {bin_case} ELSE '85+' END AS ac, SUM(j.value) AS v"
                f" FROM observations_age1 o, json_each(o.ages) j WHERE o.dataset_key = {D1}"
                f" AND o.reference_date BETWEEN '{y}-01-01' AND '{y}-12-31' GROUP BY 1, 2, 3, 4) b"
                " LEFT JOIN observations_age5 f ON f.dataset_key = " + D5 +
                " AND f.key_code = b.key_code AND f.reference_date = b.reference_date AND f.measure = 'population'"
                " AND f.nationality = 'all' AND f.age_class = b.ac AND f.sex = b.sex"
                " WHERE f.value IS NULL OR f.value <> b.v", 0)]
        cross_files += G.write_checks(OUT, f"91_cross_{y}", chk)
    (OUT / "95_counts.sql").write_text(
        f"SELECT (SELECT COUNT(*) FROM {A1}) AS age1_rows, (SELECT COUNT(*) FROM {A5}) AS age5_rows,"
        f" (SELECT COUNT(*) FROM observations_noage WHERE muni_code = {q(MUNI)}) AS noage_rows,"
        f" (SELECT COUNT(*) FROM areas WHERE muni_code = {q(MUNI)}) AS areas;\n", encoding="utf-8")

    # ---- R2
    R = ['$ErrorActionPreference = "Stop"']
    for f in files:
        R.append(f'Write-Host "R2: {f["series"]} {f["reference_date"]}"')
        R.append(f'npx wrangler r2 object put "{G.BUCKET}/raw/{f["sha256"]}" --file "{(RAW / (f["sha256"] + ".csv")).as_posix()}"'
                 ' --content-type "text/csv; charset=Shift_JIS" --remote | Out-Null')
        R.append('if ($LASTEXITCODE -ne 0) { throw "R2 upload failed: ' + f["sha256"] + '" }')
    G.write_ps(OUT / "r2_upload.ps1", R)

    # ---- 実行スクリプト
    head = G.ps_head(OUT).rstrip("\n").split("\n")
    checks_v = [f'Invoke-D1Check "$OUT/{n}" "検算"' for n in ver_files + cross_files]
    tail = ['Write-Host "=== 件数 ==="',
            'Invoke-D1Json ((Get-Content "$OUT/95_counts.sql" -Raw -Encoding UTF8).Trim()) | ForEach-Object { $_.results | Format-List | Out-Host }',
            'Show-D1Size "後"']
    X = ["param([switch]$SkipR2)"] + head + ['Show-D1Size "前"']
    X += [f'Invoke-D1Check "$OUT/{n}" "事前検査"' for n in pre_files]
    X += ['if (-not $SkipR2) { & "$OUT/r2_upload.ps1" } else { Write-Host "R2: スキップ" }']
    X += ['Invoke-D1File "$OUT/00_meta.sql"'] + [f'Invoke-D1File "$OUT/{n}"' for n in obs_files]
    X += checks_v + tail + ['Write-Host "[OK] 板橋区の取り込みが完了しました"']
    G.write_ps(OUT / "run_load.ps1", X)
    G.write_ps(OUT / "verify.ps1", head + checks_v + tail + ['Write-Host "[OK] 検算が完了しました"'])

    print(f"[OK] 生成: {OUT}")
    print(f"  観測 age1 {len(a1):,} / age5 {len(a5):,} / noage {len(nh):,} 行、基準日 {len(dates)}、"
          f"原本 {len(files)}、町丁目 {len(areas)}、例外 {len(anoms)}")
    print(f"  SQL: 観測 {len(obs_files)} ファイル / 検査 {len(pre_files) + len(ver_files) + len(cross_files)} ファイル")
    return 0


if __name__ == "__main__":
    sys.exit(main())
'@
Save 'pipeline\wards\itabashi\web\build_load.py' $f3

# --- 適用後チェック ---
foreach ($p in 'pipeline\wards\_common\d1gen.py', 'pipeline\wards\itabashi\web\parse.py', 'pipeline\wards\itabashi\web\build_load.py') {
  & python -m py_compile $p
  if ($LASTEXITCODE -ne 0) { throw "[NG] 構文チェック失敗: $p" }
}
$null = Get-Content .\pipeline\wards\itabashi\exceptions.json -Raw -Encoding UTF8 | ConvertFrom-Json
Write-Host '[OK] 適用後チェック: 4ファイル配置 / 構文OK'

# --- パース（検証をすべて通過した場合のみ出力） ---
Write-Host '--- parse.py ---'
& python pipeline\wards\itabashi\web\parse.py
if ($LASTEXITCODE -ne 0) { throw '[NG] 検証エラー（work\itabashi\web\parse_errors.md を参照）' }

# --- 投入SQLの生成（D1 には接続しない） ---
Write-Host '--- build_load.py ---'
& python pipeline\wards\itabashi\web\build_load.py
if ($LASTEXITCODE -ne 0) { throw '[NG] 投入SQLの生成に失敗' }
Write-Host ''
Write-Host '[次] D1/R2 に投入: powershell -ExecutionPolicy Bypass -File .\work\itabashi\web\load\run_load.ps1'
Write-Host '     （R2 を飛ばす場合は末尾に -SkipR2。検算だけなら .\work\itabashi\web\load\verify.ps1）'

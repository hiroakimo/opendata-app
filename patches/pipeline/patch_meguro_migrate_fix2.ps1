# patch_meguro_migrate_fix2.ps1
# 目黒区移行の検査SQLを約3,000バイトごとに分割し、検算だけを流す verify_migrate.ps1 を追加
#   原因: Windows の npx は cmd.exe を2回経由し、括弧・引用符に ^ を付け足すため、
#         約6,500バイトの検査SQLで「The command line is too long」になった
# このパッチは D1 に書き込まない。
# 実行: リポジトリ直下（opendata-app）で  powershell -ExecutionPolicy Bypass -File .\patch_meguro_migrate_fix2.ps1
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$env:PYTHONIOENCODING = 'utf-8'
$utf8 = New-Object System.Text.UTF8Encoding $false

if (-not (Test-Path .\pipeline\wards\meguro\migrate\build_migrate.py)) { throw '[NG] 先に patch_age1_meguro.ps1 を適用してください' }
Write-Host '[OK] 適用前チェック'

$gen = @'
"""目黒区の旧テーブル（observations_1y / observations_5y）を区横断テーブルへコピーする SQL を作る

このスクリプトは D1 に接続しない。旧テーブルは読むだけで、書き換えない（デモ保護）。

コピー先
  observations_1y（男・女）          → observations_age1   dataset_key=meguro_1y（配列形式）
  observations_5y population         → observations_age5   dataset_key=meguro_5y, nationality=all
  observations_5y foreign_population → observations_age5   dataset_key=meguro_5y, nationality=foreign
  observations_5y households         → observations_noage  measure=households
  旧 1y の「計」は男+女と一致することを事前検査で確認し、保存しない。

生成物（work/meguro/migrate/）
  10_preflight_N.sql 事前検査（読み取りのみ・1行SQL）。NG があれば以降を実行しない
  20_meta.sql        dataset_traits
  30_age1.sql        1歳（配列）と前計算
  40_age5_YYYY.sql   5歳（年ごと。1文あたりの書き込み行数を抑える）
  50_noage.sql       世帯数
  90_verify_N.sql    検算（セル単位の照合・1歳→5歳の照合・件数と合計。1行SQL）
  run_migrate.ps1    0010 → 事前検査 → 投入 → 検算。容量を前後で表示
  verify_migrate.ps1 検算だけを流す

実行: リポジトリ直下で  python pipeline/wards/meguro/migrate/build_migrate.py
"""
from __future__ import annotations

import sys
from pathlib import Path

OUT = Path("work/meguro/migrate")
DB = "tokyo-population"
MUNI = "131105"
DK1 = "meguro_1y"
DK5 = "meguro_5y"
SCHEME = "y0-103_104p_unk"
N_SLOTS = 106
YEARS = range(2010, 2027)
BINS = [(a, a + 4) for a in range(0, 85, 5)]   # 0-4 … 80-84。85+ と unknown は別扱い
CHUNK = 18       # 配列を組み立てる部分の要素数（D1：式の入れ子100段・集約関数100個に収める）


def q(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


MAX_CMD = 3000   # Windows の npx は cmd.exe を2回経由し、括弧・引用符に ^ を付け足す。
                 # 実測で約4,400バイトは通り、約6,500バイトは「The command line is too long」。


def one_check_sql(checks):
    got = ", ".join(f"({s}) AS {n}" for n, s, _ in checks)
    shown = ", ".join(
        f"CASE WHEN {n} IS {e} THEN 'OK ' ELSE 'NG expected {e}: ' END || COALESCE({n}, 'NULL') AS {n}"
        for n, _, e in checks)
    return f"WITH g AS (SELECT {got}) SELECT {shown} FROM g;"


def write_checks(stem, checks):
    """検査を1行SQLにし、長ければ複数ファイルに分ける。ファイル名の一覧を返す"""
    parts, cur = [], []
    for c in checks:
        if cur and len(one_check_sql(cur + [c]).encode("utf-8")) > MAX_CMD:
            parts.append(cur)
            cur = []
        cur.append(c)
    parts.append(cur)
    names = []
    for i, part in enumerate(parts, 1):
        sql = one_check_sql(part)
        if len(sql.encode("utf-8")) > MAX_CMD:
            sys.exit(f"中止: 検査 {part[0][0]} が1つで {MAX_CMD} バイトを超える")
        name = f"{stem}_{i}.sql"
        (OUT / name).write_text(sql + "\n", encoding="utf-8")
        names.append(name)
    return names


def main() -> int:
    if not Path("pipeline").is_dir():
        sys.exit("中止: リポジトリ直下で実行してください")
    if not Path("migrations/0010_age1_unified.sql").exists():
        sys.exit("中止: migrations/0010_age1_unified.sql がありません")
    OUT.mkdir(parents=True, exist_ok=True)
    for p in OUT.glob("*"):
        p.unlink()
    M, S = q(MUNI), q(SCHEME)
    Y1 = f"observations_1y y WHERE y.muni_code = {M}"
    Y5 = f"observations_5y WHERE muni_code = {M}"

    # ---------------- 10_preflight.sql（読み取りのみ）
    pre = [
        ("p1_no_rows", f"SELECT COUNT(*) = 0 FROM {Y1}", 0),
        ("p1_bad_label", f"SELECT COUNT(*) FROM {Y1} AND y.age_class NOT IN "
                         f"(SELECT age_label FROM age1_schemes WHERE age_scheme = {S})", 0),
        ("p1_bad_sex", f"SELECT COUNT(*) FROM {Y1} AND y.sex NOT IN ('male','female','total')", 0),
        ("p1_null", f"SELECT COUNT(*) FROM {Y1} AND y.value IS NULL", 0),
        ("p1_incomplete", f"SELECT COUNT(*) FROM (SELECT y.key_code, y.reference_date, COUNT(*) n,"
                          f" COUNT(DISTINCT y.age_class) a, COUNT(DISTINCT y.source_sha256) s FROM {Y1}"
                          f" GROUP BY 1, 2) WHERE n <> {N_SLOTS * 3} OR a <> {N_SLOTS} OR s <> 1", 0),
        ("p1_total_ng", f"SELECT COUNT(*) FROM (SELECT y.key_code, y.reference_date, y.age_class,"
                        f" SUM(CASE WHEN y.sex = 'total' THEN y.value END) t,"
                        f" SUM(CASE WHEN y.sex IN ('male','female') THEN y.value END) mf FROM {Y1}"
                        f" GROUP BY 1, 2, 3) WHERE t IS NOT mf", 0),
        ("p5_bad_measure", f"SELECT COUNT(*) FROM {Y5} AND measure NOT IN ('population','households','foreign_population')", 0),
        ("p5_bad_class", f"SELECT COUNT(*) FROM {Y5} AND age_class NOT IN (SELECT age_class FROM age_classes)", 0),
        ("p5_bad_sex", f"SELECT COUNT(*) FROM {Y5} AND sex NOT IN ('male','female','total')", 0),
        ("p5_foreign_shape", f"SELECT COUNT(*) FROM {Y5} AND measure = 'foreign_population' AND age_class <> 'total'", 0),
        ("p5_hh_shape", f"SELECT COUNT(*) FROM {Y5} AND measure = 'households' AND (age_class <> 'total' OR sex <> 'total')", 0),
        ("p5_out_of_years", f"SELECT COUNT(*) FROM {Y5} AND (reference_date < '{YEARS[0]}-01-01'"
                            f" OR reference_date > '{YEARS[-1]}-12-31')", 0),
        ("p5_total_ng", f"SELECT COUNT(*) FROM (SELECT key_code, reference_date,"
                        f" SUM(CASE WHEN sex = 'total' THEN value END) t,"
                        f" SUM(CASE WHEN sex IN ('male','female') THEN value END) mf FROM {Y5}"
                        f" AND measure = 'population' AND age_class = 'total' GROUP BY 1, 2) WHERE t IS NOT mf", 0),
        ("p_keys_not_in_areas", f"SELECT COUNT(*) FROM (SELECT DISTINCT key_code FROM {Y5}"
                                f" UNION SELECT DISTINCT y.key_code FROM {Y1}) k"
                                f" LEFT JOIN areas a ON a.key_code = k.key_code WHERE a.key_code IS NULL", 0),
        ("p_noage_other", f"SELECT COUNT(*) FROM observations_noage WHERE muni_code = {M} AND measure <> 'households'", 0),
    ]
    pre_files = write_checks("10_preflight", pre)

    # ---------------- 20_meta.sql
    (OUT / "20_meta.sql").write_text(
        "INSERT OR REPLACE INTO dataset_traits (dataset_key, age_top_lo, nationality_semantics, time_pattern, notes) VALUES\n"
        f"  ({q(DK1)}, 104, 'none', 'monthly', {q('age_scheme=' + SCHEME + '（0〜103歳・104歳以上・年齢不詳）。原本の計は男+女と一致を確認し保存しない。旧 observations_1y からコピー')}),\n"
        f"  ({q(DK5)}, 85, 'subset', 'monthly', {q('外国人は2026-04以降・年齢区分なし（男・女・計）で総数の内数。年齢不詳・合計行あり。旧 observations_5y からコピー')});\n",
        encoding="utf-8")

    # ---------------- 30_age1.sql
    # D1 の制限：式の入れ子は最大100段、1つの SELECT の集約関数は最大100個。
    # 106要素を CHUNK 個ずつ別々の集計（p0…p5）で文字列にし、キーで結合してから連結する。
    # 集約内の並び順には頼らない（添字ごとに CASE で取り出す）。
    keys = "key_code, reference_date, sex"
    ctes = [
        "b AS (SELECT y.key_code, y.reference_date, y.sex, y.muni_code, y.source_sha256, s.idx, y.value"
        f" FROM observations_1y y JOIN age1_schemes s ON s.age_scheme = {S} AND s.age_label = y.age_class"
        f" WHERE y.muni_code = {M} AND y.sex IN ('male', 'female'))",
        f"h AS (SELECT {keys}, MIN(muni_code) AS muni_code, SUM(value) AS total,"
        f" MIN(source_sha256) AS sha FROM b GROUP BY {keys})",
    ]
    parts = []
    for k, c0 in enumerate(range(0, N_SLOTS, CHUNK)):
        c1 = min(c0 + CHUNK, N_SLOTS) - 1
        terms = " || ',' || ".join(
            f"COALESCE(MAX(CASE WHEN idx = {i} THEN value END), 'null')" for i in range(c0, c1 + 1))
        ctes.append(f"p{k} AS (SELECT {keys}, {terms} AS p FROM b"
                    f" WHERE idx BETWEEN {c0} AND {c1} GROUP BY {keys})")
        parts.append(k)
    joins = " ".join(f"JOIN p{k} USING ({keys})" for k in parts)
    concat = " || ',' || ".join(f"p{k}.p" for k in parts)
    a1 = [
        f"DELETE FROM observations_age1 WHERE dataset_key = {q(DK1)};",
        "INSERT INTO observations_age1 (dataset_key, key_code, muni_code, reference_date, sex, age_scheme,"
        " ages, total, is_derived, anomaly_id, source_sha256)\n"
        "WITH " + ",\n".join(ctes) + "\n"
        f"SELECT {q(DK1)}, h.key_code, h.muni_code, h.reference_date, h.sex, {S},"
        f" json('[' || {concat} || ']'), h.total, 0, NULL, h.sha\n"
        f"FROM h {joins};",
        f"DELETE FROM agg_age1_muni_month WHERE dataset_key = {q(DK1)};",
        "INSERT INTO agg_age1_muni_month (dataset_key, muni_code, reference_date, sex, idx, value)\n"
        "SELECT o.dataset_key, o.muni_code, o.reference_date, o.sex, j.key, SUM(j.value)\n"
        f"FROM observations_age1 o, json_each(o.ages) j WHERE o.dataset_key = {q(DK1)}\n"
        "GROUP BY o.dataset_key, o.muni_code, o.reference_date, o.sex, j.key;",
    ]
    (OUT / "30_age1.sql").write_text("\n".join(a1) + "\n", encoding="utf-8")

    # ---------------- 40_age5_YYYY.sql
    age5_files = []
    for yr in YEARS:
        rng = f"reference_date BETWEEN '{yr}-01-01' AND '{yr}-12-31'"
        body = [
            f"DELETE FROM observations_age5 WHERE dataset_key = {q(DK5)} AND {rng};",
            "INSERT INTO observations_age5 (dataset_key, key_code, muni_code, reference_date, measure,"
            " nationality, age_class, sex, value, is_derived, anomaly_id, source_sha256)\n"
            f"SELECT {q(DK5)}, key_code, muni_code, reference_date, 'population',\n"
            "  CASE measure WHEN 'foreign_population' THEN 'foreign' ELSE 'all' END,\n"
            "  age_class, sex, value, 0, NULL, source_sha256\n"
            f"FROM observations_5y WHERE muni_code = {M} AND measure IN ('population', 'foreign_population') AND {rng};",
        ]
        name = f"40_age5_{yr}.sql"
        (OUT / name).write_text("\n".join(body) + "\n", encoding="utf-8")
        age5_files.append(name)

    # ---------------- 50_noage.sql
    (OUT / "50_noage.sql").write_text("\n".join([
        f"DELETE FROM observations_noage WHERE muni_code = {M} AND measure = 'households';",
        "INSERT INTO observations_noage (key_code, muni_code, reference_date, measure, sex, value,"
        " is_derived, anomaly_id, source_sha256)\n"
        "SELECT key_code, muni_code, reference_date, 'households', 'total', value, 0, NULL, source_sha256\n"
        f"FROM observations_5y WHERE muni_code = {M} AND measure = 'households';",
    ]) + "\n", encoding="utf-8")

    # ---------------- 90_verify.sql
    A1 = f"observations_age1 o WHERE o.dataset_key = {q(DK1)}"
    bin_case = " ".join(f"WHEN s.age_lo BETWEEN {lo} AND {hi} THEN '{lo}-{hi}'" for lo, hi in BINS)
    ver = [
        ("v1_rows_diff", f"SELECT (SELECT COUNT(*) FROM {A1}) - (SELECT COUNT(*) FROM (SELECT DISTINCT y.key_code,"
                         f" y.reference_date, y.sex FROM {Y1} AND y.sex IN ('male','female')))", 0),
        ("v1_len_ng", f"SELECT COUNT(*) FROM {A1} AND json_array_length(o.ages) <> {N_SLOTS}", 0),
        ("v1_scheme_ng", f"SELECT COUNT(*) FROM {A1} AND o.age_scheme <> {S}", 0),
        ("v1_total_ng", f"SELECT COUNT(*) FROM (SELECT o.total t, (SELECT SUM(j.value) FROM json_each(o.ages) j) s"
                        f" FROM {A1}) WHERE t IS NOT s", 0),
        ("v1_cell_ng", f"SELECT COUNT(*) FROM observations_age1 o CROSS JOIN json_each(o.ages) j"
                       f" CROSS JOIN age1_schemes s"
                       f" LEFT JOIN observations_1y y ON y.key_code = o.key_code AND y.reference_date = o.reference_date"
                       f" AND y.age_class = s.age_label AND y.sex = o.sex"
                       f" WHERE o.dataset_key = {q(DK1)} AND s.age_scheme = o.age_scheme AND s.idx = j.key"
                       f" AND (y.value IS NULL OR y.value IS NOT j.value)", 0),
        ("v1_cells_diff", f"SELECT (SELECT SUM(json_array_length(o.ages)) FROM {A1})"
                          f" - (SELECT COUNT(*) FROM {Y1} AND y.sex IN ('male','female'))", 0),
        ("v1_vs_5y_ng", f"SELECT COUNT(*) FROM (SELECT o.key_code, o.reference_date, o.sex,"
                        f" CASE WHEN s.is_unknown = 1 THEN 'unknown' WHEN s.age_lo >= 85 THEN '85+' {bin_case} END AS ac,"
                        f" SUM(j.value) AS v"
                        f" FROM observations_age1 o CROSS JOIN json_each(o.ages) j CROSS JOIN age1_schemes s"
                        f" WHERE o.dataset_key = {q(DK1)} AND s.age_scheme = o.age_scheme AND s.idx = j.key"
                        f" GROUP BY 1, 2, 3, 4) b"
                        f" LEFT JOIN observations_age5 f ON f.dataset_key = {q(DK5)} AND f.key_code = b.key_code"
                        f" AND f.reference_date = b.reference_date AND f.measure = 'population' AND f.nationality = 'all'"
                        f" AND f.age_class = b.ac AND f.sex = b.sex"
                        f" WHERE f.value IS NULL OR f.value <> b.v", 0),
        ("v1_agg_rows_diff", f"SELECT (SELECT COUNT(*) FROM agg_age1_muni_month WHERE dataset_key = {q(DK1)})"
                             f" - (SELECT COUNT(DISTINCT o.reference_date || o.sex) * {N_SLOTS} FROM {A1})", 0),
        ("v1_agg_sum_diff", f"SELECT (SELECT SUM(value) FROM agg_age1_muni_month WHERE dataset_key = {q(DK1)})"
                            f" - (SELECT SUM(o.total) FROM {A1})", 0),
        ("v5_group_ng", f"SELECT COUNT(*) FROM (SELECT reference_date, measure, age_class, sex, COUNT(*) n, SUM(value) v"
                        f" FROM {Y5} AND measure IN ('population','foreign_population') GROUP BY 1, 2, 3, 4) old"
                        f" LEFT JOIN (SELECT reference_date,"
                        f" CASE nationality WHEN 'foreign' THEN 'foreign_population' ELSE 'population' END AS measure,"
                        f" age_class, sex, COUNT(*) n, SUM(value) v FROM observations_age5 WHERE dataset_key = {q(DK5)}"
                        f" GROUP BY 1, 2, 3, 4) new USING (reference_date, measure, age_class, sex)"
                        f" WHERE new.n IS NOT old.n OR new.v IS NOT old.v", 0),
        ("v5_rows_diff", f"SELECT (SELECT COUNT(*) FROM observations_age5 WHERE dataset_key = {q(DK5)})"
                         f" - (SELECT COUNT(*) FROM {Y5} AND measure IN ('population','foreign_population'))", 0),
        ("vh_rows_diff", f"SELECT (SELECT COUNT(*) FROM observations_noage WHERE muni_code = {M} AND measure = 'households')"
                         f" - (SELECT COUNT(*) FROM {Y5} AND measure = 'households')", 0),
        ("vh_sum_diff", f"SELECT (SELECT SUM(value) FROM observations_noage WHERE muni_code = {M} AND measure = 'households')"
                        f" - (SELECT SUM(value) FROM {Y5} AND measure = 'households')", 0),
        ("v_traits_missing", f"SELECT 2 - COUNT(*) FROM dataset_traits WHERE dataset_key IN ({q(DK1)}, {q(DK5)})", 0),
        ("v_leaf_unknown_class", f"SELECT COUNT(*) FROM observations_age5 o LEFT JOIN age_classes c ON c.age_class = o.age_class"
                                 f" WHERE o.dataset_key = {q(DK5)} AND c.age_class IS NULL", 0),
    ]
    ver_files = write_checks("90_verify", ver)
    info = ("SELECT (SELECT COUNT(*) FROM observations_1y) AS old_1y_rows,"
            " (SELECT COUNT(*) FROM observations_5y) AS old_5y_rows,"
            f" (SELECT COUNT(*) FROM observations_age1 WHERE dataset_key = {q(DK1)}) AS new_age1_rows,"
            f" (SELECT COUNT(*) FROM observations_age5 WHERE dataset_key = {q(DK5)}) AS new_age5_rows,"
            f" (SELECT COUNT(*) FROM observations_noage WHERE muni_code = {M}) AS new_noage_rows;")
    (OUT / "95_counts.sql").write_text(info + "\n", encoding="utf-8")

    # ---------------- run_migrate.ps1
    R = [
        '$ErrorActionPreference = "Stop"',
        '[Console]::OutputEncoding = [Text.Encoding]::UTF8',
        f'$DB = "{DB}"',
        f'$OUT = "{OUT.as_posix()}"',
        'function Invoke-D1File($f) {',
        '  Write-Host "D1: $f"',
        '  npx wrangler d1 execute $DB --remote --file $f -y | Out-Host',
        '  if ($LASTEXITCODE -ne 0) { throw "D1 failed: $f" }',
        '}',
        'function Show-D1Size($label) {',
        '  $raw = npx wrangler d1 execute $DB --remote --json --command "SELECT 1 AS ok"',
        '  if ($LASTEXITCODE -ne 0) { Write-Host "[WARN] 容量を取得できませんでした"; return }',
        '  $text = ($raw -join "`n"); $text = $text.Substring($text.IndexOf("["))',
        '  $mb = [math]::Round((($text | ConvertFrom-Json)[0].meta.size_after) / 1MB, 1)',
        '  Write-Host "=== 容量（$label）: $mb MB ==="',
        '}',
        'function Invoke-D1Check($f, $label) {',
        '  Write-Host "D1: $label ($f)"',
        '  $sql = (Get-Content $f -Raw -Encoding UTF8).Trim()',
        '  $raw = npx wrangler d1 execute $DB --remote --json --command $sql',
        '  if ($LASTEXITCODE -ne 0) { throw "D1 failed: $f" }',
        '  $text = ($raw -join "`n"); $text = $text.Substring($text.IndexOf("["))',
        '  $row = (($text | ConvertFrom-Json)[0].results)[0]',
        '  $ng = @()',
        '  foreach ($p in $row.PSObject.Properties) {',
        '    Write-Host ("  {0,-22} {1}" -f $p.Name, $p.Value)',
        '    if ("$($p.Value)" -notlike "OK*") { $ng += $p.Name }',
        '  }',
        '  if ($ng.Count -gt 0) { throw "$label で NG: $($ng -join ", ")" }',
        '}',
        'Show-D1Size "前"',
        'Invoke-D1File "migrations/0010_age1_unified.sql"',
    ]
    R += [f'Invoke-D1Check "$OUT/{n}" "事前検査"' for n in pre_files]
    R += ['Invoke-D1File "$OUT/20_meta.sql"', 'Invoke-D1File "$OUT/30_age1.sql"']
    R += [f'Invoke-D1File "$OUT/{n}"' for n in age5_files]
    R += [
        'Invoke-D1File "$OUT/50_noage.sql"',
    ]
    R += [f'Invoke-D1Check "$OUT/{n}" "検算"' for n in ver_files]
    R += [
        'Write-Host "=== 件数 ==="',
        '$sql = (Get-Content "$OUT/95_counts.sql" -Raw -Encoding UTF8).Trim()',
        'npx wrangler d1 execute $DB --remote --command $sql | Out-Host',
        'Show-D1Size "後"',
        'Write-Host "[OK] 目黒区の移行が完了しました（旧テーブルは変更していません）"',
    ]
    (OUT / "run_migrate.ps1").write_text("\n".join(R) + "\n", encoding="utf-8-sig")

    # 検算だけを流す（移行はやり直さない）
    head_end = R.index('Show-D1Size "前"')
    V = R[:head_end]
    V += [f'Invoke-D1Check "$OUT/{n}" "検算"' for n in ver_files]
    V += [
        'Write-Host "=== 件数 ==="',
        '$sql = (Get-Content "$OUT/95_counts.sql" -Raw -Encoding UTF8).Trim()',
        'npx wrangler d1 execute $DB --remote --command $sql | Out-Host',
        'Show-D1Size "現在"',
        'Write-Host "[OK] 検算が完了しました"',
    ]
    (OUT / "verify_migrate.ps1").write_text("\n".join(V) + "\n", encoding="utf-8-sig")
    print(f"[OK] 生成: {OUT}（5歳は {len(age5_files)} 年分に分割）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
'@
$path = Join-Path (Get-Location).Path 'pipeline\wards\meguro\migrate\build_migrate.py'
[System.IO.File]::WriteAllText($path, $gen, $utf8)

& python -m py_compile $path
if ($LASTEXITCODE -ne 0) { throw '[NG] 構文チェック失敗: build_migrate.py' }
if (-not (Select-String -Path $path -Pattern '^MAX_CMD = 3000' -Quiet)) { throw '[NG] 修正版になっていません' }
Write-Host '[OK] 適用後チェック'

& python $path
if ($LASTEXITCODE -ne 0) { throw '[NG] 移行SQLの生成に失敗' }
$big = Get-ChildItem .\work\meguro\migrate -Filter '*_?.sql' | Where-Object { $_.Name -match '^(10_preflight|90_verify)_' -and $_.Length -gt 3000 }
if ($big) { throw "[NG] 3,000バイトを超える検査SQLがあります: $($big.Name -join ', ')" }
Get-ChildItem .\work\meguro\migrate | Where-Object { $_.Name -match '^(10_preflight|90_verify)_' } | ForEach-Object { Write-Host ("  {0,-22} {1,6} bytes" -f $_.Name, $_.Length) }
Write-Host ''
Write-Host '[次] 移行は完了しているので、検算だけ流す: powershell -ExecutionPolicy Bypass -File .\work\meguro\migrate\verify_migrate.ps1'

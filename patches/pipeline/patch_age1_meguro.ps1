# patch_age1_meguro.ps1
# 1歳の区横断テーブル（0010）と、目黒区の旧テーブルからの移行SQLを配置・生成する
#   migrations\0010_age1_unified.sql                    observations_age1（配列）/ age1_schemes / agg_age1_muni_month / v_age1_long
#   pipeline\wards\meguro\migrate\build_migrate.py      移行SQLの生成（D1には接続しない）
# このパッチは D1 に書き込まない。投入は最後に表示する run_migrate.ps1 で行う。
# 実行: リポジトリ直下（opendata-app）で  powershell -ExecutionPolicy Bypass -File .\patch_age1_meguro.ps1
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
if (-not (Test-Path .\pipeline -PathType Container)) { throw '[NG] リポジトリ直下で実行してください（pipeline\ がありません）' }
if (-not (Test-Path .\migrations\0006_age5_unified.sql)) { throw '[NG] migrations\0006_age5_unified.sql がありません' }
if (-not (Test-Path .\migrations\0009_boundary_keys.sql)) { Write-Host '[WARN] 0009_boundary_keys.sql が未配置です（先に patch_boundary_keys.ps1 の適用を推奨）' }
$other = Get-ChildItem .\migrations -Filter '0010_*' | Where-Object { $_.Name -ne '0010_age1_unified.sql' }
if ($other) { throw "[NG] 0010 番が既に使われています: $($other.Name)" }
Write-Host '[OK] 適用前チェック'

$mig = @'
-- =====================================================================
--  0010_age1_unified.sql —— 1歳階級を区横断で1本にまとめる観測テーブル（配列形式）
--
--  設計方針
--    1. 1行 = dataset × 町丁目 × 基準日 × 性別。年齢別の値は ages（JSON配列）に持つ。
--       1行1値に比べて容量が約1/50（板橋区規模の実測: 537MB → 9MB）。
--    2. 配列の並びは age_scheme で決まる。age1_schemes に 添字 → 年齢区分 の対応を持つ。
--       区ごとの年齢区分（上端・年齢不詳の有無）は原本どおり。区をまたぐ集計は age_lo で揃える。
--    3. sex は male / female（原本の値）と unknown（計−男−女。is_derived=1、差がある系列のみ）。
--       原本の「計」は男+女と一致することを取込時に検証し、保存しない。
--    4. total は配列の和（NULL を除く）。取込時と検算で配列の和と一致させる。
--    5. 大量出力は ages の添字のまま取り出し、ラベルはアプリ側で付ける（ラベル結合は遅い）。
--       少量の検索は v_age1_long を使う。
--    6. 既存の observations_1y / observations_5y / v_nl_* / agg_* には触れない（デモ保護）。
--  冪等。何度流しても安全。
-- =====================================================================

CREATE TABLE IF NOT EXISTS age1_schemes (
  age_scheme  TEXT    NOT NULL,
  idx         INTEGER NOT NULL,          -- ages 配列の添字（0始まり）
  age_label   TEXT    NOT NULL,          -- 原本系の表記: '0' … '103' / '104+' / 'unknown'
  age_lo      INTEGER,                   -- 下限（不詳は NULL）
  age_hi      INTEGER,                   -- 上限（上が開いていれば NULL）
  is_unknown  INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (age_scheme, idx)
);

-- 目黒区: 0〜103歳、104歳以上、年齢不詳（106要素）
WITH RECURSIVE n(i) AS (SELECT 0 UNION ALL SELECT i + 1 FROM n WHERE i < 103)
INSERT OR REPLACE INTO age1_schemes (age_scheme, idx, age_label, age_lo, age_hi, is_unknown)
SELECT 'y0-103_104p_unk', i, CAST(i AS TEXT), i, i, 0 FROM n;
INSERT OR REPLACE INTO age1_schemes VALUES
  ('y0-103_104p_unk', 104, '104+',    104,  NULL, 0),
  ('y0-103_104p_unk', 105, 'unknown', NULL, NULL, 1);

-- 板橋区: 0〜104歳、105歳以上（106要素）
WITH RECURSIVE n(i) AS (SELECT 0 UNION ALL SELECT i + 1 FROM n WHERE i < 104)
INSERT OR REPLACE INTO age1_schemes (age_scheme, idx, age_label, age_lo, age_hi, is_unknown)
SELECT 'y0-104_105p', i, CAST(i AS TEXT), i, i, 0 FROM n;
INSERT OR REPLACE INTO age1_schemes VALUES
  ('y0-104_105p', 105, '105+', 105, NULL, 0);


CREATE TABLE IF NOT EXISTS observations_age1 (
  dataset_key     TEXT    NOT NULL,
  key_code        TEXT    NOT NULL,
  muni_code       TEXT    NOT NULL,
  reference_date  TEXT    NOT NULL,
  sex             TEXT    NOT NULL,             -- male / female / unknown
  age_scheme      TEXT    NOT NULL,
  ages            TEXT    NOT NULL CHECK (json_valid(ages) AND json_type(ages) = 'array'),
  total           INTEGER,                      -- ages の和（NULL要素を除く）
  is_derived      INTEGER NOT NULL DEFAULT 0,   -- 1 = 原本になく導出した値（sex=unknown）
  anomaly_id      TEXT,
  source_sha256   TEXT    NOT NULL,
  PRIMARY KEY (dataset_key, key_code, reference_date, sex)
);
CREATE INDEX IF NOT EXISTS idx_oa1_date      ON observations_age1 (reference_date);
CREATE INDEX IF NOT EXISTS idx_oa1_muni_date ON observations_age1 (muni_code, reference_date);
CREATE INDEX IF NOT EXISTS idx_oa1_key_date  ON observations_age1 (key_code, reference_date);
CREATE INDEX IF NOT EXISTS idx_oa1_source    ON observations_age1 (source_sha256);


-- 区 × 基準日 × 性別 × 年齢の前計算（全区・全期間の年齢別推移は展開が重いため）
-- 取込スクリプトが dataset × 基準日 単位で DELETE → INSERT … SELECT する。
CREATE TABLE IF NOT EXISTS agg_age1_muni_month (
  dataset_key     TEXT    NOT NULL,
  muni_code       TEXT    NOT NULL,
  reference_date  TEXT    NOT NULL,
  sex             TEXT    NOT NULL,
  idx             INTEGER NOT NULL,
  value           INTEGER,
  PRIMARY KEY (dataset_key, reference_date, sex, idx)
);
CREATE INDEX IF NOT EXISTS idx_aam_muni_date ON agg_age1_muni_month (muni_code, reference_date);


-- ---------------------------------------------------------------------
--  縦持ちに展開したビュー（少量の検索・一覧用）
--    町丁目単位の性別不明は出さない（他の観測ビューと同じ方針）。
--    必ず key_code・reference_date・muni_code などで絞って使うこと。
-- ---------------------------------------------------------------------
DROP VIEW IF EXISTS v_age1_long;
CREATE VIEW v_age1_long AS
SELECT o.dataset_key, o.muni_code, o.key_code, a.area_name, o.reference_date, o.sex,
       s.idx, s.age_label, s.age_lo, s.age_hi, s.is_unknown,
       CAST(j.value AS INTEGER) AS value,
       o.anomaly_id, o.source_sha256
  FROM observations_age1 o
  CROSS JOIN json_each(o.ages) j
  CROSS JOIN age1_schemes s
  LEFT JOIN areas a ON a.key_code = o.key_code
 WHERE s.age_scheme = o.age_scheme
   AND s.idx = j.key
   AND o.sex IN ('male', 'female');

DROP VIEW IF EXISTS v_age1_unknown_sex_by_muni;
CREATE VIEW v_age1_unknown_sex_by_muni AS
SELECT dataset_key, muni_code, reference_date, SUM(total) AS unknown_sex
  FROM observations_age1
 WHERE sex = 'unknown'
 GROUP BY dataset_key, muni_code, reference_date;
'@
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


def q(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


MAX_CMD = 7000   # Windows の npx（cmd.exe 経由）は1行・約8,000文字まで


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
    slots = " || ',' || ".join(
        f"COALESCE(MAX(CASE WHEN s.idx = {i} THEN y.value END), 'null')" for i in range(N_SLOTS))
    a1 = [
        f"DELETE FROM observations_age1 WHERE dataset_key = {q(DK1)};",
        "INSERT INTO observations_age1 (dataset_key, key_code, muni_code, reference_date, sex, age_scheme,"
        " ages, total, is_derived, anomaly_id, source_sha256)\n"
        f"SELECT {q(DK1)}, y.key_code, MIN(y.muni_code), y.reference_date, y.sex, {S},\n"
        f"  json('[' || {slots} || ']'),\n"
        "  SUM(y.value), 0, NULL, MIN(y.source_sha256)\n"
        f"FROM observations_1y y JOIN age1_schemes s ON s.age_scheme = {S} AND s.age_label = y.age_class\n"
        f"WHERE y.muni_code = {M} AND y.sex IN ('male', 'female')\n"
        "GROUP BY y.key_code, y.reference_date, y.sex;",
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
        'Write-Host "=== 容量（前） ==="',
        'npx wrangler d1 info $DB | Select-String "database_size" | Out-Host',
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
        'Write-Host "=== 容量（後） ==="',
        'npx wrangler d1 info $DB | Select-String "database_size" | Out-Host',
        'Write-Host "[OK] 目黒区の移行が完了しました（旧テーブルは変更していません）"',
    ]
    (OUT / "run_migrate.ps1").write_text("\n".join(R) + "\n", encoding="utf-8-sig")
    print(f"[OK] 生成: {OUT}（5歳は {len(age5_files)} 年分に分割）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
'@

Save 'migrations\0010_age1_unified.sql' $mig
Save 'pipeline\wards\meguro\migrate\build_migrate.py' $gen

# --- 適用後チェック ---
& python -m py_compile pipeline\wards\meguro\migrate\build_migrate.py
if ($LASTEXITCODE -ne 0) { throw '[NG] 構文チェック失敗: build_migrate.py' }
if (-not (Select-String -Path .\migrations\0010_age1_unified.sql -Pattern 'CREATE TABLE IF NOT EXISTS observations_age1' -Quiet)) { throw '[NG] 0010 の内容が不完全です' }
Write-Host '[OK] 適用後チェック: 2ファイル配置 / 構文OK'

# --- 生成（D1 には接続しない） ---
& python pipeline\wards\meguro\migrate\build_migrate.py
if ($LASTEXITCODE -ne 0) { throw '[NG] 移行SQLの生成に失敗' }
Write-Host ''
Write-Host '[次] D1 に投入: powershell -ExecutionPolicy Bypass -File .\work\meguro\migrate\run_migrate.ps1'

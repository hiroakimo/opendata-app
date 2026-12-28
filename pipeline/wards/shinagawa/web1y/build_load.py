"""品川区「人口-例月表【町丁別、男女別、年齢別】」を D1 / R2 に載せる SQL と実行スクリプトを作る（D1 には接続しない）

前提
  migrations/0010_age1_unified.sql, 0011_age1_scheme_shinagawa.sql 適用済み（0006 は age5 を出す場合）
  pipeline/wards/shinagawa/web1y/parse.py が成功し work/shinagawa/web1y/parsed/ がある
  境界の対応表（build_boundary_keys.py → run_load.ps1）投入済み
生成物（work/shinagawa/web1y/load/）
  r2_upload.ps1          原本105ファイルを R2 raw/{sha256} に置く（manifest.json も meta/ に置く）
  00_meta.sql            datasets / dataset_traits / dataset_sources / areas / area_aliases / source_files
  10_age1_YYYY.sql       1歳（配列）       年ごとに DELETE → INSERT
  20_age5_YYYY.sql       5歳（導出）       parsed/age5.csv がある場合だけ
  40_agg_age1_YYYY.sql   区×月×性別×年齢の前計算
  05_preflight_N.sql / 90_verify_N.sql / 92_total_YYYY_N.sql / 91_cross_YYYY_N.sql   事前検査・検算
  run_load.ps1           事前検査 → R2 → 投入 → 検算。-SkipR2 で R2 を飛ばす
  verify.ps1             検算だけ
板橋区との違い
  世帯数・例外なし（原本に世帯数がない／合算地域なし）。原本は raw/{ym}_jinkou.csv（UTF-8 BOM付き）。
  age1 の配列の和の検算は行数が多い（27,300行×122要素）ので年ごとに分ける。
実行: リポジトリ直下で  python pipeline/wards/shinagawa/web1y/build_load.py
"""
from __future__ import annotations

import csv
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))
from pipeline.wards._common import d1gen as G  # noqa: E402

WEB = Path("work/shinagawa/web1y")
PARSED, RAW, OUT = WEB / "parsed", WEB / "raw", WEB / "load"
MUNI, MUNI_NAME, CITY5 = "131091", "品川区", "13109"
DK1, DK5 = "shinagawa_1y", "shinagawa_5y"
SRC1 = "shinagawa_web:chocho_nenrei_1y"
SCHEME1, N_SLOTS = "y0-120_unk", 122
INDEX_URL = ("https://www.city.shinagawa.tokyo.jp/PC/kuseizyoho/kuseizyoho-siryo/"
             "kuseizyoho-siryo-toukei/20240216143537.html")
BINS5 = [(a, a + 4) for a in range(0, 85, 5)]
N_TOWNS, N_MONTHS = 130, 105
PUBLISHED = {"2026-09-01": 418666}      # 区の公表値（総数）


def read(name):
    p = PARSED / f"{name}.csv"
    if not p.exists():
        return None
    with open(p, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def ival(v):
    return None if v == "" else int(v)


def main() -> int:
    if not Path("pipeline").is_dir():
        sys.exit("中止: リポジトリ直下で実行してください")
    if not (PARSED / "summary.md").exists():
        sys.exit(f"中止: {PARSED} がありません（先に parse.py）")
    a1, files, areas = read("age1"), read("files"), read("areas")
    a5 = read("age5")                     # None なら age5 は投入しない（方針 A）
    dates = sorted({r["reference_date"] for r in a1})
    years = sorted({d[:4] for d in dates})

    # ---- 事前チェック（ローカル）
    errs = []
    if len(areas) != N_TOWNS:
        errs.append(f"areas が {len(areas)} 件（{N_TOWNS} のはず）")
    if len(dates) != N_MONTHS or len(files) != N_MONTHS:
        errs.append(f"基準日 {len(dates)} / 原本 {len(files)}（どちらも {N_MONTHS} のはず）")
    if len(a1) != N_TOWNS * N_MONTHS * 2:
        errs.append(f"age1 が {len(a1)} 行")
    if a5 is not None and len(a5) != N_TOWNS * N_MONTHS * (2 * (len(BINS5) + 1) + 3):
        errs.append(f"age5 が {len(a5)} 行")
    for f in files:
        p = RAW / f"{f['reference_date'][:4]}{f['reference_date'][5:7]}_jinkou.csv"
        if not p.exists():
            errs.append(f"原本がない: {p}")
    if not (RAW / "manifest.json").exists():
        errs.append("raw/manifest.json がない")
    if errs:
        sys.exit("中止:\n  " + "\n  ".join(errs))

    OUT.mkdir(parents=True, exist_ok=True)
    for p in OUT.glob("*"):
        p.unlink()
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")
    q, D1, D5 = G.q, G.q(DK1), G.q(DK5)
    dks = [DK1] + ([DK5] if a5 is not None else [])
    DKS = ", ".join(q(d) for d in dks)
    rows_by_sha = defaultdict(int)
    for r in a1 + (a5 or []):
        rows_by_sha[r["source_sha256"]] += 1

    # ---- 00_meta.sql
    S = [f"-- 生成: build_load.py {now}", f"-- 品川区 人口-例月表【町丁別、男女別、年齢別】（{', '.join(dks)}）"]
    ds_cols = ["dataset_key", "muni_code", "muni_name", "domain", "title", "granularity", "grain_label",
               "source_site", "source_url", "license", "attribution", "is_public", "notes", "license_url"]
    period = f"{dates[0]}〜{dates[-1]} の毎月1日現在（住民基本台帳、日本人と外国人の合計）。"
    common = ("原本CSVの中に月の情報がないため、対象月はリンク文字列（YYYY年M月1日現在）で決定。"
              "利用条件を区に確認するまで license は NULL。Final Stage 終了まで is_public=0。")
    ds_rows = [
        (DK1, MUNI, MUNI_NAME, "population", "町丁目別 年齢1歳階級別人口（男女別）", "age1",
         "1歳階級（0〜120歳・年齢不詳）", "品川区ホームページ", INDEX_URL, None, None, 0,
         period + "人口-例月表【町丁別、男女別、年齢別】CSV。世帯数は含まない。" + common, None),
    ]
    if a5 is not None:
        ds_rows.append(
            (DK5, MUNI, MUNI_NAME, "population", "町丁目別 年齢5歳階級別人口（男女別・1歳から集計）", "age5",
             "5歳階級（85歳以上まで）", "品川区ホームページ", INDEX_URL, None, None, 0,
             period + "区は5歳階級を公表していないため、1歳階級（shinagawa_1y）を集計した導出値（is_derived=1）。"
             "年齢不詳は期間中0人（取込時に検証）。" + common, None))
    S += G.insert_batches("datasets", ds_cols, ds_rows, "INSERT OR REPLACE")
    tr = [f"  ({D1}, 120, 'none', 'monthly', "
          f"{q('age_scheme=' + SCHEME1 + '（0〜120歳の各歳・年齢不詳。上端は閉じている）。性別不明なし（男+女=人口を検証）')})"]
    if a5 is not None:
        tr.append(f"  ({D5}, 85, 'none', 'monthly', '1歳からの導出値。合計行（total×男・女・計）あり。性別不明なし')")
    S.append("INSERT OR REPLACE INTO dataset_traits (dataset_key, age_top_lo, nationality_semantics, time_pattern, notes) VALUES\n"
             + ",\n".join(tr) + ";")
    S += G.insert_batches("dataset_sources", ["dataset_key", "dataset", "granularity", "role"],
                          [(d, SRC1, "age1", "archive") for d in dks], "INSERT OR REPLACE")
    S += G.insert_batches("areas", ["key_code", "muni_code", "area_code", "area_name", "first_seen", "last_seen"],
                          [(a["key_code"], MUNI, a["area_code"], a["area_name"], a["first_seen"], a["last_seen"])
                           for a in areas], "INSERT OR REPLACE")
    S += G.insert_batches("area_aliases", ["muni_code", "alias_name", "key_code", "resolved_by", "first_seen", "last_seen"],
                          [(MUNI, a["area_name"], a["key_code"], "source", a["first_seen"], a["last_seen"])
                           for a in areas], "INSERT OR REPLACE")
    for f in files:
        S.append(G.upsert("source_files", dict(
            sha256=f["sha256"], r2_key=f"raw/{f['sha256']}", dataset=SRC1,
            source_file=f["file_name"], muni_code=MUNI, granularity="age1",
            reference_date=f["reference_date"], content_bytes=int(f["bytes"]), status="ingested",
            skip_reason=None, row_count=rows_by_sha[f["sha256"]], ingested_at=now,
            granularity_source="parser", distributable=0,
            hold_reason="CSVの利用条件を区に確認中", resource_id=None,
            source_last_modified=None, supersedes=None, is_current=1,
            filename_date=f["file_name_date"], date_source="link_text"), ["sha256"], ["ingested_at"]))
        S.append(f"UPDATE source_files SET is_current = 0 WHERE dataset = {q(SRC1)}"
                 f" AND reference_date = {q(f['reference_date'])} AND sha256 <> {q(f['sha256'])};")
    S.append(f"DELETE FROM data_anomalies WHERE dataset_key IN ({D1}, {D5});")
    if a5 is None:
        # 方針A：過去に導出 age5 を入れていた場合に残さない
        S.append(f"DELETE FROM observations_age5 WHERE dataset_key = {D5};")
        S.append(f"DELETE FROM dataset_sources WHERE dataset_key = {D5};")
        S.append(f"DELETE FROM dataset_traits WHERE dataset_key = {D5};")
        S.append(f"DELETE FROM datasets WHERE dataset_key = {D5};")
    (OUT / "00_meta.sql").write_text("\n".join(S) + "\n", encoding="utf-8")

    # ---- 観測値（年ごと）
    c1 = ["dataset_key", "key_code", "muni_code", "reference_date", "sex", "age_scheme", "ages", "total",
          "is_derived", "anomaly_id", "source_sha256"]
    c5 = ["dataset_key", "key_code", "muni_code", "reference_date", "measure", "nationality", "age_class",
          "sex", "value", "is_derived", "anomaly_id", "source_sha256"]
    tup = lambda r, cols, ints: tuple(ival(r[c]) if c in ints else (r[c] or None) for c in cols)
    series = [("10_age1", "observations_age1", DK1, c1, {"total", "is_derived"}, a1)]
    if a5 is not None:
        series.append(("20_age5", "observations_age5", DK5, c5, {"value", "is_derived"}, a5))
    obs_files = []
    for y in years:
        rng = f"reference_date BETWEEN '{y}-01-01' AND '{y}-12-31'"
        for stem, table, dk, cols, ints, rows in series:
            body = [f"DELETE FROM {table} WHERE dataset_key = {q(dk)} AND {rng};"]
            body += G.insert_batches(table, cols, [tup(r, cols, ints) for r in rows
                                                   if r["reference_date"].startswith(y)])
            name = f"{stem}_{y}.sql"
            (OUT / name).write_text("\n".join(body) + "\n", encoding="utf-8")
            obs_files.append(name)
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
        ("p_scheme_unk", f"SELECT COUNT(*) FROM age1_schemes WHERE age_scheme = {q(SCHEME1)} AND idx = {N_SLOTS - 1} AND is_unknown = 1", 1),
        ("p_traits_table", "SELECT COUNT(*) >= 0 FROM dataset_traits", 1),
        ("p_key_conflict", f"SELECT COUNT(*) FROM areas WHERE key_code LIKE '{CITY5}%' AND muni_code <> {q(MUNI)}", 0),
        ("p_bkeys", f"SELECT COUNT(*) FROM area_boundary_keys WHERE muni_code = {q(MUNI)} AND role = 'primary'", N_TOWNS),
        ("p_demo_1y", f"SELECT COUNT(*) FROM observations_1y WHERE muni_code = {q(MUNI)}", 0),
        ("p_demo_5y", f"SELECT COUNT(*) FROM observations_5y WHERE muni_code = {q(MUNI)}", 0),
    ]
    pre_files = G.write_checks(OUT, "05_preflight", pre)

    # ---- 検算
    sum1 = sum(int(r["total"]) for r in a1)
    A1 = f"observations_age1 WHERE dataset_key = {D1}"
    A5 = f"observations_age5 WHERE dataset_key = {D5}"
    ver = [
        ("a1_rows", f"SELECT COUNT(*) FROM {A1}", len(a1)),
        ("a1_dates", f"SELECT COUNT(DISTINCT reference_date) FROM {A1}", len(dates)),
        ("a1_towns", f"SELECT COUNT(DISTINCT key_code) FROM {A1}", N_TOWNS),
        ("a1_len_ng", f"SELECT COUNT(*) FROM {A1} AND (json_array_length(ages) <> {N_SLOTS} OR age_scheme <> {q(SCHEME1)})", 0),
        ("a1_sex_ng", f"SELECT COUNT(*) FROM {A1} AND (sex NOT IN ('male','female') OR is_derived <> 0 OR anomaly_id IS NOT NULL)", 0),
        ("a1_sum", f"SELECT SUM(total) FROM {A1}", sum1),
        ("areas", f"SELECT COUNT(*) FROM areas WHERE muni_code = {q(MUNI)}", N_TOWNS),
        ("orphan_keys", f"SELECT COUNT(*) FROM (SELECT DISTINCT key_code FROM {A1}) o LEFT JOIN areas a ON a.key_code = o.key_code WHERE a.key_code IS NULL", 0),
        ("bkey_join", f"SELECT COUNT(*) FROM (SELECT DISTINCT key_code FROM {A1}) o JOIN area_boundary_keys k ON k.key_code = o.key_code AND k.role = 'primary'", N_TOWNS),
        ("files", f"SELECT COUNT(*) FROM source_files WHERE dataset = {q(SRC1)} AND is_current = 1", len(files)),
        ("anomalies", f"SELECT COUNT(*) FROM data_anomalies WHERE dataset_key IN ({D1}, {D5})", 0),
        ("datasets", f"SELECT COUNT(*) FROM datasets WHERE dataset_key IN ({DKS}) AND is_public = 0", len(dks)),
        ("traits", f"SELECT COUNT(*) FROM dataset_traits WHERE dataset_key IN ({DKS})", len(dks)),
        ("agg_rows", f"SELECT COUNT(*) FROM agg_age1_muni_month WHERE dataset_key = {D1}", len(dates) * 2 * N_SLOTS),
        ("agg_sum", f"SELECT SUM(value) FROM agg_age1_muni_month WHERE dataset_key = {D1}", sum1),
        ("demo_1y", f"SELECT COUNT(*) FROM observations_1y WHERE muni_code = {q(MUNI)}", 0),
        ("demo_5y", f"SELECT COUNT(*) FROM observations_5y WHERE muni_code = {q(MUNI)}", 0),
    ]
    for ref, v in PUBLISHED.items():
        tag = ref[:7].replace("-", "")
        ver.append((f"pub_{tag}", f"SELECT SUM(total) FROM {A1} AND reference_date = {q(ref)}", v))
    if a5 is not None:
        sum5t = sum(int(r["value"]) for r in a5 if r["age_class"] == "total" and r["sex"] == "total")
        ver += [
            ("a5_rows", f"SELECT COUNT(*) FROM {A5}", len(a5)),
            ("a5_derived_ng", f"SELECT COUNT(*) FROM {A5} AND is_derived <> 1", 0),
            ("a5_bad_class", f"SELECT COUNT(*) FROM {A5} AND age_class NOT IN (SELECT age_class FROM age_classes)", 0),
            ("a5_total_sum", f"SELECT SUM(value) FROM {A5} AND age_class = 'total' AND sex = 'total'", sum5t),
            ("a5_leaf_ng", "SELECT COUNT(*) FROM (SELECT o.key_code, o.reference_date, o.sex,"
                           " SUM(CASE WHEN c.is_total = 0 THEN o.value END) l, SUM(CASE WHEN c.is_total = 1 THEN o.value END) t"
                           f" FROM observations_age5 o JOIN age_classes c ON c.age_class = o.age_class WHERE o.dataset_key = {D5}"
                           " AND o.sex IN ('male','female') GROUP BY 1, 2, 3) WHERE l IS NOT t", 0),
            ("a1_vs_a5_total_ng", f"SELECT COUNT(*) FROM observations_age1 o WHERE o.dataset_key = {D1} AND NOT EXISTS (SELECT 1 FROM observations_age5 f"
                                  f" WHERE f.dataset_key = {D5} AND f.key_code = o.key_code AND f.reference_date = o.reference_date"
                                  " AND f.age_class = 'total' AND f.sex = o.sex AND f.value = o.total)", 0),
        ]
    else:
        ver.append(("a5_absent", f"SELECT COUNT(*) FROM {A5}", 0))
    ver_files = G.write_checks(OUT, "90_verify", ver)

    # 配列の和 = total（重いので年ごと）
    total_files = []
    for y in years:
        chk = [(f"total_{y}_ng",
                f"SELECT COUNT(*) FROM (SELECT total t, (SELECT SUM(j.value) FROM json_each(ages) j) s FROM {A1}"
                f" AND reference_date BETWEEN '{y}-01-01' AND '{y}-12-31') WHERE t IS NOT s", 0)]
        total_files += G.write_checks(OUT, f"92_total_{y}", chk)
    # 1歳を5歳に集計した値と5歳の照合（age5 を入れた場合だけ）
    cross_files = []
    if a5 is not None:
        bin_case = " ".join(f"WHEN j.key BETWEEN {lo} AND {hi} THEN '{lo}-{hi}'" for lo, hi in BINS5)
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
        f" (SELECT COUNT(*) FROM agg_age1_muni_month WHERE dataset_key = {D1}) AS agg_rows,"
        f" (SELECT COUNT(*) FROM areas WHERE muni_code = {q(MUNI)}) AS areas;\n", encoding="utf-8")

    # ---- R2
    R = ['$ErrorActionPreference = "Stop"']
    for f in files:
        p = RAW / f"{f['reference_date'][:4]}{f['reference_date'][5:7]}_jinkou.csv"
        R.append(f'Write-Host "R2: {f["reference_date"]}"')
        R.append(f'npx wrangler r2 object put "{G.BUCKET}/raw/{f["sha256"]}" --file "{p.as_posix()}"'
                 ' --content-type "text/csv; charset=utf-8" --remote | Out-Null')
        R.append('if ($LASTEXITCODE -ne 0) { throw "R2 upload failed: ' + f["sha256"] + '" }')
    R.append('Write-Host "R2: manifest.json"')
    R.append(f'npx wrangler r2 object put "{G.BUCKET}/meta/shinagawa/web1y/manifest.json"'
             f' --file "{(RAW / "manifest.json").as_posix()}" --content-type "application/json" --remote | Out-Null')
    R.append('if ($LASTEXITCODE -ne 0) { throw "R2 upload failed: manifest.json" }')
    G.write_ps(OUT / "r2_upload.ps1", R)

    # ---- 実行スクリプト
    head = G.ps_head(OUT).rstrip("\n").split("\n")
    checks_v = [f'Invoke-D1Check "$OUT/{n}" "検算"' for n in ver_files + total_files + cross_files]
    tail = ['Write-Host "=== 件数 ==="',
            'Invoke-D1Json ((Get-Content "$OUT/95_counts.sql" -Raw -Encoding UTF8).Trim()) | ForEach-Object { $_.results | Format-List | Out-Host }',
            'Show-D1Size "後"']
    X = ["param([switch]$SkipR2)"] + head + ['Show-D1Size "前"']
    X += [f'Invoke-D1Check "$OUT/{n}" "事前検査"' for n in pre_files]
    X += ['if (-not $SkipR2) { & "$OUT/r2_upload.ps1" } else { Write-Host "R2: スキップ" }']
    X += ['Invoke-D1File "$OUT/00_meta.sql"'] + [f'Invoke-D1File "$OUT/{n}"' for n in obs_files]
    X += checks_v + tail + ['Write-Host "[OK] 品川区の取り込みが完了しました"']
    G.write_ps(OUT / "run_load.ps1", X)
    G.write_ps(OUT / "verify.ps1", head + checks_v + tail + ['Write-Host "[OK] 検算が完了しました"'])

    print(f"[OK] 生成: {OUT}")
    print(f"  観測 age1 {len(a1):,}" + (f" / age5（導出） {len(a5):,}" if a5 is not None else " / age5 なし")
          + f" 行、基準日 {len(dates)}、原本 {len(files)}、町丁目 {len(areas)}")
    print(f"  SQL: 観測 {len(obs_files)} ファイル / 検査 "
          f"{len(pre_files) + len(ver_files) + len(total_files) + len(cross_files)} ファイル")
    return 0


if __name__ == "__main__":
    sys.exit(main())

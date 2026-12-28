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
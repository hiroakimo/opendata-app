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
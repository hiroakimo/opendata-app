-- =====================================================================
--  0011_age1_scheme_shinagawa.sql —— 品川区の1歳階級 scheme を追加
--
--  品川区「人口-例月表【町丁別、男女別、年齢別】」CSV（2018-01〜）
--    0〜120歳の各歳（120歳は「120歳以上」ではなく最小年齢=最大年齢=120）＋年齢不詳（備考=不詳）
--    → 122要素。上端は閉じている（age_hi=120）。
--  冪等。何度流しても安全。既存 scheme には触れない。
-- =====================================================================

WITH RECURSIVE n(i) AS (SELECT 0 UNION ALL SELECT i + 1 FROM n WHERE i < 120)
INSERT OR REPLACE INTO age1_schemes (age_scheme, idx, age_label, age_lo, age_hi, is_unknown)
SELECT 'y0-120_unk', i, CAST(i AS TEXT), i, i, 0 FROM n;
INSERT OR REPLACE INTO age1_schemes VALUES
  ('y0-120_unk', 121, 'unknown', NULL, NULL, 1);

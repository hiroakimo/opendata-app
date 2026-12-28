-- =====================================================================
--  0009_boundary_keys.sql —— 町丁目（areas.key_code）と境界ポリゴンの対応
--
--  設計方針
--    1. 取得データ側の key_code は書き換えない。地図との結合は対応表で持つ。
--       （例：港区 麻布狸穴町は key_code=13103012000、境界は 131030120）
--    2. 境界データは版（boundary_source）ごとに並べて持てるようにする。
--    3. 1つの key_code に複数の境界を対応づけられる。
--         role = primary : 値を描くポリゴン（key_code ごとに版内で1つ）
--         role = merged  : 値は primary 側に含まれている（例：板橋区 桜川二丁目）
--       付け替えは role の入れ替えだけで済み、観測値は再取り込み不要。
--    4. 既存テーブル・ビューには触れない（デモ保護）。
--  冪等。何度流しても安全。
-- =====================================================================

CREATE TABLE IF NOT EXISTS boundary_sources (
  boundary_source TEXT PRIMARY KEY,
  title           TEXT NOT NULL,
  vintage         TEXT,
  datum           TEXT,
  archive         TEXT,
  file_sha256     TEXT,          -- JSON {"dbf": ..., "shp": ...}
  license         TEXT,
  notes           TEXT
);

-- 境界ポリゴンの属性（KEY_CODE 単位。複数パートは集約済み）
CREATE TABLE IF NOT EXISTS boundary_units (
  boundary_source TEXT    NOT NULL,
  boundary_key    TEXT    NOT NULL,   -- e-Stat KEY_CODE（丁目あり11桁 / 丁目なし9桁）
  muni_code       TEXT    NOT NULL,   -- 6桁（検査数字つき）
  s_area          TEXT,
  s_name          TEXT,
  hcode           INTEGER,            -- 8101 町丁・字等 / 8154 水面 など
  parts           INTEGER,            -- ポリゴンのパート数
  census_pop      INTEGER,            -- 国勢調査人口（JINKO）
  census_hh       INTEGER,            -- 国勢調査世帯数（SETAI）
  area_m2         REAL,
  PRIMARY KEY (boundary_source, boundary_key)
);
CREATE INDEX IF NOT EXISTS idx_bu_muni ON boundary_units (boundary_source, muni_code);

CREATE TABLE IF NOT EXISTS area_boundary_keys (
  key_code        TEXT NOT NULL,      -- areas.key_code
  boundary_source TEXT NOT NULL,
  boundary_key    TEXT NOT NULL,
  muni_code       TEXT NOT NULL,
  role            TEXT NOT NULL,      -- primary / merged
  matched_by      TEXT NOT NULL,      -- key_rule+name / manual_reassign …
  note            TEXT,
  PRIMARY KEY (key_code, boundary_source, boundary_key)
);
CREATE INDEX IF NOT EXISTS idx_abk_boundary ON area_boundary_keys (boundary_source, boundary_key);
CREATE INDEX IF NOT EXISTS idx_abk_muni     ON area_boundary_keys (boundary_source, muni_code);

-- 地図の結合用：境界ポリゴン1つにつき1行。
--   値を描く町丁目（primary）があればその key_code、merged なら合算先の key_code を返す。
--   どちらもなければ（水面など）key_code は NULL。
DROP VIEW IF EXISTS v_boundary_join;
CREATE VIEW v_boundary_join AS
SELECT u.boundary_source, u.boundary_key, u.muni_code, u.s_name, u.hcode,
       u.census_pop, u.census_hh, u.area_m2,
       k.key_code, k.role, k.note
  FROM boundary_units u
  LEFT JOIN area_boundary_keys k
         ON k.boundary_source = u.boundary_source
        AND k.boundary_key    = u.boundary_key;
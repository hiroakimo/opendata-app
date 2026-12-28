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
# patch_itabashi_fetch.ps1
# 板橋区 町丁目別年齢別人口表：公開ページから114ファイルを順に取得し、形式を点検する
# 実行: リポジトリ直下（opendata-app）で  powershell -ExecutionPolicy Bypass -File .\patch_itabashi_fetch.ps1
#       再取得を強制する場合は末尾に -Refresh
param([switch]$Refresh)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$env:PYTHONIOENCODING = 'utf-8'

# --- 適用前チェック ---
if (-not (Test-Path .\pipeline -PathType Container)) { throw '[NG] リポジトリ直下で実行してください（pipeline\ がありません）' }
if (-not (Test-Path .\work\itabashi\web\links.csv)) { throw '[NG] work\itabashi\web\links.csv がありません（先に patch_itabashi_probe.ps1 を実行）' }
$nLinks = (Import-Csv .\work\itabashi\web\links.csv -Encoding UTF8 | Where-Object { $_.series -in '1歳','5歳' }).Count
if ($nLinks -ne 114) { Write-Host "[WARN] links.csv の対象件数が $nLinks 件です（前回は114件）" } else { Write-Host '[OK] links.csv 対象 114 件' }

$dir  = 'pipeline\wards\itabashi\web'
$path = Join-Path $dir 'fetch_raw.py'
New-Item -ItemType Directory -Force -Path $dir | Out-Null
if (Test-Path $path) { Write-Host "[INFO] 既存の $path を上書きします（冪等）" }

$code = @'
"""板橋区 町丁目別年齢別人口表：links.csv に載ったCSVを公開ページから順に取得し、形式を点検する

- 入力: work/itabashi/web/links.csv（probe_links.py の出力）
- 保存: work/itabashi/web/raw/{sha256}.csv（コンテンツアドレス。原本バイトのまま）
- 台帳: work/itabashi/web/manifest.csv（url → sha256 ほか）
- 点検: work/itabashi/web/inspect_summary.txt
- 冪等: manifest に同じURLがあり raw が存在し sha256 が一致すれば再取得しない（--refresh で強制）
実行: リポジトリ直下で  python pipeline/wards/itabashi/web/fetch_raw.py [--refresh]
"""
from __future__ import annotations

import csv
import hashlib
import io
import re
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, urlopen

USER_AGENT = "opendata-app/machinome (fetch; contact via project)"
WAIT_SEC = 3.0
BASE = Path("work/itabashi/web")
LINKS = BASE / "links.csv"
RAW = BASE / "raw"
MANIFEST = BASE / "manifest.csv"
SUMMARY = BASE / "inspect_summary.txt"
FIELDS = ["series", "ref_date", "file_name", "url", "bytes", "sha256", "fetched_at",
          "encoding", "bom", "n_lines", "n_cols_mode", "header_sig"]


def sha256(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def fetch(url: str) -> bytes:
    req = Request(url, headers={"User-Agent": USER_AGENT})
    with urlopen(req, timeout=60) as r:
        body = r.read()
        clen = r.headers.get("Content-Length")
    time.sleep(WAIT_SEC)
    if clen is not None and int(clen) != len(body):
        raise IOError(f"Content-Length不一致 header={clen} body={len(body)}")
    if not body:
        raise IOError("空のレスポンス")
    return body


def decode(b: bytes) -> tuple[str, str, bool]:
    bom = b.startswith(b"\xef\xbb\xbf")
    try:
        return b.decode("utf-8-sig"), "utf-8", bom
    except UnicodeDecodeError:
        return b.decode("cp932"), "cp932", bom


def header_sig(rows: list[list[str]], n: int = 3) -> str:
    """先頭n行を署名化（数字は#に置換して日付差を吸収）"""
    head = [",".join(c.strip() for c in r) for r in rows[:n]]
    return re.sub(r"[0-9０-９]+", "#", " | ".join(head))[:300]


def area_names(rows: list[list[str]]) -> list[str]:
    out = []
    for r in rows:
        v = r[0].strip() if r else ""
        if v and not re.fullmatch(r"[\d,.\-\s]+", v) and not v.endswith("現在"):
            out.append(v)
    return out


def load_manifest() -> dict[tuple[str, str, str], dict]:
    if not MANIFEST.exists():
        return {}
    with MANIFEST.open(encoding="utf-8-sig", newline="") as f:
        return {(r["series"], r["ref_date"], r["url"]): r for r in csv.DictReader(f)}


def main() -> int:
    refresh = "--refresh" in sys.argv
    if not Path("pipeline").is_dir():
        print("[NG] リポジトリ直下で実行してください（pipeline/ が見つかりません）")
        return 2
    if not LINKS.exists():
        print(f"[NG] {LINKS} がありません。先に probe_links.py を実行してください")
        return 2
    with LINKS.open(encoding="utf-8-sig", newline="") as f:
        links = [r for r in csv.DictReader(f) if r["series"] in ("1歳", "5歳") and r["ref_date"]]
    print(f"[OK] 対象 {len(links)} 件（1歳 {sum(r['series']=='1歳' for r in links)} / "
          f"5歳 {sum(r['series']=='5歳' for r in links)}）")
    if not links:
        print("[NG] 対象が0件です。links.csv を確認してください")
        return 1

    RAW.mkdir(parents=True, exist_ok=True)
    old = load_manifest()
    rows_out, parsed = [], {}
    n_new = n_skip = n_err = 0
    for i, l in enumerate(sorted(links, key=lambda r: (r["series"], r["ref_date"])), 1):
        url = l["url"]
        key = (l["series"], l["ref_date"], url)
        prev = old.get(key)
        body = None
        if prev and not refresh:
            p = RAW / f"{prev['sha256']}.csv"
            if p.exists():
                b = p.read_bytes()
                if sha256(b) == prev["sha256"]:
                    body, fetched_at = b, prev["fetched_at"]
                    n_skip += 1
        if body is None:
            try:
                body = fetch(url)
            except Exception as e:  # noqa: BLE001
                print(f"[NG] {l['series']} {l['ref_date']} {url} : {e}")
                n_err += 1
                continue
            fetched_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
            h = sha256(body)
            p = RAW / f"{h}.csv"
            if not p.exists():
                tmp = p.with_suffix(".tmp")
                tmp.write_bytes(body)
                if sha256(tmp.read_bytes()) != h:
                    tmp.unlink()
                    print(f"[NG] 書き込み後のsha256不一致: {url}")
                    n_err += 1
                    continue
                tmp.replace(p)
            n_new += 1
            if n_new % 10 == 0:
                print(f"    … 取得 {n_new} 件（{i}/{len(links)}）")

        text, enc, bom = decode(body)
        rows = list(csv.reader(io.StringIO(text)))
        ncols = Counter(len(r) for r in rows if any(c.strip() for c in r))
        parsed[(l["series"], l["ref_date"])] = rows
        rows_out.append({
            "series": l["series"], "ref_date": l["ref_date"], "file_name": l["file_name"],
            "url": url, "bytes": len(body), "sha256": sha256(body), "fetched_at": fetched_at,
            "encoding": enc, "bom": int(bom), "n_lines": len(rows),
            "n_cols_mode": ncols.most_common(1)[0][0] if ncols else 0,
            "header_sig": header_sig(rows),
        })

    # manifest は取得できた行で書き直す（失敗行は前回分を残す）
    got = {(r["series"], r["ref_date"], r["url"]) for r in rows_out}
    keep = [r for k, r in old.items() if k not in got]
    with MANIFEST.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(sorted(rows_out + keep, key=lambda r: (r["series"], r["ref_date"])))
    print(f"[OK] 新規取得 {n_new} / 再利用 {n_skip} / 失敗 {n_err}")

    # ---- 点検 ----
    L = []
    for s in ("1歳", "5歳"):
        rs = [r for r in rows_out if r["series"] == s]
        if not rs:
            continue
        L.append(f"===== {s}刻み（{len(rs)} 件） =====")
        L.append("文字コード: " + ", ".join(f"{k}×{v}" for k, v in
                 Counter(f"{r['encoding']}{'(BOM)' if r['bom'] else ''}" for r in rs).items()))
        L.append("列数(最頻): " + ", ".join(f"{k}列×{v}" for k, v in sorted(Counter(r["n_cols_mode"] for r in rs).items())))
        L.append("行数: " + ", ".join(f"{k}行×{v}" for k, v in sorted(Counter(r["n_lines"] for r in rs).items())))
        L.append("先頭3行の形（数字→#）:")
        sigs = defaultdict(list)
        for r in rs:
            sigs[r["header_sig"]].append(r["ref_date"])
        for sig, ds in sigs.items():
            L.append(f"  [{len(ds)}件 {min(ds)}〜{max(ds)}] {sig}")
        # 町丁目名の出入り
        prev_names, prev_d = None, None
        for r in rs:
            names = area_names(parsed[(s, r["ref_date"])])
            if prev_names is not None and names != prev_names:
                a, b = set(names), set(prev_names)
                add, rem = sorted(a - b), sorted(b - a)
                note = "順序のみ変化" if not add and not rem else f"追加{add[:5]} 削除{rem[:5]}"
                L.append(f"  名称列の変化 {prev_d}→{r['ref_date']}: {note}")
            prev_names, prev_d = names, r["ref_date"]
        # 最古と最新の先頭行
        for r in (rs[0], rs[-1]):
            L.append(f"--- {r['ref_date']} {r['file_name']} 先頭6行 ---")
            for row in parsed[(s, r["ref_date"])][:6]:
                L.append("  " + ",".join(row)[:220])
    # 同一内容が別の月に出ていないか
    by_hash = defaultdict(list)
    for r in rows_out:
        by_hash[r["sha256"]].append(f"{r['series']}{r['ref_date']}")
    dups = [v for v in by_hash.values() if len(v) > 1]
    L.append(f"同一バイト列が複数の月に使われている: {len(dups)} 組")
    for v in dups:
        L.append("  " + " = ".join(v))

    SUMMARY.write_text("\n".join(L) + "\n", encoding="utf-8")
    print("----- inspect -----")
    print("\n".join(L))
    print(f"[OK] 出力: {MANIFEST} / {SUMMARY} / {RAW}\\")
    return 1 if n_err else 0


if __name__ == "__main__":
    sys.exit(main())
'@

[System.IO.File]::WriteAllText((Resolve-Path -LiteralPath $dir).Path + '\fetch_raw.py', $code, (New-Object System.Text.UTF8Encoding $false))

# --- 適用後チェック ---
& python -m py_compile $path
if ($LASTEXITCODE -ne 0) { throw "[NG] 構文チェック失敗: $path" }
if (-not (Select-String -Path $path -Pattern 'def main\(\)' -Quiet)) { throw "[NG] 書き込み内容が不完全です: $path" }
Write-Host "[OK] 適用後チェック: $path（構文OK）"

# --- 実行（1秒間隔で約2分） ---
$pyArgs = @($path)
if ($Refresh) { $pyArgs += '--refresh' }
& python @pyArgs
if ($LASTEXITCODE -ne 0) { throw "[NG] 取得または点検で失敗がありました（exit $LASTEXITCODE）。上のログを確認してください" }

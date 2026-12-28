# patch_itabashi_probe.ps1
# 板橋区 町丁目別年齢別人口表：公開ページのリンク一覧プローブを配置して実行する
# 実行: リポジトリ直下で  powershell -ExecutionPolicy Bypass -File .\patch_itabashi_probe.ps1
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$env:PYTHONIOENCODING = 'utf-8'

# --- 適用前チェック ---
if (-not (Test-Path .\pipeline -PathType Container)) { throw '[NG] リポジトリ直下で実行してください（pipeline\ がありません）' }
$py = (Get-Command python -ErrorAction SilentlyContinue)
if (-not $py) { throw '[NG] python が見つかりません' }
Write-Host "[OK] 適用前チェック: pipeline\ あり / $(& python --version)"

$dir  = 'pipeline\wards\itabashi\web'
$path = Join-Path $dir 'probe_links.py'
New-Item -ItemType Directory -Force -Path $dir | Out-Null
if (Test-Path $path) { Write-Host "[INFO] 既存の $path を上書きします（冪等）" }

$code = @'
"""板橋区 町丁目別年齢別人口表：公開ページからリンク一覧を作るプローブ

- 取得するのはHTMLページのみ（インデックス1枚＋年別ページ）。CSV本体は取得しない。
- 基準日はリンク文字列（「令和8年9月1日 …（1歳刻み）」）から判定する。
  ファイル名は公開日ベースのため、基準日の判定には使わない。
- 出力: work/itabashi/web/links.csv, work/itabashi/web/probe_summary.txt
実行: リポジトリ直下で  python pipeline/wards/itabashi/web/probe_links.py
"""
from __future__ import annotations

import csv
import re
import sys
import time
import unicodedata
from collections import Counter
from datetime import date
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlparse
from urllib.request import Request, urlopen

INDEX_URL = "https://www.city.itabashi.tokyo.jp/kusei/shiryo/toukei/jinko/1038099/index.html"
USER_AGENT = "opendata-app/machinome (link probe; contact via project)"
WAIT_SEC = 1.0          # ページ取得の間隔（区のサーバーに負荷をかけない）
START = (2022, 1)       # 区の掲載開始（令和4年1月分）
OUT_DIR = Path("work/itabashi/web")
GAP_WARN_DAYS = 10      # ファイル名日付と基準日の差の許容

YEAR_PAGE_RE = re.compile(r"令和(\d+|元)年\s*町丁目別年齢別人口表")
ITEM_RE = re.compile(r"令和(\d+|元)年(\d+)月(\d+)日.*?町丁目別年齢別人口表.*?\((\d+)歳刻み\)")
FNAME_STRICT_RE = re.compile(r"^(od)?(\d{8})\.csv$", re.IGNORECASE)
FNAME_DATE_RE = re.compile(r"(\d{8})")


class LinkParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str]] = []
        self._href: str | None = None
        self._buf: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self._href = dict(attrs).get("href")
            self._buf = []

    def handle_data(self, data):
        if self._href is not None:
            self._buf.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._href is not None:
            self.links.append((self._href, " ".join("".join(self._buf).split())))
            self._href = None


def fetch(url: str) -> str:
    req = Request(url, headers={"User-Agent": USER_AGENT})
    with urlopen(req, timeout=30) as r:
        raw = r.read()
        charset = r.headers.get_content_charset() or "utf-8"
    time.sleep(WAIT_SEC)
    return raw.decode(charset, errors="replace")


def links_of(html: str, base: str) -> list[tuple[str, str]]:
    p = LinkParser()
    p.feed(html)
    return [(urljoin(base, h), t) for h, t in p.links if h]


def nfkc(s: str) -> str:
    return unicodedata.normalize("NFKC", s)


def reiwa(y: str) -> int:
    return 2018 + (1 if y == "元" else int(y))


def month_range(start: tuple[int, int], end: tuple[int, int]) -> list[tuple[int, int]]:
    y, m = start
    out = []
    while (y, m) <= end:
        out.append((y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def main() -> int:
    if not Path("pipeline").is_dir():
        print("[NG] リポジトリ直下で実行してください（pipeline/ が見つかりません）")
        return 2

    # 1) インデックスから年別ページ
    index_html = fetch(INDEX_URL)
    year_pages: dict[str, tuple[int, str]] = {}
    for url, text in links_of(index_html, INDEX_URL):
        m = YEAR_PAGE_RE.search(nfkc(text))
        if m and "/1038099/" in url and url.endswith(".html") and url != INDEX_URL:
            year_pages.setdefault(url, (reiwa(m.group(1)), text))
    if not year_pages:
        print("[NG] 年別ページのリンクが見つかりません（ページ構成が変わった可能性）")
        return 1
    print(f"[OK] 年別ページ {len(year_pages)} 件: "
          + ", ".join(str(y) for y, _ in sorted(year_pages.values())))

    # 2) 各年別ページのCSVリンク
    rows = []
    for page_url, (page_year, page_label) in sorted(year_pages.items(), key=lambda kv: kv[1][0]):
        html = fetch(page_url)
        n_before = len(rows)
        for url, text in links_of(html, page_url):
            path = urlparse(url).path
            t = nfkc(text)
            m = ITEM_RE.search(t)
            if not m and ".csv" not in path.lower():
                continue
            fname = path.rsplit("/", 1)[-1]
            flags = []
            ref = None
            series = ""
            if m:
                try:
                    ref = date(reiwa(m.group(1)), int(m.group(2)), int(m.group(3)))
                except ValueError:
                    flags.append("基準日が不正")
                series = f"{m.group(4)}歳"
            else:
                flags.append("リンク文字列から基準日を読めない")

            fd = None
            dm = FNAME_DATE_RE.search(fname)
            if dm:
                try:
                    fd = date(int(dm.group(1)[:4]), int(dm.group(1)[4:6]), int(dm.group(1)[6:]))
                except ValueError:
                    flags.append("ファイル名の日付が不正")
            strict = FNAME_STRICT_RE.match(fname)
            if not strict:
                flags.append("ファイル名が想定外の形")
            has_od = fname.lower().startswith("od")
            if series == "5歳" and not has_od or series == "1歳" and has_od:
                flags.append("od接頭辞と刻みが不一致")
            if series not in ("", "1歳", "5歳"):
                flags.append("想定外の刻み")

            gap = ""
            if ref and fd:
                gap = (fd - ref).days
                if gap < 0 or gap > GAP_WARN_DAYS:
                    flags.append("ファイル名日付と基準日の差が大きい")
            if ref and ref.year != page_year:
                flags.append("年別ページと基準年が不一致")
            if ref and ref.day != 1:
                flags.append("基準日が1日でない")

            rows.append({
                "series": series,
                "ref_date": ref.isoformat() if ref else "",
                "page_year": page_year,
                "file_name": fname,
                "file_name_date": fd.isoformat() if fd else "",
                "gap_days": gap,
                "flags": ";".join(flags),
                "link_text": text,
                "url": url,
                "year_page_url": page_url,
            })
        print(f"[OK] {page_year}年: CSVリンク {len(rows) - n_before} 件")

    # 3) 集計と欠け・重複の確認
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    rows.sort(key=lambda r: (r["series"], r["ref_date"], r["file_name"]))
    out_csv = OUT_DIR / "links.csv"
    with out_csv.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()) if rows else ["series"])
        w.writeheader()
        w.writerows(rows)

    refs = [date.fromisoformat(r["ref_date"]) for r in rows if r["ref_date"]]
    lines = []
    if refs:
        latest = max(refs)
        expected = month_range(START, (latest.year, latest.month))
        lines.append(f"期待範囲: {START[0]}-{START[1]:02d} 〜 {latest:%Y-%m}（{len(expected)} か月）")
        for s in ("1歳", "5歳"):
            got = Counter((date.fromisoformat(r["ref_date"]).year, date.fromisoformat(r["ref_date"]).month)
                          for r in rows if r["series"] == s and r["ref_date"])
            missing = [f"{y}-{m:02d}" for y, m in expected if (y, m) not in got]
            dup = [f"{y}-{m:02d}×{c}" for (y, m), c in sorted(got.items()) if c > 1]
            extra = [f"{y}-{m:02d}" for (y, m) in sorted(got) if (y, m) not in expected]
            lines.append(f"[{s}] {sum(got.values())} 件 / 欠け {len(missing)} / 重複 {len(dup)}")
            if missing:
                lines.append(f"    欠け: {', '.join(missing)}")
            if dup:
                lines.append(f"    重複: {', '.join(dup)}")
            if extra:
                lines.append(f"    範囲外: {', '.join(extra)}")
    flagged = [r for r in rows if r["flags"]]
    lines.append(f"フラグ付き: {len(flagged)} 件")
    for r in flagged:
        lines.append(f"    {r['series'] or '?'} {r['ref_date'] or '?'} {r['file_name']} : {r['flags']}")
    gaps = Counter(r["gap_days"] for r in rows if r["gap_days"] != "")
    lines.append("ファイル名日付−基準日（日）の分布: "
                 + ", ".join(f"{k}日×{v}" for k, v in sorted(gaps.items())))

    summary = "\n".join(lines)
    (OUT_DIR / "probe_summary.txt").write_text(summary + "\n", encoding="utf-8")
    print("----- summary -----")
    print(summary)
    print(f"[OK] 出力: {out_csv} / {OUT_DIR / 'probe_summary.txt'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
'@

# BOMなしUTF-8で書き込み
[System.IO.File]::WriteAllText((Resolve-Path -LiteralPath $dir).Path + '\probe_links.py', $code, (New-Object System.Text.UTF8Encoding $false))

# --- 適用後チェック ---
& python -m py_compile $path
if ($LASTEXITCODE -ne 0) { throw "[NG] 構文チェック失敗: $path" }
$hasMain = Select-String -Path $path -Pattern 'def main\(\)' -Quiet
if (-not $hasMain) { throw "[NG] 書き込み内容が不完全です: $path" }
Write-Host "[OK] 適用後チェック: $path（構文OK）"

# --- 実行（HTMLページのみ取得。CSV本体は取得しない） ---
& python $path
if ($LASTEXITCODE -ne 0) { throw "[NG] プローブが異常終了しました（exit $LASTEXITCODE）" }

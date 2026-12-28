"""品川区 人口-例月表CSV を links.json に沿って取得する。

置き場所（案）: pipeline/wards/shinagawa/web1y/fetch_raw.py
実行: python pipeline/wards/shinagawa/web1y/fetch_raw.py [--force] [--only 202607,202608]
入力: work/shinagawa/web1y/links.json
出力: work/shinagawa/web1y/raw/{ym}_jinkou.csv   （保存名は ym で統一）
      work/shinagawa/web1y/raw/manifest.json      （元URL・sha256・サイズ・取得日時）

- 3秒間隔。取得済み（manifest の sha256 とファイルが一致）はスキップ＝再実行しても同じ結果
- URL の [ ] などはパス部分だけエンコードして取得（202507/202508 対策）
- 一時ファイル(.part)に書いてから置き換えるので、途中で止まっても壊れたファイルは残らない
- HTML のエラーページが返ってきた場合は失敗扱い
"""
import argparse
import datetime as dt
import hashlib
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote, urlsplit, urlunsplit

BASE = Path("work/shinagawa/web1y")
LINKS = BASE / "links.json"
RAW = BASE / "raw"
MANIFEST = RAW / "manifest.json"
INTERVAL = 3.0
RETRIES = 3
UA = "machinome-fetch/1.0"


def safe_url(url):
    s = urlsplit(url)
    return urlunsplit((s.scheme, s.netloc, quote(s.path, safe="/%"), s.query, s.fragment))


def sha256(b):
    return hashlib.sha256(b).hexdigest()


def load_manifest():
    if MANIFEST.exists():
        return json.loads(MANIFEST.read_text(encoding="utf-8"))
    return {}


def save_manifest(m):
    tmp = MANIFEST.with_suffix(".json.part")
    tmp.write_text(json.dumps(dict(sorted(m.items())), ensure_ascii=False, indent=1),
                   encoding="utf-8")
    tmp.replace(MANIFEST)


def fetch(url):
    last = None
    for i in range(RETRIES):
        try:
            req = urllib.request.Request(safe_url(url), headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, r.headers.get("Content-Type", ""), r.read()
        except (urllib.error.URLError, TimeoutError) as e:
            last = e
            if isinstance(e, urllib.error.HTTPError) and e.code == 404:
                break
            time.sleep(INTERVAL * (i + 2))
    raise RuntimeError(f"{url}: {last}")


def looks_like_html(body):
    head = body[:512].lstrip(b"\xef\xbb\xbf").lstrip().lower()
    return head.startswith(b"<!doctype") or head.startswith(b"<html") or head.startswith(b"<")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true", help="取得済みも取り直す")
    ap.add_argument("--only", default="", help="対象月をカンマ区切りで指定")
    args = ap.parse_args()

    links = json.loads(LINKS.read_text(encoding="utf-8"))["links"]
    only = {int(x) for x in args.only.split(",") if x.strip()}
    if only:
        links = [l for l in links if l["ym"] in only]

    RAW.mkdir(parents=True, exist_ok=True)
    manifest = load_manifest()
    ok = skip = 0
    failed = []
    first = True

    for l in links:
        ym, url = l["ym"], l["url"]
        dest = RAW / f"{ym}_jinkou.csv"
        rec = manifest.get(str(ym))
        if (not args.force and rec and dest.exists()
                and rec.get("url") == url and sha256(dest.read_bytes()) == rec.get("sha256")):
            skip += 1
            continue

        if not first:
            time.sleep(INTERVAL)
        first = False

        try:
            status, ctype, body = fetch(url)
            if not body:
                raise RuntimeError("empty body")
            if looks_like_html(body):
                raise RuntimeError(f"HTML returned (Content-Type={ctype})")
        except Exception as e:  # noqa: BLE001
            failed.append((ym, str(e)))
            print(f"  NG   {ym}  {e}")
            continue

        part = dest.with_suffix(".csv.part")
        part.write_bytes(body)
        part.replace(dest)
        manifest[str(ym)] = {
            "url": url,
            "file": dest.name,
            "bytes": len(body),
            "sha256": sha256(body),
            "bom": body.startswith(b"\xef\xbb\xbf"),
            "content_type": ctype,
            "http_status": status,
            "fetched_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        }
        save_manifest(manifest)
        ok += 1
        print(f"  OK   {ym}  {len(body):>9,} bytes")

    print(f"fetched={ok} skipped={skip} failed={len(failed)} total={len(links)}")
    if failed:
        for ym, msg in failed:
            print(f"  FAIL {ym}: {msg}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""江東区「町丁別・年齢別・男女別人口（毎月1日現在）」の取得元を月ごとに決める（ダウンロードはしない）

置き場所  pipeline/wards/koto/ckan1y/probe_links.py
実行      python pipeline/wards/koto/ckan1y/probe_links.py [--head]
出力      work/koto/ckan1y/links.json（既存は links.json.bak に退避）

方針
  CKAN（name:t131083d*、タイトル一致の全データセット）を優先し、CKANに無い月だけ区Webで補う。
  対象月はファイル名の6桁（..._chouchoubetu_YYYYMM.csv）で決め、リンク文字列の基準日と食い違えば WARN。
  --head を付けると両方の Content-Length を取り、CKANの size と比べる（1秒間隔）。
"""
import argparse, json, re, sys, time
from datetime import date
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin

import requests

sys.stdout.reconfigure(encoding="utf-8")

CKAN = "https://catalog.data.metro.tokyo.lg.jp"
CODE = "131083"
TITLE = "町丁別・年齢別・男女別人口"
WEB = "https://www.city.koto.lg.jp/101020/chouchou-nenrei-danjo-gaikokujin.html"
UA = {"User-Agent": "machinome-probe/0.1 (+https://github.com/hiroakimo/opendata-app)"}
OUT = Path("work/koto/ckan1y/links.json")

RE_YM = re.compile(r"_chouchoubetu_(\d{4})(\d{2})\.csv$", re.I)
RE_DATE = re.compile(r"(令和|平成)\s*(\d+|元)年\s*(\d+)月\s*(\d+)日現在")
ERA = {"令和": 2018, "平成": 1988}


def wareki(text):
    m = RE_DATE.search(text or "")
    if not m:
        return None
    era, y, mo, d = m.groups()
    return date(ERA[era] + (1 if y == "元" else int(y)), int(mo), int(d)).isoformat()


def ym_of(url):
    m = RE_YM.search(url or "")
    return f"{m.group(1)}-{m.group(2)}" if m else None


def get(url, **kw):
    r = requests.get(url, headers=UA, timeout=60, **kw)
    r.raise_for_status()
    return r


def ckan_resources():
    pkgs, start = [], 0
    while True:
        res = get(f"{CKAN}/api/3/action/package_search",
                  params={"q": f"name:t{CODE}d*", "rows": 100, "start": start}).json()["result"]
        pkgs += res["results"]
        start += 100
        if start >= res["count"] or not res["results"]:
            break
        time.sleep(0.5)
    pkgs = [p for p in pkgs if p["name"].startswith(f"t{CODE}d") and TITLE in (p.get("title") or "")]
    rows = []
    for p in pkgs:
        for r in p.get("resources", []):
            rows.append({"package": p["name"], "resource_id": r.get("id"), "name": r.get("name"),
                         "url": r.get("url"), "ym": ym_of(r.get("url")),
                         "ref_date": wareki(r.get("name")), "last_modified": r.get("last_modified"),
                         "size": r.get("size"), "format": (r.get("format") or "").upper()})
    return pkgs, rows


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links, self._href, self._text = [], None, []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self._href, self._text = dict(attrs).get("href"), []

    def handle_data(self, data):
        if self._href is not None:
            self._text.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._href is not None:
            self.links.append((self._href, "".join(self._text).strip()))
            self._href = None


def web_links():
    p = Links()
    p.feed(get(WEB).content.decode("utf-8", errors="replace"))
    rows = []
    for href, text in p.links:
        url = urljoin(WEB, href)
        if url.lower().endswith(".csv") and TITLE in text:
            rows.append({"url": url, "text": text, "ym": ym_of(url), "ref_date": wareki(text)})
    return rows


def head_len(url):
    try:
        r = requests.head(url, headers=UA, timeout=60, allow_redirects=True)
        return int(r.headers.get("Content-Length")) if r.ok and r.headers.get("Content-Length") else None
    except requests.RequestException:
        return None


def months(a, b):
    y, m = map(int, a.split("-"))
    while f"{y:04d}-{m:02d}" <= b:
        yield f"{y:04d}-{m:02d}"
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--head", action="store_true")
    args = ap.parse_args()

    pkgs, ck = ckan_resources()
    wb = web_links()
    print(f"CKAN: {len(pkgs)}データセット {len(ck)}リソース / 区Web: {len(wb)}リンク")
    for p in pkgs:
        print(f"  {p['name']}  リソース{len(p.get('resources', []))}本")
    if not ck and not wb:
        sys.exit("中止: リンクが1件も取れません")

    warn = []
    for r in ck + wb:
        if r["ym"] is None:
            warn.append(f"ファイル名から月が取れない: {r['url']}")
    ck = [r for r in ck if r["ym"]]
    wb = [r for r in wb if r["ym"]]

    yms = sorted({r["ym"] for r in ck + wb})
    plan, missing = [], []
    for ym in months(yms[0], yms[-1]):
        c = [r for r in ck if r["ym"] == ym]
        w = [r for r in wb if r["ym"] == ym]
        if len(c) > 1:
            warn.append(f"{ym}: CKANに{len(c)}本（{', '.join(x['package'] for x in c)}）→ 区Webを採用")
        if len(w) > 1:
            warn.append(f"{ym}: 区Webに{len(w)}本")
        if len(c) == 1:
            src, pick = "ckan", c[0]
        elif w:
            src, pick = "web", w[0]
        else:
            missing.append(ym)
            continue
        ref = pick.get("ref_date") or (w[0]["ref_date"] if w else None)
        if ref is None:
            warn.append(f"{ym}: 基準日が読めない")
        elif ref[:7] != ym or ref[8:] != "01":
            warn.append(f"{ym}: 基準日 {ref}（ファイル名の月・1日と不一致）")
        same = bool(c and w and c[0]["url"].rsplit("/", 1)[-1] == w[0]["url"].rsplit("/", 1)[-1])
        row = {"ym": ym, "ref_date": ref, "source": src, "url": pick["url"],
               "ckan": c, "web": w[0]["url"] if w else None, "same_filename": same}
        if args.head:
            row["len_ckan"] = head_len(c[0]["url"]) if len(c) == 1 else None
            time.sleep(1)
            row["len_web"] = head_len(w[0]["url"]) if w else None
            time.sleep(1)
            if row["len_ckan"] and row["len_web"] and row["len_ckan"] != row["len_web"]:
                warn.append(f"{ym}: サイズ差 CKAN {row['len_ckan']} / 区Web {row['len_web']}")
        plan.append(row)

    print(f"\n期間 {yms[0]} 〜 {yms[-1]}  採用 {len(plan)}か月"
          f"（CKAN {sum(r['source'] == 'ckan' for r in plan)} / 区Web {sum(r['source'] == 'web' for r in plan)}）")
    print("月  基準日      取得元  CKAN本数  区Web  ファイル名一致")
    for r in plan:
        print(f"{r['ym']}  {r['ref_date']}  {r['source']:<5}  {len(r['ckan'])}  "
              f"{'有' if r['web'] else '無'}  {'○' if r['same_filename'] else '-'}")
    for m in missing:
        print(f"[ERROR] {m}: どちらにも無い")
    for w in warn:
        print(f"[WARN] {w}")

    OUT.parent.mkdir(parents=True, exist_ok=True)
    if OUT.exists():
        OUT.replace(OUT.with_suffix(".json.bak"))
    OUT.write_text(json.dumps({"ward": CODE, "packages": [p["name"] for p in pkgs],
                               "plan": plan, "missing": missing, "warn": warn},
                              ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n書き出し: {OUT}")
    if missing:
        sys.exit(1)


if __name__ == "__main__":
    main()

"""品川区 人口-例月表【町丁別、男女別、年齢別】CSV のリンク一覧を作る。

置き場所（案）: pipeline/wards/shinagawa/web1y/probe_links.py
実行: リポジトリ直下から  python pipeline/wards/shinagawa/web1y/probe_links.py
出力: work/shinagawa/web1y/links.json

URL は組み立てず、リンク文字列「YYYY年M月1日現在」から対象月を決める。
（202607.jinkou.csv / 202507_jinkou[1].csv / 202401 だけ別フォルダ などの不揃いがあるため）
"""
import json
import re
import sys
import urllib.request
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlparse, unquote

PAGE = ("https://www.city.shinagawa.tokyo.jp/PC/kuseizyoho/kuseizyoho-siryo/"
        "kuseizyoho-siryo-toukei/20240216143537.html")
OUT = Path("work/shinagawa/web1y/links.json")
FIRST_YM = 201801
TEXT_RE = re.compile(r"(\d{4})年(\d{1,2})月1日現在")


class LinkParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links, self._href, self._buf = [], None, []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self._href, self._buf = dict(attrs).get("href"), []

    def handle_data(self, data):
        if self._href is not None:
            self._buf.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._href is not None:
            self.links.append((self._href, "".join(self._buf).strip()))
            self._href = None


def month_iter(start, end):
    y, m = divmod(start, 100)
    while y * 100 + m <= end:
        yield y * 100 + m
        m += 1
        if m == 13:
            y, m = y + 1, 1


def main():
    req = urllib.request.Request(PAGE, headers={"User-Agent": "machinome-probe/1.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        charset = r.headers.get_content_charset() or "utf-8"
        html = r.read().decode(charset, errors="replace")

    p = LinkParser()
    p.feed(html)

    rows, seen = [], {}
    for href, text in p.links:
        mt = TEXT_RE.search(text)
        if not mt or not href or not href.lower().endswith(".csv"):
            continue
        ym = int(mt.group(1)) * 100 + int(mt.group(2))
        url = urljoin(PAGE, href)
        path = unquote(urlparse(url).path)
        base = path.rsplit("/", 1)[-1]
        notes = []
        if base != f"{ym}_jinkou.csv":
            notes.append(f"filename:{base}")
        mdir = re.search(r"/contentshozon(\d{4})?/", path)
        if not mdir:
            notes.append("dir:not_contentshozon")
        elif mdir.group(1) and int(mdir.group(1)) != ym // 100:
            notes.append(f"dir_year:{mdir.group(1)}")
        seen.setdefault(ym, []).append(url)
        rows.append({"ym": ym, "url": url, "link_text": text, "note": ";".join(notes)})

    rows.sort(key=lambda r: r["ym"])
    dups = {ym: u for ym, u in seen.items() if len(u) > 1}
    last = max(seen) if seen else FIRST_YM
    gaps = [ym for ym in month_iter(FIRST_YM, last) if ym not in seen]

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({"page": PAGE, "count": len(rows), "links": rows},
                              ensure_ascii=False, indent=1), encoding="utf-8")

    print(f"links={len(rows)}  range={rows[0]['ym'] if rows else '-'}..{last}")
    for r in rows:
        if r["note"]:
            print(f"  NOTE {r['ym']}: {r['note']}")
    if dups:
        print(f"  DUP  {dups}")
    if gaps:
        print(f"  GAP  {gaps}")
    print(f"-> {OUT}")
    return 1 if (dups or gaps) else 0


if __name__ == "__main__":
    sys.exit(main())

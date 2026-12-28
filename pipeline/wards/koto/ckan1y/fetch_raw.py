"""江東区の原本を公開ページから順に取得し、CKANと区Webの中身を月ごとに突き合わせる

置き場所  pipeline/wards/koto/ckan1y/fetch_raw.py
前提      probe_links.py 実行済み（work/koto/ckan1y/links.json）
実行      python pipeline/wards/koto/ckan1y/fetch_raw.py [--refresh] [--verify]
取得済みの扱い
  CKANの last_modified が台帳より新しい／異なる → 取り直す
  HEAD が Last-Modified か Content-Length を返し、台帳と違う → 取り直す
  --verify  取得済みも全部取り直し、中身が変わっていないかSHA256で確かめる
  --refresh 取得済みを無視して全部取り直す（--verify と同じ動きで、差分報告も行う）
出力      work/koto/ckan1y/raw/{sha256}.csv   原本（取得済みはスキップ。--refresh で取り直し）
          work/koto/ckan1y/manifest.json      URLごとの台帳と、月ごとの採用結果（既存は .bak に退避）
          work/koto/ckan1y/compare.csv        月ごとの突き合わせ一覧
採用ルール
  CKANと区Webが同一（バイト一致、または BOM・改行の違いだけ）→ CKAN
  片方しかない → その片方
  CKAN版が区Web版の先頭部分と一致して短い（途中で切れている）→ 区Web
  中身が違う → 採用しない（HOLD）。終了コード 2
"""
import argparse, csv, hashlib, json, sys, time
from datetime import datetime, timezone
from pathlib import Path

import requests

sys.stdout.reconfigure(encoding="utf-8")

BASE = Path("work/koto/ckan1y")
LINKS, RAW, MAN, CMP = BASE / "links.json", BASE / "raw", BASE / "manifest.json", BASE / "compare.csv"
UA = {"User-Agent": "machinome-fetch/0.1 (+https://github.com/hiroakimo/opendata-app)"}
WAIT = 3
BOM = b"\xef\xbb\xbf"


def norm(b):
    """BOM と改行の違いを除いた比較用ハッシュ"""
    if b.startswith(BOM):
        b = b[3:]
    return hashlib.sha256(b.replace(b"\r\n", b"\n").rstrip(b"\n")).hexdigest()


def encoding_of(b):
    if b.startswith(BOM):
        return "utf-8-sig"
    try:
        b.decode("utf-8")
        return "utf-8"
    except UnicodeDecodeError:
        return "cp932"


def profile(b):
    enc = encoding_of(b)
    body = b[3:] if b.startswith(BOM) else b
    lines = body.replace(b"\r\n", b"\n").rstrip(b"\n").split(b"\n")
    dec = "utf-8" if enc.startswith("utf-8") else "cp932"
    return {"bytes": len(b), "bom": b.startswith(BOM), "encoding": enc,
            "crlf": b.count(b"\r\n"), "ends_with_eol": b.endswith(b"\n"),
            "lines": len(lines), "norm_sha256": norm(b),
            "header": lines[0].decode(dec, errors="replace")[:300],
            "last_line": lines[-1].decode(dec, errors="replace")[:200]}


def head_meta(sess, url):
    """差し替え判定用に Last-Modified と Content-Length を見る（返らないサーバーもある）"""
    try:
        r = sess.head(url, timeout=60, allow_redirects=True)
        if not r.ok:
            return {}
        return {k: v for k, v in (("http_last_modified", r.headers.get("Last-Modified")),
                                  ("content_length", r.headers.get("Content-Length"))) if v}
    except requests.RequestException:
        return {}


def stale(sess, prev, meta):
    """取得済みを取り直すべきか。理由を返す（不要なら None）"""
    lm = meta.get("ckan_last_modified")
    if lm and prev.get("ckan_last_modified") and lm != prev["ckan_last_modified"]:
        return f"CKANの更新日時が変わった（{prev['ckan_last_modified']} → {lm}）"
    if lm and not prev.get("ckan_last_modified"):
        return "台帳にCKANの更新日時が無い"
    h = head_meta(sess, prev["url"])
    if h.get("http_last_modified") and prev.get("http_last_modified") \
            and h["http_last_modified"] != prev["http_last_modified"]:
        return f"Last-Modifiedが変わった（{prev['http_last_modified']} → {h['http_last_modified']}）"
    if h.get("content_length") and prev.get("bytes"):
        # 台帳のヘッダ値ではなく、保存してある原本の実サイズと比べる
        if int(h["content_length"]) != int(prev["bytes"]):
            return f"サイズが変わった（{prev['bytes']} → {h['content_length']}）"
    return None


def truncated(c, w):
    """CKAN版が区Web版の先頭部分と一致し、区Web版より短い（途中で切れている）"""
    cb = (RAW / f"{c['sha256']}.csv").read_bytes()
    wb = (RAW / f"{w['sha256']}.csv").read_bytes()
    return len(cb) < len(wb) and wb.startswith(cb)


def fetch(sess, url):
    for i in range(3):
        try:
            r = sess.get(url, timeout=120)
            r.raise_for_status()
            return r
        except requests.RequestException as e:
            print(f"    再試行 {i + 1}: {e}")
            time.sleep(WAIT * 2)
    raise SystemExit(f"中止: 取得できません {url}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--refresh", action="store_true")
    ap.add_argument("--verify", action="store_true")
    args = ap.parse_args()
    if not LINKS.exists():
        sys.exit(f"中止: {LINKS} がありません（probe_links.py を先に）")
    plan = json.loads(LINKS.read_text(encoding="utf-8"))["plan"]

    targets = {}
    for p in plan:
        for c in p["ckan"]:
            targets.setdefault(c["url"], {"ym": p["ym"], "role": "ckan", "package": c["package"],
                                          "resource_id": c["resource_id"],
                                          "ckan_last_modified": c["last_modified"]})
        if p["web"]:
            targets.setdefault(p["web"], {"ym": p["ym"], "role": "web"})
    # 区WebのURLがCKANにも登録されている場合（2024-04）は role=ckan のまま、区Web側にも印を付ける
    for p in plan:
        if p["web"] in targets and targets[p["web"]]["role"] == "ckan":
            targets[p["web"]]["also_web"] = True

    old = {}
    if MAN.exists():
        old = {f["url"]: f for f in json.loads(MAN.read_text(encoding="utf-8"))["files"]}

    RAW.mkdir(parents=True, exist_ok=True)
    sess = requests.Session()
    sess.headers.update(UA)
    files, changed, n_get = [], [], 0
    for i, (url, meta) in enumerate(targets.items(), 1):
        prev = old.get(url)
        if prev and not (args.refresh or args.verify) and (RAW / f"{prev['sha256']}.csv").exists():
            why = stale(sess, prev, meta)
            if why:
                print(f"[{i}/{len(targets)}] 取り直し {meta['ym']} {meta['role']:<4} {why}")
            else:
                b = (RAW / f"{prev['sha256']}.csv").read_bytes()
                files.append({**prev, **meta, **profile(b)})
                print(f"[{i}/{len(targets)}] 取得済み {meta['ym']} {meta['role']:<4} "
                      f"{files[-1]['encoding']}")
                continue
        if n_get:
            time.sleep(WAIT)
        r = fetch(sess, url)
        n_get += 1
        b = r.content
        sha = hashlib.sha256(b).hexdigest()
        dst = RAW / f"{sha}.csv"
        if not dst.exists():
            tmp = dst.with_suffix(".tmp")
            tmp.write_bytes(b)
            tmp.replace(dst)
        if prev and prev.get("sha256") and prev["sha256"] != sha:
            changed.append({"ym": meta["ym"], "role": meta["role"], "url": url,
                            "before": prev["sha256"], "after": sha})
        files.append({**meta, "url": url, "sha256": sha,
                      "previous_sha256": prev["sha256"] if prev else None,
                      "http_last_modified": r.headers.get("Last-Modified"),
                      "content_length": r.headers.get("Content-Length"),
                      "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                      **profile(b)})
        print(f"[{i}/{len(targets)}] {meta['ym']} {meta['role']:<4} {len(b):>9,} bytes  "
              f"行 {files[-1]['lines']:,}  CRLF {files[-1]['crlf']:,}  {sha[:12]}")

    # 月ごとの突き合わせ
    rows, hold = [], []
    for p in plan:
        ym = p["ym"]
        ck = [f for f in files if f["ym"] == ym and f["role"] == "ckan"]
        wb = [f for f in files if f["url"] == p["web"]] if p["web"] else []
        w = wb[0] if wb else None
        ck_uniq = {f["norm_sha256"] for f in ck}
        if len(ck_uniq) > 1:
            status = "ckan_conflict"
        elif ck and w:
            c = ck[0]
            status = ("same" if c["sha256"] == w["sha256"]
                      else "same_ignoring_bom_eol" if c["norm_sha256"] == w["norm_sha256"]
                      else "ckan_truncated" if truncated(c, w)
                      else "differs")
        else:
            status = "ckan_only" if ck else "web_only"
        if status in ("same", "same_ignoring_bom_eol", "ckan_only"):
            pick = next((f for f in ck if "opendata.metro" in f["url"]), ck[0])
        elif status in ("web_only", "ckan_truncated"):
            pick = w
        else:
            pick = None
            hold.append(ym)
        c0 = ck[0] if ck else {}
        rows.append({"ym": ym, "ref_date": p["ref_date"], "status": status,
                     "adopted_role": pick["role"] if pick else "HOLD",
                     "adopted_sha256": pick["sha256"] if pick else "",
                     "adopted_url": pick["url"] if pick else "",
                     "ckan_bytes": c0.get("bytes", ""), "ckan_lines": c0.get("lines", ""),
                     "web_bytes": w["bytes"] if w else "", "web_lines": w["lines"] if w else "",
                     "ckan_encoding": c0.get("encoding", ""),
                     "web_encoding": w["encoding"] if w else "",
                     "adopted_encoding": pick["encoding"] if pick else ""})

    print("\n月       状態                    採用   CKAN行   区Web行  文字コード")
    for r in rows:
        print(f"{r['ym']}  {r['status']:<22}  {r['adopted_role']:<5}  "
              f"{str(r['ckan_lines']):>7}  {str(r['web_lines']):>7}  {r['adopted_encoding']}")

    headers = sorted({f["header"] for f in files})
    print(f"\nヘッダ行の種類: {len(headers)}")
    for h in headers:
        print(f"  {h}")
    lasts = sorted({f['last_line'] for f in files})[:5]
    print("最終行の例:")
    for l in lasts:
        print(f"  {l}")

    if MAN.exists():
        MAN.replace(MAN.with_suffix(".json.bak"))
    MAN.write_text(json.dumps({"ward": "131083", "series": "ckan1y", "files": files,
                               "months": rows, "changed": changed},
                              ensure_ascii=False, indent=2), encoding="utf-8")
    with CMP.open("w", encoding="utf-8-sig", newline="") as fp:
        wr = csv.DictWriter(fp, fieldnames=list(rows[0]))
        wr.writeheader()
        wr.writerows(rows)
    for c in changed:
        print(f"[CHANGED] {c['ym']} {c['role']}: 原本が差し替わりました "
              f"{c['before'][:12]} → {c['after'][:12]}")
    print(f"\n書き出し: {MAN} / {CMP}  新規取得 {n_get}本  差し替え {len(changed)}件")
    if hold:
        print(f"[HOLD] 中身が一致しない月: {', '.join(hold)}（compare.csv を確認）")
        sys.exit(2)
    print("[OK] 全月の採用元が決まりました")


if __name__ == "__main__":
    main()

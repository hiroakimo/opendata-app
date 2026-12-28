# patch_itabashi_towns.ps1
# 板橋区の町丁目対応表（地域コード → e-Stat KEY_CODE）を作る
#   pipeline\wards\itabashi\estat_r2_towns.csv   e-Stat 令和2年 小地域境界（r2ka13）板橋区134件の属性
#   pipeline\wards\itabashi\build_towns.py       照合スクリプト
#   pipeline\wards\itabashi\towns.json           出力（検証をすべて通過した場合のみ）
# 実行: リポジトリ直下（opendata-app）で  powershell -ExecutionPolicy Bypass -File .\patch_itabashi_towns.ps1
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$env:PYTHONIOENCODING = 'utf-8'
$utf8 = New-Object System.Text.UTF8Encoding $false

# --- 適用前チェック ---
if (-not (Test-Path .\pipeline -PathType Container)) { throw '[NG] リポジトリ直下で実行してください（pipeline\ がありません）' }
if (-not (Test-Path .\work\itabashi\web\manifest.csv)) { throw '[NG] work\itabashi\web\manifest.csv がありません' }
Write-Host '[OK] 適用前チェック'

$dir = 'pipeline\wards\itabashi'
New-Item -ItemType Directory -Force -Path $dir | Out-Null
$abs = (Resolve-Path -LiteralPath $dir).Path

$estat = @'
key_code,s_area,s_name,jinko,setai,area_m2
13119001001,001001,板橋一丁目,8030,5163,220454.8
13119001002,001002,板橋二丁目,5991,3940,290929.0
13119001003,001003,板橋三丁目,5848,3474,228797.1
13119001004,001004,板橋四丁目,5172,3258,266673.2
13119002001,002001,加賀一丁目,5915,1993,232887.4
13119002002,002002,加賀二丁目,4869,2325,247896.5
131190030,003000,大山東町,5821,3661,188013.1
131190040,004000,大山金井町,5448,3418,220732.1
131190050,005000,熊野町,4643,2792,149794.8
131190060,006000,中丸町,6151,3462,218334.3
131190070,007000,南町,4790,2917,196500.0
131190080,008000,稲荷台,2890,1446,140014.9
131190090,009000,仲宿,7848,4494,260188.2
131190100,010000,氷川町,4776,2810,167741.0
131190110,011000,栄町,4075,2319,264503.3
131190120,012000,大山町,4571,2742,189368.9
131190130,013000,大山西町,4806,2743,200134.8
131190140,014000,幸町,5599,3032,225179.8
131190150,015000,中板橋,4124,2512,136827.7
131190160,016000,仲町,4605,2433,193783.5
131190170,017000,弥生町,5630,3307,235487.1
131190180,018000,本町,6555,3811,220747.4
131190190,019000,大和町,5295,3307,213515.9
131190200,020000,双葉町,5387,3158,238467.9
131190210,021000,富士見町,4502,2608,225838.4
131190220,022000,大谷口上町,4273,2399,243759.9
131190230,023000,大谷口北町,6169,3269,243738.6
13119024001,024001,大谷口一丁目,2183,1266,141801.0
13119024002,024002,大谷口二丁目,3870,2074,178918.7
13119025001,025001,向原一丁目,2498,1324,120748.1
13119025002,025002,向原二丁目,2805,1764,159143.5
13119025003,025003,向原三丁目,3752,1851,144883.9
13119026001,026001,小茂根一丁目,4669,2788,236920.4
13119026002,026002,小茂根二丁目,4232,2235,169452.6
13119026003,026003,小茂根三丁目,2825,1283,130370.5
13119026004,026004,小茂根四丁目,3796,2034,186368.6
13119026005,026005,小茂根五丁目,958,437,168596.0
13119027001,027001,常盤台一丁目,4656,2671,275861.8
13119027002,027002,常盤台二丁目,2327,1058,157695.1
13119027003,027003,常盤台三丁目,3247,1767,159428.8
13119027004,027004,常盤台四丁目,2633,1537,155619.4
13119028001,028001,南常盤台一丁目,4117,2679,178649.8
13119028002,028002,南常盤台二丁目,3396,2064,136441.6
13119029001,029001,東新町一丁目,5239,3001,205028.8
13119029002,029002,東新町二丁目,4423,2070,272156.6
13119030001,030001,上板橋一丁目,2192,1394,119233.7
13119030002,030002,上板橋二丁目,4760,2824,207337.7
13119030003,030003,上板橋三丁目,2281,1487,82186.3
131190310,031000,清水町,6844,3951,255123.2
131190320,032000,蓮沼町,5474,3341,283982.2
131190330,033000,大原町,4670,2415,192190.1
131190340,034000,泉町,3523,2080,160784.9
131190350,035000,宮本町,5828,3385,225844.7
13119036001,036001,志村一丁目,5494,3056,292803.2
13119036002,036002,志村二丁目,4362,2178,205358.7
13119036003,036003,志村三丁目,3275,1885,211795.1
13119037001,037001,坂下一丁目,5918,3282,285085.3
13119037002,037002,坂下二丁目,6191,3133,281532.0
13119037003,037003,坂下三丁目,7775,3659,382743.5
13119038001,038001,東坂下一丁目,2393,1075,180178.7
13119038002,038002,東坂下二丁目,1893,955,291795.7
13119039001,039001,小豆沢一丁目,4910,2298,172274.5
13119039002,039002,小豆沢二丁目,5542,2771,248448.6
13119039003,039003,小豆沢三丁目,1625,914,200379.8
13119039004,039004,小豆沢四丁目,4169,2292,245510.6
13119040001,040001,西台一丁目,2795,1428,252198.0
13119040002,040002,西台二丁目,4088,1957,273130.9
13119040003,040003,西台三丁目,3939,1619,258464.8
13119040004,040004,西台四丁目,2236,994,74064.0
13119041001,041001,中台一丁目,5494,2872,245326.5
13119041002,041002,中台二丁目,3684,1969,182933.5
13119041003,041003,中台三丁目,6866,3273,284765.9
13119042001,042001,若木一丁目,4474,2132,199815.3
13119042002,042002,若木二丁目,3379,1923,188545.6
13119042003,042003,若木三丁目,2679,1185,139949.5
13119043001,043001,蓮根一丁目,3092,1633,142538.9
13119043002,043002,蓮根二丁目,7698,3918,274033.8
13119043003,043003,蓮根三丁目,8117,3733,337208.2
131190440,044000,相生町,4621,2104,165487.0
13119045001,045001,前野町一丁目,4791,2246,197488.9
13119045002,045002,前野町二丁目,7397,3504,232025.9
13119045003,045003,前野町三丁目,6117,2713,249495.8
13119045004,045004,前野町四丁目,4071,2122,248952.7
13119045005,045005,前野町五丁目,3726,1694,227171.0
13119045006,045006,前野町六丁目,4856,2434,254696.4
13119046001,046001,赤塚一丁目,3833,2112,211227.8
13119046002,046002,赤塚二丁目,5840,3422,252608.3
13119046003,046003,赤塚三丁目,5130,3210,248505.6
13119046004,046004,赤塚四丁目,4420,2340,259841.4
13119046005,046005,赤塚五丁目,3557,1737,338645.8
13119046006,046006,赤塚六丁目,4321,2327,276559.6
13119046007,046007,赤塚七丁目,3598,1827,221726.2
13119046008,046008,赤塚八丁目,1190,493,120415.3
13119047001,047001,赤塚新町一丁目,1420,846,80327.6
13119047002,047002,赤塚新町二丁目,2199,1241,105912.8
13119047003,047003,赤塚新町三丁目,6458,3266,303591.9
13119048001,048001,四葉一丁目,2510,1231,155623.1
13119048002,048002,四葉二丁目,2432,905,202790.4
131190490,049000,大門,1362,438,138349.2
13119050001,050001,三園一丁目,6058,2816,345809.1
13119050002,050002,三園二丁目,1169,523,249007.9
13119051001,051001,成増一丁目,7071,3722,255921.5
13119051002,051002,成増二丁目,5223,3065,263085.9
13119051003,051003,成増三丁目,7996,4327,331588.6
13119051004,051004,成増四丁目,5282,2744,328290.7
13119051005,051005,成増五丁目,4168,2143,245152.7
13119052001,052001,徳丸一丁目,6821,3840,300673.6
13119052002,052002,徳丸二丁目,4425,2576,262418.3
13119052003,052003,徳丸三丁目,7396,3785,320981.8
13119052004,052004,徳丸四丁目,5564,2555,266424.4
13119052005,052005,徳丸五丁目,2347,933,169897.7
13119052006,052006,徳丸六丁目,5227,2297,275335.7
13119052007,052007,徳丸七丁目,1832,788,108166.2
13119052008,052008,徳丸八丁目,2135,902,170450.3
131190530,053000,東山町,3947,2164,187468.6
13119054001,054001,桜川一丁目,5,2,147444.9
13119054002,054002,桜川二丁目,2789,1423,117956.2
13119054003,054003,桜川三丁目,2090,1149,96562.1
13119055001,055001,高島平一丁目,8801,5037,463241.2
13119055002,055002,高島平二丁目,13310,8537,479351.3
13119055003,055003,高島平三丁目,5582,2899,436533.4
13119055004,055004,高島平四丁目,2044,1004,214597.9
13119055005,055005,高島平五丁目,3314,1738,266167.6
13119055006,055006,高島平六丁目,71,71,358594.6
13119055007,055007,高島平七丁目,5194,3072,261725.6
13119055008,055008,高島平八丁目,4006,2297,196438.2
13119055009,055009,高島平九丁目,8901,4956,463516.8
13119056001,056001,新河岸一丁目,2316,1035,2057760.9
13119056002,056002,新河岸二丁目,2106,1221,196152.4
13119056003,056003,新河岸三丁目,794,412,300381.9
13119057001,057001,舟渡一丁目,3471,1568,234782.6
13119057002,057002,舟渡二丁目,4171,2019,278612.3
13119057003,057003,舟渡三丁目,1588,726,211631.2
13119057004,057004,舟渡四丁目,351,181,422942.4
'@
$code = @'
"""板橋区の町丁目対応表 towns.json を作る（地域コード → key_code）

入力
  pipeline/wards/itabashi/estat_r2_towns.csv
      e-Stat 令和2年国勢調査 小地域境界（r2ka13.shp）から板橋区134件の属性を抜き出したもの
  work/itabashi/web/manifest.csv, work/itabashi/web/raw/{sha256}.csv
      区の町丁目別年齢別人口表（全57か月×1歳・5歳）
出力（検証をすべて通過した場合のみ）
  pipeline/wards/itabashi/towns.json

key_code の決め方
  区の「地域コード」と e-Stat の S_AREA（町4桁の上3桁＋丁目2桁）は
    地域コード = int(S_AREA[:3]) * 10 + int(S_AREA[3:])
  の関係にある（例: 541 ↔ 054001 桜川一丁目、30 ↔ 003000 大山東町）。
  key_code は e-Stat の KEY_CODE をそのまま使う（境界ポリゴンとの結合キー）。
  丁目のある町は11桁（13119054001）、丁目のない町は9桁（131190030）。
  このコード規則と町丁目名の完全一致の「両方」で同じ key_code になることを確認する。
  どちらか一方だけの一致は採用せずエラーにする。

桜川（方針・2026-09 決定）
  原本は 541 行に一丁目＋二丁目の合算値、542 行は全空欄。
  原本どおり 541 → 桜川一丁目（13119054001）に対応づけ、merged_with に二丁目を記録する。
  542 は観測値なし（欠測）として excluded に置く。
  二丁目へ付け替える場合は SAKURAGAWA_TARGET を "13119054002" に変えて再実行する。

実行: リポジトリ直下で  python pipeline/wards/itabashi/build_towns.py
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import sys
import unicodedata
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ESTAT = HERE / "estat_r2_towns.csv"
OUT = HERE / "towns.json"
MANIFEST = Path("work/itabashi/web/manifest.csv")
RAW = Path("work/itabashi/web/raw")

MUNI = "131199"
CITY5 = "13119"
N_ESTAT = 134
MERGED_CODE = "541"            # 一丁目＋二丁目の合算行
BLANK_CODE = "542"             # 全空欄行（二丁目）
SAKURAGAWA_1 = "13119054001"
SAKURAGAWA_2 = "13119054002"
SAKURAGAWA_TARGET = SAKURAGAWA_1   # 付け替える場合は SAKURAGAWA_2
BOUNDARY_SOURCE = {
    "name": "e-Stat 令和2年国勢調査 小地域（町丁・字等）境界データ 東京都 世界測地系緯度経度 Shapefile",
    "archive": "A002005212020DDSWC13.zip",
    "file": "r2ka13.shp",
    "dbf_sha256": "198aa78419301579c5d6333883ed4fbc793f383d914524f367ce4596a9482e81",
    "shp_sha256": "b582065c424508d97f59b65d0b248b4c373e2676f0ccea37a3a6b9a1a86bc397",
    "datum": "JGD2000",
}


def nfkc(s: str) -> str:
    return unicodedata.normalize("NFKC", s).strip()


def estat_key(s_area: str) -> str:
    """e-Stat の KEY_CODE。丁目のない町（S_AREA 下3桁が000）は丁目部を持たず9桁になる"""
    return CITY5 + (s_area[:3] + "0" if s_area[3:] == "000" else s_area)


def code_of(s_area: str) -> str:
    return str(int(s_area[:3]) * 10 + int(s_area[3:]))


def ward_areas():
    """全ファイルの (地域コード, 地域名) と、行が全空欄かどうか"""
    with MANIFEST.open(encoding="utf-8-sig", newline="") as f:
        man = list(csv.DictReader(f))
    seen = defaultdict(set)            # code -> {name}
    blank = defaultdict(lambda: [0, 0])  # code -> [空欄の回数, 出現回数]
    per_file = {}
    for m in man:
        b = (RAW / f"{m['sha256']}.csv").read_bytes()
        if hashlib.sha256(b).hexdigest() != m["sha256"]:
            sys.exit(f"中止: raw の sha256 不一致 {m['sha256']}")
        rows = [r for r in csv.reader(io.StringIO(b.decode("cp932"))) if any(c.strip() for c in r)]
        codes = []
        for r in rows[1:]:
            code, name = r[1].strip(), r[5].strip()
            seen[code].add(name)
            blank[code][1] += 1
            if all(not c.strip() for c in r[6:]):
                blank[code][0] += 1
            codes.append(code)
        per_file[(m["series"], m["ref_date"])] = codes
    return man, seen, blank, per_file


def main() -> int:
    if not Path("pipeline").is_dir():
        sys.exit("中止: リポジトリ直下で実行してください")
    if not MANIFEST.exists():
        sys.exit(f"中止: {MANIFEST} がありません")
    with ESTAT.open(encoding="utf-8", newline="") as f:
        estat = list(csv.DictReader(f))
    errs = []
    if len(estat) != N_ESTAT or len({e["key_code"] for e in estat}) != N_ESTAT:
        errs.append(f"estat_r2_towns.csv が {N_ESTAT} 件・重複なしでない")
    bad = [e["key_code"] for e in estat if e["key_code"] != estat_key(e["s_area"])]
    if bad:
        errs.append(f"estat_r2_towns.csv の key_code が S_AREA から導けない: {bad[:5]}")
    by_code = {code_of(e["s_area"]): e for e in estat}
    by_name = {nfkc(e["s_name"]): e for e in estat}
    if len(by_code) != N_ESTAT or len(by_name) != N_ESTAT:
        errs.append("e-Stat 側でコード規則または名称が一意にならない")

    man, seen, blank, per_file = ward_areas()
    print(f"[OK] 区の原本 {len(man)} ファイル / 地域コード {len(seen)} 種類")
    layouts = {tuple(v) for v in per_file.values()}
    if len(layouts) != 1:
        errs.append(f"ファイルによって地域の並びが違う（{len(layouts)} 通り）")

    towns, excluded = [], []
    for code in sorted(seen, key=int):
        names = seen[code]
        if len(names) != 1:
            errs.append(f"地域コード {code} の名称が月によって違う: {sorted(names)}")
            continue
        name = next(iter(names))
        nb, nt = blank[code]
        if code == BLANK_CODE:
            if nb != nt:
                errs.append(f"{code} {name} が全空欄でない月がある（{nt - nb}/{nt}）")
            excluded.append({"area_code": code, "area_name": name,
                             "key_code_estat": by_code.get(code, {}).get("key_code"),
                             "reason": "全月空欄。値は地域コード541（桜川一丁目）に合算されている",
                             "merged_into_area_code": MERGED_CODE})
            continue
        if nb:
            errs.append(f"{code} {name} に全空欄の月がある（{nb}/{nt}）")
        e_code, e_name = by_code.get(code), by_name.get(nfkc(name))
        if not e_code or not e_name or e_code["key_code"] != e_name["key_code"]:
            errs.append(f"{code} {name}: コード規則 {e_code and e_code['key_code']} / "
                        f"名称 {e_name and e_name['key_code']} が一致しない")
            continue
        t = {"area_code": code, "area_name": name, "key_code": e_code["key_code"],
             "estat_name": e_code["s_name"], "matched_by": "code_rule+name"}
        if code == MERGED_CODE:
            if e_code["key_code"] != SAKURAGAWA_1:
                errs.append(f"{code} が桜川一丁目（{SAKURAGAWA_1}）に対応しない")
            t["key_code"] = SAKURAGAWA_TARGET
            t["matched_by"] = "code_rule+name" if SAKURAGAWA_TARGET == SAKURAGAWA_1 else "manual_reassign"
            t["merged_with"] = [SAKURAGAWA_2 if SAKURAGAWA_TARGET == SAKURAGAWA_1 else SAKURAGAWA_1]
            t["note"] = ("原本は桜川一丁目と二丁目の合算値。原本どおり"
                         + ("一丁目" if SAKURAGAWA_TARGET == SAKURAGAWA_1 else "二丁目")
                         + "に対応づけ。令和2年国勢調査では一丁目 "
                         + f"{by_code[MERGED_CODE]['jinko']}人 / 二丁目 {by_code[BLANK_CODE]['jinko']}人")
        towns.append(t)

    keys = [t["key_code"] for t in towns]
    if len(keys) != len(set(keys)):
        errs.append("key_code が重複している")
    covered = set(keys) | {k for t in towns for k in t.get("merged_with", [])}
    missing = sorted({e["key_code"] for e in estat} - covered)
    if missing:
        errs.append(f"区の原本に対応しない境界ポリゴン: {missing}")
    if errs:
        print("検証エラー（towns.json は書き込みません）")
        for e in errs:
            print("  " + e)
        return 1

    doc = {
        "muni_code": MUNI, "muni_name": "板橋区",
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "key_code_scheme": "e-Stat 小地域 KEY_CODE（丁目あり11桁=市区町村5桁+町3桁+丁目3桁 / 丁目なし9桁=市区町村5桁+町4桁）",
        "area_code_rule": "地域コード = int(S_AREA[:3]) * 10 + int(S_AREA[3:])",
        "boundary_source": BOUNDARY_SOURCE,
        "sakuragawa_target": SAKURAGAWA_TARGET,
        "towns": towns, "excluded": excluded,
    }
    tmp = OUT.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    tmp.replace(OUT)
    s1 = next(t for t in towns if t["area_code"] == MERGED_CODE)
    n9 = sum(len(t["key_code"]) == 9 for t in towns)
    print(f"[OK] key_code 11桁 {len(towns) - n9} 件 / 9桁（丁目なし） {n9} 件")
    print(f"[OK] towns {len(towns)} 件 / excluded {len(excluded)} 件 / 境界ポリゴン {N_ESTAT} 件をすべて対応づけ")
    print(f"[OK] 桜川: 地域コード{MERGED_CODE} → {s1['key_code']}（{s1['note']}）")
    print(f"[OK] 出力: {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
'@

[System.IO.File]::WriteAllText("$abs\estat_r2_towns.csv", $estat, $utf8)
[System.IO.File]::WriteAllText("$abs\build_towns.py", $code, $utf8)

# --- 適用後チェック ---
$n = (Import-Csv "$abs\estat_r2_towns.csv" -Encoding UTF8).Count
if ($n -ne 134) { throw "[NG] estat_r2_towns.csv が $n 件です（134件のはず）" }
& python -m py_compile "$dir\build_towns.py"
if ($LASTEXITCODE -ne 0) { throw '[NG] 構文チェック失敗: build_towns.py' }
Write-Host '[OK] 適用後チェック: estat_r2_towns.csv 134件 / build_towns.py 構文OK'

# --- 実行 ---
& python "$dir\build_towns.py"
if ($LASTEXITCODE -ne 0) { throw "[NG] 対応表の検証に失敗しました（towns.json は更新していません）" }

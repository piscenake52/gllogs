"""ログの map にある Google マップの短縮URL(maps.app.goo.gl)を、場所の名前と座標に直して data/maps/maps.json に足す。
viewer は、この対応表の座標で地図ポップアップを出す。対応表にないURLは、地図は出さずリンクだけになる。
- ログの map は書き換えない。対応表にすでにあるURLは触らない(上書きしない)
- 解決できなかったURL(通信エラー、場所が分からないページ)は足さず、次の実行でもう一度試す
- 通信は Actions から行う(ネットワークが無くても、そのまま終わる。終了コードは常に 0)
使い方: python scripts/resolve_maps.py [--dry-run]"""
import json
import os
import re
import sys
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOGS = os.path.join(ROOT, "data", "logs", "logs.json")
TABLE = os.path.join(ROOT, "data", "maps", "maps.json")
SHORT = re.compile(r"^https://maps\.app\.goo\.gl/[\w-]+/?$")
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36"


def short_urls(rows):
    """ログの map から、短縮URLを(出てきた順に、重複なしで)取り出す"""
    out = []
    for r in rows:
        m = (r.get("map") or "").strip() if isinstance(r, dict) else ""
        if SHORT.match(m) and m not in out:
            out.append(m)
    return out


def parse_place(final_url):
    """解決後のURL(/maps/place/名前/@緯度,経度/...)から {name, lat, lng} を取り出す。場所が分からなければ None"""
    e = {}
    n = re.search(r"/maps/place/([^/@]+)", final_url)
    if n:
        e["name"] = urllib.parse.unquote_plus(n.group(1))
    c = re.search(r"!3d(-?[\d.]+)!4d(-?[\d.]+)", final_url) or re.search(r"@(-?[\d.]+),(-?[\d.]+)", final_url)
    if c:
        e["lat"], e["lng"] = c.group(1), c.group(2)
    return e or None


def resolve(url):
    """短縮URLのリダイレクト先を取る"""
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "ja"})
    with urllib.request.urlopen(req, timeout=20) as res:
        return res.geturl()


def update(rows, table, resolver=resolve):
    """対応表にない短縮URLを解決して table に足す。足した URL のリストを返す"""
    added = []
    for u in short_urls(rows):
        if u in table:
            continue
        try:
            e = parse_place(resolver(u))
        except Exception as ex:  # 通信エラーなど: 次の実行でもう一度試す
            print("解決できませんでした:", u, ex)
            continue
        if e:
            table[u] = e
            added.append(u)
        else:
            print("場所が分かりませんでした:", u)
    return added


def main():
    dry = "--dry-run" in sys.argv
    try:
        with open(LOGS, "r", encoding="utf-8") as f:
            rows = json.load(f)
        rows = rows if isinstance(rows, list) else rows.get("logs", [])
        table = {}
        if os.path.exists(TABLE):
            with open(TABLE, "r", encoding="utf-8") as f:
                table = json.load(f)
        added = update(rows, table)
        print("追加:", len(added), "件")
        if added and not dry:
            os.makedirs(os.path.dirname(TABLE), exist_ok=True)
            with open(TABLE, "w", encoding="utf-8") as f:
                f.write(json.dumps(dict(sorted(table.items())), ensure_ascii=False, indent=2))
    except Exception as ex:  # データ更新の流れを止めない
        print("resolve_maps.py: 失敗しました(スキップ):", ex)
    return 0


if __name__ == "__main__":
    sys.exit(main())

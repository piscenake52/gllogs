#!/usr/bin/env python3
"""girls2-fc.jp の日記一覧(各1ページ目)を取得する。
  fetch_diary.py               取得して未登録分を表示するだけ
  fetch_diary.py --save FILE   取得結果を FILE に保存(取得0件や異常があれば保存せず失敗)
  fetch_diary.py --queue FILE  FILE のうち未登録分を data/logs/queue/ に置く(反映は merge_json.py)
"""
import json
import os
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASE = "https://girls2-fc.jp/page/"
PAGES = {"L2": "lucky2blogs", "G2": "blogs", "STAFF": "staffdiary"}
G2 = dict(yuzuha="YZH", momoka="MMK", misaki="MSK", youka="YOK", kurea="KUR", minami="MNM", kira="KIR", toa="TOA", ran="RAN")
L2 = dict(rina="RIN", yura="YUR", tsubaki="TBK", hiiro="HIR", yuwa="YUW", kana="KAN", ririka="RRK", akari="AKR", kiki="KIK")

# 一覧の行を shadow DOM の中まで探して読む
EXTRACT_JS = """() => {
  const find = (root) => {
    const out = [...root.querySelectorAll('g2-text-item')];
    root.querySelectorAll('*').forEach((c) => { if (c.shadowRoot) out.push(...find(c.shadowRoot)); });
    return out;
  };
  return find(document).map((el) => {
    const s = el.shadowRoot;
    const item = s && s.querySelector('.item');
    const date = s && s.querySelector('.item__date');
    const title = s && s.querySelector('.item__title');
    if (!item || !date || !title) return null;
    const cat = s.querySelector('g2-category-basic');
    const div = cat && cat.shadowRoot && cat.shadowRoot.querySelector('.category');
    const cls = div && [...div.classList].find((c) => c.startsWith('category--'));
    return { id: item.getAttribute('content-id') || '', date: date.textContent.trim(), title: title.textContent.trim(),
             author: div ? div.textContent.trim() : '', key: cls ? cls.replace('category--', '') : '' };
  }).filter(Boolean);
}"""


def groups_of(kind, key):
    if kind == "L2":
        return ["L2", L2.get(key, "ETC")]
    if kind == "G2":
        return ["G2", G2.get(key, "ETC")]
    if key == "girls2":
        return ["G2", "STF"]
    if key in ("laki", "lucky2"):
        return ["L2", "STF"]
    if key in G2:
        return ["G2", G2[key]]
    if key in L2:
        return ["L2", L2[key]]
    return ["STAFF", "STF"]


def to_record(kind, row):
    """一覧の1行 -> (登録レコード, 問題点)"""
    key, cid, title = row.get("key", ""), row.get("id", ""), row.get("title", "")
    date = row.get("date", "").replace(".", "")
    folder = (key + "Blog" if key in G2 else "") if kind == "G2" else PAGES[kind]
    url = f"{BASE}{folder}/{cid}" if folder and re.fullmatch(r"\d+", cid) else ""
    author = "STAFF" if kind == "STAFF" else row.get("author", "")
    rec = {"date": date, "time": "1200", "contents": "DIARY", "title": title,
           "display_pc": f"{author}\u3000{title}".strip(), "url": url, "groups": groups_of(kind, key)}
    bad = [n for n, ok in (("date", re.fullmatch(r"\d{8}", date)), ("title", title), ("url", url), ("author", author)) if not ok]
    return rec, bad


def unregistered(records, registered):
    seen, out = set(registered), []
    for r in records:
        if r["url"] and r["url"] not in seen:
            seen.add(r["url"])
            out.append(r)
    return out


def scrape():
    """{kind: (HTTP status, 行の一覧)}"""
    from playwright.sync_api import TimeoutError as PwTimeout, sync_playwright
    result = {}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(locale="ja-JP", timezone_id="Asia/Tokyo")
        for kind, path in PAGES.items():
            res = page.goto(BASE + path, wait_until="domcontentloaded", timeout=60000)
            try:
                page.wait_for_function(f"() => ({EXTRACT_JS})().length > 0", timeout=30000)
                page.wait_for_timeout(1500)
            except PwTimeout:
                pass
            result[kind] = (res.status if res else None, page.evaluate(EXTRACT_JS))
        browser.close()
    return result


def registered_urls():
    logs = json.loads((ROOT / "data/logs/logs.json").read_text(encoding="utf-8"))
    return {str(r.get("url") or "").strip() for r in logs}


def env_append(name, text):
    if os.environ.get(name):
        with open(os.environ[name], "a", encoding="utf-8") as f:
            f.write(text)


def check(results, registered):
    """-> (全レコード, 表示する行, 失敗か, 全件未登録の一覧)"""
    records, lines, failed, overflow = [], [], False, []
    for kind, (status, rows) in results.items():
        pairs = [to_record(kind, row) for row in rows]
        new = unregistered([r for r, _ in pairs], registered)
        bad = [(r, b) for r, b in pairs if b]
        failed = failed or not rows or bool(bad)
        if rows and len(new) == len(rows):
            overflow.append(kind)  # 1ページ分がすべて未登録 = 2ページ目以降に取りこぼしがあるかもしれない
        records += [r for r, _ in pairs]
        lines.append(f"## {kind}: HTTP {status} / 取得 {len(rows)} / 未登録 {len(new)} / 異常 {len(bad)}")
        lines += ["- 未登録: " + json.dumps(r, ensure_ascii=False) for r in new]
        lines += [f"- 異常({','.join(b)}): " + json.dumps(r, ensure_ascii=False) for r, b in bad]
    return records, lines, failed, overflow


def queue(path):
    new = unregistered(json.loads(Path(path).read_text(encoding="utf-8")), registered_urls())
    if new:
        qdir = ROOT / "data/logs/queue"
        qdir.mkdir(parents=True, exist_ok=True)
        out = qdir / f"diary_{time.strftime('%Y%m%d_%H%M%S', time.gmtime())}.json"
        out.write_text(json.dumps(new, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"登録するもの: {len(new)}件")
    return 0


def main(argv):
    if argv[:1] == ["--queue"]:
        return queue(argv[1])
    records, lines, failed, overflow = check(scrape(), registered_urls())
    text = "\n".join(lines) + "\n"
    print(text)
    env_append("GITHUB_STEP_SUMMARY", text)
    if overflow:
        env_append("GITHUB_OUTPUT", f"overflow={','.join(overflow)}\n")
    if failed:
        print("::error::取得できない一覧か、異常な行があります。今回は登録しません")
        return 1
    if argv[:1] == ["--save"]:
        Path(argv[1]).write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

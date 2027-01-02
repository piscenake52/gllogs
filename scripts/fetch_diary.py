#!/usr/bin/env python3
"""girls2-fc.jp の日記一覧(各1ページ目)を取得し、未登録分を表示する。データは書き換えない。"""
import json
import os
import re
import sys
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


def main():
    logs = json.loads((ROOT / "data/logs/logs.json").read_text(encoding="utf-8"))
    registered = {str(r.get("url") or "").strip() for r in logs}
    lines, failed = [], False
    for kind, (status, rows) in scrape().items():
        pairs = [to_record(kind, row) for row in rows]
        new = unregistered([r for r, _ in pairs], registered)
        bad = [(r, b) for r, b in pairs if b]
        failed = failed or not rows or bool(bad)
        lines.append(f"## {kind}: HTTP {status} / 取得 {len(rows)} / 未登録 {len(new)} / 異常 {len(bad)}")
        lines += ["- 未登録: " + json.dumps(r, ensure_ascii=False) for r in new]
        lines += [f"- 異常({','.join(b)}): " + json.dumps(r, ensure_ascii=False) for r, b in bad]
    text = "\n".join(lines) + "\n"
    print(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        Path(os.environ["GITHUB_STEP_SUMMARY"]).write_text(text, encoding="utf-8")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

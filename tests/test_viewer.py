"""ビューア(index.html)の自動テスト。Playwright(Chromium)で実際に開いて確認する。

準備:  pip install playwright && playwright install chromium
       npm install axe-core@4   (アクセシビリティ検査用。無ければその1項目だけ飛ばす)
実行:  python -m unittest tests.test_viewer -v
index.html の場所は環境変数 INDEX_HTML で指定(既定: リポジトリ直下の index.html)。
Playwright か index.html が無い環境では全体を skip する(既存の CI を壊さない)。
通信(GitHub API / manifest / logs.json)はすべてモック。日付は 2026-11-20 12:00(JST)に固定する。
"""
import json
import os
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INDEX = Path(os.environ.get("INDEX_HTML") or ROOT / "index.html")

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None

NOW = "2026-11-20T12:00:00+09:00"
TODAY = "20261120"


def _find_axe():
    for p in [os.environ.get("AXE_JS"), ROOT / "node_modules/axe-core/axe.min.js",
              Path.cwd() / "node_modules/axe-core/axe.min.js", "/tmp/sample/node_modules/axe-core/axe.min.js"]:
        if p and Path(p).exists():
            return Path(p)
    return None


def row(i, time, contents, title, date=TODAY, **kw):
    r = {"logid": "id%03d" % i, "date": date, "time": time, "contents": contents,
         "title": title, "groups": ["G2", "L2"]}
    r.update(kw)
    return r


def bulk(n, date="20261101"):
    return [row(1000 + i, "", "GTUBE", "bulk row %03d" % i, date=date) for i in range(n)]


SETLISTS = [{"setlistid": "S1", "title": "T", "songs": [{"order": 1, "title": "A"}]}]


@unittest.skipIf(sync_playwright is None, "playwright が無いので skip")
@unittest.skipUnless(INDEX.exists(), "index.html が見つからないので skip (INDEX_HTML で指定)")
class ViewerCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()

    def open(self, logs, mode="ok", ls=None, viewport=(390, 900), wait=True, route_state=None, ctx_opts=None):
        """index.html を開く。mode: ok / offline / 404 / 403 / 500 / badjson。
        route_state(dict)の 'mode' を後から書き換えると、以降の通信の挙動が変わる(再試行のテスト用)。"""
        ctx = self.browser.new_context(viewport={"width": viewport[0], "height": viewport[1]},
                                       timezone_id="Asia/Tokyo", locale="ja-JP", **(ctx_opts or {}))
        self.addCleanup(ctx.close)
        init = {"gl_log_today_mode": "false"}
        init.update(ls or {})
        ctx.add_init_script("".join("try{localStorage.setItem(%s,%s)}catch(e){};" % (json.dumps(k), json.dumps(v))
                                    for k, v in init.items()))
        pg = ctx.new_page()
        pg.clock.set_fixed_time(NOW)
        self.errors = []
        pg.on("pageerror", lambda e: self.errors.append(str(e)))
        st = route_state if route_state is not None else {}
        st.setdefault("mode", mode)
        payload = json.dumps(logs, ensure_ascii=False)

        def handle(r):
            u = r.request.url
            if not any(x in u for x in ("logs.json", "manifest.json", "api.github.com", "githubusercontent",
                                        "jsdelivr", "setlist", "songs", "albums")):
                return r.continue_()
            m = st["mode"]
            if m == "offline":
                return r.abort()
            if "manifest.json" in u:
                if "manifest" in st:
                    return r.fulfill(status=200, content_type="application/json", body=json.dumps(st["manifest"]))
                return r.fulfill(status=404, body="")
            if m in ("404", "403", "500") and "api.github.com" not in u:
                return r.fulfill(status=int(m), body="")
            if "api.github.com" in u:
                return r.fulfill(status=200, content_type="application/json", body='[{"sha":"v1"}]')
            if "logs.json" in u:
                body = "{not json" if m == "badjson" else payload
                return r.fulfill(status=200, content_type="application/json", body=body)
            body = json.dumps(SETLISTS) if "setlist" in u else "[]"
            if "songs.json" in u and "songs" in st:
                body = json.dumps(st["songs"], ensure_ascii=False)
            if "albums.json" in u and "albums" in st:
                body = json.dumps(st["albums"], ensure_ascii=False)
            return r.fulfill(status=200, content_type="application/json", body=body)

        pg.route("**/*", handle)
        pg.goto(INDEX.as_uri())
        if wait:
            pg.wait_for_selector(".item", timeout=10000)
            pg.wait_for_timeout(600)
        return pg

    def chips(self, pg):
        return pg.evaluate("""[...document.querySelectorAll('.item')].map(w => [
            (w.querySelector('.item-title') || {}).textContent || '',
            [...w.querySelectorAll('.tag-chip')].map(c => (c.dataset.kind || '') + ':' + c.textContent)])""")


class TestStartup(ViewerCase):
    def test_renders_without_js_errors(self):
        pg = self.open([row(1, "1000", "LIVE", "Girls2 Live")])
        self.assertEqual(pg.locator(".item").count(), 1)
        self.assertEqual(self.errors, [])
        self.assertFalse(pg.locator("#loadError").is_visible())

    def test_paging_40_per_page(self):
        pg = self.open(bulk(100))
        self.assertEqual(pg.locator(".item").count(), 40)
        pg.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        pg.wait_for_timeout(800)
        self.assertGreater(pg.locator(".item").count(), 40)

    def test_two_tier_layout_kept(self):
        """日時段+タイトル段の2段表示が崩れていない(タイトルが日時と別の行にある)。"""
        pg = self.open([row(1, "1000", "LIVE", "Girls2 Live 東京公演", venue="東京ガーデンシアター")],
                       viewport=(390, 800))
        box = pg.evaluate("""(() => { const w = document.querySelector('.item');
            const t = w.querySelector('.item-title').getBoundingClientRect();
            const d = w.getBoundingClientRect();
            return {tw: t.width, ww: d.width, h: d.height}; })()""")
        self.assertGreater(box["tw"], 0)
        self.assertLessEqual(box["tw"], box["ww"] + 1)
        self.assertLess(box["h"], 160)


class TestUpdatedDate(ViewerCase):
    """画面下の「updated >」は、logs.json を最後に更新した日。"""

    def test_from_manifest(self):
        st = {"manifest": {"files": {"data/logs/logs.json": {"hash": "abc", "updated": "2026-11-18T23:30:00+09:00"}}}}
        pg = self.open([row(1, "1000", "LIVE", "Girls2 Live")], route_state=st)
        pg.wait_for_function("document.getElementById('updateTime').textContent === 'updated > 2026.11.18'")
        self.assertEqual(pg.evaluate("localStorage.getItem('gl_log_updated')"), "2026-11-18T23:30:00+09:00")

    def test_keeps_previous_date_when_data_is_stale(self):
        st = {"manifest": {"files": {"data/logs/logs.json": {"hash": "abc", "size": 999999,
                                                             "updated": "2026-11-18T23:30:00+09:00"}}}}
        pg = self.open([row(1, "1000", "LIVE", "Girls2 Live")], route_state=st,
                       ls={"gl_log_updated": "2026-11-01T00:00:00+09:00"})
        self.assertEqual(pg.inner_text("#updateTime").strip().lower(), "updated > 2026.11.01")

    def test_keeps_previous_date_when_no_date_is_known(self):
        pg = self.open([row(1, "1000", "LIVE", "Girls2 Live")],
                       ls={"gl_log_updated": "2026-11-01T00:00:00+09:00"})
        # manifest もコミット情報の日付も無いときは、前回の値のまま
        self.assertEqual(pg.inner_text("#updateTime").strip().lower(), "updated > 2026.11.01")


class TestSearch(ViewerCase):
    LOGS = [row(1, "1000", "LIVE", "LIVE TOUR 愛知公演", date="20261101"),
            row(2, "1100", "LIVE", "LIVE TOUR 東京公演", date="20261102"),
            row(3, "1200", "EVENT", "お見送り会 愛知", date="20261103")]

    def titles(self, pg):
        return pg.evaluate("[...document.querySelectorAll('.item .item-title')].map(e => e.textContent)")

    def test_whitespace_split_is_and(self):
        pg = self.open(self.LOGS)
        pg.fill("#searchInput", "LIVE 愛知")
        pg.wait_for_timeout(800)
        t = self.titles(pg)
        self.assertEqual(len(t), 1)
        self.assertIn("愛知", t[0])

    def test_case_insensitive(self):
        pg = self.open(self.LOGS)
        pg.fill("#searchInput", "live tour")
        pg.wait_for_timeout(800)
        self.assertEqual(len(self.titles(pg)), 2)

    def test_tag_chip_click_searches_tag(self):
        pg = self.open([row(1, "1000", "EVENT", "お見送り会 in 名古屋", date="20261101", tags=["お見送り会"]),
                        row(2, "1100", "EVENT", "別の予定", date="20261102")],
                       ls={"gl_log_tag_mode": "true"})
        pg.click(".tag-chip")
        pg.wait_for_timeout(800)
        self.assertEqual(pg.input_value("#searchInput"), "お見送り会")
        self.assertEqual(len(self.titles(pg)), 1)


class TestTagChips(ViewerCase):
    TAG = {"gl_log_tag_mode": "true"}
    TODAY_ON = {"gl_log_tag_mode": "true", "gl_log_today_mode": "true"}

    def kinds(self, pg):
        return {t[:12]: c for t, c in self.chips(pg)}

    def test_kinds_are_distinguishable(self):
        logs = [
            row(1, "0900", "LIVE", "Girls2 Live", venue="東京ガーデンシアター", date="20261101"),
            row(2, "1000", "EVENT", "お見送り会", tags=["お見送り会"], date="20261102"),
            row(3, "1100", "GTUBE", "SNS付き", date="20261103",
                sns=[{"type": "x", "urls": [{"url": "https://x.com/a/status/1", "tags": ["挨拶"]}]}]),
        ]
        pg = self.open(logs, ls=self.TAG)
        got = {t: c for t, c in self.chips(pg)}
        self.assertTrue(any(x.startswith("venue:") for x in got["Girls2 Live"]), got)
        self.assertTrue(any(x.startswith("tag:") for x in got["お見送り会"]), got)
        self.assertTrue(any(x.startswith("sns:") for x in got["SNS付き"]), got)

    def test_chip_css_differs_by_kind(self):
        logs = [row(1, "0900", "LIVE", "Girls2 Live", venue="東京ガーデンシアター", date="20261101"),
                row(2, "1000", "EVENT", "お見送り会", tags=["お見送り会"], date="20261102")]
        pg = self.open(logs, ls=self.TAG)
        style = pg.evaluate("""(() => { const g = k => { const c = document.querySelector('.tag-chip[data-kind=' + k + ']');
            if (!c) return null; const s = getComputedStyle(c); return s.backgroundColor + '|' + s.borderStyle; };
            return [g('tag'), g('venue')]; })()""")
        self.assertIsNotNone(style[0])
        self.assertIsNotNone(style[1])
        self.assertNotEqual(style[0], style[1])

    def auto(self, title, contents="GTUBE", **kw):
        """TODAY ON で、1行だけの当日データを開き、その行の抽出タグ(auto)を返す。"""
        logs = [row(1, "1000", contents, title, **kw),
                row(2, "1100", "EVENT", "辞書用", tags=["お見送り会", "KAZ", "ラキラキLOVE!", "tiktok更新",
                                                       "Seven Blooms Beyond", "Beyond", "Halloween",
                                                       "Girls²", "Lucky²", "ab", "がるらじ"])]
        # 辞書用の行は TODAY ON でも当日に出るが、tags があるので抽出対象外。対象行だけを見る
        pg = self.open(logs, ls=self.TODAY_ON)
        for t, c in self.chips(pg):
            if t.startswith(title[:10]):
                return [x.split(":", 1)[1] for x in c if x.startswith("auto:")]
        self.fail("対象行が見つからない: " + title)

    def test_auto_extracts_existing_tag_from_title(self):
        self.assertEqual(self.auto("お見送り会 in 名古屋"), ["お見送り会"])

    def test_auto_prefers_longer_tag(self):
        self.assertEqual(self.auto("Seven Blooms Beyond 先行受付 Beyond"), ["Seven Blooms Beyond"])

    def test_auto_ascii_needs_word_boundary(self):
        self.assertEqual(self.auto("okazaki で食事", "DIARY"), ["日記更新"])  # KAZ は語の途中 -> 補完のみ
        self.assertEqual(self.auto("今日は KAZ と散歩", "DIARY"), ["KAZ"])
        self.assertEqual(self.auto("HappyHalloween 回", "EVENT"), [])  # Halloween は語の途中 -> 出ない

    def test_auto_skips_group_hidden_and_short_tags(self):
        self.assertEqual(self.auto("Girls² バラエティ出演", "EVENT"), [])
        self.assertEqual(self.auto("tiktok更新 のお知らせ", "EVENT"), [])
        self.assertEqual(self.auto("ab テスト", "EVENT"), [])

    def test_auto_fullwidth_not_matched(self):
        self.assertEqual(self.auto("ラキラキLOVE！リリース", "DIARY"), ["日記更新"])  # 全角！は一致しない

    def test_auto_fallback_by_contents(self):
        self.assertEqual(self.auto("ただの日記", "DIARY"), ["日記更新"])
        self.assertEqual(self.auto("ただの動画", "GTUBE"), ["Gtube"])
        self.assertEqual(self.auto("ただの放送", "GLRADIO"), ["がるらじ"])

    def test_auto_only_in_today_mode(self):
        logs = [row(1, "1000", "GTUBE", "お見送り会 in 名古屋", date="20261101"),
                row(2, "1100", "EVENT", "辞書用", tags=["お見送り会"], date="20261102")]
        pg = self.open(logs, ls=self.TAG)  # TODAY OFF
        self.assertFalse(any(x.startswith("auto:") for _, c in self.chips(pg) for x in c))

    def test_auto_skipped_when_row_has_tags_or_venue(self):
        logs = [row(1, "1000", "LIVE", "お見送り会 Live", venue="東京ガーデンシアター"),
                row(2, "1100", "EVENT", "お見送り会 別", tags=["お見送り会"])]
        pg = self.open(logs, ls=self.TODAY_ON)
        self.assertFalse(any(x.startswith("auto:") for _, c in self.chips(pg) for x in c))

    def test_auto_chip_click_searches(self):
        logs = [row(1, "1000", "GTUBE", "お見送り会 in 名古屋"),
                row(2, "1100", "EVENT", "辞書用", tags=["お見送り会"], date="20261119")]
        pg = self.open(logs, ls=self.TODAY_ON)
        pg.click(".tag-chip[data-kind=auto]")
        pg.wait_for_timeout(800)
        self.assertEqual(pg.input_value("#searchInput"), "お見送り会")


class TestRefRows(ViewerCase):
    """ANNIVERSARY の参照行(ref)は、参照元のvenue・tags・sns・抽出タグを同じ種別のチップで出す。"""
    TODAY_ON = {"gl_log_tag_mode": "true", "gl_log_today_mode": "true"}

    def ref_chips(self, srcs, ref_extra=None, ls=None):
        logs = list(srcs) + [row(900, "", "ANNIVERSARY", None, date="20251120", ref=srcs[0]["logid"], **(ref_extra or {}))]
        logs[-1].pop("title", None)
        logs += [row(901, "1100", "EVENT", "辞書用", tags=["お見送り会"], date="20261119")]
        pg = self.open(logs, ls=ls or self.TODAY_ON)
        res = pg.evaluate("""[...document.querySelectorAll('.item')].map(w => [w.querySelector('.item-title').textContent,
            [...w.querySelectorAll('.tag-chip')].map(c => c.dataset.kind + ':' + c.textContent)])""")
        return [c for t, c in res if "記念日" in t], pg

    def src(self, title, contents="LIVE", **kw):
        kw.setdefault("date", "20250101")
        return row(800, "1000", contents, title, **kw)

    def test_venue_inherited_as_venue_chip(self):
        got, _ = self.ref_chips([self.src("Girls2 Live", venue="東京ガーデンシアター")])
        self.assertEqual(got, [["venue:東京ガーデンシアター"]])

    def test_tags_inherited(self):
        got, _ = self.ref_chips([self.src("Girls2 Live", tags=["お見送り会"])])
        self.assertEqual(got, [["tag:お見送り会"]])

    def test_sns_tags_inherited(self):
        sns = [{"type": "x", "urls": [{"url": "https://x.com/a/status/1", "tags": ["挨拶"]}]}]
        got, _ = self.ref_chips([self.src("Girls2 Live", sns=sns)])
        self.assertEqual(got, [["sns:挨拶"]])

    def test_auto_tag_from_source_title(self):
        got, _ = self.ref_chips([self.src("お見送り会 in 名古屋", "EVENT")])
        self.assertEqual(got, [["auto:お見送り会"]])

    def test_auto_tag_fallback_uses_source_contents(self):
        got, _ = self.ref_chips([self.src("ただの日記", "DIARY")])
        self.assertEqual(got, [["auto:日記更新"]])

    def test_no_chip_when_source_has_nothing(self):
        got, _ = self.ref_chips([self.src("ただの予定", "EVENT")])
        self.assertEqual(got, [[]])

    def test_own_venue_wins_and_map_not_inherited(self):
        got, pg = self.ref_chips([self.src("Girls2 Live", venue="東京ガーデンシアター")],
                                 ref_extra={"venue": "横浜アリーナ"})
        self.assertEqual(got, [["venue:横浜アリーナ"]])
        _, pg = self.ref_chips([self.src("Girls2 Live", venue="東京ガーデンシアター")],
                               ls=dict(self.TODAY_ON, gl_log_map_mode="true"))
        # 参照元にmapが無くvenueだけの場合、参照行に地図ピンは出さない(venueそのものは引き継がない)
        self.assertEqual(pg.evaluate("[...document.querySelectorAll('.item')].filter(w => w.textContent.includes('記念日')).map(w => w.querySelectorAll('a.map-pin').length)"), [0])

    def test_venue_chip_click_searches_venue(self):
        """会場チップを押すと会場名で検索され、参照元の行が見つかる(ANNIVERSARYの登録年の行は検索結果に出さない仕様)。"""
        _, pg = self.ref_chips([self.src("Girls2 Live", venue="東京ガーデンシアター")])
        pg.click(".tag-chip[data-kind=venue]")
        pg.wait_for_timeout(800)
        self.assertEqual(pg.input_value("#searchInput"), "東京ガーデンシアター")
        self.assertIn("Girls2 Live", pg.inner_text("#daySlideArea"))


class TestAnniversaryYears(ViewerCase):
    """ANNIVERSARY の年別の行は、末尾の「記念日」を「N周年記念日」にして出す(N=表示年-元の登録年)。"""
    TODAY_ON = {"gl_log_today_mode": "true"}

    def titles(self, srcdate, **extra):
        src = row(800, "1000", "LIVE", "テスト公演", date=srcdate)
        ref = row(900, "", "ANNIVERSARY", None, date=srcdate, ref="id800", **extra)
        ref.pop("title", None)
        logs = [src, ref, row(901, "1100", "EVENT", "辞書用", date="20261119")]
        pg = self.open(logs, ls=self.TODAY_ON)
        return pg.evaluate("[...document.querySelectorAll('.item-title')].map(e => e.textContent)")

    def test_years_inserted_before_kinenbi(self):
        t = [x for x in self.titles("20231120") if "記念日" in x]
        self.assertEqual(t, ["テスト公演 3周年記念日"])

    def test_one_year(self):
        t = [x for x in self.titles("20251120") if "記念日" in x]
        self.assertEqual(t, ["テスト公演 1周年記念日"])

    def test_suffix_keeps_its_word(self):
        t = [x for x in self.titles("20231120", suffix="放送記念日") if "記念日" in x]
        self.assertEqual(t, ["テスト公演 放送3周年記念日"])

    def test_registered_year_itself_is_not_shown(self):
        self.assertEqual([x for x in self.titles("20261120") if "記念日" in x], [])


class TestStatDaysAnimation(ViewerCase):
    """披露実績で絞り込みを切り替えて経過日数が変わるとき、FILTER の件数と同じように数え直す(最終値は正しい日数)。"""

    def setup_modal(self):
        import unittest.mock as um
        sl = [{"setlistid": "202611180000", "title": "T1", "artist": "Girls\u00b2", "songs": [{"order": 1, "title": "A", "type": "song"}]},
              {"setlistid": "202611010000", "title": "T2", "artist": "Girls\u00b2", "songs": [{"order": 1, "title": "A", "type": "song"}]}]
        logs = [row(1, "1800", "LIVE", "T1", setlistid="202611180000"),
                row(2, "1800", "RELEASEEVENT", "T2", setlistid="202611010000")]
        with um.patch.object(sys.modules[__name__], "SETLISTS", sl):
            pg = self.open(logs)
        pg.evaluate("document.querySelector('.setlist-icon').click()")
        pg.wait_for_selector(".setlist-song-stat", state="attached")
        pg.evaluate("document.querySelector('.setlist-song-stat').click()")
        pg.wait_for_selector(".stat-tile-sub", state="attached")
        return pg

    def test_counts_to_new_value(self):
        pg = self.setup_modal()
        self.assertEqual(pg.evaluate("document.querySelector('.stat-tile-sub').textContent"), "2\u65E5\u524D")
        pg.evaluate("document.querySelector('[data-stat-filter=other]').click()")
        pg.wait_for_timeout(120)
        mid = pg.evaluate("document.querySelector('.stat-tile-sub').textContent")
        self.assertNotEqual(mid, "19\u65E5\u524D", "\u9014\u4E2D\u306E\u5024\u3092\u7D4C\u3066\u3044\u306A\u3044\uff08\u6700\u521D\u304B\u3089\u6700\u7D42\u5024\uff09")
        pg.wait_for_timeout(600)
        self.assertEqual(pg.evaluate("document.querySelector('.stat-tile-sub').textContent"), "19\u65E5\u524D")

    def test_count_tile_counts_too(self):
        pg = self.setup_modal()
        self.assertEqual(pg.evaluate("document.querySelector('.stat-tile-value').textContent"), "2")
        pg.evaluate("document.querySelector('[data-stat-filter=other]').click()")
        pg.wait_for_timeout(600)
        self.assertEqual(pg.evaluate("document.querySelector('.stat-tile-value').textContent"), "1")

    def test_no_motion_when_reduced(self):
        pg = self.setup_modal()
        pg.emulate_media(reduced_motion="reduce")
        pg.evaluate("document.querySelector('[data-stat-filter=other]').click()")
        self.assertEqual(pg.evaluate("document.querySelector('.stat-tile-sub').textContent"), "19\u65E5\u524D")


class TestOfficialLinks(ViewerCase):
    """HELP の OFFICIAL LINKS ボタンで、公式リンク一覧のポップアップが開く(他のポップアップと同じ表示アニメーション)。"""

    def test_open_and_close(self):
        pg = self.open([row(1, "1800", "LIVE", "公演")])
        pg.evaluate("document.getElementById('helpBtn').click()")
        pg.wait_for_selector("#helpModalOverlay.is-open")
        pg.evaluate("document.getElementById('officialLinksBtn').click()")
        pg.wait_for_selector("#officialLinksOverlay.is-open")
        links = pg.evaluate("""[...document.querySelectorAll('#officialLinksModal a')].map(a => [a.textContent, a.href, a.target, a.rel])""")
        self.assertEqual(len(links), 47)
        for _, href, target, rel in links:
            self.assertTrue(href.startswith("https://"))
            self.assertEqual(target, "_blank")
            self.assertIn("noopener", rel)
        names = pg.evaluate("[...document.querySelectorAll('.official-name')].map(e => e.textContent)")
        self.assertEqual(names, ["Girls\u00b2", "Laki", "CL", "miracle\u00b2", "magical\u00b2", "mirage\u00b2", "lovely\u00b2"])
        # 表示アニメーション: 開いたあとは通常位置、閉じる前は少し下・小さい(共通の .popup-box と同じ)
        self.assertEqual(pg.evaluate("getComputedStyle(document.querySelector('#officialLinksModal')).transition").count("transform"), 1)
        # HELP より前面に出ている
        self.assertEqual(pg.evaluate("""(() => { const r = document.getElementById('officialLinksModal').getBoundingClientRect();
            const e = document.elementFromPoint(r.left + r.width / 2, r.top + 20); return !!e.closest('#officialLinksOverlay'); })()"""), True)
        pg.keyboard.press("Escape")
        pg.wait_for_selector("#officialLinksOverlay:not(.is-open)", state="attached")
        self.assertTrue(pg.evaluate("document.getElementById('helpModalOverlay').classList.contains('is-open')"))


class TestVideoLookup(ViewerCase):
    """映像アイコン: artist が一致する同名曲があればその曲の映像だけ。無いとき(カバーなど)は曲名だけで引く。"""

    def test_other_artists_video_is_not_used_for_own_song(self):
        import unittest.mock as um
        vids = [{"type": "MV", "url": "https://youtu.be/abcdefghijk"}]
        songs = [{"artist": "Girls²", "title": "A", "videos": vids}, {"artist": "Laki", "title": "A"},
                 {"artist": "Girls²", "title": "B", "videos": vids}]
        sl = [{"setlistid": "S1", "title": "T", "artist": "Laki",
               "songs": [{"order": 1, "title": "A"}, {"order": 2, "title": "B"}]}]
        with um.patch.object(sys.modules[__name__], "SETLISTS", sl):
            pg = self.open([row(1, "1800", "LIVE", "公演", setlistid="S1")], route_state={"songs": songs})
            pg.evaluate("document.querySelector('.setlist-icon').click()")
            pg.wait_for_selector(".setlist-song-order", state="attached")
        shown = pg.evaluate("[...document.querySelectorAll('.setlist-song-order')]"
                            ".map(e => !!e.parentNode.querySelector('.song-vid[data-song]'))")
        self.assertEqual(shown, [False, True])
        self.assertEqual(self.errors, [])


class TestVideoThumbnails(ViewerCase):
    """動画ポップアップの THUMBNAIL スイッチ: 最初は OFF(番号表示・画像は読まない)。ON でサムネイルと埋め込み再生。"""

    def setup_popup(self):
        pg = self.open([row(1, "1800", "LIVE", "公演")])
        self.requests = []
        pg.on("request", lambda r: self.requests.append(r.url) if "ytimg" in r.url or "youtube" in r.url else None)
        pg.route("https://i.ytimg.com/**", lambda r: r.fulfill(status=200, content_type="image/svg+xml",
                                                             body='<svg xmlns="http://www.w3.org/2000/svg"/>'))
        pg.route("https://www.youtube-nocookie.com/**", lambda r: r.fulfill(status=200, content_type="text/html", body="player"))
        pg.route("https://www.youtube.com/iframe_api", lambda r: r.abort())  # 既定では YouTube の API に出ない(各テストが必要なら差し替える)
        pg.evaluate("""() => {
            const links = document.getElementById('vidModalBody');
            document.getElementById('vidModalOverlay').classList.add('is-open');
            links.innerHTML = '<div class="sns-modal-type-row"><span class="sns-modal-links"><span class="sns-modal-item">'
              + '<a class="sns-modal-link" href="https://youtu.be/abcdefghijk?t=1m5s" data-yt="abcdefghijk" data-start="65"><span class="vid-num">1</span></a>'
              + '<a class="vid-open" href="https://youtu.be/abcdefghijk?t=1m5s" target="_blank" rel="noopener noreferrer">Open in YouTube</a>'
              + '</span></span></div>';
        }""")
        return pg

    def test_off_by_default_then_play(self):
        pg = self.setup_popup()
        state = "document.getElementById('vidThumbSwitch').getAttribute('aria-checked')"
        self.assertEqual(pg.evaluate(state), "false")
        self.assertEqual(self.requests, [])
        pg.click("#vidThumbSwitch")
        self.assertEqual(pg.evaluate(state), "true")
        self.assertEqual(pg.evaluate("localStorage.getItem('vidThumbMode')"), "1")
        pg.wait_for_selector("#vidModal .vid-thumb", state="attached")
        # 小さいサムネイルには「Open in YouTube」を出さない。再生と同じ大きさ(one-wide)のときだけ、サムネイルの下に出す(再生ボタンを押さずに遷移できる)
        self.assertFalse(pg.is_visible("#vidModal .vid-open"))
        pg.evaluate("document.getElementById('vidModal').classList.add('one-wide')")
        self.assertTrue(pg.is_visible("#vidModal .vid-open"))
        self.assertEqual(pg.evaluate("getComputedStyle(document.querySelector('#vidModal .vid-open')).textDecorationLine"), "none")
        self.assertEqual(pg.inner_text("#vidModal .vid-open"), "Open in YouTube")
        self.assertEqual(pg.get_attribute("#vidModal .vid-open", "target"), "_blank")
        pg.wait_for_selector("#vidModal .sns-modal-link.has-thumb")
        pg.wait_for_timeout(300)
        r = pg.evaluate("""() => { const a = document.querySelector('#vidModal .sns-modal-link').getBoundingClientRect(), b = document.querySelector('#vidModal .vid-open').getBoundingClientRect(); return [a.right, a.bottom, b.right, b.top]; }""")
        self.assertGreaterEqual(r[3], r[1] - 0.5)  # サムネイルに重ならない(すぐ下)
        self.assertLessEqual(r[3], r[1] + 12)
        self.assertLessEqual(r[2], r[0] + 0.5); self.assertGreater(r[2], r[0] - 24)  # 右端に揃う(大きいサムネイルは枠いっぱいに広げるので、数px内側)
        pg.click("#vidModal .sns-modal-link")
        self.assertFalse(pg.is_visible("#vidModal .vid-open"))
        frame = pg.locator("#vidModal iframe")
        self.assertIn("/embed/abcdefghijk?", frame.get_attribute("src"))
        self.assertIn("start=65", frame.get_attribute("src"))
        self.assertGreaterEqual(frame.evaluate("e => e.offsetHeight"), 200)
        pg.click("#vidModalCloseBtn")
        pg.wait_for_selector("#vidModal iframe", state="detached")
        self.assertEqual(self.errors, [])

    FAKE_YT_API = """
        window.YT = { Player: function (el, opts) { window.__ytOpts = opts; window.__ytEl = el; } };
        setTimeout(function () { window.onYouTubeIframeAPIReady && window.onYouTubeIframeAPIReady(); }, 0);
    """

    def test_blocked_embed_shows_note_and_button_link(self):
        pg = self.setup_popup()
        pg.route("https://www.youtube.com/iframe_api", lambda r: r.fulfill(status=200, content_type="text/javascript", body=self.FAKE_YT_API))
        pg.click("#vidThumbSwitch")
        pg.wait_for_selector("#vidModal .sns-modal-link.has-thumb")
        pg.click("#vidModal .sns-modal-link")
        self.assertIn("enablejsapi=1", pg.locator("#vidModal iframe").get_attribute("src"))
        pg.wait_for_function("window.__ytOpts")
        self.assertFalse(pg.is_visible("#vidModal .vid-blocked"))  # 再生できるうちは何も足さない
        pg.evaluate("window.__ytOpts.events.onError({ data: 2 })")  # 埋め込み禁止ではないエラー(パラメータ不正)は対象外
        self.assertFalse(pg.is_visible("#vidModal .vid-blocked"))
        pg.evaluate("window.__ytOpts.events.onError({ data: 150 })")
        self.assertEqual(pg.inner_text("#vidModal .vid-blocked"), "This video cannot be played here.")
        self.assertEqual(pg.inner_text("#vidModal .vid-player a"), "Open in YouTube")
        self.assertEqual(pg.get_attribute("#vidModal .vid-player a", "target"), "_blank")
        self.assertEqual(pg.locator("#vidModal .vid-blocked").count(), 1)
        pg.evaluate("window.__ytOpts.events.onError({ data: 101 })")  # 2回目以降は注記を増やさない
        self.assertEqual(pg.locator("#vidModal .vid-blocked").count(), 1)
        self.assertEqual(self.errors, [])

    def test_api_unavailable_keeps_playing(self):
        pg = self.setup_popup()
        pg.route("https://www.youtube.com/iframe_api", lambda r: r.abort())
        pg.click("#vidThumbSwitch")
        pg.wait_for_selector("#vidModal .sns-modal-link.has-thumb")
        pg.click("#vidModal .sns-modal-link")
        self.assertIn("/embed/abcdefghijk?", pg.locator("#vidModal iframe").get_attribute("src"))
        pg.wait_for_timeout(300)
        self.assertEqual(pg.locator("#vidModal .vid-blocked").count(), 0)
        self.assertEqual(pg.inner_text("#vidModal .vid-player a"), "Open in YouTube")


class TestTagEdgeLine(ViewerCase):
    """タグを切り替えられる場所(行の下端)に当たると、PCでは線が青くなる。スマホでは切り替えたとき1回だけ光る"""
    LOGS = [row(2, "1700", "LIVE", "tagged", tags=["a", "b"]), row(3, "1600", "LIVE", "plain")]

    def edge(self, pg, i):
        return pg.evaluate("i => { const r = document.querySelectorAll('.item')[i].getBoundingClientRect(); return [r.left + r.width / 2, r.bottom - 3, r.top + r.height / 2]; }", i)

    def color(self, pg, i):
        return pg.evaluate("i => getComputedStyle(document.querySelectorAll('.item')[i]).borderBottomColor", i)

    def test_pc_line_turns_blue_on_switching_place(self):
        pg = self.open(self.LOGS, viewport=(1280, 800))
        pg.wait_for_timeout(600)
        base = self.color(pg, 0)
        x, y_edge, y_mid = self.edge(pg, 0)
        z = pg.evaluate("window.__zoom ? window.__zoom() : 1")
        pg.mouse.move(x * z, y_mid * z)
        pg.wait_for_timeout(300)
        self.assertEqual(self.color(pg, 0), base)  # 行の途中では変わらない
        pg.mouse.move(x * z, y_edge * z)
        pg.wait_for_timeout(300)
        self.assertNotEqual(self.color(pg, 0), base)
        self.assertEqual(pg.evaluate("document.querySelectorAll('.item')[0].classList.contains('tag-edge')"), True)
        pg.mouse.move(x * z, (pg.evaluate("document.querySelectorAll('.item')[1].getBoundingClientRect().bottom") - 3) * z)  # タグのない行は変わらない
        pg.wait_for_timeout(300)
        self.assertEqual(pg.evaluate("document.querySelectorAll('.item.tag-edge').length"), 0)
        self.assertEqual(self.errors, [])

    def test_phone_line_flashes_once_when_switched(self):
        pg = self.open(self.LOGS, viewport=(390, 800), ctx_opts={"is_mobile": True, "has_touch": True})
        pg.wait_for_timeout(600)
        base = self.color(pg, 0)
        x, y_edge, _ = self.edge(pg, 0)
        pg.evaluate("([x, y]) => document.querySelectorAll('.item')[0].dispatchEvent(new MouseEvent('click', { bubbles: true, clientX: x, clientY: y }))", [x, y_edge])  # 実機のタップは近くのタイトルに寄せられることがあるため、クリックを直接送る
        pg.wait_for_timeout(60)
        self.assertEqual(pg.evaluate("document.querySelectorAll('.item')[0].classList.contains('tag-flash')"), True)
        self.assertEqual(pg.evaluate("document.querySelectorAll('.item')[0].classList.contains('tag-show')"), True)  # 切り替えも従来どおり
        pg.wait_for_timeout(600)
        self.assertEqual(pg.evaluate("document.querySelectorAll('.item')[0].classList.contains('tag-flash')"), False)
        self.assertEqual(self.color(pg, 0), base)
        self.assertEqual(pg.evaluate("document.querySelectorAll('.item.tag-edge').length"), 0)  # スマホはホバーの青にならない
        self.assertEqual(self.errors, [])


class TestTagReshowOnTouch(ViewerCase):
    """スマホ: タグを非表示にした行は、下の余白が広く、下端16px以内を押せば再表示できる(PCは10px)"""
    LOGS = [row(2, "1700", "LIVE", "tagged", tags=["a", "b"])]

    def click_at(self, pg, back):
        z = pg.evaluate("window.__zoom ? window.__zoom() : 1")  # PC の html zoom: 座標は rect の zoom 倍
        x, y = pg.evaluate("() => { const r = document.querySelector('.item').getBoundingClientRect(); return [r.left + r.width / 2, r.bottom]; }")
        pg.mouse.click(x * z, (y - back) * z)
        pg.wait_for_timeout(450)

    def test_phone_hidden_row_has_wider_strip(self):
        pg = self.open(self.LOGS, viewport=(390, 800), ctx_opts={"is_mobile": True, "has_touch": True})
        pg.wait_for_timeout(500)
        if not pg.evaluate("document.querySelector('.items').classList.contains('tag-mode')"):
            pg.click("#tagToggleBtn")  # 全体のタグ表示ON
        pg.wait_for_timeout(400)
        self.click_at(pg, 3)  # この行だけ非表示
        self.assertTrue(pg.evaluate("document.querySelector('.item').classList.contains('tag-hide')"))
        self.assertEqual(pg.evaluate("parseFloat(getComputedStyle(document.querySelector('.item')).paddingBottom)"), 14)
        self.click_at(pg, 13)  # 12px 上でも再表示できる
        self.assertFalse(pg.evaluate("document.querySelector('.item').classList.contains('tag-hide')"))
        self.assertEqual(self.errors, [])

    def test_pc_hidden_row_keeps_narrow_strip(self):
        pg = self.open(self.LOGS, viewport=(1280, 800))
        pg.wait_for_timeout(500)
        if not pg.evaluate("document.querySelector('.items').classList.contains('tag-mode')"):
            pg.click("#tagToggleBtn")
        pg.wait_for_timeout(400)
        self.click_at(pg, 3)
        self.assertTrue(pg.evaluate("document.querySelector('.item').classList.contains('tag-hide')"))
        self.assertEqual(pg.evaluate("parseFloat(getComputedStyle(document.querySelector('.item')).paddingBottom)"), 6)
        self.click_at(pg, 13)  # 10px より上は反応しない
        self.assertTrue(pg.evaluate("document.querySelector('.item').classList.contains('tag-hide')"))
        self.assertEqual(self.errors, [])


class TestSnsEmbed(ViewerCase):
    def test_instagram_and_tiktok_open_inside_popup(self):
        urls = ["https://www.instagram.com/p/AbC_d-1/", "https://vt.tiktok.com/ZSabc123/",
                "https://www.instagram.com/someone/", "https://www.instagram.com/reels/XyZ9/"]
        sns = [{"type": "instagram", "urls": [{"url": u, "member": ["YZH"], "with": ["MMK"]} for u in urls]}]
        for vw, vh in ((1280, 800), (360, 780)):
            pg = self.open([row(2, "1700", "SNS", "post", sns=sns)], viewport=(vw, vh))
            pg.click("#linkToggleBtn")
            pg.route("https://www.instagram.com/**", lambda r: r.fulfill(status=200, content_type="text/html", body="x"))
            pg.route("https://www.tiktok.com/**", lambda r: r.fulfill(
                status=200, content_type="application/json", headers={"access-control-allow-origin": "*"},
                body='{"embed_product_id":"123456"}') if "/oembed" in r.request.url else r.fulfill(status=200, content_type="text/html", body="x"))
            pg.click(".link-icon")
            pg.wait_for_selector("#snsModalOverlay.is-open")
            self.assertEqual(pg.query_selector_all("#snsScopeSwitch"), [])
            # ランプは常に member と with の両方
            self.assertEqual(pg.eval_on_selector_all("#snsModal .sns-modal-lamps:first-of-type > i", "a=>a.filter(e=>e.offsetWidth).length"), 8)
            self.assertEqual(pg.get_attribute("#snsEmbedSwitch", "aria-checked"), "false")
            pg.click("#snsEmbedSwitch")
            links = pg.query_selector_all("#snsModal a.sns-modal-link")
            src = lambda: pg.eval_on_selector_all("#snsModal .sns-embed iframe", "a=>a.map(e=>e.src)")
            links[0].click()
            pg.wait_for_selector("#snsModal .sns-embed iframe", state="attached")
            self.assertEqual(src(), ["https://www.instagram.com/p/AbC_d-1/embed/"])
            pg.wait_for_timeout(400)
            self.assertGreaterEqual(pg.eval_on_selector("#snsModal .sns-embed iframe", "e=>e.offsetWidth"), 326)
            self.assertFalse(pg.eval_on_selector("#snsModal", "e=>e.scrollWidth>e.clientWidth"))
            pg.wait_for_timeout(600)  # スクロール後も番号ボタンが見えている
            self.assertTrue(pg.evaluate("(()=>{const a=document.querySelector('#snsModal .sns-modal-link.is-shown').getBoundingClientRect(),m=document.querySelector('#snsModal').getBoundingClientRect();return a.top>=m.top-1&&a.bottom<=m.bottom})()"))
            links[1].click()
            pg.wait_for_function("document.querySelector('#snsModal iframe[src*=player]')")
            self.assertEqual(src(), ["https://www.tiktok.com/player/v1/123456"])
            links[3].click()
            self.assertEqual(src(), ["https://www.instagram.com/reel/XyZ9/embed/"])
            links[3].click()  # 同じ番号で閉じる
            self.assertEqual(src(), [])
            # アカウントのページは別タブのまま
            with pg.context.expect_page():
                links[2].click()
            self.assertEqual(src(), [])
            links[0].click()
            pg.click("#snsModalCloseBtn")
            pg.wait_for_function("!document.querySelector('#snsModal .sns-embed')")
            pg.click(".link-icon")
            self.assertEqual(pg.get_attribute("#snsEmbedSwitch", "aria-checked"), "true")

    def test_youtube_thumbnails_follow_embed_switch(self):
        sns = [{"type": "youtube", "urls": [{"url": "https://www.youtube.com/watch?v=abcdefghijk", "member": ["YZH"]},
                                            {"url": "https://www.youtube.com/shorts/ZYXWVUTSRQP"},
                                            {"url": "https://www.youtube.com/@channel"}]}]
        pg = self.open([row(2, "1700", "SNS", "post", sns=sns)])
        reqs = []
        pg.route("https://i.ytimg.com/**", lambda r: (reqs.append(r.request.url), r.abort()))
        pg.route("https://www.youtube-nocookie.com/**", lambda r: r.fulfill(status=200, content_type="text/html", body="x"))
        pg.click("#linkToggleBtn")
        pg.click(".link-icon")
        pg.wait_for_selector("#snsModalOverlay.is-open")
        pg.wait_for_timeout(600)
        self.assertEqual(pg.locator("#snsModal .sns-thumb").count(), 0)  # OFF: 画像は読み込まない
        pg.click("#snsEmbedSwitch")
        pg.wait_for_selector("#snsModal .sns-thumb", state="attached")
        pg.wait_for_timeout(500)
        self.assertEqual(pg.locator("#snsModal .sns-thumb").count(), 2)  # チャンネルのページは対象外
        self.assertTrue(any("/vi/abcdefghijk/mqdefault.jpg" in u for u in reqs))
        self.assertTrue(any("/vi/ZYXWVUTSRQP/maxresdefault.jpg" in u for u in reqs))
        self.assertTrue(any("/vi/ZYXWVUTSRQP/hqdefault.jpg" in u for u in reqs))  # 大きい画像が無いとき(ここでは読込失敗)の代わり
        ratio = lambda sel: pg.eval_on_selector(sel, "e=>{const r=e.getBoundingClientRect();return Math.round(r.width/r.height*100)/100}")
        self.assertEqual(ratio("#snsModal a[data-yt=abcdefghijk]"), 1.78)
        self.assertEqual(ratio("#snsModal a[data-short]"), 0.56)
        self.assertLess(pg.eval_on_selector("#snsModal a[data-short]", "e=>e.offsetWidth"), pg.eval_on_selector("#snsModal a[data-yt=abcdefghijk]", "e=>e.offsetWidth") * 0.75)  # Shorts は3列なので狭い枠
        # 再生・表示中に、表示部分以外(タイトルなど)を触ると閉じる
        pg.click("#snsModal a[data-yt=abcdefghijk]")
        pg.wait_for_selector("#snsModal .sns-embed iframe", state="attached")
        pg.click("#snsModal .sns-modal-type-label")
        self.assertEqual(pg.locator("#snsModal .sns-embed").count(), 0)
        pg.click("#snsModal a[data-yt=abcdefghijk]")
        pg.wait_for_selector("#snsModal .sns-embed iframe", state="attached")
        pg.click("#snsModal a[data-short]")  # 別の番号は切り替え
        pg.wait_for_function("document.querySelector('#snsModal .sns-embed iframe') && document.querySelector('#snsModal .sns-embed iframe').src.includes('ZYXWVUTSRQP')")
        self.assertEqual(pg.locator("#snsModal .sns-embed").count(), 1)
        pg.click("#snsEmbedSwitch")  # OFF: 画像は消え(非表示)、番号だけに戻る
        self.assertFalse(pg.eval_on_selector("#snsModal .sns-thumb", "e=>e.offsetWidth>0"))
        self.assertEqual(self.errors, [])

    def test_youtube_shorts_listed_after_normal_in_columns_2_and_3(self):
        yt = lambda i: {"url": "https://www.youtube.com/watch?v=" + chr(97 + i) * 11}
        sh = lambda i: {"url": "https://www.youtube.com/shorts/" + chr(65 + i) * 11}
        sns = [{"type": "youtube", "urls": [sh(0), yt(0), sh(1), yt(1), yt(2), sh(2), sh(3)]}]  # 並びが崩れたデータでも、表示は通常が先
        pg = self.open([row(2, "1700", "SNS", "post", sns=sns)])
        pg.route("https://i.ytimg.com/**", lambda r: r.abort())
        pg.click("#linkToggleBtn")
        pg.click(".link-icon")
        pg.wait_for_selector("#snsModalOverlay.is-open")
        pg.click("#snsEmbedSwitch")
        pg.wait_for_timeout(700)
        self.assertEqual(pg.eval_on_selector_all("#snsModal a[data-yt]", "a=>a.map(e=>!!e.dataset.short)"), [False, False, False, True, True, True, True])
        tops = pg.eval_on_selector_all("#snsModal a[data-yt]", "a=>a.map(e=>Math.round(e.getBoundingClientRect().top))")
        lefts = pg.eval_on_selector_all("#snsModal a[data-yt]", "a=>a.map(e=>Math.round(e.getBoundingClientRect().left))")
        self.assertEqual(tops[0], tops[1])  # 通常は横に2つ
        self.assertGreater(tops[2], tops[1])
        self.assertTrue(tops[3] == tops[4] == tops[5] and tops[6] > tops[5])  # Shortsは横に3つ
        self.assertTrue(lefts[3] < lefts[4] < lefts[5])
        self.assertEqual(self.errors, [])

    def test_close_button_stays_when_popup_scrolls(self):
        sns = [{"type": "instagram", "urls": [{"url": "https://www.instagram.com/p/a%d/" % i} for i in range(80)]}]
        pg = self.open([row(2, "1700", "SNS", "post", sns=sns)], viewport=(390, 600))
        pg.click("#linkToggleBtn")
        pg.click(".link-icon")
        pg.wait_for_selector("#snsModalOverlay.is-open")
        pg.wait_for_timeout(600)
        pos = lambda: pg.evaluate("(()=>{const b=document.querySelector('#snsModalCloseBtn').getBoundingClientRect(),m=document.querySelector('#snsModal').getBoundingClientRect();return [Math.round(b.top-m.top),Math.round(m.right-b.right)]})()")
        before = pos()
        self.assertTrue(pg.evaluate("(()=>{const m=document.querySelector('#snsModal');return m.scrollHeight>m.clientHeight})()"))
        pg.evaluate("document.querySelector('#snsModal').scrollTop = 250")
        pg.wait_for_timeout(200)
        self.assertEqual(pos(), before)
        self.assertEqual(before, [10, 10])

    def test_youtube_blocked_embed_shows_note_and_button_link(self):
        sns = [{"type": "youtube", "urls": [{"url": "https://www.youtube.com/watch?v=abcdefghijk"}]}]
        pg = self.open([row(2, "1700", "SNS", "post", sns=sns)])
        pg.route("https://www.youtube-nocookie.com/**", lambda r: r.fulfill(status=200, content_type="text/html", body="x"))
        pg.route("https://www.youtube.com/iframe_api", lambda r: r.fulfill(status=200, content_type="text/javascript", body="""
            window.YT = { Player: function (el, opts) { window.__ytOpts = opts; } };
            setTimeout(function () { window.onYouTubeIframeAPIReady && window.onYouTubeIframeAPIReady(); }, 0);"""))
        pg.click("#linkToggleBtn")
        pg.click(".link-icon")
        pg.wait_for_selector("#snsModalOverlay.is-open")
        pg.click("#snsEmbedSwitch")
        pg.query_selector_all("#snsModal a.sns-modal-link")[0].click()
        pg.wait_for_function("window.__ytOpts")
        self.assertEqual(pg.locator("#snsModal .vid-blocked").count(), 0)
        pg.evaluate("window.__ytOpts.events.onError({ data: 2 })")
        self.assertEqual(pg.locator("#snsModal .vid-blocked").count(), 0)
        pg.evaluate("window.__ytOpts.events.onError({ data: 101 })")
        self.assertEqual(pg.inner_text("#snsModal .sns-embed .vid-blocked"), "This video cannot be played here.")
        self.assertEqual(pg.inner_text("#snsModal .sns-embed > a"), "Open in YouTube")
        pg.evaluate("window.__ytOpts.events.onError({ data: 150 })")
        self.assertEqual(pg.locator("#snsModal .vid-blocked").count(), 1)
        self.assertEqual(self.errors, [])

    def test_youtube_and_shorts_open_inside_popup(self):
        urls = ["https://www.youtube.com/watch?v=abcdefghijk&t=30", "https://youtube.com/shorts/ZYXWVUTSRQP", "https://www.youtube.com/@channel"]
        sns = [{"type": "youtube", "urls": [{"url": u} for u in urls]}]
        pg = self.open([row(2, "1700", "SNS", "post", sns=sns)])
        pg.route("https://www.youtube-nocookie.com/**", lambda r: r.fulfill(status=200, content_type="text/html", body="x"))
        pg.route("https://www.youtube.com/iframe_api", lambda r: r.abort())  # 既定では YouTube の API に出ない
        pg.click("#linkToggleBtn")
        pg.click(".link-icon")
        pg.wait_for_selector("#snsModalOverlay.is-open")
        pg.click("#snsEmbedSwitch")
        links = pg.query_selector_all("#snsModal a.sns-modal-link")
        src = lambda: pg.eval_on_selector_all("#snsModal .sns-embed iframe", "a=>a.map(e=>e.src)")
        links[0].click()
        pg.wait_for_selector("#snsModal .sns-embed iframe", state="attached")
        origin = pg.evaluate("encodeURIComponent(location.origin)")
        self.assertEqual(src(), ["https://www.youtube-nocookie.com/embed/abcdefghijk?autoplay=1&playsinline=1&rel=0&enablejsapi=1&origin=%s&start=30" % origin])
        links[2].click()  # 表示は通常 → チャンネル → Shorts の順(Shortsは後ろ)
        self.assertIn("/embed/ZYXWVUTSRQP?", src()[0])
        pg.wait_for_timeout(300)
        w, h = pg.eval_on_selector("#snsModal .sns-embed iframe", "e=>[e.offsetWidth,e.offsetHeight]")
        self.assertLess(abs(h - w * 16 / 9), 3)  # Shorts は縦長
        links[0].click()
        pg.wait_for_timeout(300)
        w, h = pg.eval_on_selector("#snsModal .sns-embed iframe", "e=>[e.offsetWidth,e.offsetHeight]")
        self.assertLess(abs(h - w * 9 / 16), 3)  # 通常の動画は横長
        links[2].click()
        self.assertEqual(pg.inner_text("#snsModal .sns-embed > a"), "Open in YouTube")
        with pg.context.expect_page():
            links[1].click()  # チャンネルのページは別タブ

    def test_instagram_row_link_opens_single_popup(self):
        rows = [row(2, "1700", "SNS", "post", url="https://www.instagram.com/reel/AbC_d-1/"),
                row(3, "1600", "SNS", "profile", url="https://www.instagram.com/someone/")]
        pg = self.open(rows)
        pg.route("https://www.instagram.com/**", lambda r: r.fulfill(status=200, content_type="text/html", body="x"))
        pg.click("a.item-title:has-text('post')")
        pg.wait_for_selector("#postModalOverlay.is-open")
        self.assertEqual(pg.eval_on_selector_all("#postModal iframe", "a=>a.map(e=>e.src)"), ["https://www.instagram.com/reel/AbC_d-1/embed/"])
        self.assertEqual(pg.inner_text("#postModal .sns-embed > a"), "Open in Instagram")
        pg.wait_for_timeout(300)
        self.assertGreaterEqual(pg.eval_on_selector("#postModal iframe", "e=>e.offsetHeight"), 300)
        pg.click("#postModalCloseBtn")
        pg.wait_for_function("!document.querySelector('#postModal iframe')")
        with pg.context.expect_page():  # アカウントのページは別タブ
            pg.click("a.item-title:has-text('profile')")
        self.assertFalse(pg.eval_on_selector("#postModalOverlay", "e=>e.classList.contains('is-open')"))

    def test_web_site_row_link_opens_in_popup_only_for_confirmed_sites(self):
        ok = ["https://girls2-fc.jp/page/news/1257997058485256192", "https://www.tokyoheadline.com/880392/", "https://mu-mo.net/x" ]
        rows = [row(2, "1700", "ETC", "fcnews", url=ok[0]), row(3, "1600", "ETC", "headline", url=ok[1]),
                row(4, "1500", "ETC", "tbs", url="https://www.tbs.co.jp/ookami_tbs/"),
                row(5, "1400", "DIARY", "fcblog", url="https://girls2-fc.jp/page/lucky2blogs/1258781108657455104"),
                row(6, "1300", "ETC", "gtube", url="https://girls2-fc.jp/page/gtube"),
                row(7, "1200", "ETC", "plain", url="http://www.tokyoheadline.com/880392/")]
        pg = self.open(rows)
        pg.route("https://girls2-fc.jp/**", lambda r: r.fulfill(status=200, content_type="text/html", body="x"))
        pg.route("https://www.tokyoheadline.com/**", lambda r: r.fulfill(status=200, content_type="text/html", body="x"))
        pg.click("a.item-title:has-text('fcnews')")
        pg.wait_for_selector("#postModal iframe", state="attached")
        self.assertEqual(pg.eval_on_selector("#postModal iframe", "e=>e.src"), ok[0])
        self.assertIn("allow-same-origin", pg.get_attribute("#postModal iframe", "sandbox"))
        self.assertNotIn("allow-top-navigation", pg.get_attribute("#postModal iframe", "sandbox"))
        self.assertEqual(pg.text_content("#postModal .sns-embed > a"), "Open in Web")
        self.assertGreaterEqual(pg.eval_on_selector("#postModal .sns-web-frame", "e=>e.offsetHeight"), 300)
        # viewerの文字サイズ設定と同じ倍率で、枠ごと拡大・縮小(見た目の幅は変わらず、ページの表示幅が変わる)
        w0 = pg.eval_on_selector("#postModal .sns-web-frame", "e=>e.offsetWidth")
        for sc in (1.5, 0.5):
            pg.evaluate("v => document.documentElement.style.setProperty('--data-font-scale', v)", str(sc))
            iw, tf = pg.eval_on_selector("#postModal iframe", "e=>[e.offsetWidth, getComputedStyle(e).transform]")
            self.assertLess(abs(iw * sc - w0), 2)
            self.assertIn("matrix(%s" % sc, tf)
        pg.evaluate("document.documentElement.style.removeProperty('--data-font-scale')")
        pg.click("#postModalCloseBtn")
        pg.wait_for_function("!document.querySelector('#postModal iframe')")
        pg.click("a.item-title:has-text('headline')")
        pg.wait_for_selector("#postModal iframe", state="attached")
        self.assertEqual(pg.text_content("#postModal .sns-embed > a"), "Open in Web")
        pg.click("#postModalCloseBtn")
        for name in ("tbs", "fcblog", "gtube", "plain"):  # 禁止されているサイト・会員限定ページ・httpは、従来どおり別タブ
            with pg.context.expect_page():
                pg.click("a.item-title:has-text('%s')" % name)
            self.assertFalse(pg.eval_on_selector("#postModalOverlay", "e=>e.classList.contains('is-open')"))

    def test_short_map_url_opens_map_popup(self):
        known, unknown = "https://maps.app.goo.gl/known1", "https://maps.app.goo.gl/unknown2"
        rows = [row(2, "1700", "TOUR", "known", map=known, venue="Venue X"), row(3, "1600", "TOUR", "unknown", map=unknown)]
        pg = self.open(rows)
        pg.route("https://raw.githubusercontent.com/piscenake52/gllogs/main/data/maps/maps.json", lambda r: r.fulfill(
            status=200, content_type="application/json", body='{"%s":{"name":"Hall","lat":"35.1","lng":"139.2"}}' % known))
        pg.route("https://www.google.com/**", lambda r: r.fulfill(status=200, content_type="text/html", body="x"))
        pg.click("#mapToggleBtn")
        pg.click(".item:has-text('known') >> nth=0 >> a.map-pin")
        pg.wait_for_selector("#mapModal iframe", state="attached")
        self.assertEqual(pg.eval_on_selector("#mapModal iframe", "e=>e.src"), "https://www.google.com/maps?q=35.1%2C139.2&z=16&hl=ja&output=embed")
        self.assertEqual(pg.get_attribute("#mapModal a.map-open", "href"), known)
        self.assertEqual(pg.inner_text("#mapModal .map-modal-title"), "Venue X")  # 左上に📍と場所名
        self.assertTrue(pg.is_visible("#mapModal .map-modal-title svg"))
        pg.click("#mapModalCloseBtn")
        pg.wait_for_function("!document.querySelector('#mapModal iframe')")
        pg.click(".item:has-text('unknown') a.map-pin")  # 対応表にない短縮URLは、リンクだけ
        pg.wait_for_selector("#mapModal a.map-open")
        pg.wait_for_timeout(300)
        self.assertEqual(pg.query_selector_all("#mapModal iframe"), [])
        self.assertEqual(pg.get_attribute("#mapModal a.map-open", "href"), unknown)
        self.assertEqual(pg.query_selector_all("#mapModal .map-modal-title"), [])  # 場所名がなければ出さない

    def test_x_post_opens_inside_popup(self):
        urls = ["https://x.com/Girls2_official/status/111", "https://twitter.com/a/status/222/photo/1",
                "https://x.com/Girls2_official"]
        sns = [{"type": "x", "urls": [{"url": u} for u in urls]}]
        stub = ("window.__loads=(window.__loads||0)+1;window.twttr={ready:f=>f(window.twttr),widgets:{createTweet:(id,el,o)=>{"
                "if(id==='222')return Promise.resolve(undefined);const f=document.createElement('iframe');f.dataset.id=id;"
                "f.dataset.dnt=o.dnt;el.appendChild(f);return Promise.resolve(f)}}};")
        pg = self.open([row(2, "1700", "SNS", "post", sns=sns)])
        pg.route("https://platform.twitter.com/**", lambda r: r.fulfill(status=200, content_type="application/javascript", body=stub))
        pg.click("#linkToggleBtn")
        pg.click(".link-icon")
        pg.wait_for_selector("#snsModalOverlay.is-open")
        pg.click("#snsEmbedSwitch")
        self.assertIsNone(pg.evaluate("window.__loads || null"))  # 押すまで読み込まない
        links = pg.query_selector_all("#snsModal a.sns-modal-link")
        links[0].click()
        pg.wait_for_selector("#snsModal .sns-embed-x iframe[data-id='111'][data-dnt='true']", state="attached")
        self.assertEqual(pg.inner_text("#snsModal .sns-embed > a"), "Open in X")
        links[1].click()  # 表示できない投稿(削除・非公開など)
        pg.wait_for_function("document.querySelector('#snsModal .sns-embed-msg').textContent.includes('\\u8868\\u793a\\u3067\\u304d\\u307e\\u305b\\u3093')")
        self.assertEqual(pg.query_selector_all("#snsModal .sns-embed iframe"), [])
        self.assertEqual(pg.evaluate("window.__loads"), 1)
        with pg.context.expect_page():
            links[2].click()  # アカウントのページは別タブ


class TestSnsLongPressHelper(ViewerCase):
    """snsポップアップの番号ボタンの長押し: 隠し機能の条件がそろったときだけ、その行とリンクを指定してhelperを開く"""
    ON = {"gl_log_map_mode": "true", "gl_log_setlist_icon_mode": "true", "gl_log_link_mode": "true", "gl_alb_mode": "true",
          "gl_log_tag_mode": "true", "gl_vid_mode": "true",
          "gl_log_date_parts": json.dumps({"year": True, "month": True, "day": True, "weekday": True, "time": True})}
    SNS = [{"type": "x", "urls": [{"url": "https://x.com/a/status/1"}]}]

    def prep(self, ls):
        pg = self.open([row(2, "1700", "ETC", "withsns", sns=self.SNS)], ls=ls)
        pg.evaluate("window.__opened = []; window.open = function (u) { window.__opened.push(u); return null; }")
        pg.click("#heartToggleBtn")
        pg.click(".link-icon")
        pg.wait_for_selector("#snsModal a.sns-modal-link", state="visible")
        return pg

    def settle(self, pg):
        """番号ボタンの位置が止まるまで待つ(ポップアップの行は、開いた直後はアニメーションで動く。
        動いている間に押すと、押している指の下からボタンが外れて、長押しが途切れる)"""
        link = pg.locator("#snsModal a.sns-modal-link").first
        prev = None
        for _ in range(40):
            box = link.bounding_box()
            if box is not None and box == prev:
                return box
            prev = box
            pg.wait_for_timeout(100)
        return prev

    def press(self, pg, ms):
        box = self.settle(pg)
        pg.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        pg.mouse.down()
        pg.wait_for_timeout(ms)
        pg.mouse.up()
        return [u for u in pg.evaluate("window.__opened") if u and "piscenake52" in u]  # ほかの用途のwindow.openは数えない

    def test_long_press_opens_helper_with_row_and_link(self):
        pg = self.prep(self.ON)
        got = self.press(pg, 800)
        self.assertEqual(len(got), 1, got)
        self.assertTrue(got[0].startswith("https://piscenake52.github.io/gllogs/?id="), got)
        self.assertIn("&sns=" + "https%3A%2F%2Fx.com%2Fa%2Fstatus%2F1", got[0])
        self.assertTrue(got[0].endswith("#logs"))

    def test_short_press_and_disabled_do_nothing(self):
        pg = self.prep(self.ON)
        self.assertEqual(self.press(pg, 150), [])
        pg2 = self.prep({k: v for k, v in self.ON.items() if k != "gl_log_map_mode"})  # 条件がそろっていないときは開かない
        self.assertEqual(self.press(pg2, 800), [])


class TestTextSizeSlider(ViewerCase):
    """文字サイズのバー: ドラッグ中は「%」の表示だけ動かし、離したとき(change)に反映する(ヘッダーの拡大率が変わってバーが動くのを防ぐ)"""

    def test_applies_on_release(self):
        pg = self.open([row(2, "1700", "ETC", "a")])
        scale = lambda: pg.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--data-font-scale').trim()")
        self.assertEqual(scale(), "1")
        pg.evaluate("""() => { const s = document.getElementById('textSizeSlider'); s.value = '20'; s.dispatchEvent(new Event('input', { bubbles: true })); }""")
        self.assertEqual(scale(), "1")  # ドラッグ中は変えない
        self.assertEqual(pg.eval_on_selector("#textSizePanelPct", "e=>e.textContent"), "120%")
        pg.evaluate("document.getElementById('textSizeSlider').dispatchEvent(new Event('change', { bubbles: true }))")
        self.assertEqual(scale(), "1.2")
        self.assertEqual(pg.evaluate("localStorage.getItem('gl_log_text_size_percent')"), "20")
        pg.evaluate("document.getElementById('textSizePlusBtn').click()")  # ＋ボタンはすぐ反映
        self.assertEqual(scale(), "1.25")


class TestSingleVideoPopup(ViewerCase):
    """映像が1本だけ: データ行のポップアップはサムネイルを大きく、曲のポップアップは狭くして再生で広げる。"""

    def test_wide_for_log_and_narrow_for_song(self):
        import unittest.mock as um
        url = "https://youtu.be/abcdefghijk"
        songs = [{"artist": "Girls²", "title": "A", "videos": [{"type": "MV", "url": url}]}]
        sl = [{"setlistid": "S1", "title": "T", "artist": "Girls²", "songs": [{"order": 1, "title": "A"}]}]
        long_title = "とても長いタイトル" * 8
        width = "e => e.offsetWidth"
        with um.patch.object(sys.modules[__name__], "SETLISTS", sl):
            pg = self.open([row(1, "1800", "LIVE", "公演", setlistid="S1"),
                            row(2, "1700", "GARUGARUCH", long_title, url=url)],
                           viewport=(1280, 800), route_state={"songs": songs})
            for u in ("https://i.ytimg.com/**", "https://www.youtube-nocookie.com/**"):
                pg.route(u, lambda r: r.fulfill(status=200, content_type="text/html", body="x"))
            pg.evaluate("localStorage.setItem('vidThumbMode', '1')")
            pg.click("#vidToggleBtn")
            pg.click(".vid-icon")
            pg.wait_for_selector("#vidModalOverlay.is-open #vidModal.one-wide .vid-thumb", state="attached")
            pg.wait_for_timeout(500)
            body = pg.eval_on_selector("#vidModalBody", width)
            self.assertGreaterEqual(pg.eval_on_selector("#vidModal .sns-modal-link", width), body - 2)
            # サムネイルと再生は同じ大きさで 16:9(上下に黒い帯が出ない)
            size = "e => [e.offsetWidth, e.offsetHeight]"
            tw, th = pg.eval_on_selector("#vidModal .sns-modal-link", size)
            self.assertAlmostEqual(th, tw * 9 / 16, delta=2)
            pg.click("#vidModal .sns-modal-link")
            fw, fh = pg.eval_on_selector("#vidModal iframe", size)
            self.assertAlmostEqual(fh, fw * 9 / 16, delta=2)
            self.assertAlmostEqual(fw, tw, delta=2)
            self.assertGreaterEqual(fh, 200)
            # 広い画面では左右の余白を残す
            self.assertLessEqual(fw, pg.eval_on_selector("#vidModal", width) - 36)
            # タイトルは折り返して全部見える
            self.assertTrue(pg.eval_on_selector("#vidModal .vid-ttl", "e => e.scrollWidth <= e.clientWidth + 1"))
            pg.click("#vidModalCloseBtn")
            pg.evaluate("document.querySelector('.setlist-icon').click()")
            pg.wait_for_selector(".song-vid[data-song]", state="attached")
            pg.evaluate("document.querySelector('.setlist-song-order').parentNode.querySelector('.song-vid').click()")
            pg.wait_for_selector("#vidModalOverlay.is-open #vidModal.is-idle-one")
            pg.wait_for_timeout(500)
            narrow = pg.eval_on_selector("#vidModal", width)
            thumb = pg.eval_on_selector("#vidModal .sns-modal-link", width)
            self.assertLess(narrow, 220)
            pg.click("#vidModal .sns-modal-link")
            pg.wait_for_selector("#vidModal iframe", state="attached")
            pg.wait_for_timeout(500)
            self.assertGreater(pg.eval_on_selector("#vidModal", width), narrow + 100)
            self.assertGreater(thumb, 140)
        self.assertEqual(self.errors, [])


class TestRowVideoIcon(ViewerCase):
    """GARUGARUCH / YOUTUBE の動画URLの行に映像アイコン。ヘッダーのボタン(初期OFF)で表示し、押すと映像ポップアップ。"""

    def test_icon_toggle_and_popup(self):
        rows = [row(1, "1800", "GARUGARUCH", "ちゃんねる", url="https://youtu.be/abcdefghijk"),
                row(2, "1700", "YOUTUBE", "チャンネル", url="https://youtube.com/@girls2.official"),
                row(3, "1600", "LIVE", "公演", url="https://youtu.be/abcdefghijk"),
                row(4, "1500", "YOUTUBE", "動画", url="https://www.youtube.com/watch?v=abcdefghijk&t=30")]
        pg = self.open(rows)
        pg.wait_for_selector(".vid-icon", state="attached")
        titles = pg.evaluate("[...document.querySelectorAll('.vid-icon')].map(i => i.parentNode.querySelector('.item-title').textContent)")
        self.assertEqual(sorted(titles), sorted(["ちゃんねる", "動画"]))
        self.assertFalse(pg.is_visible(".vid-icon"))
        pg.click("#vidToggleBtn")
        pg.wait_for_selector(".vid-icon", state="visible")
        pg.click(".vid-icon >> nth=0")
        pg.wait_for_selector("#vidModalOverlay.is-open")
        self.assertEqual(pg.get_attribute("#vidModal .sns-modal-link", "data-yt"), "abcdefghijk")
        self.assertEqual(pg.get_attribute("#vidThumbSwitch", "aria-checked"), "false")
        pg.click("#vidThumbSwitch")
        pg.click("#vidModal .sns-modal-link")
        pg.wait_for_selector("#vidModal iframe", state="attached")
        self.assertEqual(self.errors, [])


class TestHeaderTooltips(ViewerCase):
    """PC(ホバーできる環境)では、ヘッダーのアイコンボタンに title のツールチップが付く。"""

    IDS = ["dpClockBtn", "mapToggleBtn", "setlistIconToggleBtn", "tagToggleBtn", "vidToggleBtn", "statToggleBtn", "linkToggleBtn",
           "songToggleBtn", "heartToggleBtn", "setlistToggleBtn", "searchClearBtn", "dateSearchBtn", "toolsMoreBtn",
           "backBtn", "shareBtn", "textSizeBtn", "wrapToggleBtn", "themeToggleBtn", "lockToggleBtn", "helpBtn",
           "settingsBtn", "toggleBtn", "filterSummaryToggleBtn", "prevDayBtn", "nextDayBtn"]

    def test_titles_on_desktop(self):
        pg = self.open([row(1, "1800", "LIVE", "公演")], viewport=(1280, 800))
        res = pg.evaluate("ids => ids.map(id => [id, (document.getElementById(id) || {}).title])", self.IDS)
        for id_, t in res:
            self.assertTrue(t, id_ + " にツールチップが無い")
        d = dict(res)
        self.assertEqual(d["tagToggleBtn"], "タグ")
        self.assertEqual(d["themeToggleBtn"], "ライト/ダーク切替")


class TestStatDaysAgo(ViewerCase):
    """披露実績の LATEST に、最終披露からの経過日数(N日前 / 本日)を出す。未来日の公演のときは出さない。"""

    def latest_sub(self, sid):
        import unittest.mock as um
        sl = [{"setlistid": sid, "title": "T", "artist": "Girls²", "songs": [{"order": 1, "title": "A", "type": "song"}]}]
        with um.patch.object(sys.modules[__name__], "SETLISTS", sl):
            pg = self.open([row(1, "1800", "LIVE", "公演", setlistid=sid)])
        pg.evaluate("document.querySelector('.setlist-icon').click()")  # 📋は既定で非表示のため、クリックを直接送る
        pg.wait_for_selector(".setlist-song-stat", state="attached")
        pg.evaluate("document.querySelector('.setlist-song-stat').click()")
        pg.wait_for_selector(".stat-tile", state="attached")
        return pg.evaluate("""[...document.querySelectorAll('.stat-tile')].map(t => [
            t.querySelector('.stat-tile-label').textContent,
            (t.querySelector('.stat-tile-sub') || {}).textContent || ''])""")

    def test_days_ago(self):
        d = dict(self.latest_sub("202611180000"))
        self.assertEqual(d["LATEST"], "2日前")
        self.assertEqual(d["FIRST"], "")

    def test_today(self):
        self.assertEqual(dict(self.latest_sub("202611201800"))["LATEST"], "本日")

    def test_future_has_no_days(self):
        self.assertEqual(dict(self.latest_sub("202611251800"))["LATEST"], "")


class TestDeadlineAlert(ViewerCase):
    """今日の締切(CLOSE)は、時刻がまだ先(時刻なしは1日中)のとき、日付・時刻を警告色(is-deadline)にする。"""

    def flags(self, logs, ls=None):
        pg = self.open(logs, ls=ls)
        return pg.evaluate("""[...document.querySelectorAll('.item')].map(w => [w.querySelector('.item-title').textContent,
            w.querySelector('.item-date').classList.contains('is-deadline'),
            w.querySelector('.item-time').classList.contains('is-deadline')])"""), pg

    def logs(self):
        return [row(1, "2359", "CLOSE", "先の締切"), row(2, "0900", "CLOSE", "過ぎた締切"),
                row(3, "", "CLOSE", "時刻なしの締切"), row(4, "2359", "CLOSE", "締切日時未定"),
                row(5, "2359", "CLOSE", "別の日の締切", date="20261121"), row(6, "2359", "GTUBE", "締切ではない行")]

    def check(self, res):
        d = {t: (a, b) for t, a, b in res}
        self.assertEqual(d["先の締切"], (True, True))
        self.assertEqual(d["時刻なしの締切"], (True, True))
        self.assertEqual(d["過ぎた締切"], (False, False))
        self.assertEqual(d["締切日時未定"], (False, False))
        self.assertEqual(d["別の日の締切"], (False, False))
        self.assertEqual(d["締切ではない行"], (False, False))

    def test_normal_mode(self):
        res, _ = self.flags(self.logs())
        self.check(res)

    def test_today_mode(self):
        res, _ = self.flags(self.logs(), ls={"gl_log_today_mode": "true"})
        d = {t: (a, b) for t, a, b in res}
        self.assertNotIn("別の日の締切", d)
        self.assertEqual(d["先の締切"], (True, True))
        self.assertEqual(d["時刻なしの締切"], (True, True))
        self.assertEqual(d["過ぎた締切"], (False, False))
        self.assertEqual(d["締切日時未定"], (False, False))

    def test_color_and_animation_defined(self):
        res, pg = self.flags([row(1, "2359", "CLOSE", "先の締切")])
        css = pg.evaluate("""(() => { const e = document.querySelector('.item-time');
            const s = getComputedStyle(e); return [s.animationName, s.color]; })()""")
        self.assertEqual(css[0], "deadlineShift")

    def test_no_animation_when_reduced_motion(self):
        res, pg = self.flags([row(1, "2359", "CLOSE", "先の締切")])
        pg.emulate_media(reduced_motion="reduce")
        name = pg.evaluate("getComputedStyle(document.querySelector('.item-time')).animationName")
        self.assertEqual(name, "none")


class TestLoadFailure(ViewerCase):
    LOGS = [row(1, "1000", "LIVE", "Girls2 Live", date="20261101")]

    def fail_msg(self, mode):
        pg = self.open(self.LOGS, mode=mode, wait=False)
        pg.wait_for_selector("#loadError", state="visible", timeout=15000)
        return pg, pg.inner_text("#loadErrorMsg").strip()

    def test_each_failure_shows_a_distinct_message(self):
        msgs = {}
        for mode in ("offline", "404", "403", "500", "badjson"):
            pg, msg = self.fail_msg(mode)
            self.assertTrue(msg, mode + " の原因表示が空")
            self.assertTrue(pg.locator("#retryBtn").is_visible(), mode)
            msgs[mode] = msg
            pg.context.close()
        self.assertEqual(len(set(msgs.values())), len(msgs), msgs)  # 原因ごとに文言が違う

    def test_no_technical_code_shown(self):
        _, msg = self.fail_msg("500")
        self.assertNotRegex(msg, r"\b(HTTP|Error|500|TypeError|SyntaxError)\b")

    def test_manual_retry_recovers(self):
        st = {}
        pg = self.open(self.LOGS, mode="offline", wait=False, route_state=st)
        pg.wait_for_selector("#loadError", state="visible", timeout=15000)
        st["mode"] = "ok"
        pg.click("#retryBtn")
        pg.wait_for_selector(".item", timeout=15000)
        self.assertFalse(pg.locator("#loadError").is_visible())

    def test_auto_retry_recovers(self):
        st = {}
        pg = self.open(self.LOGS, mode="offline", wait=False, route_state=st)
        pg.wait_for_selector("#loadError", state="visible", timeout=15000)
        st["mode"] = "ok"
        pg.wait_for_selector(".item", timeout=10000)  # 最初の自動再試行は3秒後
        self.assertFalse(pg.locator("#loadError").is_visible())

    def test_online_event_retries_after_giving_up(self):
        st = {}
        pg = self.open(self.LOGS, mode="offline", wait=False, route_state=st)
        pg.wait_for_selector("#loadError", state="visible", timeout=15000)
        pg.wait_for_timeout(33000)  # 3+8+20秒=3回の自動再試行を使い切る
        st["mode"] = "ok"
        pg.evaluate("window.dispatchEvent(new Event('online'))")
        pg.wait_for_selector(".item", timeout=10000)

    def test_stale_notice_when_cache_exists(self):
        st = {}
        pg = self.open(self.LOGS, mode="ok", route_state=st)
        self.assertFalse(pg.locator("#staleNotice").is_visible())
        st["mode"] = "offline"
        pg.evaluate("localStorage.setItem('gl_log_checked_at','0')")
        pg.reload()
        pg.wait_for_selector(".item", timeout=10000)
        pg.wait_for_selector("#staleNotice", state="visible", timeout=15000)  # 保存済みデータで表示+通知
        self.assertFalse(pg.locator("#loadError").is_visible())
        st["mode"] = "ok"
        pg.click("#staleRetryBtn")
        pg.wait_for_selector("#staleNotice", state="hidden", timeout=15000)


class TestPasteSafety(unittest.TestCase):
    """Blogger に貼るときの文字化け・構文エラー対策(静的チェック。ブラウザ不要)。"""

    @classmethod
    def setUpClass(cls):
        if not INDEX.exists():
            raise unittest.SkipTest("index.html が見つからない")
        cls.src = INDEX.read_text(encoding="utf-8")

    def test_script_syntax_via_node(self):
        import shutil
        import subprocess
        import tempfile
        node = shutil.which("node")
        if not node:
            self.skipTest("node が無い")
        scripts = re.findall(r"<script(?![^>]*\bsrc=)(?![^>]*ld\+json)[^>]*>(.*?)</script>", self.src, re.S)
        self.assertTrue(scripts)
        for i, s in enumerate(scripts):
            with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as f:
                f.write(s)
            r = subprocess.run([node, "--check", f.name], capture_output=True, text=True)
            os.unlink(f.name)
            self.assertEqual(r.returncode, 0, "script %d: %s" % (i, r.stderr[:300]))

    def test_html_body_raw_non_ascii_does_not_grow(self):
        """HTML本文(<script>/<style>/コメント以外)の生の日本語・記号は、ヘルプ欄など既存分だけ許容し、増えたことを検知する。
        新しい表示文言は &#NNN; で書く(Blogger への貼り付けで化けない)。"""
        body = re.sub(r"<script.*?</script>|<style.*?</style>|<!--.*?-->", "", self.src, flags=re.S)
        lines = {ln.strip() for ln in body.splitlines() if re.search(r"[^\x00-\x7f]", ln)}
        self.assertLessEqual(len(lines), BASELINE_RAW_NONASCII_HTML_LINES,
                             "HTML本文の生の非ASCII行が増えている: %d行 (基準 %d)" % (len(lines), BASELINE_RAW_NONASCII_HTML_LINES))

    def test_js_string_literals_have_no_raw_japanese_ui_text(self):
        """JS内のユーザー向け文字列は \\uXXXX で書く(貼り付け時の文字化け対策)。
        ここでは、ひらがな・カタカナ・漢字が JS の文字列リテラルに直書きされていないことを見る。"""
        scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", self.src, re.S)
        offenders = []
        jp = re.compile(r"[぀-ヿ一-鿿]")
        for s in scripts:
            for n, line in enumerate(s.splitlines(), 1):
                code = re.sub(r"//.*$|/\*.*?\*/", "", line)  # コメントは除く
                if jp.search(code):
                    offenders.append((n, line.strip()[:80]))
        # 既存の直書き(歴史的経緯)は許容し、増えたことだけを検知する。基準値は BASELINE_RAW_JP_LINES
        self.assertLessEqual(len(offenders), BASELINE_RAW_JP_LINES,
                             "JS内の日本語直書きが増えている: %d行 (基準 %d)\n%s"
                             % (len(offenders), BASELINE_RAW_JP_LINES, offenders[BASELINE_RAW_JP_LINES:][:5]))


BASELINE_RAW_NONASCII_HTML_LINES = 36  # 現状(ヘルプ欄など)。増えたときだけ検知する
BASELINE_RAW_JP_LINES = 23  # 現状の直書き(メンバー名の辞書など、データ)。増えたときだけ検知する


@unittest.skipIf(sync_playwright is None, "playwright が無いので skip")
@unittest.skipUnless(INDEX.exists(), "index.html が見つからない")
class TestAccessibility(ViewerCase):
    KNOWN = {"color-contrast", "scrollable-region-focusable"}  # 意図的に残している2種

    def test_axe_only_known_violations(self):
        axe = _find_axe()
        if not axe:
            self.skipTest("axe-core が無い (npm install axe-core@4)")
        pg = self.open([row(1, "1000", "LIVE", "Girls2 Live", venue="東京", date="20261101",
                            sns=[{"type": "x", "urls": [{"url": "https://x.com/a/status/1", "tags": ["挨拶"]}]}])],
                       ls={"gl_log_tag_mode": "true", "gl_log_map_mode": "true"})
        pg.evaluate(axe.read_text(encoding="utf-8"))
        ids = pg.evaluate("axe.run(document, {resultTypes: ['violations']}).then(r => r.violations.map(v => v.id))")
        self.assertEqual(set(ids) - self.KNOWN, set(), "新しいアクセシビリティ違反: %s" % ids)

    def test_landmarks_and_viewport(self):
        pg = self.open([row(1, "1000", "LIVE", "Girls2 Live", date="20261101")])
        self.assertEqual(pg.locator("[role=banner]").count(), 1)
        self.assertEqual(pg.locator("[role=main]").count(), 1)
        vp = pg.evaluate("document.querySelector('meta[name=viewport]').content")
        self.assertNotIn("user-scalable=no", vp)
        self.assertNotIn("maximum-scale", vp)

    def test_icon_buttons_have_labels(self):
        pg = self.open([row(1, "1000", "LIVE", "Girls2 Live", date="20261101")])
        for i in ("mapToggleBtn", "setlistIconToggleBtn", "linkToggleBtn", "songToggleBtn"):
            self.assertTrue(pg.get_attribute("#" + i, "aria-label"), i)


class TestWidthResizeHandles(ViewerCase):
    """画面幅を変える線(PC幅)。当たり判定はコンテナの外側だけにして、右端のアイコンなどに反応させない"""

    def setup_pc(self, vw=1400):
        pg = self.open([row(2, "1700", "SNS", "post")], viewport=(vw, 900))
        pg.wait_for_selector(".item")
        return pg

    def rects(self, pg):
        """画面上の位置(マウスや innerWidth と同じ単位)。PC幅は html の zoom で拡大されていて、getBoundingClientRect はその前の値を返すので、倍率を掛ける"""
        z = pg.evaluate("window.__zoom ? window.__zoom() : 1")
        r = lambda sel: pg.eval_on_selector(sel, "(e, z) => { const b = e.getBoundingClientRect(); return { x: b.x * z, r: b.right * z, w: b.width * z }; }", z)
        return r(".container"), r("#widthHandleLeft"), r("#widthHandleRight")

    def line_opacity(self, pg, sel):
        return pg.evaluate("sel => parseFloat(getComputedStyle(document.querySelector(sel), '::before').opacity)", sel)

    def test_handles_sit_outside_the_container(self):
        pg = self.setup_pc()
        c, hl, hr = self.rects(pg)
        self.assertGreater(hr["x"], c["r"] + 2, (c, hr))   # 右の線の当たり判定は、コンテナの右端より外
        self.assertLess(hl["r"], c["x"] - 2, (c, hl))      # 左も同じ
        self.assertEqual(self.errors, [])

    def test_hover_inside_container_edge_does_not_show_line(self):
        pg = self.setup_pc()
        c, hl, hr = self.rects(pg)
        y = 300
        pg.mouse.move(c["r"] - 6, y)   # コンテナの中(右端から少し内側)
        pg.wait_for_timeout(350)
        self.assertEqual(self.line_opacity(pg, "#widthHandleRight"), 0)
        pg.mouse.move(c["x"] + 6, y)
        pg.wait_for_timeout(350)
        self.assertEqual(self.line_opacity(pg, "#widthHandleLeft"), 0)
        pg.mouse.move(hr["x"] + hr["w"] / 2, y)   # 線の当たり判定の上では出る
        pg.wait_for_function("parseFloat(getComputedStyle(document.querySelector('#widthHandleRight'), '::before').opacity) === 1", timeout=3000)

    def test_drag_changes_width_and_handles_stay_reachable_at_full_width(self):
        pg = self.setup_pc(1400)
        c0, _, hr = self.rects(pg)
        pg.mouse.move(hr["x"] + hr["w"] / 2, 300)
        pg.mouse.down()
        pg.mouse.move(hr["x"] + hr["w"] / 2 + 40, 300, steps=4)
        pg.mouse.up()
        c1, _, _ = self.rects(pg)
        self.assertGreater(c1["w"], c0["w"] + 20, (c0, c1))
        pg.evaluate("document.documentElement.style.setProperty('--container-w', '5000px')")  # 画面幅いっぱい
        pg.wait_for_timeout(100)
        vw = pg.evaluate("window.innerWidth")
        _, hl, hr = self.rects(pg)
        self.assertGreaterEqual(hl["x"], -0.5, hl)      # 画面の外に出て、つかめなくならない
        self.assertLessEqual(hr["r"], vw + 0.5, (hr, vw))
        self.assertEqual(self.errors, [])


class TestAlbumPopupLabels(ViewerCase):
    """作品ポップアップの種別の表示。Blu-ray は、大文字ではなく正式な表記で出す"""

    def open_album(self, album_type):
        album = {"id": "aaaaaaaaaaaa", "title": "Drama Disc", "type": album_type, "artist": "Girls\u00b2", "date": "20211222",
                 "editions": [{"name": "Normal", "format": "BD", "note": "AIXW-3", "price": 13200, "tracks": [{"no": 1, "title": "page01"}]}]}
        pg = self.open([row(2, "1700", "BD", "Drama Disc", albumid="aaaaaaaaaaaa")], route_state={"albums": [album]})
        pg.wait_for_function("document.querySelector('.alb-icon')")
        pg.evaluate("document.querySelector('.alb-icon').click()")
        pg.wait_for_selector("#albumModalOverlay.is-open .alb-meta")
        return pg

    def test_blu_ray_is_spelled_with_the_official_name(self):
        pg = self.open_album("blu-ray")
        self.assertEqual(pg.inner_text("#albumModalOverlay .alb-meta"), "Blu-ray / 2021.12.22")
        self.assertIn("BD / \u00a513,200 / AIXW-3", pg.inner_text("#albumModalOverlay"))  # 盤の行(形式・価格・品番)は別の情報なので、そのまま
        self.assertEqual(self.errors, [])

    def test_other_types_stay_in_capitals(self):
        for typ, label in (("single", "SINGLE"), ("mini album", "MINI ALBUM"), ("musiccard", "MUSIC CARD")):
            with self.subTest(typ=typ):
                pg = self.open_album(typ)
                self.assertEqual(pg.inner_text("#albumModalOverlay .alb-meta"), label + " / 2021.12.22")


if __name__ == "__main__":
    unittest.main()

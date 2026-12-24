"""helper(helper.html)の自動テスト。Playwright(Chromium)で実際に開いて確認する。

準備:  pip install playwright pyyaml && playwright install chromium
実行:  python -m unittest tests.test_helper -v
helper の場所は環境変数 HELPER_HTML で指定(既定: リポジトリ直下の helper.html)。
Playwright か helper が無い環境では全体を skip する。
通信はすべてモック(GitHub には何も送らない)、日付は 2026-11-20 12:00(JST)に固定する。
send した内容は、本物の inbox_to_json.py → merge_json.py に通して、登録結果まで確認する。
"""
import base64
import json
import os
import re
import unittest
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

from tests.helpers import Repo

ROOT = Path(__file__).resolve().parent.parent
HELPER = Path(os.environ.get("HELPER_HTML") or ROOT / "helper.html")

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None

NOW = "2026-11-20T12:00:00+09:00"
ORIGIN = "https://helper.test/gllogs/"

LOG = {"logid": "abc123abc123", "date": "20261101", "time": "1800", "contents": "LIVE", "title": "既存の公演",
       "url": "https://example.com/live", "venue": "既存の会場", "groups": ["G2"], "tags": ["Umbrella"]}
SONG = {"artist": "Girls²", "title": "テスト曲",
        "videos": [{"type": "MV", "url": "https://youtu.be/aaaaaaaaaaa", "tags": ["公式"]}]}

WALLPAPER = """Girls² 11月スペシャル壁紙プレゼントキャンペーン
【ダウンロード期間】
11/25(水)20:00-11/28(土)20:00
https://girls2-fc.jp/page/wallpaper/1252202976852836352
Umbrella GL² family Exclusive Visual"""

LOTTERY = """架空のテスト公演 先行
受付期間：12/5(土) 18:00 〜 12/13(日) 23:59
当落発表：12/18(金) 15:00
入金期限：12/21(月) 23:00
公演日：2027年1月10日(日)"""

_browser = {}


def setUpModule():
    if sync_playwright is not None and HELPER.exists():
        _browser["pw"] = sync_playwright().start()
        _browser["b"] = _browser["pw"].chromium.launch()


def tearDownModule():
    if _browser:
        _browser["b"].close()
        _browser["pw"].stop()
        _browser.clear()


@unittest.skipIf(sync_playwright is None, "playwright が無いので skip")
@unittest.skipUnless(HELPER.exists(), "helper が見つからないので skip (HELPER_HTML で指定)")
class HelperCase(Repo):
    def open(self, path="#logs", token=True, logs=(LOG,), songs=(SONG,), setlists=(), result=None, put_status=201, albums=()):
        """helper を開く。self.sent に send した依頼(data/inbox/ への PUT)が入る"""
        ctx = _browser["b"].new_context(viewport={"width": 390, "height": 900},
                                        timezone_id="Asia/Tokyo", locale="ja-JP")
        self.addCleanup(ctx.close)
        if token:
            cfg = json.dumps({"repo": "test/repo", "branch": "main", "mode": "plain", "token": "dummy-token"})
            ctx.add_init_script("try{localStorage.setItem('glih_set',%s)}catch(e){}" % json.dumps(cfg))
        pg = ctx.new_page()
        pg.clock.set_fixed_time(NOW)
        self.errors, self.sent, self.outside = [], [], []
        pg.on("pageerror", lambda e: self.errors.append(str(e)))
        page = ('<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
                + HELPER.read_text(encoding="utf-8"))
        data = {"data/logs/logs.json": list(logs), "data/logs/logs_index.json": list(logs),
                "data/songs/songs.json": list(songs), "data/setlist/setlist.json": list(setlists),
                "data/setlist/setlist_index.json": list(setlists), "data/albums/albums.json": list(albums)}
        cors = {"access-control-allow-origin": "*", "access-control-allow-headers": "*",
                "access-control-allow-methods": "GET,PUT,OPTIONS"}

        def reply(r, obj, status=200):
            r.fulfill(status=status, content_type="application/json", headers=cors,
                      body=json.dumps(obj, ensure_ascii=False))

        def handle(r):
            req, u = r.request, r.request.url
            if u.startswith(ORIGIN):
                return r.fulfill(content_type="text/html", body=page)
            if req.method == "OPTIONS":
                return r.fulfill(status=204, headers=cors)
            if req.method == "PUT":
                body = json.loads(req.post_data)
                self.sent.append({"url": u, "auth": req.headers.get("authorization"), "branch": body["branch"],
                                  "request": json.loads(base64.b64decode(body["content"]).decode("utf-8"))})
                return reply(r, {}, put_status)
            if "/data/inbox/results/" in u:
                return reply(r, result or {"status": "done"})
            m = re.search(r"(data/[a-z_]+/[a-z_]+\.json)", u)
            if m and m.group(1) in data:
                return reply(r, data[m.group(1)])
            if "api.github.com" in u and "/commits" in u:
                return reply(r, [{"sha": "v1"}])
            self.outside.append(u)
            return reply(r, {}, 404)

        pg.route("**/*", handle)
        pg.goto(ORIGIN + path)
        pg.wait_for_timeout(500)
        return pg

    # --- 操作 ---
    def new_log(self, pg, date="20261201", time="1800", **fields):
        pg.fill("#glih-fdd", date)
        pg.fill("#glih-fdt", time)
        pg.wait_for_selector("#glih-f-title")
        for k, v in fields.items():
            pg.fill("#glih-f-" + k, v)

    def issue(self, pg, button="#glih-go-find"):
        """Issue ボタンのリンクから、フォームに入る値を取り出す。送れない状態なら None"""
        pg.wait_for_timeout(300)
        href = pg.get_attribute(button, "href")
        if not href or pg.get_attribute(button, "aria-disabled") == "true":
            return None
        q = {k: v[0] for k, v in parse_qs(urlsplit(href).query).items()}
        return q

    def send(self, pg, button="#glih-go-find"):
        n = len(self.sent)
        pg.locator(button + " + .sendrow button.go").click()
        pg.wait_for_function("b => /^(done|not reflected|NOT all reflected|failed|sent, but)/.test("
                             "document.querySelector(b + ' + .sendrow + .sendst').textContent)", arg=button)
        self.assertEqual(len(self.sent), n + 1)
        return self.sent[-1]

    def status(self, pg, button="#glih-go-find"):
        return pg.inner_text(button + " + .sendrow + .sendst")

    def register(self, sent):
        """send した依頼を、本物のスクリプトで登録する"""
        self.write("data/inbox/20261120120000-test.json", sent["request"])
        r = self.run_script("inbox_to_json.py")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.merge_ok()
        r = self.run_script("inbox_to_json.py", "--finish")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        res = self.read("data/inbox/results/20261120120000-test.json")
        self.assertEqual(res["status"], "done", res)
        self.assertEqual(res.get("notes") or [], [], res)  # done でも、スキップされた行があれば notes に出る
        self.assertFalse(res["skipped"], res)

    def read_notice(self, pg, text):
        pg.fill("#glih-fdd", "20261120")
        pg.check("#glih-fany", force=True)
        pg.wait_for_selector("#glih-f-title")
        pg.click("#glih-rpmd [data-m=schedule]")
        pg.fill("#glih-rpnt", text)
        pg.click("#glih-rpntb")


class TestStartup(HelperCase):
    def test_all_tabs_open_without_js_errors(self):
        pg = self.open()
        for tab in ("logs", "setlist", "albums", "songs", "bulk", "check"):
            pg.click(f"#glih [data-tab={tab}]")
            pg.wait_for_timeout(300)
        pg.click("#glih-setbtn")
        self.assertTrue(pg.locator("#glih-srepo").is_visible())
        self.assertEqual(self.errors, [])

    def test_opened_from_viewer_with_log_id(self):
        pg = self.open("?id=abc123abc123#logs")
        pg.wait_for_selector("#glih-f-title")
        self.assertEqual(pg.input_value("#glih-f-title"), "既存の公演")
        self.assertEqual(self.errors, [])

    def test_opened_from_viewer_with_song(self):
        pg = self.open("?artist=Girls%C2%B2&title=%E3%83%86%E3%82%B9%E3%83%88%E6%9B%B2#songs")
        pg.wait_for_timeout(500)
        self.assertEqual(pg.input_value("#glih-st"), "テスト曲")
        self.assertIn("(1)", pg.inner_text("#glih-svtog"))
        self.assertTrue(pg.is_visible("#glih-sl"))
        self.assertEqual(self.errors, [])


class TestGroupsLock(HelperCase):
    """groups で選んだメンバーは relations では選べない。sns の with は、その URL の member だけ選べない"""

    def test_relations_and_with_lock_group_members(self):
        pg = self.open()
        self.new_log(pg, contents="ETC", title="t")
        pg.evaluate("v => { const e = document.getElementById('glih-f-groups'); e.value = v; e.dispatchEvent(new Event('input', { bubbles: true })); }", "L2,RIN")
        rel = "#glih-f-relations"
        chip = lambda code: pg.locator(".fgcol:has(%s) .chip[data-v=%s]" % (rel, code)).first
        self.assertTrue(chip("RIN").is_disabled())
        self.assertFalse(chip("TBK").is_disabled())
        pg.evaluate("v => { const e = document.getElementById('glih-f-groups'); e.value = v; e.dispatchEvent(new Event('input', { bubbles: true })); }", "L2")
        self.assertFalse(chip("RIN").is_disabled())  # groups から外すと選べる
        pg.evaluate("v => { const e = document.getElementById('glih-f-groups'); e.value = v; e.dispatchEvent(new Event('input', { bubbles: true })); }", "L2,RIN")
        self.assertTrue(chip("RIN").is_disabled())
        # sns の with(+ を押すと出る)
        pg.locator(".snsh .chip.plus").first.click()
        wch = pg.locator(".snsh .chip[data-v=RIN]")
        self.assertEqual(wch.count(), 2)  # member と with
        self.assertFalse(wch.nth(0).is_disabled())  # member(投稿者)は対象外
        self.assertFalse(wch.nth(1).is_disabled())  # with は groups ではロックしない
        pg.locator(".snsh .chip[data-v=L2]").first.click()  # member 行は L2 で開く
        wch.nth(0).click()  # その URL の member にすると with 側はロック
        pg.wait_for_timeout(100)
        self.assertTrue(wch.nth(1).is_disabled())
        wch.nth(0).click()
        pg.wait_for_timeout(100)
        self.assertFalse(wch.nth(1).is_disabled())
        self.assertEqual(self.errors, [])


class TestOpenSnsEditor(HelperCase):
    """viewerのsnsポップアップの番号ボタンの長押しから開く: ?id=...&sns=<url>#logs で、その行を読み込み、そのリンクの編集(member / tags)を開く"""
    U1, U2 = "https://x.com/a/status/1", "https://x.com/a/status/2"

    def test_opens_editor_of_the_link(self):
        log = dict(LOG, sns=[{"type": "x", "urls": [{"url": self.U1}, {"url": self.U2, "member": ["MIO"]}]}])
        pg = self.open("?id=abc123abc123&sns=" + quote(self.U2, safe="") + "#logs", logs=(log,))
        pg.wait_for_selector("#glih .snse", state="attached")
        self.assertEqual(pg.locator("#glih .snse").count(), 1)
        self.assertEqual(pg.input_value("#glih .snse input.fin"), self.U2)  # 押したリンクだけ
        self.assertEqual(self.errors, [])

    def test_without_sns_param_nothing_opens(self):
        log = dict(LOG, sns=[{"type": "x", "urls": [{"url": self.U1}]}])
        pg = self.open("?id=abc123abc123#logs", logs=(log,))
        pg.wait_for_selector("#glih .snsl .chipw", state="attached")
        self.assertEqual(pg.locator("#glih .snse").count(), 0)


class TestBulkUrlTitle(HelperCase):
    def test_url_op_and_title_fields(self):
        log = dict(LOG, display_pc="既存の公演 pc")
        pg = self.open("#bulk", logs=(log,))
        pg.fill("#glih-bktitle", "既存")
        pg.click("#glih-bkgo")
        pg.wait_for_function("/1/.test(document.getElementById('glih-bkinfo').textContent)")
        # url: 部分置換
        pg.click("#glih-bkops [data-op=url]")
        pg.fill("#glih-bkfrom", "example.com")
        pg.fill("#glih-bkto", "example.org")
        pg.click("#glih-bkpv")
        self.assertIn("url: example.com > example.org", pg.inner_text("#glih-bklist"))
        href = pg.get_attribute("#glih-go-bulk", "href")
        q = parse_qs(urlsplit(href).query)
        self.assertEqual((q["bulk_op"], q["bulk_from"], q["bulk_to"]), (["url"], ["example.com"], ["example.org"]))
        self.assertNotIn("bulk_target", q)
        # title: titleを外して display_pc だけ
        pg.click("#glih-bkops [data-op=title]")
        pg.fill("#glih-bkfrom", "既存")
        pg.fill("#glih-bkto", "新規")
        self.assertEqual(pg.get_attribute("#glih-bkti [data-ti=title]", "aria-pressed"), "true")
        pg.click("#glih-bkti [data-ti=title]")
        pg.click("#glih-bkti [data-ti=pc]")
        pg.click("#glih-bkpv")
        txt = pg.inner_text("#glih-bklist")
        self.assertIn("display_pc: 既存", txt)
        self.assertNotIn("title: 既存", txt)
        q = parse_qs(urlsplit(pg.get_attribute("#glih-go-bulk", "href")).query)
        self.assertEqual(q["bulk_target"], ["pc"])
        pg.click("#glih-bkti [data-ti=pc]")  # 全部外すと送れない
        self.assertIn(pg.get_attribute("#glih-go-bulk", "aria-disabled"), ("true", None))
        self.assertFalse(pg.get_attribute("#glih-go-bulk", "href"))
        self.assertEqual(self.errors, [])


class TestLogs(HelperCase):
    def test_sns_title_by_groups(self):
        for groups, name in (("G2", "Girls²"), ("L2", "Laki"), ("G2,L2", "Girls² / Laki")):
            with self.subTest(groups=groups):
                pg = self.open()
                self.new_log(pg)
                # groups 欄は非表示(チップで選ぶ)なので、値を直接入れる
                pg.evaluate("v => { const e = document.getElementById('glih-f-groups'); e.value = v; "
                            "e.dispatchEvent(new Event('input', { bubbles: true })); }", groups)
                pg.fill("#glih-f-contents", "SNS")
                self.assertEqual(pg.input_value("#glih-f-title"), "SNS\u3000" + name)
    def test_live_title_with_one_member_fills_account_url(self):
        """新規 logs: Instagram Live / CLキャス の title + メンバー1人 -> url にアカウントURL。複数人・手入力・登録なしは入れない"""
        def setup(groups, contents, title):
            pg = self.open()
            self.new_log(pg)
            pg.evaluate("v => { const e = document.getElementById('glih-f-groups'); e.value = v; "
                        "e.dispatchEvent(new Event('input', { bubbles: true })); }", groups)
            pg.fill("#glih-f-contents", contents)
            pg.fill("#glih-f-title", title)
            return pg
        pg = setup("G2,YZH", "SNS", "Instagram Live\u3000小田柚葉")
        self.assertEqual(pg.input_value("#glih-f-url"), "https://www.instagram.com/girls2_yuzu_official")
        pg = setup("L2,KIK", "CL", "CLキャス\u3000佐藤妃希")
        self.assertEqual(pg.input_value("#glih-f-url"), "https://www.cl-live.com/artists/sato_kiki")
        for groups, contents, title in (("G2,L2", "SNS", "Instagram Live"), ("L2,KIK", "SNS", "Instagram Live"), ("G2,L2", "SNS", "TikTok Live"), ("G2,YZH,RIN", "SNS", "TikTok Live")):
            with self.subTest(groups=groups, title=title):
                self.assertEqual(setup(groups, contents, title).input_value("#glih-f-url"), "")
        for groups, url in (("G2", "@girls20190625"), ("G2,YZH,MMK", "@girls20190625"), ("L2,RIN", "@laki20210922")):
            with self.subTest(tiktok=groups):
                self.assertEqual(setup(groups, "SNS", "TikTok Live").input_value("#glih-f-url"), "https://www.tiktok.com/" + url)
        for groups, contents, title, url in (("G2", "SNS", "Instagram Live", "https://www.instagram.com/girls2_official"),
                                             ("G2,YZH,MMK", "SNS", "Instagram Live", "https://www.instagram.com/girls2_official"),
                                             ("L2", "CL", "CLキャス", "https://www.cl-live.com/artists/Laki"),
                                             ("L2,RIN,TBK", "CL", "CLキャス", "https://www.cl-live.com/artists/Laki")):
            with self.subTest(group=groups, title=title):
                self.assertEqual(setup(groups, contents, title).input_value("#glih-f-url"), url)
        pg = setup("G2,YZH", "SNS", "Instagram Live")
        pg.fill("#glih-f-url", "https://www.instagram.com/reel/XXXX/")
        pg.fill("#glih-f-title", "Instagram Live\u3000小田柚葉")
        self.assertEqual(pg.input_value("#glih-f-url"), "https://www.instagram.com/reel/XXXX/")

    def test_sns_rows_checkbox_under_url_sends_sns_text(self):
        """url の下の「SNS rows」チェック: ON のときだけ Issue に sns_text=sns を付ける(新規 logs)"""
        pg = self.open()
        self.new_log(pg)
        pg.fill("#glih-f-title", "テスト")
        pg.fill("#glih-f-contents", "LIVE")
        order = pg.evaluate("() => { const u = document.getElementById('glih-f-url').closest('.field'); "
                            "return u.nextElementSibling && u.nextElementSibling.id; }")
        self.assertEqual(order, "glih-fsnrow")
        self.assertNotIn("sns_text", self.issue(pg) or {})
        pg.press("#glih-f-contents", "Tab")  # 入力欄を離れて候補欄が閉じ、位置が落ち着いてから押す
        pg.wait_for_timeout(400)
        pg.click("#glih-fsnrow label")  # 実際の操作(ラベルを押す)
        self.assertEqual(self.issue(pg).get("sns_text"), "sns")
        pg.click("#glih-fsnrow label")
        self.assertNotIn("sns_text", self.issue(pg) or {})

    def test_member_name_in_title_fills_empty_groups_only(self):
        """新規 logs: groups が空のとき、title にメンバーの氏名があれば groups を入れる(空でなければ触らない)"""
        pg = self.open()
        self.new_log(pg)
        pg.fill("#glih-f-title", "CLキャス\u3000山口綺羅")
        self.assertEqual(pg.input_value("#glih-f-groups"), "G2, KIR")
        pg.fill("#glih-f-title", "CLキャス\u3000小田柚葉")  # すでに groups があるので、そのまま
        self.assertEqual(pg.input_value("#glih-f-groups"), "G2, KIR")
        pg = self.open()
        self.new_log(pg)
        pg.fill("#glih-f-title", "CLキャス\u3000小田柚葉・佐藤妃希")
        self.assertEqual(pg.input_value("#glih-f-groups"), "G2, L2, YZH, KIK")

    def test_usual_time_of_the_same_title_is_offered_when_time_is_empty(self):
        rows = tuple(dict(LOG, logid="%012d" % i, title="定例の番組", time="2000") for i in range(1, 4)) + (dict(LOG, logid="9" * 12, title="定例の番組", time="1900"),)
        pg = self.open(logs=rows)
        pg.fill("#glih-fdd", "20261201")
        pg.check("#glih-fany", force=True)
        pg.wait_for_selector("#glih-f-title", state="attached")
        pg.fill("#glih-f-title", "定例の番組")
        pg.wait_for_selector("#glih-fthb")
        self.assertEqual(pg.inner_text("#glih-fthb"), "time 20:00 (3)")
        pg.click("#glih-fthb")
        pg.wait_for_timeout(300)
        self.assertEqual(pg.input_value("#glih-fdt"), "20:00")
        self.assertTrue(pg.is_hidden("#glih-fthb"))
        pg = self.open(logs=rows)
        pg.fill("#glih-fdd", "20261201")
        pg.check("#glih-fany", force=True)
        pg.wait_for_selector("#glih-f-title", state="attached")
        pg.fill("#glih-f-title", "別の番組")
        self.assertEqual(pg.locator("#glih-fthb").count(), 0)

    def test_hiragana_query_hits_katakana_candidates(self):
        """ひらがなで入力しても、カタカナの既存タグが候補に出る(逆も同じ)"""
        for typed in ("\u3089\u3044", "\u30e9\u30a4"):
            with self.subTest(typed=typed):
                pg = self.open(logs=(dict(LOG, tags=["\u30e9\u30a4\u30d6\u6620\u50cf"]),))
                self.new_log(pg)
                pg.click("#glih-f-tags")
                pg.fill("#glih-f-tags", typed)
                pg.wait_for_selector("#glih-f-tags ~ .fsug button, .fsug:not([hidden]) button")
                texts = pg.locator(".fsug:not([hidden]) button").all_inner_texts()
                self.assertTrue(any(t.startswith("\u30e9\u30a4\u30d6\u6620\u50cf") for t in texts), texts)

    def test_diary_sns_add_gets_tag_and_member(self):
        pg = self.open()
        self.new_log(pg, contents="DIARY", title="テスト日記")
        pg.evaluate("v => { const e = document.getElementById('glih-f-groups'); e.value = v; "
                    "e.dispatchEvent(new Event('input', { bubbles: true })); }", "L2,RIN")
        pg.fill(".snsh textarea", "https://x.com/Laki922official/status/1")
        pg.locator(".snsh button.small", has_text=re.compile("^add$")).click()
        self.assertEqual(pg.input_value("#glih-f-sns"), "https://x.com/Laki922official/status/1 | RIN | \u65e5\u8a18\u66f4\u65b0")
        pg.evaluate("v => { const e = document.getElementById('glih-f-contents'); e.value = v; e.dispatchEvent(new Event('input', { bubbles: true })); }", "ETC")
        pg.fill(".snsh textarea", "https://x.com/Laki922official/status/2")
        pg.locator(".snsh button.small", has_text=re.compile("^add$")).click()
        self.assertEqual(pg.input_value("#glih-f-sns").split("\n")[1], "https://x.com/Laki922official/status/2")  # DIARY以外は付けない

    def test_schedule_row_can_be_added_and_removed(self):
        pg = self.open()
        self.new_log(pg, contents="LIVE", title="テスト公演")
        pg.click("#glih-rpmd [data-m=schedule]")
        add = pg.locator("#glih-rpsc button", has_text="+ schedule")
        add.click()
        add.click()
        rows = pg.locator("#glih-rpsc .rpsrow")
        self.assertEqual(rows.count(), 6)
        rows.nth(4).locator(".rpd").fill("20261210")
        rows.nth(4).locator(".rpf").fill("追加日程")
        self.assertIn("20261210 - | テスト公演 追加日程 | LIVE", self.issue(pg)["repeat"])
        rows.nth(4).locator(".rpxb").click()
        self.assertEqual(rows.count(), 5)
        self.assertNotIn("20261210", self.issue(pg)["repeat"])
        self.assertEqual(self.errors, [])

    def test_new_log_is_sent_and_registered(self):
        pg = self.open()
        self.new_log(pg, contents="LIVE", title="テスト公演", venue="テスト会場", groups="G2")
        q = self.issue(pg)
        self.assertEqual(q["template"], "add_logs.yml")
        sent = self.send(pg)
        self.assertEqual(sent["auth"], "Bearer dummy-token")
        self.assertEqual(sent["branch"], "main")
        self.assertRegex(sent["url"], r"/repos/test/repo/contents/data/inbox/\d{14}-[a-z0-9]+\.json$")
        self.assertEqual(sent["request"]["template"], "add_logs.yml")
        self.assertIn("done", self.status(pg))
        self.register(sent)
        row = self.read("data/logs/logs.json")[0]
        self.assertEqual((row["date"], row["time"], row["contents"], row["title"], row["venue"]),
                         ("20261201", "1800", "LIVE", "テスト公演", "テスト会場"))
        self.assertEqual(self.errors, [])

    def test_update_sends_only_changed_fields(self):
        pg = self.open("?id=abc123abc123#logs")
        pg.wait_for_selector("#glih-f-title")
        pg.fill("#glih-f-title", "直した公演")
        pg.fill("#glih-f-venue", "")
        q = self.issue(pg)
        self.assertEqual(q["logid"], "abc123abc123")
        self.assertEqual(q["item_title"], "直した公演")
        self.assertEqual(q["venue"], "!clear")
        self.assertNotIn("url", q)
        self.assertNotIn("tags", q)
        sent = self.send(pg)
        self.write("data/logs/logs.json", [LOG])
        self.register(sent)
        row = self.read("data/logs/logs.json")[0]
        self.assertEqual(row["title"], "直した公演")
        self.assertNotIn("venue", {k: v for k, v in row.items() if v})
        self.assertEqual(row["url"], LOG["url"])

    def test_invalid_date_cannot_be_sent(self):
        pg = self.open()
        self.new_log(pg, title="x")
        self.assertIsNotNone(self.issue(pg))
        pg.fill("#glih-fdd", "20261341")
        self.assertIsNone(self.issue(pg))

    def test_send_without_token(self):
        pg = self.open(token=False)
        self.new_log(pg, title="x")
        pg.locator("#glih-go-find + .sendrow button.go").click()
        pg.wait_for_timeout(300)
        self.assertIn("no token", self.status(pg))
        self.assertEqual(self.sent, [])

    def test_server_error_is_shown(self):
        pg = self.open(result={"status": "error", "errors": ["テストのエラー"]})
        self.new_log(pg, title="x")
        self.send(pg)
        self.assertIn("テストのエラー", self.status(pg))

    def test_skipped_record_is_not_shown_as_reflected(self):
        pg = self.open(result={"status": "done", "skipped": True, "notes": ["1件目: テストの理由"]})
        self.new_log(pg, title="x")
        self.send(pg)
        self.assertTrue(self.status(pg).startswith("NOT all reflected"), self.status(pg))
        self.assertIn("テストの理由", self.status(pg))
        self.assertNotIn("done: reflected", self.status(pg))

    def test_note_without_skip_stays_done(self):
        pg = self.open(result={"status": "done", "skipped": False, "notes": ["無視した項目: x"]})
        self.new_log(pg, title="x")
        self.send(pg)
        self.assertTrue(self.status(pg).startswith("done: reflected"), self.status(pg))

    def test_rejected_token_is_shown(self):
        pg = self.open(put_status=401)
        self.new_log(pg, title="x")
        self.send(pg)
        self.assertIn("401", self.status(pg))


class TestPasteJson(HelperCase):
    """logs タブの paste json"""

    ITEMS = [{"date": "20261128", "time": "1200", "contents": "DIARY", "title": "It's my birthday🎂 } [",
              "display_pc": "架空　It's my birthday🎂", "url": "https://example.com/a", "groups": ["G2", "MMK"]},
             {"date": "20261128", "time": "1200", "contents": "DIARY", "title": "2件目",
              "url": "https://example.com/b", "groups": ["L2", "RRK"]}]

    def paste(self, pg, text):
        if not pg.is_visible("#glih-pjson"):
            pg.click("#glih-pjtog")
        pg.fill("#glih-pjson", text)
        pg.wait_for_timeout(600)

    def pj_send(self, pg):
        pg.click("#glih-pjsend")
        pg.wait_for_function("() => /^(done|not reflected|NOT all reflected|failed|sent, but)/.test("
                             "document.getElementById('glih-pjst').textContent)")
        return self.sent[-1]

    def test_array_is_sent_and_registered(self):
        pg = self.open()
        self.paste(pg, json.dumps(self.ITEMS, ensure_ascii=False, indent=2))
        self.assertIn("2 records: new 2", pg.inner_text("#glih-pjinfo"))
        sent = self.pj_send(pg)
        self.assertEqual(sent["request"]["template"], "queue_logs")
        self.assertEqual(sent["request"]["items"], self.ITEMS)
        self.assertTrue(pg.is_disabled("#glih-pjsend"))  # 同じ内容は続けて送れない
        self.register(sent)
        self.assertEqual(sorted(r["title"] for r in self.read("data/logs/logs.json")),
                         sorted(r["title"] for r in self.ITEMS))
        self.assertEqual(self.errors, [])

    def test_tracking_parameters_are_removed(self):
        """追跡・表示用のパラメータは外す(YouTube の再生開始 t は残す)。X は /photo /video を外し x.com にそろえる"""
        cases = {
            "https://x.com/a/status/1?a=zz&s=19": "https://x.com/a/status/1",
            "https://twitter.com/a/status/1?t=zz&s=19": "https://x.com/a/status/1",
            "https://www.instagram.com/p/AbC/?img_index=3&rpxt=zz": "https://www.instagram.com/p/AbC/",
            "https://www.instagram.com/reel/AbC/?igsh=zz==": "https://www.instagram.com/reel/AbC/",
            "https://youtu.be/abc?si=zz&t=151": "https://youtu.be/abc?t=151",
            "https://music.youtube.com/watch?v=abc&si=zz": "https://music.youtube.com/watch?v=abc",
            "https://www.youtube.com/watch?v=abc&t=114s": "https://www.youtube.com/watch?v=abc&t=114s",
            # 入力した youtu.be(動画ID11文字)は watch?v= の形にそろえる。si / feature は外す。shorts / live / 他の形は変えない
            "https://youtu.be/evNu6YIFV0o?si=qVnnNKSF1cfxcOrQ": "https://www.youtube.com/watch?v=evNu6YIFV0o",
            "https://youtu.be/evNu6YIFV0o?t=151&si=zz": "https://www.youtube.com/watch?v=evNu6YIFV0o&t=151",
            "https://youtu.be/evNu6YIFV0o/": "https://www.youtube.com/watch?v=evNu6YIFV0o",
            "https://www.youtube.com/watch?v=evNu6YIFV0o&feature=youtu.be": "https://www.youtube.com/watch?v=evNu6YIFV0o",
            "https://www.youtube.com/watch?feature=share&v=evNu6YIFV0o&t=5": "https://www.youtube.com/watch?v=evNu6YIFV0o&t=5",
            "https://youtube.com/shorts/2E293v2qYpw?si=zz": "https://youtube.com/shorts/2E293v2qYpw",
            "https://www.youtube.com/live/NnWm1f4bKGM?feature=share": "https://www.youtube.com/live/NnWm1f4bKGM",
            "https://music.youtube.com/watch?v=abc&feature=share": "https://music.youtube.com/watch?v=abc",
            "https://www.tiktok.com/@a/video/1?_r=1&_t=zz": "https://www.tiktok.com/@a/video/1",
            "https://example.com/?s=1&si=2": "https://example.com/?s=1&si=2",
            "https://example.com/a?utm_source=x&page=2&utm_medium=y#h": "https://example.com/a?page=2#h",
            "https://maps.app.goo.gl/AbC?g_st=ac": "https://maps.app.goo.gl/AbC",
            "https://example.com/?lang=ja": "https://example.com/",
            "https://example.com/d.php?lang=jpn&id=1": "https://example.com/d.php?lang=jpn&id=1",
            "https://www.ldh.co.jp/news/detail.php?lang=jpn&site=Egirls&newsid=1": "https://www.ldh.co.jp/news/detail.php?site=Egirls&newsid=1",
            "https://www.cl-live.com/p/AbC?lang=ja&app=1&theme=0&utm_campaign=z": "https://www.cl-live.com/p/AbC",
            "https://mobile.twitter.com/a/status/1/photo/13?s=20": "https://x.com/a/status/1",
            "https://x.com/a/status/1/video/1": "https://x.com/a/status/1",
            "https://x.com/a/status/1?s=20|YZH": "https://x.com/a/status/1|YZH",
        }
        pg = self.open()
        for url, want in cases.items():
            got = pg.evaluate("""u => { const e = document.querySelector('#glih-pjson'); e.value = u;
                e.dispatchEvent(new Event('change', {bubbles: true})); return e.value; }""", url)
            self.assertEqual(got, want, url)
        # 送る内容からも外れる
        item = dict(self.ITEMS[0], url="https://x.com/a/status/1?a=zz&s=19")
        self.paste(pg, json.dumps([item], ensure_ascii=False))
        sent = self.pj_send(pg)
        self.assertEqual(sent["request"]["items"][0]["url"], "https://x.com/a/status/1")
        self.assertEqual(self.errors, [])

    def test_accepted_shapes(self):
        pg = self.open()
        a, b = (json.dumps(x, ensure_ascii=False) for x in self.ITEMS)
        for text in (a, a + "\n" + b, a + ",\n" + b + ",\n", "[" + a + ",\n" + b + ",]"):
            self.paste(pg, text)
            self.assertTrue(pg.is_visible("#glih-pjsend"), text)
            self.assertNotIn("error", pg.inner_text("#glih-pjinfo"), text)

    def test_errors_cannot_be_sent(self):
        pg = self.open()
        a = json.dumps(self.ITEMS[0], ensure_ascii=False)
        for text, msg in (("[" + a, "] is missing"), (a + "\n{", "item 2, line 2"), ("abc", "{ is expected"),
                          ('{"date": "20261128" "time": "1200"}', "item 1, line 1"),
                          ('{"title": "x"}', "new entry needs date"),
                          ('{"date": 20261128, "title": "x"}', "date: 8 digits"),
                          ('{"date": "20261128", "time": "9:00"}', "time: 4 digits"),
                          ('{"_delete": true}', "delete needs logid")):
            self.paste(pg, text)
            self.assertIn(msg, pg.inner_text("#glih-p-find"), text)
            self.assertFalse(pg.is_visible("#glih-pjsend"), text)
        self.assertEqual(self.sent, [])
        self.assertEqual(self.errors, [])

    def test_update_and_delete_are_confirmed(self):
        pg = self.open()
        self.paste(pg, json.dumps({"logid": LOG["logid"], "title": "直した"}, ensure_ascii=False))
        self.assertIn("[update] 20261101 1800 LIVE 直した", pg.inner_text("#glih-pjlist"))
        self.paste(pg, json.dumps({"logid": LOG["logid"], "_delete": True}))
        self.assertIn("[delete]", pg.inner_text("#glih-pjlist"))
        asked = []
        pg.once("dialog", lambda d: (asked.append(d.message), d.dismiss()))
        pg.click("#glih-pjsend")
        pg.wait_for_timeout(300)
        self.assertIn("[delete]", asked[0])
        self.assertEqual(self.sent, [])
        pg.once("dialog", lambda d: d.accept())
        sent = self.pj_send(pg)
        self.write("data/logs/logs.json", [LOG])
        self.register(sent)
        self.assertEqual(self.read("data/logs/logs.json"), [])

    def test_hidden_on_setlist(self):
        pg = self.open()
        self.paste(pg, "{")
        pg.click("#glih [data-tab=setlist]")
        self.assertFalse(pg.is_visible("#glih-pjtog"))
        self.assertFalse(pg.is_visible("#glih-pjson"))
        pg.click("#glih [data-tab=logs]")
        self.assertTrue(pg.is_visible("#glih-pjson"))

    def test_hidden_while_a_record_is_decided(self):
        pg = self.open()
        self.paste(pg, "{")
        self.new_log(pg, title="x")
        self.assertFalse(pg.is_visible("#glih-pjtog"))
        self.assertFalse(pg.is_visible("#glih-pjson"))
        pg.click("#glih-topnew")
        pg.wait_for_selector("#glih-pjtog")
        pg.fill("#glih-fid", LOG["logid"])
        pg.press("#glih-fid", "Enter")
        pg.wait_for_selector("#glih-f-title")
        self.assertFalse(pg.is_visible("#glih-pjtog"))
        pg.fill("#glih-fid", "")
        pg.wait_for_selector("#glih-pjtog")
        self.assertEqual(pg.input_value("#glih-pjson"), "{")

    def test_hidden_when_opened_with_log_id(self):
        pg = self.open("?id=abc123abc123#logs")
        pg.wait_for_selector("#glih-f-title")
        self.assertFalse(pg.is_visible("#glih-pjtog"))

    def test_skipped_item_is_reported(self):
        self.write("data/inbox/20261120120000-test.json",
                   {"template": "queue_logs", "items": [self.ITEMS[0], {"title": "日付なし"}]})
        self.run_script("inbox_to_json.py")
        self.merge_ok()
        self.run_script("inbox_to_json.py", "--finish")
        res = self.read("data/inbox/results/20261120120000-test.json")
        self.assertEqual((res["status"], res["skipped"]), ("done", True), res)
        self.assertIn("2件目", " ".join(res["notes"]))


class TestPasteLog(HelperCase):
    """logs タブの paste text(日付 / 時刻 / contents / メンバー名 / title / URL を行ごとに読み取る)"""

    URL = "https://girls2-fc.jp/page/minamiBlog/1"
    TEXT = "2026/11/30\n1200\nDIARY\n菱田未渚美\n架空の日記\n" + URL + "\n"
    ROW = {"logid": "bbb222bbb222", "date": "20261129", "time": "1200", "contents": "DIARY", "title": "前の題",
           "display_pc": "菱田未渚美\u3000前の題", "url": URL, "groups": ["G2", "MNM"], "tags": ["残る"]}

    def paste(self, pg, text):
        pg.click("#glih-lptog")
        pg.fill("#glih-lpsrc", text)
        pg.wait_for_timeout(700)

    def apply(self, pg):
        pg.click("#glih-lpgo")
        pg.wait_for_timeout(700)

    def query(self, pg):
        return parse_qs(urlsplit(pg.get_attribute("#glih-go-find", "href")).query)

    def values(self, pg):
        return [pg.input_value("#glih-f-" + k) for k in ("date", "time", "contents", "groups", "title",
                                                         "display_pc", "url")]

    def test_new_entry(self):
        pg = self.open("#logs", logs=())
        self.paste(pg, self.TEXT)
        self.apply(pg)
        self.assertEqual(self.values(pg), ["20261130", "1200", "DIARY", "G2,MNM", "架空の日記",
                                           "菱田未渚美\u3000架空の日記", self.URL])
        q = self.query(pg)
        self.assertNotIn("logid", q)
        self.assertEqual((q["item_title"], q["display_pc"]), (["架空の日記"], ["菱田未渚美\u3000架空の日記"]))
        self.assertFalse(pg.is_visible("#glih-lptog"))  # 入力中は隠れる
        pg.click("#glih-topnew")
        self.assertTrue(pg.is_visible("#glih-lptog"))
        self.assertEqual(self.errors, [])

    def test_registered_url_updates_that_row(self):
        pg = self.open("#logs", logs=(self.ROW,))
        self.paste(pg, self.TEXT)
        self.assertIn("registered: apply updates", pg.inner_text("#glih-lpinfo"))
        self.apply(pg)
        self.assertEqual(self.values(pg)[:2], ["20261130", "1200"])
        self.assertEqual(pg.input_value("#glih-f-tags"), "残る")
        q = self.query(pg)
        self.assertEqual((q["logid"], q["item_title"]), (["bbb222bbb222"], ["架空の日記"]))
        self.assertNotIn("groups_free", q)  # 変わらない項目は送らない
        self.assertEqual(self.errors, [])

    def test_shared_url_is_picked_by_hand(self):
        url = "https://example.test/radio"
        rows = tuple({"logid": i * 12, "date": d, "time": "2000", "contents": "RADIO", "title": "架空ラジオ", "url": url,
                      "groups": ["G2"]} for i, d in (("c", "20261116"), ("d", "20261123")))
        pg = self.open("#logs", logs=rows)
        self.paste(pg, "2026/11/30\n20:00\nradio\n架空ラジオ\n" + url)
        self.assertFalse(pg.is_visible("#glih-lpgo"))
        self.assertEqual(pg.locator("#glih-lprows button").count(), 3)
        pg.click("#glih-lprows button[data-id=new]")
        pg.wait_for_timeout(400)
        self.apply(pg)
        self.assertNotIn("logid", self.query(pg))
        self.assertEqual(self.errors, [])

    def test_same_url_other_contents_is_new_and_needs_date_and_time(self):
        pg = self.open("#logs", logs=(self.ROW,))
        self.paste(pg, "TICKET\n架空の受付\n" + self.URL)
        info = pg.inner_text("#glih-lpinfo")
        self.assertIn("another contents", info)
        self.assertIn("needs the date and time", info)
        self.assertFalse(pg.is_visible("#glih-lpgo"))
        self.assertEqual(self.errors, [])

    def test_frame_under_the_time_only_on_logs(self):
        pg = self.open("#logs")
        self.assertTrue(pg.evaluate("""() => document.getElementById('glih-lpwrap').getBoundingClientRect().top
            >= document.getElementById('glih-fdt').getBoundingClientRect().bottom"""))
        pg.click("#glih [data-tab=setlist]")
        self.assertFalse(pg.is_visible("#glih-lptog"))
        pg.click("#glih [data-tab=logs]")
        self.assertTrue(pg.is_visible("#glih-lptog"))
        self.paste(pg, self.TEXT)
        pg.click("#glih-lpclr")
        self.assertEqual(pg.inner_text("#glih-lpinfo").strip(), "")
        self.assertEqual(self.errors, [])


class TestPasteSetlist(HelperCase):
    """setlist タブの paste text(貼ったセットリストを読み取ってフォームに反映する)"""

    SONGS = [{"artist": "Girls²", "title": x} for x in
             ["架空の曲A", "チュワ!", "架空の曲B", "架空の曲C（Live）", "LET ME GO"]]
    ROW = {"logid": "aaa111aaa111", "date": "20260626", "time": "1800", "contents": "LIVE",
           "title": "Girls² 架空の公演", "venue": "logsの会場", "groups": ["G2"], "setlistid": "202606261800"}
    TEXT = ("架空の公演\n2026年6月26日架空ホール\n\n1. 架空の曲A\n2. チュワ！\n3. 架空の曲B（架空の人が参加）\n"
            "4. 架空の曲C（Live）\n5. 知らない曲（Dreamカバー）\n6. 架空の曲A（柚葉・來亜）\n"
            "7. 架空の曲B（桜花エレキギター、百花DJ）\n8. （EN）LET ME GO\n")
    LINES = ["1: 架空の曲A", "2: チュワ!", "3: 架空の曲B |  |  | 架空の人が参加", "4: 架空の曲C（Live）",
             "5: 知らない曲 | cover | Dream", "6: 架空の曲A {YZH,KUR}",
             "7: 架空の曲B |  |  | 桜花エレキギター、百花DJ", "8: LET ME GO | encore"]

    def open_setlist(self, **kw):
        kw.setdefault("songs", self.SONGS)
        kw.setdefault("logs", (self.ROW,))
        return self.open("#setlist", **kw)

    def paste(self, pg, text):
        if not pg.is_visible("#glih-spsrc"):
            pg.click("#glih-sptog")
        pg.fill("#glih-spsrc", text)
        pg.wait_for_timeout(700)

    def value(self, pg, key):
        return pg.input_value("#glih-f-" + key)

    def test_pick_a_logs_row_apply_and_send(self):
        pg = self.open_setlist()
        self.paste(pg, self.TEXT)
        self.assertFalse(pg.is_visible("#glih-spgo"))  # 時刻が決まるまで反映できない
        info = pg.inner_text("#glih-spinfo")
        self.assertIn("adjusted to songs.json (1): チュワ！ → チュワ!", info)
        self.assertIn("not in songs.json (1): 知らない曲", info)
        pg.click("#glih-sptimes button")
        pg.wait_for_timeout(500)
        pg.click("#glih-spgo")
        pg.wait_for_timeout(600)
        self.assertEqual((pg.input_value("#glih-fdd"), pg.input_value("#glih-fdt")), ("2026/06/26", "18:00"))
        self.assertEqual(self.value(pg, "title"), "Girls² 架空の公演")  # logs の title
        self.assertEqual(self.value(pg, "venue"), "架空ホール")
        self.assertEqual(self.value(pg, "artist"), "")  # artist は手動
        self.assertEqual(self.value(pg, "songs").split("\n"), self.LINES)
        self.assertIsNone(pg.get_attribute("#glih-go-find", "href"))
        for v in ("G2", "YZH"):  # G2 でメンバーの行を開き、メンバーを選ぶと artist が入る
            pg.click("#glih .field:has(#glih-f-artist) .chip[data-v=%s]" % v)
        pg.wait_for_timeout(300)
        self.assertEqual(self.value(pg, "artist"), "Girls²")
        q = parse_qs(urlsplit(pg.get_attribute("#glih-go-find", "href")).query)
        self.assertEqual(q["setlistid"], ["202606261800"])
        self.assertEqual(q["songs"][0].split("\n"), self.LINES)
        self.assertEqual(self.errors, [])

    def test_time_box_when_there_is_no_logs_row(self):
        pg = self.open_setlist(logs=())
        self.paste(pg, self.TEXT)
        self.assertIn("type it in the time box", pg.inner_text("#glih-spinfo"))
        pg.fill("#glih-fdd", "20260626")
        pg.fill("#glih-fdt", "1700")
        pg.locator("#glih-fdt").dispatch_event("change")
        pg.wait_for_timeout(600)
        pg.click("#glih-spgo")
        pg.wait_for_timeout(600)
        self.assertEqual(self.value(pg, "title"), "架空の公演")
        self.assertEqual(self.value(pg, "songs").split("\n"), self.LINES)
        self.assertEqual(self.errors, [])

    def test_registered_setlist_asks_before_overwriting(self):
        old = {"setlistid": "202606261800", "artist": "Girls²", "title": "登録済み", "venue": "前の会場",
               "songs": [{"order": 1, "title": "架空の曲A", "type": "song", "original": "", "notes": ""}]}
        pg = self.open_setlist(setlists=(old,))
        self.paste(pg, "2026/6/26\n1. 架空の曲B\n")
        pg.click("#glih-sptimes button")
        pg.wait_for_timeout(500)
        asked = []
        pg.once("dialog", lambda d: (asked.append(d.message), d.dismiss()))
        pg.click("#glih-spgo")
        pg.wait_for_timeout(600)
        self.assertEqual(len(asked), 1)
        self.assertEqual(pg.locator("#glih-f-songs").count(), 0)  # やめたら何も開かない
        pg.once("dialog", lambda d: d.accept())
        pg.click("#glih-spgo")
        pg.wait_for_timeout(600)
        self.assertEqual(self.value(pg, "songs"), "1: 架空の曲B")
        self.assertEqual(self.value(pg, "artist"), "Girls²")
        self.assertEqual(self.value(pg, "venue"), "logsの会場")
        self.assertEqual(self.errors, [])

    def test_frame_only_on_the_setlist_tab_under_the_time(self):
        pg = self.open_setlist()
        self.assertTrue(pg.evaluate("""() => document.getElementById('glih-spwrap').getBoundingClientRect().top
            >= document.getElementById('glih-fdt').getBoundingClientRect().bottom"""))
        pg.click("#glih [data-tab=logs]")
        self.assertFalse(pg.is_visible("#glih-sptog"))
        self.assertTrue(pg.is_visible("#glih-pjtog"))
        pg.click("#glih [data-tab=setlist]")
        self.assertTrue(pg.is_visible("#glih-sptog"))
        self.assertFalse(pg.is_visible("#glih-pjtog"))
        self.paste(pg, self.TEXT)
        pg.click("#glih-spclr")
        self.assertEqual(pg.input_value("#glih-spsrc"), "")
        self.assertEqual(pg.inner_text("#glih-spinfo").strip(), "")
        self.assertEqual(self.errors, [])


class TestPasteSong(HelperCase):
    """songs タブの paste text"""

    TEXT = ("Laki\n架空の新曲\nhttps://music.youtube.com/watch?v=aaaaaaaaaaa&si=x\n"
            "https://www.uta-net.com/song/1/\n")

    def open_songs(self, text):
        pg = self.open("#songs")
        pg.click("#glih-sgtog")
        pg.fill("#glih-sgsrc", text)
        pg.wait_for_timeout(600)
        return pg

    def values(self, pg):
        return [pg.input_value("#glih-" + k) for k in ("sa", "st", "sl", "sy")]

    def test_apply_and_send_button(self):
        pg = self.open_songs(self.TEXT)
        pg.click("#glih-sggo")
        pg.wait_for_timeout(500)
        # 追跡用の si は外れて入る
        self.assertEqual(self.values(pg), self.TEXT.replace("&si=x", "").strip().split("\n"))
        q = parse_qs(urlsplit(pg.get_attribute("#glih-go-songs", "href")).query)
        self.assertEqual((q["artist_free"], q["item_title"]), (["Laki"], ["架空の新曲"]))
        self.assertIn("lyrics", q)
        self.assertEqual(self.errors, [])

    def test_frame_under_the_title(self):
        pg = self.open("#songs")
        pg.fill("#glih-sa", "Girls²")
        pg.fill("#glih-st", "架空の新曲")
        pg.locator("#glih-st").blur()
        pg.wait_for_timeout(600)
        title, frame, link = pg.evaluate("""() => ['glih-st', 'glih-sgwrap', 'glih-sl'].map(
            i => document.getElementById(i).getBoundingClientRect()).map(r => [r.top, r.bottom])""")
        self.assertGreaterEqual(frame[0], title[1])
        self.assertLessEqual(frame[1], link[0])
        self.assertEqual(self.errors, [])

    def test_title_only_keeps_the_artist_and_asks_for_another_song(self):
        pg = self.open_songs("別の曲\n")
        pg.fill("#glih-sa", "Girls²")
        pg.fill("#glih-st", "テスト曲")
        pg.once("dialog", lambda d: d.dismiss())
        pg.click("#glih-sggo")
        self.assertEqual(self.values(pg)[:2], ["Girls²", "テスト曲"])
        pg.once("dialog", lambda d: d.accept())
        pg.click("#glih-sggo")
        pg.wait_for_timeout(500)
        self.assertEqual(self.values(pg)[:2], ["Girls²", "別の曲"])
        self.assertEqual(self.errors, [])


class TestPasteAlbum(HelperCase):
    """albums タブの paste text(貼った文章を読み取ってフォームに反映する)"""

    TITLES = ["架空の曲A", "80's Lover", "＃キズナ", "テスト曲", "チュワ!"]
    TEXT = ("2022.01.12\nアルバム\nWe are Girls²\n¥3,300税込\nAICL-4177\n\n"
            + "".join(f"{i}. {i}\n{t}\n" for i, t in enumerate(TITLES, 1)))
    GO = "#glih-go-albums"

    def open_albums(self, **kw):
        pg = self.open(**kw)
        pg.click("#glih [data-tab=albums]")
        pg.wait_for_timeout(500)
        return pg

    def paste(self, pg, text):
        if not pg.is_visible("#glih-apsrc"):
            pg.click("#glih-aptog")
        pg.fill("#glih-apsrc", text)
        pg.wait_for_timeout(600)

    def apply(self, pg, text):
        self.paste(pg, text)
        pg.click("#glih-apgo")
        pg.wait_for_timeout(300)

    def editions(self, pg):
        """[edition, format, price, note] の一覧"""
        return pg.eval_on_selector_all("#glih-aled > .plbox", """els => els.map(e =>
            [...e.querySelectorAll(':scope > .field input')].slice(0, 4).map(i => i.value))""")

    def tracks(self, pg):
        return pg.input_value("#glih-altk textarea")

    def test_frame_is_under_the_title_and_opens_and_closes(self):
        pg = self.open_albums()
        self.assertTrue(pg.is_visible("#glih-aptog"))  # 日付が未入力でも使える
        below = pg.evaluate("""() => document.getElementById('glih-apwrap').getBoundingClientRect().top
            >= document.getElementById('glih-alt').getBoundingClientRect().bottom""")
        self.assertTrue(below)
        closed = pg.locator("#glih-apwrap").bounding_box()["height"]
        pg.click("#glih-aptog")
        pg.wait_for_timeout(400)
        self.assertGreater(pg.locator("#glih-apwrap").bounding_box()["height"], closed + 100)
        self.assertEqual(pg.get_attribute("#glih-apbox", "style") or "", "")  # 開いた後は中身に合わせて伸びる
        pg.click("#glih-aptog")
        pg.click("#glih-aptog")  # 閉じる途中で押し直しても開く
        pg.wait_for_timeout(400)
        self.assertTrue(pg.is_visible("#glih-apsrc"))
        pg.click("#glih-aptog")
        pg.wait_for_timeout(400)
        self.assertFalse(pg.is_visible("#glih-apsrc"))
        pg.emulate_media(reduced_motion="reduce")
        pg.click("#glih-aptog")
        self.assertTrue(pg.is_visible("#glih-apsrc"))
        self.assertEqual(pg.get_attribute("#glih-apbox", "style") or "", "")
        self.assertEqual(self.errors, [])

    def test_clear_mark_inside_the_box(self):
        pg = self.open_albums()
        pg.click("#glih-aptog")
        pg.wait_for_timeout(400)
        self.assertFalse(pg.is_visible("#glih-apclr"))  # 空のときは出ない
        self.paste(pg, self.TEXT)
        box, x = pg.locator("#glih-apsrc").bounding_box(), pg.locator("#glih-apclr").bounding_box()
        self.assertTrue(box["x"] < x["x"] and x["x"] + x["width"] <= box["x"] + box["width"]
                        and box["y"] <= x["y"] and x["y"] + x["height"] <= box["y"] + box["height"])
        pg.click("#glih-apclr")
        self.assertEqual(pg.input_value("#glih-apsrc"), "")
        self.assertEqual(pg.inner_text("#glih-apinfo").strip(), "")
        self.assertFalse(pg.is_visible("#glih-apclr"))
        self.assertFalse(pg.is_visible("#glih-apgo"))
        pg.click("#glih [data-tab=logs]")
        pg.fill("#glih-fdd", "20261201")
        pg.click("#glih-pjtog")
        pg.fill("#glih-pjson", "{")
        pg.wait_for_timeout(600)
        pg.click("#glih-pjclr")
        self.assertEqual(pg.input_value("#glih-pjson"), "")
        self.assertFalse(pg.is_visible("#glih-pjclr"))
        self.assertEqual(self.errors, [])

    def test_preview_shows_what_was_read(self):
        pg = self.open_albums()
        self.paste(pg, self.TEXT + "ここは読まない行\n")
        info = pg.inner_text("#glih-apinfo")
        for part in ("date: 2022-01-12", "type: album", "title: We are Girls²", "price: 3300", "note: AICL-4177",
                     "tracks: 5", "not in songs.json (4)", "ignored lines (1): ここは読まない行"):
            self.assertIn(part, info)
        self.assertEqual(pg.input_value("#glih-alt"), "")  # 反映するまでフォームは変えない
        self.assertEqual(self.errors, [])

    def test_apply_needs_edition_name_then_registers(self):
        pg = self.open_albums()
        self.apply(pg, self.TEXT)
        self.assertEqual(pg.input_value("#glih-alt"), "We are Girls²")
        self.assertEqual(pg.input_value("#glih-alty"), "album")
        self.assertEqual(self.tracks(pg).split("\n"), [f"{i}. {t}" for i, t in enumerate(self.TITLES, 1)])
        self.assertEqual(self.editions(pg), [["", "", "3300", "AICL-4177"]])
        self.assertIn("not in songs.json (4)", pg.inner_text("#glih-almiss"))
        self.assertIsNone(self.issue(pg, self.GO))
        self.assertEqual(pg.inner_text("#glih-alst"), "enter the edition name")
        self.assertFalse(pg.locator(self.GO + " + .sendrow").is_visible())
        self.assertEqual(self.sent, [])
        pg.fill("#glih-aled input", "通常盤")
        pg.click("#glih-p-albums .artgrid [data-v='Girls²']")
        self.assertIsNotNone(self.issue(pg, self.GO))
        self.register(self.send(pg, self.GO))
        row = self.read("data/albums/albums.json")[0]
        self.assertEqual((row["title"], row["type"], row["date"], row["artist"]),
                         ("We are Girls²", "album", "20220112", "Girls²"))
        self.assertEqual([t["title"] for t in row["tracks"]], self.TITLES)
        self.assertEqual(row["editions"], [{"name": "通常盤", "price": 3300, "note": "AICL-4177"}])
        self.assertEqual(self.errors, [])

    def test_only_read_parts_are_overwritten_and_no_duplicate_edition(self):
        pg = self.open_albums()
        self.apply(pg, self.TEXT)
        pg.fill("#glih-aled input", "通常盤")
        self.apply(pg, "¥3,500税込\nAICL-4177")
        self.assertEqual(pg.input_value("#glih-alt"), "We are Girls²")
        self.assertEqual(len(self.tracks(pg).split("\n")), 5)
        self.assertEqual(self.editions(pg), [["通常盤", "", "3500", "AICL-4177"]])
        self.apply(pg, "¥4,400税込\nAICL-4175~6")
        self.assertEqual(self.editions(pg), [["通常盤", "", "3500", "AICL-4177"], ["", "", "4400", "AICL-4175~6"]])

    def test_other_line_formats(self):
        pg = self.open_albums()
        self.apply(pg, "発売日：2026年3月4日\nシングル\n1 Day\n定価 1,200円\n1. 曲あ\n2. 曲い\n")
        self.assertEqual(pg.input_value("#glih-ald").replace("/", "").replace("-", ""), "20260304")
        self.assertEqual(pg.input_value("#glih-alt"), "1 Day")
        self.assertEqual(self.tracks(pg), "1. 曲あ\n2. 曲い")
        self.assertEqual(self.editions(pg)[0][2], "1200")

    def test_loaded_release_is_not_overwritten_without_confirm(self):
        old = {"id": "def456def456", "title": "別の作品", "type": "single", "date": "20250101"}
        pg = self.open_albums(albums=(old,))
        pg.fill("#glih-alid", old["id"])
        pg.wait_for_timeout(500)
        self.assertEqual(pg.input_value("#glih-alt"), "別の作品")
        asked = []
        pg.once("dialog", lambda d: (asked.append(d.message), d.dismiss()))
        self.apply(pg, self.TEXT)
        self.assertEqual(len(asked), 1)
        self.assertEqual(pg.input_value("#glih-alt"), "別の作品")


class TestRepeat(HelperCase):
    def test_interval(self):
        pg = self.open()
        self.new_log(pg, contents="RADIO", title="番組 #1")
        pg.click("#glih-rpmd [data-m=interval]")
        pg.fill("#glih-rpc", "3")
        q = self.issue(pg)
        self.assertEqual([x.split()[0] for x in q["repeat"].split("\n")], ["20261201", "20261208", "20261215"])
        self.register(self.send(pg))
        self.assertEqual(sorted(r["title"] for r in self.read("data/logs/logs.json")),
                         ["番組 #1", "番組 #2", "番組 #3"])

    def test_tour(self):
        pg = self.open()
        self.new_log(pg, contents="LIVE", title="架空ツアー")
        pg.click("#glih-rpmd [data-m=tour]")
        pg.locator("#glih-rptr .rpa").first.fill("東京")
        q = self.issue(pg)
        self.assertEqual(q["repeat"], "20261201 1800 | 架空ツアー 東京 | LIVE")
        self.register(self.send(pg))
        self.assertEqual(self.read("data/logs/logs.json")[0]["title"], "架空ツアー 東京")


class TestNotice(HelperCase):
    """schedule の notice 欄: 貼った告知文から日程を読み取る"""

    def test_download_period(self):
        pg = self.open()
        self.read_notice(pg, WALLPAPER)
        url = "https://girls2-fc.jp/page/wallpaper/1252202976852836352"
        q = self.issue(pg)
        self.assertEqual(q["item_title"], "Girls² 11月スペシャル壁紙プレゼントキャンペーン")
        self.assertEqual(q["url"], url)
        self.assertEqual(q["groups_free"], "G2")
        head = "Girls² 11月スペシャル壁紙プレゼントキャンペーン"
        sp = "11月スペシャル壁紙プレゼントCP"
        self.assertEqual(q["repeat"].split("\n"), [
            f"20261125 2000 | {head} 開始 | FANCLUB | {url} | {sp} 開始",
            f"20261128 2000 | {head} 終了 | CLOSE | {url} | {sp} 終了"])
        pg.locator("#glih-rpntt .chip", has_text="Umbrella").click()
        self.assertIn("Umbrella", self.issue(pg)["tags"])
        self.register(self.send(pg))
        self.assertEqual(sorted((r["date"], r["contents"]) for r in self.read("data/logs/logs.json")),
                         [("20261125", "FANCLUB"), ("20261128", "CLOSE")])
        self.assertEqual(self.errors, [])

    def test_lottery_four_rows(self):
        pg = self.open()
        self.read_notice(pg, LOTTERY)
        rows = [x.split(" | ")[:3] for x in self.issue(pg)["repeat"].split("\n")]
        self.assertEqual([(r[0], r[1].split()[-1]) for r in rows], [
            ("20261205 1800", "受付開始"), ("20261213 2359", "受付締切"),
            ("20261218 1500", "当選発表"), ("20261221 2300", "入金期限")])
        self.assertIn("公演日", pg.inner_text("#glih-rpntm"))  # 入れていない日時として表示

    def test_year_goes_over_new_year(self):
        pg = self.open()
        self.read_notice(pg, "架空キャンペーン\n応募期間\n12/28(月)10:00～\n1/5(火)午後8時まで")
        self.assertEqual([x.split(" | ")[0] for x in self.issue(pg)["repeat"].split("\n")],
                         ["20261228 1000", "20270105 2000"])

    def test_close_only_leaves_start_empty(self):
        pg = self.open()
        self.read_notice(pg, "架空の受付\n締切 12/1(火) 24:00まで")
        self.assertEqual(len(self.issue(pg)["repeat"].split("\n")), 1)
        self.assertTrue(self.issue(pg)["repeat"].startswith("20261201 2359"))
        self.assertIn("24:00", pg.inner_text("#glih-rpntm"))

    def test_wrong_weekday_is_warned(self):
        pg = self.open()
        self.read_notice(pg, "架空の受付\n締切 12/1(月) 18:00")
        self.assertIn("曜日が合いません", pg.inner_text("#glih-rpntm"))

    def test_no_date_changes_nothing(self):
        pg = self.open()
        self.read_notice(pg, "こんにちは\n詳細は後日")
        self.assertIn("読み取れませんでした", pg.inner_text("#glih-rpntm"))
        self.assertEqual(pg.input_value("#glih-f-title"), "")


class TestSongs(HelperCase):
    def open_song(self):
        pg = self.open("#songs")
        pg.fill("#glih-sa", "Girls²")
        pg.fill("#glih-st", "テスト曲")
        pg.wait_for_selector("#glih-svtog button:has-text('(1)')")
        return pg

    DETAIL = ("#glih-sl", "#glih-sy", "#glih-svid")

    def assert_detail(self, pg, shown):
        pg.wait_for_timeout(300)
        self.assertEqual([pg.is_visible(s) for s in self.DETAIL], [shown] * 3)
        if not shown:
            self.assertIsNone(self.issue(pg, "#glih-go-songs"))

    def test_detail_hidden_until_new_song_is_decided(self):
        pg = self.open("#songs")
        self.assert_detail(pg, False)
        pg.fill("#glih-sa", "Girls²")
        pg.fill("#glih-st", "新しい曲")
        self.assert_detail(pg, False)
        pg.press("#glih-st", "Tab")
        self.assert_detail(pg, True)
        pg.fill("#glih-sl", "https://youtu.be/ccccccccccc")
        pg.fill("#glih-st", "")
        self.assert_detail(pg, False)
        pg.fill("#glih-st", "別の新しい曲")
        pg.press("#glih-st", "Enter")
        self.assert_detail(pg, True)
        self.assertEqual(pg.input_value("#glih-sl"), "https://www.youtube.com/watch?v=ccccccccccc")  # 入力した youtu.be は watch?v= の形になる
        self.assertIsNotNone(self.issue(pg, "#glih-go-songs"))
        pg.fill("#glih-sa", "")
        self.assert_detail(pg, False)
        pg.click("#glih-songnew")
        self.assert_detail(pg, False)
        self.assertEqual(self.errors, [])

    def test_detail_title_first_then_artist(self):
        pg = self.open("#songs")
        pg.fill("#glih-st", "新しい曲")
        pg.press("#glih-st", "Tab")
        self.assert_detail(pg, False)
        pg.locator("button.chip[data-v='Laki']:visible").click()
        self.assert_detail(pg, True)
        self.assertEqual(self.errors, [])

    def test_detail_registered_song_ignores_vocal(self):
        pg = self.open_song()
        self.assert_detail(pg, True)
        pg.fill("#glih-svo", "別の歌唱")
        self.assert_detail(pg, True)
        self.assertEqual(self.issue(pg, "#glih-go-songs")["vocal"], "別の歌唱")
        self.assertEqual(self.errors, [])

    def test_added_video_keeps_registered_ones(self):
        pg = self.open_song()
        pg.locator("#glih-svch .chip", has_text="Live").first.click()
        row = pg.locator("#glih-svrows input[placeholder^=https]")
        row.fill("https://youtu.be/bbbbbbbbbbb")
        row.press("Tab")  # 入力を確定する(欄を出る)
        q = self.issue(pg, "#glih-go-songs")
        # 登録済みの MV はそのまま(youtu.be のまま)。新しく入力した Live だけが watch?v= の形になる
        self.assertEqual(q["videos"], "MV | https://youtu.be/aaaaaaaaaaa | 公式\nLive | https://www.youtube.com/watch?v=bbbbbbbbbbb")
        sent = self.send(pg, "#glih-go-songs")
        self.write("data/songs/songs.json", [SONG])
        self.register(sent)
        self.assertEqual([v["url"][-11:] for v in self.read("data/songs/songs.json")[0]["videos"]],
                         ["aaaaaaaaaaa", "bbbbbbbbbbb"])
        self.assertEqual(self.errors, [])

    def test_removing_last_video_sends_clear(self):
        pg = self.open_song()
        pg.click("#glih-svtog button")
        pg.click("#glih-svreg button[aria-label='remove video']")
        self.assertEqual(self.issue(pg, "#glih-go-songs")["videos"], "!clear")

    def test_empty_registered_url_cannot_be_sent(self):
        pg = self.open_song()
        pg.click("#glih-svtog button")
        pg.click("#glih-svreg button[aria-label='edit video']")
        pg.locator("#glih-svreg input[placeholder^=https]").fill("")
        self.assertIsNone(self.issue(pg, "#glih-go-songs"))

    def test_non_youtube_url_cannot_be_sent(self):
        pg = self.open_song()
        pg.locator("#glih-svch .chip", has_text="MV").first.click()
        pg.locator("#glih-svrows input[placeholder^=https]").fill("https://example.com/v")
        self.assertIsNone(self.issue(pg, "#glih-go-songs"))


class TestSetlist(HelperCase):
    OLD = {"setlistid": "202611011800", "title": "既存の公演", "artist": "Girls²",
           "songs": [{"order": 1, "title": "一曲目", "type": "song"}]}

    def test_new_setlist_needs_artist_and_title(self):
        pg = self.open("#setlist")
        pg.fill("#glih-fdd", "20261201")
        pg.fill("#glih-fdt", "1800")
        pg.wait_for_selector("#glih-f-songs", state="attached")
        values = {"artist": "Girls²", "title": "架空公演"}
        for key in values:
            for k, v in values.items():
                pg.fill("#glih-f-" + k, v)
            for blank in ("", "   "):
                pg.fill("#glih-f-" + key, blank)
                self.assertIsNone(self.issue(pg), key)
                self.assertFalse(pg.locator("#glih-go-find + .sendrow").is_visible())
                self.assertIn("bad", pg.get_attribute("#glih-f-" + key, "class"))
        pg.fill("#glih-f-title", values["title"])
        q = self.issue(pg)
        self.assertEqual((q["artist_free"], q["item_title"]), ("Girls²", "架空公演"))
        for key in values:
            self.assertNotIn("bad", pg.get_attribute("#glih-f-" + key, "class"))

    def test_repeat_buttons_use_the_edited_form_values(self):
        """COPY で直した date / time / title / contents / url は、repeat ボタンで新しい入力にしても残る"""
        pg = self.open("?id=abc123abc123#logs")
        pg.wait_for_selector("#glih-f-date", state="attached")
        pg.check("#glih-fcp", force=True)
        for sel, v in (("#glih-n-date", "20301231"), ("#glih-n-time", "2359")):
            pg.click(sel)
            pg.keyboard.press("Control+A")
            pg.keyboard.type(v)
        pg.fill("#glih-f-title", "直した公演")
        pg.fill("#glih-f-contents", "CLOSE")
        pg.fill("#glih-f-url", "https://example.com/edited")
        pg.click("#glih-fcc [data-m=interval]")
        pg.wait_for_timeout(300)
        self.assertEqual((pg.input_value("#glih-fdd"), pg.input_value("#glih-fdt")), ("2030/12/31", "23:59"))
        self.assertEqual(pg.input_value("#glih-f-title"), "直した公演")
        self.assertEqual(pg.input_value("#glih-f-contents"), "CLOSE")
        self.assertEqual(pg.input_value("#glih-f-url"), "https://example.com/edited")

    def test_copied_setlist_needs_artist_and_title(self):
        pg = self.open("?id=202611011800#setlist", setlists=(self.OLD,))
        pg.wait_for_selector("#glih-f-songs", state="attached")
        pg.check("#glih-fcp", force=True)
        pg.fill("#glih-fdd", "20261201")
        pg.fill("#glih-fdt", "1800")
        self.assertIsNotNone(self.issue(pg))
        for key in ("artist", "title"):
            old = pg.input_value("#glih-f-" + key)
            pg.fill("#glih-f-" + key, "")
            self.assertIsNone(self.issue(pg), key)
            pg.fill("#glih-f-" + key, old)
        self.assertEqual(self.issue(pg)["copy_from"], "202611011800")

    def test_existing_setlist_can_be_updated_without_resending_artist(self):
        pg = self.open("?id=202611011800#setlist", setlists=(self.OLD,))
        pg.wait_for_selector("#glih-f-songs", state="attached")
        pg.fill("#glih-f-title", "直した公演")
        q = self.issue(pg)
        self.assertEqual(q["item_title"], "直した公演")
        self.assertNotIn("artist_free", q)

    def test_new_setlist_is_registered(self):
        pg = self.open("#setlist")
        pg.fill("#glih-fdd", "20261201")
        pg.fill("#glih-fdt", "1800")
        pg.wait_for_selector("#glih-f-songs", state="attached")
        pg.fill("#glih-f-title", "架空公演")
        pg.fill("#glih-f-artist", "Girls²")
        pg.evaluate("""() => { const e = document.querySelector('#glih-f-songs'); e.value = '1: 一曲目\\n2: 二曲目';
            e.dispatchEvent(new Event('input', {bubbles: true})); }""")
        self.assertEqual(self.issue(pg)["template"], "add_setlist.yml")
        self.register(self.send(pg))
        row = self.read("data/setlist/setlist.json")[0]
        self.assertEqual(row["setlistid"], "202612011800")
        self.assertEqual([s["title"] for s in row["songs"]], ["一曲目", "二曲目"])
        self.assertEqual(self.errors, [])


if __name__ == "__main__":
    unittest.main()

"""変換(issue_to_json.py)とマージ(merge_json.py)、helper直送(inbox_to_json.py)の動作テスト。
実行: python -m unittest discover -s tests -v   (リポジトリの直下で)"""
import json
import unittest

from helpers import Repo, body


def logs_body(**over):
    f = {"date": "20261101", "time": "1800", "contents": "LIVE", "title": "テストライブ"}
    f.update(over)
    return body(**f)


class LogsBasics(Repo):
    def test_new_log_with_venue(self):
        self.submit(logs_body(venue="テスト会場", tags="a, b"))
        rows = self.read("data/logs/logs.json")
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual((r["date"], r["time"], r["venue"]), ("20261101", "1800", "テスト会場"))
        self.assertEqual(r["tags"], ["a", "b"])  # venue はタグに入れない
        self.assertEqual(list(r).index("venue") < list(r).index("setlistid") if "setlistid" in r else True, True)

    def test_index_contains_venue(self):
        self.submit(logs_body(venue="会場A"))
        idx = self.read("data/logs/logs_index.json")
        self.assertEqual(idx[0].get("venue"), "会場A")

    def test_bad_time_is_reported_and_not_added(self):
        r = self.issue(logs_body(time="18:00"))
        self.assertTrue(self.exists("issue_error.md"))
        self.assertEqual(self.queue_files("logs"), [])

    def test_update_and_clear_venue(self):
        self.submit(logs_body(venue="会場A"))
        logid = self.read("data/logs/logs.json")[0]["logid"]
        self.submit(body(logid=logid, venue="会場B"), 2)
        self.assertEqual(self.read("data/logs/logs.json")[0]["venue"], "会場B")
        self.submit(body(logid=logid, venue="!clear"), 3)
        self.assertNotIn("venue", self.read("data/logs/logs.json")[0])

    def test_delete(self):
        self.submit(logs_body())
        logid = self.read("data/logs/logs.json")[0]["logid"]
        self.submit(body(logid=logid, DELETE="- [X] 削除する"), 2)
        self.assertEqual(self.read("data/logs/logs.json"), [])

    def test_repeat_lines_with_venue_column(self):
        rep = "20261101 1800 | 第1回 | LIVE | | | | | x | 会場A\n20261102 | 第2回"
        self.submit(logs_body(title="ツアー", **{"繰り返し登録 (1行1回)": rep}))
        rows = {r["date"]: r for r in self.read("data/logs/logs.json")}
        self.assertEqual(rows["20261101"].get("venue"), "会場A")
        self.assertIn("x", rows["20261101"].get("tags", []))
        self.assertNotIn("venue", rows["20261102"])

    def test_repeat_display_pc_follows_title(self):
        """繰り返し登録: フォームのdisplay_pcは、行のtitleがフォームのtitleに足した部分を同じように足す(締切・地域名など)。
        行にtitleがなければ #数字 を回ごとに+1。display_spは行の指定を使う。"""
        rep = "20261101 1800 | ツアー #1 | LIVE\n20261102 1800 | ツアー #1 東京 | LIVE | | PC専用なし\n20261103 | | LIVE"
        self.submit(logs_body(title="ツアー #1", display_pc="ツアー PC #1", **{"繰り返し登録 (1行1回)": rep}))
        rows = {r["date"]: r for r in self.read("data/logs/logs.json")}
        self.assertEqual(rows["20261101"]["display_pc"], "ツアー PC #1")
        self.assertEqual(rows["20261102"]["display_pc"], "ツアー PC #1 東京")
        self.assertEqual(rows["20261102"]["display_sp"], "PC専用なし")
        self.assertEqual(rows["20261103"]["display_pc"], "ツアー PC #3")  # 3回目 = #1 + 2

    def test_merge_is_idempotent(self):
        self.submit(logs_body())
        a = self.read("data/manifest.json")
        self.merge_ok()
        self.assertEqual(a, self.read("data/manifest.json"))  # 変化がなければマニフェストも変わらない


class SnsToGroupRows(Repo):
    G2T, L2T, BOTH = "SNS\u3000Girls²", "SNS\u3000Laki", "SNS\u3000Girls² / Laki"

    def sns_rows(self):
        return {r["title"]: r for r in self.read("data/logs/logs.json") if r["contents"] == "SNS"}

    def urls(self, row):
        return [u["url"] for e in row["sns"] for u in e["urls"]]

    def test_sns_links_go_to_the_group_sns_row_of_the_same_day(self):
        X, I = "https://x.com/a/status/1", "https://www.instagram.com/p/BBBB/"
        self.submit(logs_body(sns="\n".join([X, I]), **{"groups / Girls²": "G2"}))
        rows = self.sns_rows()
        self.assertEqual(list(rows), [self.G2T])
        r = rows[self.G2T]
        self.assertEqual((r["date"], r["groups"], sorted(self.urls(r))), ("20261101", ["G2"], sorted([X, I])))
        # 同じ日の別の行のリンクは、同じSNS行に足され、すでにあるURLは重ならない
        self.submit(logs_body(title="別の公演", sns="\n".join([X, "https://www.tiktok.com/@a/video/9"]), **{"groups / Girls²": "G2"}), 2)
        r = self.sns_rows()[self.G2T]
        self.assertEqual(len(self.urls(r)), 3)
        self.assertEqual(len(self.urls(r)), len(set(self.urls(r))))

    def test_both_groups_use_the_combined_row_and_laki_uses_its_own(self):
        self.submit(logs_body(sns="https://x.com/a/status/1"))  # groups 未指定は G2, L2
        self.assertEqual(list(self.sns_rows()), [self.BOTH])
        self.assertEqual(self.sns_rows()[self.BOTH]["groups"], ["G2", "L2"])
        self.submit(logs_body(title="Lakiだけ", sns="https://x.com/b/status/2", **{"groups / Laki": "L2"}), 2)
        self.assertEqual(sorted(self.sns_rows()), sorted([self.BOTH, self.L2T]))

    def test_not_propagated_when_excluded(self):
        # 映像アイコンが出るURL、SNSの種類でないURL、SNS行自身
        self.submit(logs_body(contents="GARUGARUCH", url="https://www.youtube.com/watch?v=abcdefghijk"))
        self.submit(logs_body(title="FC", sns="https://girls2-fc.jp/diary/1"), 2)
        self.submit(logs_body(title="SNS\u3000Girls²", contents="SNS", sns="https://x.com/z/status/3", **{"groups / Girls²": "G2"}), 3)
        self.submit(logs_body(title="他の行", contents="RADIO", sns="https://www.youtube.com/watch?v=abcdefghijk", **{"groups / Girls²": "G2"}), 5)  # 映像アイコンの行と同じ url
        self.submit(logs_body(title="日記", contents="DIARY", sns="https://x.com/d/status/4", **{"groups / Girls²": "G2"}), 4)  # DIARY(日記の更新通知)
        rows = self.sns_rows()
        self.assertEqual(list(rows), [self.G2T])
        self.assertEqual(self.urls(rows[self.G2T]), ["https://x.com/z/status/3"])  # 自分のリンクだけ(複製されない)


class DiaryUrlOnce(Repo):
    def test_same_diary_url_is_added_once(self):
        d = {"date": "20270101", "time": "1200", "contents": "DIARY", "title": "a", "url": "https://girls2-fc.jp/page/kiraBlog/1", "groups": ["G2", "KIR"]}
        self.write("data/logs/queue/a.json", [d, dict(d, title="b")])
        self.merge_ok()
        rows = [r for r in self.read("data/logs/logs.json") if r.get("url") == d["url"]]
        self.assertEqual([r["title"] for r in rows], ["a"])


class SnsOfficialAccounts(Repo):
    T = "SNS\u3000Girls²"
    OFF, OTH = "https://x.com/Girls2_official/status/1", "https://x.com/someone_else/status/2"

    def urls(self):
        rows = [r for r in self.read("data/logs/logs.json") if r["contents"] == "SNS"]
        return sorted(u["url"] for r in rows for e in r["sns"] for u in e["urls"])

    def setUp(self):
        super().setUp()
        self.write("data/sns_accounts.json", {"x": ["Girls2_official"], "instagram": ["girls2_official"]})

    def test_only_listed_accounts_go_to_the_sns_row(self):
        IG = "https://www.instagram.com/reel/AAAA/"  # アカウント名が URL に無いものは判定できないので入れる
        self.submit(logs_body(sns="\n".join([self.OFF, self.OTH, IG, "https://www.instagram.com/other_acc/"]), **{"groups / Girls²": "G2"}))
        self.assertEqual(self.urls(), sorted([self.OFF, IG]))

    def test_include_option_adds_other_accounts_for_that_registration_only(self):
        self.submit(logs_body(sns=self.OTH, **{"groups / Girls²": "G2", "SNS行 / 文字入力": "sns"}))
        self.assertEqual(self.urls(), [self.OTH])
        self.assertNotIn("_sns_include", self.read("data/logs/logs.json")[0])  # 保存しない
        self.submit(logs_body(title="別", sns="https://x.com/other2/status/3", **{"groups / Girls²": "G2"}), 2)  # OFF のとき
        self.assertEqual(self.urls(), [self.OTH])


class UrlToSns(Repo):
    def row(self):
        return self.read("data/logs/logs.json")[0]

    def test_url_is_also_registered_in_sns_without_duplicates(self):
        U = "https://www.instagram.com/p/AAAA/"
        self.submit(logs_body(url=U, **{"groups / Girls²": "G2, YZH"}))
        sns = self.row()["sns"]
        self.assertEqual(sns, [{"type": "instagram", "urls": [{"url": U, "member": ["YZH"]}]}])  # memberはgroupsの個人(G2/L2は除く)
        logid = self.row()["logid"]
        self.submit(body(logid=logid, title="変更"), 2)  # 更新しても重ねない
        self.assertEqual(self.row()["sns"], sns)

    def test_existing_sns_url_is_not_added_again(self):
        U = "https://x.com/a/status/1"
        self.submit(logs_body(url=U, sns="https://x.com/a/status/1"))
        urls = [u["url"] for e in self.row()["sns"] for u in e["urls"]]
        self.assertEqual(urls, [U])

    def test_video_icon_url_is_not_added_but_other_contents_are(self):
        Y = "https://www.youtube.com/watch?v=abcdefghijk"
        self.submit(logs_body(contents="GARUGARUCH", url=Y))
        self.assertNotIn("sns", self.row())  # 映像アイコンが出るurl
        self.submit(logs_body(contents="YOUTUBE", url="https://www.youtube.com/@Girls2.official", title="チャンネル"), 3)  # GARUGARUCH / YOUTUBE は url の形に関係なく入れない
        self.assertNotIn("sns", self.read("data/logs/logs.json")[1])
        self.submit(logs_body(contents="LIVE", url=Y, title="別"), 2)
        self.assertEqual(self.read("data/logs/logs.json")[-1]["sns"][0]["type"], "youtube")

    def test_other_hosts_become_etc_and_group_only_has_empty_member(self):
        self.submit(logs_body(url="https://example.co.jp/news/1"))
        self.assertEqual(self.row()["sns"], [{"type": "etc", "urls": [{"url": "https://example.co.jp/news/1", "member": []}]}])


class SnsShortsOrder(Repo):
    def urls(self):
        r = self.read("data/logs/logs.json")[0]
        return [u["url"] for e in r["sns"] if e["type"] == "youtube" for u in e["urls"]]

    def test_shorts_are_placed_after_normal_videos_on_register_and_update(self):
        S, N1, N2 = "https://www.youtube.com/shorts/aaaaaaaaaaa", "https://www.youtube.com/watch?v=bbbbbbbbbbb", "https://www.youtube.com/watch?v=ccccccccccc"
        self.submit(logs_body(sns="\n".join([S, N1])))
        self.assertEqual(self.urls(), [N1, S])  # 登録時: 通常が先、Shortsが後
        logid = self.read("data/logs/logs.json")[0]["logid"]
        S2 = "https://www.youtube.com/shorts/ddddddddddd"
        self.submit(body(logid=logid, sns="\n".join([S2, N2])), 2)
        self.assertEqual(self.urls(), [N1, N2, S, S2])  # 追記しても、各グループの中の順番は変えない


class SetlistAndVenueSync(Repo):
    SID = "202611011800"

    def setlist(self, **over):
        f = {"setlistid": self.SID, "artist / 自由入力": "Girls2", "title": "ライブ"}
        f.update(over)
        return body(**f)

    def patch(self, text):
        return body(setlistid=self.SID, **{"artist / 自由入力": "", "曲目の個別変更 (1行1操作)": text})

    def sl(self):
        rows = self.read("data/setlist/setlist.json")
        return next((r for r in rows if r["setlistid"] == self.SID), None)

    def test_unordered_songs_have_no_order_and_sort_last(self):
        self.submit(self.setlist(**{"曲目 (1行1曲)": "A曲\n-: B曲\n1か: 無視"}))
        songs = self.sl()["songs"]
        self.assertEqual([s["title"] for s in songs][:1], ["A曲"])
        self.assertEqual(songs[0]["order"], 1)
        self.assertTrue(all("order" not in s for s in songs[1:]))
        self.assertEqual(songs[1]["title"], "B曲")

    def test_unordered_songs_patch(self):
        self.submit(self.setlist(**{"曲目 (1行1曲)": "A曲\nB曲"}))
        self.submit(self.patch("+?: C曲"), 2)
        songs = self.sl()["songs"]
        self.assertEqual([s["title"] for s in songs], ["A曲", "B曲", "C曲"])
        self.assertNotIn("order", songs[2])
        self.submit(self.patch("-?: C曲"), 3)
        self.assertEqual([s["title"] for s in self.sl()["songs"]], ["A曲", "B曲"])

    def test_logs_venue_overwrites_setlist_venue(self):
        self.submit(self.setlist(venue="古い会場"))
        self.submit(logs_body(venue="新会場", setlistid=self.SID), 2)
        self.assertEqual(self.sl()["venue"], "新会場")
        self.assertEqual(self.read("data/setlist/setlist_index.json")[0]["venue"], "新会場")

    def test_clearing_logs_venue_clears_setlist_venue(self):
        self.submit(self.setlist())
        self.submit(logs_body(venue="会場", setlistid=self.SID), 2)
        logid = self.read("data/logs/logs.json")[0]["logid"]
        self.submit(body(logid=logid, venue="!clear"), 3)
        self.assertNotIn("venue", self.sl())

    def test_new_setlist_inherits_logs_venue(self):
        self.submit(logs_body(venue="会場", setlistid=self.SID))
        self.submit(self.setlist(), 2)
        self.assertEqual(self.sl()["venue"], "会場")

    def test_tags_never_become_venue(self):
        self.submit(self.setlist())
        self.submit(logs_body(tags="タグ会場", setlistid=self.SID), 2)
        self.assertNotIn("venue", self.sl())


class ErrorHandling(Repo):
    def test_broken_json_stays_in_queue_with_detail(self):
        self.write("data/logs/queue/bad.json", '[{"date": "20261101",\n "title": }]')
        r = self.merge()
        self.assertEqual(r.returncode, 1)  # エラー行があれば失敗にする
        self.assertTrue(self.exists("data/logs/queue/bad.json"))  # 読めないファイルは残す
        rep = self.read("queue_report.json")
        err = [x for x in rep if x["level"] == "error"]
        self.assertTrue(err)
        self.assertIn("bad.json", err[0]["file"])
        self.assertIn("2", err[0]["reason"])  # 行番号が入る
        self.assertTrue(self.exists("queue_report.md"))

    def test_good_files_still_processed_when_another_is_broken(self):
        self.write("data/logs/queue/bad.json", "{")
        self.write("data/logs/queue/ok.json", [{"date": "20261101", "time": "1800", "contents": "LIVE", "title": "OK"}])
        r = self.merge()
        self.assertEqual(r.returncode, 1)
        self.assertEqual([x["title"] for x in self.read("data/logs/logs.json")], ["OK"])
        self.assertFalse(self.exists("data/logs/queue/ok.json"))


class Inbox(Repo):
    def request(self, rid, template, params):
        self.write(f"data/inbox/{rid}.json", {"template": template, "params": params, "created": "2026-11-20T00:00:00Z"})

    def run_flow(self):
        r = self.run_script("inbox_to_json.py"); self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.merge_ok()
        r = self.run_script("inbox_to_json.py", "--finish"); self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_new_log_via_inbox(self):
        self.request("20261120000000-abcd", "add_logs.yml",
                     {"date": "20261101", "time": "1800", "contents": "LIVE", "item_title": "直送", "venue": "会場"})
        self.run_flow()
        rows = self.read("data/logs/logs.json")
        self.assertEqual((rows[0]["title"], rows[0]["venue"]), ("直送", "会場"))
        res = self.read("data/inbox/results/20261120000000-abcd.json")
        self.assertEqual(res["status"], "done")
        self.assertFalse(self.exists("data/inbox/20261120000000-abcd.json"))  # 依頼ファイルは消える

    def test_skipped_record_is_flagged(self):
        self.request("20261120000003-skip", "add_setlist.yml", {"setlistid": "202611011800", "item_title": "artistなし"})
        self.run_flow()
        res = self.read("data/inbox/results/20261120000003-skip.json")
        self.assertEqual(res["status"], "done")
        self.assertTrue(res["skipped"], res)
        self.assertTrue(res["notes"])

    def test_reflected_record_is_not_flagged(self):
        self.request("20261120000004-good", "add_logs.yml", {"date": "20261101", "time": "1800", "contents": "LIVE", "item_title": "x"})
        self.run_flow()
        self.assertFalse(self.read("data/inbox/results/20261120000004-good.json")["skipped"])

    def test_delete_target_not_found_is_flagged(self):
        self.request("20261120000005-gone", "add_logs.yml", {"logid": "ffffffffffff", "delete": "削除する"})
        self.run_flow()
        res = self.read("data/inbox/results/20261120000005-gone.json")
        self.assertTrue(res["skipped"], res)

    def test_invalid_input_reports_error(self):
        self.request("20261120000001-efgh", "add_logs.yml", {"date": "20261101", "time": "bad", "contents": "LIVE", "item_title": "x"})
        r = self.run_script("inbox_to_json.py"); self.assertEqual(r.returncode, 0)
        res = self.read("data/inbox/results/20261120000001-efgh.json")
        self.assertEqual(res["status"], "error")
        self.assertTrue(res["errors"])

    def test_unknown_template_rejected(self):
        self.request("20261120000002-ijkl", "../evil.yml", {})
        self.run_script("inbox_to_json.py")
        res = self.read("data/inbox/results/20261120000002-ijkl.json")
        self.assertEqual(res["status"], "error")

    def test_two_requests_same_second_do_not_overwrite(self):
        for rid in ("20261120000003-aaaa", "20261120000003-bbbb"):
            self.request(rid, "add_logs.yml", {"date": "20261101", "time": "1800", "contents": "LIVE", "item_title": rid})
        self.run_flow()
        self.assertEqual(len(self.read("data/logs/logs.json")), 2)


class BulkUrlAndTitle(Repo):
    """bulk: url の部分置換、title / display_pc / display_sp の対象選び(titleを外せる)"""

    def setUp(self):
        super().setUp()
        self.rows = []
        for i in range(2):
            self.submit(logs_body(date="2026110%d" % (i + 1), title="AAA %d" % i, url="https://old.example/p/%d" % i,
                                  display_pc="AAA pc %d" % i, display_sp="AAA sp %d" % i), number=str(i + 1))
        self.ids = [r["logid"] for r in self.read("data/logs/logs.json")]

    def bulk(self, number, **f):
        self.submit(body(**{"bulk ids": "\n".join(self.ids), **f}), number=str(number))
        return {r["logid"]: r for r in self.read("data/logs/logs.json")}

    def test_url_replace(self):
        rows = self.bulk(10, **{"bulk op": "url", "bulk from": "old.example", "bulk to": "new.example"})
        self.assertEqual(sorted(r["url"] for r in rows.values()), ["https://new.example/p/0", "https://new.example/p/1"])

    def test_url_not_emptied(self):
        rows = self.bulk(11, **{"bulk op": "url", "bulk from": "https://old.example/p/0", "bulk to": ""})  # 1行目の url は全部が消える
        self.assertTrue(all(r["url"] for r in rows.values()))  # 全部消える置換は、その行を変えない
        self.assertEqual(sorted(r["url"] for r in rows.values())[1], "https://old.example/p/1")

    def test_title_without_title(self):
        rows = self.bulk(12, **{"bulk op": "title", "bulk from": "AAA", "bulk to": "BBB", "bulk target": "pc"})
        for r in rows.values():
            self.assertTrue(r["title"].startswith("AAA"))
            self.assertTrue(r["display_pc"].startswith("BBB"))
            self.assertTrue(r["display_sp"].startswith("AAA"))

    def test_title_default_and_all(self):
        rows = self.bulk(13, **{"bulk op": "title", "bulk from": "AAA", "bulk to": "CCC", "bulk target": "title,pc,sp"})
        for r in rows.values():
            self.assertTrue(r["title"].startswith("CCC") and r["display_pc"].startswith("CCC") and r["display_sp"].startswith("CCC"))


if __name__ == "__main__":
    unittest.main()

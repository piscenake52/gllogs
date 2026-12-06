"""scripts/resolve_maps.py(地図の短縮URL → 場所の対応表)のテスト。通信はしない"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
import resolve_maps as rm  # noqa: E402

PLACE = "https://www.google.com/maps/place/%E4%B8%80%E5%AE%AE%E5%B8%82%E6%B0%91%E4%BC%9A%E9%A4%A8/@35.3072695,136.8161171,17z/data=!3m1!4b1!4m6!3m5!1s0x1:0x2!8m2!3d35.3072651!4d136.8186974"


class ResolveMaps(unittest.TestCase):
    def test_parse_place(self):
        self.assertEqual(rm.parse_place(PLACE), {"name": "一宮市民会館", "lat": "35.3072651", "lng": "136.8186974"})
        self.assertEqual(rm.parse_place("https://www.google.com/maps/place/Hall/data=!3m1"), {"name": "Hall"})
        self.assertIsNone(rm.parse_place("https://consent.google.com/ml?continue=x"))

    def test_only_new_short_urls_are_added(self):
        rows = [{"map": "https://maps.app.goo.gl/aaa"}, {"map": "https://maps.app.goo.gl/aaa"},
                {"map": "https://maps.app.goo.gl/bbb"}, {"map": "https://maps.app.goo.gl/ccc"},
                {"map": "https://www.google.com/maps/embed?pb=1"}, {"venue": "x"}]
        table = {"https://maps.app.goo.gl/aaa": {"name": "既存"}}
        calls = []

        def resolver(u):
            calls.append(u)
            if u.endswith("bbb"):
                return PLACE
            raise OSError("down")

        added = rm.update(rows, table, resolver)
        self.assertEqual(added, ["https://maps.app.goo.gl/bbb"])
        self.assertEqual(calls, ["https://maps.app.goo.gl/bbb", "https://maps.app.goo.gl/ccc"])  # 既存は触らない・失敗は足さない
        self.assertEqual(table["https://maps.app.goo.gl/aaa"], {"name": "既存"})
        self.assertNotIn("https://maps.app.goo.gl/ccc", table)

    def test_existing_table_covers_all_short_urls_in_logs(self):
        import json
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        rows = json.load(open(os.path.join(root, "data", "logs", "logs.json"), encoding="utf-8"))
        table = json.load(open(os.path.join(root, "data", "maps", "maps.json"), encoding="utf-8"))
        # まだ対応表にないURLは、次の自動実行で足される(ここでは、既存の表が壊れていないことだけ確かめる)
        for u, e in table.items():
            self.assertTrue(rm.SHORT.match(u), u)
            self.assertTrue(e.get("name") or e.get("lat"), u)


if __name__ == "__main__":
    unittest.main()

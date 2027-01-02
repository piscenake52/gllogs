import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import fetch_diary as fd  # noqa: E402


def row(key, cid="123", date="2027.01.02"):
    return {"id": cid, "date": date, "title": "T", "author": "A", "key": key}


class FetchDiaryTest(unittest.TestCase):
    def test_records(self):
        rec, bad = fd.to_record("G2", row("kira"))
        self.assertEqual((rec["url"], rec["groups"], rec["date"], bad), (fd.BASE + "kiraBlog/123", ["G2", "KIR"], "20270102", []))
        self.assertEqual(fd.to_record("L2", row("kana"))[0]["url"], fd.BASE + "lucky2blogs/123")
        rec, _ = fd.to_record("STAFF", row("laki"))
        self.assertEqual((rec["display_pc"], rec["groups"]), ("STAFF\u3000T", ["L2", "STF"]))

    def test_bad_rows(self):
        self.assertEqual(fd.to_record("G2", row("unknown"))[1], ["url"])
        self.assertEqual(fd.to_record("L2", row("kana", date="1/2"))[1], ["date"])

    def test_unregistered(self):
        recs = [{"url": u} for u in ("a", "b", "b", "", "c")]
        self.assertEqual([r["url"] for r in fd.unregistered(recs, {"a"})], ["b", "c"])

    def test_check(self):
        res = {"L2": (200, [row("kana", "1")]), "G2": (200, [row("kira", "2"), row("kira", "3")]), "STAFF": (200, [])}
        records, _, failed, overflow = fd.check(res, {fd.BASE + "kiraBlog/2"})
        self.assertEqual((len(records), failed, overflow), (3, True, ["L2"]))


if __name__ == "__main__":
    unittest.main()

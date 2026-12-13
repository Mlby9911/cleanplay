# -*- coding: utf-8 -*-
"""离线解析测试：不联网、不依赖第三方库。

    python3 -m unittest discover -s tests -v
"""
import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import cleanplay  # noqa: E402


def make_site():
    path = os.path.join(ROOT, "sites", "kinktsy.json")
    return cleanplay.Site(json.load(open(path, encoding="utf-8")), path)


def read(name):
    return open(os.path.join(ROOT, "fixtures", name), encoding="utf-8").read()


class TestParseVideo(unittest.TestCase):
    def setUp(self):
        self.site = make_site()
        self.v = self.site.parse_video(read("video.html"))

    def test_meta(self):
        self.assertEqual(self.v["id"], "123456")
        self.assertEqual(self.v["title"], "Fixture Video")
        self.assertEqual(self.v["duration"], "749")
        self.assertTrue(self.v["poster"].startswith("https://cdn.example.com/"))

    def test_sources_sorted_desc(self):
        self.assertEqual([k for k, _ in self.v["mp4"]], ["1080", "720"])
        self.assertIn("720.mp4", self.v["mp4"][1][1])
        self.assertIn("kb=6000", self.v["mp4"][1][1])  # \u0026 已还原成 &

    def test_tags(self):
        self.assertEqual(self.v["tags"], ["brunette", "big-tits", "bondage"])


class TestParseList(unittest.TestCase):
    def setUp(self):
        self.site = make_site()
        self.vids = self.site.parse_list(read("list.html"))

    def test_count_and_ids(self):
        self.assertEqual([v["id"] for v in self.vids], ["111", "222"])

    def test_fields(self):
        self.assertEqual(self.vids[0]["title"], "First Video")
        self.assertEqual(self.vids[0]["dur"], "12:34")
        self.assertEqual(self.vids[0]["views"], "1.2M")
        self.assertTrue(self.vids[1]["thumb"].startswith("https://cdn.example.com/"))


class TestCategories(unittest.TestCase):
    def test_zh_lookup(self):
        site = make_site()
        self.assertEqual(site.zh("bondage"), "束缚")
        self.assertEqual(site.en("bondage"), "Bondage")
        self.assertEqual(site.zh("not-a-real-slug"), "not a real slug")

    def test_categories_loaded(self):
        site = make_site()
        self.assertGreaterEqual(len(site.categories), 80)
        self.assertTrue(all("url" in c for c in site.categories))


class TestTranslate(unittest.TestCase):
    def setUp(self):
        self.site = make_site()

    def test_single_term(self):
        used, applied = self.site.translate("束缚")
        self.assertEqual(used, "bondage")
        self.assertEqual(applied, [("束缚", "bondage")])

    def test_compound(self):
        used, applied = self.site.translate("业余亚洲束缚")
        self.assertIn("amateur", used)
        self.assertIn("asian bondage", used)
        self.assertEqual(len(applied), 2)

    def test_english_passthrough(self):
        used, applied = self.site.translate("asian bondage")
        self.assertEqual(used, "asian bondage")
        self.assertEqual(applied, [])

    def test_unknown_chinese_kept(self):
        used, applied = self.site.translate("束缚 鲱鱼罐头")
        self.assertIn("bondage", used)
        self.assertIn("鲱鱼罐头", used)

    def test_new_terms(self):
        for zh, en in [("炮机", "fuck machine"), ("打屁股", "spank"),
                       ("乳交", "titjob"), ("鞭打", "whip")]:
            used, _ = self.site.translate(zh)
            self.assertEqual(used, en, zh)

    def test_blocked_terms_not_translated(self):
        for zh in ("小学生", "幼女", "萝莉"):
            used, applied = self.site.translate(zh)
            self.assertEqual(used, zh)
            self.assertEqual(applied, [])

    def test_search_url(self):
        self.assertTrue(self.site.search_url("asian bondage").endswith("/search/asian%20bondage/"))
        self.assertTrue(self.site.search_url("x", 3).endswith("/search/x/page/3/"))


if __name__ == "__main__":
    unittest.main(verbosity=2)

"""Offline tests for scripts/brand_facts.py (stdlib unittest, no network, no database).
Run: python3 -m unittest tests/test_brand_facts.py -v"""
import importlib.util, json, os, re, shutil, subprocess, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
SCRIPT = os.path.join(REPO, "scripts", "brand_facts.py")
spec = importlib.util.spec_from_file_location("brand_facts", SCRIPT)
bf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bf)


def row(key, value, lang="zh-Hant", status="VERIFIED", brand="inari-global-foods", day="2026-12-09"):
    return {"brand_slug": brand, "fact_key": key, "fact_value": value, "lang": lang, "status": status, "updated_at": day}


ADDR = "澳門巴波沙大馬路新城市花園18座地下"
BASE = [row("brand_name_zh", "稻荷環球食品"), row("brand_name_en", "Inari Global Foods", "en"),
        row("address_zh", ADDR), row("phone", "+853-6282-3037", "en"), row("phone", "+853-9999-9999", "zh-Hant"),
        row("business_hours", "週一至六 10:00-18:00"),
        row("founding_year", "2012（前身「太平洋」自1999年起經營，2012年稻荷環球食品成立）"),
        row("arrival_days", "每週日、週二、週五空運到貨"), row("delivery_days", "每日送貨"),
        row("delivery_min_order_wholesale", "批發不設最低訂量"),
        row("cold_chain_spec", "24小時日本→澳門，IoT溫度傳感器全程監控（2-5°C）"),
        row("flagship_products", "海膽"), row("partnerships", "北海道產地，經東京豐洲市場直送；供應澳門高端餐廳及五星酒店廚房"),
        row("akagai_arrival_frequency", "每週兩次（到港日視乎航班，請提前確認）——僅限赤貝（Akagai）到港頻率，不代表其他品項")]


def facts_of(rows):
    return bf.derive(bf.build_facts(rows)[0])


class Days(unittest.TestCase):
    def test_required_examples(self):
        self.assertEqual(bf.parse_days("每週一至五"), frozenset({1, 2, 3, 4, 5}))
        self.assertEqual(bf.parse_days("每週日、二、五"), frozenset({7, 2, 5}))
        self.assertEqual(bf.parse_days("每日送貨，星期日除外"), frozenset({1, 2, 3, 4, 5, 6}))

    def test_more_and_unknown(self):
        self.assertEqual(len(bf.parse_days("每週日、週二、週五空運到貨")), 3)
        self.assertEqual(len(bf.parse_days("每日送貨")), 7)
        for bad in ["視乎航班", "每週二、四、六中午", "週二・週四", "每週五至一", "二、五", "", "每週日、週二、不定期"]:
            self.assertIsNone(bf.parse_days(bad), bad)

    def test_count_only_from_full_parse(self):
        self.assertEqual(facts_of(BASE)["daycount"], "3×")
        v = facts_of([r for r in BASE if r["fact_key"] != "arrival_days"] + [row("arrival_days", "每週日、週二，其餘視乎航班")])
        self.assertNotIn("daycount", v)
        self.assertEqual(bf.render_text("[FACT:arrivalDays:daycount]3×[/FACT]", v, False).count("3×"), 0)
        v = facts_of([r for r in BASE if r["fact_key"] != "delivery_days"] + [row("delivery_days", "每日送貨，星期日除外")])
        self.assertNotIn("deliveryShort", v)  # not every day -> never "每日"


class Build(unittest.TestCase):
    def test_allow_list_lang_and_year(self):
        f, r = bf.build_facts(BASE + [row("delivery_area", "全澳"), row("delivery_free_shipping_threshold_wholesale", "2000")])
        self.assertEqual(f["phone"]["value"], "+853-6282-3037")
        self.assertEqual(f["foundingYear"]["value"], "2012")
        self.assertEqual(set(f), set(bf.ALLOW))
        self.assertNotIn("全澳", json.dumps(f, ensure_ascii=False))

    def test_non_verified_and_other_brand_ignored(self):
        rows = [r for r in BASE if r["fact_key"] != "arrival_days"] + [
            row("arrival_days", "每日", status="DRAFT"), row("arrival_days", "每日", brand="other")]
        f, r = bf.build_facts(rows)
        self.assertNotIn("arrivalDays", f)
        self.assertEqual(r["ignored_not_verified"], 1)

    def test_conflict_omitted(self):
        f, r = bf.build_facts(BASE + [row("arrival_days", "每日到貨")])
        self.assertNotIn("arrivalDays", f)
        self.assertEqual(r["conflicts"][0]["key"], "arrivalDays")

    def test_banned_value_omitted(self):
        for bad in ["Pach Luca 街", "48 hours", "48小時冷鏈", "48-Hour", "最低 MOP 500", "週二四六送貨", "70% market share",
                    "合作 漁協", "100+ hotels", "下單後24小時內配送"]:
            f, r = bf.build_facts([row("address_zh", bad)])
            self.assertNotIn("address", f, bad)
            self.assertTrue(r["banned"], bad)
        f, _ = bf.build_facts([row("cold_chain_spec", "收貨後24-48小時內食用；24小時日本→澳門")])
        self.assertIn("coldChain", f)

    def test_year_and_predecessor_parsing(self):
        v = facts_of(BASE)
        self.assertEqual((v["year"], v["predName"], v["predYear"]), ("2012", "太平洋", "1999"))
        v = facts_of([r for r in BASE if r["fact_key"] != "founding_year"] + [row("founding_year", "2012")])
        self.assertEqual(v["year"], "2012")
        self.assertNotIn("predclause", v)  # no predecessor in text -> sentence omitted, never guessed
        f, r = bf.build_facts([row("founding_year", "約二十年")])
        self.assertNotIn("foundingYear", f)


class Akagai(unittest.TestCase):
    AK = "akagai_arrival_frequency"

    def test_derived_forms_and_scope_note_kept_out(self):
        v = facts_of(BASE)
        self.assertEqual(v["akagaiFreq"], "每週兩次")
        self.assertEqual(v["akagaiFull"], "每週兩次（到港日視乎航班，請提前確認）")
        self.assertEqual((v["akagaiNum"], v["akagaiCount"]), ("每週 2 次", "2×"))
        self.assertNotIn("不代表", v["akagaiFull"])
        self.assertEqual(v["route"], "北海道產地，經東京豐洲市場直送")  # not the customer-claim half
        self.assertEqual(v["daycount"], "3×")  # shop-wide schedule untouched by the akagai row

    def test_not_verified_or_unparsed_gives_neutral_without_frequency(self):
        for rows in ([r for r in BASE if r["fact_key"] != self.AK] + [row(self.AK, "每週兩次", status="DRAFT")],
                     [r for r in BASE if r["fact_key"] != self.AK],
                     [r for r in BASE if r["fact_key"] != self.AK] + [row(self.AK, "視乎航班，不定期")]):
            v = facts_of(rows)
            txt = bf.render_text("[FACT:akagaiFrequency:short]x[/FACT]|[FACT:akagaiFrequency:full]x[/FACT]|"
                                 "[FACT:akagaiFrequency:num]x[/FACT]|[FACT:akagaiFrequency:count]x[/FACT]", v, False)
            self.assertNotRegex(txt, r"每週|2|兩")
            self.assertIn("定期", txt)
        v = facts_of(BASE)
        self.assertNotIn("每週日", bf.render_text("[FACT:akagaiFrequency:full]x[/FACT]", v, False))

    def test_pages_keep_akagai_and_shopwide_separate(self):
        t = open(os.path.join(REPO, "akagai.html"), encoding="utf-8").read()
        self.assertNotRegex(t, "日本日本|漁港")
        for bare in ("每週兩次", "每週 2 次"):  # every mention must sit inside a marker
            outside = re.sub(r"<!-- FACT:.*?<!-- /FACT -->", "", t, flags=re.S)
            self.assertNotIn(bare, outside)
        self.assertIn("全店到貨及送貨", t)
        self.assertIn("僅限赤貝", t)

    def test_main_pages_have_no_hardcoded_min_order_or_port_claims(self):
        for n in ("uni.html", "wholesale-macau.html", "about.html", "faq.html"):
            t = open(os.path.join(REPO, n), encoding="utf-8").read()
            self.assertNotRegex(t, "高門檻|最小起訂量低|日本漁港")


class BannedScan(unittest.TestCase):
    def test_chinese_numeral_48_and_inline_script(self):
        self.assertTrue(bf.banned_scan("x.html", "<p>僅需四十八小時</p>"))
        self.assertTrue(bf.banned_scan("x.html", "<script>h.innerHTML='僅需四十八小時'</script>"))

    def test_across_tags_lines_and_jsonld(self):
        for html in ["<p>48<span>HOURS</span></p>", "<p>48\n   HOURS 冷鏈</p>", "<div>48</div><div>小時</div>",
                     "<p>delivery within 24 hours of arrival</p>", "<p>48-Hour air</p>", "<p>抵澳後 24 小時內配送</p>",
                     '<script type="application/ld+json">{"a":{"text":"48小時冷鏈"}}</script>',
                     '<meta name="description" content="漁協直採">', '<p>100+ hotels and restaurants</p>',
                     '<p>最低起訂 MOP 500</p>', '<p>週二 / 週四 / 週六</p>', '<p>70% market share</p>', '<img alt="Pach Luca">']:
            self.assertTrue(bf.banned_scan("x.html", html), html)
        self.assertFalse(bf.banned_scan("x.html", "<p>收貨後 24-48 小時內食用；24小時日本→澳門</p><style>a{width:70%}</style>"))

    def test_llms_exceptions_are_explicit(self):
        line = "- [日本產地直送的優勢：為什麼空運 48 小時是黃金標準](u)"
        self.assertFalse(bf.banned_scan("llms.txt", line))
        self.assertTrue(bf.banned_scan("llms.txt", "# 48 小時冷鏈"))

    def test_stale_phone_and_address_variant(self):
        V = facts_of(BASE)
        self.assertTrue(bf.banned_scan("x.html", "<p>+853-1234-5678</p>", V))
        self.assertTrue(bf.banned_scan("x.html", "<p>新城市花園第一街十二座</p>", V))
        self.assertFalse(bf.banned_scan("x.html", "<p>%s +853 6282 3037</p>" % ADDR, V))


class Render(unittest.TestCase):
    def test_html_escape(self):
        V = facts_of([r for r in BASE if r["fact_key"] != "address_zh"] + [row("address_zh", '<b>&"x"</b>')])
        out = bf.render_text("a<!-- FACT:address -->old<!-- /FACT -->b", V, True)
        self.assertEqual(out, "a<!-- FACT:address -->&lt;b&gt;&amp;\"x\"&lt;/b&gt;<!-- /FACT -->b")

    def test_json_escape_and_valid(self):
        V = facts_of([r for r in BASE if r["fact_key"] != "address_zh"] + [row("address_zh", '街"</script>\\')])
        page = ('<!-- FACT:json:org-about --><script type="application/ld+json">{"name":"x","address":{"streetAddress":"y"},'
                '"telephone":"1"}</script><!-- /FACT -->')
        out = bf.render_text(page, V, True)
        body = out.split('<script type="application/ld+json">')[1].split("</script>")[0]
        doc = json.loads(body)
        self.assertEqual(doc["address"]["streetAddress"], '街"</script>\\')
        self.assertNotIn("</script>", body)

    def test_removed_property_returns(self):
        V = facts_of(BASE)
        page = ('<!-- FACT:json:org-about --><script type="application/ld+json">{"additionalProperty":[]}</script><!-- /FACT -->')
        doc = json.loads(bf.render_text(page, V, True).split('ld+json">')[1].split("</script>")[0])
        names = {p["name"]: p["value"] for p in doc["additionalProperty"]}
        self.assertIn("cold_chain_temp", names)
        self.assertEqual(names["founding_year"], V["yearRaw"])

    def test_idempotent_and_hours(self):
        V = facts_of(BASE)
        t = "<!-- FACT:phone -->x<!-- /FACT --> <!-- FACT:tpl:about-og-desc --><!-- /FACT -->"
        once = bf.render_text(t, V, True)
        self.assertEqual(once, bf.render_text(once, V, True))
        self.assertEqual(bf.parse_hours("週一至六 10:00-18:00")[1:], ("10:00", "18:00"))
        self.assertIsNone(bf.parse_hours("隨時"))

    def test_predecessor_sentence_omitted_when_unparsed(self):
        V = facts_of([r for r in BASE if r["fact_key"] != "founding_year"] + [row("founding_year", "2012")])
        out = bf.render_text("a[FACT:foundingYear:predsentence]OLD[/FACT]b", V, False)
        self.assertEqual(out, "a[FACT:foundingYear:predsentence][/FACT]b")


class Markers(unittest.TestCase):
    M = {"p.html": {"phone": 1, "address": 1}}

    def v(self, text):
        return bf.validate_markers("p.html", text, self.M)

    def test_good_and_bad(self):
        ok = "<!-- FACT:phone -->a<!-- /FACT --> <!-- FACT:address -->b<!-- /FACT -->"
        self.assertEqual(self.v(ok), [])
        self.assertTrue(self.v(ok.replace("<!-- /FACT --> <!--", " <!--", 1)))                         # lost close
        self.assertTrue(self.v(ok.replace("FACT:phone", "FACT:address", 1)))                          # replaced marker
        self.assertTrue(self.v(ok + "<!-- FACT:phone -->c<!-- /FACT -->"))                            # duplicated spot
        self.assertTrue(self.v("<!-- FACT:phone --><!-- FACT:address -->b<!-- /FACT --><!-- /FACT -->"))  # nested
        self.assertTrue(self.v(ok.replace("<!-- FACT:address -->", "")))                              # lost open
        d = "<!-- FACT:tpl:t --><!-- /FACT --><!-- FACT:tpl:t --><!-- /FACT -->"
        self.assertTrue(bf.validate_markers("p.html", d, {"p.html": {"tpl:t": 2}}))                   # duplicated block


class Cli(unittest.TestCase):
    """Copy the real pages + manifest into a temp dir; facts from --facts-json (no network)."""
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        for n in bf.PAGES:
            shutil.copy(os.path.join(REPO, n), self.tmp)
        os.makedirs(os.path.join(self.tmp, "data"))
        shutil.copy(os.path.join(REPO, bf.MANIFEST), os.path.join(self.tmp, bf.MANIFEST))
        self.facts = self.dump(BASE, "facts.json")

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def dump(self, rows, name):
        p = os.path.join(self.tmp, name)
        with open(p, "w", encoding="utf-8") as f:
            json.dump(rows, f, ensure_ascii=False)
        return p

    def cli(self, *a, facts=None):
        return subprocess.run([sys.executable, SCRIPT, "--root", self.tmp, "--facts-json", facts or self.facts, *a],
                              capture_output=True, text=True, env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))

    def read(self, n):
        with open(os.path.join(self.tmp, n), encoding="utf-8") as f:
            return f.read()

    def put(self, n, s):
        with open(os.path.join(self.tmp, n), "w", encoding="utf-8") as f:
            f.write(s)

    def snapshot(self):
        return {n: self.read(n) for n in bf.PAGES}

    def test_write_check_drift_and_follow(self):
        self.assertEqual(self.cli("--write").returncode, 0)
        self.assertEqual(self.cli("--check").returncode, 0)
        self.put("about.html", self.read("about.html").replace(
            "<!-- FACT:hours -->週一至六 10:00-18:00<!-- /FACT -->", "<!-- FACT:hours -->天天營業<!-- /FACT -->"))
        self.assertEqual(self.cli("--check").returncode, 1)
        self.assertEqual(self.cli("--write").returncode, 0)
        self.assertEqual(self.cli("--check").returncode, 0)
        rows = [r for r in BASE if r["fact_key"] != "arrival_days"] + [row("arrival_days", "每週一、週四空運到貨")]
        alt = self.dump(rows, "alt.json")
        self.assertEqual(self.cli("--check", facts=alt).returncode, 1)
        self.assertEqual(self.cli("--write", facts=alt).returncode, 0)
        for n in ("index.html", "about.html", "faq.html", "llms.txt", "uni.html", "wholesale-macau.html"):
            t = self.read(n)
            self.assertNotIn("每週日、週二、週五空運到貨", t, n)
        for n in ("index.html", "about.html", "faq.html", "llms.txt"):
            self.assertIn("每週一、週四空運到貨", self.read(n), n)
        self.assertIn("2×", self.read("index.html"))

    def test_abort_leaves_files_unchanged(self):
        self.assertEqual(self.cli("--write").returncode, 0)
        before = self.snapshot()
        for name, rows in [("zero", []), ("nophone", [r for r in BASE if r["fact_key"] != "phone"]),
                           ("noarrival", [r for r in BASE if r["fact_key"] != "arrival_days"]),
                           ("conflict", BASE + [row("arrival_days", "每日")]),
                           ("notverified", [dict(r, status="DRAFT") for r in BASE])]:
            for mode in ("--write", "--check"):
                p = self.cli(mode, facts=self.dump(rows, name + ".json"))
                self.assertNotEqual(p.returncode, 0, (name, mode))
            self.assertEqual(self.snapshot(), before, name)
        # restoring the fact brings everything back
        self.assertEqual(self.cli("--write").returncode, 0)
        self.assertIn("+853-6282-3037", self.read("index.html"))
        self.assertEqual(self.cli("--check").returncode, 0)

    def test_failed_query_aborts(self):
        with mock.patch.object(bf, "load_rows", side_effect=bf.FactError("boom")):
            self.assertEqual(bf.main(["--root", self.tmp, "--write"]), 2)
        with open(os.path.join(REPO, "index.html"), encoding="utf-8") as f:
            self.assertEqual(self.read("index.html"), f.read())

    def test_lost_json_property_returns_on_write(self):
        self.assertEqual(self.cli("--write").returncode, 0)
        s = self.read("index.html")
        m = re.search(r'(<!-- FACT:json:org-index -->\s*<script type="application/ld\+json">)(.*?)(</script>)', s, re.S)
        doc = json.loads(m.group(2))
        doc["additionalProperty"] = [p for p in doc["additionalProperty"] if p["name"] != "cold_chain_temp"]
        self.put("index.html", s[:m.start(2)] + json.dumps(doc, ensure_ascii=False) + s[m.end(2):])
        self.assertEqual(self.cli("--check").returncode, 1)   # drift
        self.assertEqual(self.cli("--write").returncode, 0)
        self.assertIn('"cold_chain_temp"', self.read("index.html"))
        self.assertEqual(self.cli("--check").returncode, 0)

    def test_marker_damage_and_missing_page_fail(self):
        self.assertEqual(self.cli("--write").returncode, 0)
        good = self.snapshot()
        s = good["faq.html"]
        damaged = {
            "lost_close": s.replace("<!-- /FACT -->", "", 1),
            "replaced": s.replace("<!-- FACT:phone -->", "<!-- FACT:address -->", 1),
            "duplicated": s.replace("<!-- FACT:phone -->", "<!-- FACT:phone --><!-- FACT:phone -->", 1),
            "removed_spot": s.replace("<!-- FACT:phone -->", "", 1).replace("<!-- /FACT -->", "", 1) if False else
                            s.replace('<!-- FACT:minOrder -->批發不設最低訂量<!-- /FACT -->', '批發不設最低訂量', 1),
        }
        for name, bad in damaged.items():
            self.assertNotEqual(bad, s, name)
            self.put("faq.html", bad)
            for mode in ("--check", "--write"):
                self.assertNotEqual(self.cli(mode).returncode, 0, (name, mode))
            self.assertEqual(self.read("faq.html"), bad, name + " must not be rewritten")
        self.put("faq.html", s)
        os.unlink(os.path.join(self.tmp, "uni.html"))
        for mode in ("--check", "--write"):
            self.assertNotEqual(self.cli(mode).returncode, 0, mode)

    def test_atomic_all_or_none(self):
        outputs = {"index.html": "NEW-A", "about.html": "NEW-B", "faq.html": "NEW-C"}
        before = {n: self.read(n) for n in outputs}
        real = os.replace
        calls = []

        def flaky(src, dst):
            calls.append(dst)
            if len(calls) == 2:
                raise OSError("disk full")
            return real(src, dst)
        with mock.patch.object(os, "replace", flaky):
            with self.assertRaises(OSError):
                bf.commit_all(self.tmp, outputs)
        self.assertEqual({n: self.read(n) for n in outputs}, before)
        self.assertEqual([f for f in os.listdir(self.tmp) if f.startswith(".facts-")], [])


if __name__ == "__main__":
    unittest.main()

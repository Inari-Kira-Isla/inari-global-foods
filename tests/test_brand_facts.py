"""Offline tests for scripts/brand_facts.py (stdlib unittest, no network, no database).
Run: python3 -m unittest tests/test_brand_facts.py -v"""
import importlib.util, json, os, shutil, subprocess, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
SCRIPT = os.path.join(REPO, "scripts", "brand_facts.py")
spec = importlib.util.spec_from_file_location("brand_facts", SCRIPT)
bf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bf)


def row(key, value, lang="zh-Hant", status="VERIFIED", brand="inari-global-foods", day="2026-12-09"):
    return {"brand_slug": brand, "fact_key": key, "fact_value": value, "lang": lang, "status": status, "updated_at": day}


BASE = [row("brand_name_zh", "稻荷環球食品"), row("brand_name_en", "Inari Global Foods", "en"),
        row("address_zh", "澳門某街1號"), row("phone", "+853-1111-2222", "en"), row("phone", "+853-9999-9999", "zh-Hant"),
        row("business_hours", "週一至六 10:00-18:00"), row("founding_year", "2012（前身自1999年起）"),
        row("arrival_days", "每週日、週二、週五空運到貨"), row("delivery_days", "每日送貨"),
        row("delivery_min_order_wholesale", "批發不設最低訂量"), row("cold_chain_spec", "24小時日本→澳門（2-5°C）"),
        row("flagship_products", "海膽"), row("partnerships", "北海道產地")]


class Build(unittest.TestCase):
    def test_allow_list_lang_and_year(self):
        f, r = bf.build_facts(BASE + [row("delivery_area", "全澳"), row("delivery_free_shipping_threshold_wholesale", "2000"),
                                      row("industry", "x", "en")])
        self.assertEqual(f["phone"]["value"], "+853-1111-2222")  # en before zh-Hant
        self.assertEqual(f["foundingYear"]["value"], "2012")
        self.assertIn("1999", f["foundingYear"]["raw"])
        self.assertEqual(set(f), set(bf.ALLOW))               # disputed / unknown keys never appear
        self.assertNotIn("全澳", json.dumps(f, ensure_ascii=False))

    def test_non_verified_and_other_brand_ignored(self):
        rows = [r for r in BASE if r["fact_key"] != "arrival_days"] + [
            row("arrival_days", "每日", status="DRAFT"), row("arrival_days", "每日", brand="other")]
        f, r = bf.build_facts(rows)
        self.assertNotIn("arrivalDays", f)
        self.assertEqual(r["ignored_not_verified"], 1)

    def test_conflict_is_omitted_and_reported(self):
        f, r = bf.build_facts(BASE + [row("arrival_days", "每日到貨")])
        self.assertNotIn("arrivalDays", f)
        self.assertEqual(r["conflicts"][0]["key"], "arrivalDays")

    def test_banned_value_is_omitted(self):
        for bad in ["Pach Luca 街", "48 hours", "48小時冷鏈", "最低 MOP 500", "週二四六送貨", "70% market share", "合作 漁協"]:
            f, r = bf.build_facts([row("address_zh", bad)])
            self.assertNotIn("address", f, bad)
            self.assertTrue(r["banned"], bad)
        f, _ = bf.build_facts([row("cold_chain_spec", "收貨後24-48小時內食用")])  # storage-style range is not the 48h claim
        self.assertIn("coldChain", f)

    def test_year_must_be_four_digits(self):
        f, r = bf.build_facts([row("founding_year", "約二十年")])
        self.assertNotIn("foundingYear", f)
        self.assertTrue(r["conflicts"])


class Render(unittest.TestCase):
    def V(self, rows=BASE):
        return bf.derive(bf.build_facts(rows)[0])

    def test_html_escape(self):
        V = self.V([row("address_zh", '<b>&"x"</b>')])
        out = bf.render_text("a<!-- FACT:address -->old<!-- /FACT -->b", V, True)
        self.assertEqual(out, "a<!-- FACT:address -->&lt;b&gt;&amp;\"x\"&lt;/b&gt;<!-- /FACT -->b")

    def test_json_escape_and_valid(self):
        V = self.V([row("address_zh", '街"</script>\\'), row("phone", "+853 1", "en"), row("founding_year", "2012"),
                    row("brand_name_zh", "稻荷")])
        page = ('<!-- FACT:json:org-about --><script type="application/ld+json">{"name":"x","address":{"streetAddress":"y"},'
                '"telephone":"1"}</script><!-- /FACT -->')
        out = bf.render_text(page, V, True)
        body = out.split('<script type="application/ld+json">')[1].split("</script>")[0]
        doc = json.loads(body)                                    # still valid JSON
        self.assertEqual(doc["address"]["streetAddress"], '街"</script>\\')
        self.assertNotIn("</script>", body)                       # cannot break out of the script tag

    def test_missing_fact_gives_neutral_wording(self):
        V = self.V([r for r in BASE if r["fact_key"] != "delivery_days"])
        out = bf.render_text("[FACT:deliveryDays]stale[/FACT]", V, False)
        self.assertNotIn("stale", out)
        self.assertIn("請向銷售團隊查詢", out)

    def test_json_missing_fact_drops_field(self):
        V = self.V([r for r in BASE if r["fact_key"] != "phone"])
        page = '<!-- FACT:json:org-about --><script type="application/ld+json">{"telephone":"old"}</script><!-- /FACT -->'
        self.assertNotIn("old", bf.render_text(page, V, True))

    def test_idempotent(self):
        V = self.V()
        t = "<!-- FACT:phone -->x<!-- /FACT --> <!-- FACT:tpl:about-og-desc --><!-- /FACT -->"
        once = bf.render_text(t, V, True)
        self.assertEqual(once, bf.render_text(once, V, True))

    def test_hours_parse(self):
        self.assertEqual(bf.parse_hours("週一至六 10:00-18:00"),
                         (["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"], "10:00", "18:00"))
        self.assertIsNone(bf.parse_hours("隨時"))

    def test_banned_scan_and_lint(self):
        self.assertTrue(bf.banned_scan("index.html", "48 小時冷鏈"))
        self.assertFalse(bf.banned_scan("index.html", "24-48 小時內食用; transparent 70%"))
        self.assertTrue(bf.lint_markers("index.html", "<!-- FACT:phone -->x"))
        self.assertTrue(bf.lint_markers("index.html", "<!-- FACT:phone --><!-- FACT:address -->x<!-- /FACT --><!-- /FACT -->"))


class Cli(unittest.TestCase):
    """Copy the real pages into a temp dir; no network (facts come from --facts-json)."""
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        for n in bf.PAGES:
            shutil.copy(os.path.join(REPO, n), self.tmp)
        self.facts = os.path.join(self.tmp, "facts.json")
        json.dump(BASE, open(self.facts, "w", encoding="utf-8"), ensure_ascii=False)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def cli(self, *a, facts=None):
        return subprocess.run([sys.executable, SCRIPT, "--root", self.tmp, "--facts-json", facts or self.facts, *a],
                              capture_output=True, text=True)

    def read(self, n):
        return open(os.path.join(self.tmp, n), encoding="utf-8").read()

    def test_write_then_check_then_drift_then_follow(self):
        self.assertEqual(self.cli("--write").returncode, 0)
        self.assertEqual(self.cli("--check").returncode, 0)
        # hand edit of a marked spot -> drift
        p = os.path.join(self.tmp, "about.html")
        s = self.read("about.html").replace("<!-- FACT:hours -->週一至六 10:00-18:00<!-- /FACT -->",
                                            "<!-- FACT:hours -->天天營業<!-- /FACT -->")
        open(p, "w", encoding="utf-8").write(s)
        self.assertEqual(self.cli("--check").returncode, 1)
        self.assertEqual(self.cli("--write").returncode, 0)
        self.assertEqual(self.cli("--check").returncode, 0)
        # change one value -> every page follows
        rows = [r for r in BASE if r["fact_key"] != "arrival_days"] + [row("arrival_days", "每週一、週四空運到貨")]
        alt = os.path.join(self.tmp, "alt.json")
        json.dump(rows, open(alt, "w", encoding="utf-8"), ensure_ascii=False)
        self.assertEqual(self.cli("--check", facts=alt).returncode, 1)
        self.assertEqual(self.cli("--write", facts=alt).returncode, 0)
        for n in ("index.html", "about.html", "faq.html", "llms.txt"):
            t = self.read(n)
            self.assertIn("每週一、週四空運到貨", t, n)
            self.assertNotIn("每週日、週二、週五空運到貨", t, n)
        self.assertIn("2×", self.read("index.html"))              # derived count follows too
        self.assertIn("每週一、週四空運到貨", json.load(open(os.path.join(self.tmp, "data", "brand-facts.json")))["facts"]["arrivalDays"]["value"])


if __name__ == "__main__":
    unittest.main()

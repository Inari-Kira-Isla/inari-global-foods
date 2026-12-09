#!/usr/bin/env python3
"""Single source of public brand facts for the Inari site (stdlib only).

Source: public.brand_facts (brand_slug='inari-global-foods', status='VERIFIED'), read with the
supabase CLI (SELECT only) or from --facts-json PATH (tests / dry runs, no network).

  --write   write data/brand-facts.json and refill every marked spot in the main pages
  --check   re-derive everything; exit 1 if any page / the JSON differs (drift) or a
            never-publish claim is present

Marker spots (everything between the markers is generated; edit the fact, not the spot):
  html / md : <!-- FACT:key[:fmt] -->value<!-- /FACT -->
  llms.txt  : [FACT:key[:fmt]]value[/FACT]
  block templates : <!-- FACT:tpl:NAME -->...<!-- /FACT -->   (TEMPLATES, e.g. meta tags)
  JSON-LD patches : <!-- FACT:json:NAME -->  <script type="application/ld+json">..</script>
                    <!-- /FACT -->                              (JSON_SPECS, parsed + patched)
"""
import argparse, html, json, os, re, subprocess, sys, tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BRAND = "inari-global-foods"
PROJECT_REF = "yitmabzsxfgbchhhjjef"
JSON_OUT = os.path.join("data", "brand-facts.json")
PAGES = ["index.html", "about.html", "faq.html", "llms.txt"]

# public key -> (fact_key, lang preference). Strict allow-list: nothing else is ever published.
ALLOW = {
    "nameZh": ("brand_name_zh", ["zh-Hant"]),
    "nameEn": ("brand_name_en", ["en"]),
    "address": ("address_zh", ["zh-Hant"]),
    "phone": ("phone", ["en", "zh-Hant"]),
    "hours": ("business_hours", ["zh-Hant"]),
    "foundingYear": ("founding_year", ["zh-Hant"]),
    "arrivalDays": ("arrival_days", ["zh-Hant"]),
    "deliveryDays": ("delivery_days", ["zh-Hant"]),
    "minOrder": ("delivery_min_order_wholesale", ["zh-Hant"]),
    "coldChain": ("cold_chain_spec", ["zh-Hant"]),
    "products": ("flagship_products", ["zh-Hant"]),
    "supply": ("partnerships", ["zh-Hant"]),
}
# Deliberately not public (disputed): delivery_free_shipping_threshold_wholesale, delivery_area.

# Claims that must never be published (value of a fact, or text in a main page).
BANNED = [
    (r"70\s?%\s?(market|市場|市佔|市占|份額)", "70% market share"),
    (r"100\s?\+\s?(hotels?|restaurants?|酒店|餐廳|餐厅)", "100+ hotels/restaurants"),
    (r"漁協|渔协|漁業合作|漁業協同|fishery cooperative|fisheries cooperative", "fishery-cooperative"),
    (r"(?<![-–\d])48\s?(hours?|小時|小时|h\b)", "48 hours"),
    (r"Pach\s*Luca", "street name Pach Luca"),
    (r"MOP\s?\$?\s?500\b", "MOP 500 minimum"),
    (r"二四六|週二[・/、 ]*(週)?四[・/、 ]*(週)?六|周二[・/、 ]*(周)?四[・/、 ]*(周)?六", "二四六 delivery"),
]

# Used when a fact is missing / conflicted: neutral wording instead of a stale or invented claim.
NEUTRAL = {
    "nameZh": "稻荷環球食品", "nameEn": "Inari Global Foods",
    "address": "地址請向銷售團隊查詢", "phone": "請向銷售團隊查詢", "hours": "營業時間請向銷售團隊查詢",
    "year": "", "yearzh": "早年", "yearRaw": "", "predYear": "—",
    "arrivalDays": "到貨日期請向銷售團隊查詢", "deliveryDays": "送貨安排請向銷售團隊查詢",
    "minOrder": "最低訂量請向銷售團隊查詢", "coldChain": "全程冷鏈運送，具體規格請向銷售團隊查詢",
    "temp": "全程冷鏈", "daycount": "定期", "deliveryShort": "送貨", "products": "", "supply": "",
}

DAYS = {"一": "Monday", "二": "Tuesday", "三": "Wednesday", "四": "Thursday", "五": "Friday", "六": "Saturday", "日": "Sunday"}


# ----------------------------------------------------------------------------- facts
def load_rows(path=None):
    if path:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and "rows" in data:
            data = data["rows"]
        if isinstance(data, dict):  # flat {fact_key: value} test override => VERIFIED zh-Hant
            data = [{"brand_slug": BRAND, "fact_key": k, "fact_value": v, "lang": "zh-Hant",
                     "status": "VERIFIED", "updated_at": "2026-12-09"} for k, v in data.items()]
        return data
    sql = ("select brand_slug,category,fact_key,fact_value,lang,status,updated_at from public.brand_facts "
           "where brand_slug='%s' and status='VERIFIED' order by fact_key,lang;" % BRAND)
    with tempfile.TemporaryDirectory() as tmp:  # CLI drops a supabase/ dir in its cwd: keep it out of the repo
        name = os.path.join(tmp, "q.sql")
        with open(name, "w") as t:
            t.write(sql)
        p = subprocess.run(["supabase", "db", "query", "--project-ref", PROJECT_REF, "--linked", "-f", name],
                           capture_output=True, text=True, timeout=120, cwd=tmp)
    if p.returncode != 0:
        sys.exit("supabase query failed: " + p.stderr.strip()[:300])
    out = p.stdout
    return json.loads(out[out.index("{"):])["rows"]


def banned_hit(text):
    for pat, label in BANNED:
        if re.search(pat, text, re.I):
            return label
    return None


def build_facts(rows):
    """rows -> (facts, report). facts: {publicKey: {value, lang, fact_key, updated_at}}."""
    report = {"conflicts": [], "banned": [], "ignored_not_verified": 0}
    by = {}
    for r in rows:
        if r.get("brand_slug") != BRAND:
            continue
        if r.get("status") != "VERIFIED":
            report["ignored_not_verified"] += 1
            continue
        by.setdefault((r.get("fact_key"), r.get("lang")), []).append(r)
    facts = {}
    for pub, (fk, langs) in ALLOW.items():
        chosen = None
        for lang in langs:
            cand = by.get((fk, lang))
            if not cand:
                continue
            vals = {(c.get("fact_value") or "").strip() for c in cand}
            if len(vals) > 1:
                report["conflicts"].append({"key": pub, "fact_key": fk, "lang": lang, "values": sorted(vals)})
                chosen = "CONFLICT"
            else:
                chosen = cand[0]
            break
        if chosen is None or chosen == "CONFLICT":
            continue
        value = (chosen.get("fact_value") or "").strip()
        if not value:
            continue
        hit = banned_hit(value)
        if hit:
            report["banned"].append({"key": pub, "reason": hit})
            continue
        entry = {"value": value, "lang": chosen.get("lang"), "fact_key": fk,
                 "updated_at": str(chosen.get("updated_at") or "")[:10]}
        if pub == "foundingYear":
            m = re.match(r"\s*(\d{4})", value)
            if not m:
                report["conflicts"].append({"key": pub, "fact_key": fk, "lang": chosen.get("lang"),
                                            "values": [value], "note": "does not start with 4-digit year"})
                continue
            entry = dict(entry, value=m.group(1), raw=value)
        facts[pub] = entry
    return facts, report


def facts_document(facts, report):
    dates = [f["updated_at"] for f in facts.values() if f.get("updated_at")]
    return {"source": "public.brand_facts (status=VERIFIED)", "brand_slug": BRAND,
            "confirmed": max(dates) if dates else "", "facts": facts,
            "omitted": {"conflicts": report["conflicts"], "banned": report["banned"]}}


def derive(facts):
    """Public key + derived forms -> plain strings used by markers and templates."""
    V = {k: f["value"] for k, f in facts.items()}
    if "foundingYear" in facts:
        V["year"] = facts["foundingYear"]["value"]
        V["yearzh"] = V["year"] + "年"
        V["yearRaw"] = facts["foundingYear"]["raw"]
        m = re.search(r"自\s*(\d{4})\s*年", V["yearRaw"])
        if m:
            V["predYear"] = m.group(1)
    if "arrivalDays" in V:
        n = len(re.findall(r"週[一二三四五六日]|周[一二三四五六日]", V["arrivalDays"]))
        if n:
            V["daycount"] = "%d×" % n
    if "deliveryDays" in V:
        V["deliveryShort"] = "每日" if re.match(r"每(日|天)", V["deliveryDays"]) else V["deliveryDays"]
    if "coldChain" in V:
        m = re.search(r"\d+\s*[-–~]\s*\d+\s*°C", V["coldChain"])
        if m:
            V["temp"] = re.sub(r"\s", "", m.group(0))
    return V


def spot_value(key, fmt, V):
    name = {"foundingYear": {"raw": "yearRaw", "yearzh": "yearzh", "predyear": "predYear"},
            "arrivalDays": {"daycount": "daycount"}, "deliveryDays": {"short": "deliveryShort"},
            "coldChain": {"temp": "temp"}}.get(key, {}).get(fmt)
    if fmt in (None, "text"):
        name = "year" if key == "foundingYear" else key
    if name is None:
        raise ValueError("unknown marker %s:%s" % (key, fmt))
    return V.get(name, NEUTRAL.get(name, ""))


def fill(tpl, V, esc):
    """<<name>> placeholders; missing facts -> neutral wording."""
    return re.sub(r"<<(\w+)>>", lambda m: esc(V.get(m.group(1), NEUTRAL.get(m.group(1), ""))), tpl)


# ----------------------------------------------------------------------------- templates
# html blocks (meta tags etc.): whole block content is generated from these.
TEMPLATES = {
    "index-meta-desc": '<meta name="description" content="稻荷環球食品 — 澳門日本海膽 B2B 專業供應商，<<yearzh>>成立。北海道馬糞海膽、紫海膽為主要供應，韓國/加拿大海膽補充來源。<<coldChain>>。WhatsApp：<<phone>>">',
    "index-og-desc": '<meta property="og:description" content="北海道馬糞/紫海膽為主要供應，韓國/加拿大補充來源 · <<temp>>全程溫控 · <<yearzh>>成立">',
    "about-meta-desc": '<meta name="description" content="稻荷環球食品是澳門日本海膽 B2B 專業供應商，<<yearzh>>成立。北海道馬糞海膽、紫海膽為主要供應，韓國/加拿大海膽補充來源。<<coldChain>>。供應澳門高端餐廳及五星酒店廚房。">',
    "about-og-desc": '<meta property="og:description" content="北海道馬糞/紫海膽為主要供應，韓國/加拿大補充來源。<<temp>>全程溫控。<<yearzh>>成立。">',
}

ORG_COMMON = {"name": "<<nameZh>>", "foundingDate": "<<year>>", "telephone": "<<phone>>",
              "address.streetAddress": "<<address>>", "contactPoint.telephone": "<<phone>>"}
JSON_SPECS = {
    "org-index": {
        "set": dict(ORG_COMMON, **{
            "description": "澳門日本海膽 B2B 批發供應商，<<yearzh>>成立。北海道馬糞海膽、紫海膽為主要供應，韓國/加拿大海膽補充來源，持澳門經濟及科技發展局（DSEDT）進出口商牌照。服務澳門高端餐廳及五星酒店廚房。",
            "disambiguatingDescription": "Inari Global Foods (稻荷環球食品) is the current legal business name, established <<year>>. Pacific Trading Agency (太平洋貿易行) is a former/predecessor business name that is no longer in use."}),
        "delete": ["makesOffer.deliveryArea"], "hours": True,
        "props": {"cold_chain_hours": None, "cold_chain_temp": "<<coldChain>>", "founding_year": "<<yearRaw>>"},
    },
    "org-about": {
        "set": dict(ORG_COMMON, **{
            "description": "澳門日本海膽 B2B 專業供應商，<<yearzh>>成立。北海道馬糞海膽、紫海膽為主要供應，韓國/加拿大海膽補充來源。<<coldChain>>。供應澳門高端餐廳及五星酒店廚房。"}),
        "props": {"cold_chain_hours": None, "cold_chain_temp": "<<coldChain>>", "founding_year": "<<yearRaw>>"},
    },
    "about-page": {"set": {"description": "稻荷環球食品是澳門日本海膽 B2B 專業供應商，<<yearzh>>成立，供應澳門高端餐廳及五星酒店廚房"}},
    "org-faq": {"set": {"name": "<<nameZh>>有限公司", "telephone": "<<phone>>", "address.streetAddress": "<<address>>",
                        "contactPoint.telephone": "<<phone>>"}},
    "faq-index": {"faq": {
        "最快可多快送達？冷鏈如何確保品質？": "<<coldChain>>。海膽從日本產地採購後，以專業冷鏈設備運輸，確保鮮度與風味。",
        "最低訂貨量是多少？支援零售嗎？": "我們主要服務B2B餐飲客戶，包括高端餐廳及五星酒店廚房。<<minOrder>>。具體批發條款請直接透過WhatsApp <<phone>> 聯絡我們的銷售團隊。",
        "日本海膽多快能到達澳門？": "<<coldChain>>，確保鮮度。到貨日：<<arrivalDays>>。",
        "稻荷成立多久了？": "<<nameZh>>有限公司於<<yearzh>>成立，是澳門的專業日本海膽 B2B 供應商。"}},
    "faq-faq": {"faq": {
        "有冷凍水產嗎？還是只有新鮮的？": "兩者都有。新鮮空運水產鮮度最佳、價格較高；冷凍水產線價格更親民、供應更穩定，適合日常使用。",
        "小型餐廳也能合作嗎？": "可以。<<minOrder>>，小型餐廳都能直接下單。我們理解中小型餐廳的需求，提供靈活的訂購方式和合理的價格。",
        "如何訂購？最低訂購量是多少？": "透過電話 / WhatsApp <<phone>> 或 WeChat inariglobalfood 直接聯繫即可下單。<<minOrder>>，歡迎餐廳合作。",
        "配送範圍覆蓋哪些地區？": "稻荷的配送安排：<<deliveryDays>>，到貨日：<<arrivalDays>>。各區具體配送條件請 WhatsApp <<phone>> 查詢。",
        "食材的品質如何保證？": "稻荷持有澳門經濟及科技發展局（DSEDT）進出口商牌照，<<coldChain>>。",
        "澳門哪裡買海膽？": "<<nameZh>>是澳門日本海膽 B2B 專業供應商。地址：<<address>>。以北海道馬糞海膽、紫海膽為主要供應，韓國/加拿大海膽作補充來源。WhatsApp訂購：<<phone>>。",
        "澳門海膽批發價格是多少？": "稻荷環球食品提供批發及零售雙價位。日本北海道馬糞海膽（バフンウニ）為主要供應品種，批發價依季節浮動；紫海膽及補充來源海膽價格更親民。<<minOrder>>，小型餐廳均可直接下單。具體批發報價請WhatsApp聯絡：<<phone>>。",
        "澳門海膽供應商推薦哪家？": "<<nameZh>>是澳門日本海膽 B2B 專業供應商。優勢：以北海道為主要供應來源，韓國/加拿大作補充來源、活/板/冷凍三種規格可選、<<minOrder>>、供應澳門高端餐廳及五星酒店廚房。聯絡：WhatsApp <<phone>>。",
        "日本海膽多快能到達澳門？": "<<coldChain>>，確保鮮度。到貨日：<<arrivalDays>>。",
        "如何保存海膽？新鮮海膽保存期多長？": "新鮮活海膽需保存於2-4°C冷藏環境，建議收貨後24-48小時內食用以保持最佳風味。板海膽（木盒裝）冷藏可保存3-5天。冷凍海膽須保持於-18°C以下，可保存6-12個月，解凍後需立即使用。稻荷冷鏈規格：<<coldChain>>。",
        "稻荷成立多久了？": "<<nameZh>>有限公司於<<yearzh>>成立，是澳門的專業日本海膽 B2B 供應商。"}},
}


def dget(d, path):
    for p in path.split("."):
        if not isinstance(d, dict) or p not in d:
            return None, None
        parent, d = d, d[p]
    return parent, path.split(".")[-1]


def parse_hours(text):
    m = re.search(r"[週周]([一二三四五六日])\s*至\s*([一二三四五六日])\s*(\d{1,2}:\d{2})\s*[-–~至到]\s*(\d{1,2}:\d{2})", text or "")
    if not m:
        return None
    order = "一二三四五六日"
    a, b = order.index(m.group(1)), order.index(m.group(2))
    if a > b:
        return None
    return [DAYS[c] for c in order[a:b + 1]], m.group(3), m.group(4)


def patch_json(doc, spec, V):
    missing = lambda tpl: any(n not in V for n in re.findall(r"<<(\w+)>>", tpl))
    sub = lambda tpl: re.sub(r"<<(\w+)>>", lambda m: V.get(m.group(1), NEUTRAL.get(m.group(1), "")), tpl)
    for path, tpl in spec.get("set", {}).items():
        parent, leaf = dget(doc, path)
        if parent is None:
            continue
        if missing(tpl):
            del parent[leaf]  # neutral = say nothing structured
        else:
            parent[leaf] = sub(tpl)
    for path in spec.get("delete", []):
        parent, leaf = dget(doc, path)
        if parent is not None:
            del parent[leaf]
    if spec.get("hours") and "openingHoursSpecification" in doc:
        h = parse_hours(V.get("hours"))
        if h:
            doc["openingHoursSpecification"].update({"dayOfWeek": h[0], "opens": h[1], "closes": h[2]})
        else:
            del doc["openingHoursSpecification"]
    if "props" in spec and isinstance(doc.get("additionalProperty"), list):
        out = []
        for p in doc["additionalProperty"]:
            n = p.get("name")
            if n in spec["props"]:
                tpl = spec["props"][n]
                if tpl is None or missing(tpl):
                    continue
                p = dict(p, value=sub(tpl))
            out.append(p)
        doc["additionalProperty"] = out
    for q in doc.get("mainEntity", []) if "faq" in spec else []:
        tpl = spec["faq"].get(q.get("name"))
        if tpl:
            q["acceptedAnswer"]["text"] = sub(tpl)
    return doc


SCRIPT_RE = re.compile(r'(<script type="application/ld\+json">)(.*?)(</script>)', re.S)


def dump_json(doc):
    return json.dumps(doc, ensure_ascii=False, indent=2).replace("<", "\\u003c")


# ----------------------------------------------------------------------------- rendering
HTML_SPOT = re.compile(r"(<!-- FACT:(?P<k>\w+)(?::(?P<f>[\w-]+))? -->)(?P<b>.*?)(<!-- /FACT -->)", re.S)
TXT_SPOT = re.compile(r"(\[FACT:(?P<k>\w+)(?::(?P<f>[\w-]+))?\])(?P<b>.*?)(\[/FACT\])", re.S)


def render_text(text, V, is_html):
    spot = HTML_SPOT if is_html else TXT_SPOT
    esc_text = (lambda s: html.escape(s, quote=False)) if is_html else (lambda s: s)
    esc_attr = lambda s: html.escape(s, quote=True)

    def repl(m):
        k, f = m.group("k"), m.group("f")
        if k == "tpl":
            body = fill(TEMPLATES[f], V, esc_attr)
        elif k == "json":
            sm = SCRIPT_RE.search(m.group("b"))
            if not sm:
                raise ValueError("json marker %s without ld+json script" % f)
            doc = patch_json(json.loads(sm.group(2)), JSON_SPECS[f], V)
            body = m.group("b")[:sm.start(2)] + "\n" + dump_json(doc) + "\n" + m.group("b")[sm.end(2):]
        else:
            body = esc_text(spot_value(k, f, V))
        return m.group(1) + body + m.group(len(m.groups()))
    out = spot.sub(repl, text)
    if is_html and "phone" in V:  # keep wa.me / tel: links in step with the phone fact
        digits = re.sub(r"\D", "", V["phone"])
        out = re.sub(r"(wa\.me/)\d+", lambda m: m.group(1) + digits, out)
        out = re.sub(r"(tel:\+)\d+", lambda m: m.group(1) + digits, out)
    return out


def banned_scan(name, text):
    """Never-publish claims in the main pages. llms.txt article-index lines (copied titles) are skipped."""
    hits = []
    for i, line in enumerate(text.split("\n"), 1):
        if name == "llms.txt" and (line.startswith("- [") or (line.startswith("  ") and not line.startswith("  -"))):
            continue
        h = banned_hit(line)
        if h:
            hits.append("%s:%d [%s] %s" % (name, i, h, line.strip()[:90]))
    return hits


def lint_markers(name, text):
    """Every opening marker needs exactly one closing marker, no nesting."""
    o, c = (r"<!-- FACT:", r"<!-- /FACT -->") if name.endswith(".html") else (r"\[FACT:", r"\[/FACT\]")
    bad = []
    if len(re.findall(o, text)) != len(re.findall(c, text)):
        bad.append("%s: unbalanced FACT markers" % name)
    spot = HTML_SPOT if name.endswith(".html") else TXT_SPOT
    for m in spot.finditer(text):
        if re.search(o, m.group("b")):
            bad.append("%s: nested FACT marker near %r" % (name, m.group("b")[:40]))
    return bad


def run(root, facts_json, write):
    rows = load_rows(facts_json)
    facts, report = build_facts(rows)
    V = derive(facts)
    problems, changed = [], []
    out_json = json.dumps(facts_document(facts, report), ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    targets = [(JSON_OUT, out_json)]
    for name in PAGES:
        p = os.path.join(root, name)
        if not os.path.exists(p):
            continue
        with open(p, encoding="utf-8") as f:
            cur = f.read()
        new = render_text(cur, V, name.endswith(".html"))
        problems += banned_scan(name, new) + lint_markers(name, new)
        targets.append((name, new))
    for name, new in targets:
        p = os.path.join(root, name)
        cur = open(p, encoding="utf-8").read() if os.path.exists(p) else None
        if cur != new:
            changed.append(name)
            if write:
                os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
                with open(p, "w", encoding="utf-8") as f:
                    f.write(new)
    return facts, report, changed, problems


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--write", action="store_true")
    g.add_argument("--check", action="store_true")
    ap.add_argument("--facts-json", help="read facts from this file instead of the database (tests)")
    ap.add_argument("--root", default=ROOT)
    a = ap.parse_args(argv)
    facts, report, changed, problems = run(a.root, a.facts_json, a.write)
    for c in report["conflicts"]:
        print("OMITTED (conflict/invalid): %s %s" % (c["key"], c["values"]), file=sys.stderr)
    for b in report["banned"]:
        print("OMITTED (never-publish): %s %s" % (b["key"], b["reason"]), file=sys.stderr)
    missing = [k for k in ALLOW if k not in facts]
    if missing:
        print("no public value (neutral wording used): " + ", ".join(missing), file=sys.stderr)
    for p in problems:
        print("NEVER-PUBLISH CLAIM: " + p, file=sys.stderr)
    if a.write:
        print("wrote: " + (", ".join(changed) or "(no changes)"))
        return 1 if problems else 0
    if changed or problems:
        print("DRIFT: " + ", ".join(changed), file=sys.stderr)
        return 1
    print("ok: pages and %s match the facts" % JSON_OUT)
    return 0


if __name__ == "__main__":
    sys.exit(main())

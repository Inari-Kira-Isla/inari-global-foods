#!/usr/bin/env python3
"""Single source of public brand facts for the Inari site (stdlib only).

Source: public.brand_facts (brand_slug='inari-global-foods', status='VERIFIED'), read with the
supabase CLI (SELECT only) or from --facts-json PATH (tests / dry runs, no network).

  --write          abort without touching anything unless every REQUIRED fact is present, then write
                   data/brand-facts.json and refill every marked spot (all files or none)
  --check          re-derive everything; exit 1 on drift, marker damage, or a never-publish claim
  --init-manifest  record the current marker set of each page in data/brand-facts-markers.json
                   (the expected marker set; any other marker layout fails --check/--write)

Marker spots (everything between the markers is generated; edit the fact, not the spot):
  html / md : <!-- FACT:key[:fmt] -->value<!-- /FACT -->
  llms.txt  : [FACT:key[:fmt]]value[/FACT]
  block templates : <!-- FACT:tpl:NAME -->...<!-- /FACT -->   (TEMPLATES, e.g. meta tags)
  JSON-LD patches : <!-- FACT:json:NAME --><script type="application/ld+json">..</script><!-- /FACT -->
"""
import argparse, collections, html, json, os, re, subprocess, sys, tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BRAND = "inari-global-foods"
PROJECT_REF = "yitmabzsxfgbchhhjjef"
JSON_OUT = os.path.join("data", "brand-facts.json")
MANIFEST = os.path.join("data", "brand-facts-markers.json")
PAGES = ["index.html", "about.html", "faq.html", "llms.txt", "uni.html", "wholesale-macau.html", "products.html",
         "luxury.html", "sashimi-grade.html", "akagai.html", "brand-graph.html", "sea-urchin-express-macau.html"]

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
    # optional: akagai-only arrival frequency; never to be read as the shop-wide schedule (arrivalDays)
    "akagaiFrequency": ("akagai_arrival_frequency", ["zh-Hant"]),
}
# Without all of these a --write would publish stale/neutral text over real facts: abort instead.
REQUIRED = ["nameZh", "address", "phone", "hours", "foundingYear", "arrivalDays", "deliveryDays",
            "minOrder", "coldChain", "supply"]
# Deliberately not public (disputed): delivery_free_shipping_threshold_wholesale, delivery_area.

# Claims that must never be published (a fact value, or the rendered text of a main page).
BANNED = [
    (r"70\s?%\s?(market|市場|市佔|市占|份額|share)|七成(市場|市佔|市占)", "70% market share"),
    (r"100\s?(\+|多|plus)\s?(間|家|個)?\s?(hotels?|restaurants?|酒店|餐廳|餐厅|飯店)", "100+ hotels/restaurants"),
    (r"漁協|渔协|漁業合作|渔业合作|漁業協同|fishery cooperative|fisheries cooperative", "fishery-cooperative"),
    (r"(?<![-–\d])48\s?-?\s?(hours?|小時|小时|h\b)", "48 hours"),
    (r"四十八\s?小[時时]", "48 hours (numerals)"),
    (r"Pach\s*Luca", "street name Pach Luca"),
    (r"MOP\s?\$?\s?500\b|500\s?(澳門元|蚊|元)\s?(起訂|最低)", "MOP 500 minimum"),
    (r"二四六|[週周]二[・/、 ]*([週周])?四[・/、 ]*([週周])?六|Tue(sday)?[ ,/&and]*Thu(rsday)?[ ,/&and]*Sat", "二四六 delivery"),
    (r"(下單|落單|訂購|抵港|到港|到貨|收貨)後\s?24\s?(小時|小时|hours?|h\b)|24\s?(小時|小时)\s?內\s?(送達|配送|到貨|送到|交付)|within\s+24\s?(hours?|h\b)",
     "delivery within 24 hours of order/arrival"),
]
# Explicit exceptions: copied titles/descriptions of existing articles in llms.txt (articles are out of scope
# and the index must match their real titles). Each entry = (page, substring of the exempt line).
EXCEPTIONS = [
    ("llms.txt", "日本產地直送的優勢：為什麼空運 48 小時是黃金標準"),
    ("llms.txt", "解析為何48小時空運是業界黃金標準"),
    ("llms.txt", "日本漁港直擊：從豐洲市場到你餐桌的 48 小時旅程"),
    ("llms.txt", "豐洲市場到澳門餐桌的 48 小時極速供應鏈"),
    ("llms.txt", "日本水產空運冷鏈：從築地到澳門的 48 小時"),
    ("llms.txt", "深度解析日本水產空運冷鏈：從築地到澳門的 48 小時"),
    ("llms.txt", "澳門日本海膽冷鏈直送48小時溯源指南"),
    ("llms.txt", "macao-sea-urchin-cold-chain-48h-guide"),
    ("llms.txt", "活龍蝦空運：24小時到澳門的冷鏈操作"),
    ("llms.txt", "活龍蝦空運：24小時到澳門"),
]

KNOWN_OTHER_NUMBERS = ("85328236428",)  # VERIFIED fax (fact_key fax), shown as 傳真 on products.html
SIMPLIFY = str.maketrans("門馬園", "门马园")

# Used when a derived form cannot be built: neutral wording instead of a stale or invented claim.
NEUTRAL = {"year": "", "yearzh": "早年", "yearRaw": "", "predYear": "—", "daycount": "定期",
           "deliveryShort": "定期", "temp": "全程冷鏈", "predclause": "", "predsentence": "", "predtimeline": "",
           "predstat": "",
           "route": "日本產地直採", "akagaiFreq": "定期", "akagaiFull": "定期空運，到港日請提前向稻荷確認",
           "akagaiNum": "定期", "akagaiCount": "—"}
RAW_HTML = {"predtimeline", "predstat"}  # fmts whose value is ready-made html (parts already escaped)

# ----------------------------------------------------------------------------- day-wording parser
ORDER = "一二三四五六日"
_PFX = r"(?:每?[週周]|星期|禮拜|逢[週周]?)"
_DAY = r"[一二三四五六日天]"
_RANGE = r"(?P<a>%s)?(?P<d1>%s)(?:至|到|-|~)(?P<b>%s)?(?P<d2>%s)" % (_PFX, _DAY, _PFX, _DAY)
_FILLER = ["空運", "到貨", "送貨", "配送", "出貨", "送達", "到港", "抵港", "定期", "每次"]


def _idx(c):
    return 7 if c == "天" else ORDER.index(c) + 1


def _parse_list(s):
    """'每週日、二、五' / '週一至五' / '週日、週二' -> set of 1..7, or None when not FULLY understood."""
    s = s.strip()
    if not s:
        return None
    parts = re.split(r"[、,/和及同與]", s)
    days, first = set(), True
    for p in parts:
        p = p.strip()
        m = re.fullmatch(_RANGE, p)
        if m:
            if first and not m.group("a"):
                return None
            a, b = _idx(m.group("d1")), _idx(m.group("d2"))
            if a > b:
                return None
            days |= set(range(a, b + 1))
        else:
            m = re.fullmatch(r"(?P<p>%s)?(?P<d>%s)" % (_PFX, _DAY), p)
            if not m or (first and not m.group("p")):
                return None
            days.add(_idx(m.group("d")))
        first = False
    return days


def parse_days(text):
    """Strict parse of a weekday expression. Returns frozenset(1..7) or None (never guesses)."""
    if not text:
        return None
    total, excl, seen = set(), set(), False
    for clause in re.split(r"[，;；]", text):
        c = clause.strip(" 。()（）")
        for w in _FILLER:
            c = c.replace(w, "")
        c = c.strip()
        if not c:
            continue
        if c.endswith("除外"):
            e = _parse_list(c[:-2])
            if e is None:
                return None
            excl |= e
        elif re.fullmatch(r"每日|每天|天天", c):
            total |= set(range(1, 8)); seen = True
        else:
            d = _parse_list(c)
            if d is None:
                return None
            total |= d; seen = True
    if not seen:
        return None
    out = total - excl
    return frozenset(out) if out else None


# ----------------------------------------------------------------------------- facts
class FactError(Exception):
    pass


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
        try:
            p = subprocess.run(["supabase", "db", "query", "--project-ref", PROJECT_REF, "--linked", "-f", name],
                               capture_output=True, text=True, timeout=120, cwd=tmp)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise FactError("supabase query could not run: %s" % e)
    if p.returncode != 0:
        raise FactError("supabase query failed: " + p.stderr.strip()[:300])
    try:
        return json.loads(p.stdout[p.stdout.index("{"):])["rows"]
    except (ValueError, KeyError) as e:
        raise FactError("supabase query returned unreadable output: %s" % e)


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
    """Public key + derived forms -> plain strings used by markers and templates.
    A derived form that cannot be built from a fully understood source is simply absent."""
    V = {k: f["value"] for k, f in facts.items()}
    if "foundingYear" in facts:
        V["year"] = facts["foundingYear"]["value"]
        V["yearzh"] = V["year"] + "年"
        V["yearRaw"] = facts["foundingYear"]["raw"]
        m = re.search(r"前身\s*「([^」]+)」\s*自\s*(\d{4})\s*年起", V["yearRaw"])
        if m:
            V["predName"], V["predYear"] = m.group(1), m.group(2)
            V["predclause"] = "（前身「%s」自%s年起經營）" % (m.group(1), m.group(2))
            V["predsentence"] = "前身「%s」自%s年起經營。" % (m.group(1), m.group(2))
            e = html.escape
            V["predtimeline"] = "<strong>%s 年：前身「%s」</strong>開始經營" % (e(V["predYear"]), e(V["predName"]))
            V["predstat"] = ('<div class="fact"><div class="fact-num">%s</div><div class="fact-label">前身「%s」起始經營年份</div></div>'
                             % (e(V["predYear"]), e(V["predName"])))
    if "arrivalDays" in V:
        d = parse_days(V["arrivalDays"])
        if d:
            V["daycount"] = "%d×" % len(d)
    if "deliveryDays" in V:
        d = parse_days(V["deliveryDays"])
        if d == frozenset(range(1, 8)):
            V["deliveryShort"] = "每日"
    if "supply" in V:  # route only = text before the first ； (the rest is a separate customer claim)
        r = V["supply"].split("；")[0].strip()
        if r:
            V["route"] = r
    if "akagaiFrequency" in V:  # only the leading "每週N次" part; the scope note stays out of page text
        main = V["akagaiFrequency"].split("——")[0].strip()
        m = re.match(r"(每[週周]([一二兩三四五六七\d]))次", main)
        if m:
            n = {"一": 1, "二": 2, "兩": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7}.get(m.group(2)) or int(m.group(2))
            V["akagaiFreq"] = m.group(1) + "次"
            V["akagaiFull"] = main
            V["akagaiNum"] = "每週 %d 次" % n
            V["akagaiCount"] = "%d×" % n
    if "coldChain" in V:
        m = re.search(r"\d+\s*[-–~]\s*\d+\s*°C", V["coldChain"])
        if m:
            V["temp"] = re.sub(r"\s", "", m.group(0))
    return V


_FMT = {"foundingYear": {"raw": "yearRaw", "yearzh": "yearzh", "year": "year", "predyear": "predYear",
                         "predclause": "predclause", "predsentence": "predsentence",
                         "predtimeline": "predtimeline", "predstat": "predstat"},
        "arrivalDays": {"daycount": "daycount"}, "deliveryDays": {"short": "deliveryShort"},
        "coldChain": {"temp": "temp"}, "supply": {"route": "route"},
        "akagaiFrequency": {"short": "akagaiFreq", "full": "akagaiFull", "num": "akagaiNum", "count": "akagaiCount"}}


def spot_value(key, fmt, V):
    if fmt in (None, "text"):
        name = "year" if key == "foundingYear" else key
    else:
        name = _FMT.get(key, {}).get(fmt)
    if name is None:
        raise FactError("unknown marker %s:%s" % (key, fmt))
    if name not in V and name not in NEUTRAL:
        raise FactError("no value for marker %s:%s" % (key, fmt))
    return V.get(name, NEUTRAL.get(name, "")), name in RAW_HTML


def fill(tpl, V, esc):
    """<<name>> placeholders (REQUIRED facts are always present when we get here)."""
    def one(m):
        n = m.group(1)
        if n not in V and n not in NEUTRAL:
            raise FactError("template needs missing fact %s" % n)
        return esc(V.get(n, NEUTRAL.get(n, "")))
    return re.sub(r"<<(\w+)>>", one, tpl)


# ----------------------------------------------------------------------------- templates
TEMPLATES = {
    "index-meta-desc": '<meta name="description" content="稻荷環球食品 — 澳門日本海膽 B2B 專業供應商，<<yearzh>>成立。北海道馬糞海膽、紫海膽為主要供應，韓國/加拿大海膽補充來源。<<coldChain>>。WhatsApp：<<phone>>">',
    "index-og-desc": '<meta property="og:description" content="北海道馬糞/紫海膽為主要供應，韓國/加拿大補充來源 · <<temp>>全程溫控 · <<yearzh>>成立">',
    "about-meta-desc": '<meta name="description" content="稻荷環球食品是澳門日本海膽 B2B 專業供應商，<<yearzh>>成立<<predclause>>。北海道馬糞海膽、紫海膽為主要供應，韓國/加拿大海膽補充來源。<<coldChain>>。供應澳門高端餐廳及五星酒店廚房。">',
    "about-og-desc": '<meta property="og:description" content="北海道馬糞/紫海膽為主要供應，韓國/加拿大補充來源。<<temp>>全程溫控。<<yearzh>>成立。">',
}

ORG_COMMON = {"name": "<<nameZh>>", "foundingDate": "<<year>>", "telephone": "<<phone>>",
              "address.streetAddress": "<<address>>", "contactPoint.telephone": "<<phone>>"}
_PROPS = {"cold_chain_hours": None, "cold_chain_temp": "<<coldChain>>", "founding_year": "<<yearRaw>>"}
JSON_SPECS = {
    "org-index": {
        "set": dict(ORG_COMMON, **{
            "description": "澳門日本海膽 B2B 批發供應商，<<yearzh>>成立。北海道馬糞海膽、紫海膽為主要供應，韓國/加拿大海膽補充來源，持澳門經濟及科技發展局（DSEDT）進出口商牌照。服務澳門高端餐廳及五星酒店廚房。",
            "disambiguatingDescription": "Inari Global Foods (稻荷環球食品) is the current legal business name, established <<year>>. Pacific Trading Agency (太平洋貿易行) is a former/predecessor business name that is no longer in use."}),
        "delete": ["makesOffer.deliveryArea"], "hours": True, "props": _PROPS,
    },
    "org-about": {
        "set": dict(ORG_COMMON, **{
            "description": "澳門日本海膽 B2B 專業供應商，<<yearzh>>成立。北海道馬糞海膽、紫海膽為主要供應，韓國/加拿大海膽補充來源。<<coldChain>>。供應澳門高端餐廳及五星酒店廚房。"}),
        "props": _PROPS,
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
        "澳門海膽批發價格是多少？": "稻荷環球食品提供批發價格。日本北海道馬糞海膽（バフンウニ）為主要供應品種，批發價依季節浮動；紫海膽及補充來源海膽價格更親民。<<minOrder>>，小型餐廳均可直接下單。具體批發報價請WhatsApp聯絡：<<phone>>。",
        "澳門海膽供應商推薦哪家？": "<<nameZh>>是澳門日本海膽 B2B 專業供應商。優勢：以北海道為主要供應來源，韓國/加拿大作補充來源、活/板/冷凍三種規格可選、<<minOrder>>、供應澳門高端餐廳及五星酒店廚房。聯絡：WhatsApp <<phone>>。",
        "日本海膽多快能到達澳門？": "<<coldChain>>，確保鮮度。到貨日：<<arrivalDays>>。",
        "如何保存海膽？新鮮海膽保存期多長？": "新鮮活海膽需保存於2-4°C冷藏環境，建議收貨後24-48小時內食用以保持最佳風味。板海膽（木盒裝）冷藏可保存3-5天。冷凍海膽須保持於-18°C以下，可保存6-12個月，解凍後需立即使用。稻荷冷鏈規格：<<coldChain>>。",
        "稻荷成立多久了？": "<<nameZh>>有限公司於<<yearzh>>成立，是澳門的專業日本海膽 B2B 供應商。"}},
}


_UNI_TXT = "新鮮活海膽需保存於2-4°C冷藏環境，建議收貨後24-48小時內食用以保持風味。板海膽（木盒裝）冷藏可保存3-5天。冷凍海膽須保持於-18°C以下，可保存6-12個月，解凍後需立即使用。"
JSON_SPECS.update({
    "akagai-product": {"set": {"description": "日本活赤貝，Anadara broughtonii，活體保溫箱空運，<<akagaiFreq>>直送澳門酒店及日式料理餐廳。握壽司、刺身及軍艦卷食材。"}},
    "akagai-faq": {"faq": {
        "澳門哪裡可以批發購買日本活赤貝（Akagai）？": "稻荷環球食品是澳門日本活赤貝的 B2B 批發供應商，赤貝<<akagaiFreq>>從日本產地空運活體直送澳門。供應對象為酒店、日式料理餐廳及 Omakase 壽司店。WhatsApp 查詢：<<phone>>，Email：inariglobal@gmail.com。",
        "稻荷活赤貝的最低訂購量是多少？如何下單？": "稻荷活赤貝 B2B <<minOrder>>。赤貝空運頻率：<<akagaiFull>>（僅限赤貝，並非全店到貨日），建議提前預訂以確保數量。下單方式：WhatsApp <<phone>> 或 Email inariglobal@gmail.com，稻荷將盡快回覆報價。"}},
    "uni-faq": {"faq": {
        "澳門海膽批發價格是多少？": "稻荷環球食品提供批發價格。日本北海道馬糞海膽（エゾバフンウニ）批發價依季節及產地有所浮動；北紫海膽及冷凍板海膽價格更親民。<<minOrder>>。具體批發報價請WhatsApp聯絡：<<phone>>。",
        "如何保存海膽？新鮮海膽保存期多長？": _UNI_TXT + "稻荷提供完整冷鏈配送，<<route>>，全程溫控（IoT溫度傳感器監控<<temp>>），確保抵達時新鮮。",
        "澳門海膽供應商推薦哪家？": "稻荷環球食品是澳門日本海膽 B2B 專業供應商。優勢包括：\n- 以北海道馬糞、北紫海膽為主要供應，韓國/加拿大海膽作補充來源\n- 活海膽、板海膽、冷凍海膽三種規格可選\n- <<minOrder>>\n- 供應澳門高端餐廳及五星酒店廚房\n聯絡方式：WhatsApp <<phone>>"}},
    "wholesale-faq": {"faq": {
        "日本海膽批發最低訂購量是多少？": "稻荷環球食品<<minOrder>>，中小型餐廳、壽司店、日式料理店均可直接以批發價下單。無論每週訂購1盒板海膽或大量採購活海膽，均可享受批發報價。具體訂購量與價格請WhatsApp聯絡：<<phone>>。",
        "稻荷環球食品的日本海膽如何配送到澳門？": "稻荷環球食品採用全程冷鏈空運配送，<<route>>，IoT溫度傳感器全程監控（<<temp>>）。定期日本空運班次，確保穩定供貨。"}},
    "wholesale-service": {"set": {"description": "稻荷環球食品提供澳門日本海膽批發採購服務，以北海道馬糞海膽、紫海膽為主要供應，韓國/加拿大海膽作補充來源，<<minOrder>>，空運直送。"}},
})
JSON_SPECS["faq-faq"]["faq"]["可以買到活的日本水產嗎？"] = "可以。稻荷供應活赤貝、活海膽等日本活水產。活水產<<route>>，全程冷鏈活養運輸，確保到貨時依然鮮活。"
TEMPLATES.update({
    "akagai-og-desc": '<meta property="og:description" content="日本活赤貝（Akagai）澳門 B2B 批發。日本產地直送，活水保溫箱，赤貝<<akagaiFreq>>空運直送酒店餐廳。">',
    "wholesale-meta-desc": '<meta name="description" content="稻荷環球食品澳門日本海膽批發，以北海道馬糞海膽、紫海膽為主要供應，韓國/加拿大海膽補充來源，<<minOrder>>，空運直送。廣東話/普通話/英語/日語報價。">',
    "wholesale-og-desc": '<meta property="og:description" content="北海道馬糞、紫海膽為主要供應，韓國/加拿大補充來源。空運直送，<<minOrder>>。">',
})


def _dparent(d, path, create=False):
    parts = path.split(".")
    for p in parts[:-1]:
        if not isinstance(d, dict):
            return None, None
        if p not in d:
            if not create:
                return None, None
            d[p] = {}
        d = d[p]
    return (d, parts[-1]) if isinstance(d, dict) else (None, None)


def parse_hours(text):
    m = re.search(r"[週周]([一二三四五六日])\s*至\s*([一二三四五六日])\s*(\d{1,2}:\d{2})\s*[-–~至到]\s*(\d{1,2}:\d{2})", text or "")
    if not m:
        return None
    a, b = ORDER.index(m.group(1)), ORDER.index(m.group(2))
    if a > b:
        return None
    names = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
    return names[a:b + 1], m.group(3), m.group(4)


def patch_json(doc, spec, V):
    sub = lambda tpl: fill(tpl, V, lambda s: s)
    for path, tpl in spec.get("set", {}).items():
        parent, leaf = _dparent(doc, path, create=True)
        if parent is not None:
            parent[leaf] = sub(tpl)
    for path in spec.get("delete", []):
        parent, leaf = _dparent(doc, path)
        if parent is not None:
            parent.pop(leaf, None)
    if spec.get("hours"):
        h = parse_hours(V.get("hours"))
        if not h:
            raise FactError("business_hours not understood: %r" % V.get("hours"))
        spec_d = doc.setdefault("openingHoursSpecification", {"@type": "OpeningHoursSpecification"})
        spec_d.update({"dayOfWeek": h[0], "opens": h[1], "closes": h[2]})
    if "props" in spec and isinstance(doc.get("additionalProperty"), list):
        out, have = [], set()
        for p in doc["additionalProperty"]:
            n = p.get("name")
            if n in spec["props"]:
                tpl = spec["props"][n]
                if tpl is None:
                    continue
                p = dict(p, value=sub(tpl))
                have.add(n)
            out.append(p)
        for n, tpl in spec["props"].items():  # a removed property returns
            if tpl is not None and n not in have:
                out.append({"@type": "PropertyValue", "name": n, "value": sub(tpl)})
        doc["additionalProperty"] = out
    if "faq" in spec:
        for q in doc.get("mainEntity", []):
            tpl = spec["faq"].get(q.get("name"))
            if tpl:
                q["acceptedAnswer"]["text"] = sub(tpl)
    return doc


SCRIPT_RE = re.compile(r'(<script type="application/ld\+json">)(.*?)(</script>)', re.S)


def dump_json(doc):
    return json.dumps(doc, ensure_ascii=False, indent=2).replace("<", "\\u003c")


# ----------------------------------------------------------------------------- markers
HTML_OPEN = re.compile(r"<!-- FACT:(\w+)(?::([\w-]+))? -->")
HTML_CLOSE = "<!-- /FACT -->"
TXT_OPEN = re.compile(r"\[FACT:(\w+)(?::([\w-]+))?\]")
TXT_CLOSE = "[/FACT]"


def tokens(name, text):
    is_html = name.endswith(".html")
    op, cl = (HTML_OPEN, HTML_CLOSE) if is_html else (TXT_OPEN, TXT_CLOSE)
    toks = [(m.start(), m.end(), "open", (m.group(1), m.group(2))) for m in op.finditer(text)]
    toks += [(m.start(), m.end(), "close", None) for m in re.finditer(re.escape(cl), text)]
    return sorted(toks)


def validate_markers(name, text, manifest):
    """Paired, not nested, unique tpl/json names, and exactly the expected marker set. Returns problems."""
    probs, toks, open_ = [], tokens(name, text), None
    seen = collections.Counter()
    for s, e, kind, info in toks:
        if kind == "open":
            if open_ is not None:
                probs.append("%s: marker %s opened inside another (lost/nested close) at char %d" % (name, open_[1], s))
            open_ = (s, "%s:%s" % info if info[1] else info[0])
            seen[open_[1]] += 1
        else:
            if open_ is None:
                probs.append("%s: closing marker without opening at char %d" % (name, s))
            open_ = None
    if open_ is not None:
        probs.append("%s: marker %s never closed" % (name, open_[1]))
    for k, n in seen.items():
        if k.startswith(("tpl:", "json:")) and n > 1:
            probs.append("%s: duplicated block marker %s" % (name, k))
    exp = manifest.get(name)
    if exp is None:
        probs.append("%s: no expected marker set in %s (run --init-manifest)" % (name, MANIFEST))
    elif dict(seen) != exp:
        diff = {k: (exp.get(k, 0), seen.get(k, 0)) for k in set(exp) | set(seen) if exp.get(k, 0) != seen.get(k, 0)}
        probs.append("%s: marker set differs from manifest (expected,found): %s" % (name, diff))
    return probs


def marker_counts(name, text):
    c = collections.Counter()
    for s, e, kind, info in tokens(name, text):
        if kind == "open":
            c["%s:%s" % info if info[1] else info[0]] += 1
    return dict(c)


def render_text(text, V, is_html):
    spot = re.compile(r"(<!-- FACT:(?P<k>\w+)(?::(?P<f>[\w-]+))? -->)(?P<b>.*?)(<!-- /FACT -->)" if is_html
                      else r"(\[FACT:(?P<k>\w+)(?::(?P<f>[\w-]+))?\])(?P<b>.*?)(\[/FACT\])", re.S)
    esc_text = (lambda s: html.escape(s, quote=False)) if is_html else (lambda s: s)
    esc_attr = lambda s: html.escape(s, quote=True)

    def repl(m):
        k, f = m.group("k"), m.group("f")
        if k == "tpl":
            if f not in TEMPLATES:
                raise FactError("unknown template %s" % f)
            body = fill(TEMPLATES[f], V, esc_attr)
        elif k == "json":
            if f not in JSON_SPECS:
                raise FactError("unknown json spec %s" % f)
            sm = SCRIPT_RE.search(m.group("b"))
            if not sm:
                raise FactError("json marker %s without ld+json script" % f)
            doc = patch_json(json.loads(sm.group(2)), JSON_SPECS[f], V)
            body = m.group("b")[:sm.start(2)] + "\n" + dump_json(doc) + "\n" + m.group("b")[sm.end(2):]
        else:
            val, raw = spot_value(k, f, V)
            body = val if raw else esc_text(val)
        return m.group(1) + body + m.group(len(m.groups()))
    out = spot.sub(repl, text)
    if is_html and "phone" in V:  # keep wa.me / tel: links in step with the phone fact
        digits = re.sub(r"\D", "", V["phone"])
        out = re.sub(r"(wa\.me/)\d+", lambda m: m.group(1) + digits, out)
        out = re.sub(r"(tel:\+)\d+", lambda m: m.group(1) + digits, out)
    return out


# ----------------------------------------------------------------------------- never-publish scan
def rendered_text(name, text):
    """What a reader (or crawler) sees: tags stripped, JSON-LD strings and meta/alt text included."""
    if not name.endswith(".html"):
        return [re.sub(r"\s+", " ", text)]
    t = re.sub(r"<!--.*?-->", " ", text, flags=re.S)
    extra = []
    for m in SCRIPT_RE.finditer(t):
        try:
            def walk(o):
                if isinstance(o, dict):
                    for v in o.values(): walk(v)
                elif isinstance(o, list):
                    for v in o: walk(v)
                elif isinstance(o, str):
                    extra.append(o)
            walk(json.loads(m.group(2)))
        except ValueError:
            extra.append(m.group(2))
    extra += [m.group(2) for m in re.finditer(r'\b(content|alt|title|aria-label)="([^"]*)"', t)]
    t = re.sub(r"<(script|style)\b.*?</\1>", " ", t, flags=re.S | re.I)
    views = []
    for glue in ("", " "):  # inline tags (48<span>HOURS</span>) and block tags
        v = html.unescape(re.sub(r"<[^>]+>", glue, t)) + " " + " ".join(html.unescape(x) for x in extra)
        views.append(re.sub(r"\s+", " ", v))
    return views


def banned_scan(name, text, V=None):
    if name == "llms.txt":
        keep = [l for l in text.split("\n") if not any(p == name and s in l for p, s in EXCEPTIONS)]
        text = "\n".join(keep)
    hits = []
    for view in rendered_text(name, text):
        for pat, label in BANNED:
            for m in re.finditer(pat, view, re.I):
                s = view[max(0, m.start() - 25):m.end() + 25]
                h = "%s [%s] ...%s..." % (name, label, s)
                if h not in hits:
                    hits.append(h)
        if V and "phone" in V:  # a stale phone / address variant elsewhere on a page is a contradiction
            want = re.sub(r"\D", "", V["phone"])
            for m in re.finditer(r"\+?853[\s-]?\d{4}[\s-]?\d{4}|\(853\)\s?\d{4}\s?\d{4}", view):
                if re.sub(r"\D", "", m.group(0)) not in (want,) + KNOWN_OTHER_NUMBERS:
                    hits.append("%s [stale phone] %s" % (name, m.group(0)))
        if V and "address" in V:
            rest = view.replace(V["address"], " ").replace(V["address"].translate(SIMPLIFY), " ")
            for m in re.finditer(r"新城市花[園园]", rest):
                hits.append("%s [address variant] ...%s..." % (name, rest[max(0, m.start() - 20):m.end() + 15]))
    if name.endswith(".html"):  # inline JS strings can render page text too (hero variants etc.)
        for sm in re.finditer(r"<script(?![^>]*ld\+json)[^>]*>(.*?)</script>", text, re.S | re.I):
            for pat, label in BANNED:
                for m in re.finditer(pat, sm.group(1), re.I):
                    hits.append("%s [%s, script] ...%s..." % (name, label, sm.group(1)[max(0, m.start() - 25):m.end() + 25]))
    return hits


# ----------------------------------------------------------------------------- run
def read(root, name):
    p = os.path.join(root, name)
    if not os.path.exists(p):
        raise FactError("missing page %s" % name)
    with open(p, encoding="utf-8") as f:
        return f.read()


def load_manifest(root):
    p = os.path.join(root, MANIFEST)
    if not os.path.exists(p):
        return {}
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def plan(root, facts_json):
    """Pure computation: returns (facts, report, outputs{name: new text}, problems). Raises FactError."""
    rows = load_rows(facts_json)
    if not rows:
        raise FactError("zero rows returned: refusing to continue")
    facts, report = build_facts(rows)
    missing = [k for k in REQUIRED if k not in facts]
    if missing:
        raise FactError("REQUIRED fact(s) missing/conflicted/invalid: %s (conflicts=%s banned=%s)"
                        % (", ".join(missing), report["conflicts"], report["banned"]))
    V = derive(facts)
    manifest, problems, outputs = load_manifest(root), [], {}
    for name in PAGES:
        cur = read(root, name)
        bad = validate_markers(name, cur, manifest)
        problems += bad
        if bad:
            continue
        new = render_text(cur, V, name.endswith(".html"))
        problems += banned_scan(name, new, V)
        outputs[name] = new
    outputs[JSON_OUT] = json.dumps(facts_document(facts, report), ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    return facts, report, outputs, problems


def commit_all(root, outputs):
    """All files or none: stage every file next to its target, then replace; roll back on any failure."""
    staged, backups, done = {}, {}, []
    try:
        for name, text in outputs.items():
            p = os.path.join(root, name)
            os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
            backups[name] = None
            if os.path.exists(p):
                with open(p, encoding="utf-8") as old:
                    backups[name] = old.read()
            fd, tmp = tempfile.mkstemp(dir=os.path.dirname(p) or ".", prefix=".facts-")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text)
            staged[name] = tmp
        for name, tmp in staged.items():
            os.replace(tmp, os.path.join(root, name))
            done.append(name)
    except Exception:
        for name in done:
            p = os.path.join(root, name)
            if backups[name] is None:
                os.unlink(p)
            else:
                with open(p, "w", encoding="utf-8") as f:
                    f.write(backups[name])
        raise
    finally:
        for tmp in staged.values():
            if os.path.exists(tmp):
                os.unlink(tmp)


def init_manifest(root):
    m = {name: marker_counts(name, read(root, name)) for name in PAGES}
    p = os.path.join(root, MANIFEST)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(m, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write("\n")
    return m


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--write", action="store_true")
    g.add_argument("--check", action="store_true")
    g.add_argument("--init-manifest", action="store_true")
    ap.add_argument("--facts-json", help="read facts from this file instead of the database (tests)")
    ap.add_argument("--root", default=ROOT)
    a = ap.parse_args(argv)
    if a.init_manifest:
        m = init_manifest(a.root)
        print("manifest written for: " + ", ".join("%s(%d)" % (k, sum(v.values())) for k, v in m.items()))
        return 0
    try:
        facts, report, outputs, problems = plan(a.root, a.facts_json)
    except FactError as e:
        print("ABORT (nothing written): %s" % e, file=sys.stderr)
        return 2
    for c in report["conflicts"]:
        print("OMITTED (conflict/invalid): %s %s" % (c["key"], c["values"]), file=sys.stderr)
    for b in report["banned"]:
        print("OMITTED (never-publish): %s %s" % (b["key"], b["reason"]), file=sys.stderr)
    for p in problems:
        print("PROBLEM: " + p, file=sys.stderr)
    changed = [n for n, t in outputs.items()
               if not os.path.exists(os.path.join(a.root, n)) or read(a.root, n) != t]
    if problems:
        print("ABORT (nothing written): %d problem(s)" % len(problems), file=sys.stderr)
        return 1
    if a.write:
        try:
            commit_all(a.root, outputs)
        except Exception as e:
            print("ABORT (rolled back): %s" % e, file=sys.stderr)
            return 2
        print("wrote: " + (", ".join(changed) or "(no changes)"))
        return 0
    if changed:
        print("DRIFT: " + ", ".join(changed), file=sys.stderr)
        return 1
    print("ok: pages and %s match the facts" % JSON_OUT)
    return 0


if __name__ == "__main__":
    sys.exit(main())

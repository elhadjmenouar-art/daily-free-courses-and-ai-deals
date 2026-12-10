import hashlib
import html
import json
import re
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime, parsedate_to_datetime
from pathlib import Path

SOURCE_FEED_URL = "https://honestvalueradar.com/index.xml"
SITE_HOST = "honestvalueradar.com"
SITE_INDEXNOW_KEY = "7f4c9a2e8b1d6f30a5e2c9d4b7a1e8f3"

HUB_BASE_URL = "https://deals.honestvalueradar.com"
HUB_HOST = "deals.honestvalueradar.com"
HUB_INDEXNOW_KEY = "8a3e1c9d4f2b7e60c1a8d5f3b9e2c4a1"
REPO_URL = "https://github.com/elhadjmenouar-art/daily-free-courses-and-ai-deals"

WEBSUB_HUB = "https://pubsubhubbub.appspot.com/"
INDEXNOW_ENDPOINT = "https://api.indexnow.org/indexnow"
USER_AGENT = "HonestValueRadar-GrowthEngine/1.1 (+https://honestvalueradar.com)"

STATE_PATH = Path("data/state.json")
DOCS_DIR = Path("docs")
FEEDS_DIR = DOCS_DIR / "feeds"

FOREIGN_TAG_RE = re.compile(
    r"^\s*[\[\(]\s*(?:nuevo|nueva|gratis|gratuit|gratuita|gratuito|ücretsiz|bedava|offerta|sconto|rabatt|kostenlos|darmowy|promo|oferta|descuento)\s*[\]\)]\s*[:\-–—]?\s*",
    re.IGNORECASE,
)
NON_ENGLISH_CHARS_RE = re.compile(r"[ğışçöüİĞŞÇÖÜłłąęśźżńŁĄĘŚŹŻŃñ¿¡]")
NON_ENGLISH_WORDS = {
    "gratis", "gratuito", "gratuita", "descuento", "cupon", "cupón",
    "oferta", "para", "con", "del", "las", "los", "una", "por",
    "ücretsiz", "indirim", "kupon", "fırsat", "bedava", "sconto",
    "offerta", "spedizione", "codice", "gratuit", "réduction",
    "livraison", "kostenlos", "rabatt", "gutschein", "darmowy",
    "rabat", "polska", "poland", "españa", "italia", "türkiye"
}
BLOCKED_RETAIL_WORDS = {"aliexpress", "temu", "shein", "free shipping"}

GAME_KEYWORDS = {
    "free game", "epic games", "steam", "gog", "prime gaming",
    "itch.io", "dlc", "giveaway", "pc game", "indie game", "ubisoft"
}
COURSE_KEYWORDS = {
    "course", "udemy", "coursera", "edx", "bootcamp", "certification",
    "certificate", "tutorial", "masterclass", "training", "programming",
    "python", "javascript", "web development", "data science", "cybersecurity"
}
AI_SAAS_KEYWORDS = {
    "ai", "gpt", "llm", "saas", "software", "lifetime deal", "developer",
    "api", "cloud", "hosting", "vpn", "productivity", "automation",
    "no-code", "nocode", "copilot", "claude", "gemini", "openai"
}


def clean_text(raw: str) -> str:
    if not raw:
        return ""
    text = html.unescape(raw)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def sanitize_offer_title(title: str) -> str:
    cleaned = clean_text(title)
    while True:
        updated = FOREIGN_TAG_RE.sub("", cleaned).strip()
        if updated == cleaned:
            break
        cleaned = updated
    return cleaned


def esc(value: str) -> str:
    return html.escape(str(value or ""), quote=True)


def load_state() -> dict:
    if STATE_PATH.exists():
        try:
            return json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {
        "offers": {},
        "notified_site_urls": [],
        "last_digest_hash": "",
        "last_run_utc": ""
    }


def save_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(
        json.dumps(state, indent=2, ensure_ascii=False),
        encoding="utf-8"
    )


def fetch_source_items() -> list[dict]:
    req = urllib.request.Request(SOURCE_FEED_URL, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=20) as resp:
        xml_bytes = resp.read()

    root = ET.fromstring(xml_bytes)
    items = []
    for elem in root.iter():
        tag_name = elem.tag.split("}")[-1].lower()
        if tag_name not in ("item", "entry"):
            continue

        title = ""
        link = ""
        desc = ""
        pub_date = ""

        for child in elem:
            ctag = child.tag.split("}")[-1].lower()
            if ctag == "title" and child.text:
                title = sanitize_offer_title(child.text)
            elif ctag == "link":
                href = child.attrib.get("href", "").strip()
                link = href if href else (child.text or "").strip()
            elif ctag in ("description", "summary", "content") and child.text:
                if not desc:
                    desc = clean_text(child.text)
            elif ctag in ("pubdate", "published", "updated") and child.text:
                if not pub_date:
                    pub_date = child.text.strip()

        if title and link.startswith(f"https://{SITE_HOST}/"):
            items.append({
                "title": title,
                "url": link,
                "description": desc[:260],
                "pub_date": pub_date
            })
    return items


def is_strict_english(title: str, desc: str) -> bool:
    combined = f"{title} {desc}".strip()
    if len(title) < 10:
        return False
    if NON_ENGLISH_CHARS_RE.search(combined):
        return False

    ascii_count = sum(1 for ch in combined if ord(ch) < 128)
    if (ascii_count / max(len(combined), 1)) < 0.94:
        return False

    lower_text = combined.lower()
    for blocked in BLOCKED_RETAIL_WORDS:
        if blocked in lower_text:
            return False

    tokens = set(re.findall(r"[a-z]+", lower_text))
    if tokens & NON_ENGLISH_WORDS:
        return False

    return True


def classify_and_score(title: str, desc: str) -> tuple[str | None, int]:
    lower_text = f"{title} {desc}".lower()
    tokens = set(re.findall(r"[a-z0-9\-]+", lower_text))
    has_free_signal = bool(
        re.search(r"\b(free|100%\s*off|giveaway)\b", lower_text)
    )

    category = None
    if any(k in lower_text for k in GAME_KEYWORDS) and has_free_signal:
        category = "games"
    elif any(k in lower_text for k in COURSE_KEYWORDS) and (
        has_free_signal or "coupon" in tokens or "discount" in tokens
    ):
        category = "courses"
    elif (tokens & AI_SAAS_KEYWORDS) or any(
        k in lower_text for k in ("lifetime deal", "no-code", "ai tool", "saas")
    ):
        category = "ai_saas"

    if not category:
        return None, 0

    score = 50
    if re.search(r"\b(100%\s*off|100%\s*free|free)\b", lower_text):
        score += 25
    if any(w in lower_text for w in ("limited time", "limited-time", "giveaway", "verified", "lifetime", "pro")):
        score += 15
    if category in ("courses", "games") or "ai" in tokens:
        score += 10

    return category, score


def is_link_alive(url: str) -> bool:
    for method in ("HEAD", "GET"):
        try:
            headers = {"User-Agent": USER_AGENT}
            if method == "GET":
                headers["Range"] = "bytes=0-512"
            req = urllib.request.Request(url, headers=headers, method=method)
            with urllib.request.urlopen(req, timeout=10) as resp:
                if 200 <= resp.status < 300:
                    return True
        except urllib.error.HTTPError as err:
            if err.code == 405 and method == "HEAD":
                continue
            return False
        except Exception:
            return False
    return False


def parse_timestamp(pub_date: str, fallback_iso: str) -> str:
    if pub_date:
        try:
            dt = parsedate_to_datetime(pub_date)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc).isoformat()
        except Exception:
            pass
    return fallback_iso


def update_offer_pool(state: dict, raw_items: list[dict], now_utc: datetime) -> list[dict]:
    offers_map: dict = state.get("offers", {})
    now_iso = now_utc.isoformat()
    cutoff = now_utc - timedelta(days=10)

    # Prune expired offers older than 10 days and sanitize stored titles
    pruned_map = {}
    for url, entry in offers_map.items():
        try:
            added_dt = datetime.fromisoformat(entry.get("added_at", now_iso))
            if added_dt >= cutoff:
                entry["title"] = sanitize_offer_title(entry.get("title", ""))
                pruned_map[url] = entry
        except Exception:
            pass
    offers_map = pruned_map

    # Re-verify existing top offers so 404 pages are removed immediately
    for url in list(offers_map.keys())[:25]:
        if not is_link_alive(url):
            print(f"[GUARD] Removed expired offer (404): {url}")
            offers_map.pop(url, None)

    # Evaluate new candidate items (max 25 checks per run)
    checked = 0
    for item in raw_items:
        url = item["url"]
        if url in offers_map:
            continue
        if checked >= 25:
            break
        clean_title = sanitize_offer_title(item["title"])
        if not is_strict_english(clean_title, item["description"]):
            continue
        category, score = classify_and_score(clean_title, item["description"])
        if not category or score < 60:
            continue

        checked += 1
        if not is_link_alive(url):
            continue

        offers_map[url] = {
            "title": clean_title,
            "url": url,
            "description": item["description"] or "Verified limited-time offer on HonestValueRadar.",
            "category": category,
            "score": score,
            "added_at": parse_timestamp(item["pub_date"], now_iso)
        }

    # Keep top 20 per category sorted by score and freshness
    final_offers = []
    trimmed_map = {}
    for cat in ("courses", "games", "ai_saas"):
        cat_list = [o for o in offers_map.values() if o["category"] == cat]
        cat_list.sort(key=lambda x: (x["score"], x["added_at"]), reverse=True)
        for o in cat_list[:20]:
            trimmed_map[o["url"]] = o
            final_offers.append(o)

    final_offers.sort(key=lambda x: (x["score"], x["added_at"]), reverse=True)
    state["offers"] = trimmed_map
    return final_offers


def build_track1_readme(offers: list[dict], now_utc: datetime) -> None:
    courses = [o for o in offers if o["category"] == "courses"]
    games = [o for o in offers if o["category"] == "games"]
    ai_saas = [o for o in offers if o["category"] == "ai_saas"]
    updated_str = now_utc.strftime("%Y-%m-%d %H:%M UTC")

    def render_section(heading: str, rows: list[dict]) -> str:
        lines = [f"## {heading}", ""]
        if not rows:
            lines.append("_No active verified deals in this category right now. Check back in a few hours._")
            lines.append("")
            return "\n".join(lines)
        for r in rows[:15]:
            badge = "100% FREE" if "free" in r["title"].lower() or "100%" in r["title"].lower() else "VERIFIED DEAL"
            lines.append(f"- **[{r['title']}]({r['url']})** `{badge}` — {r['description']}")
        lines.append("")
        return "\n".join(lines)

    content = "\n".join([
        "# Daily Free Courses, Free Games & Verified AI Deals",
        "",
        f"> **Auto-updated English Radar** • Last verified: `{updated_str}` • Active deals: **{len(offers)}**",
        "",
        f"Browse the live web hub: **[Evergreen Deals Hub]({HUB_BASE_URL}/)** | Source: **[HonestValueRadar.com](https://{SITE_HOST}/)**",
        "",
        "### Topic Directories",
        f"- **[100% Free Online Courses]({HUB_BASE_URL}/courses.html)** | **[Free Udemy Coupons]({HUB_BASE_URL}/free-udemy-courses.html)**",
        f"- **[Limited-Time Free Games]({HUB_BASE_URL}/games.html)** | **[Free Steam & Epic Games]({HUB_BASE_URL}/free-steam-epic-games.html)**",
        f"- **[AI & SaaS Deals]({HUB_BASE_URL}/ai-deals.html)** | **[Free AI Tools Directory]({HUB_BASE_URL}/free-ai-tools.html)**",
        "",
        "### Clean English RSS Feeds (Zero Non-English Noise)",
        f"- **All English Deals:** `{HUB_BASE_URL}/feeds/all-english.xml`",
        f"- **100% Free Courses:** `{HUB_BASE_URL}/feeds/free-courses.xml`",
        f"- **Limited-Time Free Games:** `{HUB_BASE_URL}/feeds/free-games.xml`",
        f"- **Verified AI & SaaS Deals:** `{HUB_BASE_URL}/feeds/ai-deals.xml`",
        "",
        "---",
        "",
        render_section("100% Free Courses & Certifications", courses),
        render_section("Limited-Time Free Games", games),
        render_section("Verified AI & SaaS Deals", ai_saas),
        "---",
        "",
        f"All links are automatically verified for HTTP 200 availability before publishing via [HonestValueRadar](https://{SITE_HOST}/)."
    ])
    Path("README.md").write_text(content + "\n", encoding="utf-8")


def render_html_page(
    filename: str,
    page_title: str,
    meta_desc: str,
    active_tab: str,
    offers: list[dict],
    now_utc: datetime
) -> None:
    canonical = f"{HUB_BASE_URL}/" if filename == "index.html" else f"{HUB_BASE_URL}/{filename}"
    updated_str = now_utc.strftime("%Y-%m-%d %H:%M UTC")

    json_ld_items = []
    for idx, o in enumerate(offers[:20], start=1):
        json_ld_items.append({
            "@type": "ListItem",
            "position": idx,
            "name": o["title"],
            "url": o["url"]
        })
    schema_json = json.dumps({
        "@context": "https://schema.org",
        "@type": "ItemList",
        "name": page_title,
        "description": meta_desc,
        "url": canonical,
        "numberOfItems": len(json_ld_items),
        "itemListElement": json_ld_items
    }, ensure_ascii=False)

    cards_html = []
    cat_labels = {
        "courses": "Free Course",
        "games": "Free Game",
        "ai_saas": "AI / SaaS Deal"
    }
    for o in offers:
        label = cat_labels.get(o["category"], "Verified Deal")
        cards_html.append(
            f'<article class="card">'
            f'<span class="badge">{esc(label)}</span>'
            f'<h2><a href="{esc(o["url"])}" target="_blank" rel="noopener">{esc(o["title"])}</a></h2>'
            f'<p>{esc(o["description"])}</p>'
            f'<a class="cta" href="{esc(o["url"])}" target="_blank" rel="noopener">Claim Deal on HonestValueRadar &rarr;</a>'
            f'</article>'
        )

    if not cards_html:
        cards_html.append('<p class="empty">No active offers in this category right now. Updated automatically every 6 hours.</p>')

    def nav_link(href: str, label: str, tab_id: str) -> str:
        cls = "active" if active_tab == tab_id else ""
        return f'<a class="{cls}" href="{href}">{label}</a>'

    html_doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{esc(page_title)} | HonestValueRadar Hub</title>
  <meta name="description" content="{esc(meta_desc)}">
  <link rel="canonical" href="{esc(canonical)}">
  <link rel="alternate" type="application/rss+xml" title="All English Deals RSS" href="{HUB_BASE_URL}/feeds/all-english.xml">
  <meta property="og:title" content="{esc(page_title)}">
  <meta property="og:description" content="{esc(meta_desc)}">
  <meta property="og:url" content="{esc(canonical)}">
  <meta property="og:type" content="website">
  <script type="application/ld+json">{schema_json}</script>
  <style>
    body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; margin: 0; background: #0f172a; color: #e2e8f0; line-height: 1.6; }}
    .wrap {{ max-width: 920px; margin: 0 auto; padding: 24px 16px 48px; }}
    header {{ border-bottom: 1px solid #1e293b; padding-bottom: 18px; margin-bottom: 22px; }}
    h1 {{ font-size: 1.65rem; margin: 0 0 8px; color: #f8fafc; }}
    .sub {{ color: #94a3b8; font-size: 0.95rem; margin: 0 0 14px; }}
    nav {{ display: flex; flex-wrap: wrap; gap: 8px; }}
    nav a {{ text-decoration: none; color: #cbd5e1; background: #1e293b; padding: 7px 13px; border-radius: 8px; font-size: 0.86rem; font-weight: 600; }}
    nav a.active, nav a:hover {{ background: #2563eb; color: #ffffff; }}
    .grid {{ display: grid; gap: 14px; }}
    .card {{ background: #1e293b; border: 1px solid #334155; border-radius: 12px; padding: 16px 18px; }}
    .badge {{ display: inline-block; background: #0f766e; color: #ccfbf1; font-size: 0.75rem; font-weight: 700; padding: 2px 9px; border-radius: 999px; margin-bottom: 8px; text-transform: uppercase; }}
    .card h2 {{ font-size: 1.12rem; margin: 0 0 8px; }}
    .card h2 a {{ color: #f8fafc; text-decoration: none; }}
    .card h2 a:hover {{ text-decoration: underline; }}
    .card p {{ margin: 0 0 12px; color: #cbd5e1; font-size: 0.94rem; }}
    .cta {{ display: inline-block; color: #60a5fa; font-weight: 600; font-size: 0.9rem; text-decoration: none; }}
    footer {{ margin-top: 32px; padding-top: 16px; border-top: 1px solid #1e293b; color: #64748b; font-size: 0.85rem; }}
    footer a {{ color: #93c5fd; }}
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <h1>{esc(page_title)}</h1>
      <p class="sub">{esc(meta_desc)} &bull; Last verified: {esc(updated_str)}</p>
      <nav>
        {nav_link("index.html", "All Verified Deals", "all")}
        {nav_link("courses.html", "100% Free Courses", "courses")}
        {nav_link("free-udemy-courses.html", "Free Udemy Coupons", "udemy")}
        {nav_link("games.html", "Free Games", "games")}
        {nav_link("free-steam-epic-games.html", "Steam &amp; Epic Freebies", "steam_epic")}
        {nav_link("ai-deals.html", "AI &amp; SaaS Deals", "ai")}
        {nav_link("free-ai-tools.html", "Free AI Tools", "ai_tools")}
        <a href="https://{SITE_HOST}/" target="_blank" rel="noopener">Main Radar &nearr;</a>
      </nav>
    </header>
    <main class="grid">
      {"".join(cards_html)}
    </main>
    <footer>
      Curated automatically from <a href="https://{SITE_HOST}/">HonestValueRadar.com</a> &bull;
      <a href="{HUB_BASE_URL}/feeds/all-english.xml">English RSS</a> &bull;
      <a href="{REPO_URL}">GitHub Source</a>
    </footer>
  </div>
</body>
</html>
"""
    (DOCS_DIR / filename).write_text(html_doc, encoding="utf-8")


def filter_prioritized(items: list[dict], keywords: tuple[str, ...]) -> list[dict]:
    matched = [
        o for o in items
        if any(k in f"{o['title']} {o['description']}".lower() for k in keywords)
    ]
    return matched if len(matched) >= 3 else items


def build_track2_evergreen_hub(offers: list[dict], now_utc: datetime) -> None:
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    courses = [o for o in offers if o["category"] == "courses"]
    games = [o for o in offers if o["category"] == "games"]
    ai_saas = [o for o in offers if o["category"] == "ai_saas"]

    udemy_courses = filter_prioritized(courses, ("udemy", "coupon", "certificate", "certification"))
    steam_epic_games = filter_prioritized(games, ("steam", "epic", "gog", "prime", "pc"))
    ai_tools = filter_prioritized(ai_saas, ("ai", "gpt", "llm", "copilot", "claude", "gemini", "openai", "automation"))

    render_html_page(
        "index.html",
        "Today's Verified Free Courses, Free Games & AI Deals",
        "Daily updated directory of 100% free online courses, limited-time free PC games, and verified AI & SaaS discounts.",
        "all",
        offers,
        now_utc
    )
    render_html_page(
        "courses.html",
        "100% Free Online Courses & Certifications Today",
        "Verified 100% off course coupons and free tech certifications updated every 6 hours.",
        "courses",
        courses,
        now_utc
    )
    render_html_page(
        "free-udemy-courses.html",
        "100% Free Udemy Courses & Verified Coupons Today",
        "Claim active 100% off Udemy course coupons in programming, cloud, cybersecurity, and AI updated every 6 hours.",
        "udemy",
        udemy_courses,
        now_utc
    )
    render_html_page(
        "games.html",
        "Limited-Time Free PC Games & Giveaways Today",
        "Active 100% free game giveaways across Steam, Epic Games, and GOG verified automatically.",
        "games",
        games,
        now_utc
    )
    render_html_page(
        "free-steam-epic-games.html",
        "Free Steam, Epic Games & GOG Giveaways Today",
        "Daily verified list of 100% free PC game giveaways, Steam keys, and Epic Games Store freebies.",
        "steam_epic",
        steam_epic_games,
        now_utc
    )
    render_html_page(
        "ai-deals.html",
        "Verified AI Tools & SaaS Discounts Today",
        "Curated discounts and free trials for AI tools, developer utilities, and SaaS platforms.",
        "ai",
        ai_saas,
        now_utc
    )
    render_html_page(
        "free-ai-tools.html",
        "Best Free AI Tools, Developer APIs & AI Deals Today",
        "Discover verified free AI tools, LLM utilities, automation software, and limited-time AI discounts.",
        "ai_tools",
        ai_tools,
        now_utc
    )

    (DOCS_DIR / "CNAME").write_text(f"{HUB_HOST}\n", encoding="utf-8")
    (DOCS_DIR / f"{HUB_INDEXNOW_KEY}.txt").write_text(HUB_INDEXNOW_KEY, encoding="utf-8")
    (DOCS_DIR / "robots.txt").write_text(
        f"User-agent: *\nAllow: /\nSitemap: {HUB_BASE_URL}/sitemap.xml\n",
        encoding="utf-8"
    )

    lastmod = now_utc.strftime("%Y-%m-%d")
    pages = [
        "",
        "courses.html",
        "free-udemy-courses.html",
        "games.html",
        "free-steam-epic-games.html",
        "ai-deals.html",
        "free-ai-tools.html",
    ]
    url_nodes = "".join(
        f"<url><loc>{HUB_BASE_URL}/{p}</loc><lastmod>{lastmod}</lastmod><changefreq>hourly</changefreq></url>"
        for p in pages
    )
    sitemap_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f"{url_nodes}</urlset>\n"
    )
    (DOCS_DIR / "sitemap.xml").write_text(sitemap_xml, encoding="utf-8")


def write_rss_feed(filename: str, feed_title: str, feed_desc: str, offers: list[dict], now_utc: datetime) -> str:
    FEEDS_DIR.mkdir(parents=True, exist_ok=True)
    self_url = f"{HUB_BASE_URL}/feeds/{filename}"
    build_date = format_datetime(now_utc)

    items_xml = []
    for o in offers[:25]:
        try:
            dt = datetime.fromisoformat(o["added_at"])
        except Exception:
            dt = now_utc
        pub_rfc = format_datetime(dt)
        items_xml.append(
            "<item>"
            f"<title>{esc(o['title'])}</title>"
            f"<link>{esc(o['url'])}</link>"
            f"<guid isPermaLink=\"true\">{esc(o['url'])}</guid>"
            f"<pubDate>{esc(pub_rfc)}</pubDate>"
            f"<description>{esc(o['description'])}</description>"
            "</item>"
        )

    rss_content = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom">\n'
        "<channel>\n"
        f"<title>{esc(feed_title)}</title>\n"
        f"<link>{HUB_BASE_URL}/</link>\n"
        f"<description>{esc(feed_desc)}</description>\n"
        "<language>en-us</language>\n"
        f"<lastBuildDate>{esc(build_date)}</lastBuildDate>\n"
        f'<atom:link href="{esc(self_url)}" rel="self" type="application/rss+xml" />\n'
        f'<atom:link href="{WEBSUB_HUB}" rel="hub" />\n'
        f"{''.join(items_xml)}\n"
        "</channel>\n"
        "</rss>\n"
    )
    (FEEDS_DIR / filename).write_text(rss_content, encoding="utf-8")
    return self_url


def build_track3_feeds_and_websub(offers: list[dict], now_utc: datetime, should_ping: bool) -> None:
    courses = [o for o in offers if o["category"] == "courses"]
    games = [o for o in offers if o["category"] == "games"]
    ai_saas = [o for o in offers if o["category"] == "ai_saas"]

    feed_urls = [
        write_rss_feed(
            "all-english.xml",
            "HonestValueRadar - All Verified English Deals",
            "Pure English feed of 100% free courses, limited-time free games, and AI deals.",
            offers,
            now_utc
        ),
        write_rss_feed(
            "free-courses.xml",
            "HonestValueRadar - 100% Free Courses (English)",
            "Verified 100% off online courses and certifications.",
            courses,
            now_utc
        ),
        write_rss_feed(
            "free-games.xml",
            "HonestValueRadar - Limited-Time Free Games (English)",
            "Verified 100% free game giveaways and DLCs.",
            games,
            now_utc
        ),
        write_rss_feed(
            "ai-deals.xml",
            "HonestValueRadar - Verified AI & SaaS Deals (English)",
            "Curated AI tool and SaaS software discounts.",
            ai_saas,
            now_utc
        ),
    ]

    if not should_ping:
        return

    for f_url in feed_urls:
        try:
            payload = urllib.parse.urlencode({
                "hub.mode": "publish",
                "hub.url": f_url
            }).encode("utf-8")
            req = urllib.request.Request(
                WEBSUB_HUB,
                data=payload,
                headers={
                    "Content-Type": "application/x-www-form-urlencoded",
                    "User-Agent": USER_AGENT
                },
                method="POST"
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                print(f"[TRACK 3 - WebSub] Pinged {f_url} -> HTTP {resp.status}")
        except Exception as exc:
            print(f"[TRACK 3 - WebSub] Non-fatal ping skip for {f_url}: {exc}")


def verify_key_file_live(key_url: str, expected_key: str) -> bool:
    try:
        req = urllib.request.Request(key_url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=10) as resp:
            body = resp.read().decode("utf-8", errors="ignore").strip()
            return resp.status == 200 and body == expected_key
    except Exception:
        return False


def submit_indexnow_batch(host: str, key: str, key_location: str, url_list: list[str]) -> bool:
    if not url_list:
        return False
    body = json.dumps({
        "host": host,
        "key": key,
        "keyLocation": key_location,
        "urlList": url_list[:25]
    }).encode("utf-8")
    req = urllib.request.Request(
        INDEXNOW_ENDPOINT,
        data=body,
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": USER_AGENT
        },
        method="POST"
    )
    with urllib.request.urlopen(req, timeout=12) as resp:
        print(f"[TRACK 4 - IndexNow] Submitted {len(url_list)} URLs for {host} -> HTTP {resp.status}")
        return resp.status in (200, 202)


def run_track4_indexnow(state: dict, offers: list[dict], hub_changed: bool) -> None:
    site_key_url = f"https://{SITE_HOST}/{SITE_INDEXNOW_KEY}.txt"
    notified = set(state.get("notified_site_urls", []))
    new_site_urls = [o["url"] for o in offers if o["url"] not in notified]

    if new_site_urls:
        if verify_key_file_live(site_key_url, SITE_INDEXNOW_KEY):
            try:
                if submit_indexnow_batch(SITE_HOST, SITE_INDEXNOW_KEY, site_key_url, new_site_urls):
                    notified.update(new_site_urls[:25])
                    state["notified_site_urls"] = list(notified)[-300:]
            except Exception as exc:
                print(f"[TRACK 4 - IndexNow Site] Non-fatal skip: {exc}")
        else:
            print("[TRACK 4 - IndexNow Site] Waiting for Hugo build to publish key file on main site.")

    if hub_changed:
        hub_key_url = f"{HUB_BASE_URL}/{HUB_INDEXNOW_KEY}.txt"
        if verify_key_file_live(hub_key_url, HUB_INDEXNOW_KEY):
            hub_urls = [
                f"{HUB_BASE_URL}/",
                f"{HUB_BASE_URL}/courses.html",
                f"{HUB_BASE_URL}/free-udemy-courses.html",
                f"{HUB_BASE_URL}/games.html",
                f"{HUB_BASE_URL}/free-steam-epic-games.html",
                f"{HUB_BASE_URL}/ai-deals.html",
                f"{HUB_BASE_URL}/free-ai-tools.html",
            ]
            try:
                submit_indexnow_batch(HUB_HOST, HUB_INDEXNOW_KEY, hub_key_url, hub_urls)
            except Exception as exc:
                print(f"[TRACK 4 - IndexNow Hub] Non-fatal skip: {exc}")


def main() -> None:
    now_utc = datetime.now(timezone.utc)
    state = load_state()

    try:
        raw_items = fetch_source_items()
        print(f"[FETCH] Loaded {len(raw_items)} items from source feed.")
    except Exception as exc:
        print(f"[FETCH] Source unavailable, keeping previous state safely: {exc}")
        return

    offers = update_offer_pool(state, raw_items, now_utc)
    digest_payload = json.dumps(
        {
            "version": "v2-keyword-hub",
            "hub": HUB_BASE_URL,
            "offers": [(o["url"], o["title"], o["score"]) for o in offers]
        },
        ensure_ascii=False
    )
    new_hash = hashlib.sha256(digest_payload.encode("utf-8")).hexdigest()
    has_changed = (
        (new_hash != state.get("last_digest_hash"))
        or (not Path("docs/free-udemy-courses.html").exists())
    )

    if not has_changed:
        print("[BRAIN] Zero-Spam Guard: No new English offers since last run. Skipping writes.")
        return

    try:
        build_track1_readme(offers, now_utc)
        print("[TRACK 1 - GitHub List] Updated README.md")
    except Exception as exc:
        print(f"[TRACK 1 - GitHub List] Error: {exc}")

    try:
        build_track2_evergreen_hub(offers, now_utc)
        print("[TRACK 2 - Evergreen Hub] Updated 7 SEO pages & sitemap")
    except Exception as exc:
        print(f"[TRACK 2 - Evergreen Hub] Error: {exc}")

    try:
        build_track3_feeds_and_websub(offers, now_utc, should_ping=True)
        print("[TRACK 3 - English RSS] Updated 4 clean English feeds")
    except Exception as exc:
        print(f"[TRACK 3 - English RSS] Error: {exc}")

    try:
        run_track4_indexnow(state, offers, hub_changed=True)
    except Exception as exc:
        print(f"[TRACK 4 - IndexNow] Error: {exc}")

    state["last_digest_hash"] = new_hash
    state["last_run_utc"] = now_utc.isoformat()
    save_state(state)
    print(f"[DONE] Cycle completed successfully with {len(offers)} active English offers.")


if __name__ == "__main__":
    main()

"""Daily scan of worldwide-remote job boards for MRE / telecom / utility design work.

Sources (public APIs/feeds, no login): Remotive, Remote OK, Jobicy, Himalayas, We Work Remotely.
Writes remote_title.txt and remote_body.txt only if something relevant was found.
"""
import re
import sys
import datetime as dt
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

import requests

HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; job-intel-remote/1.0)"}
import os
MAX_AGE_HOURS = int(os.environ.get("MAX_AGE_HOURS", "40"))  # daily run, small overlap
TIMEOUT = 30

# ---- what we look for ------------------------------------------------------
CORE_TERMS = [
    "make ready", "make-ready", "pole loading", "o-calc", "ocalc", "katapult",
    "osp design", "outside plant", "joint use", "pole attachment", "osp designer",
    "pole line", "spidacalc", "spida", "aerial design", "fiber design engineer",
]
SIDE_TERMS = [
    "data entry", "virtual assistant", "administrative assistant", "admin assistant",
    "it support", "help desk", "helpdesk", "customer support", "customer service",
    "customer care", "customer success", "support agent", "support specialist",
    "support representative", "support associate", "chat support", "email support",
    "live chat", "livechat", "content moderator", "moderator", "transcription",
    "transcriber", "proofreader", "proofreading", "back office", "order processing",
    "data quality", "document control", "office assistant",
    "executive assistant", "personal assistant", "coordinator",
]
# language requirements he cannot meet (he speaks English, Serbian, Macedonian)
LANG_WORDS = [
    "german", "spanish", "french", "italian", "dutch", "polish", "portuguese",
    "turkish", "czech", "arabic", "japanese", "korean", "russian", "ukrainian",
    "hindi", "norwegian", "swedish", "danish", "finnish", "hungarian", "romanian",
    "bulgarian", "greek", "hebrew", "chinese", "mandarin", "icelandic", "slovak",
    "bilingual", "multilingual", "trilingual", "m/w/d", "(w/m/d)",
    "georgian", "armenian", "azerbaijani", "kazakh", "uzbek", "thai", "vietnamese",
    "indonesian", "malay", "tagalog", "filipino", "bengali", "urdu", "persian", "farsi",
    "albanian", "lithuanian", "latvian", "estonian", "slovenian", "tamil", "telugu",
    "swahili", "amharic", "kurdish", "pashto", "mongolian", "nepali", "punjabi",
    "marathi", "gujarati", "afrikaans", "belarusian", "maltese", "irish", "welsh",
]
OK_LANGS = {"english", "serbian", "macedonian", "croatian", "bosnian", "montenegrin"}
LANG_REQ_RE = re.compile(
    r"(native|fluent|fluency|proficien\w*|advanced|c1|c2)\s+(level\s+)?(in\s+|of\s+)?(" +
    "|".join(w for w in LANG_WORDS if w.isalpha()) + r")\b", re.I)
# not easy / not what he wants for the easy-work bucket
SIDE_EXCLUDE = [
    "senior", "director", "head of", "vice president", " vp ", "lead ", "principal",
    "manager", "developer", "software", "devops", "programmer", "engineer",
    "sales", "business development", "account executive", "recruiter", "marketing",
    "sql", "database", "data analyst", "data engineer", "data scientist", "analytics",
    "business intelligence", "bi analyst", "etl", "python", "java", "javascript",
]
SCAM_TERMS = [
    "registration fee", "pay a fee", "training fee", "telegram", "whatsapp",
    "bank details", "purchase equipment", "wire transfer", "crypto wallet",
    "no experience needed earn", "earn up to $", "daily payout",
]
# he wants chat and email only, no live voice or video work
CALL_TERMS = [
    "phone support", "phone calls", "phone-based", "phone based", "by phone",
    "on the phone", "over the phone", "telephone", "inbound call", "outbound call",
    "cold call", "call center", "call centre", "contact center", "voice support",
    "handle calls", "answer calls", "take calls", "live calls", "video call",
    "video support", "screen shar", "screenshar", "zoom call", "voice channel",
]
STATS = {}
FETCHED, KEPT = {}, {}
# titles/tags containing these are dropped (AI-training gigs etc.)
BAD_TERMS = [
    "annotation", "annotator", "ai trainer", "ai training", "data labeling",
    "data labelling", "rater", "evaluator", "crowdsourc", "prompt writer",
]
# location text that counts as open to us
OK_LOC = ["worldwide", "anywhere", "global", "international", "all countries", "world wide"]
# location text that is unclear, shown separately for manual check
MAYBE_LOC = ["europe", "emea", "balkan", "serbia", "macedonia", "eu ", "cet", "european"]
# description text that kills a listing (US-only requirements)
US_ONLY_PATTERNS = [
    r"must (be|reside|live)[^.]{0,40}(united states|u\.s\.|\bus\b|usa)",
    r"(authorized|eligible|legally authorized) to work in the (united states|u\.s\.|us)\b",
    r"us (citizen|citizenship|work authorization)",
    r"u\.s\. (citizen|citizenship|work authorization)",
    r"must be (located|based) in the (united states|u\.s\.|us)\b",
    r"(usa|us|united states)[- ]only",
]

# US-only signals in title or text, even when the board says "Anywhere"
US_TITLE_RE = re.compile(
    r"(^|[^a-z])(us remote|us-remote|us based|us-based|u\.s\.|usa|united states|us only|us-only|"
    r"\(us\)|\(usa\)|us citizens?)([^a-z]|$)|^\s*us\s", re.I)
US_TEXT_SIGNS = [
    "high school diploma or ged", "or ged", " ged ", "veterans", "401(k)", "401k", "w-2", "w2 ",
    "us-based", "u.s.-based", "based in the us", "based in the united states",
    "must reside in the", "us time zones", "us timezone", "eastern time", "pacific time",
    "central time", "est hours", "cst hours", "pst hours",
]
# work that means speaking to people, even if the ad does not say "call"
VOICE_SIGNS = [
    "verbal communication", "ambient noise", "quiet workspace", "door that closes",
    "headset", "speak with", "speaking with", "talk to customers", "talking to customers",
]


def term_re(t):
    return re.compile(r"(?<![a-z0-9])" + re.escape(t) + r"(?![a-z0-9])")


CORE_RE = [term_re(t) for t in CORE_TERMS]
SIDE_RE = [term_re(t) for t in SIDE_TERMS]
US_RE = [re.compile(p, re.I) for p in US_ONLY_PATTERNS]


def strip_html(s):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s or "")).strip()


def parse_dt(v):
    if v in (None, ""):
        return None
    try:
        if isinstance(v, (int, float)):
            return dt.datetime.fromtimestamp(v, dt.timezone.utc)
        v = str(v).strip()
        if v.isdigit():
            return dt.datetime.fromtimestamp(int(v), dt.timezone.utc)
        try:
            d = dt.datetime.fromisoformat(v.replace(" ", "T", 1) if " " in v and "T" not in v else v)
        except ValueError:
            d = parsedate_to_datetime(v)
        if d.tzinfo is None:
            d = d.replace(tzinfo=dt.timezone.utc)
        return d
    except Exception:
        return None


def job(title, company, location, url, published, desc, tags, source):
    return {
        "title": (title or "").strip(),
        "company": (company or "").strip(),
        "location": (location or "").strip(),
        "url": (url or "").strip(),
        "published": parse_dt(published),
        "desc": desc or "",
        "tags": [str(t) for t in (tags or [])],
        "source": source,
    }


# ---- fetchers ---------------------------------------------------------------
def fetch_remotive():
    r = requests.get("https://remotive.com/api/remote-jobs", headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    return [job(j.get("title"), j.get("company_name"), j.get("candidate_required_location"),
                j.get("url"), j.get("publication_date"), j.get("description"),
                j.get("tags"), "Remotive") for j in r.json().get("jobs", [])]


def fetch_remotive_support():
    r = requests.get("https://remotive.com/api/remote-jobs?category=customer-support",
                     headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    return [job(j.get("title"), j.get("company_name"), j.get("candidate_required_location"),
                j.get("url"), j.get("publication_date"), j.get("description"),
                j.get("tags"), "Remotive") for j in r.json().get("jobs", [])]


def fetch_remoteok():
    r = requests.get("https://remoteok.com/api", headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    out = []
    for j in r.json():
        if not isinstance(j, dict) or not j.get("position"):
            continue  # first element is a legal notice
        out.append(job(j.get("position"), j.get("company"), j.get("location"),
                       j.get("url"), j.get("date") or j.get("epoch"), j.get("description"),
                       j.get("tags"), "Remote OK"))
    return out


def fetch_jobicy():
    r = requests.get("https://jobicy.com/api/v2/remote-jobs?count=100", headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    return [job(j.get("jobTitle"), j.get("companyName"), j.get("jobGeo"), j.get("url"),
                j.get("pubDate"), j.get("jobDescription") or j.get("jobExcerpt"),
                j.get("jobIndustry"), "Jobicy") for j in r.json().get("jobs", [])]


def fetch_himalayas():
    out = []
    for offset in range(0, 100, 20):
        r = requests.get(f"https://himalayas.app/jobs/api?limit=20&offset={offset}",
                         headers=HEADERS, timeout=TIMEOUT)
        r.raise_for_status()
        jobs = r.json().get("jobs", [])
        if not jobs:
            break
        for j in jobs:
            restr = j.get("locationRestrictions") or []
            loc = ", ".join(restr) if restr else "Worldwide"
            out.append(job(j.get("title"), j.get("companyName"), loc,
                           j.get("applicationLink") or j.get("guid"), j.get("pubDate"),
                           j.get("description") or j.get("excerpt"),
                           j.get("categories"), "Himalayas"))
    return out


def fetch_wwr():
    r = requests.get("https://weworkremotely.com/remote-jobs.rss", headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    root = ET.fromstring(r.content)
    out = []
    for it in root.iter("item"):
        raw_title = it.findtext("title") or ""
        company, _, title = raw_title.partition(": ")
        if not title:
            company, title = "", raw_title
        out.append(job(title, company, it.findtext("region") or "",
                       it.findtext("link"), it.findtext("pubDate"),
                       it.findtext("description"), [], "We Work Remotely"))
    return out


TARGET_TERMS = ["make ready", "pole loading", "pole attachment", "o-calc", "katapult",
                "joint use", "outside plant", "osp design", "spidacalc", "make-ready engineer"]


def fetch_targeted():
    """Keyword searches for MRE and utility/telecom design work on boards that support search."""
    import time
    out, calls, fails = [], 0, 0
    for term in TARGET_TERMS:
        for url, kind in (
            ("https://jobicy.com/api/v2/remote-jobs?count=50&tag=" + term.replace(" ", "+"), "jobicy"),
            ("https://himalayas.app/jobs/api/search?q=" + term.replace(" ", "+"), "himalayas"),
        ):
            calls += 1
            try:
                r = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
                r.raise_for_status()
                data = r.json().get("jobs", [])
                for j in data:
                    if kind == "jobicy":
                        out.append(job(j.get("jobTitle"), j.get("companyName"), j.get("jobGeo"),
                                       j.get("url"), j.get("pubDate"),
                                       j.get("jobDescription") or j.get("jobExcerpt"),
                                       j.get("jobIndustry"), "Jobicy search"))
                    else:
                        restr = j.get("locationRestrictions") or []
                        out.append(job(j.get("title"), j.get("companyName"),
                                       ", ".join(restr) if restr else "Worldwide",
                                       j.get("applicationLink") or j.get("guid"), j.get("pubDate"),
                                       j.get("description") or j.get("excerpt"),
                                       j.get("categories"), "Himalayas search"))
            except Exception:
                fails += 1
            time.sleep(2)
    print(f"targeted searches: {calls} calls, {fails} failed, {len(out)} results")
    return out


# ---- Macedonia / Skopje local boards ------------------------------------------
LOCAL_SEEN_FILE = "local_seen.json"
LOCAL_PAGES = [
    "https://kariera.mk/rabota-vo-skopje",
    "https://kariera.mk/rabota-vo-skopje?page=2",
    "https://kariera.mk/rabota-vo-skopje?page=3",
    "https://www.vrabotuvanje.com.mk/en/job-search?locations=%D0%A1%D0%BA%D0%BE%D0%BF%D1%98%D0%B5",
]
LOCAL_EXCLUDE = [
    "programer", "programmer", "developer", "software", "devops", "sql", "baza-na", "data-analy",
    "analiticar", "analitichar", "doktor", "medicinsk", "sestra", "lekar", "farmac", "stomatolog",
    "prodazen", "prodavac", "prodazno", "recruiter", "marketing", "rakovoditel", "direktor", "menadzer", "manager", "telefonska", "prodazh", "prodazb",
    "kelner", "sanker", "bravar", "vulkanizer", "magacioner", "vozac", "gotvach", "pica-majstor",
    "chistac", "ciscenje", "nemski", "german", "senior",
]
LOCAL_FIT = [
    "administrat", "asistent", "referent", "koordinator", "recepcion", "poddrska",
    "korisnick", "inzhener", "inzener", "engineer", "kontrolor", "sekretar", "support",
    "assistant", "office", "customer", "podatoci", "data-entry", "gis",
]


def fetch_local():
    from html import unescape as html_unescape
    from urllib.parse import urljoin
    out, fails = [], 0
    for page in LOCAL_PAGES:
        try:
            r = requests.get(page, headers=HEADERS, timeout=TIMEOUT)
            r.raise_for_status()
            html = r.text
        except Exception as e:
            fails += 1
            print("local fetch failed:", page, type(e).__name__, str(e)[:100])
            continue
        host = "kariera.mk" if "kariera" in page else "vrabotuvanje.com.mk"
        titles = {}
        for m in re.finditer(r'<a\b[^>]*href="([^"]*?/job/[^"#]+)"[^>]*>(.*?)</a>', html, re.S | re.I):
            url = urljoin(page, html_unescape(m.group(1))).split("?")[0]
            text = strip_html(m.group(2))
            good = len(text) > 3 and not any(w in text.lower() for w in ("погледни", "аплицирај", "view", "apply", "повеќе"))
            if url not in titles or (good and not titles[url]):
                titles[url] = text if good else ""
        for url, text in titles.items():
            slug = url.rstrip("/").rsplit("/", 1)[-1]
            out.append(job(text or slug.replace("-", " "), "", "Skopje", url, None, "", [slug], "Local: " + host))
    print(f"local pages: {len(LOCAL_PAGES)}, failed {fails}, links {len(out)}")
    return out


def classify_local(j):
    slug = " ".join(j["tags"]).lower()
    t = (j["title"] + " " + slug).lower()
    if any(x in t for x in LOCAL_EXCLUDE):
        STATS["local: not for him"] = STATS.get("local: not for him", 0) + 1
        return None
    if any(x in t for x in LOCAL_FIT):
        return ("local", "fit")
    return ("local", "other")


def load_local_seen():
    import json
    try:
        return set(json.load(open(LOCAL_SEEN_FILE, encoding="utf-8")))
    except Exception:
        return set()


def save_local_seen(seen):
    import json
    json.dump(sorted(seen)[-3000:], open(LOCAL_SEEN_FILE, "w", encoding="utf-8"))


REPORTED_FILE = "reported_urls.json"


def load_reported():
    import json
    try:
        return set(json.load(open(REPORTED_FILE, encoding="utf-8")))
    except Exception:
        return set()


def save_reported(urls):
    import json
    json.dump(sorted(urls)[-6000:], open(REPORTED_FILE, "w", encoding="utf-8"))


# ---- extra sources (best effort, every one logs its own result) ----------------
def fetch_workingnomads():
    r = requests.get("https://www.workingnomads.com/api/exposed_jobs/", headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    out = []
    for j in r.json():
        out.append(job(j.get("title"), j.get("company_name"), j.get("location") or "Worldwide",
                       j.get("url"), j.get("pub_date"), j.get("description"),
                       [j.get("category_name")] + (j.get("tags") or "").split(","),
                       "Working Nomads"))
    return out


WORKABLE_QUERIES = ["data entry", "virtual assistant", "administrative assistant", "chat support",
                    "email support", "customer support", "make ready", "pole loading",
                    "outside plant", "OSP design", "joint use", "O-Calc", "Katapult",
                    "pole attachment", "SPIDAcalc"]


def fetch_workable():
    import time
    out, fails = [], 0
    for q in WORKABLE_QUERIES:
        try:
            r = requests.get("https://jobs.workable.com/api/v1/jobs",
                             params={"query": q, "workplace": "remote"},
                             headers=HEADERS, timeout=TIMEOUT)
            r.raise_for_status()
            for j in r.json().get("jobs", []):
                loc = j.get("location") or {}
                if isinstance(loc, dict):
                    loc = ", ".join(x for x in (loc.get("city"), loc.get("subregion"),
                                                loc.get("countryName") or loc.get("country")) if x)
                co = j.get("company") or {}
                out.append(job(j.get("title"), co.get("title") if isinstance(co, dict) else co,
                               loc or "", j.get("url") or j.get("shortlink"),
                               j.get("created") or j.get("updated"), j.get("description"),
                               [], "Workable"))
        except Exception as e:
            fails += 1
            print("workable failed:", q, type(e).__name__, str(e)[:80])
        time.sleep(1)
    print(f"workable: {len(WORKABLE_QUERIES)} queries, {fails} failed, {len(out)} results")
    return out


def fetch_jobrack():
    from urllib.parse import urljoin
    from html import unescape
    base = "https://jobrack.eu"
    links = []
    for page in (base + "/jobs", base + "/", base + "/sitemap.xml"):
        try:
            r = requests.get(page, headers=HEADERS, timeout=TIMEOUT)
            r.raise_for_status()
        except Exception as e:
            print("jobrack page failed:", page, type(e).__name__, str(e)[:80])
            continue
        for m in re.findall(r'(?:href="|<loc>)([^"<>]*?/jobs/[a-z0-9][a-z0-9-]+)', r.text):
            u = urljoin(base, unescape(m)).split("?")[0]
            if u not in links:
                links.append(u)
    print("jobrack job links found:", len(links))
    out = []
    for u in links[:60]:
        try:
            r = requests.get(u, headers=HEADERS, timeout=TIMEOUT)
            r.raise_for_status()
        except Exception:
            continue
        h = r.text
        t = re.search(r"<h1[^>]*>(.*?)</h1>", h, re.S) or re.search(r"<title>(.*?)</title>", h, re.S)
        title = strip_html(unescape(t.group(1))) if t else u.rsplit("/", 1)[-1].replace("-", " ")
        text = strip_html(unescape(h))
        m = re.search(r"(?:Location|Locations|Countries|Country)\s*[:\-]?\s*([A-Z][^|]{3,160}?)(?:\s{2,}|Apply|Posted|Salary|$)", text)
        loc = m.group(1) if m else "Europe"
        if "closed" in title.lower() or "no longer accepting" in text.lower():
            continue
        out.append(job(title, "", loc, u, None, text[:6000], [], "Jobrack"))
    return out


# companies that may use a public ATS board; tried against Greenhouse, Lever, Ashby, Workable
ATS_COMPANIES = ["afterquery"]


def fetch_ats():
    out = []
    for c in ATS_COMPANIES:
        found = False
        tries = [
            ("greenhouse", f"https://boards-api.greenhouse.io/v1/boards/{c}/jobs?content=true"),
            ("lever", f"https://api.lever.co/v0/postings/{c}?mode=json"),
            ("ashby", f"https://api.ashbyhq.com/posting-api/job-board/{c}"),
            ("workable", f"https://apply.workable.com/api/v1/widget/accounts/{c}"),
        ]
        for kind, url in tries:
            try:
                r = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
                if r.status_code != 200:
                    continue
                d = r.json()
                if kind == "greenhouse":
                    for j in d.get("jobs", []):
                        out.append(job(j.get("title"), c, (j.get("location") or {}).get("name"),
                                       j.get("absolute_url"), j.get("updated_at"), j.get("content"),
                                       [], "ATS " + c))
                elif kind == "lever":
                    for j in d:
                        out.append(job(j.get("text"), c, (j.get("categories") or {}).get("location"),
                                       j.get("hostedUrl"), j.get("createdAt"),
                                       j.get("descriptionPlain"), [], "ATS " + c))
                elif kind == "ashby":
                    for j in d.get("jobs", []):
                        out.append(job(j.get("title"), c, j.get("location"), j.get("jobUrl"),
                                       j.get("publishedAt"), j.get("descriptionPlain"),
                                       [], "ATS " + c))
                else:
                    for j in d.get("jobs", []):
                        out.append(job(j.get("title"), c, j.get("country") or j.get("location"),
                                       j.get("url") or j.get("shortlink"), j.get("published_on"),
                                       j.get("description"), [], "ATS " + c))
                print(f"ats {c}: {kind} board found, {len(out)} jobs so far")
                found = True
                break
            except Exception:
                continue
        if not found:
            print(f"ats {c}: no public board found on greenhouse/lever/ashby/workable")
    return out



# ---- career pages of OSP / make-ready / pole loading firms ---------------------
# A firm that lists MRE / pole loading / OSP work right now has work: email it, even if
# the opening is for US employees. Pages that fail to load are only logged.
FIRM_PAGES = {
    "Draftech": "https://draftech.com/careers",
    "Fiber Construction Co": "https://fiberconstructioncompany.com/careers.html",
    "TEP Group": "https://tepgroup.net/careers/",
    "Engenuity Fiber": "https://www.engenuityfiber.com/career/osp-engineer-permit-specialist",
    "Orbital Engineering": "https://www.yayremote.com/companies/orbital-engineering-inc",
    "Bryler": "https://www.bryler.com/careers",
    "Trylon": "https://www.trylon.com/careers",
    "MobileMap": "https://mobilemap.llc/careers",
    "Valhalla Industries": "https://valhallaindustriesinc.com/careers/",
    "Celnet": "https://celnet.com/careers/",
    "TESINC": "https://www.tesinc.co/careers",
    "Thayer Wireless": "https://thayerwireless.com/careers/",
    "Essentia": "https://essentia-inc.com/careers/",
    "UNDC": "https://undc.com/careers/",
    "GDS Associates": "https://www.gdsassociates.com/careers/",
    "ISG": "https://www.isginc.com/careers",
    "Katapult Engineering": "https://www.katapultengineering.com/careers",
}
FIRM_ROLE_RE = re.compile(r"(osp|outside plant|fiber|fibre|pole|make[- ]?ready|joint use|aerial)"
                          r".{0,40}(design|engineer|analyst|specialist|technician|drafter|cad)"
                          r"|(design|engineer|analyst|drafter).{0,40}"
                          r"(osp|outside plant|pole|make[- ]?ready|joint use|aerial)", re.I)


def fetch_firms():
    from html import unescape
    from urllib.parse import urljoin
    out, ok, fails = [], 0, 0
    for name, page in FIRM_PAGES.items():
        try:
            r = requests.get(page, headers=HEADERS, timeout=TIMEOUT)
            r.raise_for_status()
            html = r.text
            ok += 1
        except Exception as e:
            fails += 1
            print("firm page failed:", name, type(e).__name__, str(e)[:60])
            continue
        found = {}
        for m in re.finditer(r'<a\b[^>]*href="([^"#]+)"[^>]*>(.*?)</a>', html, re.S | re.I):
            text = strip_html(unescape(m.group(2)))
            href = urljoin(page, unescape(m.group(1)))
            path = href.split("://", 1)[-1].split("/", 1)[-1].lower()
            if re.search(r"(^|/)(services?|platform|about|blog|industries|solutions|why-|resources|"
                         r"news|case-stud|products?|contact|login)", path):
                continue  # service / marketing pages, not openings
            if not re.search(r"(job|career|apply|position|opening|opportunit|posting|hiring|"
                             r"engineer|designer|analyst|drafter|technician)", path + " " + text.lower()):
                continue
            if 4 < len(text) < 140 and (hits(CORE_RE, text.lower()) or FIRM_ROLE_RE.search(text)):
                found[href] = text
        if not found:  # single posting pages or text-only career pages
            body = strip_html(unescape(html)).lower()
            if len(hits(CORE_RE, body)) >= 2 and re.search(r"(apply|position|responsibilit|qualification)", body):
                t = re.search(r"<title>(.*?)</title>", html, re.S | re.I)
                found[page] = strip_html(unescape(t.group(1))) if t else name
        for url, text in found.items():
            out.append(job(text, name, "check on page", url, None, "", [], "Firm: " + name))
    print(f"firm pages: {ok} loaded, {fails} failed, {len(out)} role links")
    return out


FETCHERS = [fetch_firms, fetch_remotive, fetch_remotive_support, fetch_remoteok, fetch_jobicy,
            fetch_wwr, fetch_targeted, fetch_workingnomads, fetch_workable,
            fetch_jobrack, fetch_ats]


# ---- filtering --------------------------------------------------------------
def loc_class(location):
    l = location.lower().strip()
    if any(x in l for x in OK_LOC):
        return "ok"
    if l == "":
        return "maybe"
    if any(x in l for x in MAYBE_LOC):
        return "eu"
    return "no"


def hits(regexes, text):
    return {r.pattern for r in regexes if r.search(text)}


def classify(j):
    head = f"{j['title']} {' '.join(j['tags'])}".lower()
    title = f" {j['title'].lower()} "
    desc = strip_html(j["desc"]).lower()

    def drop(reason):
        STATS[reason] = STATS.get(reason, 0) + 1
        return None

    if any(s in desc for s in SCAM_TERMS):
        return drop("scam signals")
    if any(x in f"{j['company']} {j['title']}".lower() for x in (
            "katapult group", "katapult financial", "community choice", "client success")):
        return drop("not our field (Katapult the lender)")
    is_core = bool(hits(CORE_RE, head)) and not any(w in title for w in (
        " sales ", "business development", "marketing", "recruiter", "account executive",
        "developer", "software", "programmer", "devops", "full stack", "full-stack",
        "backend", "back-end", "frontend", "front-end", "data scientist", "head of",
        "director", "vice president", "chief ", "sql", "database", "data analyst",
        "data engineer", "analytics", "lineman", "technician", "foreman"))
    # an MRE/PLA/OSP ad open only to US people still shows the firm has work: keep as a lead
    if any(r.search(desc) for r in US_RE):
        return ("lead", "signal") if is_core else drop("US-only text")
    loc = loc_class(j["location"])
    if loc == "no":
        return ("lead", "signal") if is_core else drop("location not open to him")
    if US_TITLE_RE.search(j["title"]) or any(x in desc for x in US_TEXT_SIGNS):
        return ("lead", "signal") if is_core else drop("US-only text")
    if any(b in head for b in BAD_TERMS):
        if loc not in ("ok", "eu"):
            return None
        if any(w in title for w in LANG_WORDS) or LANG_REQ_RE.search(desc):
            return drop("needs a language he lacks")
        m = re.search(r"(?:network|trainers?|contributor|annotator)\s*[-–:]\s*([a-z]+)", title.strip())
        if m and m.group(1) not in OK_LANGS and m.group(1) not in ("remote", "video", "audio",
                                                                  "text", "image", "data",
                                                                  "freelance", "contract"):
            return drop("needs a language he lacks")
        years = [int(n) for n in re.findall(r"(\d{1,2})\s*\+?\s*(?:years|yrs)", desc)]
        if years and max(years) >= 2:
            return drop("asks for 2+ years of experience")
        return ("ai", "ok")
    if hits(CORE_RE, head):
        if any(w in title for w in (" sales ", "business development", "marketing", "recruiter",
                                    "account executive", "account manager", "developer", "software",
                                    "programmer", "devops", "full stack", "full-stack", "backend",
                                    "back-end", "frontend", "front-end", "data scientist",
                                    " ux", "ux/", " ui ", "ui/", "product design", "graphic",
                                    "brand", "visual design", "web design", "creative",
                                    "illustrat", "animator", "head of", "director",
                                    "vice president", "chief ", "sql", "database",
                                    "data analyst", "data engineer", "analytics",
                                    "business intelligence")):
            return drop("senior / dev / sales title")
        return ("core", "ok" if loc == "ok" else "maybe")
    if hits(SIDE_RE, head) and loc in ("ok", "eu"):
        if any(w in title for w in LANG_WORDS) or LANG_REQ_RE.search(desc):
            return drop("needs a language he lacks")
        if any(w in title for w in SIDE_EXCLUDE):
            return drop("senior / dev / sales title")
        if any(c in title or c in desc for c in CALL_TERMS + VOICE_SIGNS):
            return drop("needs calls / video / screen sharing")
        years = [int(n) for n in re.findall(r"(\d{1,2})\s*\+?\s*(?:years|yrs)", desc)]
        if years and max(years) >= 2:
            return drop("asks for 2+ years of experience")
        return ("side", "ok")
    return None


def main():
    now = dt.datetime.now(dt.timezone.utc)
    cutoff = now - dt.timedelta(hours=MAX_AGE_HOURS)
    all_jobs, status = [], []
    for f in FETCHERS:
        try:
            got = f()
            all_jobs += got
            status.append(f"{f.__name__[6:]}: {len(got)}")
        except Exception as e:  # one broken source must not kill the run
            status.append(f"{f.__name__[6:]}: ERROR {type(e).__name__}")
    print("sources ->", ", ".join(status))

    local_seen = load_local_seen()
    reported = load_reported()
    new_local = set()
    seen, buckets = set(), {("core", "ok"): [], ("core", "maybe"): [], ("lead", "signal"): [],
                            ("firm", "page"): [], ("side", "ok"): [],
                            ("ai", "ok"): [], ("local", "fit"): [], ("local", "other"): []}
    for j in all_jobs:
        if not j["url"] or j["url"] in seen:
            continue
        if j["url"] in reported:
            continue  # already sent in an earlier run
        if j["source"].startswith("Firm"):
            seen.add(j["url"])
            buckets[("firm", "page")].append(j)
            continue
        if j["source"].startswith("Local"):
            if j["url"] in local_seen:
                continue
            c = classify_local(j)
            seen.add(j["url"])
            if c:
                buckets[c].append(j)
                new_local.add(j["url"])
            continue
        if j["published"] and j["published"] < cutoff:
            continue
        if not j["published"] and j["url"] in local_seen:
            continue  # undated ad already reported on an earlier day
        FETCHED[j["source"]] = FETCHED.get(j["source"], 0) + 1
        c = classify(j)
        if c in buckets:
            seen.add(j["url"])
            buckets[c].append(j)
            KEPT[j["source"]] = KEPT.get(j["source"], 0) + 1
            if not j["published"]:
                new_local.add(j["url"])

    total = sum(len(v) for v in buckets.values())
    print("matches:", total)
    print("filtered out:", STATS)

    def line(j):
        d = j["published"].strftime("%Y-%m-%d") if j["published"] else "?"
        loc = j["location"] or "n/a"
        return f"- **{j['title']}** | {j['company'] or 'n/a'} | {loc} | {j['source']} | {d}\n  {j['url']}"

    parts = []
    titles = {
        ("core", "ok"): "Engineering/design, open worldwide",
        ("core", "maybe"): "Engineering/design, location unclear (check manually)",
        ("lead", "signal"): "MRE / pole loading / OSP ads for US only: the firm has work, email the firm (outreach lead)",
        ("firm", "page"): "Firm career pages that mention MRE / pole loading / OSP right now (outreach lead)",
        ("side", "ok"): "Easy remote work (chat, email, admin, data entry), open to him",
        ("ai", "ok"): "AI training / annotation gigs, open to him (check pay and platform first)",
        ("local", "fit"): "Skopje / North Macedonia, office, admin, support, engineering (check on-site vs remote)",
        ("local", "other"): "Skopje / North Macedonia, other (shop, hospitality, production...)",
    }
    for key in [("core", "ok"), ("core", "maybe"), ("lead", "signal"), ("firm", "page"),
                ("side", "ok"), ("ai", "ok"), ("local", "fit"), ("local", "other")]:
        items = buckets[key][:12 if key == ("local", "other") else 25]
        if items:
            parts.append(f"## {titles[key]} ({len(buckets[key])})\n\n" + "\n".join(line(j) for j in items))
    parts.append("Sources: [Remotive](https://remotive.com), [Remote OK](https://remoteok.com), "
                 "[Jobicy](https://jobicy.com), "
                 "[We Work Remotely](https://weworkremotely.com), [Working Nomads](https://www.workingnomads.com), "
                 "[Workable](https://jobs.workable.com), [Jobrack](https://jobrack.eu)\n\n"
                 "Scan status: " + ", ".join(status) +
                 "\n\nPer source (new ads checked -> kept): " +
                 ", ".join(f"{k}: {FETCHED[k]}->{KEPT.get(k, 0)}" for k in sorted(FETCHED)) +
                 "\n\nFiltered out: " + (", ".join(f"{k}: {v}" for k, v in STATS.items()) or "nothing"))

    save_local_seen(local_seen | new_local)
    new_urls = {j["url"] for v in buckets.values() for j in v}
    save_reported(reported | new_urls)
    if total == 0:
        return 0
    with open("remote_title.txt", "w", encoding="utf-8") as f:
        f.write(f"Remote jobs {now.strftime('%Y-%m-%d %H:%M')} UTC: {total} new")
    with open("remote_body.txt", "w", encoding="utf-8") as f:
        f.write("\n\n".join(parts))
    return 0


if __name__ == "__main__":
    sys.exit(main())

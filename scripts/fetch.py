#!/usr/bin/env python3
"""Deal Tracker data fetcher.

Pulls free RSS feeds and the SEBI draft-offer-documents page, turns headlines
into structured deal records with simple rules, and writes JSON files that the
web app reads:

  data/deals.json   funding rounds and M&A
  data/ipos.json    IPO pipeline (DRHP -> SEBI nod -> open -> listed)
  data/reads.json   newsletter issues (The Daily Brief, tvsweekly)
  data/meta.json    last sync time, weekly stats, per-source status

Standard library only, so the GitHub Action needs no installs.
"""
import html
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
IST = timezone(timedelta(hours=5, minutes=30))
KEEP_DAYS = 180
INR_PER_USD = 88.0  # rough conversion so INR rounds can be filtered with USD ones
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/124.0 Safari/537.36 DealTracker/1.1")
PARSER_VERSION = 2


def gnews(q):
    return ("https://news.google.com/rss/search?q=" + urllib.parse.quote(q)
            + "&hl=en-IN&gl=IN&ceid=IN:en")


# id, display name, kind, url
SOURCES = [
    ("entrackr", "Entrackr", "news", "https://entrackr.com/rss"),
    ("inc42", "Inc42", "news", "https://inc42.com/feed/"),
    ("yourstory", "YourStory", "news", "https://yourstory.com/feed"),
    ("gn-raises", "Google News · raises", "news", gnews('startup raises "Series" OR "seed round" India when:3d')),
    ("gn-ledby", "Google News · led by", "news", gnews('"led by" funding round India startup when:3d')),
    ("gn-acq", "Google News · M&A", "news", gnews('acquires startup India stake when:3d')),
    ("gn-ipo", "Google News · IPO", "news", gnews('"DRHP" OR "SEBI nod" OR "IPO" India startup when:3d')),
    ("dailybrief", "The Daily Brief by Zerodha", "newsletter", "https://thedailybrief.zerodha.com/feed"),
    ("tvsweekly", "tvsweekly", "newsletter", "https://tvsweekly.substack.com/feed"),
    ("sebi", "SEBI draft offer documents", "filing",
     "https://www.sebi.gov.in/sebiweb/home/HomeAction.do?doListing=yes&sid=3&ssid=15&smid=10"),
]

# ---------------------------------------------------------------- fetching

def get(url, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", errors="replace")


TAG = re.compile(r"<[^>]+>")
WS = re.compile(r"\s+")


def clean(s):
    s = TAG.sub(" ", s or "")
    return WS.sub(" ", html.unescape(s)).strip()


def parse_date(s):
    if not s:
        return None
    s = s.strip()
    try:
        d = parsedate_to_datetime(s)
    except (TypeError, ValueError):
        try:
            d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.astimezone(IST)


def local(tag):
    return tag.rsplit("}", 1)[-1]


def parse_feed(text):
    """RSS 2.0 and Atom. Returns dicts with title, link, date, summary, content."""
    text = text.lstrip("﻿ \n\r\t")
    root = ET.fromstring(text)
    items = []
    for el in root.iter():
        name = local(el.tag)
        if name not in ("item", "entry"):
            continue
        it = {"title": "", "link": "", "date": None, "summary": "", "content": "", "publisher": ""}
        for c in el:
            n = local(c.tag)
            if n == "title":
                it["title"] = clean(c.text)
            elif n == "link":
                it["link"] = (c.text or c.get("href") or "").strip() or it["link"]
            elif n in ("pubDate", "published", "updated", "date") and not it["date"]:
                it["date"] = parse_date(c.text)
            elif n in ("description", "summary"):
                it["summary"] = clean(c.text)
            elif n == "encoded" or n == "content":
                it["content"] = c.text or ""
            elif n == "source":
                it["publisher"] = clean(c.text)
        if it["title"]:
            items.append(it)
    return items


# ---------------------------------------------------------------- extraction

ROUND = re.compile(
    r"\b(pre[- ]seed|seed|angel|pre[- ]series [a-h]|series [a-h]\d?|bridge|debt|venture debt|"
    r"growth|pre[- ]ipo|strategic)\b(?: (?:round|funding|financing))?", re.I)
USD = re.compile(r"(?:US)?\$\s?(\d+(?:\.\d+)?)\s?(mn|m|million|bn|b|billion)\b", re.I)
INR = re.compile(r"(?:Rs\.?|INR|₹)\s?(\d[\d,]*(?:\.\d+)?)\s?(crore|cr|lakh|lakhs)\b", re.I)
VERB = re.compile(
    r"^(.{2,80}?)\s+(?:raises|raised|secures|secured|bags|bagged|nets|netted|gets|got|"
    r"picks up|closes|closed|lands|landed|mops up|garners|receives|scoops up|rakes in)\b", re.I)
LED = re.compile(r"\b(?i:led by) ([A-Z0-9][\w&.'’\- ]{1,60}?)(?=,| and | with | at | to | for |;|\.|$| \()")
ACQ = re.compile(r"^(.{2,70}?)\s+(?:acquires|to acquire|buys|picks up stake in|acquired)\s+(.{2,70}?)(?:\s+for\b|\s+in\b|,|;|$)", re.I)
ADVISOR = re.compile(
    r"([A-Z][\w&.'’\-]*(?:\s+[A-Z&][\w&.'’\-]*){0,4})\s+(?i:acted as|was|were|served as)\s+(?i:the\s+)?(?i:sole|exclusive|lead)?\s*"
    r"(?i:financial\s+|transaction\s+)?(?i:advis[eo]rs?)")
ADVISOR2 = re.compile(r"\badvised by ([A-Z][\w&.'’\- ]{1,50}?)(?=,| and |;|\.|$)")

DESCRIPTORS = re.compile(
    r"^(?:.*\b(?:startup|start-up|platform|brand|company|firm|maker|provider|player|unicorn|"
    r"marketplace|app|venture|-based|based)\b\s+)", re.I)
LEADING_JUNK = re.compile(r"^(?:exclusive|breaking|funding alert|report)\s*[:|-]\s*", re.I)

SECTORS = [
    ("Fintech", r"fintech|lending|lender|payments?|nbfc|insurtech|insurance|wealth|broking|brokerage|neobank|credit|upi|investment platform|stock"),
    ("EV & Climate", r"\bev\b|electric|battery|batteries|solar|climate|clean ?energy|charging|renewable|carbon|mobility"),
    ("Consumer", r"d2c|\bbrand\b|fashion|apparel|food|beverage|coffee|beauty|skincare|personal care|snack|restaurant|retail|jewell?ery|footwear"),
    ("Health", r"health|medtech|pharma|hospital|diagnostic|clinic|wellness"),
    ("Logistics", r"logistics|supply chain|delivery|freight|warehous|shipping"),
    ("Edtech", r"edtech|education|learning|upskilling|school|test prep"),
    ("SaaS & AI", r"saas|\bai\b|artificial intelligence|software|cloud|cybersecurity|developer|enterprise tech|genai"),
    ("B2B & Commerce", r"b2b|commerce|marketplace|manufactur|industrial|construction"),
]


def sector_of(text):
    t = text.lower()
    for name, pat in SECTORS:
        if re.search(pat, t):
            return name
    return "Other"


def amount_of(text):
    m = USD.search(text)
    if m:
        v = float(m.group(1))
        unit = m.group(2).lower()
        usd_m = v * 1000 if unit in ("bn", "b", "billion") else v
        return round(usd_m, 2), m.group(0).strip()
    m = INR.search(text)
    if m:
        v = float(m.group(1).replace(",", ""))
        unit = m.group(2).lower()
        crore = v / 100 if unit.startswith("lakh") else v
        usd_m = crore * 10_000_000 / INR_PER_USD / 1_000_000
        return round(usd_m, 2), m.group(0).strip()
    return None, None


def round_of(text):
    m = ROUND.search(text)
    if not m:
        return None
    r = m.group(1).lower().replace("-", " ")
    r = re.sub(r"\s+", " ", r)
    return " ".join(w.upper() if len(w) == 1 else w.capitalize() for w in r.split()).replace("Ipo", "IPO")


STOP_START = re.compile(r"^(?:the|a|an|navigating|how|why|what|india|indian|this|these|top|watch)\b", re.I)


def tidy_company(s):
    s = re.sub(r"^[\[{(][^\]})]*[\]})]\s*", "", s.strip())          # {Funding Alert} / [Exclusive]
    s = LEADING_JUNK.sub("", s.strip(" '\"‘’“”"))
    if ":" in s:                                                      # "GIVA Debt Financing: Jewellery brand..."
        head, _, tail = s.partition(":")
        if re.search(r"\b(?:listing|ipo|alert|update|news)$", head.strip(), re.I):
            s = re.sub(r"\s+\w+$", "", head.strip())
        else:
            s = tail.strip() if DESCRIPTORS.sub("", tail.strip()).strip() else head
    s = re.sub(r"^(?:[\w.&]+\s){0,3}?[\w.&]+-(?:backed|led|owned|based)\s+", "", s, flags=re.I)  # "DLI-backed X", "Birla-led X"
    m = re.search(r"[’']s?\s+(?!(?:Rs|INR|₹|\$|\d))(.+)$", s)                              # "Kabeer Biswas’ X" -> X
    if m:
        s = m.group(1)
    s = re.sub(r"[’'].*$", "", s)                                      # "Swara Baby Products' Rs 800-cr"
    s = re.sub(r"\s+(?:listing|ipo|shares?)$", "", s, flags=re.I)
    s = DESCRIPTORS.sub("", s).strip(" ,:-'\"‘’“”")
    s = re.sub(r"\s*\(.*?\)\s*$", "", s)
    s = re.sub(r"\s+(?:startup|start-up|platform|brand|company|firm)$", "", s, flags=re.I)
    s = s.strip(" ,:-")
    words = s.split()
    if not words or len(words) > 6 or len(s) < 2:
        return None
    if not re.match(r"[A-Z0-9]", s) or STOP_START.match(s) or re.search(r"\bstake\b|%", s, re.I):
        return None
    return s


def extract(item):
    """Return ('deal'|'ipo'|None, record)."""
    title = item["title"]
    # Google News titles end with " - Publisher"
    pub = item.get("publisher") or ""
    if " - " in title and item.get("source_id", "").startswith("gn-"):
        title, _, tail = title.rpartition(" - ")
        pub = pub or tail
    body = item.get("summary", "")
    text = title + ". " + body
    low = title.lower()

    if re.search(r"\bdrhp\b|\bsebi (?:nod|approval|'s approval)|\bipo\b|\blisting\b|\bdebut\b|\bprice band\b", low):
        stage = None
        if re.search(r"lists?|listing|debut", low):
            stage = "Listed"
        elif re.search(r"price band|opens|subscribed|anchor", low):
            stage = "Open"
        elif re.search(r"sebi (?:nod|approval|'s approval)|gets sebi|secures sebi|receives sebi", low):
            stage = "SEBI nod"
        elif re.search(r"drhp|files for ipo|ipo papers", low):
            stage = "DRHP filed"
        if stage:
            m = re.match(r"^(.{2,70}?)\s+(?:files|refiles|gets|secures|receives|lists|debuts|shares|ipo|sets|opens|to)\b", title, re.I)
            company = tidy_company(m.group(1)) if m else None
            if company:
                amt, amt_text = amount_of(title)
                return "ipo", {"company": company, "stage": stage, "size_text": amt_text,
                               "headline": title, "publisher": pub}

    acq = ACQ.search(title)
    if acq:
        buyer, target = tidy_company(acq.group(1)), tidy_company(acq.group(2))
        sm = re.search(r"\bstake in ([A-Z][\w.&'’\- ]{1,60}?)(?:\s+for\b|\s+from\b|,|;|$)", title)
        if sm:
            target = tidy_company(sm.group(1))
        if buyer and target:
            amt, amt_text = amount_of(title)
            return "deal", {"company": target, "type": "M&A", "round": "Acquisition",
                            "acquirer": buyer, "amount_usd_m": amt, "amount_text": amt_text,
                            "lead": buyer, "advisor": advisor_of(text, item.get("content", "")),
                            "sector": sector_of(text), "headline": title, "publisher": pub}

    m = VERB.search(title)
    if not m:
        return None, None
    company = tidy_company(m.group(1))
    amt, amt_text = amount_of(title)
    rnd = round_of(title) or round_of(body[:300])
    if not company or (amt is None and rnd is None):
        return None, None
    lead = None
    lm = LED.search(title) or LED.search(body[:600])
    if lm:
        lead = lm.group(1).strip(" .,'’")
    return "deal", {"company": company, "type": "Funding", "round": rnd or "Undisclosed",
                    "amount_usd_m": amt, "amount_text": amt_text, "lead": lead,
                    "advisor": advisor_of(text, item.get("content", "")),
                    "sector": sector_of(text), "headline": title, "publisher": pub}


def advisor_of(text, content):
    hay = text + " " + clean(content)[:4000]
    for rx in (ADVISOR, ADVISOR2):
        m = rx.search(hay)
        if m:
            name = m.group(1).strip(" .,")
            name = re.sub(r"^(?:and|while|with|the)\s+", "", name, flags=re.I)
            if 2 <= len(name) <= 50:
                return name
    return None


WEEKLY = re.compile(r"(\d+)\s+Indian startups raised (?:a total of |around |approximately )*\$?([\d.,]+)\s*(million|billion)", re.I)


def weekly_stats(items):
    for it in items:
        if "funding and acquisitions in indian startup" in it["title"].lower():
            m = WEEKLY.search(it["summary"] + " " + clean(it.get("content", "")))
            if m:
                total = float(m.group(2).replace(",", ""))
                if m.group(3).lower() == "billion":
                    total *= 1000
                return {"deals": int(m.group(1)), "raised_usd_m": round(total, 2),
                        "title": it["title"], "link": it["link"]}
    return None


SEBI_ROW = re.compile(r"<a[^>]+href=['\"]([^'\"]*?/filings/public-issues/[^'\"]+)['\"][^>]*>\s*([^<]{3,160}?)\s*</a>", re.I)


def parse_sebi(text):
    out = []
    for href, name in SEBI_ROW.findall(text):
        name = clean(name)
        if not re.search(r"\bDRHP\b", name, re.I):
            continue
        company = re.sub(r"\s*[-–_]\s*(?:addendum|corrigendum|drhp|draft).*$", "", name, flags=re.I).strip()
        if company:
            link = urllib.parse.urljoin("https://www.sebi.gov.in/", href)
            out.append({"company": company.title() if company.isupper() else company,
                        "stage": "DRHP filed", "size_text": None, "headline": name,
                        "publisher": "SEBI", "link": link})
    return out


# ---------------------------------------------------------------- merging

CORP = re.compile(r"\b(?:limited|ltd|private|pvt|india|technologies|technology|tech|solutions|services|labs)\b\.?", re.I)


def key(s):
    return re.sub(r"[^a-z0-9]", "", CORP.sub("", (s or "").lower()))


def load(name, default):
    p = os.path.join(DATA, name)
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save(name, obj):
    with open(os.path.join(DATA, name), "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)


def close_in_time(a, b, days=21):
    try:
        return abs((datetime.fromisoformat(a) - datetime.fromisoformat(b)).days) <= days
    except ValueError:
        return False


def merge_deal(deals, rec, src_name, link, date):
    ck = key(rec["company"])
    dkey = ck + "|" + key(rec["round"]) + "|" + date[:10]
    cov = {"source": rec.get("publisher") or src_name, "title": rec["headline"], "link": link}
    for d in deals:
        same = d["id"] == dkey or (d["id"].split("|")[0] == ck and d["type"] == rec["type"] and close_in_time(d["date"], date))
        if same:
            if d.get("round") in (None, "Undisclosed") and rec.get("round") not in (None, "Undisclosed"):
                d["round"] = rec["round"]
            if d.get("sector") == "Other" and rec.get("sector") != "Other":
                d["sector"] = rec["sector"]
            if rec.get("publisher") in ("Entrackr", "Inc42", "YourStory") or src_name in ("Entrackr", "Inc42", "YourStory"):
                d["company"] = rec["company"]
            if all(c["link"] != link for c in d["coverage"]):
                d["coverage"].append(cov)
            for f in ("amount_usd_m", "amount_text", "lead", "advisor"):
                if not d.get(f) and rec.get(f):
                    d[f] = rec[f]
            return False
    deals.append({"id": dkey, "date": date, **{k: v for k, v in rec.items() if k not in ("headline", "publisher")},
                  "headline": rec["headline"], "coverage": [cov]})
    return True


ORDER = {"DRHP filed": 0, "SEBI nod": 1, "Open": 2, "Listed": 3}


def merge_ipo(ipos, rec, src_name, link, date):
    k = key(rec["company"])
    for i in ipos:
        if i["id"] == k:
            if ORDER[rec["stage"]] > ORDER[i["stage"]]:
                i["stage"] = rec["stage"]
                i["updated"] = date
            if rec.get("size_text") and not i.get("size_text"):
                i["size_text"] = rec["size_text"]
            if all(c["link"] != link for c in i["coverage"]):
                i["coverage"].append({"source": rec.get("publisher") or src_name, "title": rec["headline"], "link": link})
            return
    ipos.append({"id": k, "company": rec["company"], "stage": rec["stage"], "size_text": rec.get("size_text"),
                 "updated": date, "coverage": [{"source": rec.get("publisher") or src_name,
                                                "title": rec["headline"], "link": link}]})


def main():
    os.makedirs(DATA, exist_ok=True)
    now = datetime.now(IST)
    cutoff = (now - timedelta(days=KEEP_DAYS)).isoformat()
    deals = [d for d in load("deals.json", []) if d.get("date", "") >= cutoff]
    ipos = [i for i in load("ipos.json", []) if i.get("updated", "") >= cutoff]
    reads = load("reads.json", [])
    meta = load("meta.json", {}) or {}
    if meta.get("parser_version") != PARSER_VERSION:
        deals, ipos = [], []
    status = []
    new_deals = 0
    all_items = []

    for sid, name, kind, url in SOURCES:
        st = {"id": sid, "name": name, "kind": kind, "ok": False, "items": 0, "error": None}
        try:
            text = get(url)
            if kind == "filing":
                rows = parse_sebi(text)
                for r in rows:
                    merge_ipo(ipos, r, name, r.pop("link"), now.isoformat())
                st["items"] = len(rows)
            else:
                items = parse_feed(text)
                st["items"] = len(items)
                for it in items:
                    it["source_id"] = sid
                    date = (it["date"] or now).isoformat()
                    if kind == "newsletter":
                        if all(r["link"] != it["link"] for r in reads):
                            reads.append({"source": name, "title": it["title"], "link": it["link"],
                                          "date": date, "summary": it["summary"][:280]})
                        continue
                    all_items.append(it)
                    typ, rec = extract(it)
                    if typ == "deal":
                        new_deals += merge_deal(deals, rec, name, it["link"], date)
                    elif typ == "ipo":
                        merge_ipo(ipos, rec, name, it["link"], date)
            st["ok"] = True
        except Exception as e:  # keep going: one broken source must not stop the run
            st["error"] = f"{type(e).__name__}: {str(e)[:160]}"
        status.append(st)
        time.sleep(1)

    deals.sort(key=lambda d: d["date"], reverse=True)
    ipos.sort(key=lambda i: (ORDER[i["stage"]], i["updated"]), reverse=False)
    reads.sort(key=lambda r: r["date"], reverse=True)
    reads = reads[:40]

    week = weekly_stats(all_items) or meta.get("week")
    meta = {"parser_version": PARSER_VERSION, "last_sync": now.isoformat(), "new_deals": new_deals, "week": week, "sources": status,
            "inr_per_usd": INR_PER_USD}
    save("deals.json", deals)
    save("ipos.json", ipos)
    save("reads.json", reads)
    save("meta.json", meta)
    ok = sum(s["ok"] for s in status)
    print(f"sync {now:%Y-%m-%d %H:%M} IST · sources ok {ok}/{len(status)} · deals {len(deals)} (+{new_deals}) · ipos {len(ipos)} · reads {len(reads)}")
    for s in status:
        print(f"  {'OK ' if s['ok'] else 'ERR'} {s['name']}: {s['items']} {s['error'] or ''}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

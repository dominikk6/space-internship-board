#!/usr/bin/env python3
"""Space internship job board.

Builds a list of engineering internships at the space startups in the
Space Bandits dataset (https://www.spacebandits.io/data) plus the companies
in data/extra_companies.csv, filtered to the US and Western Europe.
Supported job sites: Greenhouse, Lever, Ashby, Workable, SmartRecruiters,
Recruitee, Personio, BambooHR, Workday and Eightfold.

Commands:
  python board.py detect   # find each company's job site (ATS) -> data/ats_map.csv
  python board.py fetch    # pull open jobs, filter, update data/state.json, README.md, jobs.csv
  python board.py all      # detect (only for companies not yet checked) + fetch

Only uses public job-board endpoints that the ATS providers publish for this
purpose. Everything runs with the Python standard library plus `requests`.
"""
import csv
import datetime as dt
import html
import json
import os
import re
import sys
import time
import xml.etree.ElementTree as ET
from urllib.parse import urljoin, urlparse

import requests

ROOT = os.path.dirname(os.path.abspath(__file__))
CFG = json.load(open(os.path.join(ROOT, "config.json"), encoding="utf-8"))
DATA = os.path.join(ROOT, "data")
ATS_MAP = os.path.join(DATA, "ats_map.csv")
OVERRIDES = os.path.join(DATA, "ats_overrides.csv")
STATE = os.path.join(DATA, "state.json")
TODAY = dt.date.today().isoformat()

S = requests.Session()
S.headers["User-Agent"] = "space-internship-board/1.0 (personal job search; contact via GitHub)"
TIMEOUT = 20


def get(url, **kw):
    """GET with two retries. Returns a Response or None."""
    for attempt in range(3):
        try:
            r = S.get(url, timeout=TIMEOUT, allow_redirects=True, **kw)
            if r.status_code == 429:
                time.sleep(5 * (attempt + 1))
                continue
            return r
        except requests.RequestException:
            time.sleep(2 * (attempt + 1))
    return None


def post_json(url, payload):
    """POST JSON with two retries. Returns parsed JSON or None."""
    for attempt in range(3):
        try:
            r = S.post(url, json=payload, timeout=TIMEOUT,
                       headers={"Accept": "application/json", "Content-Type": "application/json"})
            if r.status_code == 429:
                time.sleep(5 * (attempt + 1))
                continue
            return r.json() if r.ok else None
        except (requests.RequestException, ValueError):
            time.sleep(2 * (attempt + 1))
    return None


# ---------------------------------------------------------------- companies

def load_companies():
    path = os.path.join(ROOT, CFG["companies_csv"])
    if not os.path.exists(path):
        sys.exit(f"Missing {CFG['companies_csv']}. Download the Space Bandits CSV and save it there.")
    allowed = {c.lower() for c in CFG["countries"]}
    out = []
    with open(path, newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            country = (row.get("country") or "").strip()
            status = (row.get("status") or "").lower()
            if country.lower() not in allowed:
                continue
            if any(w in status for w in ("defunct", "acquired", "closed", "dead", "shut", "dormant")):
                continue
            out.append({
                "name": (row.get("name") or "").strip(),
                "slug": (row.get("slug") or "").strip(),
                "website": (row.get("website") or "").strip(),
                "country": country,
                "sector": (row.get("primary_sector") or "").strip(),
            })
    extra = os.path.join(ROOT, CFG.get("extra_companies_csv", ""))
    if CFG.get("extra_companies_csv") and os.path.exists(extra):
        have = {c["name"].lower() for c in out}
        with open(extra, newline="", encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                name = (row.get("name") or "").strip()
                country = (row.get("country") or "").strip()
                if not name or name.lower() in have or country.lower() not in allowed:
                    continue
                out.append({"name": name, "slug": "", "website": (row.get("website") or "").strip(),
                            "country": country, "sector": (row.get("sector") or "").strip()})
    return out


# ---------------------------------------------------------------- ATS detection

ATS_PATTERNS = [
    ("greenhouse", r"(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/(?:embed/job_board\?for=)?([A-Za-z0-9_-]+)"),
    ("greenhouse", r"boards-api\.greenhouse\.io/v1/boards/([A-Za-z0-9_-]+)"),
    ("lever", r"jobs\.(?:eu\.)?lever\.co/([A-Za-z0-9_.-]+)"),
    ("ashby", r"jobs\.ashbyhq\.com/([A-Za-z0-9_.%-]+)"),
    ("workable", r"apply\.workable\.com/([A-Za-z0-9_-]+)"),
    ("smartrecruiters", r"(?:careers|jobs)\.smartrecruiters\.com/([A-Za-z0-9_-]+)"),
    ("recruitee", r"([A-Za-z0-9-]+)\.recruitee\.com"),
    ("personio", r"([A-Za-z0-9-]+)\.jobs\.personio\.(?:de|com)"),
    ("bamboohr", r"([A-Za-z0-9-]+)\.bamboohr\.com"),
]
# Workday boards are stored as one slug "host|tenant|site", e.g.
# "boeing.wd1.myworkdayjobs.com|boeing|EXTERNAL_CAREERS".
WORKDAY_PATTERNS = [
    re.compile(r"([a-z0-9-]+)\.(wd\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?([A-Za-z0-9_-]+)", re.I),
    re.compile(r"(wd\d+)\.myworkdaysite\.com/(?:[a-z]{2}-[A-Z]{2}/)?recruiting/([A-Za-z0-9_-]+)/([A-Za-z0-9_-]+)", re.I),
]
WORKDAY_SKIP_SITES = {"wday", "job", "details", "login", "apply", "recruiting", "userhome"}
SKIP_SLUGS = {"embed", "api", "www", "jobs", "careers", "static", "assets", "v1", "boards"}


def find_workday(text):
    for m in WORKDAY_PATTERNS[0].finditer(text):
        tenant, wd, site = m.group(1).lower(), m.group(2).lower(), m.group(3)
        if site.lower() not in WORKDAY_SKIP_SITES:
            return "workday", f"{tenant}.{wd}.myworkdayjobs.com|{tenant}|{site}"
    for m in WORKDAY_PATTERNS[1].finditer(text):
        wd, tenant, site = m.group(1).lower(), m.group(2), m.group(3)
        if site.lower() not in WORKDAY_SKIP_SITES:
            return "workday", f"{wd}.myworkdaysite.com|{tenant}|{site}"
    return None


def find_eightfold(text, page_url=""):
    """Eightfold career sites: slug is "host|domain", e.g. "jobs.northropgrumman.com|ngc.com"."""
    m = re.search(r"([a-z0-9-]+\.eightfold\.ai)/careers[^\"' ]*?[?&]domain=([a-z0-9.-]+)", text, re.I)
    if m:
        return "eightfold", f"{m.group(1).lower()}|{m.group(2).lower()}"
    if page_url and re.search(r"eightfold", text, re.I):
        d = re.search(r"[\"']domain[\"']\s*:\s*[\"']([a-z0-9.-]+\.[a-z]{2,})[\"']", text, re.I) \
            or re.search(r"[?&]domain=([a-z0-9.-]+\.[a-z]{2,})", text, re.I)
        if d:
            return "eightfold", f"{urlparse(page_url).netloc.lower()}|{d.group(1).lower()}"
    return None


def find_ats_in_text(text, page_url=""):
    text = html.unescape(text).replace("\\/", "/")
    for ats, pat in ATS_PATTERNS:
        for m in re.finditer(pat, text):
            slug = m.group(1).strip("/").split("?")[0]
            if slug and slug.lower() not in SKIP_SLUGS:
                return ats, slug
    return find_workday(text) or find_eightfold(text, page_url)


# Job systems the board can't read yet. Noted in ats_map.csv so they're easy to spot.
UNSUPPORTED_MARKERS = [
    ("taleo", r"taleo\.net"), ("icims", r"icims\.com"), ("oracle", r"oraclecloud\.com/hcmUI"),
    ("successfactors", r"successfactors|jobs2web|sapsf"), ("avature", r"avature"),
    ("brassring", r"brassring"), ("jobvite", r"jobvite\.com"), ("ukg", r"ultipro|ukg\.net"),
    ("radancy", r"radancy|tmpwebeng"), ("phenom", r"phenompeople"), ("eightfold", r"eightfold"),
]


def unsupported_marker(text):
    for name, pat in UNSUPPORTED_MARKERS:
        if re.search(pat, text, re.I):
            return name
    return ""


def job_links(base, text, limit=3):
    """Links that look like single job pages; big companies put the real Apply link there."""
    out = []
    for href in re.findall(r'href=["\']([^"\']+)["\']', text, flags=re.I):
        if re.search(r"/jobs?/[^\s\"'#]*\d{3,}", href, re.I):
            u = urljoin(base, href)
            if u not in out:
                out.append(u)
        if len(out) >= limit:
            break
    return out


def phenom_search_pages(url, text):
    """Phenom career sites list Apply links (often Workday) on their search page."""
    if "phenom" not in text.lower():
        return []
    pu = urlparse(url)
    origin = f"{pu.scheme}://{pu.netloc}"
    m = re.match(r"/([a-z]{2,6})/([a-z]{2})(?:/|$)", pu.path)
    prefixes = [f"/{m.group(1)}/{m.group(2)}"] if m else []
    prefixes += [p for p in ("/us/en", "/global/en") if p not in prefixes]
    return [f"{origin}{p}/search-results?keywords=intern" for p in prefixes]


def careers_links(base, text):
    links = set()
    for href in re.findall(r'href=["\']([^"\']+)["\']', text, flags=re.I):
        h = href.lower()
        if any(k in h for k in ("career", "jobs", "join", "work-with-us", "workwithus", "hiring", "opportunit")):
            links.add(urljoin(base, href))
    return list(links)[:6]


def guess_slugs(name):
    base = re.sub(r"[^a-z0-9 ]", "", name.lower())
    words = base.split()
    cands = {"".join(words), "-".join(words)}
    if words:
        cands.add(words[0])
    for suffix in ("space", "aerospace", "systems", "inc", "technologies", "labs"):
        if len(words) > 1 and words[-1] == suffix:
            cands.add("".join(words[:-1]))
            cands.add("-".join(words[:-1]))
    return [c for c in cands if c]


def probe(ats, slug):
    """True if the ATS has a public board under this slug."""
    try:
        if ats == "greenhouse":
            r = get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs")
            return bool(r and r.status_code == 200 and "jobs" in r.json())
        if ats == "lever":
            r = get(f"https://api.lever.co/v0/postings/{slug}?mode=json&limit=1")
            return bool(r and r.status_code == 200 and isinstance(r.json(), list))
        if ats == "ashby":
            r = get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}")
            return bool(r and r.status_code == 200 and "jobs" in r.json())
    except ValueError:
        return False
    return False


def detect_one(c):
    """Returns (ats, slug, found_via) or (None, None, note)."""
    site = c["website"]
    if site and not site.startswith("http"):
        site = "https://" + site
    seen, markers = set(), []

    def fetch(url):
        if url in seen or len(seen) >= 30:
            return None
        seen.add(url)
        r = get(url)
        return r if r is not None and r.ok else None

    def examine(r, label):
        text = r.url + " " + r.text
        hit = find_ats_in_text(text, r.url)
        if hit:
            return hit + (label,)
        m = unsupported_marker(text)
        if m:
            markers.append(m)
        for link in phenom_search_pages(r.url, text):
            r2 = fetch(link)
            if r2 is not None:
                hit = find_ats_in_text(r2.url + " " + r2.text, r2.url)
                if hit:
                    return hit + (label + " search",)
                for jl in job_links(r2.url, r2.text):
                    r3 = fetch(jl)
                    if r3 is not None:
                        hit = find_ats_in_text(r3.url + " " + r3.text, r3.url)
                        if hit:
                            return hit + (label + " job page",)
                break
        for jl in job_links(r.url, r.text):
            r2 = fetch(jl)
            if r2 is not None:
                hit = find_ats_in_text(r2.url + " " + r2.text, r2.url)
                if hit:
                    return hit + (label + " job page",)
        return None

    if site:
        r = fetch(site)
        if r is not None:
            hit = examine(r, "homepage")
            if hit:
                return hit
            for link in careers_links(r.url, r.text):
                r2 = fetch(link)
                if r2 is not None:
                    hit = examine(r2, "careers page")
                    if hit:
                        return hit
                    for inner in careers_links(r2.url, r2.text):
                        r3 = fetch(inner)
                        if r3 is not None:
                            hit = examine(r3, "careers subpage")
                            if hit:
                                return hit
        for path in ("/careers", "/jobs", "/careers/", "/join-us", "/company/careers"):
            r = fetch(urljoin(site, path))
            if r is not None:
                hit = examine(r, path)
                if hit:
                    return hit
    for slug in guess_slugs(c["name"]):
        for ats in ("greenhouse", "lever", "ashby"):
            if probe(ats, slug):
                return ats, slug, "name guess"
    if markers:
        return None, None, "unsupported: " + markers[0]
    return None, None, ""


def read_csv(path):
    if not os.path.exists(path):
        return []
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def write_csv(path, rows, fields):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in fields})


def cmd_detect(recheck_days=30):
    companies = load_companies()
    old = {r["name"]: r for r in read_csv(ATS_MAP)}
    rows = []
    for i, c in enumerate(companies, 1):
        prev = old.get(c["name"])
        if prev and prev.get("checked"):
            age = (dt.date.today() - dt.date.fromisoformat(prev["checked"])).days
            if prev.get("ats") or age < recheck_days:
                rows.append(prev)
                continue
        ats, slug, via = detect_one(c)
        row = {"name": c["name"], "country": c["country"], "website": c["website"],
               "ats": ats or "", "slug": slug or "", "found_via": via, "checked": TODAY}
        print(f"[{i}/{len(companies)}] {c['name']}: {row['ats'] or 'not found'} {row['slug']}", flush=True)
        rows.append(row)
    write_csv(ATS_MAP, rows, ["name", "country", "website", "ats", "slug", "found_via", "checked"])
    found = sum(1 for r in rows if r["ats"])
    print(f"Detected a job site for {found} of {len(rows)} companies.")


# ---------------------------------------------------------------- fetching jobs

WORKDAY_SEARCHES = ("intern", "internship", "co-op")
WORKDAY_FULL_LIST_MAX = 3000   # boards up to this size are read in full
WORKDAY_INTERN_FACET = re.compile(r"intern|co-?op|student|trainee|seasonal", re.I)


def workday_posted(text):
    """Turn Workday's 'Posted 3 Days Ago' into an ISO date ('' if unknown)."""
    t = (text or "").lower()
    today = dt.date.today()
    if "today" in t:
        return today.isoformat()
    if "yesterday" in t:
        return (today - dt.timedelta(days=1)).isoformat()
    m = re.search(r"(\d+)\+?\s*days?", t)
    if m:
        return (today - dt.timedelta(days=int(m.group(1)))).isoformat()
    return ""


def workday_intern_facets(facets):
    """{facetParameter: [ids]} for facet values like 'Intern (Fixed Term)' or 'Co-op'."""
    out = {}

    def walk(items):
        for f in items or []:
            param = f.get("facetParameter", "")
            if "location" in param.lower():
                continue
            for v in f.get("values") or []:
                if v.get("values"):
                    walk([v])
                elif WORKDAY_INTERN_FACET.search(v.get("descriptor", "")) and v.get("id"):
                    out.setdefault(param, []).append(v["id"])
    walk(facets)
    return out


def fetch_workday(slug):
    host, tenant, site = slug.split("|")
    api = f"https://{host}/wday/cxs/{tenant}/{site}"
    public = f"https://{host}/{site}" if "myworkdayjobs" in host else f"https://{host}/recruiting/{tenant}/{site}"

    def query(applied=None, text=""):
        return post_json(f"{api}/jobs", {"appliedFacets": applied or {}, "limit": 20,
                                         "offset": 0, "searchText": text})

    first = query()
    if first is None:
        raise RuntimeError("Workday board did not answer")
    if (first.get("total") or 0) <= WORKDAY_FULL_LIST_MAX:
        plans = [({}, "")]           # small enough: read every job
    else:                            # large board: intern filters, then keyword searches
        plans = [({p: ids}, "") for p, ids in workday_intern_facets(first.get("facets")).items()]
        plans += [({}, t) for t in WORKDAY_SEARCHES]

    found = {}
    for applied, text in plans:
        offset, total = 0, None
        while offset < WORKDAY_FULL_LIST_MAX:
            data = post_json(f"{api}/jobs", {"appliedFacets": applied, "limit": 20,
                                             "offset": offset, "searchText": text})
            if data is None:
                break
            if total is None:        # Workday only reports the total on the first page
                total = data.get("total") or 0
            posts = data.get("jobPostings") or []
            for j in posts:
                path = j.get("externalPath") or ""
                if path and path not in found:
                    found[path] = j
            offset += 20
            if not posts or offset >= total:
                break
            time.sleep(0.25)

    jobs = []
    for path, j in found.items():
        title = j.get("title", "")
        loc = j.get("locationsText", "") or ""
        # "3 Locations": look up the real list, but only for likely internships.
        if re.fullmatch(r"\d+\s+Locations?", loc.strip(), re.I) and has_word(title, CFG["internship_keywords"]):
            r = get(f"{api}{path}", headers={"Accept": "application/json"})
            try:
                info = (r.json() or {}).get("jobPostingInfo", {}) if r is not None and r.ok else {}
            except ValueError:
                info = {}
            locs = [info.get("location", "")] + list(info.get("additionalLocations") or [])
            loc = "; ".join(l for l in locs if l) or ""
        req = (j.get("bulletFields") or [path.rsplit("_", 1)[-1]])[0]
        jobs.append({"id": f"wd-{tenant}-{req}", "title": title, "location": loc,
                     "url": public + path, "posted": workday_posted(j.get("postedOn", ""))})
    return jobs


EIGHTFOLD_SEARCHES = ("intern", "co-op")


def fetch_eightfold(slug):
    host, domain = slug.split("|")
    jobs, seen = [], set()

    def add(jid, title, locs, url, ts):
        if jid in seen:
            return
        seen.add(jid)
        posted = dt.datetime.fromtimestamp(ts, dt.timezone.utc).date().isoformat() if ts else ""
        jobs.append({"id": f"ef-{domain}-{jid}", "title": title, "location": "; ".join(l for l in locs if l),
                     "url": urljoin(f"https://{host}", url or ""), "posted": posted})

    for term in EIGHTFOLD_SEARCHES:
        start, count = 0, None
        while start < 1000:
            r = get(f"https://{host}/api/pcsx/search",
                    params={"domain": domain, "query": term, "location": "", "start": start})
            try:
                data = r.json() if r is not None and r.ok else None
            except ValueError:
                data = None
            if data is not None:
                data = data.get("data", data)
                positions = data.get("positions") or []
                for p in positions:
                    add(p.get("id"), p.get("name", ""), p.get("standardizedLocations") or p.get("locations") or [],
                        p.get("positionUrl") or f"/careers/job/{p.get('id')}", p.get("postedTs") or p.get("creationTs"))
            else:                    # older Eightfold sites
                r = get(f"https://{host}/api/apply/v2/jobs",
                        params={"domain": domain, "query": term, "start": start, "num": 10})
                try:
                    data = r.json() if r is not None and r.ok else None
                except ValueError:
                    data = None
                if data is None:
                    if start == 0 and term == EIGHTFOLD_SEARCHES[0]:
                        raise RuntimeError("Eightfold board did not answer")
                    break
                positions = data.get("positions") or []
                for p in positions:
                    add(p.get("id"), p.get("name", ""), p.get("locations") or [p.get("location", "")],
                        p.get("canonicalPositionUrl") or f"/careers/job/{p.get('id')}", p.get("t_create"))
            if count is None:
                count = data.get("count") or 0
            start += 10
            if not positions or start >= count:
                break
            time.sleep(0.25)
    return jobs


def fetch_company(ats, slug):
    """Return a list of dicts: id, title, location, url, posted (ISO date or '')."""
    jobs = []
    if ats == "workday":
        return fetch_workday(slug)
    if ats == "eightfold":
        return fetch_eightfold(slug)
    if ats == "greenhouse":
        r = get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs")
        for j in (r.json().get("jobs", []) if r is not None and r.ok else []):
            jobs.append({"id": f"gh-{j['id']}", "title": j.get("title", ""),
                         "location": (j.get("location") or {}).get("name", ""),
                         "url": j.get("absolute_url", ""),
                         "posted": (j.get("first_published") or j.get("updated_at") or "")[:10]})
    elif ats == "lever":
        for host in ("api.lever.co", "api.eu.lever.co"):
            r = get(f"https://{host}/v0/postings/{slug}?mode=json")
            if r is not None and r.ok and isinstance(r.json(), list) and r.json():
                for j in r.json():
                    cat = j.get("categories") or {}
                    created = j.get("createdAt")
                    jobs.append({"id": f"lv-{j['id']}", "title": j.get("text", ""),
                                 "location": cat.get("location", "") or ", ".join(cat.get("allLocations") or []),
                                 "url": j.get("hostedUrl", ""),
                                 "posted": dt.datetime.fromtimestamp(created / 1000, dt.timezone.utc).date().isoformat() if created else "",
                                 "commitment": cat.get("commitment", "")})
                break
    elif ats == "ashby":
        r = get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}")
        for j in (r.json().get("jobs", []) if r is not None and r.ok else []):
            if j.get("isListed") is False:
                continue
            locs = [j.get("location", "")] + [x.get("location", "") for x in (j.get("secondaryLocations") or [])]
            jobs.append({"id": f"ab-{j.get('id')}", "title": j.get("title", ""),
                         "location": "; ".join(l for l in locs if l),
                         "url": j.get("jobUrl", ""), "posted": (j.get("publishedAt") or "")[:10],
                         "commitment": j.get("employmentType", "")})
    elif ats == "workable":
        r = get(f"https://apply.workable.com/api/v1/widget/accounts/{slug}")
        for j in (r.json().get("jobs", []) if r is not None and r.ok else []):
            loc = ", ".join(x for x in (j.get("city"), j.get("state"), j.get("country")) if x)
            jobs.append({"id": f"wk-{j.get('shortcode')}", "title": j.get("title", ""), "location": loc,
                         "url": j.get("url") or j.get("shortlink", ""), "posted": (j.get("published_on") or "")[:10],
                         "commitment": j.get("employment_type", "")})
    elif ats == "smartrecruiters":
        r = get(f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=100")
        for j in (r.json().get("content", []) if r is not None and r.ok else []):
            l = j.get("location") or {}
            loc = ", ".join(x for x in (l.get("city"), l.get("region"), l.get("country")) if x)
            jobs.append({"id": f"sr-{j.get('id')}", "title": j.get("name", ""), "location": loc,
                         "url": f"https://jobs.smartrecruiters.com/{slug}/{j.get('id')}",
                         "posted": (j.get("releasedDate") or "")[:10],
                         "commitment": (j.get("typeOfEmployment") or {}).get("label", "")})
    elif ats == "recruitee":
        r = get(f"https://{slug}.recruitee.com/api/offers/")
        for j in (r.json().get("offers", []) if r is not None and r.ok else []):
            loc = ", ".join(x for x in (j.get("city"), j.get("country")) if x) or j.get("location", "")
            jobs.append({"id": f"rc-{slug}-{j.get('id')}", "title": j.get("title", ""), "location": loc,
                         "url": j.get("careers_url", ""), "posted": (j.get("published_at") or "")[:10],
                         "commitment": j.get("employment_type_code", "")})
    elif ats == "personio":
        for tld in ("de", "com"):
            r = get(f"https://{slug}.jobs.personio.{tld}/xml")
            if r is not None and r.ok and "<position" in r.text:
                root = ET.fromstring(r.content)
                for p in root.iter("position"):
                    pid = p.findtext("id", "")
                    jobs.append({"id": f"ps-{slug}-{pid}", "title": p.findtext("name", ""),
                                 "location": p.findtext("office", ""),
                                 "url": f"https://{slug}.jobs.personio.{tld}/job/{pid}",
                                 "posted": (p.findtext("createdAt", "") or "")[:10],
                                 "commitment": " ".join(x for x in (p.findtext("employmentType", ""), p.findtext("schedule", "")) if x)})
                break
    elif ats == "bamboohr":
        r = get(f"https://{slug}.bamboohr.com/careers/list")
        try:
            items = r.json().get("result", []) if r is not None and r.ok else []
        except ValueError:
            items = []
        for j in items:
            l = j.get("location") or {}
            loc = ", ".join(x for x in (l.get("city"), l.get("state"), l.get("country")) if x)
            jobs.append({"id": f"bh-{slug}-{j.get('id')}", "title": j.get("jobOpeningName", ""), "location": loc,
                         "url": f"https://{slug}.bamboohr.com/careers/{j.get('id')}", "posted": "",
                         "commitment": j.get("employmentStatusLabel", "")})
    return jobs


def has_any(text, words):
    t = " " + text.lower() + " "
    return any(w.lower() in t for w in words)


def has_word(text, words):
    """Whole-word match, so 'intern' doesn't match 'International'."""
    t = text.lower()
    return any(re.search(r"(?<![a-z])" + re.escape(w.lower()) + r"(?![a-z])", t) for w in words)


def keep(job):
    title = job["title"]
    blob = f"{title} {job.get('commitment', '')}"
    if not has_word(blob, CFG["internship_keywords"]):
        return False
    t = title.lower()
    if has_any(title, CFG.get("off_season_keywords", [])) and "summer" not in t:
        return False
    if has_any(title, CFG["exclude_keywords"]):
        return False
    if not has_any(title, CFG["include_keywords"]):
        return False
    return location_ok(job.get("location", ""))


STATE_RE = re.compile(r"(?:^|,\s*|\(|\s-\s)(?:" + "|".join(CFG["us_state_codes"]) + r")(?=\s*(?:$|,|\)|;|\s-|\d))")


def location_ok(loc):
    """Empty location: keep (the company is already in a target country)."""
    if not loc:
        return True
    named_target = has_any(loc, CFG["location_keywords"])
    if has_any(loc, CFG["blocked_location_keywords"]) and not named_target:
        return False
    return named_target or bool(STATE_RE.search(loc))


def cmd_fetch():
    companies = {c["name"]: c for c in load_companies()}
    rows = [r for r in read_csv(ATS_MAP) if r.get("ats") and r["name"] in companies]
    # Overrides replace the detected board; a company may have several override rows.
    overrides = [o for o in read_csv(OVERRIDES) if o.get("name") in companies]
    overridden = {o["name"] for o in overrides}
    rows = [r for r in rows if r["name"] not in overridden]
    for o in overrides:
        if o.get("ats") and o.get("slug"):
            rows.append({"name": o["name"], "ats": o["ats"].strip(), "slug": o["slug"].strip()})
    state = json.load(open(STATE, encoding="utf-8")) if os.path.exists(STATE) else {"jobs": {}}
    seen_now = set()
    failures = []
    for r in rows:
        try:
            jobs = fetch_company(r["ats"], r["slug"])
        except Exception as e:  # one bad board must not stop the run
            failures.append(f"{r['name']} ({r['ats']}/{r['slug']}): {e}")
            continue
        for j in jobs:
            if not keep(j):
                continue
            seen_now.add(j["id"])
            rec = state["jobs"].get(j["id"])
            if rec is None:
                rec = {"first_seen": TODAY}
            rec.update({"company": r["name"], "country": companies[r["name"]]["country"],
                        "title": strip_html(j["title"]), "location": j.get("location", ""),
                        "url": j["url"], "posted": j.get("posted", ""), "last_seen": TODAY, "missing": 0})
            state["jobs"][j["id"]] = rec
    limit = CFG.get("drop_after_missing_runs", 2)
    for jid, rec in list(state["jobs"].items()):
        if jid not in seen_now:
            rec["missing"] = rec.get("missing", 0) + 1
            if rec["missing"] >= limit:
                del state["jobs"][jid]
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=1, ensure_ascii=False, sort_keys=True)
    write_outputs(state, len(rows), failures)
    print(f"Checked {len(rows)} job boards; {len(seen_now)} matching internships open; {len(failures)} errors.")


def write_outputs(state, boards, failures):
    live = [dict(id=k, **v) for k, v in state["jobs"].items() if v.get("missing", 0) == 0]
    live.sort(key=lambda j: (j.get("posted") or j.get("first_seen", "")), reverse=True)
    write_csv(os.path.join(ROOT, "jobs.csv"), live,
              ["first_seen", "posted", "company", "title", "location", "country", "url", "id"])
    week = (dt.date.today() - dt.timedelta(days=7)).isoformat()
    lines = [
        "# Aerospace & Hard-Tech Engineering Internships (US + Western Europe)",
        "",
        f"Updated {TODAY} UTC. {len(live)} open internships from {boards} company job boards.",
        "Jobs marked NEW were posted in the last 7 days (by the company's posted date; when a job site gives no date, the day this board first saw it).",
        "",
        "| | Company | Role | Location | Posted | First seen |",
        "|---|---|---|---|---|---|",
    ]
    for j in live:
        new = "NEW" if (j.get("posted") or j.get("first_seen", "")) >= week else ""
        title = j["title"].replace("|", "/")
        loc = (j.get("location") or j.get("country", "")).replace("|", "/")
        lines.append(f"| {new} | {j['company']} | [{title}]({j['url']}) | {loc} | {j.get('posted') or ''} | {j.get('first_seen', '')} |")
    lines += [
        "",
        "## Sources",
        "Company list: Space Bandits space startup dataset, https://www.spacebandits.io/data (free with attribution), plus a hand-picked list of aircraft, drone, robotics, energy, EV and quantum-hardware companies (data/extra_companies.csv).",
        "Jobs: each company's public job board (Greenhouse, Lever, Ashby, Workable, SmartRecruiters, Recruitee, Personio, BambooHR).",
    ]
    if failures:
        lines += ["", "<details><summary>Boards that errored this run</summary>", ""] + [f"- {x}" for x in failures] + ["", "</details>"]
    with open(os.path.join(ROOT, "README.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


if __name__ == "__main__":
    os.makedirs(DATA, exist_ok=True)
    cmd = sys.argv[1] if len(sys.argv) > 1 else "all"
    if cmd == "detect":
        cmd_detect()
    elif cmd == "fetch":
        cmd_fetch()
    elif cmd == "all":
        cmd_detect()
        cmd_fetch()
    else:
        sys.exit(__doc__)

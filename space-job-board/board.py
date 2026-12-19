#!/usr/bin/env python3
"""Space internship job board.

Builds a list of engineering internships at the space startups in the
Space Bandits dataset (https://www.spacebandits.io/data) plus the companies
in data/extra_companies.csv, filtered to the US and Western Europe.
Supported job sites: Greenhouse, Lever, Ashby, Workable, SmartRecruiters,
Recruitee, Personio, BambooHR and Workday.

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


def find_ats_in_text(text):
    for ats, pat in ATS_PATTERNS:
        for m in re.finditer(pat, text):
            slug = m.group(1).strip("/").split("?")[0]
            if slug and slug.lower() not in SKIP_SLUGS:
                return ats, slug
    return find_workday(text)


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
    site = c["website"]
    if site and not site.startswith("http"):
        site = "https://" + site
    if site:
        r = get(site)
        if r is not None and r.ok:
            hit = find_ats_in_text(r.text)
            if hit:
                return hit + ("homepage",)
            for link in careers_links(r.url, r.text):
                r2 = get(link)
                if r2 is not None and r2.ok:
                    hit = find_ats_in_text(r2.url + " " + r2.text)
                    if hit:
                        return hit + ("careers page",)
                    for inner in careers_links(r2.url, r2.text):
                        r3 = get(inner)
                        if r3 is not None and r3.ok:
                            hit = find_ats_in_text(r3.url + " " + r3.text)
                            if hit:
                                return hit + ("careers subpage",)
        for path in ("/careers", "/jobs", "/careers/", "/join-us", "/company/careers"):
            r = get(urljoin(site, path))
            if r is not None and r.ok:
                hit = find_ats_in_text(r.url + " " + r.text)
                if hit:
                    return hit + (path,)
    for slug in guess_slugs(c["name"]):
        for ats in ("greenhouse", "lever", "ashby"):
            if probe(ats, slug):
                return ats, slug, "name guess"
    return None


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
        hit = detect_one(c)
        row = {"name": c["name"], "country": c["country"], "website": c["website"],
               "ats": hit[0] if hit else "", "slug": hit[1] if hit else "",
               "found_via": hit[2] if hit else "", "checked": TODAY}
        print(f"[{i}/{len(companies)}] {c['name']}: {row['ats'] or 'not found'} {row['slug']}", flush=True)
        rows.append(row)
    write_csv(ATS_MAP, rows, ["name", "country", "website", "ats", "slug", "found_via", "checked"])
    found = sum(1 for r in rows if r["ats"])
    print(f"Detected a job site for {found} of {len(rows)} companies.")


# ---------------------------------------------------------------- fetching jobs

WORKDAY_SEARCHES = ("intern", "internship", "co-op")
WORKDAY_MAX_PAGES = 15  # 20 jobs per page per search term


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


def fetch_workday(slug):
    host, tenant, site = slug.split("|")
    api = f"https://{host}/wday/cxs/{tenant}/{site}"
    public = f"https://{host}/{site}" if "myworkdayjobs" in host else f"https://{host}/recruiting/{tenant}/{site}"
    found = {}
    for term in WORKDAY_SEARCHES:
        for page in range(WORKDAY_MAX_PAGES):
            data = post_json(f"{api}/jobs", {"appliedFacets": {}, "limit": 20,
                                             "offset": page * 20, "searchText": term})
            if data is None:
                if page == 0 and term == WORKDAY_SEARCHES[0]:
                    raise RuntimeError("Workday board did not answer")
                break
            posts = data.get("jobPostings") or []
            for j in posts:
                path = j.get("externalPath") or ""
                if path and path not in found:
                    found[path] = j
            if len(posts) < 20 or (page + 1) * 20 >= (data.get("total") or 0):
                break
            time.sleep(0.3)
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


def strip_html(s):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def fetch_company(ats, slug):
    """Return a list of dicts: id, title, location, url, posted (ISO date or '')."""
    jobs = []
    if ats == "workday":
        return fetch_workday(slug)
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

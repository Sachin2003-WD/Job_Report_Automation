"""Daily Job Report - runs on your own laptop. Python 3.9+, no packages to install.

  python job_report.py --setup     save your Gmail app password (once)
  python job_report.py --check     test every company feed and the Gmail login
  python job_report.py --preview   build the report, open it, do NOT email it
  python job_report.py             build the report and email it (once per day)
  python job_report.py --force     email again even if today's was already sent

Who gets the email, the skills, the cities and the limits are all in profile.json.
"""
import argparse, configparser, email, email.policy, email.utils, getpass, gzip, html, http.client, imaplib, json
import re, smtplib, socket, sys, time, urllib.error, urllib.parse, urllib.request, webbrowser
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage
from html.parser import HTMLParser
from pathlib import Path

HERE = Path(__file__).resolve().parent
SETTINGS, STATE, CACHE = HERE / "settings.ini", HERE / "state.json", HERE / "cache.json"
ALERT_SAMPLE = HERE / "alert_sample.txt"
PER_COMPANY = 3            # at most this many from one company, unless the email would fall short
REMIND_DAYS = 21           # a job sent earlier can come back as "still open" for this long
DETAILS = ThreadPoolExecutor(16)      # shared pool for single job pages


# ---------- Files ----------
def load_json(path, default=None):
    if default is not None and not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except ValueError as e:
        if default is None:
            sys.exit(f"{path.name} has a typing mistake: {e}")
        path.replace(path.with_suffix(".bad"))       # damaged state: keep a copy, start clean
        return default

def save_json(path, data):
    tmp = path.with_suffix(".tmp")                   # write then swap, so a power cut cannot damage it
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)

P = load_json(HERE / "profile.json")


# ---------- Skills: name -> (pattern, weight). Weight = how much it matters in the match score. ----------
SKILLS = {
    "java": (r"\bjava\b", 5), "spring boot": (r"spring\s*-?boot", 4),
    "spring": (r"\bspring\b(?!\s*-?boot|\s*,?\s*20\d\d)", 2),
    "hibernate": (r"hibernate|\bjpa\b", 2), "jdbc": (r"\bjdbc\b", 1), "sql": (r"\bsql\b|rdbms", 2),
    "mysql": (r"mysql", 1), "postgresql": (r"postgres", 1),
    "rest api": (r"\brestful\b|\brest[\s-]*(?:api|web|service|end)|(?-i:\bREST\b)", 2),
    "react": (r"\breact(?:\.?\s?js|\s+native)\b|(?-i:\bReact\b|\bREACT\b)", 2),
    "javascript": (r"javascript", 2), "html": (r"\bhtml5?\b", 1), "css": (r"\bcss3?\b", 1),
    "python": (r"\bpython\b", 2), "git": (r"\bgit(hub|lab)?\b", 1), "docker": (r"docker", 1),
    "maven": (r"\bmaven\b", 1), "postman": (r"postman", 1), "servlets": (r"servlet", 1), "jsp": (r"\bjsp\b", 1),
    "multithreading": (r"multi-?\s?thread|concurrency", 1), "microservices": (r"micro-?\s?services?", 2),
    "kafka": (r"kafka", 2), "aws": (r"\baws\b", 2), "azure": (r"\bazure\b", 2), "gcp": (r"\bgcp\b|google cloud", 2),
    "kubernetes": (r"kubernetes|\bk8s\b", 2), "angular": (r"angular", 2), "typescript": (r"typescript", 2),
    "node.js": (r"node\.?\s?js", 2), "express": (r"express\.?\s?js|\bexpress\b(?=\s*[,/)])", 1),
    "c++": (r"c\+\+", 3), "c#/.net": (r"\bc#|\.net\b", 4), "golang": (r"\bgolang\b|\bgo\b(?=\s*[,/)])", 3),
    "mongodb": (r"mongo", 1), "redis": (r"\bredis\b", 1), "ci/cd": (r"ci\s*/\s*cd|jenkins", 1),
    "junit": (r"junit|unit test", 1), "kotlin": (r"kotlin", 2), "ruby": (r"\bruby\b", 3),
    "php": (r"\bphp\b", 3), "scala": (r"\bscala\b", 2), "sap/abap": (r"\babap\b", 4),
}
MY_SKILLS = {s.lower().strip() for s in P["my_skills"]}
CORE = {s.lower().strip() for s in P["must_mention_one_of"]}
for _s in (MY_SKILLS | CORE) - set(SKILLS):          # a skill of yours that is not listed above
    SKILLS[_s] = (r"(?<!\w)" + re.escape(_s) + r"(?!\w)", 2)
SKILL_RE = {s: (re.compile(p, re.I), w) for s, (p, w) in SKILLS.items()}

ALIASES = {"bengaluru": "bengaluru|bangalore", "bangalore": "bengaluru|bangalore", "chennai": "chennai|madras",
           "gurugram": "gurugram|gurgaon", "gurgaon": "gurugram|gurgaon", "mumbai": "mumbai|bombay"}
CITY = re.compile("|".join(ALIASES.get(c.lower(), re.escape(c)) for c in P["cities"]), re.I)
_open = P.get("allow_ai_and_security_titles")
ROLE = re.compile(
    r"software|developer|full[\s-]?stack|(back|front)[\s-]?end|programmer|\bjava\b|\bsde\b|\bsdet\b|\bweb engineer|"
    r"\b(application|product|platform|graduate|associate|junior|systems?|ui|api) engineer|engineer trainee|trainee engineer|"
    r"graduate trainee|member of technical" + (r"|\b(ai|ml|security|cyber\w*)\b|penetration|machine learning" if _open else ""), re.I)
BAD_TITLE = re.compile(
    r"\b(senior|sr\.?|staff|lead|principal|manager|director|architect|head|vp|president|expert|specialist|"
    r"intern|internship|apprentice|support|service desk|help ?desk|sales|account|recruiter|bpo|voice|manual|"
    r"data scientist|data engineer|scientist|hardware|mechanical|civil|electrical|contract|"
    r"ii|iii|iv|[2-9]|(sde|swe|sdet|l)\s*-?\s*[2-9])\b|test engineer"
    + ("" if _open else r"|\b(ai|ml|genai|gen-ai|llm|machine learning)\b|artificial intelligence"), re.I)
ENTRY_TITLE = re.compile(r"\b(junior|jr\.?|associate|graduate|trainee|fresher|entry[\s-]level|new grad|early career|"
                         r"campus|i|1|(sde|swe)\s*-?\s*1)\b", re.I)
_year = int(P["batch_year"])
FRESHER = re.compile(r"\bfreshers?\b|fresh graduate|recent(ly)? graduate|new grad|entry[\s-]level|"
                     rf"{_year} (batch|graduate|pass)|no (prior )?experience (is )?(required|needed)", re.I)
NO_FRESHER = re.compile(r"\b(no|not (for|open to|suitable for)) freshers?\b|"
                        r"\bfreshers?\b[^.\n]{0,25}\b(do not|don'?t|need not|cannot|can'?t|not)\b", re.I)


# ---------- Small helpers ----------
def http_json(url, body=None, timeout=25):
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None, headers={
        "User-Agent": "Mozilla/5.0 (personal daily job report)", "Accept": "application/json",
        "Accept-Encoding": "gzip", "Content-Type": "application/json"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                return json.loads(raw.decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503, 504) or attempt == 2:
                raise
        except (OSError, http.client.HTTPException):
            if attempt == 2:
                raise
        time.sleep(2 * (attempt + 1))

def plain(s):
    """HTML to text. Block tags become line breaks, so separate points stay separate."""
    s = html.unescape(html.unescape(s or ""))
    s = re.sub(r"(?is)<(script|style).*?</\1>", " ", s)
    s = re.sub(r"(?i)<br\s*/?>|</?(p|div|li|ul|ol|h[1-6]|tr|table)\b[^>]*>", "\n", s)
    s = html.unescape(re.sub(r"<[^>]+>", " ", s))
    return re.sub(r"\s*\n\s*", "\n", re.sub(r"[^\S\n]+", " ", s)).strip()

def to_date(v):
    try:
        if isinstance(v, (int, float)):
            return datetime.fromtimestamp(v / 1000, timezone.utc).date()
        return date.fromisoformat(str(v)[:10])
    except (ValueError, OSError):
        try:
            return datetime.strptime(re.sub(r"\s+", " ", str(v)), "%B %d, %Y").date()
        except ValueError:
            return None

def norm(s):
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()

def title_ok(t):
    return bool(ROLE.search(t)) and not BAD_TITLE.search(t)

def place(loc):
    """'yes' = one of your cities, 'remote' = remote in India, 'unclear' = only says India, None = elsewhere."""
    if re.search(r"pakistan", loc, re.I):
        return None
    if CITY.search(loc):
        return "yes"
    if re.search(r"\bremote\b|work from home|anywhere", loc, re.I) and re.search(r"\bindia\b", loc, re.I):
        return "remote" if P.get("include_remote_india") else None
    return "unclear" if norm(loc) in ("india", "india india", "in") else None

def job(company, title, loc, jid, url, text, posted, status="OPEN"):
    return dict(company=company, title=title.strip(), location=loc.strip(" ,"), id=str(jid or ""), url=url,
                text=text[:15000], posted=posted.isoformat() if posted else "", status=status)


# ---------- Cache: a job page is downloaded once, not every day ----------
_cache = {}

def fetch_new(items, load):
    """items = [(cache key, argument)]. Returns the jobs, downloading only pages not seen before."""
    def one(item):
        k, arg = item
        if k not in _cache:
            _cache[k] = {"job": load(arg)}
        _cache[k]["used"] = date.today().isoformat()
        return _cache[k]["job"]
    return [j for j in DETAILS.map(one, items) if j]

def save_cache():
    old = (date.today() - timedelta(days=7)).isoformat()
    save_json(CACHE, {k: v for k, v in _cache.items() if v.get("used", "") >= old})


# ---------- Company feeds (the employers' own systems) ----------
def greenhouse(c):
    base = f"https://boards-api.greenhouse.io/v1/boards/{c['id']}/jobs"
    def load(j):
        x = http_json(f"{base}/{j['id']}")
        return job(c["name"], j["title"], (j.get("location") or {}).get("name") or "",
                   j.get("requisition_id") or j["id"], j["absolute_url"], plain(x.get("content")),
                   to_date(j.get("first_published") or x.get("first_published") or j.get("updated_at")))
    return fetch_new([(f"gh/{c['id']}/{j['id']}/{j.get('updated_at')}", j) for j in http_json(base).get("jobs", [])
                      if title_ok(j["title"]) and place((j.get("location") or {}).get("name") or "")], load)

def lever(c):
    out = []
    for j in http_json(f"https://api.lever.co/v0/postings/{c['id']}?mode=json"):
        cat = j.get("categories") or {}
        locs = ", ".join(cat.get("allLocations") or [cat.get("location") or ""])
        if j.get("workplaceType") == "remote" and "remote" not in locs.lower():
            locs += " (Remote)"
        if not title_ok(j["text"]) or not place(locs) or re.search("intern|contract", cat.get("commitment") or "", re.I):
            continue
        body = "\n".join([j.get("descriptionPlain") or ""]
                         + [f"{x.get('text', '')}\n{plain(x.get('content'))}" for x in j.get("lists", [])]
                         + [j.get("additionalPlain") or ""])
        out.append(job(c["name"], j["text"], locs, j["id"], j["hostedUrl"], plain(body), to_date(j.get("createdAt"))))
    return out

def smartrecruiters(c):
    base, items, offset = f"https://api.smartrecruiters.com/v1/companies/{c['id']}/postings", [], 0
    def loc_of(j):
        loc = j.get("location") or {}
        city = loc.get("city") or ""
        return f"{city}, India (Remote)" if loc.get("remote") and not CITY.search(city) else city
    while offset < 1000:
        d = http_json(f"{base}?country=in&limit=100&offset={offset}")
        items += [(f"sr/{c['id']}/{j['id']}", j) for j in d.get("content", [])
                  if title_ok(j["name"]) and place(loc_of(j))]
        offset += 100
        if offset >= d.get("totalFound", 0):
            break
    def load(j):
        x = http_json(f"{base}/{j['id']}")
        secs = ((x.get("jobAd") or {}).get("sections") or {}).values()
        return job(c["name"], j["name"], loc_of(j), j.get("refNumber") or j["id"],
                   x.get("postingUrl") or f"https://jobs.smartrecruiters.com/{c['id']}/{j['id']}",
                   plain("\n".join((s or {}).get("text") or "" for s in secs)), to_date(j.get("releasedDate")))
    return fetch_new(items, load)

def workday(c):
    root = f"https://{c['id']}.{c['host']}.myworkdayjobs.com"
    api, found = f"{root}/wday/cxs/{c['id']}/{c['site']}", {}
    def search(q):
        return http_json(f"{api}/jobs", {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": q}).get("jobPostings", [])
    queries = [f"{w} {city}" for city in P["cities"] for w in ("java", "software engineer", "associate software engineer", "graduate")]
    for i, q in enumerate(queries):
        if i:
            time.sleep(0.5)
        for j in search(q):
            loc = j.get("locationsText") or ""
            if j.get("externalPath") and title_ok(j.get("title", "")) and (place(loc) or re.match(r"\d+ Loc", loc)):
                found[j["externalPath"]] = j
    def load(path):
        x = http_json(api + path).get("jobPostingInfo") or {}
        if x.get("canApply") is False:
            return None
        return job(c["name"], x.get("title") or found[path]["title"],
                   ", ".join([x.get("location") or ""] + (x.get("additionalLocations") or [])), x.get("jobReqId"),
                   x.get("externalUrl") or f"{root}/{c['site']}{path}", plain(x.get("jobDescription")), to_date(x.get("startDate")))
    return fetch_new([(f"wd/{c['id']}{p}", p) for p in found], load)

def amazon(c):
    found = {}
    for q in ("software development engineer", "software engineer graduate", "java developer"):
        u = urllib.parse.urlencode({"base_query": q, "normalized_country_code[]": "IND", "result_limit": 100, "sort": "recent"})
        for j in http_json(f"https://www.amazon.jobs/en/search.json?{u}").get("jobs", []):
            loc = j.get("normalized_location") or j.get("location") or ""
            if title_ok(j["title"]) and place(loc):
                text = plain("\n".join(j.get(k) or "" for k in ("description", "basic_qualifications", "preferred_qualifications")))
                found[j["job_path"]] = job(c["name"], j["title"], loc, j.get("id_icims"), "https://www.amazon.jobs" + j["job_path"],
                                           text, to_date(j.get("posted_date")))
    return list(found.values())

def adzuna(cfg):
    """Optional wider search. Results are a job board's copy, so they are labelled UNCONFIRMED."""
    def one(q):
        u = urllib.parse.urlencode({"app_id": cfg["adzuna_app_id"], "app_key": cfg["adzuna_app_key"], "what": q[1],
                                    "where": q[0], "max_days_old": MAX_DAYS, "results_per_page": 50, "sort_by": "date"})
        return http_json(f"https://api.adzuna.com/v1/api/jobs/in/search/1?{u}").get("results", [])
    main = P["must_mention_one_of"][0]
    queries = [(city, what) for city in P["cities"] for what in
               (f"{main} fresher", "software engineer fresher", "junior full stack developer", "graduate engineer trainee")]
    out = {}
    for q, rows in zip(queries, DETAILS.map(one, queries)):
        for j in rows:
            t = plain(j.get("title"))
            if title_ok(t):
                out[j["id"]] = job((j.get("company") or {}).get("display_name") or "Company not named", t,
                                   (j.get("location") or {}).get("display_name") or q[0], j["id"], j["redirect_url"],
                                   plain(j.get("description")), to_date(j.get("created")), "UNCONFIRMED")
    return list(out.values())

def ashby(c):
    out = []
    for j in http_json(f"https://api.ashbyhq.com/posting-api/job-board/{c['id']}").get("jobs", []):
        if j.get("isListed") is False or re.search("intern|contract", j.get("employmentType") or "", re.I):
            continue
        locs = ", ".join(x for x in [j.get("location") or ""]
                         + [(s or {}).get("location") or "" for s in (j.get("secondaryLocations") or [])] if x)
        if j.get("isRemote") and "remote" not in locs.lower():
            locs += " (Remote)"
        if not title_ok(j.get("title") or "") or not place(locs):
            continue
        body = plain(j.get("descriptionPlain") or j.get("descriptionHtml") or "")
        url = j.get("jobUrl") or f"https://jobs.ashbyhq.com/{c['id']}/{j.get('id', '')}"
        out.append(job(c["name"], j["title"], locs, j.get("id"), url, body, to_date(j.get("publishedAt"))))
    return out

FEEDS = {"greenhouse": greenhouse, "lever": lever, "smartrecruiters": smartrecruiters, "workday": workday, "amazon": amazon, "ashby": ashby}

def run_feed(c):
    try:
        return c, FEEDS[c["type"]](c), None
    except Exception as e:                      # one broken feed must never stop the report
        return c, [], f"{type(e).__name__}: {e}"

def collect(cfg):
    _cache.update(load_json(CACHE, {}))
    companies = load_json(HERE / "companies.json")
    fast = [c for c in companies if c["type"] != "workday"]
    slow = [c for c in companies if c["type"] == "workday"]
    with ThreadPoolExecutor(20) as ex:
        results = list(ex.map(run_feed, fast))
    for c in slow:                              # run Workday sequentially to avoid 429 rate limits
        results.append(run_feed(c))
        time.sleep(1)
    if cfg.get("adzuna_app_id") and cfg.get("adzuna_app_key"):
        try:
            results.append(({"name": "Adzuna"}, adzuna(cfg), None))
        except Exception as e:
            # the address holds the key, so only the error type is shown
            results.append(({"name": "Adzuna"}, [], type(e).__name__))
    save_cache()
    return results


# ---------- LinkedIn and Naukri: read from the job alert emails they send you, never from their websites ----------
LINKEDIN_JOB = re.compile(r"linkedin\.com/(?:comm/)?jobs/view/(?:[^/?\s]*?-)?(\d{6,})", re.I)
NAUKRI_JOB = re.compile(r"naukri\.com/(job-listings-[a-z0-9-]*?(\d{9,}))", re.I)
ALERT_HEAD = re.compile(r"job alert|new jobs?\b.*match|match(es|ing) your|your preferences|unsubscribe", re.I)
ALERT_NOISE = re.compile(r"^(new|easy apply|actively|be an early|be among|apply|promoted|hiring|this company|fast growing|view|save|share|"
                         r"posted|today|yesterday|just now|via|top applicant|not disclosed|early applicant|\d+\s*(school|company|connection|alumni)|"
                         r"[\d.,()\s+]*(reviews?|ratings?|days?|hours?|weeks?|applicants?)?( ago)?$)", re.I)
ELSEWHERE = re.compile(r"\b(india|pune|mumbai|chennai|delhi|noida|gurgaon|gurugram|kolkata|ahmedabad|kochi|coimbatore|jaipur|indore|"
                       r"chandigarh|mysuru|mysore|nagpur|vadodara|bhubaneswar|thiruvananthapuram|trivandrum|visakhapatnam|remote)\b", re.I)
YEARS = re.compile(r"\b(\d{1,2})\s*(?:-|\u2013|to)\s*(\d{1,2})\s*(?:yrs?|years?)\b", re.I)
LACS = re.compile(r"(\d+(?:\.\d+)?)\s*(?:(?:-|\u2013|to)\s*(\d+(?:\.\d+)?))?\s*(?:lacs?|lakhs?|lpa)\b", re.I)

class _Lines(HTMLParser):
    """Turns an email into [visible line, link of that line]."""
    BREAKS = {"a", "p", "div", "br", "tr", "td", "th", "table", "li", "ul", "h1", "h2", "h3", "h4", "h5", "h6"}
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.lines, self.text, self.link, self.skip = [], "", "", 0
    def flush(self):
        t = re.sub(r"[\s\u200b-\u200f\u034f\ufeff]+", " ", self.text).strip()
        if t:
            self.lines.append((t, self.link))
        self.text = ""
    def handle_starttag(self, tag, attrs):
        if tag in ("style", "script", "title"):
            self.skip += 1
        if tag in self.BREAKS:
            self.flush()
        if tag == "a":
            self.link = dict(attrs).get("href") or ""
    def handle_endtag(self, tag):
        if tag in ("style", "script", "title"):
            self.skip = max(0, self.skip - 1)
        if tag in self.BREAKS:
            self.flush()
        if tag == "a":
            self.link = ""
    def handle_data(self, data):
        if not self.skip:
            self.text += data

def html_lines(source):
    x = _Lines()
    x.feed(source)
    x.flush()
    return x.lines

def job_id(link):
    m = LINKEDIN_JOB.search(urllib.parse.unquote(link)) or NAUKRI_JOB.search(urllib.parse.unquote(link))
    return m.group(m.lastindex) if m else ""

def alert_cards(portal, text, source):
    """One email -> [(title, the lines under it, link)]. No filtering by fit here."""
    cards = {}
    if portal == "LinkedIn" and LINKEDIN_JOB.search(text):       # plain text: title, company, place, then "View job: link"
        block = []
        for line in (x.strip() for x in text.splitlines()):
            if LINKEDIN_JOB.search(line):
                if block:
                    top = next((i for i, x in enumerate(block) if ROLE.search(x)), 0)
                    cards.setdefault(LINKEDIN_JOB.search(line).group(1), (block[top], block[top + 1: top + 7], line))
                block = []
            elif re.match(r"[-_=]{5,}$", line) or ALERT_HEAD.search(line):
                block = []
            elif line and not re.search(r"https?://", line):
                block.append(line)
        if cards:
            return list(cards.values())
    lines = html_lines(source)
    for n, (line, link) in enumerate(lines):                     # HTML: a linked job title, then its details
        link = urllib.parse.unquote(link)
        if not link.startswith("http") or len(line) > 120 or not ROLE.search(line) or re.search(r"\bjobs\b", line, re.I) or ALERT_HEAD.search(line):
            continue
        if portal == "LinkedIn" and not LINKEDIN_JOB.search(link):
            continue
        jid, under = job_id(link), []
        for x, other in lines[n + 1: n + 9]:                     # stop where the next job begins
            if job_id(other) not in ("", jid) or (other and ROLE.search(x) and x != line):
                break
            under.append(x)
        cards.setdefault(jid or f"{line}|{under[:1]}", (line, under, link))
    return list(cards.values())

def alert_job(portal, card, day, private):
    """A card -> a job that fits, or None. Alerts carry no full ad, so there is no match score."""
    title, under, link = card
    parts = [x.strip() for line in under for x in re.split(r"\s+[\u00b7|\u2022]\s+", line) if x.strip()]
    slug, li = NAUKRI_JOB.search(link), LINKEDIN_JOB.search(link)
    hint = slug.group(1).replace("-", " ") if slug else ""       # Naukri links spell out the city and the years
    if not title_ok(title):
        return None
    named = {s for s, (p, _) in SKILL_RE.items() if p.search(title)}
    if named and not named & MY_SKILLS:                          # "PHP Developer" when PHP is not your skill
        return None
    years = next((m for m in map(YEARS.search, [hint] + parts) if m), None)
    if years and int(years.group(1)) > 1:
        return None
    pay = next((m for m in map(LACS.search, parts) if m), None)
    if pay and float(pay.group(2) or pay.group(1)) < P["min_salary_lpa"]:
        return None
    detail = [x for x in parts if not (ALERT_NOISE.match(x) or YEARS.search(x) or LACS.search(x))]
    is_place = lambda x: bool(place(x) or ELSEWHERE.search(x))
    company = ""
    if detail and not (is_place(detail[0]) and ("," in detail[0] or CITY.fullmatch(detail[0]) or ELSEWHERE.fullmatch(detail[0]))):
        company = detail.pop(0)                                  # the company always comes first
    where = next((x for x in detail if is_place(x)), "")         # the first place named is this job's place
    if portal == "Naukri" and re.match(r"(remote|work from home)\b", where, re.I):
        where = "Remote, India"
    if not where and is_place(hint):
        where = CITY.search(hint).group(0).title() if CITY.search(hint) else hint
    if where and not place(where):
        return None
    # Links are rebuilt without the tracking codes, because those can open the account they were sent to.
    if li:
        url, jid = f"https://www.linkedin.com/jobs/view/{li.group(1)}/", li.group(1)
    elif slug:
        url, jid = f"https://www.naukri.com/{slug.group(1)}", slug.group(2)
    else:
        host = (urllib.parse.urlparse(link).hostname or "").lower()
        url, jid = link, ""
        if not private or not (host == "naukri.com" or host.endswith(".naukri.com")):
            url = "https://www.google.com/search?" + urllib.parse.urlencode({"q": f"{title} {company} {where} {portal} job"})
    j = job(company or "Company not named", title, where or "Not shown in the alert", jid, url, "", day, portal)
    j["exp"] = f"{years.group(1)}-{years.group(2)} years" if years else "Not shown in the alert"
    j["salary"] = pay.group(0) if pay else "Not disclosed"
    j["why"] = [w for w, on in (("open the ad and confirm the skills" + ("" if years else " and experience"), True),
                                ("the city is not shown", not where), ("the company is not named, so be careful", not company)) if on]
    return j

def read_alerts(box, cfg):
    """Returns {'emails': n, 'cards': n, 'jobs': [...]} from the last 3 days of alert emails."""
    out = {"emails": 0, "cards": 0, "jobs": []}
    if not P.get("include_linkedin_naukri_alerts", True):
        return None
    private, unread = cfg["gmail"].strip().lower() == P["send_to"].strip().lower(), []
    for portal, domain, query in (
            ("LinkedIn", "linkedin.com", "{from:jobalerts-noreply@linkedin.com from:jobs-noreply@linkedin.com from:jobs-listings@linkedin.com}"),
            ("Naukri", "naukri.com", "from:naukri.com")):
        for m in gmail_search(box, f"newer_than:3d {query} -subject:application", 15, 600000):
            host = email.utils.parseaddr(m["sender"])[1].lower().rpartition("@")[2]
            if host != domain and not host.endswith("." + domain):
                continue
            try:
                day = email.utils.parsedate_to_datetime(m["msg"]["date"]).date()
            except (TypeError, ValueError):
                day = None
            source = body_of(m["msg"], ("html",))
            cards = alert_cards(portal, body_of(m["msg"], ("plain",)), source)
            out["emails"] += 1
            out["cards"] += len(cards)
            out["jobs"] += [j for j in (alert_job(portal, c, day, private) for c in cards) if j]
            if not cards and source:
                unread.append(f"=== {portal}: {m['subject']}\n" + "\n".join(
                    f"{t}  <{link.split('?')[0][:120]}>" if link else t for t, link in html_lines(source)[:150]))
    if out["emails"] and not out["cards"] and unread:            # helps to fix the reader if a site changes its email
        ALERT_SAMPLE.write_text("\n\n".join(unread[:4]), encoding="utf-8")
    return out


# ---------- Experience ----------
WORDS = dict(zip("one two three four five six seven eight nine ten".split(), range(1, 11)))
DASH = r"(?:-|\u2013|\u2014|to)"
SPAN = re.compile(rf"(?<![\d.])(\d{{1,2}})(?:\.\d+)?\s*(?:\+|plus|or more)?\s*(?:{DASH}\s*(\d{{1,2}})(?:\.\d+)?\s*\+?)?\s*"
                  r"(years?|yrs?|months?)\b", re.I)
ABOUT_COMPANY = re.compile(
    r"founders?|founded|\bwe (have|bring|are a)\b|we've|legacy|heritage|industry leader|trusted|serving|"
    r"\b(led|guided|mentored|backed) by\b|for (over|more than|nearly|the (past|last))|"
    r"\bour (team|company|engineers?|leaders?|leadership|mentors?|clients?|people)\b[^.]{0,40}\b(has|have|brings?|with|average)", re.I)
COMPANY_AGE = re.compile(r"\W*(of )?(excellence|innovation|history|legacy|heritage|service|in business)", re.I)
ASKS = re.compile(r"requir|minimum|\bmin\b|at least|\bmust\b|should have|you have|looking for|seeking|candidate|need", re.I)
OPTIONAL = re.compile(r"prefer|nice to have|good to have|a plus|bonus|desirable", re.I)

def min_years(text):
    """Highest minimum experience asked of the applicant, or None if the ad does not say.
    Years that describe the company, its founders, a degree or a bond are ignored."""
    text = re.sub(r"\b(" + "|".join(WORDS) + r")\b(?:\s*\(\d+\))?(?=\s*(?:\+|or more|to\s+\w+|-)?\s*(?:years?|yrs?)\b)",
                  lambda m: str(WORDS[m.group(1).lower()]), text, flags=re.I)
    text = re.sub(rf"\b\d{{1,2}}\s*months?\s*{DASH}\s*(\d{{1,2}})\s*(years?|yrs?)", r"0-\1 \2", text, flags=re.I)
    needed, optional, heading = [], [], ""
    for part in re.split(r"[\n;\u2022]+|(?<=[.!?])\s+(?=[A-Z0-9])", text):
        end = 0
        spans = list(SPAN.finditer(part))
        for n, m in enumerate(spans):
            before = part[max(end, m.start() - 90): m.start()]
            after = part[m.end(): min(m.end() + 70, spans[n + 1].start() if n + 1 < len(spans) else len(part))]
            end = m.end()
            if not re.search(r"experien|\bexp\b", before + after + heading, re.I):
                continue
            if re.match(r"\W*(degree|bachelor|course|program|bond|contract|agreement|ago|old|integrated)", after, re.I):
                continue
            if COMPANY_AGE.match(after) or (ABOUT_COMPANY.search(before) and not ASKS.search(before)):
                continue
            low = int(m.group(1))
            if m.group(3).lower().startswith("month"):
                low //= 12
            if re.search(r"(up\s*to|less than|(no|not) more than|max(imum)?( of)?|under|below)\W*$", before, re.I):
                low = 0
            if low <= 15:
                (optional if OPTIONAL.search(before + after) else needed).append(low)
        heading = part if len(part) < 40 else ""      # "Experience" on one line, "0-2 years" on the next
    lows = needed or optional
    return max(lows) if lows else None

def batch_excluded(text):
    """True when the ad names graduation years and yours is not one of them."""
    years = set()
    for m in re.finditer(r"\bbatch(?:es)?\b(?! (?:process|job|appl))|passing out|pass(?:ed)?[\s-]?out|graduating|"
                         r"year of graduation|graduates? of", text, re.I):
        near = text[max(0, m.start() - 40): m.end() + 40]
        for a, b in re.findall(r"\b(20[12]\d)\s*(?:-|\u2013|to)\s*(20[12]\d)\b", near):
            years.update(range(int(a), int(b) + 1))
        years.update(int(y) for y in re.findall(r"\b20[12]\d\b", near))
    return bool(years) and _year not in years

def salary(text):
    m = re.search(r"(?:\u20b9|rs\.?|inr)?\s*(\d{1,2}(?:\.\d+)?)\s*(?:(?:-|\u2013|to)\s*(\d{1,2}(?:\.\d+)?))?\s*(?:lpa|lakhs? per annum)", text, re.I)
    return (m.group(0).strip(), float(m.group(2) or m.group(1))) if m else (None, None)


# ---------- Match ----------
MAX_DAYS = int(P.get("max_days_old", 7))

def too_old(j):
    """True when the posting date is missing or older than max_days_old."""
    if not j.get("posted"):
        return True
    try:
        return (date.today() - date.fromisoformat(j["posted"])).days > MAX_DAYS
    except ValueError:
        return True

def assess(j):
    """Fill in the match details. Returns 'best', 'check' (worth a look, with the reason) or None."""
    t, where = j["text"], place(j["location"])
    if not where or not title_ok(j["title"]) or too_old(j) or batch_excluded(t) or NO_FRESHER.search(t):
        return None
    yrs, fresher = min_years(t), bool(FRESHER.search(t))
    entry = bool(ENTRY_TITLE.search(j["title"])) or fresher
    if yrs is not None and yrs > 1:
        return None
    j["salary"], top = salary(t)
    if top is not None and top < P["min_salary_lpa"]:
        return None
    # the employer's own name is removed, so a job at Postman does not count as the skill "postman"
    text = re.sub(re.escape(j["company"]), " ", f"{j['title']}\n{t}", flags=re.I)
    asked = {s: w for s, (p, w) in SKILL_RE.items() if p.search(text)}
    if not CORE & set(asked):
        return None
    ranked = sorted(asked, key=lambda s: -asked[s])
    j["have"], j["gaps"] = [s for s in ranked if s in MY_SKILLS], [s for s in ranked if s not in MY_SKILLS]
    # +3 keeps an ad that names only one or two skills from scoring 100%
    j["match"] = round(100 * sum(asked[s] for s in j["have"]) / (sum(asked.values()) + 3))
    if j["match"] < P["check_match_percent"]:
        return None
    j["exp"] = ("Freshers welcome" if fresher and yrs is None else "0+ years" if yrs == 0 else
                "1 year, freshers accepted" if yrs == 1 and fresher else "1+ year asked" if yrs == 1 else
                "Entry-level title" if entry else "Not stated in the ad")
    j["why"] = [w for w, on in (
        ("asks for 1 year of experience", yrs == 1 and not fresher),
        ("experience is not stated, so read the ad first", yrs is None and not entry),
        ("lower skill match", j["match"] < P["best_match_percent"]),
        ("the ad only says India, so confirm the city", where == "unclear")) if on]
    return "check" if j["why"] else "best"

def key(j):
    return f"{norm(j['company'])}|{norm(j['title'])}|{norm(j['id'])}"

def rank(j):
    fresh = j["posted"] >= (date.today() - timedelta(days=7)).isoformat()
    return (j["match"] + (10 if fresh else 0), j["status"] == "OPEN", j["posted"])

def pick(pool, room):
    """Best first, spread across companies; the per-company limit is dropped if the email would fall short."""
    chosen, later, count = [], [], {}
    for j in pool:
        c = norm(j["company"])
        count[c] = count.get(c, 0) + 1
        (chosen if count[c] <= PER_COMPANY else later).append(j)
    return (chosen + later)[:max(room, 0)]

def choose(results, alert_jobs, seen, applied, skip):
    """Returns (best, check, from alerts, still open, number of new jobs waiting for tomorrow)."""
    today, taken, unfit = date.today(), set(), set()
    skip = [norm(s) for s in skip if norm(s)]
    new, again = {"best": [], "check": []}, []
    for _, jobs, _ in results:
        for j in jobs:
            same = (norm(j["company"]), norm(j["title"]))
            if same in taken or any(s in norm(j["id"]) for s in skip):
                continue
            tier = assess(j)
            if not tier:
                unfit.add(same)
            if not tier or has_applied(j, applied):
                continue
            taken.add(same)
            old = seen.get(key(j))
            if old:
                first, last = (date.fromisoformat(old[k]) for k in ("first", "last"))
                if (today - first).days <= REMIND_DAYS and (today - last).days >= 2:
                    j["first_sent"], j["last_sent"] = old["first"], old["last"]
                    again.append(j)
            else:
                new[tier].append(j)
    portal = []
    for j in alert_jobs:                         # the employer's own ad wins over a copy in an alert
        same = (norm(j["company"]), norm(j["title"]))
        if same in taken | unfit or key(j) in seen or too_old(j) or any(s in norm(j["id"]) for s in skip) or has_applied(j, applied):
            continue
        taken.add(same)
        portal.append(j)
    portal.sort(key=lambda j: (bool(ENTRY_TITLE.search(j["title"])) or j["exp"].startswith("0"), j["posted"]), reverse=True)
    portal = pick(portal, int(P.get("alert_jobs_per_email", 10)))
    size = int(P["jobs_per_email"])
    for pool in new.values():
        pool.sort(key=rank, reverse=True)
    best = pick(new["best"], size)
    check = pick(new["check"], size - len(best))
    again.sort(key=lambda j: (j["last_sent"], -j["match"]))
    waiting = len(new["best"]) + len(new["check"]) - len(best) - len(check)
    return best, check, portal, pick(again, size - len(best) - len(check) - len(portal)), waiting


# ---------- Gmail (read-only) ----------
def body_of(msg, order):
    try:
        part = msg.get_body(preferencelist=order)
        return part.get_content() if part else ""
    except Exception:                            # an odd email must never stop the report
        return ""

def gmail_search(box, query, limit=80, size=100000):
    _, data = box.uid("SEARCH", "X-GM-RAW", '"' + query.replace('"', '\\"') + '"')
    uids = (data[0] or b"").split()[-limit:]
    if not uids:
        return []
    # one request for all of them; PEEK does not mark mail as read; the size limit skips attachments
    _, rows = box.uid("FETCH", b",".join(uids).decode(), f"(BODY.PEEK[]<0.{size}>)")
    out = []
    for raw in (r[1] for r in rows if isinstance(r, tuple)):
        m = email.message_from_bytes(raw, policy=email.policy.default)
        out.append(dict(subject=str(m["subject"] or ""), sender=str(m["from"] or ""), msg=m))
    return out[::-1]                             # newest first

def read_gmail(cfg, want_reports):
    box = imaplib.IMAP4_SSL("imap.gmail.com", timeout=40)
    try:
        box.login(cfg["gmail"], cfg["app_password"])
        box.select("INBOX", readonly=True)
        # old reports are only needed when state.json is missing
        old = gmail_search(box, 'newer_than:60d subject:"Daily Job Report"') if want_reports else []
        applied = gmail_search(box, 'newer_than:60d -subject:"Daily Job Report" {subject:"your application" '
                                    'subject:"application received" subject:"thank you for applying" '
                                    'subject:"thanks for applying" subject:"application submitted"}')
        urgent = gmail_search(box, 'newer_than:7d {subject:interview subject:assessment subject:shortlisted '
                                   'subject:"online test" subject:"coding test" subject:deadline} -subject:"Daily Job Report"', 10)
        try:
            alerts = read_alerts(box, cfg)
        except Exception as e:                   # a problem with alerts must not lose the rest
            print(f"Job alert emails could not be read ({type(e).__name__}).")
            alerts = {"emails": 0, "cards": 0, "jobs": []}
    finally:
        try: box.logout()
        except Exception: pass
    mailed = set()
    for m in old:
        mailed.update(html.unescape(u) for u in re.findall(r'href="([^"]+)"', body_of(m["msg"], ("html",))))
    # LinkedIn adds "similar jobs" under its confirmation; those are not jobs you applied to
    applied = [f" {norm(m['subject'] + ' ' + m['sender'] + ' ' + re.split(r'(?i)similar jobs|jobs you may|recommended', plain(body_of(m['msg'], ('plain', 'html'))))[0])} "
               for m in applied]
    for m in urgent:
        m["when"] = deadline(plain(body_of(m.pop("msg"), ("plain", "html"))))
    return mailed, applied, urgent, alerts

def has_applied(j, applied):
    jid, company, title = norm(j["id"]), norm(j["company"]), norm(j["title"])
    return any((len(jid) >= 5 and f" {jid} " in b) or (f" {company} " in b and f" {title} " in b) for b in applied)

def deadline(text):
    m = re.search(r"(?:deadline|last date|expires?|complete (?:it |the \w+ )?(?:by|before|within)|due (?:by|on)|"
                  r"scheduled (?:for|on))[^.\n]{0,70}", text, re.I)
    return m.group(0).strip() if m else "No date found. Open the email."


# ---------- Report ----------
def nice(d):
    return date.fromisoformat(d).strftime("%d %b %Y") if d else "Not given"

LABELS = {"sql": "SQL", "mysql": "MySQL", "postgresql": "PostgreSQL", "rest api": "REST API", "html": "HTML", "css": "CSS",
          "jdbc": "JDBC", "jsp": "JSP", "javascript": "JavaScript", "typescript": "TypeScript", "aws": "AWS", "gcp": "GCP",
          "node.js": "Node.js", "mongodb": "MongoDB", "ci/cd": "CI/CD", "junit": "JUnit", "php": "PHP", "c#/.net": "C#/.NET",
          "sap/abap": "SAP/ABAP"}

def names(skills):
    return ", ".join(LABELS.get(s, s.title()) for s in skills)

def fields(j):
    rows = [("Location", j["location"]), ("Experience", j["exp"]), ("Salary", j["salary"] or "Not disclosed")]
    if "match" in j:
        rows += [("Posted", nice(j["posted"])), ("You have", names(j["have"][:8])),
                 ("To learn", names(j["gaps"][:5]) or "Nothing extra named in the ad")]
    else:
        rows += [("Alert date", nice(j["posted"]))]
    rows.append(("Job ID", j["id"] or "Not given"))
    if j.get("why"):
        why = "; ".join(j["why"])
        rows.insert(0, ("Check first", why[0].upper() + why[1:]))
    if j.get("first_sent"):
        rows.insert(0, ("First sent", nice(j["first_sent"])))
    if j["status"] == "UNCONFIRMED":
        rows.append(("Source", "Adzuna job board. Confirm on the company site."))
    return rows

MAIL_STYLE = """<meta name="color-scheme" content="light dark">
<meta name="supported-color-schemes" content="light dark">
<style>
  body { margin:0; padding:0; background:#f1f5f9; -webkit-font-smoothing:antialiased; }
  @media (max-width:520px) {
    .djr-pad { padding:12px !important; }
    .djr-hero { padding:20px 18px !important; }
    .djr-stat-cell { padding:8px 2px !important; }
    .djr-stat-num { font-size:18px !important; }
    .djr-stat-lbl { font-size:10px !important; }
  }
  @media (prefers-color-scheme: dark) {
    body, .djr-bg { background:#0b1120 !important; }
    .djr-card { background:#111827 !important; border-color:#1f2937 !important; }
    .djr-card-head { background:#162032 !important; border-bottom-color:#1f2937 !important; }
    .djr-stat { background:#111827 !important; border-color:#1f2937 !important; }
    .djr-title { color:#f8fafc !important; }
    .djr-text { color:#e2e8f0 !important; }
    .djr-muted { color:#94a3b8 !important; }
    .djr-note { background:#172554 !important; border-color:#1e3a8a !important; color:#bfdbfe !important; }
    .djr-urgent { background:#2a121b !important; border-color:#881337 !important; }
    .djr-check { background:#29200a !important; border-color:#78350f !important; color:#fde68a !important; }
    .djr-chip-have { background:#064e3b !important; border-color:#065f46 !important; color:#a7f3d0 !important; }
    .djr-chip-gap { background:#1e293b !important; border-color:#334155 !important; color:#cbd5e1 !important; }
    .djr-badge-count { background:#1e293b !important; color:#e2e8f0 !important; }
    .djr-btn { background:#3b82f6 !important; color:#ffffff !important; }
    .djr-divider { border-top-color:#1f2937 !important; }
  }
</style>"""

def mail_page(title, body):
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{html.escape(title)}</title>{MAIL_STYLE}</head>'
            f'<body style="margin:0;padding:0;background:#f1f5f9">{body}</body></html>')

def skill_chips(skills, cls, bg, border, fg):
    e = html.escape
    return " ".join(
        f'<span class="{cls}" style="display:inline-block;margin:2px 4px 2px 0;padding:2px 8px;'
        f'background:{bg};border:1px solid {border};border-radius:999px;font-size:12px;'
        f'line-height:1.4;font-weight:500;color:{fg}">{e(LABELS.get(s, s.title()))}</span>'
        for s in skills
    )

def build(urgent, best, check, portal, again, waiting, failed, gmail_note):
    """Returns subject, HTML body and plain-text body."""
    e, today = html.escape, date.today()
    new = len(best) + len(check) + len(portal)
    subject = f"Daily Job Report - {today:%d %b %Y} - {new} new job{'' if new == 1 else 's'}"
    size, notes = int(P["jobs_per_email"]), []
    if new + len(again) < size:
        notes.append(f"Only {new + len(again)} suitable jobs were open today, so this is short of {size}. "
                     "Nothing unsuitable was added to fill the gap.")
    if waiting:
        notes.append(f"{waiting} more matching job{'' if waiting == 1 else 's'} found. The strongest come tomorrow.")
    if gmail_note:
        notes.append(gmail_note)
    sections = [
        ("Best matches", "Open to freshers, with a strong skill match.", best, "#059669"),
        ("Worth checking", "Could fit, but read the point marked \u201cCheck first\u201d.", check, "#d97706"),
        ("From LinkedIn and Naukri", "Taken from your job alert emails. No match score, because alerts do not include the full ad.", portal, "#0284c7"),
        ("Still open", "Sent earlier and still accepting applications.", again, "#7c3aed"),
    ]
    where_tag = ", ".join(P["cities"]) + (" + Remote" if P.get("include_remote_india") else "")
    font = "-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Arial,Helvetica,sans-serif"

    h = [
        f'<div class="djr-bg djr-pad" style="background:#f1f5f9;padding:24px 14px;font-family:{font};font-size:14px;line-height:1.5;color:#0f172a">',
        '<div style="max-width:660px;margin:0 auto">',
        # Hero header banner
        '<table role="presentation" width="100%" cellspacing="0" cellpadding="0" '
        'style="border-collapse:separate;border-spacing:0;border-radius:14px;overflow:hidden;'
        'background:#1e3a8a;background-image:linear-gradient(135deg,#1e1b4b 0%,#1d4ed8 100%)">'
        '<tr><td class="djr-hero" style="padding:26px 24px 22px">'
        '<div style="font-size:11px;font-weight:600;letter-spacing:0.08em;text-transform:uppercase;color:#93c5fd">Automated Job Digest</div>'
        '<h1 style="margin:6px 0 4px;font-size:26px;line-height:1.2;font-weight:700;color:#ffffff">Daily Job Report</h1>'
        f'<div style="font-size:13px;color:#dbeafe">{today:%A, %d %B %Y}</div>'
        f'<div style="margin-top:12px"><span style="display:inline-block;padding:4px 10px;border-radius:999px;'
        f'background:rgba(255,255,255,0.16);color:#f8fafc;font-size:12px;font-weight:500">'
        f'Last {MAX_DAYS} day{"" if MAX_DAYS == 1 else "s"} &middot; {e(where_tag)}</span></div>'
        '</td></tr></table>',
        # Summary KPI cards
        '<table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="border-collapse:separate;border-spacing:6px 0;margin:14px 0 10px;width:100%"><tr>',
    ]
    stats = (
        ("Best", len(best), "#059669"),
        ("Check", len(check), "#d97706"),
        ("Alerts", len(portal), "#0284c7"),
        ("Open", len(again), "#7c3aed"),
        ("Urgent", len(urgent), "#e11d48"),
    )
    for label, count, color in stats:
        num_color = color if count else "#94a3b8"
        h.append(
            f'<td class="djr-stat djr-stat-cell" width="20%" align="center" '
            f'style="background:#ffffff;border:1px solid #e2e8f0;border-radius:10px;padding:12px 4px">'
            f'<div class="djr-stat-num" style="font-size:22px;font-weight:700;line-height:1.1;color:{num_color}">{count}</div>'
            f'<div class="djr-stat-lbl djr-muted" style="font-size:11px;font-weight:500;color:#64748b;margin-top:3px">{label}</div></td>'
        )
    h.append("</tr></table>")

    txt = [f"DAILY JOB REPORT - {today:%A, %d %B %Y}",
           f"Best matches: {len(best)} | Worth checking: {len(check)} | LinkedIn, Naukri: {len(portal)} | Still open: {len(again)} | Urgent emails: {len(urgent)}"]

    for n in notes:
        h.append(f'<div class="djr-note" style="margin:8px 0;padding:10px 14px;background:#eef2ff;'
                 f'border:1px solid #c7d2fe;border-left:3px solid #4f46e5;border-radius:8px;'
                 f'font-size:13px;color:#312e81">{e(n)}</div>')
        txt.append(n)

    if urgent:
        h.append(
            '<div style="margin:24px 0 10px">'
            '<span class="djr-title" style="font-size:17px;font-weight:700;color:#0f172a">Urgent emails</span> '
            f'<span style="display:inline-block;margin-left:6px;padding:2px 8px;border-radius:999px;'
            f'background:#ffe4e6;color:#be123c;font-size:12px;font-weight:600;vertical-align:middle">{len(urgent)}</span>'
            '<div class="djr-muted" style="font-size:13px;color:#64748b;margin-top:2px">Interviews, tests, and deadlines from the last 7 days.</div>'
            '</div>'
        )
        txt.append("\nURGENT EMAILS, LAST 7 DAYS")
        for m in urgent:
            h.append(
                '<table role="presentation" width="100%" cellspacing="0" cellpadding="0" '
                'style="border-collapse:separate;border-spacing:0;margin-bottom:10px">'
                '<tr><td class="djr-urgent" style="padding:12px 14px;background:#fff1f2;'
                'border:1px solid #fecdd3;border-left:4px solid #e11d48;border-radius:10px">'
                f'<div class="djr-title" style="font-size:14px;font-weight:700;color:#0f172a">{e(m["subject"])}</div>'
                f'<div class="djr-muted" style="font-size:12px;color:#64748b;margin-top:2px">{e(m["sender"])}</div>'
                f'<div style="font-size:13px;color:#be123c;font-weight:500;margin-top:6px">{e(m["when"])}</div>'
                '</td></tr></table>'
            )
            txt.append(f"- {m['subject']}\n  {m['sender']}\n  {m['when']}")

    n = 0
    for head, about, jobs, accent in sections:
        if not jobs:
            continue
        h.append(
            '<div style="margin:26px 0 12px">'
            f'<span style="display:inline-block;width:8px;height:8px;border-radius:999px;background:{accent};'
            'margin-right:7px;vertical-align:middle"></span>'
            f'<span class="djr-title" style="font-size:17px;font-weight:700;color:#0f172a;vertical-align:middle">{e(head)}</span> '
            f'<span class="djr-badge-count" style="display:inline-block;margin-left:6px;padding:1px 8px;border-radius:999px;'
            f'background:#e2e8f0;color:#334155;font-size:12px;font-weight:600;vertical-align:middle">{len(jobs)}</span>'
            f'<div class="djr-muted" style="font-size:13px;color:#64748b;margin-top:3px">{e(about)}</div>'
            '</div>'
        )
        txt.append(f"\n{head.upper()} ({len(jobs)})")
        for j in jobs:
            n += 1
            url = j["url"] if re.match(r"https?://", j["url"]) else ""
            if "match" in j:
                big, small = f"{j['match']}%", "match"
                pill_bg, pill_fg = ("#dcfce7", "#166534") if j["match"] >= 60 else ("#fef3c7", "#92400e")
            else:
                big, small = j["status"], "job alert"
                pill_bg, pill_fg = "#e0f2fe", "#075985"
            txt.append(f"\n{n}. {j['title']} - {j['company']} ({big} {small})")

            rows = fields(j)
            for label, value in rows:
                txt.append(f"   {label}: {value}")
            check_msg = next((v for k, v in rows if k == "Check first"), "")
            meta_rows = [(k, v) for k, v in rows if k not in ("Check first", "You have", "To learn")]

            h.append(
                f'<table role="presentation" class="djr-card" width="100%" cellspacing="0" cellpadding="0" '
                f'style="border-collapse:separate;border-spacing:0;margin-bottom:14px;background:#ffffff;'
                f'border:1px solid #e2e8f0;border-top:3px solid {accent};border-radius:12px;overflow:hidden">'
                # Card header
                f'<tr><td class="djr-card-head" style="padding:14px 16px;background:#f8fafc;border-bottom:1px solid #e2e8f0">'
                f'<div class="djr-title" style="font-size:15px;font-weight:700;line-height:1.3;color:#0f172a">{n}. {e(j["title"])}</div>'
                f'<div class="djr-muted" style="font-size:13px;font-weight:500;color:#475569;margin-top:2px">{e(j["company"])}</div></td>'
                f'<td class="djr-card-head" align="right" valign="middle" width="90" '
                f'style="padding:14px 16px;background:#f8fafc;border-bottom:1px solid #e2e8f0;white-space:nowrap">'
                f'<span style="display:inline-block;padding:5px 10px;border-radius:999px;background:{pill_bg};color:{pill_fg};'
                f'font-size:14px;font-weight:700;line-height:1">{e(big)}</span>'
                f'<div class="djr-muted" style="font-size:10px;color:#64748b;margin-top:4px;text-transform:uppercase;letter-spacing:0.04em">{e(small)}</div>'
                f'</td></tr>'
                # Card body
                '<tr><td colspan="2" style="padding:14px 16px 16px">'
            )
            if check_msg:
                h.append(
                    f'<div class="djr-check" style="margin-bottom:12px;padding:8px 12px;background:#fffbeb;'
                    f'border:1px solid #fde68a;border-radius:8px;font-size:12px;font-weight:600;color:#92400e">'
                    f'Check first: {e(check_msg)}</div>'
                )
            h.append('<table role="presentation" width="100%" cellspacing="0" cellpadding="0">')
            for label, value in meta_rows:
                val_style = "font-family:ui-monospace,SFMono-Regular,Consolas,monospace;font-size:12px;color:#64748b;" if label == "Job ID" else "font-size:13px;color:#1e293b;"
                val_cls = "djr-muted" if label == "Job ID" else "djr-text"
                h.append(
                    f'<tr><td class="djr-muted" width="92" valign="top" style="padding:3px 10px 3px 0;font-size:12px;font-weight:500;color:#64748b">{e(label)}</td>'
                    f'<td class="{val_cls}" valign="top" style="padding:3px 0;{val_style}">{e(value)}</td></tr>'
                )
            if "match" in j:
                have_html = skill_chips(j["have"][:8], "djr-chip-have", "#ecfdf5", "#a7f3d0", "#065f46") or '<span class="djr-muted" style="font-size:12px;color:#64748b">None listed</span>'
                gap_html = skill_chips(j["gaps"][:5], "djr-chip-gap", "#f1f5f9", "#cbd5e1", "#334155") or '<span class="djr-muted" style="font-size:12px;color:#64748b">Nothing extra named</span>'
                h.append(
                    f'<tr><td class="djr-muted" width="92" valign="top" style="padding:7px 10px 3px 0;font-size:12px;font-weight:500;color:#64748b">You have</td>'
                    f'<td valign="top" style="padding:5px 0 3px">{have_html}</td></tr>'
                    f'<tr><td class="djr-muted" width="92" valign="top" style="padding:5px 10px 3px 0;font-size:12px;font-weight:500;color:#64748b">To learn</td>'
                    f'<td valign="top" style="padding:3px 0">{gap_html}</td></tr>'
                )
            h.append("</table>")
            if url:
                h.append(
                    f'<a class="djr-btn" href="{e(url, quote=True)}" '
                    f'style="display:inline-block;margin-top:14px;padding:10px 20px;background:#2563eb;'
                    f'color:#ffffff;text-decoration:none;border-radius:8px;font-size:13px;font-weight:600">'
                    f'View and apply &rarr;</a>'
                )
                txt.append(f"   Apply: {url}")
            h.append("</td></tr></table>")

    if not n:
        h.append(
            '<div class="djr-card djr-muted" style="padding:24px;text-align:center;background:#ffffff;'
            'border:1px solid #e2e8f0;border-radius:12px;color:#64748b;margin-top:14px">'
            'No suitable jobs were open today.</div>'
        )
        txt.append("\nNo suitable jobs were open today.")

    h.append('<div class="djr-divider djr-muted" style="margin-top:22px;padding-top:14px;border-top:1px solid #cbd5e1;font-size:12px;color:#64748b">')
    if failed:
        note = f"Company feeds that did not answer today ({len(failed)}): {', '.join(failed)}"
        h.append(f'<div style="margin-bottom:6px">{e(note)}</div>')
        txt.append("\n" + note)
    h.append(f'<div>Sent automatically by Daily Job Report &middot; Filter: last {MAX_DAYS} day{"" if MAX_DAYS == 1 else "s"}</div></div>')
    h.append("</div></div>")
    return subject, "\n".join(h), "\n".join(txt)

def send(cfg, subject, body, text):
    m = EmailMessage()
    m["Subject"], m["From"], m["To"] = subject, cfg["gmail"], P["send_to"]
    m.set_content(text)
    m.add_alternative(mail_page(subject, body), subtype="html")
    for wait in (30, 120, 300, 0):               # a short network drop should not cost the day's report
        try:
            with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=40) as s:
                s.login(cfg["gmail"], cfg["app_password"])
                s.send_message(m)
            return
        except smtplib.SMTPAuthenticationError:
            sys.exit("Gmail refused the app password. Create a new one and run: python job_report.py --setup")
        except (OSError, smtplib.SMTPException) as e:
            if not wait:
                raise
            print(f"Sending failed ({type(e).__name__}); trying again in {wait} seconds.")
            time.sleep(wait)

def wait_online(tries=20):
    for n in range(tries):
        try:
            socket.create_connection(("smtp.gmail.com", 465), timeout=10).close()
            return True
        except OSError:
            if n + 1 < tries:
                time.sleep(30)
    return False


# ---------- Settings and commands ----------
def load_cfg():
    p = configparser.ConfigParser(interpolation=None)
    p.read(SETTINGS, encoding="utf-8")
    return dict(p["settings"]) if p.has_section("settings") else {}

def setup():
    old = load_cfg()
    print(f"The report will be sent to {P['send_to']} (change this in profile.json).\n")
    print("Paste the 16-letter Gmail APP password, not your normal password.")
    print("Create one at https://myaccount.google.com/apppasswords (2-Step Verification must be on).\n")
    default = old.get("gmail", P["send_to"])
    gmail = input(f"Gmail address to send from [{default}]: ").strip() or default
    pw = getpass.getpass("App password (nothing shows while you type): ").replace(" ", "").strip() or old.get("app_password", "")
    print("\nRecommended: a free Adzuna key from https://developer.adzuna.com finds many more jobs. Press Enter twice to skip.")
    a = input("Adzuna app id: ").strip() or old.get("adzuna_app_id", "")
    k = input("Adzuna app key: ").strip() or old.get("adzuna_app_key", "")
    p = configparser.ConfigParser(interpolation=None)
    p["settings"] = dict(gmail=gmail, app_password=pw, adzuna_app_id=a, adzuna_app_key=k)
    with open(SETTINGS, "w", encoding="utf-8") as f:
        p.write(f)
    print("Saved to settings.ini. Keep that file private.")

def alert_note(alerts):
    if not alerts or alerts["cards"]:
        return ""
    if alerts["emails"]:
        return (f"{alerts['emails']} LinkedIn or Naukri emails arrived, but no jobs could be read from them. "
                "If this repeats, the details are in alert_sample.txt.")
    return "No LinkedIn or Naukri alert emails arrived in the last 3 days. The README shows how to turn them on."

def check(cfg):
    bad = 0
    for c, jobs, err in collect(cfg):
        bad += bool(err)
        fit = sum(1 for j in jobs if assess(j))
        print(f"{'FAIL' if err else 'ok  '} {c['name']:<20} {err or f'{len(jobs)} developer jobs in your cities, {fit} suitable'}")
    print(f"\n{bad} feed(s) failed. Fix the id in companies.json or delete that line." if bad else "\nEvery feed answered.")
    try:
        _, a, u, alerts = read_gmail(cfg, False)
        print(f"ok   Gmail: {len(a)} application emails, {len(u)} urgent emails")
        if alerts:
            print(f"{'ok  ' if alerts['cards'] else 'NOTE'} LinkedIn and Naukri: {alerts['emails']} alert emails in 3 days, "
                  f"{alerts['cards']} jobs read, {len(alerts['jobs'])} suitable")
            print(alert_note(alerts))
    except Exception as e:
        print(f"FAIL Gmail: {type(e).__name__}: {e}")

def load_state():
    s = load_json(STATE, {"seen": {}, "last_sent": ""})
    oldest = (date.today() - timedelta(days=120)).isoformat()
    seen = {k: v if isinstance(v, dict) else {"first": v, "last": v} for k, v in s["seen"].items()}   # reads the old format too
    return {"seen": {k: v for k, v in seen.items() if v["last"] >= oldest}, "last_sent": s["last_sent"]}

def main():
    if sys.stdout and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    ap = argparse.ArgumentParser()
    for f in ("setup", "check", "preview", "force"):
        ap.add_argument("--" + f, action="store_true")
    a, cfg = ap.parse_args(), load_cfg()
    if a.setup:
        return setup()
    if a.check:
        return check(cfg)
    ready = bool(cfg.get("gmail") and cfg.get("app_password"))
    if not ready and not a.preview:
        sys.exit("Run setup first: python job_report.py --setup")
    state, today, started = load_state(), date.today().isoformat(), time.time()
    if state["last_sent"] == today and not (a.force or a.preview):
        return print(f"{datetime.now():%Y-%m-%d %H:%M} today's report was already sent.")
    if not a.preview and not wait_online():
        sys.exit(f"{datetime.now():%Y-%m-%d %H:%M} no internet; the next scheduled run will try again.")

    mailed, applied, urgent, alerts, note = set(), [], [], None, ""
    with ThreadPoolExecutor(1) as ex:            # Gmail is read while the feeds load
        mail = ex.submit(read_gmail, cfg, not state["seen"]) if ready else None
        results = collect(cfg)
        if mail:
            try:
                mailed, applied, urgent, alerts = mail.result()
                note = alert_note(alerts)
            except Exception as e:
                note = f"Gmail could not be read today ({type(e).__name__}), so jobs you applied to may appear."
        else:
            note = "Gmail was not checked: no app password saved yet."
    failed = [c["name"] for c, _, err in results if err]
    if len(failed) == len(results):
        sys.exit(f"{datetime.now():%Y-%m-%d %H:%M} no feed answered; nothing was sent.")
    for _, jobs, _ in results:                   # state.json was lost: relearn it from the old emails
        for j in jobs:
            if j["url"] in mailed:
                state["seen"].setdefault(key(j), {"first": today, "last": today})
    best, extra, portal, again, waiting = choose(results, alerts["jobs"] if alerts else [], state["seen"], applied,
                                                 load_json(HERE / "skip_ids.json"))
    subject, body, text = build(urgent, best, extra, portal, again, waiting, failed, note)
    total = f"{len(best) + len(extra) + len(portal)} new ({len(portal)} from LinkedIn and Naukri) and {len(again)} still-open jobs"
    if a.preview:
        out = HERE / "preview.html"
        out.write_text(mail_page(subject, body), encoding="utf-8")
        webbrowser.open(out.as_uri())
        return print(f"Preview only, nothing emailed. {total}, {len(urgent)} urgent emails: {out}")
    send(cfg, subject, body, text)
    for j in best + extra + portal + again:               # remembered only after the email went out
        state["seen"].setdefault(key(j), {"first": today})["last"] = today
    state["last_sent"] = today
    save_json(STATE, state)
    print(f"{datetime.now():%Y-%m-%d %H:%M} sent {total} to {P['send_to']} in {time.time() - started:.0f} seconds")

if __name__ == "__main__":
    main()

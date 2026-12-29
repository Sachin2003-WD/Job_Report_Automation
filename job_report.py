"""Daily Job Report - runs on your own laptop. Python 3.9+, no packages to install.

  python job_report.py --setup      save your Gmail app password (once)
  python job_report.py --find       test the names in more_companies.txt and add the ones that answer
  python job_report.py --check      test every company feed and the Gmail login
  python job_report.py --preview    build both emails, open them, do NOT send them
  python job_report.py              send today's two emails now (each goes out once per day)
  python job_report.py --force      send again even if today's emails already went out
  python job_report.py --scheduled  used by Windows: gets ready early, then sends at send_time

Two emails go out every day: one with jobs from company career pages, one with jobs from job websites.
Who gets them, the skills, the cities and the limits are all in profile.json.
"""
import argparse, configparser, email, email.policy, email.utils, getpass, gzip, html, http.client, imaplib, json
import math, re, smtplib, socket, sys, time, urllib.error, urllib.parse, urllib.request, webbrowser
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage
from html.parser import HTMLParser
from pathlib import Path

HERE = Path(__file__).resolve().parent
SETTINGS, STATE, CACHE = HERE / "settings.ini", HERE / "state.json", HERE / "cache.json"
COMPANIES, FOUND, MORE = HERE / "companies.json", HERE / "my_companies.json", HERE / "more_companies.txt"
ALERT_SAMPLE = HERE / "alert_sample.txt"
PER_COMPANY = 3            # at most this many from one company, unless the email would fall short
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


MAX_EXP = int(P.get("max_experience_years", 3))                     # 3 means 0-1, 0-2 and 0-3 years are accepted
MIN_LPA = float(P.get("min_salary_lpa", 0))
MIN_MATCH = P.get("min_match_percent", P.get("check_match_percent", 40))
MAX_DAYS = int(P.get("max_days_old", 3))
REMIND_DAYS = int(P.get("reminder_days", 0))               # 0 = never bring back older "still open" jobs
SEND_TO = [P["send_to"]] + [x for x in P.get("also_send_to", []) if x.strip()]
SEND_TIME = P.get("send_time", "11:00")
BACKUP_TIMES = P.get("backup_times", ["12:00", "15:30", "20:30"])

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
    # weight 0 = listed under "Skills expected" but not counted in the match %
    "data structures": (r"data structures?|\bdsa\b", 0), "algorithms": (r"algorithms?\b", 0),
    "oop": (r"\boops?\b|object[\s-]oriented", 0), "dbms": (r"\bdbms\b", 0), "oracle": (r"\boracle\b", 0), "nosql": (r"no-?sql", 0),
    "graphql": (r"graphql", 0), "next.js": (r"next\.?\s?js", 0), "vue": (r"\bvue(?:\.?js)?\b", 0), "redux": (r"\bredux\b", 0),
    "bootstrap": (r"\bbootstrap\b", 0), "android": (r"\bandroid\b", 0), "flutter": (r"\bflutter\b", 0), "linux": (r"\blinux\b|\bunix\b", 0),
    "selenium": (r"selenium", 0), "terraform": (r"terraform", 0), "elasticsearch": (r"elastic\s?search", 0), "rabbitmq": (r"rabbit\s?mq", 0),
    "spark": (r"\bspark\b", 0), "agile": (r"\bagile\b|\bscrum\b", 0), "system design": (r"system design", 0), "django": (r"\bdjango\b", 0),
    "flask": (r"\bflask\b", 0), "design patterns": (r"design patterns?", 0),
}
MY_SKILLS = {s.lower().strip() for s in P["my_skills"]}
CORE = {s.lower().strip() for s in P["must_mention_one_of"]}
for _s in (MY_SKILLS | CORE) - set(SKILLS):          # a skill of yours that is not listed above
    SKILLS[_s] = (r"(?<!\w)" + re.escape(_s) + r"(?!\w)", 2)
SKILL_RE = {s: (re.compile(p, re.I), w or (1 if s in MY_SKILLS else 0)) for s, (p, w) in SKILLS.items()}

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
_year = int(P["batch_year"])
FRESHER = re.compile(r"\bfreshers?\b|fresh graduate|recent(ly)? graduate|new grad|"
                     rf"{_year} (batch|graduate|pass)|no (prior |previous )?(work )?experience (is )?(required|needed|necessary)", re.I)
FRESHER_TITLE = re.compile(r"\b(freshers?|graduate|trainee|new grad|entry[\s-]level|campus|early career)\b", re.I)
NO_FRESHER = re.compile(r"\b(no|not (for|open to|suitable for)) freshers?\b|\bfreshers?\b[^.,;\n]{0,15}\b(need not|cannot|can'?t|should not|"
                        r"(please )?(do not|don'?t)(?! need| require)|(are |is |will )?not (be )?(eligible|considered|accepted|allowed|suitable))\b", re.I)
# Parts of a title that look like a senior level but are not: "(0-2 yrs)", "Java 8", "Member of Technical Staff"
TITLE_YEARS = re.compile(r"[(\[]?\s*\b\d{1,2}(?:\.\d+)?\s*\+?\s*(?:(?:-|\u2013|to)\s*\d{1,2}(?:\.\d+)?\s*\+?\s*)?(?:years?|yrs?|months?)\b"
                         r"(?:\s*(?:of\s*)?exp\w*)?\s*[)\]]?|\b0\s*(?:-|\u2013|to)\s*[1-9]\b", re.I)
TITLE_VERSION = re.compile(r"\b(java|jdk|angular|python|spring boot|spring|react|vue|html|css|php)\s*-?\s*\d+(?:\.\d+)?\b", re.I)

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
    t = TITLE_VERSION.sub(r"\1 ", TITLE_YEARS.sub(" ", t))
    t = re.sub(r"member of (the )?technical staff", "member of technical", t, flags=re.I)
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
            try:
                _cache[k] = {"job": load(arg)}
            except Exception as e:                   # one broken page must not lose the company's other jobs
                return e
        _cache[k]["used"] = date.today().isoformat()
        return _cache[k]["job"]
    got = list(DETAILS.map(one, items))
    errors = [x for x in got if isinstance(x, Exception)]
    if errors and len(errors) == len(got):
        raise errors[0]
    return [x for x in got if x and not isinstance(x, Exception)]

def save_cache():
    old = (date.today() - timedelta(days=7)).isoformat()
    save_json(CACHE, {k: v for k, v in _cache.items() if v.get("used", "") >= old})

# ---------- Company feeds (the employers' own systems) ----------
def pay_line(low, high, currency, period):
    """A salary given as numbers -> a text line that salary() can read."""
    if not (low or high) or (currency or "INR").upper() != "INR":
        return ""
    low, high = int(float(low or high)), int(float(high or low))
    return f"Salary: INR {low} - {high} per {'month' if 'month' in str(period or '').lower() else 'annum'}\n"

def greenhouse(c):
    base = f"https://boards-api.greenhouse.io/v1/boards/{c['id']}/jobs"
    def load(j):
        x = http_json(f"{base}/{j['id']}")
        if str(x.get("status") or "").lower() in ("closed", "filled", "archived", "draft"):
            return None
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
        pay = j.get("salaryRange") or {}
        out.append(job(c["name"], j["text"], locs, j["id"], j["hostedUrl"],
                       pay_line(pay.get("min"), pay.get("max"), pay.get("currency"), pay.get("interval")) + plain(body), to_date(j.get("createdAt"))))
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
        if x.get("active") is False or str(x.get("status") or "").lower() in ("closed", "cancelled", "canceled", "filled", "expired"):
            return None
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
        end = to_date(x.get("endDate"))
        if x.get("canApply") is False or (end and end < date.today()):
            return None
        if re.search(r"closed|filled|expired", str(x.get("jobStatus") or ""), re.I):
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
    """Optional wider search. Results are a job board's copy, so they go in the job websites email."""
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
            company = ((j.get("company") or {}).get("display_name") or "").strip()
            if title_ok(t) and not bad_company(company):
                out[j["id"]] = job(company, t,
                                   (j.get("location") or {}).get("display_name") or q[0], j["id"], j["redirect_url"],
                                   ("" if str(j.get("salary_is_predicted")) == "1" else pay_line(j.get("salary_min"), j.get("salary_max"), "INR", "year"))
                                   + plain(j.get("description")), to_date(j.get("created")), "Adzuna")
    return list(out.values())

def ashby(c):
    out = []
    for j in http_json(f"https://api.ashbyhq.com/posting-api/job-board/{c['id']}?includeCompensation=true").get("jobs", []):
        if j.get("isListed") is False or re.search("intern|contract", j.get("employmentType") or "", re.I):
            continue
        locs = ", ".join(x for x in [j.get("location") or ""]
                         + [(s or {}).get("location") or "" for s in (j.get("secondaryLocations") or [])] if x)
        if j.get("isRemote") and "remote" not in locs.lower():
            locs += " (Remote)"
        if not title_ok(j.get("title") or "") or not place(locs):
            continue
        pay = (j.get("compensation") or {}).get("compensationTierSummary") or ""
        body = (f"Salary: {pay}\n" if pay else "") + plain(j.get("descriptionPlain") or j.get("descriptionHtml") or "")
        url = j.get("jobUrl") or f"https://jobs.ashbyhq.com/{c['id']}/{j.get('id', '')}"
        out.append(job(c["name"], j["title"], locs, j.get("id"), url, body, to_date(j.get("publishedAt"))))
    return out

def workable(c):
    out = []
    for j in http_json(f"https://apply.workable.com/api/v1/widget/accounts/{c['id']}?details=true").get("jobs", []):
        loc = ", ".join(x for x in (j.get("city"), j.get("state"), j.get("country")) if x) + (" (Remote)" if j.get("telecommuting") else "")
        if title_ok(j.get("title") or "") and place(loc) and not re.search("intern|contract", j.get("employment_type") or "", re.I):
            out.append(job(c["name"], j["title"], loc, j.get("code") or j.get("shortcode"), j.get("url") or j.get("shortlink") or "",
                           plain(j.get("description")), to_date(j.get("published_on") or j.get("created_at"))))
    return out

def recruitee(c):
    out = []
    for j in http_json(f"https://{c['id']}.recruitee.com/api/offers/").get("offers", []):
        if str(j.get("status") or "published").lower() != "published":
            continue
        close_at = to_date(j.get("close_at") or j.get("closed_at"))
        if close_at and close_at < date.today():
            continue
        loc = (j.get("location") or ", ".join(x for x in (j.get("city"), j.get("country")) if x)) + (" (Remote)" if j.get("remote") else "")
        if title_ok(j.get("title") or "") and place(loc) and not re.search("intern|contract", j.get("employment_type_code") or "", re.I):
            pay = j.get("salary") or {}
            out.append(job(c["name"], j["title"], loc, j.get("id"), j.get("careers_url") or "",
                           pay_line(pay.get("min"), pay.get("max"), pay.get("currency"), pay.get("period"))
                           + plain(f"{j.get('description') or ''}\n{j.get('requirements') or ''}"), to_date(j.get("published_at") or j.get("created_at"))))
    return out

FEEDS = {"greenhouse": greenhouse, "lever": lever, "smartrecruiters": smartrecruiters, "workday": workday, "amazon": amazon,
         "ashby": ashby, "workable": workable, "recruitee": recruitee}

def run_feed(c):
    try:
        return c, FEEDS[c["type"]](c), None
    except Exception as e:                      # one broken feed must never stop the report
        return c, [], f"{type(e).__name__}: {e}"

def collect(cfg):
    _cache.update(load_json(CACHE, {}))
    companies = load_json(COMPANIES)
    companies += load_json(FOUND, [])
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


# ---------- Adding companies: tests the names in more_companies.txt from your laptop ----------
INDIA = re.compile(r"\b(india|bengaluru|bangalore|hyderabad|pune|mumbai|chennai|delhi|noida|gurgaon|gurugram|kolkata|ahmedabad|kochi)\b", re.I)

def probe(kind, cid):
    """Asks one careers system about one company. Returns (the name it gives, open jobs, jobs in India)."""
    if kind == "greenhouse":
        jobs = http_json(f"https://boards-api.greenhouse.io/v1/boards/{cid}/jobs").get("jobs", [])
        name = http_json(f"https://boards-api.greenhouse.io/v1/boards/{cid}").get("name") or "" if jobs else ""
        places = [(j.get("location") or {}).get("name") or "" for j in jobs]
    elif kind == "lever":
        jobs, name = http_json(f"https://api.lever.co/v0/postings/{cid}?mode=json"), ""
        places = [str((j.get("categories") or {}).get("allLocations") or (j.get("categories") or {}).get("location")) for j in jobs]
    elif kind == "ashby":
        jobs, name = http_json(f"https://api.ashbyhq.com/posting-api/job-board/{cid}").get("jobs", []), ""
        places = [f"{j.get('location')} {j.get('secondaryLocations')}" for j in jobs]
    elif kind == "smartrecruiters":
        d = http_json(f"https://api.smartrecruiters.com/v1/companies/{cid}/postings?country=in&limit=1")
        jobs, n = d.get("content", []), d.get("totalFound", 0)
        return ((jobs[0].get("company") or {}).get("name") or "") if jobs else "", n, n
    elif kind == "workable":
        d = http_json(f"https://apply.workable.com/api/v1/widget/accounts/{cid}")
        jobs, name = d.get("jobs", []), d.get("name") or ""
        places = [str(j.get("country")) for j in jobs]
    elif kind == "recruitee":
        jobs, name = http_json(f"https://{cid}.recruitee.com/api/offers/").get("offers", []), ""
        places = [f"{j.get('location')} {j.get('country')}" for j in jobs]
    else:                                             # workday, written as company/host/site
        cid, host, site = cid.split("/")
        d = http_json(f"https://{cid}.{host}.myworkdayjobs.com/wday/cxs/{cid}/{site}/jobs",
                      {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": "India software"})
        return "", d.get("total", 0), sum(bool(INDIA.search(j.get("locationsText") or "")) for j in d.get("jobPostings", []))
    return name, len(jobs), sum(bool(INDIA.search(p)) for p in places)

def find_one(line):
    """'Jar = lever:jar-app' tests that address. 'Zepto' alone is tried on every careers system."""
    name, _, hint = (x.strip() for x in line.partition("="))
    if hint:
        kind, _, cid = hint.partition(":")
        tries = [(kind.strip().lower(), cid.strip())]
    else:
        ids = dict.fromkeys(re.sub(r"[^a-z0-9]+", dash, name.lower()).strip("-") for dash in ("", "-"))
        tries = [(kind, cid) for cid in ids for kind in ("greenhouse", "lever", "ashby", "smartrecruiters", "workable", "recruitee")]
    for kind, cid in tries:
        try:
            shown, _, india = probe(kind, cid)
        except Exception:                             # not there: try the next system
            continue
        # A short name can belong to a different company, so it must be hiring in India and, when a name is given, it must match
        flat, seen_as = norm(name).replace(" ", ""), norm(shown).replace(" ", "")
        if india and (hint or not seen_as or flat in seen_as or seen_as in flat):
            found = {"name": name, "type": kind, "id": cid}
            if kind == "workday":
                found["id"], found["host"], found["site"] = cid.split("/")
            return found, india
    return None, 0

def find():
    names = [x.strip() for x in MORE.read_text(encoding="utf-8-sig").splitlines() if x.strip() and not x.strip().startswith("#")]
    mine, known = load_json(FOUND, []), load_json(COMPANIES)
    have = {(c["type"], str(c.get("id")).lower()) for c in known + mine}
    have_names = {norm(c["name"]) for c in known + mine}
    names = [x for x in names if norm(x.partition("=")[0]) not in have_names]
    print(f"Testing {len(names)} more companies. This can take a few minutes...")
    added = 0
    with ThreadPoolExecutor(12) as ex:
        for found, india in ex.map(find_one, names):
            if found and (found["type"], str(found["id"]).lower()) not in have:
                have.add((found["type"], str(found["id"]).lower()))
                mine.append(found)
                added += 1
                print(f"added {found['name']:<24} {india} jobs in India ({found['type']})")
    save_json(FOUND, mine)
    print(f"\n{added} companies added. {len(known) + len(mine)} are now checked every day.")
    if added < len(names):
        print(f"{len(names) - added} have no India jobs today, or use a careers system this program cannot read.")



# ---------- Experience: only 0-1, 0-2 and 0-3 years (or an ad that clearly takes freshers) ----------
WORDS = dict(zip("zero one two three four five six seven eight nine ten".split(), range(11)))
DASH = r"(?:-|\u2013|\u2014|to)"
SPAN = re.compile(rf"(?<![\d.])(\d{{1,2}}(?:\.\d+)?)\s*(?:\+|plus|or more)?\s*(?:{DASH}\s*(\d{{1,2}}(?:\.\d+)?)\s*\+?)?\s*"
                  r"(years?|yrs?|months?)\b", re.I)
ABOUT_COMPANY = re.compile(
    r"founders?|founded|\bwe (have|bring|are a)\b|we've|legacy|heritage|industry leader|trusted|serving|"
    r"\b(led|guided|mentored|backed) by\b|for (over|more than|nearly|the (past|last))|"
    r"\bour (team|company|engineers?|leaders?|leadership|mentors?|clients?|people)\b[^.]{0,40}\b(has|have|brings?|with|average)", re.I)
COMPANY_AGE = re.compile(r"\W*(of )?(excellence|innovation|history|legacy|heritage|service|in business)", re.I)
ASKS = re.compile(r"requir|minimum|\bmin\b|at least|\bmust\b|should have|you have|looking for|seeking|candidate|need", re.I)
OPTIONAL = re.compile(r"prefer|nice to have|good to have|a plus|bonus|desirable", re.I)
WORK = re.compile(r"\W*(?:of\s+)?(professional|hands-?on|relevant|industry|working|building|developing|coding|programming|"
                  r"software|java|javascript|react|backend|frontend|full[\s-]?stack|web)\b|\W*(?:in|with)\s+(software|java|javascript|react|backend|frontend|"
                  r"full[\s-]?stack|web|development|developing|building|designing|programming|a similar)\b", re.I)

def exp_spans(text, title=False):
    """Every experience requirement in the text as (low, high or None). Returns (required, optional).
    Years that describe the company, its founders, a degree, a bond or a notice period are ignored."""
    text = re.sub(r"\b(" + "|".join(WORDS) + r")\b(?:\s*\(\d+\))?(?=\s*(?:\+|or more|to\s+\w+|-)?\s*(?:years?|yrs?)\b)",
                  lambda m: str(WORDS[m.group(1).lower()]), text, flags=re.I)
    text = re.sub(rf"\b\d{{1,2}}\s*months?\s*{DASH}\s*(\d{{1,2}}(?:\.\d+)?)\s*(years?|yrs?)", r"0-\1 \2", text, flags=re.I)
    text = re.sub(r"\bfreshers?\s*(?:-|\u2013|to|/|or|up\s*to)?\s*(\d{1,2})\s*(years?|yrs?)", r"0-\1 \2", text, flags=re.I)      # "Fresher to 1 year"
    # "Experience: 0-2" and "Experience (in years): 0-2" have no word after the numbers
    text = re.sub(rf"(\bexp(?:erience)?\b[^\n\d]{{0,30}}?)(\d{{1,2}})\s*{DASH}\s*(\d{{1,2}})\b(?!\s*\+?\s*(?:years?|yrs?|months?|lpa|lakhs?|lacs?|%|\.\d))",
                  r"\1\2-\3 years", text, flags=re.I)
    needed, optional, heading = [], [], ""
    for part in re.split(r"[\n;\u2022]+|(?<=[.!?])\s+(?=[A-Z0-9])", text):
        end = 0
        spans = list(SPAN.finditer(part))
        for n, m in enumerate(spans):
            before = part[max(end, m.start() - 90): m.start()]
            after = part[m.end(): min(m.end() + 70, spans[n + 1].start() if n + 1 < len(spans) else len(part))]
            end = m.end()
            months = m.group(3).lower().startswith("month")
            low, high = float(m.group(1)), float(m.group(2)) if m.group(2) else None
            about_work = re.search(r"experien|\bexp\b", before + after + heading, re.I) or WORK.match(after)
            if not (title or about_work or (low < 1 and not months and (high or low == 0))):
                continue
            if re.match(r"\W*(degree|bachelor|course|program|bond|contract|agreement|service agreement|commitment|training|ago|old|integrated)", after, re.I):
                continue
            if re.search(r"(bond|agreement|commitment|contract|notice period|probation|internship|joining)\W*(period)?\W*(of|for|is|within)?\W*$", before, re.I):
                continue
            if COMPANY_AGE.match(after) or (ABOUT_COMPANY.search(before) and not ASKS.search(before)):
                continue
            if months:
                low, high = low / 12, high / 12 if high else (1 if low < 12 else None)
            if re.search(r"(up\s*to|less than|(no|not) more than|max(imum)?( of)?|under|below)\W*$", before, re.I):
                low, high = 0, low
            if low <= 15:
                span = (math.floor(low), math.ceil(high) if high else None)
                (optional if OPTIONAL.search(before + after) else needed).append(span)
        heading = part if len(part) < 40 else ""      # "Experience" on one line, "0-2 years" on the next
    return needed, optional

def experience(title, text=""):
    """Returns (exact JD label, verdict). The verdict is 'ok', 'no', or 'unstated' when the ad does not say."""
    needed = exp_spans(title, True)[0] + exp_spans(text)[0]
    if NO_FRESHER.search(text) or any(low > 1 for low, _ in needed):
        return "", "no"
    tops = [high for low, high in needed if low == 0 and high]
    if tops:                                          # "0-2 years", even if one skill line also says "1+ year of Java"
        if max(tops) > MAX_EXP:
            return "", "no"
        raw = extract_exp_text(title, text)
        return raw or f"0-{max(tops)} years", "ok"
    if any(low == 1 for low, _ in needed):
        return "", "no"                               # "1+ years" and "1-3 years" do not start at 0
    if needed:
        return extract_exp_text(title, text) or "0+ years, freshers can apply", "ok"
    m = FRESHER.search(text) or FRESHER_TITLE.search(title)
    if m:
        return extract_exp_text(title, text, fresher=True) or m.group(0).strip(), "ok"
    return "", "unstated"

def extract_exp_text(title, text, fresher=False):
    """Pulls the concise exact experience phrase as written in the job description."""
    src = f"{title}\n{text}"
    if fresher:
        for line in re.split(r"[\n;\u2022]+|(?<=[.!?])\s+", src):
            line = re.sub(r"^[\s\-*:\u2022]+", "", line).strip()
            if FRESHER.search(line) and 4 <= len(line) <= 95:
                return line
        return ""
    exp_line = re.compile(rf"(?:experien\w*|\bexp\b)[^\n.;]{{0,35}}?\b(?:0|\d{{1,2}}(?:\.\d+)?\s*(?:months?))\s*{DASH}\s*\d{{1,2}}(?:\.\d+)?\s*\+?\s*(?:years?|yrs?|months?)?|"
                          rf"\b(?:0(?:\s*{DASH}\s*\d{{1,2}}(?:\.\d+)?|\s*\+)|freshers?\s*(?:to|{DASH}|/|or|up\s*to)?\s*\d{{1,2}}|up\s*to\s*\d{{1,2}})\s*(?:years?|yrs?|months?)(?:\s*(?:of\s*)?(?:relevant|hands-?on|industry|work|experience|exp)\b[^\n.;,()]{{0,25}})?", re.I)
    for line in re.split(r"[\n;\u2022]+|(?<=[.!?])\s+", src):
        m = exp_line.search(line)
        if m:
            raw = re.sub(r"\s+", " ", m.group(0)).strip(" ,;:-")
            if raw.endswith(")") and "(" not in raw:
                raw = raw[:-1].strip()
            raw = re.sub(r"^(?:experience|exp)(?:\s*\(in years\))?\s*[:\-]\s*", "", raw, flags=re.I).strip()
            if raw and len(raw) <= 95:
                return raw
    return ""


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


# ---------- Salary: every way of writing it becomes lakhs per year ----------
RUPEE = r"(?:\u20b9|\brs\.?|\binr)"
_n = r"(\d{1,3}(?:\.\d+)?)"
LAKHS = re.compile(rf"(up\s*to\s*)?({RUPEE})?\s*(?<![\d.,]){_n}\s*(?:lpa|lakhs?|lacs?|l)?\s*(?:{DASH}\s*{RUPEE}?\s*{_n}\s*)?"
                   r"(lpa\b|l\.p\.a\.?|(?:lakhs?|lacs?|l)\b\s*(per annum|p\.?\s?a\b\.?|/\s*(?:year|yr|annum)|per year|a year)?)(?!\s*(?:crore|cr\b))", re.I)
FULL = re.compile(rf"(up\s*to\s*)?{RUPEE}\s*(\d[\d,]{{4,}})(?:\.\d+)?(?:\s*/-)?\s*(?:{DASH}\s*{RUPEE}?\s*(\d[\d,]{{4,}})(?:\.\d+)?(?:\s*/-)?)?"
                  r"\s*((?:per|a|/|p\.)\s*(?:month|m\b)|monthly|pm\b)?", re.I)
MILLIONS = re.compile(rf"(up\s*to\s*)?\u20b9\s*{_n}\s*m?\s*(?:{DASH}\s*\u20b9?\s*{_n}\s*)?m\b", re.I)
PAY_WORD = re.compile(r"salary|\bctc\b|compensation|package|\bpay\b|remuneration", re.I)
NOT_PAY = re.compile(r"\bbond\b|penalty|deposit|\bfees?\b|revenue|raised|funding|bonus|insur|\bcover|medical|referral|worth|turnover|customers|users", re.I)

def salary(text):
    """Returns (label, the lowest pay this job promises in LPA) or ('', None) when the ad does not say."""
    for pattern, size in ((LAKHS, 1), (MILLIONS, 10), (FULL, 1 / 100000)):
        for m in pattern.finditer(text):
            before = re.split(r"[\n;]|\.\s+(?=[A-Z])", text[max(0, m.start() - 45): m.start()])[-1]      # same sentence only
            if NOT_PAY.search(before) or re.match(r"[^\n]{0,12}(insur|cover|bonus|bond)", text[m.end():], re.I):
                continue
            if pattern is LAKHS:
                upto, sign, a, b, unit, yearly = m.groups()
                if not (sign or yearly or re.match("l\\.?p", unit, re.I) or PAY_WORD.search(before)):
                    continue                          # "10 lakh customers" is not a salary
            else:
                upto, a, b = m.group(1), m.group(2), m.group(3)
            low, high = (float(x.replace(",", "")) * size if x else None for x in (a, b))
            if pattern is FULL:
                if m.group(4):
                    low, high = low * 12, high * 12 if high else None
                elif low < 1:                         # "Rs 50,000" with no period could mean anything
                    continue
            if not 0.5 <= low <= 200:
                continue
            raw = re.sub(r"\s+", " ", m.group(0)).strip(" ,;:-")
            return raw, low
    return "", None


# ---------- Other details an ad mentions ----------
DEGREES = (("B.E/B.Tech", r"\bb\.?\s?tech\b|(?-i:\bB\.?\s?E\b\.?)(?=\s*[/,(.]|\s+(?:in|or|degree)\b)|bachelor.{0,3} (?:degree )?(?:in|of) (?:engineering|technology)"),
           ("M.E/M.Tech", r"\bm\.?\s?tech\b"), ("MCA", r"(?-i:\bM\.?C\.?A\b)"), ("BCA", r"(?-i:\bB\.?C\.?A\b)"),
           ("B.Sc", r"(?-i:\bB\.?\s?Sc\b)"), ("M.Sc", r"(?-i:\bM\.?\s?Sc\b)"))
BATCH = re.compile(r"\bbatch(?:es)?\b(?! (?:process|job|appl))|passing out|pass(?:ed)?[\s-]?outs?|graduating|year of graduation|graduates? of", re.I)

WORK_MODE = re.compile(
    r"\b(?:100%\s+|fully\s+)?remote(?:\s*(?:in\s+india|first|work|role|position|friendly|only|option))?\b|"
    r"\bwork\s+from\s+(?:home|anywhere)\b|\bwfh\b|"
    r"\bhybrid(?!\s*-?\s*(?:cloud|app|mobile|infra|environment|platform|solution|database|architecture|search|model\s+training))"
    r"(?:\s*\([^)]{1,35}\)|\s+(?:work(?:\s+model|\s+mode)?|role|position|setup|\d+\s+days?\s+(?:a|per)?\s*(?:week|in\s+office)))?|"
    r"\bon-?\s?site(?:\s*\([^)]{1,30}\))?|\bwork\s+from\s+(?:the\s+)?office\b|\bwfo\b|\bin-?\s?office\b", re.I)

def work_mode(text, location=""):
    """Extracts the exact work mode phrase as mentioned in the location or job description."""
    for src in (location, text):
        m = WORK_MODE.search(src or "")
        if m:
            raw = re.sub(r"\s+", " ", m.group(0)).strip(" ,;:-")
            if raw.endswith(")") and "(" not in raw:
                raw = raw[:-1].strip()
            rl = raw.lower()
            if rl in ("on-site", "onsite"):
                return "On-site"
            if rl in ("in-office", "inoffice"):
                return "In-office"
            if rl in ("remote", "hybrid"):
                return rl.title()
            if rl in ("wfh", "wfo"):
                return rl.upper()
            return raw
    return ""

LAST_DATE_RE = re.compile(
    r"(?:last date|apply\s+(?:by|before)|applications?\s+(?:close|deadline)|closing\s+date|deadline|expires?\s+on)[^.\n\d]{0,30}"
    r"(\d{4}-\d{1,2}-\d{1,2}|\d{1,2}(?:st|nd|rd|th)?[\s/-]+(?:[a-z]{3,9}|\d{1,2})[\s,/-]*(?:20\d\d)?|[a-z]{3,9}\s+\d{1,2}(?:st|nd|rd|th)?,?\s*(?:20\d\d)?)", re.I)

def parse_deadline(raw):
    """Parses a deadline string (DD/MM/YYYY, '25 Dec 2026', 'Dec 25, 2026', '2026-12-25') into a date, or None."""
    if not raw:
        return None
    s = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", raw.strip(" ,."), flags=re.I)
    s = re.sub(r"\s+", " ", s)
    today = date.today()
    for fmt in ("%Y-%m-%d", "%d %b %Y", "%d %B %Y", "%b %d %Y", "%B %d %Y", "%b %d, %Y", "%B %d, %Y",
                "%d/%m/%Y", "%d-%m-%Y", "%d/%m/%y", "%d-%m-%y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    for fmt in ("%d %b", "%d %B", "%b %d", "%B %d"):
        try:
            d = datetime.strptime(s, fmt).date().replace(year=today.year)
            if (d - today).days < -180:
                d = d.replace(year=today.year + 1)
            elif (d - today).days > 180:
                d = d.replace(year=today.year - 1)
            return d
        except ValueError:
            pass
    return None

def details(text, location=""):
    """Degree, batch, shift, bond, marks, joining and last date, when the ad gives them (work mode is its own row)."""
    out = [", ".join(name for name, p in DEGREES if re.search(p, text, re.I))]
    if not out[0] and re.search(r"bachelor'?s?|graduat(?:e|ion) in|any graduate", text, re.I):
        out = ["Bachelor's degree"]
    years = {y for m in BATCH.finditer(text) for y in re.findall(r"\b20[12]\d\b", text[max(0, m.start() - 40): m.end() + 40])}
    if years:
        out.append(f"Batch {', '.join(sorted(years))}")
    m = re.search(r"\b(night|rotational|us|uk|general|day)\s+shifts?\b", text, re.I)
    out.append(f"{m.group(1).upper() if len(m.group(1)) == 2 else m.group(1).title()} shift" if m else "")
    m = re.search(r"(?<![\d.])(\d{1,2}(?:\.\d)?)\s*(?:-|\s)?(years?|months?)[^.\n]{0,25}\b(?:bond|service agreement|service commitment)\b|"
                  r"\b(?:bond|service agreement|service commitment)\b[^.\n\d]{0,25}(\d{1,2}(?:\.\d)?)\s*(years?|months?)", text, re.I)
    out.append(f"Bond: {m.group(1) or m.group(3)} {(m.group(2) or m.group(4)).lower()}" if m else "")
    m = re.search(r"\b(\d{2}\s?%|\d(?:\.\d+)?\s*cgpa)[^.\n]{0,30}(throughout|aggregate|above|marks|cgpa|in (?:10th|x\b|b\.?))|\bcgpa\b[^.\n\d]{0,20}(\d(?:\.\d+)?)", text, re.I)
    out.append(f"Marks: {m.group(1) or m.group(3) + ' CGPA'}" if m else "")
    out.append("Immediate joining" if re.search(r"immediate(ly)? (joiner|joining|available)", text, re.I) else "")
    m = LAST_DATE_RE.search(text)
    out.append(f"Last date: {m.group(1).strip(' ,')}" if m else "")
    return [x for x in out if x]

SKILL_LINE = re.compile(r"(?:^|[\n;\u2022])\s*(?:key\s+|required\s+|technical\s+|core\s+|must[- ]have\s+|preferred\s+)?"
                        r"(?:skills?(?:\s+required|\s+expected|\s+set)?|tech(?:nical)?\s*stack|technologies|tools\s*(?:&|and)\s*technologies)\s*[:\-]\s*([^\n]{3,220})", re.I)

def extract_skill_labels(text, company, matched_keys):
    """Returns exact JD skill wording: matched core skills (preserving JD casing) plus explicit 'Skills:' list entries."""
    cleaned = re.sub(re.escape(company), " ", text, flags=re.I) if company else text
    seen, out = set(), []
    def add(label):
        k = norm(label)
        dedup_k = re.sub(r"(?<!s)s$", "", k) if len(k) > 4 else k
        if k and dedup_k not in seen and len(label) <= 36:
            seen.add(dedup_k)
            out.append(label)
    for s in matched_keys:
        m = SKILL_RE[s][0].search(cleaned)
        raw = re.sub(r"\s+", " ", m.group(0)).strip(" ,;/()") if m else ""
        add(LABELS.get(s, raw or s.title()))
    for lm in SKILL_LINE.finditer(cleaned):
        for item in re.split(r"\s*(?:,|/|\||;|\u2022|\band\b)\s*", lm.group(1)):
            item = re.sub(r"\s+", " ", item).strip(" .,:;()-")
            if 2 <= len(item) <= 32 and len(item.split()) <= 4 and not re.search(r"\b(experience|years?|yrs?|strong|good|knowledge|skills?|proficiency|understanding|ability|etc)\b", item, re.I):
                add(item)
                if len(out) >= 18:
                    return out
    return out[:18]


# ---------- Job websites: read from the job alert emails they send you, never from their websites ----------
SITES = {"LinkedIn": ("linkedin.com",), "Naukri": ("naukri.com",), "Indeed": ("indeed.com",), "Foundit": ("foundit.in", "monsterindia.com"),
         "Instahyre": ("instahyre.com",), "Internshala": ("internshala.com",), "Wellfound": ("wellfound.com",), "Glassdoor": ("glassdoor.com", "glassdoor.co.in"),
         "Hirist": ("hirist.tech", "hirist.com"), "Cutshort": ("cutshort.io",), "TimesJobs": ("timesjobs.com",), "Shine": ("shine.com",),
         "Freshersworld": ("freshersworld.com",), "Apna": ("apna.co",), "Unstop": ("unstop.com", "unstop.news")}
WANTED = {name: SITES.get(name) or (name.lower(),) for name in P.get("job_websites", list(SITES))}      # "example.com" also works
LINKEDIN_JOB = re.compile(r"linkedin\.com/(?:comm/)?jobs/view/(?:[^/?\s]*?-)?(\d{6,})", re.I)
NAUKRI_JOB = re.compile(r"naukri\.com/(job-listings-[a-z0-9-]*?(\d{9,}))", re.I)
ALERT_HEAD = re.compile(r"job alert|new jobs?\b.*match|match(es|ing) your|your preferences|unsubscribe", re.I)
ALERT_NOISE = re.compile(r"^(new|easy apply|actively|be an early|be among|apply|promoted|hiring|this company|fast growing|view|save|share|"
                         r"posted|today|yesterday|just now|via|top applicant|not disclosed|early applicant|quick apply|walk-?in|full[\s-]?time|permanent|on-?site|hybrid|\d+\s*(school|company|connection|alumni)|"
                         r"[\d.,()\s+]*(reviews?|ratings?|days?|hours?|weeks?|applicants?)?( ago)?$)", re.I)
ELSEWHERE = re.compile(r"\b(india|pune|mumbai|chennai|delhi|noida|gurgaon|gurugram|kolkata|ahmedabad|kochi|coimbatore|jaipur|indore|"
                       r"chandigarh|mysuru|mysore|nagpur|vadodara|bhubaneswar|thiruvananthapuram|trivandrum|visakhapatnam|remote)\b", re.I)
YEARS = re.compile(r"\b(\d{1,2})\s*(?:\+\s*)?(?:(?:-|\u2013|to)\s*(\d{1,2})\s*\+?\s*)?(?:yrs?|years?)\b(?!\s*(?:ago|old))", re.I)
MONEY = re.compile(r"\u20b9|\brs\.?\s*\d|\binr\b|\d\s*(?:lacs?|lakhs?|lpa)\b", re.I)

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
    if not title_ok(title) or any(re.search(r"\binternships?\b|\bstipend\b", x, re.I) for x in parts):
        return None
    asked = [s for s, (p, _) in SKILL_RE.items() if p.search(title)]
    if asked and not set(asked) & MY_SKILLS:                     # "PHP Developer" when PHP is not your skill
        return None
    years = next((m for m in map(YEARS.search, [title, hint] + parts) if m), None)
    if years and (int(years.group(1)) > 0 or int(years.group(2) or 0) > MAX_EXP):
        return None
    fresher = any(FRESHER.search(x) for x in parts) or FRESHER_TITLE.search(title)
    pay, low = next((s for s in (salary(f"Salary: {x}") for x in parts if MONEY.search(x)) if s[0]), ("", None))
    if low is not None and low < MIN_LPA:
        return None
    detail = [x for x in parts if not (ALERT_NOISE.match(x) or YEARS.search(x) or MONEY.search(x))]
    is_place = lambda x: bool(place(x) or ELSEWHERE.search(x))
    company = ""
    if detail and not (is_place(detail[0]) and ("," in detail[0] or CITY.fullmatch(detail[0]) or ELSEWHERE.fullmatch(detail[0]))):
        company = detail.pop(0)                                  # the company always comes first
    if bad_company(company):
        return None
    posted = alert_posted(day, parts)
    if not posted or (date.today() - posted).days > MAX_DAYS:
        return None
    everything = "\n".join([title] + parts)
    if is_scam(everything) or is_closed(everything) or NO_FRESHER.search(everything) or batch_excluded(everything):
        return None
    where = next((x for x in detail if is_place(x)), "")         # the first place named is this job's place
    if portal != "LinkedIn" and re.match(r"(remote|work from home)\b", where, re.I):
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
        if not private or not any(host == d or host.endswith("." + d) for d in WANTED.get(portal, ())):
            url = "https://www.google.com/search?" + urllib.parse.urlencode({"q": f"{title} {company} {where} {portal} job"})
    j = job(company, title, where or "Not shown in the alert", jid, url, "", posted, portal)
    matched = [s for s, (p, _) in SKILL_RE.items() if p.search(re.sub(re.escape(company), " ", everything, flags=re.I))]
    j["skills"] = extract_skill_labels(everything, company, matched)
    j["gaps"], j["salary"], j["workmode"], j["more"] = [], pay, work_mode(everything, where), details(everything, where)
    j["exp"] = (extract_exp_text(title, everything) or f"0-{years.group(2)} years" if years and years.group(2)
                else extract_exp_text(title, everything) or "0+ years" if years
                else extract_exp_text(title, everything, fresher=True) or "Fresher" if fresher else "")
    j["note"] = "City not shown in the alert" if not where else ""
    return j

def read_alerts(box, cfg):
    """Returns {'emails': n, 'cards': n, 'jobs': [...]} from recent alert emails."""
    out = {"emails": 0, "cards": 0, "jobs": [], "sites": {}}
    if not WANTED:
        return None
    private, unread = [x.strip().lower() for x in SEND_TO] == [cfg["gmail"].strip().lower()], []
    others = " ".join(f"from:{d}" for name, ds in WANTED.items() if name not in ("LinkedIn", "Naukri") for d in ds)
    queries = [q for q, on in (
        ("{from:jobalerts-noreply@linkedin.com from:jobs-noreply@linkedin.com from:jobs-listings@linkedin.com}", "LinkedIn" in WANTED),
        ("from:naukri.com", "Naukri" in WANTED), ("{" + others + "}", others)) if on]
    window = min(max(MAX_DAYS, 2), 3)
    for query in queries:
        for m in gmail_search(box, f"newer_than:{window}d {query} -subject:application", 30, 600000):
            host = email.utils.parseaddr(m["sender"])[1].lower().rpartition("@")[2]
            portal = next((name for name, ds in WANTED.items() if any(host == d or host.endswith("." + d) for d in ds)), None)
            if not portal:
                continue
            try:
                day = email.utils.parsedate_to_datetime(m["msg"]["date"]).date()
            except (TypeError, ValueError):
                day = None
            source = body_of(m["msg"], ("html",))
            cards = alert_cards(portal, body_of(m["msg"], ("plain",)), source)
            out["emails"] += 1
            out["sites"][portal] = out["sites"].get(portal, 0) + len(cards)
            out["cards"] += len(cards)
            out["jobs"] += [j for j in (alert_job(portal, c, day, private) for c in cards) if j]
            if not cards and source:
                unread.append(f"=== {portal}: {m['subject']}\n" + "\n".join(
                    f"{t}  <{link.split('?')[0][:120]}>" if link else t for t, link in html_lines(source)[:150]))
    if out["emails"] and not out["cards"] and unread:            # helps to fix the reader if a site changes its email
        ALERT_SAMPLE.write_text("\n\n".join(unread[:4]), encoding="utf-8")
    return out


# ---------- Genuine & recency checks ----------
SCAM = re.compile(
    r"\b(registration|training|security|processing|application|interview|course|placement|joining|upfront)\s+(fee|fees|deposit|charges?)\b|"
    r"\brefundable\s+(deposit|fee|amount)\b|\bcaution\s+deposit\b|"
    r"\bpay\s+(for|to)\s+(join|apply|train|training|register|interview)\b|"
    r"\b(100%|guaranteed)\s+(job|placement)\b|\bno\s+interview\s+(required|needed|process)\b|"
    r"\bdirect\s+joining\s+without\s+interview\b|"
    r"\bwhatsapp\s+(your|me|us|cv|resume|on|at|\+?91)\b|\btelegram\s+(group|channel|id|me|us|your)\b|"
    r"\bcommission[\s-]?only\b|\bearn\s+(?:\u20b9|rs\.?|inr)?\s*\d[\d,]*\s*(per\s+day|daily|per\s+week|weekly)\b|"
    r"\bunpaid\s+(role|position|job|training|work|full[\s-]?time|basis)\b|\bwithout\s+(?:any\s+)?(?:salary|pay|stipend)\b", re.I)
NOT_SCAM = re.compile(r"\b(no|never|not|don'?t|doesn'?t|zero|without|free\s+of|avoid|beware|report|scam|fraud|charge\s+any)\b", re.I)
RELATIVE_AGE = re.compile(r"\b(\d+)\s*(hours?|hrs?|days?|weeks?|months?)\s+ago\b|\b(today|just now|yesterday)\b", re.I)

def is_scam(text):
    """True when an ad has pay-to-apply or fake-job red flags (ignoring 'never charge a fee' disclaimers)."""
    for m in SCAM.finditer(text or ""):
        before = re.split(r"[\n;.]\s*", text[max(0, m.start() - 60): m.start()])[-1]
        if NOT_SCAM.search(before):
            continue
        return True
    return False

BAD_COMPANY = re.compile(
    r"\bfor\s+(?:a\s+|our\s+|their\s+|one\s+of\s+our\s+|leading\s+)?clients?\b|\bclient\s+of\b|\bhiring\s+for\b", re.I)
BAD_COMPANY_EXACT = {"confidential", "company not named", "undisclosed", "hiring company", "client", "anonymous", "not disclosed"}
CLOSED_TEXT = re.compile(
    r"\bno\s+longer\s+accepting\s+(?:applications?|candidates?)\b|"
    r"\bthis\s+(?:job|position|role|opening|requisition)\s+(?:is|has\s+been)\s+(?:closed|filled|expired|removed)\b|"
    r"\bapplications?\s+(?:are|is|have\s+been)\s+(?:now\s+)?closed\b|"
    r"\b(?:job|posting|opening|vacancy|requisition)\s+(?:has\s+)?expired\b|"
    r"\bposition\s+(?:has\s+been\s+)?filled\b|\bclosed\s+for\s+applications?\b|"
    r"\bjob\s+you\s+are\s+looking\s+for\s+is\s+no\s+longer\s+open\b|\bposting\s+has\s+been\s+closed\b", re.I)

def bad_company(name):
    n = norm(name)
    return not n or n in BAD_COMPANY_EXACT or bool(BAD_COMPANY.search(name or ""))

def is_closed(text):
    """True when an ad says applications are closed or its application deadline has already passed."""
    if CLOSED_TEXT.search(text or ""):
        return True
    m = LAST_DATE_RE.search(text or "")
    due = parse_deadline(m.group(1)) if m else None
    return bool(due and due < date.today())

def still_open(j):
    """Live HTTP check for direct company career pages (never touches LinkedIn/Naukri/Indeed)."""
    url = j.get("url") or ""
    if j.get("status") != "OPEN" or not re.match(r"https?://", url):
        return True
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (personal daily job report)", "Accept-Encoding": "gzip"})
    try:
        with urllib.request.urlopen(req, timeout=12) as r:
            if re.search(r"[?&]error=true|/jobs/closed|/expired", r.geturl(), re.I):
                return False
            raw = r.read(120000)
            if r.headers.get("Content-Encoding") == "gzip":
                try: raw = gzip.decompress(raw)
                except OSError: pass
            body = raw.decode("utf-8", "replace")
            return not CLOSED_TEXT.search(plain(body))
    except urllib.error.HTTPError as e:
        return e.code not in (404, 410)
    except Exception:
        return True                              # timeout/bot-wall is not proof the job closed

def alert_posted(day, parts):
    """Adjusts an alert email's date when the card itself says '5 days ago', '1 week ago', 'yesterday', etc."""
    if not day:
        return None
    for x in parts:
        m = RELATIVE_AGE.search(x)
        if not m:
            continue
        if m.group(3):
            return day - timedelta(days=1 if m.group(3).lower() == "yesterday" else 0)
        n, unit = int(m.group(1)), m.group(2).lower()
        if unit.startswith("week"):
            return day - timedelta(days=n * 7)
        if unit.startswith("month"):
            return day - timedelta(days=n * 30)
        if unit.startswith("day"):
            return day - timedelta(days=n)
        return day
    return day

# ---------- Match ----------
def age_days(j):
    """Age in days, or 999 if posting date is missing/invalid."""
    try:
        return max(0, (date.today() - date.fromisoformat(j["posted"])).days)
    except ValueError:
        return 999

def too_old(j, limit=MAX_DAYS):
    """True when the posting date is missing or older than the limit."""
    try:
        return (date.today() - date.fromisoformat(j["posted"])).days > limit
    except ValueError:
        return True

def assess(j, sent_before=False):
    """Fill in the details shown in the email. Returns 'ok', 'unstated' (no experience given) or None.
    A job already sent may be older than max_days_old only when reminder_days > 0."""
    t, where = j["text"], place(j["location"])
    if (not where or not title_ok(j["title"]) or batch_excluded(t)
            or is_scam(f"{j['title']}\n{t}") or is_closed(f"{j['title']}\n{t}")
            or too_old(j, MAX_DAYS + REMIND_DAYS if sent_before else MAX_DAYS)):
        return None
    j["exp"], verdict = experience(j["title"], t)
    if verdict == "no":
        return None
    j["salary"], low = salary(t)
    if low is not None and low < MIN_LPA:
        return None
    # the employer's own name is removed, so a job at Postman does not count as the skill "postman"
    text = re.sub(re.escape(j["company"]), " ", f"{j['title']}\n{t}", flags=re.I)
    asked = {s: w for s, (p, w) in SKILL_RE.items() if p.search(text)}
    if not CORE & set(asked):
        return None
    ordered_keys = sorted(asked, key=lambda s: -asked[s])
    j["skills"] = extract_skill_labels(f"{j['title']}\n{t}", j["company"], ordered_keys)
    j["gaps"] = [s for s in ordered_keys if s not in MY_SKILLS and asked[s]]
    # +3 keeps an ad that names only one or two skills from scoring 100%
    j["match"] = round(100 * sum(asked[s] for s in asked if s in MY_SKILLS) / (sum(asked.values()) + 3))
    if j["match"] < MIN_MATCH:
        return None
    j["workmode"] = work_mode(t, j["location"])
    j["more"] = details(t, j["location"])
    j["note"] = "Location says India only — confirm the city" if where == "unclear" else ""
    return "ok" if verdict == "ok" else "unstated"

def key(j):
    return f"{norm(j['company'])}|{norm(j['title'])}|{norm(j['id'])}"

def rank(j):
    """Strictly prioritizes 0-1 day jobs first, then 2-3 days, then older; within each day, best skill match first."""
    age = age_days(j)
    tier = 0 if age <= 1 else (1 if age <= 3 else 2)
    return (-tier, j["posted"], j.get("match", 60) + (5 if j["salary"] else 0))

def pick(pool, room):
    """Best first, spread across companies; the per-company limit is dropped if the email would fall short."""
    chosen, later, count = [], [], {}
    for j in pool:
        c = norm(j["company"])
        count[c] = count.get(c, 0) + 1
        (chosen if count[c] <= PER_COMPANY else later).append(j)
    return (chosen + later)[:max(room, 0)]

def choose(results, alert_jobs, seen, applied, skip):
    """Sorts everything into the two emails: {'career': box, 'sites': box}."""
    today, taken, names_seen = date.today(), set(), set()
    skip = [norm(s) for s in skip if norm(s)]
    boxes = {k: {"new": [], "maybe": [], "again": [], "waiting": 0, "unstated": 0} for k in ("career", "sites")}
    same = lambda j: (norm(j["company"]), norm(j["title"]))
    skipped = lambda j: any(s in norm(j["id"]) for s in skip)
    for source, jobs, _ in sorted(results, key=lambda r: r[0]["name"] == "Adzuna"):       # employers first, so their own ad wins
        site = source["name"] == "Adzuna"
        box = boxes["sites" if site else "career"]
        for j in jobs:
            spot = same(j) + (norm(j["location"]),)                                       # the same title in another city is another job
            if spot in taken or skipped(j) or (site and same(j) in names_seen):
                continue
            old = seen.get(key(j))
            verdict = assess(j, bool(old))
            names_seen.add(same(j))
            if not verdict:
                continue
            taken.add(spot)
            if has_applied(j, applied):
                continue
            if old:
                first, last = (date.fromisoformat(old[k]) for k in ("first", "last"))
                if REMIND_DAYS > 0 and (today - first).days <= REMIND_DAYS and (today - last).days >= 2:
                    j["first_sent"], j["last_sent"] = old["first"], old["last"]
                    box["again"].append(j)
            elif verdict == "ok":
                box["new"].append(j)
            elif site or P.get("career_jobs_without_experience"):
                box["maybe"].append(j)
            else:
                box["unstated"] += 1
    for j in alert_jobs:
        if same(j) in names_seen or key(j) in seen or too_old(j) or skipped(j) or has_applied(j, applied):
            continue
        names_seen.add(same(j))
        boxes["sites"]["new" if j["exp"] else "maybe"].append(j)
    if not P.get("website_jobs_without_experience", True):
        boxes["sites"]["maybe"] = []
    for name, box in boxes.items():
        room = int(P.get("jobs_per_email", 10) if name == "career" else P.get("website_jobs_per_email", 15))
        for part in ("new", "maybe"):
            box[part].sort(key=rank, reverse=True)
            if name == "career" and box[part]:
                # Live-verify shortlisted direct career pages so closed postings never make it into the email.
                check_pool = box[part][:max(room * 2, 10)]
                alive = dict(zip((id(x) for x in check_pool), DETAILS.map(still_open, check_pool)))
                box[part] = [x for x in box[part] if alive.get(id(x), True)]
        found = len(box["new"]) + len(box["maybe"])
        for part in ("new", "maybe"):
            box[part] = pick(box[part], room)
            room -= len(box[part])
        box["waiting"] = found - len(box["new"]) - len(box["maybe"])
        box["again"].sort(key=lambda j: (j["last_sent"], -j["match"]))
        box["again"] = pick(box["again"], room)
    return boxes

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

def sent_folder(box):
    """The Sent folder has a different name in every language, so Gmail is asked which one it is."""
    for row in box.list()[1] or []:
        m = re.match(rb'\(([^)]*)\) (?:"[^"]*"|NIL) (.+)', row if isinstance(row, bytes) else b"")
        if m and b"\\Sent" in m.group(1):
            return m.group(2).decode()
    return '"[Gmail]/Sent Mail"'

def read_gmail(cfg, state_lost):
    box = imaplib.IMAP4_SSL("imap.gmail.com", timeout=40)
    mailed, done = {}, set()
    try:
        box.login(cfg["gmail"], cfg["app_password"])
        box.select("INBOX", readonly=True)
        applied = gmail_search(box, 'newer_than:60d -subject:"Daily Job Report" {subject:"your application" '
                                    'subject:"application received" subject:"thank you for applying" '
                                    'subject:"thanks for applying" subject:"application submitted"}')
        urgent = gmail_search(box, 'newer_than:7d {subject:interview subject:assessment subject:shortlisted '
                                   'subject:"online test" subject:"coding test" subject:deadline} -subject:"Daily Job Report"', 10)
        try:
            alerts = read_alerts(box, cfg)
        except Exception as e:                   # a problem with alerts must not lose the rest
            print(f"Job alert emails could not be read ({type(e).__name__}).")
            alerts = {"emails": 0, "cards": 0, "jobs": [], "sites": {}}
        try:                                     # what already went out: stops a second copy, and rebuilds a lost state.json
            box.select(sent_folder(box), readonly=True)
            for m in gmail_search(box, f'newer_than:{REMIND_DAYS if state_lost else 2}d subject:"Daily Job Report"', 60, 400000):
                try:
                    day = email.utils.parsedate_to_datetime(m["msg"]["date"]).astimezone().date().isoformat()
                except (TypeError, ValueError):
                    continue
                done.update(kind for kind, name in KINDS.items() if f"- {name} - {date.today():%d %b %Y}" in m["subject"])
                for u in re.findall(r'href="([^"]+)"', body_of(m["msg"], ("html",))):
                    mailed.setdefault(html.unescape(u), []).append(day)
        except Exception as e:
            print(f"The Sent folder could not be read ({type(e).__name__}).")
    finally:
        try: box.logout()
        except Exception: pass
    # LinkedIn adds "similar jobs" under its confirmation; those are not jobs you applied to
    applied = [f" {norm(m['subject'] + ' ' + m['sender'] + ' ' + re.split(r'(?i)similar jobs|jobs you may|recommended', plain(body_of(m['msg'], ('plain', 'html'))))[0])} "
               for m in applied]
    for m in urgent:
        m["when"] = deadline(plain(body_of(m.pop("msg"), ("plain", "html"))))
    return dict(mailed=mailed, done=done, applied=applied, urgent=urgent, alerts=alerts)

def has_applied(j, applied):
    jid, company, title = norm(j["id"]), norm(j["company"]), norm(j["title"])
    return any((len(jid) >= 5 and f" {jid} " in b) or (f" {company} " in b and f" {title} " in b) for b in applied)

def deadline(text):
    m = re.search(r"(?:deadline|last date|expires?|complete (?:it |the \w+ )?(?:by|before|within)|due (?:by|on)|"
                  r"scheduled (?:for|on))[^.\n]{0,70}", text, re.I)
    return m.group(0).strip() if m else "No date found. Open the email."

# ---------- The two emails ----------
KINDS = {"career": "Career Pages", "sites": "Job Websites"}

def nice(d):
    return date.fromisoformat(d).strftime("%d %b %Y") if d else "Not given"

def nice_with_age(d):
    if not d:
        return "Not specified"
    try:
        age = (date.today() - date.fromisoformat(d)).days
        tag = "Today" if age <= 0 else ("1 day ago" if age == 1 else f"{age} days ago")
        return f"{nice(d)} ({tag})"
    except ValueError:
        return d

LABELS = {"sql": "SQL", "mysql": "MySQL", "postgresql": "PostgreSQL", "rest api": "REST API", "html": "HTML", "css": "CSS",
          "jdbc": "JDBC", "jsp": "JSP", "javascript": "JavaScript", "typescript": "TypeScript", "aws": "AWS", "gcp": "GCP",
          "node.js": "Node.js", "mongodb": "MongoDB", "ci/cd": "CI/CD", "junit": "JUnit", "php": "PHP", "c#/.net": "C#/.NET",
          "sap/abap": "SAP/ABAP", "oop": "OOP", "dbms": "DBMS", "nosql": "NoSQL", "graphql": "GraphQL", "next.js": "Next.js", "rabbitmq": "RabbitMQ"}

def names(skills):
    return ", ".join(LABELS.get(s, s) for s in skills)

def fields(j, kind):
    """Structured specification rows reflecting the exact wording found in the job description."""
    date_label = "Posted Date" if "match" in j else "Alert Date"
    rows = [(date_label, nice_with_age(j["posted"])),
            ("Experience", j["exp"] or "Not stated in description"),
            ("Salary", j["salary"] or "Not disclosed"),
            ("Location", j["location"] or "Not specified"),
            ("Work Mode", j.get("workmode") or "Not specified"),
            ("Skills", names(j["skills"][:18]) or "Not listed in description")]
    if j["more"]:
        rows.append(("Additional", "; ".join(j["more"])))
    if j["gaps"]:
        rows.append(("Skill Gaps", ", ".join(LABELS.get(s, s.title()) for s in j["gaps"][:6])))
    if j["note"]:
        rows.append(("Note", j["note"]))
    facts = []
    if kind == "sites":
        facts.append(f"Source: {j['status']}")
    if "match" in j:
        facts.append(f"{j['match']}% Skill Match")
    if j["id"] and j["status"] == "OPEN":
        facts.append(f"Job ID: {j['id']}")
    return rows, "  \u00b7  ".join(facts)

def by_company(jobs):
    groups = {}
    for j in jobs:
        groups.setdefault(norm(j["company"]), []).append(j)
    return list(groups.values())

def build(kind, box, urgent=(), failed=(), notes=()):
    """One email -> (subject, HTML, plain text). Classic editorial layout with inline table styles only."""
    e, today, new = html.escape, date.today(), len(box["new"]) + len(box["maybe"])
    subject = f"Daily Job Report - {KINDS[kind]} - {today:%d %b %Y} - {new} new job{'' if new == 1 else 's'}"
    where = ", ".join(P["cities"]) + (", Remote India" if P.get("include_remote_india") else "")
    about = {"career": "Curated directly from official employer career pages.",
             "sites": "Curated from your job alert emails" + (" and Adzuna." if box.get("adzuna") else ".")}[kind]
    limits = f"0\u2013{MAX_EXP} years  \u00b7  Posted within {MAX_DAYS} day{'' if MAX_DAYS == 1 else 's'}  \u00b7  \u20b9{MIN_LPA:g}+ LPA where disclosed  \u00b7  {where}"
    notes = list(notes)
    if box["unstated"]:
        n = box["unstated"]
        notes.append(f"{n} matching posting{'' if n == 1 else 's'} omitted because experience was not stated.")
    if box["waiting"]:
        notes.append(f"{box['waiting']} additional matching posting{'' if box['waiting'] == 1 else 's'} held for the next edition.")
    serif = "Georgia,'Times New Roman',Times,serif"
    sans = "Arial,Helvetica,sans-serif"
    h = [f'<div style="background:#f6f4ef;padding:28px 14px;font-family:{sans};font-size:14px;line-height:1.55;color:#1c2430">'
         '<table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:660px;margin:0 auto;background:#ffffff;border:1px solid #e3ded4;border-collapse:collapse">'
         '<tr><td style="border-top:4px solid #1b365d;padding:28px 32px 22px">'
         f'<p style="margin:0 0 6px;font-family:{sans};font-size:11px;letter-spacing:1.6px;text-transform:uppercase;color:#9a7b4f;font-weight:bold">Daily Job Report &nbsp;\u00b7&nbsp; {e(KINDS[kind])}</p>'
         f'<h1 style="margin:0;font-family:{serif};font-size:27px;font-weight:normal;line-height:1.25;color:#1b365d">Open Positions Digest</h1>'
         f'<p style="margin:6px 0 0;font-family:{serif};font-style:italic;font-size:14px;color:#5b6472">{today:%A, %d %B %Y}</p>'
         f'<p style="margin:14px 0 0;padding-top:12px;border-top:1px solid #d9d3c7;font-size:12px;color:#5b6472;line-height:1.6">{e(about)}<br>{e(limits)}</p>'
         '</td></tr>'
         '<tr><td style="padding:4px 32px 28px">']
    txt = [f"DAILY JOB REPORT - {KINDS[kind].upper()}", f"{today:%A, %d %B %Y}", about, limits.replace("  \u00b7  ", " | ")]
    for n in notes:
        h.append(f'<p style="margin:8px 0 14px;padding:10px 14px;background:#faf8f4;border-left:3px solid #9a7b4f;font-size:12.5px;color:#4a5360">{e(n)}</p>')
        txt.append(f"Note: {n}")

    def heading(name, line=""):
        h.append(f'<p style="margin:24px 0 6px;padding-bottom:6px;border-bottom:1.5px solid #1b365d;font-family:{sans};font-size:11.5px;letter-spacing:1.4px;text-transform:uppercase;color:#1b365d;font-weight:bold">{e(name)}</p>'
                 + (f'<p style="margin:0 0 14px;font-size:12.5px;color:#667085;font-style:italic">{e(line)}</p>' if line else '<div style="height:10px"></div>'))
        txt.append(f"\n{name.upper()}" + (f"\n{line}" if line else ""))

    if urgent:
        heading("Interview & Assessment Notices", "Detected in your inbox over the last 7 days.")
        for m in urgent:
            h.append(f'<div style="margin:0 0 12px;padding:10px 14px;background:#fbfaf7;border-left:3px solid #1b365d">'
                     f'<div style="font-size:13.5px;font-weight:bold;color:#1c2430">{e(m["subject"])}</div>'
                     f'<div style="font-size:12px;color:#667085;margin-top:2px">{e(m["sender"])}</div>'
                     f'<div style="font-size:12.5px;color:#374151;margin-top:4px">{e(m["when"])}</div></div>')
            txt.append(f"- {m['subject']}\n  {m['sender']}\n  {m['when']}")

    def cards(jobs):
        for gi, group in enumerate(by_company(jobs)):
            top_gap = "18px" if gi else "4px"
            h.append(f'<table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="border-collapse:collapse;margin:{top_gap} 0 18px">'
                     f'<tr><td style="padding:0 0 6px;border-bottom:1.5px solid #cfc8b8;font-family:{serif};font-size:19px;color:#1b365d">{e(group[0]["company"])}</td></tr>')
            txt.append(f"\n{group[0]['company'].upper()}\n" + "-" * len(group[0]["company"]))
            for idx, j in enumerate(group):
                rows, facts = fields(j, kind)
                url = j["url"] if re.match(r"https?://", j["url"]) else ""
                sep = "border-top:1px solid #d9d3c7;padding-top:16px;" if idx else "padding-top:12px;"
                h.append(f'<tr><td style="{sep}padding-bottom:14px">'
                         f'<div style="font-family:{serif};font-size:16.5px;font-weight:bold;color:#1c2430;line-height:1.3">{e(j["title"])}</div>'
                         + (f'<div style="margin:3px 0 10px;font-size:12px;color:#667085">{e(facts)}</div>' if facts else '<div style="height:8px"></div>'))
                txt.append(f"{j['title']}" + (f"\n  {facts}" if facts else ""))
                h.append('<table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="border-collapse:collapse;margin:0 0 12px">')
                for label, value in rows:
                    h.append('<tr>'
                             f'<td width="118" valign="top" style="padding:6px 12px 6px 0;border-bottom:1px solid #ece8df;font-family:{sans};font-size:10.5px;letter-spacing:0.7px;text-transform:uppercase;color:#667085">{e(label)}</td>'
                             f'<td valign="top" style="padding:6px 0;border-bottom:1px solid #ece8df;font-family:{sans};font-size:13.5px;color:#1c2430;line-height:1.45">{e(value)}</td>'
                             '</tr>')
                    txt.append(f"  {label}: {value}")
                h.append('</table>')
                if url:
                    h.append('<table role="presentation" cellspacing="0" cellpadding="0" style="border-collapse:collapse">'
                             f'<tr><td bgcolor="#1b365d" style="background:#1b365d;border-radius:2px">'
                             f'<a href="{e(url, quote=True)}" style="display:inline-block;padding:8px 16px;font-family:{sans};font-size:12px;letter-spacing:0.5px;color:#ffffff;text-decoration:none;font-weight:bold">View Posting &amp; Apply &rarr;</a>'
                             '</td></tr></table>')
                    txt.append(f"  Apply: {url}")
                h.append('</td></tr>')
            h.append('</table>')

    if box["new"]:
        heading(f"New Openings ({len(box['new'])})")
        cards(box["new"])
    if box["maybe"]:
        heading(f"Confirm Experience ({len(box['maybe'])})", "These postings did not specify years of experience — verify before applying.")
        cards(box["maybe"])
    if box["again"]:
        heading(f"Still Open ({len(box['again'])})")
        for j in box["again"]:
            pay = f"  \u00b7  {j['salary']}" if j["salary"] else ""
            h.append(f'<p style="margin:0 0 10px;padding-bottom:8px;border-bottom:1px solid #ece8df">'
                     f'<a href="{e(j["url"], quote=True)}" style="font-family:{serif};font-size:15px;color:#1b365d;text-decoration:none;font-weight:bold">{e(j["title"])}</a>'
                     f'<span style="color:#4a5360"> \u2014 {e(j["company"])}</span><br>'
                     f'<span style="font-size:12px;color:#667085">{e(j["exp"] or "Experience not stated")}{e(pay)}  \u00b7  {e(j["location"])}  \u00b7  First sent {nice(j["first_sent"])}</span></p>')
            txt.append(f"- {j['title']}, {j['company']} ({j['exp'] or 'experience not stated'}{pay}, {j['location']})\n  {j['url']}")
    if not new and not box["again"]:
        h.append(f'<p style="margin:22px 0;font-family:{serif};font-style:italic;font-size:15px;color:#5b6472;text-align:center">No open postings met all of your criteria today.</p>')
        txt.append("\nNo open postings met all of your criteria today.")
    foot = "Automated edition generated by Daily Job Report."
    if failed:
        shown = ", ".join(failed[:12]) + (f" and {len(failed) - 12} more" if len(failed) > 12 else "")
        foot = f"Career feeds unavailable today ({len(failed)}): {shown}. {foot}"
    h.append('</td></tr>'
             f'<tr><td style="padding:14px 32px 20px;border-top:1px solid #e3ded4;background:#faf8f4;font-size:11.5px;color:#667085;line-height:1.5">{e(foot)}</td></tr>'
             '</table></div>')
    txt.append("\n" + foot)
    return subject, "\n".join(h), "\n".join(txt)

def mail_page(title, body):
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{html.escape(title)}</title></head><body style="margin:0;padding:0;background:#f6f4ef">{body}</body></html>')

def send(cfg, subject, body, text):
    m = EmailMessage()
    m["Subject"], m["From"], m["To"], m["Date"] = subject, cfg["gmail"], ", ".join(SEND_TO), email.utils.localtime()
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
    print(f"The report will be sent to {', '.join(SEND_TO)} (change this in profile.json).\n")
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
        return (f"{alerts['emails']} job alert emails arrived, but no jobs could be read from them. "
                "If this repeats, the details are in alert_sample.txt.")
    return "No job alert emails arrived in the last 3 days. The README shows how to turn them on for LinkedIn, Naukri and others."

def check(cfg):
    bad, total = 0, 0
    for c, jobs, err in collect(cfg):
        bad += bool(err)
        fit = [assess(j) for j in jobs]
        fits, silent = fit.count("ok"), fit.count("unstated")
        total += fits
        print(f"{'FAIL' if err else 'ok  '} {c['name']:<24} {err or f'{len(jobs)} developer jobs in your cities, {fits} fit, {silent} do not state experience'}")
    print(f"\n{total} jobs meet every condition today." + (f" {bad} feed(s) did not answer." if bad else ""))
    try:
        g = read_gmail(cfg, False)
        print(f"ok   Gmail: {len(g['applied'])} application emails, {len(g['urgent'])} interview or test emails")
        a = g["alerts"]
        if a:
            print(f"{'ok  ' if a['cards'] else 'NOTE'} Job alerts, last 3 days: {a['emails']} emails, {a['cards']} jobs read, {len(a['jobs'])} fit")
            for site, n in a["sites"].items():
                print(f"       {site}: {n} jobs read")
            print(alert_note(a))
    except Exception as e:
        print(f"FAIL Gmail: {type(e).__name__}: {e}")

def load_state():
    s = load_json(STATE, {"seen": {}, "sent": {}})
    oldest = (date.today() - timedelta(days=120)).isoformat()
    seen = {k: v if isinstance(v, dict) else {"first": v, "last": v} for k, v in s["seen"].items()}   # reads the old format too
    sent = s.get("sent") or {k: s.get("last_sent", "") for k in KINDS}
    return {"seen": {k: v for k, v in seen.items() if v["last"] >= oldest}, "sent": sent}

def at(clock):
    return datetime.combine(date.today(), datetime.strptime(clock, "%H:%M").time())

def say(text):
    print(f"{datetime.now():%Y-%m-%d %H:%M} {text}")

def main():
    if sys.stdout and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    ap = argparse.ArgumentParser()
    for f in ("setup", "find", "check", "preview", "force", "scheduled"):
        ap.add_argument("--" + f, action="store_true")
    a, cfg = ap.parse_args(), load_cfg()
    if a.setup:
        return setup()
    if a.find:
        return find()
    if a.check:
        return check(cfg)
    ready = bool(cfg.get("gmail") and cfg.get("app_password"))
    if not ready and not a.preview:
        sys.exit("Run setup first: python job_report.py --setup")
    state, today, started = load_state(), date.today().isoformat(), time.time()
    due = [k for k in KINDS if a.force or a.preview or state["sent"].get(k) != today]
    if not due:
        return say("both of today's emails were already sent.")
    if not a.preview and not wait_online():
        say("no internet; the next backup time will try again.")
        sys.exit(1)

    gmail, notes = None, {k: [] for k in KINDS}
    with ThreadPoolExecutor(1) as ex:            # Gmail is read while the feeds load
        mail = ex.submit(read_gmail, cfg, not state["seen"]) if ready else None
        results = collect(cfg)
        try:
            gmail = mail.result() if mail else None
        except Exception as e:
            say(f"Gmail could not be read ({type(e).__name__}).")
    if gmail:
        note = alert_note(gmail["alerts"])
        notes["sites"] += [note] if note else []
        if not a.force and not a.preview:
            for k in set(due) & gmail["done"]:   # sent already, but state.json did not know
                say(f"{KINDS[k]}: found in the Sent folder, not sending again.")
                state["sent"][k] = today
            due = [k for k in due if k not in gmail["done"]]
        if not state["seen"]:                    # state.json was lost: relearn it from the sent emails
            for _, jobs, _ in results + [(None, (gmail["alerts"] or {}).get("jobs", []), None)]:
                for j in jobs:
                    days = gmail["mailed"].get(j["url"])
                    if days:
                        state["seen"][key(j)] = {"first": min(days), "last": max(days)}
    else:
        notes["career"].append("Gmail could not be read, so jobs you already applied to may appear.")
        notes["sites"].append("Gmail could not be read, so there are no job alerts today.")

    boxes = choose(results, gmail["alerts"]["jobs"] if gmail and gmail["alerts"] else [], state["seen"],
                   gmail["applied"] if gmail else [], load_json(HERE / "skip_ids.json", []))
    boxes["sites"]["adzuna"] = any(c["name"] == "Adzuna" and not err for c, _, err in results)
    career = [(c, err) for c, _, err in results if c["name"] != "Adzuna"]
    failed = [c["name"] for c, err in career if err]
    mails = {"career": build("career", boxes["career"], gmail["urgent"] if gmail else [], failed, notes["career"]),
             "sites": build("sites", boxes["sites"], notes=notes["sites"])}
    if a.preview:
        for k, (subject, body, _) in mails.items():
            out = HERE / f"preview_{k}.html"
            out.write_text(mail_page(subject, body), encoding="utf-8")
            webbrowser.open(out.as_uri())
            print(f"Preview only, nothing emailed: {subject}\n  {out}")
        return

    # A scheduled run that lost its source waits for the next backup time. The last one sends whatever it has.
    if a.scheduled and datetime.now() < max(at(t) for t in [SEND_TIME] + BACKUP_TIMES):
        if len(failed) * 2 > len(career) and "career" in due:
            say(f"{len(failed)} of {len(career)} career pages did not answer; Career Pages waits for the next backup time.")
            due.remove("career")
        if not gmail and "sites" in due:
            say("Job Websites waits for the next backup time, because Gmail could not be read.")
            due.remove("sites")
    if a.scheduled and due and datetime.now() < at(SEND_TIME):
        say(f"ready; sending at {SEND_TIME}.")
        while datetime.now() < at(SEND_TIME):    # short naps, so a laptop that slept sends as soon as it wakes
            time.sleep(min(20, max(0.2, (at(SEND_TIME) - datetime.now()).total_seconds())))
    problem = None
    for k in due:
        subject, body, text = mails[k]
        try:
            send(cfg, subject, body, text)
        except Exception as e:                   # one email failing must not stop the other
            problem = e
            say(f"{KINDS[k]} was not sent ({type(e).__name__}); the next backup time will try again.")
            continue
        for part in ("new", "maybe", "again"):   # remembered only after the email went out
            for j in boxes[k][part]:
                state["seen"].setdefault(key(j), {"first": today})["last"] = today
        state["sent"][k] = today
        save_json(STATE, state)
        say(f"sent to {', '.join(SEND_TO)}: {subject}")
    save_json(STATE, state)
    print(f"Finished in {time.time() - started:.0f} seconds.")
    if problem:
        sys.exit(1)

if __name__ == "__main__":
    main()

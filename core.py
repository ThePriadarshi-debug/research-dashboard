"""Database, config and shared helpers for the Research Dashboard."""
import os, re, json, sqlite3, datetime

import sys
if getattr(sys, "frozen", False):          # running as the packaged .exe / app
    RES = getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))   # bundled files (static/)
    BASE = os.path.dirname(os.path.abspath(sys.executable))           # data lives next to the exe
else:
    RES = BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("RD_DATA", os.path.join(BASE, "data"))
DB_PATH = os.environ.get("RD_DB", os.path.join(DATA, "research.db"))
CONFIG_PATH = os.path.join(DATA, "config.json")

DEFAULT_CONFIG = {
    "research_focus": "",
    "field": "",
    "setup_done": False,
    "openalex_mailto": "",
    "radar_lookback_days": 30,
    "radar_auto_hours": 24,
    "n_domains": 0,
    "pdf_folders": [],
    "pdf_add_unmatched": False,
    "llm": {
        "provider": "none",            # none | ollama | anthropic
        "ollama_url": "http://localhost:11434",
        "ollama_model": "llama3.1:8b",
        "anthropic_model": "claude-sonnet-5-5",
    },
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS papers(
  id INTEGER PRIMARY KEY,
  title TEXT NOT NULL, norm_title TEXT, authors TEXT, year INTEGER, journal TEXT,
  doi TEXT, url TEXT, abstract TEXT, keywords TEXT,
  approach TEXT, cites INTEGER, source TEXT, status TEXT DEFAULT 'unread',
  is_mine INTEGER DEFAULT 0, notes TEXT DEFAULT '', theme_id INTEGER,
  openalex_id TEXT, published TEXT, ingested TEXT
);
CREATE INDEX IF NOT EXISTS ix_doi ON papers(doi);
CREATE INDEX IF NOT EXISTS ix_nt ON papers(norm_title);
CREATE INDEX IF NOT EXISTS ix_theme ON papers(theme_id);
CREATE TABLE IF NOT EXISTS themes(
  id INTEGER PRIMARY KEY, domain TEXT, name TEXT, description TEXT, keywords TEXT, created TEXT
);
CREATE TABLE IF NOT EXISTS gaps(
  id INTEGER PRIMARY KEY, theme_id INTEGER, text TEXT, origin TEXT, status TEXT DEFAULT 'open', created TEXT
);
CREATE TABLE IF NOT EXISTS possibilities(
  id INTEGER PRIMARY KEY, theme_id INTEGER, title TEXT, text TEXT, origin TEXT, starred INTEGER DEFAULT 0, created TEXT
);
CREATE TABLE IF NOT EXISTS radar_queries(
  id INTEGER PRIMARY KEY, query TEXT, active INTEGER DEFAULT 1, last_run TEXT
);
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS chunks(id INTEGER PRIMARY KEY, paper_id INTEGER, page INTEGER, text TEXT);
CREATE INDEX IF NOT EXISTS ix_chunk_paper ON chunks(paper_id);
"""

DEFAULT_QUERIES = []   # each user sets their own topics in the first-run setup


def now():
    return datetime.datetime.now().replace(microsecond=0).isoformat(sep=" ")


def today():
    return datetime.date.today().isoformat()


def connect():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    cols = {r[1] for r in con.execute("pragma table_info(papers)")}
    for col, typ in (("pdf_path", "TEXT"), ("pdf_mtime", "REAL")):
        if col not in cols:
            con.execute(f"alter table papers add column {col} {typ}")
    if con.execute("select count(*) from radar_queries").fetchone()[0] == 0 and not get_meta(con, "queries_seeded"):
        for q in DEFAULT_QUERIES:
            con.execute("insert into radar_queries(query) values(?)", (q,))
        set_meta(con, "queries_seeded", "1")
        con.commit()
    return con


def get_meta(con, key, default=None):
    r = con.execute("select value from meta where key=?", (key,)).fetchone()
    return r[0] if r else default


def set_meta(con, key, value):
    con.execute("insert or replace into meta(key,value) values(?,?)", (key, str(value)))


def load_config():
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    if os.path.exists(CONFIG_PATH):
        try:
            user = json.load(open(CONFIG_PATH, encoding="utf-8"))
            llm = user.pop("llm", {})
            cfg.update(user)
            cfg["llm"].update(llm)
        except Exception:
            pass
    return cfg


def save_config(cfg):
    os.makedirs(DATA, exist_ok=True)
    json.dump(cfg, open(CONFIG_PATH, "w", encoding="utf-8"), indent=2)


def norm_title(t):
    return re.sub(r"[^a-z0-9]", "", (t or "").lower())[:200]


def clean_doi(d):
    if not d:
        return None
    d = d.strip().lower()
    d = re.sub(r"^(https?://)?(dx\.)?doi\.org/", "", d)
    d = d.replace("doi:", "").strip()
    return d or None


APPROACH_RULES = [
    ("Review", r"\b(review|meta-analysis|state[- ]of[- ]the[- ]art|perspective|bibliometric)\b"),
    ("ML", r"\b(machine learning|neural network|deep learning|random forest|xgboost|gradient boost\w*|support vector|"
           r"artificial intelligence|bayesian optimi[sz]ation|data[- ]driven|surrogate model)\b"),
    ("LCA/TEA", r"(\blife[- ]cycle\b|\blca\b|techno[- ]?economic|\btea\b|cost[- ]benefit|environmental impact assessment)"),
    ("Modelling", r"\b(modell?ing|simulation|kinetic model|flux balance|numerical|computational|molecular dynamics|"
                  r"response surface|finite element|genome[- ]scale)\b"),
    ("Experimental", r"\b(experiment\w*|batch|column leaching|bioreactor|shake flask|"
                     r"was (?:investigated|studied|evaluated)|were (?:investigated|studied|evaluated))\b"),
]


def classify_approach(title, abstract):
    text = f"{title or ''} {abstract or ''}".lower()
    found = [name for name, rx in APPROACH_RULES if re.search(rx, text)]
    if "Review" in found and re.search(APPROACH_RULES[0][1], (title or "").lower()):
        return "Review"
    found = [f for f in found if f != "Review"] or found
    return ", ".join(found[:2]) if found else ""


def upsert_paper(con, p, source, status="unread"):
    """Insert a paper dict, or fill gaps in an existing one. Returns (id, inserted)."""
    title = (p.get("title") or "").strip().rstrip(".")
    nt = norm_title(title)
    if len(nt) < 8:
        return None, False
    doi = clean_doi(p.get("doi"))
    row = None
    if doi:
        row = con.execute("select * from papers where doi=?", (doi,)).fetchone()
    if not row:
        row = con.execute("select * from papers where norm_title=?", (nt,)).fetchone()
    year = p.get("year")
    try:
        year = int(str(year)[:4]) if year else None
    except ValueError:
        year = None
    if row:
        updates = {}
        for k, v in (("abstract", p.get("abstract")), ("doi", doi), ("journal", p.get("journal")),
                     ("year", year), ("authors", p.get("authors")), ("url", p.get("url")),
                     ("keywords", p.get("keywords"))):
            if v and not row[k]:
                updates[k] = v
        if p.get("cites") is not None and (row["cites"] or 0) < p["cites"]:
            updates["cites"] = p["cites"]
        if updates:
            con.execute(f"update papers set {', '.join(k + '=?' for k in updates)} where id=?",
                        (*updates.values(), row["id"]))
        return row["id"], False
    cur = con.execute(
        """insert into papers(title,norm_title,authors,year,journal,doi,url,abstract,keywords,approach,cites,
           source,status,is_mine,openalex_id,published,ingested) values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (title, nt, p.get("authors"), year, p.get("journal"), doi, p.get("url"), p.get("abstract"),
         p.get("keywords"), classify_approach(title, p.get("abstract")), p.get("cites"), source, status,
         1 if p.get("is_mine") else 0, p.get("openalex_id"), p.get("published"), today()))
    return cur.lastrowid, True


def assign_theme(con, pid):
    """Put a newly added paper into the best-matching existing theme by keyword overlap."""
    p = con.execute("select title, abstract, keywords from papers where id=?", (pid,)).fetchone()
    text = f" {p['title']} {p['title']} {p['abstract'] or ''} {p['keywords'] or ''} ".lower()
    best, best_score = None, 0.0
    for t in con.execute("select id, keywords from themes"):
        kws = json.loads(t["keywords"] or "[]")
        score = sum((len(kws) - i) for i, k in enumerate(kws) if k in text)
        if score > best_score:
            best, best_score = t["id"], score
    con.execute("update papers set theme_id=? where id=?", (best, pid))
    return best

#!/usr/bin/env python3
"""Research Dashboard: local server.  Run:  python app.py   then open http://127.0.0.1:8765"""
import os, re, io, csv, sys, json, argparse, datetime, threading, webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

import core, importers, themes, radar, insights, pdfs, facts
from core import connect, now, get_meta, set_meta, load_config, save_config

STATIC = os.path.join(core.RES, "static")
ROUTES = []


def route(method, pattern):
    def deco(fn):
        ROUTES.append((method, re.compile("^" + pattern + "$"), fn))
        return fn
    return deco


def week_ago():
    return (datetime.date.today() - datetime.timedelta(days=7)).isoformat()

# ---------------- read endpoints ----------------

@route("GET", "/api/stats")
def stats(con, q, b):
    one = lambda sql, *a: con.execute(sql, a).fetchone()[0]
    return {
        "papers": one("select count(*) from papers where status!='queue'"),
        "themes": one("select count(*) from themes"),
        "domains": one("select count(distinct domain) from themes"),
        "queue": one("select count(*) from papers where status='queue'"),
        "new_week": one("select count(*) from papers where status!='queue' and ingested>=?", week_ago()),
        "mine": one("select count(*) from papers where is_mine=1"),
        "with_pdf": one("select count(*) from papers where pdf_path is not null and status!='queue'"),
        "possibilities": one("select count(*) from possibilities"),
        "open_gaps": one("select count(*) from gaps where status='open'"),
        "gaps_with_new": one("""select count(*) from gaps g where status='open' and exists(
                select 1 from papers p where p.theme_id=g.theme_id and p.status!='queue' and p.ingested>substr(g.created,1,10))"""),
        "updated": get_meta(con, "last_refresh") or get_meta(con, "last_import") or "never",
        "radar_last_run": get_meta(con, "radar_last_run"),
        "llm": insights.llm_status(),
        "needs_setup": not load_config().get("setup_done") and one("select count(*) from papers") == 0,
        "field": load_config().get("field", ""),
    }


@route("GET", "/api/tree")
def tree(con, q, b):
    wa = week_ago()
    rows = con.execute("""select t.id, t.domain, t.name, t.description,
            sum(case when p.status!='queue' then 1 else 0 end) n,
            sum(case when p.status!='queue' and p.ingested>=? then 1 else 0 end) nw,
            sum(case when p.status='unread' then 1 else 0 end) unread
          from themes t left join papers p on p.theme_id=t.id group by t.id order by t.domain, n desc""", (wa,)).fetchall()
    doms = {}
    for r in rows:
        d = doms.setdefault(r["domain"], {"domain": r["domain"], "count": 0, "new": 0, "unread": 0, "themes": []})
        d["count"] += r["n"] or 0
        d["new"] += r["nw"] or 0
        d["unread"] += r["unread"] or 0
        d["themes"].append({"id": r["id"], "name": r["name"], "description": r["description"],
                            "count": r["n"] or 0, "new": r["nw"] or 0, "unread": r["unread"] or 0})
    out = sorted(doms.values(), key=lambda d: -d["count"])
    uns = con.execute("select count(*) from papers where theme_id is null and status!='queue'").fetchone()[0]
    return {"domains": out, "unsorted": uns}


SORTS = {"year": "coalesce(p.year,0) desc, p.id desc", "year_asc": "coalesce(p.year,9999) asc",
         "cites": "coalesce(p.cites,-1) desc", "title": "p.title collate nocase", "ingested": "p.ingested desc, p.id desc"}


def paper_filter(q):
    where, args = ["p.status!='queue'"], []
    if q.get("theme") == "none":
        where.append("p.theme_id is null")
    elif q.get("theme"):
        where.append("p.theme_id=?"); args.append(int(q["theme"]))
    if q.get("domain"):
        where.append("t.domain=?"); args.append(q["domain"])
    if q.get("status"):
        where.append("p.status=?"); args.append(q["status"])
    if q.get("approach"):
        where.append("p.approach like ?"); args.append(f"%{q['approach']}%")
    if q.get("ymin"):
        where.append("p.year>=?"); args.append(int(q["ymin"]))
    if q.get("ymax"):
        where.append("p.year<=?"); args.append(int(q["ymax"]))
    if q.get("mine") == "1":
        where.append("p.is_mine=1")
    if q.get("pdf") == "1":
        where.append("p.pdf_path is not null")
    if q.get("new") == "1":
        where.append("p.ingested>=?"); args.append(week_ago())
    if q.get("ids"):
        ids = [int(x) for x in q["ids"].split(",") if x.strip().isdigit()]
        where.append(f"p.id in ({','.join('?' * len(ids)) or 'null'})"); args += ids
    for term in (q.get("q") or "").split():
        where.append("(p.title like ? or p.authors like ? or p.journal like ? or p.abstract like ? or p.keywords like ?)")
        args += [f"%{term}%"] * 5
    return " and ".join(where), args


@route("GET", "/api/papers")
def papers(con, q, b):
    where, args = paper_filter(q)
    order = SORTS.get(q.get("sort"), SORTS["year"])
    limit = min(int(q.get("limit", 500)), 5000)
    total = con.execute(f"select count(*) from papers p left join themes t on t.id=p.theme_id where {where}", args).fetchone()[0]
    rows = con.execute(f"""select p.id,p.title,p.authors,p.year,p.journal,p.doi,p.url,p.approach,p.cites,p.status,p.is_mine,
            p.notes,p.ingested,p.source,p.theme_id,(p.pdf_path is not null) has_pdf,t.name theme,t.domain from papers p left join themes t on t.id=p.theme_id
            where {where} order by {order} limit ?""", args + [limit]).fetchall()
    return {"total": total, "papers": [dict(r) for r in rows]}


@route("GET", r"/api/papers/(\d+)")
def paper(con, q, b, pid):
    r = con.execute("select p.*, t.name theme, t.domain from papers p left join themes t on t.id=p.theme_id where p.id=?",
                    (int(pid),)).fetchone()
    return dict(r) if r else {"error": "not found"}


@route("GET", r"/api/pdf/(\d+)")
def get_pdf(con, q, b, pid):
    r = con.execute("select pdf_path from papers where id=?", (int(pid),)).fetchone()
    if not r or not r[0] or not os.path.isfile(r[0]):
        return {"error": "PDF not found on disk. Re-scan your PDF folders."}
    return ("application/pdf", open(r[0], "rb").read(), None)


@route("POST", r"/api/pdf/(\d+)/open")
def open_pdf(con, q, b, pid):
    r = con.execute("select pdf_path from papers where id=?", (int(pid),)).fetchone()
    if not r or not r[0] or not os.path.isfile(r[0]):
        return {"error": "PDF not found on disk. Re-scan your PDF folders."}
    pdfs.open_local(r[0], b.get("mode", "app"))
    return {"ok": True}


@route("POST", r"/api/pdf/(\d+)/fetch")
def fetch_pdf(con, q, b, pid):
    return pdfs.fetch_oa(con, int(pid))


@route("POST", "/api/pdfs/fetch")
def fetch_many(con, q, b):
    n = pdfs.start_fetch(con, [int(i) for i in b.get("ids", [])] or None)
    return {"started": n} if n else {"error": "A download run is already going, or nothing needs a PDF."}


@route("GET", "/api/pdfs/status")
def pdf_status(con, q, b):
    s = dict(pdfs.STATE)
    s["unmatched"] = s["unmatched"][:300]
    s["unmatched_total"] = len(pdfs.STATE["unmatched"])
    s["with_pdf"] = con.execute("select count(*) from papers where pdf_path is not null").fetchone()[0]
    s["without_pdf"] = con.execute("select count(*) from papers where pdf_path is null and status!='queue'").fetchone()[0]
    s["last_scan"] = get_meta(con, "pdf_last_scan")
    s["fetch"] = dict(pdfs.FETCH)
    return s


@route("POST", "/api/pdfs/scan")
def pdf_scan(con, q, b):
    cfg = load_config()
    folders = [f.strip() for f in b.get("folders", cfg.get("pdf_folders", [])) if f.strip()]
    if not folders:
        return {"error": "Add at least one folder."}
    cfg["pdf_folders"] = folders
    cfg["pdf_add_unmatched"] = bool(b.get("add_unmatched"))
    save_config(cfg)
    try:
        import pypdf  # noqa
    except ImportError:
        return {"error": "pypdf is not installed. Run: .venv\\Scripts\\python -m pip install pypdf"}
    return {"started": pdfs.start(folders, cfg["pdf_add_unmatched"])}


@route("POST", r"/api/papers/(\d+)/pdf")
def link_pdf(con, q, b, pid):
    path = os.path.abspath((b.get("path") or "").strip().strip('"'))
    if not os.path.isfile(path):
        return {"error": "File not found: " + path}
    pages, _ = pdfs.read_pdf(path)
    pdfs._store(con, int(pid), path, pages)
    con.commit()
    return {"ok": True, "pages": len(pages)}


@route("GET", "/api/map/graph")
def map_graph(con, q, b):
    types = [t for t in (q.get("types") or "").split(",") if t] or None
    return facts.graph(con, q.get("ymin"), q.get("ymax"), int(q.get("min") or 2), int(q.get("max") or 120),
                       types, q.get("theme") or None)


@route("GET", "/api/map/details")
def map_details(con, q, b):
    return facts.details(con, q.get("a", ""), q.get("b") or None)


@route("GET", "/api/map/status")
def map_status(con, q, b):
    s = dict(facts.STATE)
    s["built"] = get_meta(con, "map_built")
    s["llm"] = insights.llm_status()["ready"]
    return s


@route("POST", "/api/map/build")
def map_build(con, q, b):
    return {"started": facts.start(bool(b.get("llm")))}


@route("GET", "/api/overview")
def overview(con, q, b):
    by_year = [dict(r) for r in con.execute("select year, count(*) n from papers where status!='queue' and year is not null "
                                            "group by year order by year")]
    by_approach = {}
    for (a,) in con.execute("select approach from papers where status!='queue'"):
        for x in (a or "Unclassified").split(", "):
            by_approach[x or "Unclassified"] = by_approach.get(x or "Unclassified", 0) + 1
    status = {r[0]: r[1] for r in con.execute("select status, count(*) from papers where status!='queue' group by status")}
    journals = [dict(r) for r in con.execute("select journal, count(*) n from papers where status!='queue' and journal!='' "
                                             "group by journal order by n desc limit 12")]
    return {"by_year": by_year, "by_approach": by_approach, "status": status, "journals": journals}


@route("GET", "/api/queue")
def queue(con, q, b):
    rows = con.execute("select id,title,authors,year,journal,doi,abstract,approach,published from papers "
                       "where status='queue' order by published desc, id desc").fetchall()
    return {"papers": [dict(r) for r in rows]}


@route("GET", "/api/radar/queries")
def radar_queries(con, q, b):
    return {"queries": [dict(r) for r in con.execute("select * from radar_queries order by id")],
            "last_run": get_meta(con, "radar_last_run"), "cites_last_run": get_meta(con, "cites_last_run")}


@route("GET", "/api/gaps")
def gaps(con, q, b):
    rows = con.execute("""select g.*, t.name theme, t.domain,
          (select count(*) from papers p where p.theme_id=g.theme_id and p.status!='queue' and p.ingested>substr(g.created,1,10)) new_papers
          from gaps g left join themes t on t.id=g.theme_id order by g.status, t.domain, t.name, g.id""").fetchall()
    return {"gaps": [dict(r) for r in rows]}


@route("GET", "/api/possibilities")
def possibilities(con, q, b):
    rows = con.execute("""select x.*, t.name theme, t.domain from possibilities x left join themes t on t.id=x.theme_id
          order by x.starred desc, x.id desc""").fetchall()
    return {"possibilities": [dict(r) for r in rows]}


@route("GET", "/api/config")
def get_config(con, q, b):
    return {"config": load_config(), "llm": insights.llm_status(), "db": core.DB_PATH}


@route("GET", "/api/export")
def export(con, q, b):
    where, args = paper_filter(q)
    rows = con.execute(f"select p.*, t.name theme, t.domain from papers p left join themes t on t.id=p.theme_id "
                       f"where {where} order by coalesce(p.year,0) desc", args).fetchall()
    if q.get("format") == "bib":
        out = []
        for r in rows:
            first = (r["authors"] or "anon").split(";")[0].split(",")[0].split()[-1] if r["authors"] else "anon"
            key = re.sub(r"\W", "", f"{first}{r['year'] or ''}{(r['title'] or '').split()[0]}")
            authors = " and ".join(a.strip() for a in (r["authors"] or "").split(";") if a.strip())
            f = {"title": r["title"], "author": authors, "year": r["year"], "journal": r["journal"], "doi": r["doi"],
                 "abstract": r["abstract"], "keywords": r["keywords"]}
            body = ",\n".join(f"  {k} = {{{v}}}" for k, v in f.items() if v)
            out.append(f"@article{{{key},\n{body}\n}}")
        return ("text/plain; charset=utf-8", "\n\n".join(out), "papers.bib")
    buf = io.StringIO()
    w = csv.writer(buf)
    cols = ["title", "authors", "year", "journal", "doi", "approach", "cites", "status", "is_mine", "domain", "theme", "notes", "abstract"]
    w.writerow(cols)
    for r in rows:
        w.writerow([r[c] for c in cols])
    return ("text/csv; charset=utf-8", buf.getvalue(), "papers.csv")

# ---------------- write endpoints ----------------

@route("PATCH", r"/api/papers/(\d+)")
def patch_paper(con, q, b, pid):
    allowed = {k: v for k, v in b.items() if k in ("status", "is_mine", "notes", "theme_id", "approach")}
    if allowed:
        con.execute(f"update papers set {', '.join(k + '=?' for k in allowed)} where id=?", (*allowed.values(), int(pid)))
        con.commit()
    return {"ok": True}


@route("POST", "/api/papers/bulk")
def bulk(con, q, b):
    ids = [int(i) for i in b.get("ids", [])]
    field = b.get("field", "status")
    if field not in ("status", "is_mine") or not ids:
        return {"error": "bad request"}
    con.execute(f"update papers set {field}=? where id in ({','.join('?' * len(ids))})", [b.get("value")] + ids)
    con.commit()
    return {"ok": True, "n": len(ids)}


@route("POST", "/api/papers")
def add_paper(con, q, b):
    pid, ins = core.upsert_paper(con, b, b.get("source", "manual"))
    if pid is None:
        return {"error": "Title is required"}
    if b.get("is_mine"):
        con.execute("update papers set is_mine=1 where id=?", (pid,))
    if ins:
        core.assign_theme(con, pid)
    con.commit()
    return {"id": pid, "inserted": ins}


@route("POST", "/api/import")
def do_import(con, q, b):
    try:
        items = importers.parse(b.get("filename", ""), b.get("content", ""))
    except ValueError as e:
        return {"error": str(e)}
    added = 0
    new_ids = []
    for p in items:
        if b.get("mine"):
            p["is_mine"] = True
        pid, ins = core.upsert_paper(con, p, "zotero")
        if ins:
            added += 1
            new_ids.append(pid)
        elif pid and b.get("mine"):
            con.execute("update papers set is_mine=1 where id=?", (pid,))
    has_themes = con.execute("select count(*) from themes").fetchone()[0]
    rebuilt = None
    if not has_themes or b.get("rebuild"):
        rebuilt = themes.rebuild(con, load_config().get("n_domains", 0))
    else:
        for pid in new_ids:
            core.assign_theme(con, pid)
    set_meta(con, "last_import", now())
    con.commit()
    return {"parsed": len(items), "added": added, "duplicates": len(items) - added, "rebuilt": rebuilt}


@route("POST", "/api/themes/rebuild")
def rebuild(con, q, b):
    return themes.rebuild(con, int(b.get("n_domains") or load_config().get("n_domains", 0)))


@route("POST", "/api/themes/llm_name")
def llm_name(con, q, b):
    if not insights.llm_status()["ready"]:
        return {"error": "No LLM ready. Configure one in Settings."}
    return insights.name_themes_with_llm(con)


@route("PATCH", r"/api/themes/(\d+)")
def patch_theme(con, q, b, tid):
    for k in ("name", "domain", "description"):
        if b.get(k):
            con.execute(f"update themes set {k}=? where id=?", (b[k], int(tid)))
    con.commit()
    return {"ok": True}


@route("POST", "/api/queue/decide")
def decide(con, q, b):
    ids = [int(i) for i in b.get("ids", [])]
    if b.get("accept"):
        for pid in ids:
            con.execute("update papers set status='unread', ingested=? where id=? and status='queue'", (core.today(), pid))
            core.assign_theme(con, pid)
    else:
        con.executemany("delete from papers where id=? and status='queue'", [(i,) for i in ids])
    con.commit()
    return {"ok": True, "n": len(ids)}


@route("POST", "/api/radar/queries")
def add_query(con, q, b):
    if (b.get("query") or "").strip():
        con.execute("insert into radar_queries(query) values(?)", (b["query"].strip(),))
        con.commit()
    return {"ok": True}


@route("PATCH", r"/api/radar/queries/(\d+)")
def patch_query(con, q, b, qid):
    con.execute("update radar_queries set active=? where id=?", (1 if b.get("active") else 0, int(qid)))
    con.commit()
    return {"ok": True}


@route("DELETE", r"/api/radar/queries/(\d+)")
def del_query(con, q, b, qid):
    con.execute("delete from radar_queries where id=?", (int(qid),))
    con.commit()
    return {"ok": True}


@route("POST", "/api/radar/run")
def run_radar(con, q, b):
    return radar.run(con, b.get("ids"))


@route("POST", "/api/refresh")
def refresh(con, q, b):
    r = {"radar": radar.run(con)}
    if b.get("cites"):
        r["cites"] = radar.refresh_citations(con)
    set_meta(con, "last_refresh", now())
    con.commit()
    return r


@route("POST", "/api/gaps/generate")
def gen_gaps(con, q, b):
    ids = [int(b["theme_id"])] if b.get("theme_id") else [r[0] for r in con.execute("select id from themes")]
    if len(ids) > 1 and insights.llm_status()["ready"]:
        def work(ids=ids):
            c = connect()
            for i in ids:
                insights.generate(c, i)
        threading.Thread(target=work, daemon=True).start()
        return {"started": len(ids), "background": True}
    res = [insights.generate(con, i) for i in ids]
    return {"done": len(res), "results": res[:5]}


@route("PATCH", r"/api/gaps/(\d+)")
def patch_gap(con, q, b, gid):
    if b.get("status") in ("open", "closed"):
        con.execute("update gaps set status=? where id=?", (b["status"], int(gid)))
    if b.get("text"):
        con.execute("update gaps set text=?, origin='manual' where id=?", (b["text"], int(gid)))
    con.commit()
    return {"ok": True}


@route("POST", "/api/gaps")
def add_gap(con, q, b):
    con.execute("insert into gaps(theme_id,text,origin,created) values(?,?,?,?)",
                (b.get("theme_id"), b.get("text", ""), "manual", now()))
    con.commit()
    return {"ok": True}


@route("PATCH", r"/api/possibilities/(\d+)")
def patch_poss(con, q, b, xid):
    con.execute("update possibilities set starred=? where id=?", (1 if b.get("starred") else 0, int(xid)))
    con.commit()
    return {"ok": True}


@route("DELETE", r"/api/possibilities/(\d+)")
def del_poss(con, q, b, xid):
    con.execute("delete from possibilities where id=?", (int(xid),))
    con.commit()
    return {"ok": True}


@route("POST", "/api/ask")
def ask(con, q, b):
    return insights.ask(con, b.get("question", ""), int(b["theme_id"]) if b.get("theme_id") else None)


@route("POST", "/api/setup")
def setup(con, q, b):
    cfg = load_config()
    cfg["field"] = (b.get("field") or "").strip()
    cfg["research_focus"] = (b.get("focus") or "").strip()
    cfg["openalex_mailto"] = (b.get("email") or "").strip()
    cfg["pdf_folders"] = [f.strip() for f in b.get("pdf_folders", []) if f.strip()]
    if b.get("llm") in ("none", "ollama", "anthropic"):
        cfg["llm"]["provider"] = b["llm"]
    cfg["setup_done"] = True
    save_config(cfg)
    existing = {r[0].lower() for r in con.execute("select query from radar_queries")}
    for t in b.get("topics", []):
        t = t.strip()
        if t and t.lower() not in existing:
            con.execute("insert into radar_queries(query) values(?)", (t,))
    con.commit()
    return {"ok": True}


@route("POST", "/api/config")
def post_config(con, q, b):
    cfg = load_config()
    llm = b.pop("llm", {})
    cfg.update({k: v for k, v in b.items() if k in cfg})
    cfg["llm"].update(llm)
    save_config(cfg)
    return {"ok": True, "llm": insights.llm_status()}

# ---------------- server ----------------

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, ctype, body, filename=None):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        elif ctype == "application/pdf":
            self.send_header("Content-Disposition", "inline")
        self.end_headers()
        self.wfile.write(data)

    def _handle(self, method):
        u = urlparse(self.path)
        if method == "GET" and not u.path.startswith("/api/"):
            path = "index.html" if u.path in ("/", "") else u.path.lstrip("/")
            full = os.path.normpath(os.path.join(STATIC, path))
            if full.startswith(STATIC) and os.path.isfile(full):
                ctype = {"html": "text/html", "js": "application/javascript", "css": "text/css",
                         "svg": "image/svg+xml", "txt": "text/plain"}.get(full.rsplit(".", 1)[-1], "application/octet-stream")
                return self._send(200, ctype + "; charset=utf-8", open(full, "rb").read())
            return self._send(404, "text/plain", "not found")
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}") if n else {}
        for m, rx, fn in ROUTES:
            mm = rx.match(u.path)
            if m == method and mm:
                con = connect()
                try:
                    res = fn(con, q, body, *mm.groups())
                except Exception as e:
                    import traceback; traceback.print_exc()
                    res = {"error": f"{type(e).__name__}: {e}"}
                finally:
                    con.close()
                if isinstance(res, tuple):
                    return self._send(200, res[0], res[1], res[2])
                return self._send(200, "application/json", json.dumps(res, default=str))
        self._send(404, "application/json", '{"error":"no route"}')

    def do_GET(self): self._handle("GET")
    def do_POST(self): self._handle("POST")
    def do_PATCH(self): self._handle("PATCH")
    def do_DELETE(self): self._handle("DELETE")


def auto_radar():
    """Run the radar in the background if it hasn't run within radar_auto_hours."""
    con = connect()
    try:
        hrs = float(load_config().get("radar_auto_hours", 24))
        last = get_meta(con, "radar_last_run")
        due = hrs > 0 and (not last or datetime.datetime.now() - datetime.datetime.fromisoformat(last) > datetime.timedelta(hours=hrs))
        if due and con.execute("select count(*) from papers").fetchone()[0]:
            print("Radar: checking OpenAlex for new papers…")
            print("Radar:", radar.run(con))
    except Exception as e:
        print("Radar skipped:", e)
    finally:
        con.close()


def main():
    ap = argparse.ArgumentParser(description="Research Dashboard")
    sub = ap.add_subparsers(dest="cmd")
    s = sub.add_parser("serve"); s.add_argument("--port", type=int, default=8765); s.add_argument("--no-browser", action="store_true")
    i = sub.add_parser("import"); i.add_argument("files", nargs="+"); i.add_argument("--mine", action="store_true")
    r = sub.add_parser("rebuild"); r.add_argument("--domains", type=int, default=0)
    sub.add_parser("radar")
    sub.add_parser("cites")
    pp = sub.add_parser("pdfs"); pp.add_argument("folders", nargs="+"); pp.add_argument("--add-unmatched", action="store_true")
    a = ap.parse_args()
    con = connect()
    if a.cmd == "import":
        for f in a.files:
            text = open(f, encoding="utf-8", errors="replace").read()
            print(f, do_import(con, {}, {"filename": f, "content": text, "mine": a.mine}))
        return
    if a.cmd == "rebuild":
        print(themes.rebuild(con, a.domains)); return
    if a.cmd == "radar":
        print(radar.run(con)); return
    if a.cmd == "pdfs":
        con.close(); pdfs.scan(a.folders, a.add_unmatched)
        st = dict(pdfs.STATE); print({k: st[k] for k in ("total", "matched", "skipped", "added")},
                                     f"unmatched: {len(st['unmatched'])}", *st["errors"][:10], sep="\n"); return
    if a.cmd == "cites":
        print(radar.refresh_citations(con)); return
    con.close()
    port = getattr(a, "port", 8765)
    threading.Thread(target=auto_radar, daemon=True).start()
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = f"http://127.0.0.1:{port}"
    print(f"Research Dashboard running at {url}  (Ctrl+C to stop)")
    if not getattr(a, "no_browser", False):
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()

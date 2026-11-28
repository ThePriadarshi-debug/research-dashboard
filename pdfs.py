"""Link PDFs on your computer to papers in the library and index their full text.

Matching order: DOI found in the first pages -> paper title found in the first pages -> title in the file name
(Zotero names files "Author - Year - Title.pdf"). Unmatched PDFs can optionally be added as new papers.
"""
import os, re, threading, traceback
from core import connect, clean_doi, upsert_paper, assign_theme, now, set_meta

DOI_RX = re.compile(r"\b(10\.\d{4,9}/[^\s\"<>]+)", re.I)
MAX_PAGES = 60
CHUNK = 1500

STATE = {"running": False, "total": 0, "done": 0, "matched": 0, "skipped": 0, "added": 0,
         "unmatched": [], "errors": [], "current": "", "finished": None}
_lock = threading.Lock()


def _norm(text):
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def find_pdfs(folders):
    out = []
    for f in folders:
        f = os.path.abspath(os.path.expanduser(str(f).strip().strip('"')))
        if not f or not os.path.isdir(f):
            STATE["errors"].append(f"Folder not found: {f}")
            continue
        for root, _, files in os.walk(f):
            out += [os.path.join(root, n) for n in files if n.lower().endswith(".pdf")]
    return sorted(set(out))


def read_pdf(path):
    from pypdf import PdfReader
    r = PdfReader(path)
    pages = []
    for p in r.pages[:MAX_PAGES]:
        try:
            pages.append(p.extract_text() or "")
        except Exception:
            pages.append("")
    title = ""
    try:
        title = (r.metadata.title or "") if r.metadata else ""
    except Exception:
        pass
    return pages, title


def _guess_title(pages, meta_title):
    if meta_title and len(meta_title) > 15 and not meta_title.lower().endswith((".doc", ".docx", ".pdf")):
        return meta_title.strip()
    for line in (pages[0] if pages else "").splitlines():
        line = line.strip()
        if 25 <= len(line) <= 250 and not re.search(r"(journal|elsevier|doi|http|©|received|volume)", line, re.I):
            return line
    return ""


def _match(path, pages, meta_title, by_doi, titles):
    head = " ".join(pages[:2])
    for m in DOI_RX.finditer(head[:8000]):
        d = clean_doi(m.group(1).rstrip(".,;)]}"))
        if d in by_doi:
            return by_doi[d]
    nh = _norm(head[:12000]) + _norm(meta_title)
    fname = _norm(os.path.basename(path))
    best, best_len = None, 0
    for pid, nt in titles:
        if len(nt) >= 20 and nt in nh and len(nt) > best_len:
            best, best_len = pid, len(nt)
        elif len(nt) >= 30 and nt[:45] in fname and len(nt) > best_len:
            best, best_len = pid, len(nt)
    return best


def _store(con, pid, path, pages):
    con.execute("update papers set pdf_path=?, pdf_mtime=? where id=?", (path, os.path.getmtime(path), pid))
    con.execute("delete from chunks where paper_id=?", (pid,))
    rows = []
    for i, text in enumerate(pages, 1):
        text = re.sub(r"\s+", " ", text).strip()
        for j in range(0, len(text), CHUNK):
            piece = text[j:j + CHUNK]
            if len(piece) > 40:
                rows.append((pid, i, piece))
    con.executemany("insert into chunks(paper_id,page,text) values(?,?,?)", rows)


def scan(folders, add_unmatched=False):
    con = connect()
    try:
        STATE.update(running=True, total=0, done=0, matched=0, skipped=0, added=0, unmatched=[], errors=[],
                     current="Finding PDFs…", finished=None)
        files = find_pdfs(folders)
        STATE["total"] = len(files)
        known = {r["pdf_path"]: r["pdf_mtime"] for r in con.execute("select pdf_path, pdf_mtime from papers where pdf_path is not null")}
        by_doi = {r["doi"]: r["id"] for r in con.execute("select id, doi from papers where doi is not null and status!='queue'")}
        titles = [(r["id"], r["norm_title"]) for r in con.execute("select id, norm_title from papers where status!='queue'")]
        for n, path in enumerate(files, 1):
            STATE.update(done=n - 1, current=os.path.basename(path))
            try:
                if path in known and known[path] == os.path.getmtime(path):
                    STATE["skipped"] += 1
                    continue
                pages, meta_title = read_pdf(path)
                pid = _match(path, pages, meta_title, by_doi, titles)
                if pid is None and add_unmatched:
                    head = " ".join(pages[:2])
                    m = DOI_RX.search(head)
                    title = _guess_title(pages, meta_title) or os.path.splitext(os.path.basename(path))[0]
                    abstract = ""
                    am = re.search(r"abstract[:.\s]*(.{200,1800}?)(?:keywords|1\.\s*introduction|introduction)", head, re.I | re.S)
                    if am:
                        abstract = re.sub(r"\s+", " ", am.group(1)).strip()
                    pid, ins = upsert_paper(con, {"title": title, "doi": m.group(1).rstrip(".,;)]}") if m else None,
                                                  "abstract": abstract}, "pdf")
                    if pid and ins:
                        assign_theme(con, pid)
                        STATE["added"] += 1
                        titles.append((pid, _norm(title)[:200]))
                if pid is None:
                    STATE["unmatched"].append(path)
                    continue
                _store(con, pid, path, pages)
                STATE["matched"] += 1
            except Exception as e:
                STATE["errors"].append(f"{os.path.basename(path)}: {type(e).__name__}: {e}")
            if n % 10 == 0:
                con.commit()
        set_meta(con, "pdf_last_scan", now())
        con.commit()
    except Exception:
        STATE["errors"].append(traceback.format_exc())
    finally:
        STATE.update(running=False, done=STATE["total"], current="", finished=now())
        con.close()


def start(folders, add_unmatched=False):
    with _lock:
        if STATE["running"]:
            return False
        STATE["running"] = True
    threading.Thread(target=scan, args=(folders, add_unmatched), daemon=True).start()
    return True


# ---------------- open / fetch ----------------
import sys, subprocess, json, urllib.request
from core import DATA, load_config

FETCH = {"running": False, "total": 0, "done": 0, "got": 0, "failed": 0, "current": "", "finished": None}


def open_local(path, mode="app"):
    """Open a PDF in the system's default PDF app, or reveal it in the file manager."""
    if not os.path.isfile(path):
        raise FileNotFoundError(path)
    if sys.platform.startswith("win"):
        if mode == "folder":
            subprocess.Popen(f'explorer /select,"{path}"')
        else:
            os.startfile(path)  # noqa: default PDF app
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", path] if mode == "folder" else ["open", path])
    else:
        subprocess.Popen(["xdg-open", os.path.dirname(path) if mode == "folder" else path])


def _safe_name(r):
    first = (r["authors"] or "Unknown").split(";")[0].split(",")[0].strip() or "Unknown"
    name = f"{first} - {r['year'] or 'nd'} - {(r['title'] or 'paper')[:80]}"
    return re.sub(r'[\\/:*?"<>|\r\n]+', " ", name).strip() + f" [{r['id']}].pdf"


def oa_urls(doi):
    from radar import _get
    data = _get({"filter": f"doi:{doi}", "select": "best_oa_location,open_access,locations", "per-page": 1})
    res = data.get("results") or []
    if not res:
        return []
    w, urls = res[0], []
    for loc in [w.get("best_oa_location") or {}] + (w.get("locations") or []):
        if loc and loc.get("pdf_url") and loc["pdf_url"] not in urls:
            urls.append(loc["pdf_url"])
    oa = (w.get("open_access") or {}).get("oa_url")
    if oa and oa not in urls:
        urls.append(oa)
    return urls


def fetch_oa(con, pid):
    r = con.execute("select id, title, authors, year, doi, pdf_path from papers where id=?", (pid,)).fetchone()
    if not r:
        return {"error": "paper not found"}
    if r["pdf_path"] and os.path.isfile(r["pdf_path"]):
        return {"ok": True, "path": r["pdf_path"], "already": True}
    if not r["doi"]:
        return {"error": "This paper has no DOI, so an open-access copy can't be looked up."}
    try:
        urls = oa_urls(r["doi"])
    except Exception as e:
        return {"error": f"OpenAlex lookup failed: {e}", "landing": f"https://doi.org/{r['doi']}"}
    folder = os.path.join(DATA, "pdfs")
    os.makedirs(folder, exist_ok=True)
    for url in urls:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (ResearchDashboard; academic use)",
                                                       "Accept": "application/pdf,*/*"})
            with urllib.request.urlopen(req, timeout=60) as resp:
                data = resp.read(80 * 1024 * 1024)
            if not data.startswith(b"%PDF"):
                continue
            path = os.path.join(folder, _safe_name(r))
            with open(path, "wb") as f:
                f.write(data)
            pages, _ = read_pdf(path)
            _store(con, pid, path, pages)
            con.commit()
            return {"ok": True, "path": path, "source": url}
        except Exception:
            continue
    return {"error": "No free open-access PDF found." if not urls else "Open-access copy exists but couldn't be downloaded automatically.",
            "landing": f"https://doi.org/{r['doi']}"}


def _fetch_many(ids):
    con = connect()
    try:
        FETCH.update(running=True, total=len(ids), done=0, got=0, failed=0, finished=None)
        for n, pid in enumerate(ids, 1):
            t = con.execute("select title from papers where id=?", (pid,)).fetchone()
            FETCH.update(done=n - 1, current=(t[0] if t else "")[:90])
            res = fetch_oa(con, pid)
            FETCH["got" if res.get("ok") else "failed"] += 1
    finally:
        FETCH.update(running=False, done=FETCH["total"], current="", finished=now())
        con.close()


def start_fetch(con, ids=None):
    if FETCH["running"]:
        return 0
    if not ids:
        ids = [r[0] for r in con.execute("select id from papers where pdf_path is null and doi is not null and status!='queue'")]
    threading.Thread(target=_fetch_many, args=(ids,), daemon=True).start()
    FETCH["running"] = True
    return len(ids)

"""OpenAlex radar: pull newly published papers for your saved queries, refresh citation counts."""
import json, datetime, urllib.request, urllib.parse
from core import upsert_paper, now, set_meta, load_config, clean_doi

API = "https://api.openalex.org/works"


def _get(params):
    cfg = load_config()
    if cfg.get("openalex_mailto"):
        params["mailto"] = cfg["openalex_mailto"]
    url = API + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": "ResearchDashboard/1.0"})
    with urllib.request.urlopen(req, timeout=40) as r:
        return json.load(r)


def _abstract(inv):
    if not inv:
        return ""
    pos = {}
    for word, idxs in inv.items():
        for i in idxs:
            pos[i] = word
    return " ".join(pos[i] for i in sorted(pos))


def work_to_paper(w):
    src = ((w.get("primary_location") or {}).get("source") or {})
    return {
        "title": w.get("display_name") or w.get("title") or "",
        "authors": "; ".join(a["author"]["display_name"] for a in w.get("authorships", []) if a.get("author")),
        "year": w.get("publication_year"),
        "journal": src.get("display_name"),
        "doi": w.get("doi"),
        "url": w.get("doi") or w.get("id"),
        "abstract": _abstract(w.get("abstract_inverted_index")),
        "keywords": "; ".join(k.get("display_name", "") for k in (w.get("keywords") or [])),
        "cites": w.get("cited_by_count"),
        "openalex_id": w.get("id"),
        "published": w.get("publication_date"),
    }


def run(con, query_ids=None):
    cfg = load_config()
    since = (datetime.date.today() - datetime.timedelta(days=int(cfg.get("radar_lookback_days", 30)))).isoformat()
    qs = con.execute("select * from radar_queries where active=1").fetchall()
    if query_ids:
        qs = [q for q in qs if q["id"] in query_ids]
    found, added, errors, ok_any = 0, 0, [], False
    for q in qs:
        try:
            data = _get({"search": q["query"], "filter": f"from_publication_date:{since}",
                         "sort": "publication_date:desc", "per-page": 50})
        except Exception as e:
            errors.append(f"{q['query']}: {e}")
            continue
        ok_any = True
        for w in data.get("results", []):
            p = work_to_paper(w)
            if not p["abstract"] and not p["title"]:
                continue
            found += 1
            _, ins = upsert_paper(con, p, "openalex", status="queue")
            added += ins
        con.execute("update radar_queries set last_run=? where id=?", (now(), q["id"]))
    if ok_any or not qs:
        set_meta(con, "radar_last_run", now())
    con.commit()
    return {"queries": len(qs), "found": found, "added_to_queue": added, "errors": errors}


def refresh_citations(con, limit=2000):
    rows = con.execute("select id, doi from papers where doi is not null and status!='queue' "
                       "order by coalesce(year,0) desc limit ?", (limit,)).fetchall()
    updated, errors = 0, []
    for i in range(0, len(rows), 50):
        batch = rows[i:i + 50]
        by_doi = {r["doi"]: r["id"] for r in batch}
        try:
            data = _get({"filter": "doi:" + "|".join(by_doi), "select": "doi,cited_by_count", "per-page": 50})
        except Exception as e:
            errors.append(str(e))
            break
        for w in data.get("results", []):
            pid = by_doi.get(clean_doi(w.get("doi")))
            if pid is not None:
                con.execute("update papers set cites=? where id=?", (w.get("cited_by_count"), pid))
                updated += 1
    set_meta(con, "cites_last_run", now())
    con.commit()
    return {"checked": len(rows), "updated": updated, "errors": errors}

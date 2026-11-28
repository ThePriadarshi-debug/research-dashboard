"""Gaps, possibilities and the corpus assistant. Uses a local Ollama model or the Anthropic API;
falls back to rule-based gaps and retrieval-only answers when no LLM is configured."""
import os, re, json, datetime, threading, urllib.request
import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer
from core import load_config, now

# ---------------- LLM ----------------

def llm_status():
    cfg = load_config()["llm"]
    p = cfg.get("provider", "none")
    if p == "anthropic":
        return {"provider": p, "ready": bool(os.environ.get("ANTHROPIC_API_KEY")), "model": cfg["anthropic_model"],
                "note": "" if os.environ.get("ANTHROPIC_API_KEY") else "Set ANTHROPIC_API_KEY before starting the app."}
    if p == "ollama":
        try:
            with urllib.request.urlopen(cfg["ollama_url"].rstrip("/") + "/api/tags", timeout=3) as r:
                models = [m["name"] for m in json.load(r).get("models", [])]
            ok = any(m.split(":")[0] == cfg["ollama_model"].split(":")[0] for m in models)
            return {"provider": p, "ready": ok, "model": cfg["ollama_model"], "installed": models,
                    "note": "" if ok else f"Run: ollama pull {cfg['ollama_model']}"}
        except Exception:
            return {"provider": p, "ready": False, "model": cfg["ollama_model"], "note": "Ollama is not running."}
    return {"provider": "none", "ready": False, "note": "No LLM configured; using rule-based gaps and retrieval-only answers."}


def chat(prompt, system="", max_tokens=1500):
    cfg = load_config()["llm"]
    p = cfg.get("provider")
    if p == "ollama":
        body = {"model": cfg["ollama_model"], "stream": False, "options": {"temperature": 0.3},
                "messages": ([{"role": "system", "content": system}] if system else []) +
                            [{"role": "user", "content": prompt}]}
        req = urllib.request.Request(cfg["ollama_url"].rstrip("/") + "/api/chat", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=600) as r:
            return json.load(r)["message"]["content"]
    if p == "anthropic":
        body = {"model": cfg["anthropic_model"], "max_tokens": max_tokens, "system": system,
                "messages": [{"role": "user", "content": prompt}]}
        req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", "anthropic-version": "2023-06-01",
                                              "x-api-key": os.environ.get("ANTHROPIC_API_KEY", "")})
        with urllib.request.urlopen(req, timeout=300) as r:
            return "".join(b.get("text", "") for b in json.load(r)["content"])
    raise RuntimeError("No LLM configured")


def _json_block(text):
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except json.JSONDecodeError:
        return None

# ---------------- Gaps & possibilities ----------------

APPROACHES = ["Experimental", "Modelling", "ML", "LCA/TEA"]


def rule_gaps(con, theme):
    papers = con.execute("select year, approach from papers where theme_id=? and status!='queue'", (theme["id"],)).fetchall()
    n = len(papers)
    out = []
    if not n:
        return out
    have = {a: sum(1 for p in papers if a in (p["approach"] or "")) for a in APPROACHES}
    for a in APPROACHES:
        if have[a] == 0:
            out.append(f"No {a} studies among {n} papers in '{theme['name']}'.")
    years = [p["year"] for p in papers if p["year"]]
    if years and max(years) <= datetime.date.today().year - 3:
        out.append(f"No papers since {max(years)}: the theme may be stale, or open for a fresh take.")
    if n < 5:
        out.append(f"Sparse theme: only {n} paper(s).")
    return out


def rule_possibilities(con, theme):
    papers = con.execute("select approach from papers where theme_id=?", (theme["id"],)).fetchall()
    have = {a for p in papers for a in (p["approach"] or "").split(", ") if a}
    ideas = []
    if "Experimental" in have and "ML" not in have:
        ideas.append(("Data-driven model of " + theme["name"],
                      "Compile the experimental results in this theme into a dataset and fit RF/XGBoost with SHAP to rank the controlling factors."))
    if "Experimental" in have and "LCA/TEA" not in have:
        ideas.append(("LCA/TEA of " + theme["name"],
                      "Translate the reported process conditions into inventory data for a life-cycle and techno-economic comparison."))
    if "ML" in have and "Experimental" not in have:
        ideas.append(("Experimental validation for " + theme["name"],
                      "Models here lack wet-lab validation; design a small validation set of experiments."))
    return ideas


def generate(con, theme_id):
    theme = con.execute("select * from themes where id=?", (theme_id,)).fetchone()
    if not theme:
        return {"error": "theme not found"}
    con.execute("delete from gaps where theme_id=? and status='open' and origin in ('rules','llm')", (theme_id,))
    con.execute("delete from possibilities where theme_id=? and starred=0", (theme_id,))
    for g in rule_gaps(con, theme):
        con.execute("insert into gaps(theme_id,text,origin,created) values(?,?,?,?)", (theme_id, g, "rules", now()))
    for t, x in rule_possibilities(con, theme):
        con.execute("insert into possibilities(theme_id,title,text,origin,created) values(?,?,?,?,?)",
                    (theme_id, t, x, "rules", now()))
    llm_used, err = False, None
    if llm_status()["ready"]:
        papers = con.execute("select title, year, approach, abstract from papers where theme_id=? and status!='queue' "
                             "order by coalesce(year,0) desc limit 30", (theme_id,)).fetchall()
        lst = "\n".join(f"- ({p['year']}) [{p['approach'] or '?'}] {p['title']} :: {(p['abstract'] or '')[:350]}"
                        for p in papers)
        cfg = load_config()
        prompt = f"""Researcher's field: {cfg.get('field') or 'not given'}
Researcher's focus: {cfg['research_focus'] or 'not given'}

Theme: {theme['domain']} / {theme['name']}
{theme['description']}

Papers in this theme (newest first):
{lst}

Identify concrete research gaps in this literature (what is missing, under-studied, contradictory or not scaled up),
and concrete project possibilities that fit the researcher's focus. Be specific and refer to the papers' content.
Reply ONLY with JSON: {{"gaps": ["..."], "possibilities": [{{"title": "...", "text": "..."}}]}}
Give 3-5 gaps and 2-4 possibilities."""
        try:
            data = _json_block(chat(prompt, "You are a careful research strategist. Never invent papers.")) or {}
            for g in data.get("gaps", [])[:6]:
                con.execute("insert into gaps(theme_id,text,origin,created) values(?,?,?,?)",
                            (theme_id, str(g), "llm", now()))
            for p in data.get("possibilities", [])[:5]:
                con.execute("insert into possibilities(theme_id,title,text,origin,created) values(?,?,?,?,?)",
                            (theme_id, p.get("title", "Idea"), p.get("text", ""), "llm", now()))
            llm_used = bool(data)
        except Exception as e:
            err = str(e)
    con.commit()
    return {"theme_id": theme_id, "llm": llm_used, "error": err}


def name_themes_with_llm(con):
    out = 0
    for t in con.execute("select * from themes").fetchall():
        titles = [r[0] for r in con.execute("select title from papers where theme_id=? limit 15", (t["id"],))]
        prompt = (f"Key terms: {t['description']}\nPaper titles:\n- " + "\n- ".join(titles) +
                  '\n\nGive a short theme name (max 8 words) and a broader domain name (max 3 words). '
                  'Reply ONLY with JSON: {"name": "...", "domain": "..."}')
        data = _json_block(chat(prompt)) or {}
        if data.get("name"):
            con.execute("update themes set name=?, domain=coalesce(?,domain) where id=?",
                        (data["name"], data.get("domain"), t["id"]))
            out += 1
    con.commit()
    return {"renamed": out}

# ---------------- Assistant (retrieval + LLM) ----------------

_index = {"sig": None}
_lock = threading.Lock()


def _get_index(con):
    sig = (tuple(con.execute("select count(*), max(id) from papers where status!='queue'").fetchone()) +
           tuple(con.execute("select count(*), max(id) from chunks").fetchone()))
    with _lock:
        if _index["sig"] != sig:
            papers = {r["id"]: r for r in con.execute("select id, title, authors, year, journal, doi, abstract, theme_id, "
                                                       "pdf_path from papers where status!='queue'")}
            units = [(pid, None, f"{r['title']}. {r['title']}. {r['abstract'] or ''}") for pid, r in papers.items()]
            units += [(c["paper_id"], c["page"], c["text"]) for c in con.execute("select paper_id, page, text from chunks")
                      if c["paper_id"] in papers]
            vec = TfidfVectorizer(stop_words="english", ngram_range=(1, 2), sublinear_tf=True, min_df=1, max_features=300000)
            X = vec.fit_transform([u[2] for u in units]) if units else None
            _index.update(sig=sig, papers=papers, units=units, vec=vec, X=X)
        return _index


def ask(con, question, theme_id=None, k=8):
    idx = _get_index(con)
    if idx["X"] is None:
        return {"answer": "The library is empty. Import your Zotero export first.", "sources": []}
    sims = (idx["X"] @ idx["vec"].transform([question]).T).toarray().ravel()
    picked, per_paper, order_papers = [], {}, []
    for i in np.argsort(-sims):
        if sims[i] <= 0 or len(picked) >= k:
            break
        pid, page, text = idx["units"][i]
        p = idx["papers"][pid]
        if theme_id and p["theme_id"] != theme_id:
            continue
        if per_paper.get(pid, 0) >= 2:
            continue
        per_paper[pid] = per_paper.get(pid, 0) + 1
        if pid not in order_papers:
            order_papers.append(pid)
        picked.append((order_papers.index(pid) + 1, pid, page, text))
    if not picked:
        return {"answer": "No matching papers found.", "sources": []}
    sources = []
    for pid in order_papers:
        r = idx["papers"][pid]
        pages = sorted({pg for n, p2, pg, _ in picked if p2 == pid and pg})
        sources.append({"n": order_papers.index(pid) + 1, "id": pid, "title": r["title"], "year": r["year"],
                        "authors": r["authors"], "journal": r["journal"], "doi": r["doi"],
                        "has_pdf": bool(r["pdf_path"]), "pages": pages})
    if not llm_status()["ready"]:
        return {"answer": "No LLM is configured, so here are the most relevant papers and passages. Set up Ollama in Settings to get written answers.",
                "sources": sources, "passages": [{"n": n, "page": pg, "text": t[:400]} for n, _, pg, t in picked]}
    ctx = "\n\n".join(f"[{n}] {idx['papers'][pid]['title']} ({idx['papers'][pid]['year']})"
                       f"{f', page {pg}' if pg else ', abstract'}\n{t[:1800]}" for n, pid, pg, t in picked)
    prompt = f"""Answer the question using only the excerpts below (abstracts and full-text passages).
Cite them inline as [1], [2] (the number identifies the paper). If the excerpts do not answer it, say so plainly.

{ctx}

Question: {question}"""
    try:
        ans = chat(prompt, "You are a precise research assistant for a PhD student. Do not invent facts or citations.")
    except Exception as e:
        ans = f"LLM call failed ({e}). Showing retrieved papers only."
    return {"answer": ans, "sources": sources}

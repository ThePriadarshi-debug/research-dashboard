"""Knowledge map: tag every paper with the concepts it studies and pull out its result sentences.

Concepts come from a vocabulary (data/concepts.json, editable; a bioleaching / e-waste pack is built in)
plus automatic key phrases that recur across papers, so the map also works for other fields.
Findings are sentences from the abstract and linked PDF that report a result (numbers, %, units, result verbs).
An optional LLM pass adds cleaner findings when Ollama / Anthropic is configured."""
import os, re, json, threading, collections
from core import DATA, connect, now, set_meta

VOCAB_PATH = os.path.join(DATA, "concepts.json")

DEFAULT_VOCAB = {
    "Organism": {
        "A. ferrooxidans": r"(acidithiobacillus|thiobacillus|\ba\.)\s*ferrooxidans",
        "A. thiooxidans": r"(acidithiobacillus|thiobacillus|\ba\.)\s*thiooxidans",
        "A. caldus": r"(acidithiobacillus|\ba\.)\s*caldus",
        "Leptospirillum": r"leptospirillum",
        "Sulfobacillus": r"sulfobacillus",
        "Ferroplasma": r"ferroplasma",
        "Thermophilic archaea": r"sulfolobus|acidianus|metallosphaera|thermophil",
        "Aspergillus niger": r"aspergillus\s+niger|\ba\.\s*niger",
        "Penicillium": r"penicillium",
        "Chromobacterium violaceum": r"chromobacterium|c\.\s*violaceum",
        "Pseudomonas": r"pseudomonas",
        "Bacillus": r"\bbacillus\b",
        "Mixed consortium": r"consorti|mixed culture|mixed acidophil|enriched culture",
    },
    "Metal": {
        "Copper": r"\bcopper\b|\bcu\b|\bcu\(ii\)|\bcu2\+",
        "Gold": r"\bgold\b|\bau\b",
        "Silver": r"\bsilver\b|\bag\b",
        "Nickel": r"\bnickel\b|\bni\b",
        "Zinc": r"\bzinc\b|\bzn\b",
        "Lead": r"\bpb\b|\blead (recovery|leaching|extraction|ions?|removal)\b",
        "Tin": r"\btin\b|\bsn\b",
        "Cobalt": r"\bcobalt\b|\bco\(ii\)|\bco2\+",
        "Lithium": r"\blithium\b|\bli\b",
        "Manganese": r"\bmanganese\b|\bmn\b",
        "Aluminium": r"\balumin(i)?um\b",
        "Rare earths": r"rare earth|\bree(s)?\b|neodymium|lanthan",
        "PGMs (Pd/Pt)": r"palladium|platinum|\bpgms?\b",
        "Gallium/Indium/Tantalum": r"gallium|indium|tantalum",
    },
    "Feedstock": {
        "Printed circuit boards": r"printed circuit board|\bw?pcbs?\b",
        "E-waste": r"e-waste|electronic waste|\bweee\b|waste electrical",
        "Li-ion batteries": r"lithium[- ]ion batter|spent batter|\blibs?\b|cathode material",
        "Mobile phones": r"mobile phone|smartphone|cell phone",
        "Ores & concentrates": r"chalcopyrite|\bores?\b|concentrate|sulfide mineral|pyrite",
        "Fly ash & slag": r"fly ash|\bslag\b",
        "Spent catalysts": r"spent catalyst",
        "Tailings & sludge": r"tailing|sludge",
    },
    "Variable": {
        "pH": r"\bph\b",
        "Pulp density": r"pulp density|solid loading|solids? concentration|s/l ratio|solid[- ]to[- ]liquid",
        "Temperature": r"temperature|°c|\bthermophil",
        "Ferrous iron (Fe²⁺)": r"ferrous|fe2\+|fe\(ii\)|feso4",
        "Ferric iron (Fe³⁺)": r"ferric|fe3\+|fe\(iii\)",
        "Particle size": r"particle size|mesh|grain size|\bµm\b|\bum\b",
        "Agitation": r"agitation|shaking speed|\brpm\b|stirring",
        "Inoculum": r"inocul",
        "Redox potential": r"redox|\borp\b|oxidation[- ]reduction potential",
        "Aeration / O₂": r"aeration|dissolved oxygen|\bco2\b supply|oxygen supply",
        "Leaching time": r"leaching time|contact time|incubation time|retention time|leaching duration",
        "Pre-treatment": r"pre-?treatment|pre-?leach|pre-?oxid",
        "Adaptation": r"adapted (culture|strain|bacteria)|adaptation|acclimati",
        "Jarosite / passivation": r"jarosite|passivat",
        "Biofilm": r"biofilm|attachment|\beps\b|extracellular polymeric",
        "Organic acids": r"citric|oxalic|gluconic|organic acid",
        "Cyanide / thiosulfate": r"cyanide|thiosulfate|thiosulphate",
        "Catalysts (Ag⁺, carbon)": r"catalys|activated carbon|silver ion",
        "Electric / magnetic field": r"electric (current|field)|magnetic field|electro-?bioleach",
    },
    "Method": {
        "Kinetic modelling": r"kinetic|shrinking core|rate constant|activation energy",
        "Optimisation (RSM/DoE)": r"response surface|\brsm\b|box[- ]behnken|taguchi|central composite|design of experiment",
        "Machine learning": r"machine learning|random forest|xgboost|neural network|deep learning|support vector|\bann\b",
        "Life cycle assessment": r"life[- ]cycle|\blca\b",
        "Techno-economics": r"techno[- ]?economic|\btea\b|cost analysis|economic (assessment|feasibility|evaluation)",
        "Genome / FBA": r"genom|flux balance|transcriptom|proteom|metabolic model",
        "Bioreactor & scale-up": r"bioreactor|stirred tank|column leach|airlift|continuous|scale-?up|pilot",
        "Two-step / spent medium": r"two-step|two-stage|spent medium|indirect leach|one-step",
        "Metal recovery downstream": r"electrowinning|solvent extraction|precipitat|biosorption|cementation|ion exchange",
        "Characterisation (XRD/SEM)": r"\bxrd\b|\bsem\b|\bxps\b|ftir|\bedx\b|\beds\b",
        "Review": r"\breview\b|state[- ]of[- ]the[- ]art|bibliometric",
    },
}

TYPE_COLORS = {"Organism": "#2f9e44", "Metal": "#e8590c", "Feedstock": "#7048e8", "Variable": "#1c7ed6",
               "Method": "#c2255c", "Topic": "#868e96"}

RESULT_RX = re.compile(r"(\d+(\.\d+)?\s*(%|percent|°c|g/l|mg/l|g l|mm|µm|rpm|h\b|hours|days|d\b|ppm|mv|kg|t\b|usd|\$))"
                       r"|(maximum|highest|optimal|optimum|efficien|recover(ed|y)|yield|increase|decrease|improv|enhanc|achiev|reached|"
                       r"inhibit|reduc|significant|outperform|accuracy|r2|r²)", re.I)
NUM_RX = re.compile(r"\d")

STATE = {"running": False, "done": 0, "total": 0, "phase": "", "finished": None, "error": None}
_lock = threading.Lock()


def load_vocab():
    if os.path.exists(VOCAB_PATH):
        try:
            return json.load(open(VOCAB_PATH, encoding="utf-8"))
        except Exception:
            pass
    os.makedirs(DATA, exist_ok=True)
    json.dump(DEFAULT_VOCAB, open(VOCAB_PATH, "w", encoding="utf-8"), indent=2, ensure_ascii=False)
    return DEFAULT_VOCAB


def _compile(vocab):
    out = []
    for typ, items in vocab.items():
        for name, rx in items.items():
            try:
                out.append((name, typ, re.compile(rx, re.I)))
            except re.error:
                pass
    return out


SCHEMA = """
CREATE TABLE IF NOT EXISTS concept_hits(paper_id INTEGER, concept TEXT, type TEXT, n INTEGER, PRIMARY KEY(paper_id, concept));
CREATE INDEX IF NOT EXISTS ix_ch_concept ON concept_hits(concept);
CREATE TABLE IF NOT EXISTS findings(id INTEGER PRIMARY KEY, paper_id INTEGER, text TEXT, concepts TEXT, source TEXT, page INTEGER, score REAL);
CREATE INDEX IF NOT EXISTS ix_f_paper ON findings(paper_id);
"""


def ensure(con):
    con.executescript(SCHEMA)


def _sentences(text):
    text = re.sub(r"\s+", " ", text or "")
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z(])", text)
    return [p.strip() for p in parts if 40 <= len(p.strip()) <= 600]


def _auto_topics(con, rows, existing_names):
    """Recurring key phrases (2–3 words) that the vocabulary doesn't cover: makes the map work for any field."""
    from sklearn.feature_extraction.text import TfidfVectorizer
    from themes import STOP
    docs = [f"{r['title']}. {r['abstract'] or ''}" for r in rows]
    if len(docs) < 10:
        return {}
    vec = TfidfVectorizer(stop_words=STOP, ngram_range=(2, 3), min_df=max(3, len(docs) // 100), max_df=0.3,
                          token_pattern=r"(?u)\b[a-zA-Z][a-zA-Z0-9\-]{2,}\b", sublinear_tf=True, max_features=4000)
    try:
        X = vec.fit_transform(docs)
    except ValueError:
        return {}
    terms = vec.get_feature_names_out()
    df = (X > 0).sum(axis=0).A1
    low = {e.lower() for e in existing_names}
    picks = []
    for i in df.argsort()[::-1]:
        t = terms[i]
        if any(t in e or e in t for e in low) or any(t in p or p in t for p in picks):
            continue
        picks.append(t)
        if len(picks) >= 60:
            break
    hits = {}
    for j, t in enumerate(terms):
        if t in picks:
            col = X[:, j].nonzero()[0]
            for r in col:
                hits.setdefault(rows[r]["id"], []).append(t.title() if len(t) > 3 else t)
    return hits


def build(llm=False, limit_llm=200):
    con = connect()
    try:
        ensure(con)
        STATE.update(running=True, done=0, total=0, phase="Reading papers", finished=None, error=None)
        vocab = _compile(load_vocab())
        rows = con.execute("select id, title, abstract, keywords from papers where status!='queue'").fetchall()
        chunks = collections.defaultdict(list)
        for c in con.execute("select paper_id, page, text from chunks"):
            chunks[c["paper_id"]].append((c["page"], c["text"]))
        STATE["total"] = len(rows)
        con.execute("delete from concept_hits")
        con.execute("delete from findings where source!='llm'")
        auto = _auto_topics(con, rows, [n for n, _, _ in vocab])
        STATE["phase"] = "Tagging concepts and findings"
        for n, r in enumerate(rows, 1):
            STATE["done"] = n
            title_abs = f"{r['title']}. {r['abstract'] or ''} {r['keywords'] or ''}"
            full = " ".join(t for _, t in chunks.get(r["id"], []))
            counts = {}
            for name, typ, rx in vocab:
                k = len(rx.findall(title_abs)) * 3 + len(rx.findall(full))
                if k:
                    counts[(name, typ)] = k
            for t in auto.get(r["id"], []):
                counts.setdefault((t, "Topic"), 2)
            # keep a concept if it is in title/abstract, or mentioned repeatedly in the full text
            keep = {key: k for key, k in counts.items() if k >= 3}
            con.executemany("insert or replace into concept_hits(paper_id, concept, type, n) values(?,?,?,?)",
                            [(r["id"], name, typ, k) for (name, typ), k in keep.items()])
            # findings: result sentences that mention at least one concept
            cands = [(None, s) for s in _sentences(r["abstract"])]
            for page, t in chunks.get(r["id"], []):
                cands += [(page, s) for s in _sentences(t)]
            scored = []
            for page, s in cands:
                if not RESULT_RX.search(s) or not NUM_RX.search(s):
                    continue
                cs = [name for name, typ, rx in vocab if (name, typ) in keep and rx.search(s)]
                if not cs:
                    continue
                score = len(RESULT_RX.findall(s)) + len(cs) + (1.5 if page is None else 0)
                scored.append((score, page, s, cs))
            scored.sort(key=lambda x: -x[0])
            seen = set()
            for score, page, s, cs in scored[:6]:
                key = s[:80]
                if key in seen:
                    continue
                seen.add(key)
                con.execute("insert into findings(paper_id,text,concepts,source,page,score) values(?,?,?,?,?,?)",
                            (r["id"], s, json.dumps(cs), "pdf" if page else "abstract", page, score))
            if n % 50 == 0:
                con.commit()
        con.commit()
        if llm:
            _llm_pass(con, rows, limit_llm)
        set_meta(con, "map_built", now())
        con.commit()
    except Exception as e:
        import traceback; traceback.print_exc()
        STATE["error"] = f"{type(e).__name__}: {e}"
    finally:
        STATE.update(running=False, phase="", finished=now())
        con.close()


def _llm_pass(con, rows, limit):
    from insights import chat, llm_status, _json_block
    if not llm_status()["ready"]:
        return
    done = {r[0] for r in con.execute("select distinct paper_id from findings where source='llm'")}
    todo = [r for r in rows if r["id"] not in done and r["abstract"]][:limit]
    STATE.update(phase="AI: extracting findings", done=0, total=len(todo))
    for n, r in enumerate(todo, 1):
        STATE["done"] = n
        prompt = (f"Title: {r['title']}\nAbstract: {r['abstract'][:2500]}\n\n"
                  "List the paper's concrete findings (numbers, conditions, outcomes). For each, name the key variables/entities. "
                  'Reply ONLY with JSON: {"findings":[{"text":"...","concepts":["..."]}]} with at most 4 findings. Do not invent numbers.')
        try:
            data = _json_block(chat(prompt, "You extract experimental findings precisely.")) or {}
        except Exception:
            continue
        for f in (data.get("findings") or [])[:4]:
            if f.get("text"):
                con.execute("insert into findings(paper_id,text,concepts,source,page,score) values(?,?,?,?,?,?)",
                            (r["id"], f["text"], json.dumps(f.get("concepts") or []), "llm", None, 10))
        con.commit()


def start(llm=False):
    with _lock:
        if STATE["running"]:
            return False
        STATE["running"] = True
    threading.Thread(target=build, kwargs={"llm": llm}, daemon=True).start()
    return True


# ---------------- graph queries ----------------

def graph(con, ymin=None, ymax=None, min_papers=2, max_nodes=120, types=None, theme=None):
    ensure(con)
    where, args = ["p.status!='queue'"], []
    if ymin:
        where.append("p.year>=?"); args.append(int(ymin))
    if ymax:
        where.append("p.year<=?"); args.append(int(ymax))
    if theme:
        where.append("p.theme_id=?"); args.append(int(theme))
    rows = con.execute(f"select h.paper_id, h.concept, h.type, p.year from concept_hits h join papers p on p.id=h.paper_id "
                       f"where {' and '.join(where)}", args).fetchall()
    if types:
        rows = [r for r in rows if r["type"] in types]
    by_c = collections.defaultdict(set)
    ctype, years = {}, collections.defaultdict(list)
    for r in rows:
        by_c[r["concept"]].add(r["paper_id"])
        ctype[r["concept"]] = r["type"]
        if r["year"]:
            years[r["concept"]].append(r["year"])
    nodes = [c for c in by_c if len(by_c[c]) >= min_papers]
    nodes.sort(key=lambda c: -len(by_c[c]))
    nodes = nodes[:max_nodes]
    all_years = [y for ys in years.values() for y in ys]
    latest = max(all_years) if all_years else 2026
    recent_cut = latest - 3
    # momentum: share of this concept's papers in the last ~3 years vs. the library-wide share
    base = sum(1 for y in all_years if y > recent_cut) / max(1, len(all_years))
    out_nodes = []
    for c in nodes:
        ys = years.get(c, [])
        rec = sum(1 for y in ys if y > recent_cut) / max(1, len(ys))
        momentum = (rec - base) / max(base, 0.05)
        out_nodes.append({"id": c, "type": ctype[c], "count": len(by_c[c]),
                          "mean_year": round(sum(ys) / len(ys), 1) if ys else None,
                          "first_year": min(ys) if ys else None, "recent_share": round(rec, 2),
                          "momentum": round(max(-1, min(1.5, momentum)), 2), "color": TYPE_COLORS.get(ctype[c], "#868e96")})
    edges = []
    for i, a in enumerate(nodes):
        for b in nodes[i + 1:]:
            both = len(by_c[a] & by_c[b])
            if both >= max(2, min_papers):
                jac = both / len(by_c[a] | by_c[b])
                edges.append({"source": a, "target": b, "papers": both, "weight": round(jac, 3)})
    # keep the strongest links so the picture stays readable
    edges.sort(key=lambda e: -(e["papers"] * (0.5 + e["weight"])))
    edges = edges[: max(60, len(nodes) * 4)]
    return {"nodes": out_nodes, "edges": edges, "latest_year": latest, "recent_from": recent_cut + 1,
            "built": con.execute("select value from meta where key='map_built'").fetchone()}


def details(con, a, b=None, limit=60):
    ensure(con)
    ids_a = {r[0] for r in con.execute("select paper_id from concept_hits where concept=?", (a,))}
    ids = ids_a
    if b:
        ids = ids_a & {r[0] for r in con.execute("select paper_id from concept_hits where concept=?", (b,))}
    if not ids:
        return {"papers": [], "findings": [], "trend": [], "neighbours": []}
    q = ",".join("?" * len(ids))
    papers = [dict(r) for r in con.execute(
        f"select id,title,authors,year,journal,doi,pdf_path is not null has_pdf from papers where id in ({q}) "
        f"order by coalesce(year,0) desc", list(ids))]
    pmap = {p["id"]: p for p in papers}
    fs = []
    for f in con.execute(f"select * from findings where paper_id in ({q}) order by score desc", list(ids)):
        cs = json.loads(f["concepts"] or "[]")
        if f["source"] != "llm" and a not in cs and (not b or b not in cs):
            continue
        if b and f["source"] != "llm" and not (a in cs and b in cs) and len(fs) > 15:
            continue
        p = pmap[f["paper_id"]]
        fs.append({"text": f["text"], "source": f["source"], "page": f["page"], "paper_id": p["id"],
                   "title": p["title"], "year": p["year"], "authors": p["authors"], "has_pdf": p["has_pdf"]})
    fs.sort(key=lambda f: -(f["year"] or 0))
    trend = collections.Counter(p["year"] for p in papers if p["year"])
    neigh = collections.Counter()
    for r in con.execute(f"select concept from concept_hits where paper_id in ({q})", list(ids)):
        if r[0] not in (a, b):
            neigh[r[0]] += 1
    return {"papers": papers[:limit], "n_papers": len(papers), "findings": fs[:limit],
            "trend": sorted(trend.items()), "neighbours": neigh.most_common(12)}

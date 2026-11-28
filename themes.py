"""Cluster the library into domains -> themes using TF-IDF + SVD + KMeans."""
import json
import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer, ENGLISH_STOP_WORDS
from sklearn.decomposition import TruncatedSVD
from sklearn.cluster import KMeans
from sklearn.preprocessing import normalize
from core import now

EXTRA_STOP = """study studies result results paper using used use based effect effects analysis method methods approach
research also however high higher low lower new present presented show shows showed shown obtained found total different
various respectively compared increase increased decrease significant significantly elsevier rights reserved copyright
published ltd springer author authors article work works proposed provide provides provided including important
potential process processes conditions condition investigated investigate evaluated performance application applications
applied current recent review reviewed data value values rate rates mg ml min wt days day h hr hours term terms
range main key level levels way ways respectively thus finally furthermore moreover addition order use due well good
within found good best studied using investigates investigating examined novel two three one first second large small type types factor factors role effective efficiency""".split()
STOP = list(ENGLISH_STOP_WORDS.union(EXTRA_STOP))


def _rank_terms(X, idx, terms, global_mean, n):
    sub = np.asarray(X[idx].mean(axis=0)).ravel()
    score = sub - 0.6 * global_mean
    chosen = []
    for t in terms[np.argsort(-score)]:
        if any(t in c or c in t or set(t.split()) & set(c.split()) for c in chosen):
            continue
        chosen.append(t)
        if len(chosen) == n:
            break
    return chosen


def _label(words):
    words = [w[0].upper() + w[1:] for w in words]
    if len(words) <= 1:
        return words[0] if words else "Misc"
    return ", ".join(words[:-1]) + " & " + words[-1]


def rebuild(con, n_domains=0):
    rows = con.execute("select id,title,abstract,keywords from papers where status!='queue'").fetchall()
    con.execute("delete from themes")
    con.execute("update papers set theme_id=null")
    # auto-generated gaps/ideas belong to the old themes; keep only your own and starred ones
    con.execute("delete from gaps where origin!='manual'")
    con.execute("update gaps set theme_id=null")
    con.execute("delete from possibilities where starred=0")
    con.execute("update possibilities set theme_id=null")
    n = len(rows)
    if n == 0:
        con.commit()
        return {"domains": 0, "themes": 0}
    if n < 6:
        tid = con.execute("insert into themes(domain,name,description,keywords,created) values(?,?,?,?,?)",
                          ("General", "All papers", "Too few papers to cluster yet.", "[]", now())).lastrowid
        con.execute("update papers set theme_id=? where status!='queue'", (tid,))
        con.commit()
        return {"domains": 1, "themes": 1}

    docs = [f"{r['title']}. {r['title']}. {r['abstract'] or ''} {(r['keywords'] or '').replace(';', ' ')}" for r in rows]
    vec = TfidfVectorizer(stop_words=STOP, max_df=0.5, min_df=2 if n >= 30 else 1, ngram_range=(1, 2),
                          sublinear_tf=True, token_pattern=r"(?u)\b[a-zA-Z][a-zA-Z0-9\-]{2,}\b")
    X = vec.fit_transform(docs)
    terms = np.array(vec.get_feature_names_out())
    gmean = np.asarray(X.mean(axis=0)).ravel()
    dims = min(100, X.shape[1] - 1, n - 1)
    Z = normalize(TruncatedSVD(dims, random_state=0).fit_transform(X)) if dims >= 2 else X.toarray()

    kd = n_domains or int(np.clip(round(np.sqrt(n / 8)), 2, 12))
    kd = min(kd, n // 2)
    dl = KMeans(kd, n_init=10, random_state=0).fit_predict(Z)
    ids = np.array([r["id"] for r in rows])
    used_domains, n_themes = set(), 0
    for d in range(kd):
        idx = np.where(dl == d)[0]
        if not len(idx):
            continue
        dname = _label(_rank_terms(X, idx, terms, gmean, 2))
        base, k = dname, 2
        while dname in used_domains:
            dname, k = f"{base} ({k})", k + 1
        used_domains.add(dname)
        kt = int(np.clip(round(len(idx) / 18), 1, 12))
        tl = KMeans(kt, n_init=10, random_state=0).fit_predict(Z[idx]) if kt > 1 and len(idx) >= 2 * kt \
            else np.zeros(len(idx), dtype=int)
        for t in sorted(set(tl)):
            tidx = idx[tl == t]
            kws = _rank_terms(X, tidx, terms, gmean, 12)
            name = _label(kws[:3]) if kt > 1 else _label(kws[:3])
            tid = con.execute("insert into themes(domain,name,description,keywords,created) values(?,?,?,?,?)",
                              (dname, name, "Key terms: " + ", ".join(kws[:10]), json.dumps(kws), now())).lastrowid
            con.executemany("update papers set theme_id=? where id=?", [(tid, int(i)) for i in ids[tidx]])
            n_themes += 1
    con.commit()
    return {"domains": len(used_domains), "themes": n_themes}

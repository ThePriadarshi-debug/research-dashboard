"""Parse Zotero exports: CSV, RIS and BibTeX (also works for Scopus / WoS / Mendeley exports)."""
import csv, io, re


def parse(filename, text):
    name = filename.lower()
    if name.endswith(".csv"):
        return parse_csv(text)
    if name.endswith(".ris") or name.endswith(".txt") and re.search(r"^TY  - ", text, re.M):
        return parse_ris(text)
    if name.endswith(".bib") or name.endswith(".bibtex") or text.lstrip().startswith("@"):
        return parse_bibtex(text)
    if re.search(r"^TY  - ", text, re.M):
        return parse_ris(text)
    raise ValueError("Unsupported file. Export from Zotero as CSV, RIS or BibTeX.")


def _authors(names):
    names = [n.strip() for n in names if n and n.strip()]
    return "; ".join(names)


# ---------- CSV (Zotero "Export Collection > CSV", also Scopus CSV) ----------
def parse_csv(text):
    text = text.lstrip("\ufeff")
    rows = csv.DictReader(io.StringIO(text))
    out = []
    for r in rows:
        g = lambda *keys: next((r[k] for k in keys if k in r and r[k]), "")
        title = g("Title", "Article Title", "TI")
        if not title:
            continue
        kw = "; ".join(x for x in [g("Manual Tags"), g("Automatic Tags"), g("Author Keywords"), g("Index Keywords")] if x)
        out.append({
            "title": title,
            "authors": g("Author", "Authors"),
            "year": g("Publication Year", "Year", "PY") or (g("Date")[:4] if g("Date") else None),
            "journal": g("Publication Title", "Source title", "Source Title", "Journal"),
            "doi": g("DOI"),
            "url": g("Url", "URL", "Link"),
            "abstract": g("Abstract Note", "Abstract"),
            "keywords": kw,
            "cites": _int(g("Cited by", "Times Cited")),
        })
    return out


def _int(x):
    try:
        return int(str(x).strip())
    except (TypeError, ValueError):
        return None


# ---------- RIS ----------
def parse_ris(text):
    out, cur = [], None
    for line in text.splitlines():
        m = re.match(r"^([A-Z][A-Z0-9])  - ?(.*)$", line)
        if not m:
            if cur is not None and line.strip() and cur.get("_last"):
                cur[cur["_last"]][-1] += " " + line.strip()
            continue
        tag, val = m.group(1), m.group(2).strip()
        if tag == "TY":
            cur = {}
            continue
        if cur is None:
            continue
        if tag == "ER":
            out.append(_ris_to_paper(cur))
            cur = None
            continue
        cur.setdefault(tag, []).append(val)
        cur["_last"] = tag
    return [p for p in out if p["title"]]


def _ris_to_paper(r):
    f = lambda *tags: next((r[t][0] for t in tags if t in r and r[t]), "")
    year = f("PY", "Y1", "DA")
    return {
        "title": f("TI", "T1"),
        "authors": _authors(r.get("AU", []) + r.get("A1", [])),
        "year": year[:4] if year else None,
        "journal": f("T2", "JO", "JF", "JA"),
        "doi": f("DO"),
        "url": f("UR"),
        "abstract": f("AB", "N2"),
        "keywords": "; ".join(r.get("KW", [])),
    }


# ---------- BibTeX ----------
_LATEX = [(r"\\&", "&"), (r"\\%", "%"), (r"\\_", "_"), (r"--", "–"), (r"\\textendash", "–")]


def _clean_tex(s):
    s = re.sub(r"\\[a-zA-Z]+\{([^{}]*)\}", r"\1", s)
    for a, b in _LATEX:
        s = re.sub(a, b, s)
    s = re.sub(r"\\[\"'`^~=.]\{?([a-zA-Z])\}?", r"\1", s)
    s = s.replace("{", "").replace("}", "")
    return re.sub(r"\s+", " ", s).strip()


def _read_value(body, i):
    while i < len(body) and body[i] in " \t\r\n":
        i += 1
    if i >= len(body):
        return "", i
    if body[i] == "{":
        depth, j = 1, i + 1
        while j < len(body) and depth:
            depth += {"{": 1, "}": -1}.get(body[j], 0)
            j += 1
        return body[i + 1:j - 1], j
    if body[i] == '"':
        j = i + 1
        depth = 0
        while j < len(body) and not (body[j] == '"' and depth == 0):
            depth += {"{": 1, "}": -1}.get(body[j], 0)
            j += 1
        return body[i + 1:j], j + 1
    m = re.match(r"[^,]*", body[i:])
    return m.group(0).strip(), i + m.end()


def parse_bibtex(text):
    out, i = [], 0
    head = re.compile(r"@(\w+)\s*\{")
    while True:
        m = head.search(text, i)
        if not m:
            break
        typ = m.group(1).lower()
        depth, k = 1, m.end()
        while k < len(text) and depth:
            depth += {"{": 1, "}": -1}.get(text[k], 0)
            k += 1
        body, i = text[m.end():k - 1], k
        if typ in ("comment", "preamble", "string"):
            continue
        comma = body.find(",")
        rest, fields, j = body[comma + 1:], {}, 0
        while True:
            fm = re.compile(r"\s*([A-Za-z][\w\-]*)\s*=\s*").match(rest, j)
            if not fm:
                break
            val, j = _read_value(rest, fm.end())
            fields[fm.group(1).lower()] = val
            nxt = rest.find(",", j)
            if nxt == -1:
                break
            j = nxt + 1
        authors = [a.strip() for a in re.split(r"\s+and\s+", _clean_tex(fields.get("author", ""))) if a.strip()]
        out.append({
            "title": _clean_tex(fields.get("title", "")),
            "authors": _authors(authors),
            "year": (fields.get("year") or fields.get("date", ""))[:4] or None,
            "journal": _clean_tex(fields.get("journal") or fields.get("journaltitle") or fields.get("booktitle", "")),
            "doi": fields.get("doi", "").strip(),
            "url": fields.get("url", "").strip(),
            "abstract": _clean_tex(fields.get("abstract", "")),
            "keywords": _clean_tex(fields.get("keywords", "")),
        })
    return [p for p in out if p["title"]]

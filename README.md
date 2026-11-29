# Research Dashboard

A private literature dashboard that runs on your own computer. Import your library from Zotero, Mendeley, Scopus or Web of Science, and it:

- **sorts your papers into topics and themes** automatically, with search, filters, reading status, notes and CSV/BibTeX export
- **links your PDFs** from folders on your computer: one click opens a paper, and the full text becomes searchable
- **watches for new papers** on your topics every day (via [OpenAlex](https://openalex.org), free)
- **finds free open-access PDFs** for papers you don't have
- **suggests research gaps and project ideas** for each theme
- **answers questions across your papers**, citing which paper and page each answer comes from (optional local AI via [Ollama](https://ollama.com))

Your data never leaves your computer. Everything is stored in a `data` folder next to the app.

---

## Install

### Option A: download the app (no Python needed)

1. Open the **[Releases](../../releases)** page and download `ResearchDashboard-Windows.exe` or `ResearchDashboard-macOS`.
2. Put it in its own folder, such as `Documents\ResearchDashboard`. Your library is saved in a `data` folder beside it.
3. Double-click it. A small window opens (keep it open while you work) and the dashboard opens in your browser at http://127.0.0.1:8765.
   - **Windows:** if you see "Windows protected your PC", click **More info → Run anyway**. The app isn't code-signed, so Windows shows this warning.
   - **macOS:** right-click the file, choose **Open**, then click **Open** again. The first time, you may also need to run `chmod +x ResearchDashboard-macOS` in Terminal.

### Option B: run from source (Python 3.10+)

1. Install Python from [python.org](https://www.python.org/downloads/). On Windows, tick **Add Python to PATH**.
2. Download this repository (**Code → Download ZIP**) and unzip it.
3. Double-click **`start.bat`** (Windows) or **`start.command`** (Mac). The first run installs what it needs (about a minute).

Or from a terminal:
```bash
python -m venv .venv
.venv/bin/pip install -r requirements.txt        # Windows: .venv\Scripts\pip install -r requirements.txt
.venv/bin/python app.py serve                    # Windows: .venv\Scripts\python app.py serve
```

---

## First run

A short setup asks for your field, a sentence about your research focus, topics to watch, and your PDF folders. Then:

1. **Import your library.** Go to **Settings → Import**.
   - **Zotero:** right-click a collection → **Export Collection…** → **CSV** (best: includes abstracts and tags), RIS or BibTeX
   - **Mendeley:** File → Export → BibTeX or RIS
   - **Scopus / Web of Science:** export as CSV or RIS

   Duplicates are merged by DOI and title. Tick **"These are my own papers"** only when importing papers you wrote.
2. **Link your PDFs.** Go to **Settings → PDF folders** and click **Scan PDFs**. Zotero keeps PDFs in `C:\Users\<you>\Zotero\storage` (see Zotero → Settings → Advanced → Files and Folders).
3. **Optional: turn on the AI.** Install [Ollama](https://ollama.com), then run `ollama pull llama3.2:3b` (laptops) or `ollama pull llama3.1:8b` (16 GB+ RAM), and choose **Ollama** in Settings. Without AI, everything still works: gaps and ideas come from simple rules, and the Assistant shows the most relevant papers and passages instead of writing an answer.

## Tabs

| Tab | What it does |
|---|---|
| Map | Knowledge network of the field: organisms, metals, feedstocks, variables and methods as nodes, linked when studied together; colour shows rising vs established topics; click for findings, zoom to papers, time slider |
| Overview | Papers per year, topics, methods, journals, reading progress |
| Literature | Topic tree, search, filters, bulk edit, saved searches, export. Click a title to open its PDF; ⓘ shows details and notes |
| My papers | Papers you wrote |
| New | New papers from the Radar, waiting for you to accept or reject them |
| Assistant | Ask questions across your library |
| Possibilities / Gaps | Project ideas and research gaps per theme |
| Radar | Your topics to watch; run now; refresh citation counts |
| Settings | Import, re-cluster themes, PDF folders, AI, your research focus |

## Back up / move to another computer

Copy the `data` folder. To start fresh, delete it.

## Command line

```bash
python app.py import library.csv [--mine]   # import a file
python app.py pdfs "C:\path\to\pdfs"         # link PDFs
python app.py rebuild --domains 8            # re-cluster topics
python app.py radar                          # check for new papers
python app.py cites                          # refresh citation counts
```

## For developers

Plain Python standard-library server, SQLite, scikit-learn, pypdf, and a single-page UI in `static/index.html`.
`app.py` API · `core.py` database · `importers.py` · `themes.py` clustering · `radar.py` OpenAlex · `pdfs.py` · `insights.py` gaps, ideas and Assistant · `facts.py` knowledge map (vocabulary in `data/concepts.json`). Network drawing uses Cytoscape.js (MIT), bundled in `static/vendor`.
The Windows and macOS apps are built by `.github/workflows/main.yml`: run it from the **Actions** tab, or push a tag such as `v1.0` to publish a release.

## Author

Built by **Pushpraj Priadarshi**, IIT Kharagpur.

## License

MIT. See [LICENSE](LICENSE).

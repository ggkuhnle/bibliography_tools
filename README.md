# Bibliography Tools

Open bibliometric tools built on [OpenAlex](https://openalex.org). Three things in one repository:

| Tool | What it gives you | Entry point |
|------|-------------------|-------------|
| **Topic dashboards** | Point it at a set of search terms and get a suite of self-contained HTML dashboards: publication trends, countries and institutions, author networks, study types, journals, a world map and a citation-network explorer | `make_dashboard.py` |
| **Influence maps** | Crawl OpenAlex live to map who cites, and is cited by, a **paper**, a **series of papers**, an **author**, a **funder** or a **trial / grant** | `make_influence_report.py` |
| **Author relationships** | How often two authors cite each other, over time: a timeline figure, an interactive page with a table of every citation, and a CSV | `make_author_relationship.py` |
| **Publication figures** | A journal-ready figure (vector PDF/SVG/PNG) plus an interactive HTML twin for the supplement, showing the citation influence of one paper or a series | `make_influence_figure.py` |

Full reference: [DOCS.md](DOCS.md).

---

## Setup

```bash
git clone https://github.com/ggkuhnle/bibliography_tools
cd bibliography_tools
python -m venv venv && source venv/bin/activate
pip install -r requirements.txt
```

Python 3.9 or later.

**OpenAlex API key (required).** OpenAlex now asks for a free key for anything beyond a
single page of results. Create one at <https://openalex.org/settings/api> and put it in a
file called `.env` next to the scripts (it is git-ignored):

```
OPENALEX_API_KEY=your-key-here
```

or export `OPENALEX_API_KEY` in your shell. Free keys have a daily credit allowance; the
scripts cache everything they fetch (see [Caches](DOCS.md#11-caches)), so reruns are cheap.

---

## 1. Topic dashboards

Describe a topic in a config file (see [Configuration](#configuration)), then:

```bash
python make_dashboard.py --fetch                       # download from OpenAlex, then build
python make_dashboard.py                               # rebuild from the downloaded data
python make_dashboard.py --config config/config.json.flav --fetch   # a saved topic, no copying
```

Output lands in `output/{prefix}/`; open `output/{prefix}/index.html` in any browser.

Build and deploy every saved topic in one go:

```bash
./build_all.sh            # build and deploy all topics in config/
./build_all.sh --fetch    # refetch from OpenAlex first
```

`build_all.sh` passes each topic with `--config`, so `config.json` is never touched.

---

## 2. Influence maps

`make_influence_report.py` builds interactive citation-influence maps (HTML, no server needed).

```bash
# One paper
python make_influence_report.py --doi 10.1093/ajcn/nqac055

# A series of papers: one combined map, the papers labelled prominently
python make_influence_report.py \
    --dois 10.1016/j.mam.2010.09.008 10.1016/j.mam.2018.02.001 \
    --name "MAM #1 and #2" --depth 2

# An author, a funder, a clinical trial, a grant
python make_influence_report.py --author "Monteiro" --data-dir data/upf
python make_influence_report.py --funder "Mars" --prefix flavanol
python make_influence_report.py --nct NCT02422745
python make_influence_report.py --award-id 312090 --prefix flavanol
```

The series map has per-paper *Citing* / *Cited by* layer toggles, *Citing all* / *Cited by all*
buttons, node size by citations, colour by paper, labels on the most-cited works and zoom
controls. Outputs go to `reports/series/`, `reports/authors/`, `reports/funders/`,
`reports/projects/` and `reports/{prefix}/papers/`.

Details: [DOCS.md section 4.2](DOCS.md#42-make_influence_reportpy).

---

## 3. Publication figures

`make_influence_figure.py` turns the same crawl into a figure for a paper. One command writes
the print version **and** an interactive version for the supplementary material:

```bash
# A series (180 mm, two-column width) — no "who cited it" key
python make_influence_figure.py \
    --dois 10.1016/j.mam.2010.09.008 10.1016/j.mam.2018.02.001 --label-top 0

# One paper, one-column width, the 8 most-cited neighbours numbered and keyed
python make_influence_figure.py --dois 10.1093/ajcn/nqac055 --width-mm 85 --label-top 8
```

Files are written to `reports/figures/<slug>/`:

| File | Use |
|------|-----|
| `influence_figure.pdf` / `.svg` | Vector figure for the manuscript (fonts embedded; text stays editable in the SVG) |
| `influence_figure.png` | 300 dpi raster |
| `influence_figure.html` | Interactive twin for the SI: hover a dot for the reference, click to open the DOI, search box, legend filters, zoom and pan. Also readable with scripts disabled (plain SVG with links and native tooltips) |

**How to read it.** The x-axis is publication year, so references lie left of your paper(s)
and citing works to the right. Works citing a paper are stacked above the centre line and the
works it cites below. Dot area grows with citations; colour shows which paper(s) a work is
linked to (orange-gold = several). With `--depth 2` / `--depth-cited 2` further steps appear
as squares, triangles (level 3) and diamonds, each lighter than the last.

Useful options (all in [DOCS.md section 4.7](DOCS.md#47-make_influence_figurepy)):
`--depth N`, `--depth-cited N`, `--hide citers|cited`, `--label-top N`, `--label-by links`,
`--min-year`, `--fix-year W123…=1965`, `--edges focal|all|none`, `--stack-cap N`,
`--min-aspect R`, `--labels`, `--title citation` (full citation(s) as the figure title),
`--formats`. The HTML heading is always the full citation(s) of your paper(s). Sparse figures
(few years, e.g. a recent paper) are automatically made taller.

Up to four DOIs can be combined. The figure uses OpenAlex citation counts and dates; see
[Caveats](#data-source-and-caveats) before quoting numbers.

---

## 4. Citations between two authors

`make_author_relationship.py` finds the papers of two authors and every citation from one
author's papers to the other's, in both directions, with a timeline figure and a bar chart of
citations per year:

```bash
python make_author_relationship.py --authors "Gunter Kuhnle" "Hagen Schroeter"
# or by OpenAlex id; join several ids with commas if OpenAlex split a person over profiles
python make_author_relationship.py --authors A5013571278,A5103790302,A5003173564 A5044609735
```

Output goes to `reports/relationships/{slug}/`: `relationship.pdf`/`.svg`/`.png`,
`relationship.html` (hover, click, search, a table of all citations) and
`cross_citations.csv`. Co-authored papers are shown but not counted as citations. See
[DOCS.md section 4.8](DOCS.md#48-make_author_relationshippy), including the caveats.

---

## 5. Print-quality PDF of an influence map (A3)

`make_influence_pdf.py` converts a `*_influence.html` from `make_influence_report.py` into an
A3 landscape PDF (timeline scatter, citation arrows, numbered legend):

```bash
venv/bin/python3 make_influence_pdf.py reports/authors/kuhnle/author_influence.html --dpi 300
```

See [DOCS.md section 4.3](DOCS.md#43-make_influence_pdfpy).

---

## Configuration

A topic is a small JSON file; saved topics live in `config/config.json.*`.

```json
{
  "title":    "Ultra-Processed Food Research",
  "prefix":   "upf",
  "keywords": ["ultra-processed food", "ultra-processed foods", "ultraprocessed food", "NOVA food classification"]
}
```

| Field | Purpose |
|-------|---------|
| `title` | Heading used in dashboards |
| `prefix` | Short id used for folders (`data/upf/`, `output/upf/`) |
| `keywords` | OR-combined search terms sent to OpenAlex |

Choose a topic with `--config PATH` on `make_dashboard.py`, `bibliometrics.py` or
`make_influence_report.py`, or set the `BIB_CONFIG` environment variable. Without either, the
scripts read `config.json`. The influence figure and the series mode work from DOIs alone and
need no topic config.

---

## Directory layout

```
bibliography_tools/
├── make_dashboard.py            # topic dashboards (orchestrator)
├── bibliometrics.py             # download a topic's papers from OpenAlex
├── make_influence_report.py     # influence maps: paper / series / author / funder / project
├── make_influence_figure.py     # publication figure (PDF/SVG/PNG) + interactive HTML
├── make_author_relationship.py  # citations between two authors over time
├── make_influence_pdf.py        # A3 PDF from an influence map
├── openalex_client.py           # shared HTTP: API key, polite pool, retries, --config
├── build_all.sh  deploy.sh      # build and deploy every topic
├── config/                      # config.json.* per topic, aliases.json
├── scripts/                     # sub-scripts called by make_dashboard.py
├── deploy/                      # server landing page
├── cache/                       # local caches (git-ignored)
├── data/  output/  reports/     # downloaded data, dashboards, influence reports/figures
└── .env                         # OPENALEX_API_KEY (git-ignored)
```

See [DOCS.md section 2](DOCS.md#2-directory-structure) for the full tree.

---

## Deployment

```bash
./deploy.sh config/config.json.upf     # rsync one topic's output to the web server
```

`build_all.sh` does this for every topic. See [DOCS.md section 10](DOCS.md#10-deployment).

---

## Data source and caveats

- **Source:** [OpenAlex](https://openalex.org); a free API key is needed (see [Setup](#setup)).
- **Citation counts and dates** are OpenAlex's and differ from Web of Science or Scopus.
  Some works are mis-dated (for example reprints carry the reprint year); the figure tool
  corrects known cases and accepts `--fix-year` for others.
- **Links can be missing:** OpenAlex lists some references it cannot resolve to a record, so
  "references shown" can be a little lower than the reference count. The figure tool prints
  both numbers.
- **Author disambiguation:** as provided by OpenAlex; correct known split profiles with
  `config/aliases.json`.
- **Funding data:** incomplete.
- **Study-type classification:** automated heuristics; edge cases will be mis-classified.

More in [DOCS.md section 13](DOCS.md#13-data-source-and-caveats) and
[Troubleshooting](DOCS.md#17-troubleshooting).

---

## Requirements

`requests`, `pandas`, `numpy`, `networkx`, `plotly`, `kaleido`, `python-louvain`,
`matplotlib`, `scipy` (see `requirements.txt`). Python 3.9+.

---

## Licence

GPL-3.0 — see [LICENSE](LICENSE).

*Analysis by G. Kuhnle · Data: [OpenAlex](https://openalex.org)*

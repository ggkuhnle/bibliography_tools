#!/usr/bin/env python3
"""
make_author_relationship.py
How often do two authors cite each other, and when?

Finds every paper of author X and of author Y in OpenAlex and lists each
citation from one author's papers to the other's: X's paper cites Y's paper
(X -> Y) and the other way round (Y -> X). Output is a timeline figure
(vector PDF/SVG/PNG plus an interactive HTML) and a CSV of every citation.

Layout: x = publication year. X's papers stack above the axis, Y's below,
papers written by both sit on the axis (they are listed but not counted as a
citation). An arrow runs from the cited to the citing paper (the direction of
influence). A bar panel under the timeline counts the citations per year of the
citing paper.

Usage:
  python make_author_relationship.py --authors "Gunter Kuhnle" "Hagen Schroeter"
  python make_author_relationship.py --authors A5012345678 A5087654321 --width-mm 85
  python make_author_relationship.py --authors 0000-0002-1825-0097 "Some Name" --formats html csv
Authors can be an OpenAlex id (A123..., or its URL), an ORCID, or a name. A name is
matched to the best OpenAlex result and the candidates are printed; if that is the
wrong person, rerun with the id.
"""

import argparse
import csv
import datetime
import math
import os
import re
import sys
from collections import Counter, defaultdict
from html import escape

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.ticker import FuncFormatter, MaxNLocator

import make_influence_figure as mif
import make_influence_report as mir

COLORS = {"X": "#0072B2", "Y": "#D55E00", "S": "#E69F00"}   # Okabe-Ito
INK = mif.INK
NOT_INVOLVED = 0.45                                          # tint of papers with no cross-citation


# ── Author resolution ─────────────────────────────────────────────────────────

def resolve_author(arg):
    """Return {id, ids, name, works_count, cited_by_count, inst} for an id, ORCID or name.
    Several ids joined with commas (A1,A2,A3) are merged into one person, for authors
    whom OpenAlex has split over more than one profile."""
    if re.search(r"[,+]", arg):
        parts = [resolve_author(a) for a in re.split(r"\s*[,+]\s*", arg.strip()) if a]
        first = dict(parts[0])
        first["ids"] = [i for p_ in parts for i in p_["ids"]]
        first["works_count"] = sum(p_["works_count"] for p_ in parts)
        first["cited_by_count"] = sum(p_["cited_by_count"] for p_ in parts)
        return first
    sel = "id,display_name,works_count,cited_by_count,last_known_institutions"
    a = arg.strip()
    m = re.search(r"(A\d{5,})", a)
    try:
        if m:
            r = mir._get(f"{mir.BASE_URL.rsplit('/', 1)[0]}/authors/{m.group(1)}", {"select": sel})
        elif re.fullmatch(r"(https?://orcid.org/)?\d{4}-\d{4}-\d{4}-\d{3}[\dX]", a):
            orcid = a.split("/")[-1]
            r = mir._get(f"{mir.BASE_URL.rsplit('/', 1)[0]}/authors/orcid:{orcid}", {"select": sel})
        else:
            data = mir._get(f"{mir.BASE_URL.rsplit('/', 1)[0]}/authors",
                            {"search": a, "per-page": 5, "select": sel})
            cands = data.get("results") or []
            if not cands:
                sys.exit(f"No OpenAlex author found for {arg!r}")
            print(f"  Candidates for {a!r} (using the first; rerun with an id to choose another):")
            for c in cands:
                inst = ((c.get("last_known_institutions") or [{}])[0] or {}).get("display_name", "")
                print(f"    {c['id'].split('/')[-1]}  {c['display_name']}  "
                      f"{c.get('works_count', 0)} works, {c.get('cited_by_count', 0):,} citations  {inst}")
            r = cands[0]
    except Exception as exc:                                  # network, 404 ...
        sys.exit(f"Could not look up author {arg!r}: {exc}")
    inst = ((r.get("last_known_institutions") or [{}])[0] or {}).get("display_name", "")
    return {"id": r["id"], "ids": [r["id"]], "name": r.get("display_name", arg), "works_count": r.get("works_count", 0),
            "cited_by_count": r.get("cited_by_count", 0), "inst": inst}


def sname(display):
    """'Gunter G. C. Kuhnle' -> 'Kuhnle'."""
    return mif.short_name(display)


# ── Analysis ──────────────────────────────────────────────────────────────────

def cross_citations(citing_works, cited_ids, works_by_id):
    """[(citing id, cited id)] where a paper in citing_works lists one of cited_ids in its
    references, skipping links that are impossible by date (OpenAlex dating/linking errors)."""
    out = []
    for w in citing_works:
        wy = int(w.get("year") or 0)
        for r in set(w.get("ref_ids") or []):
            if r in cited_ids and r != w["id"]:
                ry = int((works_by_id[r].get("year") or 0))
                if wy and ry and wy < ry - 1:
                    continue
                out.append((w["id"], r))
    return out


def main():
    ap = argparse.ArgumentParser(description="Citations between two authors over time")
    ap.add_argument("--authors", nargs=2, required=True, metavar="AUTHOR",
                    help="Two authors: OpenAlex id (A123...), ORCID or name. Join several ids with "
                         "commas (A1,A2,A3) for an author OpenAlex has split over several profiles")
    ap.add_argument("--max-works", type=int, default=500, dest="max_works",
                    help="Most-cited papers fetched per author (default 500)")
    ap.add_argument("--title", default=None, help="Title above the plot (default: none; HTML has a heading)")
    ap.add_argument("--label-top", type=int, default=8, dest="label_top",
                    help="Number the N most-cited papers involved in a citation, with a key (0 = none)")
    ap.add_argument("--width-mm", type=float, default=180, dest="width_mm")
    ap.add_argument("--formats", nargs="+", default=["pdf", "svg", "png", "html", "csv"],
                    help="pdf svg png html csv")
    ap.add_argument("--dpi", type=int, default=300)
    ap.add_argument("--stack-cap", type=int, default=25, dest="stack_cap",
                    help="Years with more papers than this for one author get proportionally wider "
                         "columns so stacks stay short (default 25; 0 = uniform)")
    ap.add_argument("--min-lane", type=float, default=0.12, dest="min_lane",
                    help="Minimum height of each author's lane as a fraction of the plot width (default 0.12); "
                         "sparse timelines are opened up vertically to reach it")
    ap.add_argument("--out-dir", default=None, dest="out_dir")
    ap.add_argument("--cache", default=mir.CACHE_FILE)
    ap.add_argument("--config", default=None, help="(accepted for consistency; not used)")
    args = ap.parse_args()

    con = mir._open_cache(args.cache)
    people = [resolve_author(a) for a in args.authors]
    X, Y = people
    sx, sy = sname(X["name"]), sname(Y["name"])
    if sx == sy:
        sx, sy = X["name"], Y["name"]
    print(f"  X = {X['name']} ({', '.join(i.split('/')[-1] for i in X['ids'])}), "
          f"Y = {Y['name']} ({', '.join(i.split('/')[-1] for i in Y['ids'])})")
    if set(X["ids"]) & set(Y["ids"]):
        sys.exit("Both authors resolve to the same OpenAlex author.")

    # ── Papers of each author ────────────────────────────────────────────────
    def author_works(P):
        out = {}
        for aid in P["ids"]:
            for w in mir._fetch_author_works_openalex(aid, con, args.max_works):
                if w.get("year"):
                    out[w["id"]] = w
        return out
    wx, wy = author_works(X), author_works(Y)
    for P, W in ((X, wx), (Y, wy)):
        note = ""
        if P["works_count"] > args.max_works:
            note = f"  (profile lists {P['works_count']}; raise --max-works for more)"
        print(f"  {P['name']}: {len(W)} papers with a year{note}")
    allw = {**wx, **wy}
    shared = set(wx) & set(wy)
    x_only = {i: w for i, w in wx.items() if i not in shared}
    y_only = {i: w for i, w in wy.items() if i not in shared}

    xy = cross_citations(x_only.values(), set(y_only), allw)    # X's paper cites Y's paper
    yx = cross_citations(y_only.values(), set(x_only), allw)    # Y's paper cites X's paper
    print(f"  co-authored: {len(shared)} papers (not counted as citations)")
    print(f"  {sx} cites {sy}: {len(xy)} links from {len({c for c, _ in xy})} papers to {len({d for _, d in xy})} papers")
    print(f"  {sy} cites {sx}: {len(yx)} links from {len({c for c, _ in yx})} papers to {len({d for _, d in yx})} papers")

    involved = {i for e in xy + yx for i in e}
    xy_year = Counter(int(allw[c]["year"]) for c, _ in xy)
    yx_year = Counter(int(allw[c]["year"]) for c, _ in yx)

    # ── Output paths + CSV ────────────────────────────────────────────────────
    slug = re.sub(r"[^a-z0-9]+", "_", f"{sx}_{sy}".lower()).strip("_")[:50]
    out_dir = args.out_dir or os.path.join("reports", "relationships", slug)
    os.makedirs(out_dir, exist_ok=True)
    if "csv" in args.formats:
        path = os.path.join(out_dir, "cross_citations.csv")
        with open(path, "w", newline="", encoding="utf-8") as fh:
            wr = csv.writer(fh)
            wr.writerow(["direction", "citing_year", "citing_title", "citing_doi",
                         "cited_year", "cited_title", "cited_doi", "cited_citations"])
            for direction, links in ((f"{sx} cites {sy}", xy), (f"{sy} cites {sx}", yx)):
                for c, d in sorted(links, key=lambda e: (int(allw[e[0]]["year"]), allw[e[1]]["title"])):
                    wc, wd = allw[c], allw[d]
                    wr.writerow([direction, wc["year"], wc["title"], wc.get("doi", ""),
                                 wd["year"], wd["title"], wd.get("doi", ""), wd.get("cit", 0)])
        print(f"  Written: {path}")
    if not set(args.formats) & {"pdf", "svg", "png", "html"}:
        return

    # ── Layout (points; x = year) ────────────────────────────────────────────
    years = [int(w["year"]) for w in allw.values()]
    y0, y1 = min(years), max(years)
    n_slots = y1 - y0 + 1
    W = args.width_mm / 25.4 * 72
    left, right = 0.055, 0.945
    plot_w = W * (right - left)
    cnt = Counter()
    for i in x_only:
        cnt[(int(allw[i]["year"]), "u")] += 1
    for i in y_only:
        cnt[(int(allw[i]["year"]), "l")] += 1
    slot_w = {yr: (1 if not args.stack_cap else
                   min(10, max(1, math.ceil(max(cnt[(yr, "u")], cnt[(yr, "l")]) / args.stack_cap))))
              for yr in range(y0, y1 + 1)}
    slot_left, acc = {}, 0
    for yr in range(y0, y1 + 1):
        slot_left[yr] = acc
        acc += slot_w[yr]
    unit = plot_w / acc
    total_w = acc * unit
    slot_units = lambda yr: slot_w[yr]
    x_slot = lambda yr: (slot_left[yr] + slot_w[yr] / 2.0) * unit
    r_of = lambda w: mif.node_radius(w.get("cit"))
    mif.node_radius.scale = 1.0
    shared_w = sorted((allw[i] for i in shared), key=lambda w: -r_of(w))
    mid_gap = (max([r_of(w) for w in shared_w]) + 3) if shared_w else 3.0
    gap = max(8.0, mid_gap)

    def items(ids):
        return sorted(((i, int(allw[i]["year"]), r_of(allw[i])) for i in ids), key=lambda t: -t[2])

    def layout(pad):
        up, lo = [], []
        pos_ = {}
        pos_.update(mif.place_nodes(items(x_only), unit, x_slot, +1, up, gap, slot_units, None, pad))
        pos_.update(mif.place_nodes(items(y_only), unit, x_slot, -1, lo, gap, slot_units, None, pad))
        # co-authored papers sit on the axis, spread sideways within their year
        by_year = defaultdict(list)
        for w in shared_w:
            by_year[int(w["year"])].append(w)
        for yr, ws in by_year.items():
            k = len(ws)
            span = unit * slot_w[yr] * 0.9
            for j, w in enumerate(ws):
                pos_[w["id"]] = (x_slot(yr) + (j - (k - 1) / 2) * min(span / max(k, 1), 2 * r_of(w) + 1), 0.0)
        top_ = max([p[1] + r_of(allw[i]) for i, p in pos_.items() if p[1] > 0] + [gap])
        bot_ = max([-p[1] + r_of(allw[i]) for i, p in pos_.items() if p[1] < 0] + [gap])
        return pos_, top_, bot_

    pos, top, bot = layout(None)
    lane_min = args.min_lane * plot_w
    if (top < lane_min and x_only) or (bot < lane_min and y_only):
        for pad in (1.6, 2.4, 3.4, 4.6, 6, 8, 10, 13, 16, 20, 25, 32):
            pos, top, bot = layout(pad)
            if (top >= lane_min or not x_only) and (bot >= lane_min or not y_only):
                break
    pad_top = pad_bot = 12
    ax_h = top + bot + pad_top + pad_bot

    def colour(i):
        g = "S" if i in shared else ("X" if i in x_only else "Y")
        return mif.tint(COLORS[g], 1.0 if (i in involved or g == "S") else NOT_INVOLVED), g

    # key: the most-cited papers that take part in a citation
    ranked = sorted((i for i in involved), key=lambda i: -(allw[i].get("cit") or 0))[:args.label_top]
    numbers = {i: n for n, i in enumerate(ranked, 1)}
    fullinfo = mif.fetch_authors(list(allw), os.path.join(os.path.dirname(args.cache) or ".", "figure_authors.json"))

    def short_label(i):
        names, n = fullinfo.get(i, ([], 0))
        lab = mif.author_label(names, n, allw[i].get("year") or "") if names else ""
        if not lab:
            t = (allw[i].get("title") or "")[:34]
            lab = f"{t} {allw[i].get('year') or ''}"
        return lab

    # ── Static figure ─────────────────────────────────────────────────────────
    out_static = set(args.formats) & {"pdf", "svg", "png"}
    if out_static:
        plt.rcParams.update({"font.family": ["Arial", "Helvetica", "DejaVu Sans"], "font.size": 7,
                             "pdf.fonttype": 42, "ps.fonttype": 42, "svg.fonttype": "none",
                             "axes.linewidth": 0.6})
        handles = [
            Line2D([], [], marker="o", ls="", markersize=6, mfc=COLORS["X"], mec="white",
                   label=f"{sx}: {len(x_only)} papers"),
            Line2D([], [], marker="o", ls="", markersize=6, mfc=COLORS["Y"], mec="white",
                   label=f"{sy}: {len(y_only)} papers"),
            Line2D([], [], marker="o", ls="", markersize=6, mfc=COLORS["S"], mec="white",
                   label=f"co-authored ({len(shared)})"),
            Line2D([0], [0], color=COLORS["X"], lw=1.2, label=f"{sx} cites {sy}: {len(xy)}"),
            Line2D([0], [0], color=COLORS["Y"], lw=1.2, label=f"{sy} cites {sx}: {len(yx)}"),
        ]
        leg_cols = 3
        leg_h = 12 + 10 * math.ceil(len(handles) / leg_cols)
        key_rows = [f"{n}  {short_label(i)}  ({(allw[i].get('cit') or 0):,})" for i, n in numbers.items()]
        key_h = (14 + 8.5 * math.ceil(len(key_rows) / 2)) if key_rows else 0
        tick_h, bar_h, gap_h = 16, 54, 12
        title_lines = [args.title] if args.title else []
        top_pt = 12 + 12 * len(title_lines) if title_lines else 10
        b0 = 6
        H = b0 + leg_h + key_h + tick_h + bar_h + gap_h + ax_h + top_pt
        fig = plt.figure(figsize=(W / 72, H / 72))
        y_bar = b0 + leg_h + key_h + tick_h
        y_main = y_bar + bar_h + gap_h
        ax = fig.add_axes([left, y_main / H, right - left, ax_h / H])
        axb = fig.add_axes([left, y_bar / H, right - left, bar_h / H], sharex=ax)
        ax.set_xlim(0, total_w)
        ax.set_ylim(-(bot + pad_bot), top + pad_top)

        step = 1 if n_slots <= 14 else (2 if n_slots <= 28 else (5 if n_slots <= 70 else 10))
        ticks = [yr for yr in range(y0, y1 + 1) if (yr - y0) % step == 0 or slot_w[yr] > 1]
        for yr in range(y0, y1 + 1):
            ax.axvline(slot_left[yr] * unit, color="#EEEEEE", lw=0.4, zorder=0)
            axb.axvline(slot_left[yr] * unit, color="#EEEEEE", lw=0.4, zorder=0)
        for a_ in (ax, axb):
            a_.set_xticks([x_slot(t) for t in ticks])
            for side in ("top", "right"):
                a_.spines[side].set_visible(False)
        axb.set_xticklabels([str(t) for t in ticks])
        ax.tick_params(axis="x", length=0, labelbottom=False)
        axb.tick_params(axis="x", length=2.5, width=0.5, labelsize=6.5, pad=2, labelbottom=True)
        ax.set_yticks([])
        ax.spines["left"].set_visible(False)
        ax.axhline(0, color="#CCCCCC", lw=0.5, zorder=0)

        # arrows: cited -> citing (direction of influence)
        for links, g in ((xy, "X"), (yx, "Y")):
            for c, d in links:
                ax.annotate("", xy=pos[c], xytext=pos[d], zorder=2,
                            arrowprops=dict(arrowstyle="-|>,head_length=0.35,head_width=0.16", lw=0.5,
                                            color=COLORS[g], alpha=0.65, shrinkA=r_of(allw[d]) + 0.5,
                                            shrinkB=r_of(allw[c]) + 0.8))
        for ids in (list(x_only), list(shared), list(y_only)):
            if not ids:
                continue
            ax.scatter([pos[i][0] for i in ids], [pos[i][1] for i in ids],
                       s=[(2 * r_of(allw[i])) ** 2 for i in ids], c=[colour(i)[0] for i in ids],
                       edgecolors=[INK if i in involved else "white" for i in ids],
                       linewidths=[0.5 if i in involved else 0.35 for i in ids], zorder=3)
        for i, n in numbers.items():
            r = r_of(allw[i])
            ax.text(pos[i][0], pos[i][1], str(n), ha="center", va="center", zorder=6,
                    fontsize=max(4.5, min(7.5, 0.95 * r)), fontweight="bold",
                    color="white" if i not in shared else INK)
        ax.text(0.004, 0.985, sx, transform=ax.transAxes, fontsize=7.5, fontweight="bold",
                color=COLORS["X"], ha="left", va="top")
        ax.text(0.004, 0.015, sy, transform=ax.transAxes, fontsize=7.5, fontweight="bold",
                color=COLORS["Y"], ha="left", va="bottom")

        # citations per year of the citing paper
        yrs = list(range(y0, y1 + 1))
        axb.bar([x_slot(y) for y in yrs], [xy_year.get(y, 0) for y in yrs],
                width=[unit * slot_w[y] * 0.7 for y in yrs], color=COLORS["X"], zorder=2)
        axb.bar([x_slot(y) for y in yrs], [-yx_year.get(y, 0) for y in yrs],
                width=[unit * slot_w[y] * 0.7 for y in yrs], color=COLORS["Y"], zorder=2)
        lim = max(list(xy_year.values()) + list(yx_year.values()) + [1])
        axb.set_ylim(-lim * 1.25, lim * 1.25)
        axb.yaxis.set_major_locator(MaxNLocator(integer=True, nbins=3, symmetric=True))
        axb.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{abs(int(v))}"))
        axb.tick_params(axis="y", length=2, width=0.5, labelsize=6, pad=1)
        axb.axhline(0, color="#999999", lw=0.5, zorder=1)
        axb.spines["left"].set_linewidth(0.5)
        axb.text(0.004, 0.97, f"{sx} cites {sy}", transform=axb.transAxes, fontsize=6.3,
                 color=COLORS["X"], ha="left", va="top")
        axb.text(0.004, 0.03, f"{sy} cites {sx}", transform=axb.transAxes, fontsize=6.3,
                 color=COLORS["Y"], ha="left", va="bottom")
        axb.text(0.996, 0.97, "citations per year of the citing paper", transform=axb.transAxes,
                 fontsize=6.3, color="#777777", ha="right", va="top", style="italic")

        if key_rows:
            half = math.ceil(len(key_rows) / 2)
            base = b0 + leg_h
            for col_i, rows in enumerate((key_rows[:half], key_rows[half:])):
                for k, line in enumerate(rows):
                    fig.text(left + col_i * 0.47, (base + 8.5 * (half - 1 - k)) / H, line, fontsize=6.3,
                             color="#333333", ha="left", va="bottom")
            fig.text(left, (base + 8.5 * half + 1) / H,
                     "Most-cited papers taking part in a citation (total citations in brackets)",
                     fontsize=6.3, color="#777777", style="italic", ha="left", va="bottom")
        if args.title:
            fig.text(left, 1 - 6 / H, args.title, fontsize=9.5, fontweight="bold", color=INK, ha="left", va="top")
        fig.legend(handles=handles, loc="lower left", bbox_to_anchor=(left - 0.005, b0 / H), frameon=False,
                   fontsize=6.5, ncol=leg_cols, handletextpad=0.3, columnspacing=1.4, borderaxespad=0.1)
        for ext in sorted(out_static):
            path = os.path.join(out_dir, f"relationship.{ext}")
            fig.savefig(path, dpi=args.dpi, facecolor="white")
            print(f"  Written: {path}")

    # ── Interactive HTML ──────────────────────────────────────────────────────
    if "html" in args.formats:
        ax_x0, top_margin = left * W, 14.0
        mid = top_margin + top + pad_top
        axis_y = top_margin + ax_h
        nodes = []
        out_n, in_n = Counter(c for c, _ in xy + yx), Counter(d for _, d in xy + yx)
        for i, (x, y) in pos.items():
            w = allw[i]
            col, g = colour(i)
            names, n_auth = fullinfo.get(i, ([], 0))
            other = sy if g == "X" else sx
            bits = []
            if out_n[i]:
                bits.append(f"cites {out_n[i]} of {other}'s papers")
            if in_n[i]:
                bits.append(f"cited by {in_n[i]} of {other}'s papers" if g != "S" else f"cited {in_n[i]} times")
            doi = (w.get("doi") or "").strip()
            nodes.append({
                "id": i, "x": round(ax_x0 + x, 2), "y": round(top_margin + top + pad_top - y, 2),
                "r": round(r_of(w), 2), "c": col, "g": g, "focal": False, "shape": "circle", "level": 1,
                "title": w.get("title") or "", "authors": mif.tip_authors(names, n_auth),
                "authorsAll": "; ".join(names), "year": w.get("year") or "", "yearNote": "",
                "journal": w.get("journal") or "", "cit": w.get("cit") or 0,
                "url": f"https://doi.org/{doi}" if doi else i, "links": "; ".join(bits),
                "label": "", "side": "right", "num": numbers.get(i, ""),
            })
        edges = [[d, c, COLORS["X"], 0.6] for c, d in xy] + [[d, c, COLORS["Y"], 0.6] for c, d in yx]
        data = {
            "W": round(W, 2), "H": round(ax_h + 14 + 26, 2), "x0": round(ax_x0, 2), "top": top_margin,
            "mid": round(mid, 2), "axis": round(axis_y, 2),
            "ticks": [{"x": round(ax_x0 + x_slot(t), 2), "label": str(t)}
                      for t in range(y0, y1 + 1)
                      if (t - y0) % (1 if n_slots <= 14 else (2 if n_slots <= 28 else 5)) == 0 or slot_w[t] > 1],
            "note": "Dot area grows with citations; dark, outlined dots take part in a citation between the two authors.",
            "nodes": nodes, "edges": edges, "drawEdges": "all", "bothColor": COLORS["S"],
            "arrowColors": [COLORS["X"], COLORS["Y"]],
            "groups": [
                {"key": "X", "color": COLORS["X"], "label": f"{sx}: {len(x_only)} papers"},
                {"key": "Y", "color": COLORS["Y"], "label": f"{sy}: {len(y_only)} papers"},
                {"key": "S", "color": COLORS["S"], "label": f"co-authored ({len(shared)})"},
            ],
            "capUp": sx, "capLo": sy, "focalWord": "", "showUp": True, "showLo": True,
            "sizes": [],
        }

        def link(w):
            doi = (w.get("doi") or "").strip()
            t = escape(w.get("title") or "(untitled)")
            return f'<a href="https://doi.org/{escape(doi)}" target="_blank">{t}</a>' if doi else t

        rows = []
        for direction, links in ((f"{sx} cites {sy}", xy), (f"{sy} cites {sx}", yx)):
            for c, d in sorted(links, key=lambda e: (int(allw[e[0]]["year"]), allw[e[1]]["title"])):
                rows.append(f"<tr><td>{escape(direction)}</td><td>{allw[c]['year']}</td><td>{link(allw[c])}</td>"
                            f"<td>{allw[d]['year']}</td><td>{link(allw[d])}</td></tr>")
        bw, bh = round(W, 2), 90
        bars = [f'<svg viewBox="0 0 {bw} {bh}" xmlns="http://www.w3.org/2000/svg" style="width:100%;height:auto">'
                f'<line x1="0" x2="{bw}" y1="{bh / 2}" y2="{bh / 2}" stroke="#999" stroke-width="0.5"/>']
        scale = (bh / 2 - 12) / lim if (xy or yx) else 1
        for yr in range(y0, y1 + 1):
            cx = ax_x0 + x_slot(yr)
            a_, b_ = xy_year.get(yr, 0), yx_year.get(yr, 0)
            if a_:
                bars.append(f'<rect x="{cx - unit * slot_w[yr] * 0.35:.2f}" y="{bh / 2 - a_ * scale:.2f}" width="{unit * slot_w[yr] * 0.7:.2f}" '
                            f'height="{a_ * scale:.2f}" fill="{COLORS["X"]}"><title>{yr}: {sx} cites {sy} {a_}x</title></rect>')
            if b_:
                bars.append(f'<rect x="{cx - unit * slot_w[yr] * 0.35:.2f}" y="{bh / 2:.2f}" width="{unit * slot_w[yr] * 0.7:.2f}" '
                            f'height="{b_ * scale:.2f}" fill="{COLORS["Y"]}"><title>{yr}: {sy} cites {sx} {b_}x</title></rect>')
            if (yr - y0) % (1 if n_slots <= 14 else (2 if n_slots <= 28 else 5)) == 0 or slot_w[yr] > 1:
                bars.append(f'<text x="{cx:.2f}" y="{bh - 2}" text-anchor="middle" font-size="6.5" fill="#555">{yr}</text>')
        bars.append(f'<text x="{ax_x0 + 2}" y="9" font-size="7" fill="{COLORS["X"]}">{escape(sx)} cites {escape(sy)}</text>')
        bars.append(f'<text x="{ax_x0 + 2}" y="{bh - 12}" font-size="7" fill="{COLORS["Y"]}">{escape(sy)} cites {escape(sx)}</text>')
        bars.append("</svg>")
        summary = (f"<p><b>{escape(sx)}</b> ({escape(X['name'])}): {len(x_only)} papers &middot; "
                   f"<b>{escape(sy)}</b> ({escape(Y['name'])}): {len(y_only)} papers &middot; "
                   f"co-authored: {len(shared)}. "
                   f"{escape(sx)} cites {escape(sy)}: <b>{len(xy)}</b> citations from {len({c for c, _ in xy})} papers "
                   f"({'first ' + str(min(xy_year)) if xy_year else 'none'}). "
                   f"{escape(sy)} cites {escape(sx)}: <b>{len(yx)}</b> citations from {len({c for c, _ in yx})} papers "
                   f"({'first ' + str(min(yx_year)) if yx_year else 'none'}).</p>")
        table = ('<details open><summary>All citations between the two authors</summary>'
                 '<table style="border-collapse:collapse;font-size:12.5px;margin-top:6px">'
                 '<tr style="text-align:left"><th>Direction</th><th>Year</th><th>Citing paper</th><th>Year</th><th>Cited paper</th></tr>'
                 + "".join(rows) + "</table></details>") if rows else "<p>No citations found between the two authors' papers.</p>"
        extra = (summary + "<h2 style='font-size:14px;margin:14px 0 4px'>Citations per year of the citing paper</h2>"
                 + "".join(bars) + table)
        head = f"{X['name']} and {Y['name']}: citations between their papers"
        mif.write_html(os.path.join(out_dir, "relationship.html"), title=head, heading=None,
                       sub="Papers by each author by year of publication; an arrow runs from the cited to the citing paper "
                           "(co-authored papers sit on the line and are not counted).",
                       foot=f"Source: OpenAlex, retrieved {datetime.date.today():%d %B %Y}. Reference lists in OpenAlex can be "
                            "incomplete, so these counts are lower bounds; author profiles can mix or split people.",
                       data=data, extra_html=extra)
        print(f"  Written: {os.path.join(out_dir, 'relationship.html')}")
    con.close()


if __name__ == "__main__":
    main()

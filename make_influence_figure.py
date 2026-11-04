#!/usr/bin/env python3
"""
make_influence_figure.py
Publication-ready static figure of the citation influence of one paper or a
small series of papers (vector PDF/SVG + PNG), built from the same live
OpenAlex crawl and cache as make_influence_report.py.

Layout: x = publication year (so references lie left of the focal papers and
citers to the right; no arrows needed), y = stacked above the centre strip for
works citing a series paper and below it for works cited by one. Node area
grows with citations; colour shows which series paper(s) a work is linked to.

Outputs: vector PDF + SVG + PNG for print, and a self-contained interactive
HTML (same layout; hover a dot for the reference, click to open it, search box,
legend filters, zoom/pan) for supplementary material.

Usage:
  python make_influence_figure.py --dois 10.1016/j.mam.2010.09.008 10.1016/j.mam.2018.02.001
  python make_influence_figure.py --dois 10.1016/j.mam.2010.09.008            # single paper
  python make_influence_figure.py --dois A B --depth 2 --width-mm 85 --label-top 5
"""

import argparse
import datetime
import json
import math
import os
import re
import sys

import matplotlib
import matplotlib.text
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.collections import LineCollection
from matplotlib.lines import Line2D

import make_influence_report as mir

# Okabe-Ito colour-blind-safe palette
SERIES_COLORS = ["#0072B2", "#D55E00", "#009E73", "#CC79A7"]
BOTH_COLOR    = "#E69F00"
SECOND_COLOR  = "#BDBDBD"
INK           = "#222222"
PAD           = 0.8        # minimum gap between nodes, points

# Level encoding: level 1 = direct citers/references (circles in full colour);
# level 2, 3, ... = citers of citers / references of references (square, triangle,
# diamond, progressively lighter), so levels read without colour too.
LEVEL_MARKER = {1: "o", 2: "s", 3: "^"}
LEVEL_SHAPE  = {"o": "circle", "s": "square", "^": "triangle", "D": "diamond"}
LEVEL_TINT   = {1: 1.0, 2: 0.62, 3: 0.42}
LEVEL_AREA   = {"o": 2.0, "s": 1.77, "^": 2.2, "D": 1.7}     # marker size / radius, ~equal areas


def level_marker(lvl):
    return LEVEL_MARKER.get(lvl, "D")


def level_tint(lvl):
    return LEVEL_TINT.get(lvl, 0.28)


def tint(hexcol, f):
    """Mix a #rrggbb colour with white (f = 1 keeps it, 0 is white)."""
    c = [int(hexcol[i:i + 2], 16) for i in (1, 3, 5)]
    return "#%02x%02x%02x" % tuple(round(v * f + 255 * (1 - f)) for v in c)


# OpenAlex dates some works by their reprint rather than first publication.
# {work id: true year}; extend with --fix-year.
KNOWN_YEAR_FIXES = {
    "W1568390176": 1965,   # Hill, "The environment and disease" (JRSM 2015 reprint of Proc R Soc Med 1965)
}


def node_radius(cit):
    """Radius in points; area ~ log of citations, times node_radius.scale (set per figure
    so that figures with only lowly cited works do not come out as tiny dots)."""
    return (1.2 + 0.8 * math.log1p(cit or 0)) * node_radius.scale


node_radius.scale = 1.0


def place_nodes(items, unit, x_slot, side_sign, placed, y_start, slot_units=lambda yr: 1,
                max_half=None, pad=None):
    """Greedy packing: each item (id, year, radius) goes in its year slot, at the
    smallest |y| that avoids every circle already placed. Returns {id: (x, y)}."""
    out = {}
    for wid, year, r in items:
        centre = x_slot(year)
        half = max(0.0, unit * slot_units(year) * 0.46 - r)
        if max_half is not None:
            half = min(half, max(0.0, max_half - r))
        step = max(0.6, r * 0.7)
        offsets = [0.0]
        k = 1
        while k * step <= half:
            offsets += [k * step, -k * step]
            k += 1
        best = None
        for off in offsets:
            x = centre + off
            y = y_start + r
            for (px, py, pr) in placed:
                dx = abs(x - px)
                need = r + pr + (PAD if pad is None else pad)
                if dx < need:
                    y = max(y, py + math.sqrt(need * need - dx * dx))
            key = (y, abs(off))
            if best is None or key < best[0]:
                best = (key, x, y)
        _, x, y = best
        placed.append((x, y, r))
        out[wid] = (x, side_sign * y)
    return out


ORG_WORDS = re.compile(r"\b(group|collaborat\w*|investigators?|consortium|committee|study|trial|network|"
                       r"task force|working|association|society|organi[sz]ation|council|team|initiative|"
                       r"panel|authors?|writing|centre|center|institute)\b", re.I)
PARTICLES = {"van", "von", "de", "der", "den", "del", "della", "da", "di", "du", "le", "la", "dos",
             "das", "bin", "ibn", "al", "el", "ter", "ten"}
SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "phd", "md"}
HONORIFICS = {"sir", "dr", "prof", "professor", "mr", "mrs", "ms", "dame", "lord"}


def is_org(name):
    """Group/consortium authors ('The Cochrane Collaboration', 'ESC Working Group')."""
    return bool(ORG_WORDS.search(name or ""))


def split_name(name):
    """'Given van der Surname Jr' -> (['Given'], 'van der Surname')."""
    parts = [p for p in (name or "").replace(",", " ").split()
             if p.rstrip(".").lower() not in SUFFIXES | HONORIFICS]
    if len(parts) <= 1:
        return [], (parts[0] if parts else (name or ""))
    for i, p in enumerate(parts[1:], 1):
        if p.lower() in PARTICLES:
            return parts[:i], " ".join(parts[i:])
    return parts[:-1], parts[-1]


def short_name(name):
    """Surname for a person, a trimmed full name for an organisation."""
    if is_org(name):
        n = re.sub(r"^the\s+", "", name.strip(), flags=re.I)
        return n if len(n) <= 30 else n[:29].rstrip() + "\u2026"
    return split_name(name)[1]


def fmt_authors(names, n_total, limit=3):
    """['Given Surname', ...] -> 'Surname G, Surname H, et al.' (first `limit` names);
    organisations are shown by name. 'et al.' is added if n_total exceeds the names shown."""
    out = []
    for a in names[:limit]:
        if is_org(a):
            out.append(a.strip())
            continue
        given, sur = split_name(a)
        out.append(f"{sur} {''.join(g[0] for g in given if g[:1].isalpha())}".strip())
    return ", ".join(out) + (", et al." if n_total > min(limit, len(names)) else "")


def fetch_full_authors(ids, cache_path):
    """{work id: [every author's display name, up to OpenAlex's 100]} for the given works
    (used for full citations), cached in the same JSON file as fetch_authors."""
    try:
        with open(cache_path) as fh:
            cache = json.load(fh)
    except (OSError, ValueError):
        cache = {}
    need = [i for i in ids if "all:" + i not in cache]
    for k in range(0, len(need), 25):
        batch = need[k:k + 25]
        try:
            data = mir._get(mir.BASE_URL, {
                "filter": "openalex_id:" + "|".join(i.split("/")[-1] for i in batch),
                "select": "id,authorships", "per-page": 25})
        except Exception as exc:
            print(f"  (full author lookup failed: {exc})")
            break
        for r in data.get("results", []):
            cache["all:" + r["id"]] = [(a.get("author") or {}).get("display_name", "")
                                       for a in (r.get("authorships") or [])]
    try:
        with open(cache_path, "w") as fh:
            json.dump(cache, fh)
    except OSError:
        pass
    return {i: cache["all:" + i] for i in ids if "all:" + i in cache}


def full_citation(w, names, with_doi=True, max_authors=6):
    """'Surname G, Surname H, ... (Year) Title. Journal. https://doi.org/...'"""
    au = fmt_authors(names, len(names), limit=max_authors)
    head = f"{au} ({w.get('year')})" if au else f"({w.get('year')})"
    out = f"{head} {(w.get('title') or '').strip().rstrip('.')}."
    if w.get("journal"):
        out += f" {w['journal']}."
    if with_doi and w.get("doi"):
        out += f" https://doi.org/{w['doi']}"
    return out


def tip_authors(names, n_total):
    """Authors for a tooltip: all if six or fewer, otherwise the first three, an ellipsis
    and the last (senior) author: 'Ottaviani JI, Schroeter H, Bier DM, ..., Kuhnle G'."""
    if not names:
        return ""
    if n_total > len(names):                      # list truncated upstream: last author unknown
        return fmt_authors(names, n_total, limit=3)
    if len(names) <= 6:
        return fmt_authors(names, len(names), limit=6)
    return (f"{fmt_authors(names[:3], 3, limit=3)}, \u2026, "
            f"{fmt_authors(names[-1:], 1, limit=1)}")


def author_label(names, n_total, year):
    """Citation-style label: 'Cox 1972', 'Mantel & Haenszel 1959', 'Higgins et al. 2008'."""
    if not names:
        return ""
    first = short_name(names[0])
    if is_org(names[0]) or n_total <= 1:
        who = first
    elif n_total == 2 and len(names) > 1:
        who = f"{first} & {short_name(names[1])}"
    else:
        who = f"{first} et al."
    return f"{who} {year}".strip()


def fetch_authors(ids, cache_path):
    """{work id: (first author names, author count)} via batched OpenAlex calls,
    cached in a small JSON file so reruns cost nothing."""
    try:
        with open(cache_path) as fh:
            cache = json.load(fh)
    except (OSError, ValueError):
        cache = {}
    # refetch entries from older versions that kept only the first three names
    need = [i for i in ids if i not in cache or len(cache[i][0]) < cache[i][1]]
    for k in range(0, len(need), 50):
        batch = need[k:k + 50]
        try:
            data = mir._get(mir.BASE_URL, {
                "filter": "openalex_id:" + "|".join(i.split("/")[-1] for i in batch),
                "select": "id,authorships", "per-page": 50})
        except Exception as exc:                      # offline / rate-limited: tooltips just lack authors
            print(f"  (author lookup failed: {exc})")
            break
        for r in data.get("results", []):
            auth = r.get("authorships") or []
            cache[r["id"]] = [[(a.get("author") or {}).get("display_name", "") for a in auth], len(auth)]
    try:
        with open(cache_path, "w") as fh:
            json.dump(cache, fh)
    except OSError:
        pass
    return {i: (cache[i][0], cache[i][1]) for i in ids if i in cache}


HTML_TEMPLATE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>__TITLE__</title>
<style>
:root{--ink:#222;--mute:#777;--bg:#fff}
body{margin:0;font:14px/1.4 system-ui,-apple-system,"Segoe UI",Arial,sans-serif;color:var(--ink);background:var(--bg)}
main{max-width:1280px;margin:0 auto;padding:16px}
h1{font-size:16px;font-weight:600;line-height:1.4;margin:0 0 6px}
.cit{display:block;margin-bottom:3px}
h1 a{font-weight:400;color:#0072B2;word-break:break-all}
.sub{color:var(--mute);margin:0 0 10px;font-size:13px}
.bar{display:flex;flex-wrap:wrap;gap:6px 18px;align-items:center;margin:8px 0}
.chip{display:inline-flex;align-items:center;gap:6px;cursor:pointer;user-select:none;font-size:13px}
.chip i{width:12px;height:12px;border-radius:50%;display:inline-block}
.chip.off{opacity:.35}
.chip i.square{border-radius:2px}
.chip i.diamond{transform:rotate(45deg) scale(.78);border-radius:1px}
.chip i.triangle{clip-path:polygon(50% 0,100% 100%,0 100%);border-radius:0}
input[type=search]{padding:4px 8px;border:1px solid #ccc;border-radius:4px;font:inherit;min-width:220px}
button{font:inherit;padding:3px 10px;border:1px solid #ccc;background:#f7f7f7;border-radius:4px;cursor:pointer}
#wrap{border:1px solid #eee}
svg{display:block;width:100%;height:auto;touch-action:none;cursor:grab}
svg text{font-family:inherit}
#tip{position:fixed;pointer-events:none;background:#fff;border:1px solid #bbb;border-radius:4px;padding:6px 9px;max-width:400px;font-size:12.5px;box-shadow:0 2px 8px rgba(0,0,0,.15);display:none;z-index:5}
#tip b{display:block;margin-bottom:2px}
.m{color:var(--mute)}
.foot{color:var(--mute);font-size:12px;margin-top:8px}
</style></head><body><main>
<h1>__HEADING__</h1>
<p class="sub">__SUB__</p>
<div class="bar" id="legend"></div>
<div class="bar"><input type="search" id="q" placeholder="Find author, title, journal, year&hellip;">
<button id="reset">Reset zoom</button><span class="m">Hover a dot for the reference &middot; click to open it &middot; scroll to zoom, drag to pan</span></div>
<div id="wrap"><svg id="svg" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 __W__ __H__"><g id="static">__STATIC__</g></svg></div>
__EXTRA__
<div class="foot">__FOOT__</div>
<div id="tip"></div>
</main>
<script>
const D = __DATA__;
const NS = "http://www.w3.org/2000/svg", INK = "#222";
const svg = document.getElementById("svg"), tip = document.getElementById("tip");
const esc = s => String(s == null ? "" : s).replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
function el(name, attrs, parent) {
  const e = document.createElementNS(NS, name);
  for (const k in attrs) e.setAttribute(k, attrs[k]);
  (parent || svg).appendChild(e); return e;
}
let vb = {x: 0, y: 0, w: D.W, h: D.H};
const setVB = () => svg.setAttribute("viewBox", `${vb.x} ${vb.y} ${vb.w} ${vb.h}`);
setVB();

const gGrid = el("g", {}), gBase = el("g", {}), gHl = el("g", {}), gNodes = el("g", {}), gLab = el("g", {});
D.ticks.forEach(t => {
  el("line", {x1: t.x, x2: t.x, y1: D.top, y2: D.axis, stroke: "#eee", "stroke-width": 0.4}, gGrid);
  el("line", {x1: t.x, x2: t.x, y1: D.axis, y2: D.axis + 2.5, stroke: "#999", "stroke-width": 0.5}, gGrid);
  const tx = el("text", {x: t.x, y: D.axis + 11, "text-anchor": "middle", "font-size": 6.5, fill: "#555"}, gGrid);
  tx.textContent = t.label;
});
el("line", {x1: 0, x2: D.W, y1: D.mid, y2: D.mid, stroke: "#ccc", "stroke-width": 0.5}, gGrid);
[[D.capUp || ("cites " + D.focalWord), D.top + 8, D.showUp], [D.capLo || ("cited by " + D.focalWord), D.axis - 3, D.showLo]].filter(a => a[2]).forEach(([s, y]) => {
  const t = el("text", {x: D.x0 + 2, y: y, "font-size": 6.5, "font-style": "italic", fill: "#777"}, gGrid);
  t.textContent = s;
});

const byId = {}, adj = {};
D.nodes.forEach(n => { byId[n.id] = n; adj[n.id] = []; });
const edgeEls = [];
const defs = el("defs", {});
(D.arrowColors || []).forEach(c => {            // arrowheads, one marker per edge colour
  const m = el("marker", {id: "arr_" + c.slice(1), viewBox: "0 0 5 5", refX: 5, refY: 2.5,
                          markerWidth: 5, markerHeight: 5, markerUnits: "userSpaceOnUse", orient: "auto"}, defs);
  el("polygon", {points: "0,0 5,2.5 0,5", fill: c}, m);
});
D.edges.forEach(([a, b, col, wd]) => {          // a = cited, b = citing (arrow points to the citing work)
  if (!byId[a] || !byId[b]) return;
  adj[a].push(b); adj[b].push(a);
  if (D.drawEdges === "none") return;
  const focal = byId[a].focal || byId[b].focal;
  if (D.drawEdges === "focal" && !focal) return;
  let x1 = byId[a].x, y1 = byId[a].y, x2 = byId[b].x, y2 = byId[b].y;
  const at = {stroke: col || "#9E9E9E", "stroke-width": wd || 0.3, opacity: col ? 0.6 : 0.3};
  if (col && D.arrowColors) {
    const dx = x2 - x1, dy = y2 - y1, d = Math.hypot(dx, dy) || 1;
    x1 += dx / d * byId[a].r; y1 += dy / d * byId[a].r;
    x2 -= dx / d * (byId[b].r + 0.6); y2 -= dy / d * (byId[b].r + 0.6);
    at["marker-end"] = "url(#arr_" + col.slice(1) + ")";
  }
  const l = el("line", Object.assign({x1: x1, y1: y1, x2: x2, y2: y2}, at), gBase);
  edgeEls.push([a, b, l]);
});

function shapeEl(n, a, parent) {
  const x = n.x, y = n.y, r = n.r;
  if (n.shape === "square") { const s = r * 0.886; return el("rect", Object.assign({x: x - s, y: y - s, width: 2 * s, height: 2 * s}, a), parent); }
  if (n.shape === "triangle") { const k = r * 1.25; return el("polygon", Object.assign({points: `${x},${y - k} ${x + k * 0.866},${y + k * 0.5} ${x - k * 0.866},${y + k * 0.5}`}, a), parent); }
  if (n.shape === "diamond") { const k = r * 1.15; return el("polygon", Object.assign({points: `${x},${y - k} ${x + k},${y} ${x},${y + k} ${x - k},${y}`}, a), parent); }
  return el("circle", Object.assign({cx: x, cy: y, r: r}, a), parent);
}
const hidden = new Set();
let moved = false;
D.nodes.forEach(n => {
  n.el = shapeEl(n, {fill: n.c, stroke: n.focal ? INK : "#fff",
                     "stroke-width": n.focal ? 1.2 : 0.35, style: "cursor:pointer"}, gNodes);
  n.el.addEventListener("mouseenter", e => over(n, e));
  n.el.addEventListener("mousemove", e => place(e));
  n.el.addEventListener("mouseleave", out);
  n.el.addEventListener("click", () => { if (!moved && n.url) window.open(n.url, "_blank", "noopener"); });
  n.hay = [n.title, n.authors, n.authorsAll, n.journal, n.year, n.label].join(" ").toLowerCase();
  if (n.num) {
    const t = el("text", {x: n.x, y: n.y, "text-anchor": "middle", "dominant-baseline": "central",
      "font-size": Math.max(4.5, Math.min(7.5, 0.95 * n.r)), "font-weight": "bold",
      fill: n.c === D.bothColor ? INK : "#fff", "pointer-events": "none"}, gLab);
    t.textContent = n.num;
  }
  if (n.label) {
    const right = n.side !== "left";
    const t = el("text", {x: n.x + (right ? n.r + 3 : -n.r - 3), y: n.y, "text-anchor": right ? "start" : "end",
      "dominant-baseline": "central", "font-size": 8.5, "font-weight": "bold", fill: INK,
      stroke: "#fff", "stroke-width": 2.5, "paint-order": "stroke", "pointer-events": "none"}, gLab);
    t.textContent = n.label;
  }
});

function place(e) {
  const pad = 14, w = tip.offsetWidth, h = tip.offsetHeight;
  let x = e.clientX + pad, y = e.clientY + pad;
  if (x + w > innerWidth - 4) x = e.clientX - w - pad;
  if (y + h > innerHeight - 4) y = e.clientY - h - pad;
  tip.style.left = Math.max(4, x) + "px"; tip.style.top = Math.max(4, y) + "px";
}
function over(n, e) {
  const parts = ["<b>" + esc(n.title || "(untitled)") + "</b>"];
  parts.push(esc(n.authors || "") + (n.authors ? " " : "") + "(" + esc(n.year) + ")" + (n.yearNote ? " <span class='m'>&ndash; " + esc(n.yearNote) + "</span>" : ""));
  parts.push("<span class='m'>" + esc(n.journal || "") + (n.journal ? " &middot; " : "") + esc(n.cit.toLocaleString()) + " citations</span>");
  if (n.links) parts.push(esc(n.links));
  parts.push("<span class='m'>" + (n.url ? "click to open" : "") + "</span>");
  tip.innerHTML = parts.join("<br>"); tip.style.display = "block"; place(e);
  gHl.replaceChildren();
  const near = new Set([n.id, ...adj[n.id]]);
  adj[n.id].forEach(o => {
    const [a, b] = D.edges.find(([x, y]) => (x === n.id && y === o) || (y === n.id && x === o));
    el("line", {x1: byId[a].x, y1: byId[a].y, x2: byId[b].x, y2: byId[b].y, stroke: INK, "stroke-width": 0.8, opacity: 0.7}, gHl);
  });
  D.nodes.forEach(m => { if (!hidden.has(m.g)) m.el.style.opacity = near.has(m.id) ? 1 : 0.2; });
  edgeEls.forEach(([, , l]) => l.style.opacity = 0.08);
}
function out() {
  tip.style.display = "none"; gHl.replaceChildren();
  edgeEls.forEach(([, , l]) => l.style.opacity = "");
  refresh();
}

function refresh() {
  const q = document.getElementById("q").value.trim().toLowerCase();
  D.nodes.forEach(n => {
    const off = !n.focal && hidden.has(n.g);
    n.el.style.display = off ? "none" : "";
    const hit = q && n.hay.includes(q);
    n.el.style.opacity = q ? (hit ? 1 : 0.15) : 1;
    n.el.setAttribute("stroke", hit ? INK : (n.focal ? INK : "#fff"));
    n.el.setAttribute("stroke-width", hit ? 1.4 : (n.focal ? 1.2 : 0.35));
  });
  edgeEls.forEach(([a, b, l]) => {
    const off = (!byId[a].focal && hidden.has(byId[a].g)) || (!byId[b].focal && hidden.has(byId[b].g));
    l.style.display = off ? "none" : "";
  });
}
document.getElementById("q").addEventListener("input", refresh);

const leg = document.getElementById("legend");
D.groups.forEach(g => {
  const c = document.createElement("span"); c.className = "chip";
  c.innerHTML = `<i class="${g.shape || ""}" style="background:${g.color}"></i>${esc(g.label)}`;
  c.title = "click to show/hide";
  c.onclick = () => { hidden.has(g.key) ? hidden.delete(g.key) : hidden.add(g.key); c.classList.toggle("off"); refresh(); };
  leg.appendChild(c);
});
const sz = document.createElement("span"); sz.className = "m";
sz.textContent = D.note || "Dot area grows with citations. Circles = level 1 (direct); squares, triangles, diamonds = further steps, lighter each time.";
leg.appendChild(sz);

// zoom (wheel) and pan (drag)
function toSvg(e) {
  const p = svg.createSVGPoint(); p.x = e.clientX; p.y = e.clientY;
  return p.matrixTransform(svg.getScreenCTM().inverse());
}
svg.addEventListener("wheel", e => {
  e.preventDefault();
  const f = e.deltaY < 0 ? 0.85 : 1 / 0.85, p = toSvg(e);
  const w = Math.min(D.W, Math.max(D.W / 12, vb.w * f)), k = w / vb.w;
  vb = {x: p.x - (p.x - vb.x) * k, y: p.y - (p.y - vb.y) * k, w: w, h: vb.h * k};
  clamp(); setVB();
}, {passive: false});
function clamp() {
  vb.x = Math.min(Math.max(vb.x, -10), D.W - vb.w + 10);
  vb.y = Math.min(Math.max(vb.y, -10), D.H - vb.h + 10);
}
let drag = null;
svg.addEventListener("pointerdown", e => { drag = {x: e.clientX, y: e.clientY, vx: vb.x, vy: vb.y}; moved = false; });
addEventListener("pointermove", e => {
  if (!drag) return;
  const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
  if (Math.abs(dx) + Math.abs(dy) > 4) moved = true;
  if (!moved) return;
  const k = vb.w / svg.clientWidth;
  vb.x = drag.vx - dx * k; vb.y = drag.vy - dy * k; clamp(); setVB();
});
addEventListener("pointerup", () => { drag = null; setTimeout(() => moved = false, 0); });
document.getElementById("reset").onclick = () => { vb = {x: 0, y: 0, w: D.W, h: D.H}; setVB(); };
document.getElementById("static").remove();   // the scripted version replaces the pre-rendered one
</script></body></html>
"""


def shape_svg(n, extra=""):
    """SVG markup for one node (mirror of the page's shapeEl)."""
    x, y, r = n["x"], n["y"], n["r"]
    st = (f'fill="{n["c"]}" stroke="{"#222" if n["focal"] else "#fff"}" '
          f'stroke-width="{1.2 if n["focal"] else 0.35}" {extra}')
    if n["shape"] == "square":
        s = r * 0.886
        return f'<rect x="{x - s:.2f}" y="{y - s:.2f}" width="{2 * s:.2f}" height="{2 * s:.2f}" {st}/>'
    if n["shape"] == "triangle":
        k = r * 1.25
        return (f'<polygon points="{x:.2f},{y - k:.2f} {x + k * 0.866:.2f},{y + k * 0.5:.2f} '
                f'{x - k * 0.866:.2f},{y + k * 0.5:.2f}" {st}/>')
    if n["shape"] == "diamond":
        k = r * 1.15
        return f'<polygon points="{x:.2f},{y - k:.2f} {x + k:.2f},{y:.2f} {x:.2f},{y + k:.2f} {x - k:.2f},{y:.2f}" {st}/>'
    return f'<circle cx="{x}" cy="{y}" r="{r}" {st}/>'


def static_markup(d):
    """Pre-rendered figure as plain SVG (links + native tooltips), shown until the
    page script takes over, and kept if scripts are blocked or fail."""
    from html import escape
    out = []
    for t in d["ticks"]:
        out.append(f'<line x1="{t["x"]}" x2="{t["x"]}" y1="{d["top"]}" y2="{d["axis"]}" stroke="#eee" stroke-width="0.4"/>')
        out.append(f'<text x="{t["x"]}" y="{d["axis"] + 11}" text-anchor="middle" font-size="6.5" fill="#555">{escape(t["label"])}</text>')
    out.append(f'<line x1="0" x2="{d["W"]}" y1="{d["mid"]}" y2="{d["mid"]}" stroke="#ccc" stroke-width="0.5"/>')
    for n in d["nodes"]:
        tip = " | ".join(x for x in (n["title"], f'{n["authors"]} ({n["year"]})'.strip(), n["journal"],
                                     f'{n["cit"]:,} citations', n["links"]) if x)
        out.append(f'<a href="{escape(n["url"])}" target="_blank"><title>{escape(tip)}</title>{shape_svg(n)}</a>')
        if n["label"]:
            right = n["side"] != "left"
            tx = n["x"] + (n["r"] + 3 if right else -n["r"] - 3)
            out.append(f'<text x="{tx:.2f}" y="{n["y"]}" text-anchor="{"start" if right else "end"}" '
                       f'dominant-baseline="central" font-size="8.5" font-weight="bold" fill="#222" '
                       f'stroke="#fff" stroke-width="2.5" paint-order="stroke">{escape(n["label"])}</text>')
    return "".join(out)


def write_html(path, *, title, sub, foot, data, heading=None, extra_html=""):
    """Self-contained interactive version of the figure (no external requests).
    heading: list of full citations shown as the page heading (default: the title)."""
    from html import escape
    if heading:
        parts = []
        for c in heading:
            m = re.search(r"\s*(https://doi\.org/\S+)$", c)
            body = escape(c[:m.start()] if m else c)
            link = f' <a href="{escape(m.group(1))}" target="_blank">{escape(m.group(1))}</a>' if m else ""
            parts.append(f'<span class="cit">{body}{link}</span>')
        head_html = "".join(parts)
    else:
        head_html = escape(title)
    title, sub, foot = escape(title), escape(sub), escape(foot)
    blob = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    html = (HTML_TEMPLATE.replace("__HEADING__", head_html).replace("__TITLE__", title).replace("__SUB__", sub)
            .replace("__FOOT__", foot).replace("__W__", str(data["W"])).replace("__H__", str(data["H"]))
            .replace("__STATIC__", static_markup(data)).replace("__EXTRA__", extra_html)
            .replace("__DATA__", blob))
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(html)


def main():
    ap = argparse.ArgumentParser(description="Static influence figure for one paper or a series")
    ap.add_argument("--dois", nargs="+", required=True, metavar="DOI",
                    help="One DOI (single paper) or up to four (series)")
    ap.add_argument("--labels", nargs="+", default=None,
                    help="Short label per DOI (default: 'Surname Year')")
    ap.add_argument("--title", default=None,
                    help="Title above the plot: any text, or 'citation' for the full citation(s) of the "
                         "focal paper(s). Default: none in the print figure (use the caption); the "
                         "interactive HTML always shows the full citation(s) unless --title is text")
    ap.add_argument("--depth", type=int, default=1,
                    help="1 = direct citers (default); 2 adds second-step citers (citers of citers) in grey")
    ap.add_argument("--depth-cited", type=int, default=1, dest="depth_cited",
                    help="1 = direct references (default); 2 adds second-step references "
                         "(references of references, 'cited cited') in grey below the line")
    ap.add_argument("--max-cites", type=int, default=500, dest="max_cites",
                    help="Most-cited citers fetched per series paper (default 500)")
    ap.add_argument("--max-refs", type=int, default=200, dest="max_refs",
                    help="References fetched per series paper (default 200)")
    ap.add_argument("--d2-seeds", type=int, default=15, dest="d2_seeds")
    ap.add_argument("--label-top", type=int, default=8, dest="label_top",
                    help="Label the N most-cited non-series works (default 8)")
    ap.add_argument("--label-by", choices=["citations", "links"], default="citations", dest="label_by",
                    help="Which works to number: most cited overall (default), or those linked to the "
                         "most series papers (ties by citations)")
    ap.add_argument("--min-year", type=int, default=None, dest="min_year",
                    help="Earlier works are collapsed into one '<=year' slot "
                         "(default: 15 years before the earliest series paper; 0 = no limit)")
    ap.add_argument("--edges", choices=["focal", "all", "none"], default="focal",
                    help="Edges to draw: those touching a series paper (default), all, or none")
    ap.add_argument("--width-mm", type=float, default=180, dest="width_mm",
                    help="Figure width: 85 = one column, 180 = two columns (default)")
    ap.add_argument("--height-mm", type=float, default=None, dest="height_mm")
    ap.add_argument("--hide", nargs="+", choices=["citers", "cited"], default=[],
                    help="Leave out the works citing the paper(s) ('citers', above the line) and/or "
                         "the works they cite ('cited', below it); also drops second-step citers "
                         "when 'citers' is hidden")
    ap.add_argument("--stack-cap", type=int, default=25, dest="stack_cap",
                    help="Years with more works than this on one side get proportionally wider columns "
                         "so stacks stay short (default 25; 0 = uniform year widths)")
    ap.add_argument("--min-aspect", type=float, default=0.6, dest="min_aspect",
                    help="Minimum height/width of the plot area (default 0.6), and a quarter of it "
                         "for each populated band. A flat figure (few years, short stacks) is "
                         "made taller by spacing the dots further apart vertically; 0 turns this off")
    ap.add_argument("--node-scale", type=float, default=None, dest="node_scale",
                    help="Multiply all dot sizes (default: automatic, up to 3x, so that the largest "
                         "non-focal dot is at least ~7 pt in radius; 1 = never enlarge)")
    ap.add_argument("--fix-year", nargs="+", default=[], dest="fix_year", metavar="KEY=YEAR",
                    help="Correct a mis-dated work: KEY is an OpenAlex id (W123...) or a title "
                         "fragment, e.g. --fix-year W1568390176=1965")
    ap.add_argument("--formats", nargs="+", default=["pdf", "svg", "png", "html"],
                    help="pdf svg png (print) and html (interactive, for SI)")
    ap.add_argument("--dpi", type=int, default=300)
    ap.add_argument("--out-dir", default=None, dest="out_dir")
    ap.add_argument("--cache", default=mir.CACHE_FILE)
    args = ap.parse_args()

    if len(args.dois) > len(SERIES_COLORS):
        ap.error(f"at most {len(SERIES_COLORS)} DOIs")
    if args.labels and len(args.labels) != len(args.dois):
        ap.error("--labels needs one label per DOI")

    # ── Data: same crawl and cache as the interactive report ──────────────────
    con = mir._open_cache(args.cache)
    focal_works = []
    for doi in args.dois:
        w = mir._fetch_by_doi(doi, con)
        if not w:
            sys.exit(f"DOI not found in OpenAlex: {doi}")
        focal_works.append(w)
        print(f"  {w['year']}  {w['cit']:>5} citations  {w['title'][:80]}")
    author_cache = os.path.join(os.path.dirname(args.cache) or ".", "figure_authors.json")
    finfo = fetch_authors([w["id"] for w in focal_works], author_cache)
    labels = args.labels or [
        author_label(*finfo[w["id"]], w.get("year") or "") if w["id"] in finfo and finfo[w["id"]][0]
        else mir._series_label(w) for w in focal_works]
    flabel = {w["id"]: lbl for w, lbl in zip(focal_works, labels)}
    fcolor = dict(zip(flabel, SERIES_COLORS))
    focal_ids = set(flabel)

    back_ids = set()
    works, edges, roles = mir._crawl_author(
        focal_works, args.depth, args.max_refs, args.max_cites, con, d2_seeds=args.d2_seeds,
        back_depth=args.depth_cited, back_out=back_ids)
    print(f"  {len(works)} works, {len(edges)} edges")
    for w in focal_works:
        n_in = sum(1 for c, d in edges if d == w["id"] and c not in {x["id"] for x in focal_works})
        n_out = sum(1 for c, d in edges if c == w["id"] and d not in {x["id"] for x in focal_works})
        n_refs = len(w.get("ref_ids") or [])
        print(f"  {(w['title'][:30])}: {n_in} of {w.get('cit') or 0} citers, {n_out} of {n_refs} references shown")
        if n_in < (w.get("cit") or 0) * 0.9 or n_out < n_refs:
            print("    (not all shown: raise --max-cites / --max-refs; OpenAlex may also omit some links)")

    fixes = dict(KNOWN_YEAR_FIXES)
    title_fixes = []
    for spec in args.fix_year:
        key, _, yr_s = spec.rpartition("=")
        if not key or not yr_s.strip().isdigit():
            ap.error(f"--fix-year needs KEY=YEAR, got {spec!r}")
        if re.fullmatch(r"(https://openalex.org/)?W\d+", key.strip()):
            fixes[key.strip().split("/")[-1]] = int(yr_s)
        else:
            title_fixes.append((key.strip().lower(), int(yr_s)))
    for w in list(works.values()) + focal_works:
        if "year_orig" in w:
            continue
        new = fixes.get(w["id"].split("/")[-1]) or next(
            (y for t, y in title_fixes if t in (w.get("title") or "").lower()), None)
        if new and new != w.get("year"):
            w["year_orig"], w["year"] = w.get("year"), new
            print(f"  Year corrected: {w['title'][:60]}  {w['year_orig']} -> {new}")

    # A work cannot cite one published more than a year after it; drop such edges
    # (OpenAlex dating/linking errors) but keep the work if another link remains.
    def _yr(wid):
        return int((works.get(wid) or {}).get("year") or 0)
    raw_direct = {c for c, d in edges if d in focal_ids and c not in focal_ids} | \
                 {d for c, d in edges if c in focal_ids and d not in focal_ids}
    edges = [(c, d) for c, d in edges
             if not (_yr(c) and _yr(d) and _yr(c) < _yr(d) - 1)]

    cites, refd = {}, {}
    for citing, cited in edges:
        if cited in focal_ids and citing not in focal_ids:
            cites.setdefault(citing, set()).add(cited)
        if citing in focal_ids and cited not in focal_ids:
            refd.setdefault(cited, set()).add(citing)

    first_focal = min(int(w.get("year") or 9999) for w in focal_works)
    floor = (first_focal - 15) if args.min_year is None else args.min_year

    def year_of(w):
        y = int(w.get("year") or 0)
        return max(y, floor) if (y and floor) else y

    keep = {wid: w for wid, w in works.items() if year_of(w)}
    n_clamped = sum(1 for w in keep.values() if floor and int(w.get("year") or 0) < floor)

    # Group: upper = cites a series paper (or second step), lower = reference only
    for wid in [w for w in raw_direct if w in keep and w not in cites and w not in refd]:
        del keep[wid]
    upper_direct = [wid for wid in keep if wid not in focal_ids and wid in cites]
    lower        = [wid for wid in keep if wid not in focal_ids and wid not in cites and wid in refd]
    second_all   = [wid for wid in keep if wid not in focal_ids and wid not in cites and wid not in refd]
    second       = [wid for wid in second_all if wid not in back_ids]    # citers of citers (above)
    second_lo    = [wid for wid in second_all if wid in back_ids]        # references of references (below)

    if "citers" in args.hide:
        for wid in upper_direct + second:
            keep.pop(wid, None)
        upper_direct, second = [], []
        cites = {}
    if "cited" in args.hide:
        for wid in lower + second_lo:
            keep.pop(wid, None)
        lower, second_lo = [], []
        refd = {}
    # works that cite and are cited stay in the visible band; recompute their colour links
    show_up, show_lo = "citers" not in args.hide, "cited" not in args.hide

    # Level of each work (1 = direct, 2 = one step further, ...) and which series
    # paper(s) it descends from, found by walking the edges away from level 1.
    by_cited, by_citing = {}, {}
    for citing, cited in edges:
        by_cited.setdefault(cited, []).append(citing)
        by_citing.setdefault(citing, []).append(cited)
    level, fam = {}, {}
    for w in set(cites) | set(refd):
        level[w] = 1
        fam[w] = set(cites.get(w, ())) | set(refd.get(w, ()))

    def climb(frontier, nxt, pool):
        pool, lvl = set(pool), 1
        while frontier and pool:
            lvl += 1
            new = {}
            for f in frontier:
                for o in nxt.get(f, ()):
                    if o in pool and o not in level:
                        new.setdefault(o, set()).update(fam.get(f, ()))
            for o, fm in new.items():
                level[o], fam[o] = lvl, fm
                pool.discard(o)
            frontier = list(new)
    climb(list(cites), by_cited, second)
    climb(list(refd), by_citing, second_lo)
    lvl_of = lambda wid: level.get(wid, 2)
    for wid in [w for w in second + second_lo if w not in level]:   # no path back to a series paper
        keep.pop(wid, None)
    second    = [w for w in second if w in keep]
    second_lo = [w for w in second_lo if w in keep]
    level_groups = []                       # (side, level, n, word): the further-step works
    for side, ids, word in (("c", second, "citers"), ("r", second_lo, "references")):
        for lvl in sorted({lvl_of(w) for w in ids}):
            level_groups.append((side, lvl, sum(1 for w in ids if lvl_of(w) == lvl), word))
    n_leg = len(flabel) + (1 if len(focal_ids) > 1 else 0) + (1 + len(level_groups) if level_groups else 0)
    leg_cols = min(n_leg, 3)
    leg_h = 12 + 10 * math.ceil(n_leg / leg_cols)       # height of the legend block, points

    # Dot-size scale: with only lowly cited works left (e.g. --hide cited on a recent
    # paper) every dot would be tiny, so enlarge them until the biggest reaches ~7 pt.
    node_radius.scale = 1.0
    if args.node_scale is not None:
        node_radius.scale = args.node_scale
    else:
        others_r = [node_radius(w.get("cit")) for wid, w in keep.items() if wid not in focal_ids]
        if others_r and max(others_r) < 7.0:
            node_radius.scale = min(3.0, 7.0 / max(others_r))
            print(f"  Dot sizes enlarged x{node_radius.scale:.1f} (largest visible work is small)")

    # Size-key values that actually occur (so a figure of lowly cited works does not show
    # a 1,000-citation circle), and enough legend height for the biggest key marker.
    max_c = max([keep[w].get("cit") or 0 for w in keep if w not in focal_ids] + [1])
    size_vals = [c for c in (1, 10, 100, 1000) if c <= max_c][-3:] or [1]
    leg_h = max(leg_h, 2 * node_radius(size_vals[-1]) + 22)

    n_clamped = sum(1 for w in keep.values() if floor and int(w.get("year") or 0) < floor)
    years = [year_of(w) for w in keep.values()]
    fy = [year_of(works[f]) for f in focal_ids]
    # room for the series circles and their labels when one side is hidden
    y0, y1 = min(years + [min(fy) - 1]), max(years + [max(fy) + 4])
    n_slots = y1 - y0 + 1

    # ── Geometry in points ────────────────────────────────────────────────────
    W = args.width_mm / 25.4 * 72
    left, right = 0.055, 0.945
    plot_w = W * (right - left)
    from collections import Counter
    cnt = Counter()
    for side, ids in (("u", upper_direct + second), ("l", lower + second_lo)):
        for wid in ids:
            cnt[(year_of(keep[wid]), side)] += 1
    r_focal = 11.0
    strip = r_focal + 3
    gap = 8.0                            # clear strip either side of the axis for series labels

    def layout(stack_cap, max_half, pad=None):
        """Column widths and node positions. Crowded years get wider columns (a slot is
        widened to ceil(works on its busier side / stack_cap) year-widths, up to 10);
        max_half limits how far a stack may spread sideways within its slot."""
        L = {}
        slot_w = {}
        for yr in range(y0, y1 + 1):
            busy = max(cnt[(yr, "u")], cnt[(yr, "l")])
            slot_w[yr] = 1 if not stack_cap else min(10, max(1, math.ceil(busy / stack_cap)))
        slot_left, acc = {}, 0
        for yr in range(y0, y1 + 1):
            slot_left[yr] = acc
            acc += slot_w[yr]
        unit_ = plot_w / acc
        xs = lambda yr: (slot_left[yr] + slot_w[yr] / 2.0) * unit_
        su = lambda yr: slot_w[yr]
        up_, lo_ = [], []
        for fid in focal_ids:
            x = xs(year_of(works[fid]))
            up_.append((x, 0.0, r_focal))
            lo_.append((x, 0.0, r_focal))

        def items(ids):
            return sorted(((wid, year_of(keep[wid]), node_radius(keep[wid].get("cit"))) for wid in ids),
                          key=lambda t: -t[2])
        pos_ = {}
        pos_.update(place_nodes(items(upper_direct), unit_, xs, +1, up_, gap, su, max_half, pad))
        pos_.update(place_nodes(items(lower), unit_, xs, -1, lo_, gap, su, max_half, pad))
        pos_.update(place_nodes(items(second), unit_, xs, +1, up_, gap, su, max_half, pad))
        pos_.update(place_nodes(items(second_lo), unit_, xs, -1, lo_, gap, su, max_half, pad))
        for fid in focal_ids:
            pos_[fid] = (xs(year_of(works[fid])), 0.0)
        top_ = max([abs(p[1]) + node_radius(keep[w].get("cit")) for w, p in pos_.items()
                    if p[1] >= 0] + [strip])
        bot_ = max([abs(p[1]) + node_radius(keep[w].get("cit")) for w, p in pos_.items()
                    if p[1] < 0] + [strip])
        L.update(slot_w=slot_w, slot_left=slot_left, total_slots=acc, unit=unit_, x_slot=xs,
                 slot_units=su, pos=pos_, top=top_, bot=bot_)
        L["aspect"] = (top_ + bot_ + 20) / plot_w
        # shortest populated band, relative to the plot width
        bands = ([top_] if (upper_direct or second) else []) + ([bot_] if (lower or second_lo) else [])
        L["band"] = min(bands) / plot_w if bands else 1.0
        return L

    # Preferred layout first. If the figure comes out too flat (few years, so each stack
    # lies in one wide row), keep the spread-out columns but open up the vertical spacing
    # between dots until the plot reaches --min-aspect (the dots themselves stay round).
    two_sided = bool((upper_direct or second) and (lower or second_lo))
    target = args.min_aspect * (1.0 if two_sided else 0.7)      # one populated band needs less height
    flat = lambda L_: L_["aspect"] < target or L_["band"] < args.min_aspect / 4
    L = layout(args.stack_cap, None)
    if not args.height_mm and args.min_aspect and flat(L):
        for pad in (1.6, 2.4, 3.4, 4.6, 6, 8, 10, 13, 16, 20, 25, 32):
            L = layout(args.stack_cap, None, pad)
            if not flat(L):
                break
    slot_w, slot_left, total_slots, unit = L["slot_w"], L["slot_left"], L["total_slots"], L["unit"]
    x_slot, slot_units, pos, top, bot = L["x_slot"], L["slot_units"], L["pos"], L["top"], L["bot"]
    total_w = total_slots * unit

    pad_top, pad_bot = 10, 10            # breathing room at the ends of the stacks
    bottom_pt = 26 + leg_h + (12 + 8.5 * math.ceil(args.label_top / 2) if args.label_top else 0)                       # tick labels + legend
    import textwrap
    fullnames = fetch_full_authors([w["id"] for w in focal_works], author_cache)
    fcit = [full_citation(w, fullnames.get(w["id"], [])) for w in focal_works]
    if args.title == "citation":
        wrap_w = max(40, int(W / 3.9))
        title_lines = [ln for i, c in enumerate(fcit)
                       for ln in textwrap.wrap((f"{i + 1}. " if len(fcit) > 1 else "") + c, wrap_w,
                                               subsequent_indent="    " if len(fcit) > 1 else "")]
    else:
        title_lines = [args.title] if args.title else []
    top_pt    = 12 + 10 * len(title_lines) if title_lines else 10
    ax_h = top + bot + pad_top + pad_bot           # 1 data unit = 1 pt, so circles stay round
    H = (args.height_mm / 25.4 * 72) if args.height_mm else ax_h + bottom_pt + top_pt

    # ── Draw ──────────────────────────────────────────────────────────────────
    plt.rcParams.update({
        "font.family": ["Arial", "Helvetica", "DejaVu Sans"],
        "font.size": 7, "pdf.fonttype": 42, "ps.fonttype": 42, "svg.fonttype": "none",
        "axes.linewidth": 0.6,
    })
    fig = plt.figure(figsize=(W / 72, H / 72))
    if args.height_mm:
        ax = fig.add_axes([left, bottom_pt / H, right - left, (H - bottom_pt - top_pt) / H])
        ax.set_aspect("equal", adjustable="datalim")
    else:
        ax = fig.add_axes([left, bottom_pt / H, right - left, ax_h / H])
    ax.set_xlim(0, total_w)
    ax.set_ylim(-(bot + pad_bot), top + pad_top)

    # year gridlines (every slot, light) and ticks
    step = 1 if n_slots <= 14 else (2 if n_slots <= 28 else 5)
    ticks = [yr for yr in range(y0, y1 + 1) if (yr - y0) % step == 0 or slot_w[yr] > 1]
    for yr in range(y0, y1 + 1):
        ax.axvline(slot_left[yr] * unit, color="#EEEEEE", lw=0.4, zorder=0)
    ax.set_xticks([x_slot(yr) for yr in ticks])
    ax.set_xticklabels([("\u2264" if (t == y0 and n_clamped) else "") + str(t) for t in ticks])
    ax.tick_params(axis="x", length=2.5, width=0.5, labelsize=6.5, pad=2)
    ax.set_yticks([])
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.axhline(0, color="#CCCCCC", lw=0.5, zorder=0)

    # edges
    segs = []
    for citing, cited in edges:
        if citing not in pos or cited not in pos:
            continue
        touches = citing in focal_ids or cited in focal_ids
        if args.edges == "none" or (args.edges == "focal" and not touches):
            continue
        segs.append([pos[cited], pos[citing]])
    if segs:
        ax.add_collection(LineCollection(segs, colors="#9E9E9E", linewidths=0.25, alpha=0.30, zorder=1))

    def colour_of(wid):
        links = fam.get(wid, set())
        if len(links) >= 2:
            base = BOTH_COLOR
        elif len(links) == 1:
            base = fcolor[next(iter(links))]
        else:
            base = "#777777"
        return tint(base, level_tint(lvl_of(wid)))

    def draw(ids, **kw):
        for lvl in sorted({lvl_of(w) for w in ids}):
            sub = [w for w in ids if lvl_of(w) == lvl]
            mk = level_marker(lvl)
            ax.scatter([pos[w][0] for w in sub], [pos[w][1] for w in sub],
                       s=[(LEVEL_AREA[mk] * node_radius(keep[w].get("cit"))) ** 2 for w in sub],
                       c=[colour_of(w) for w in sub], marker=mk, edgecolors="white",
                       linewidths=0.35, zorder=3, **kw)

    draw(second + second_lo)
    draw(lower)
    draw(upper_direct)
    for fid in focal_ids:
        x, y = pos[fid]
        ax.scatter([x], [y], s=(2 * r_focal) ** 2, c=fcolor[fid], edgecolors=INK,
                   linewidths=1.2, zorder=5)

    # labels: series papers beside their circles; the most-cited other works are
    # numbered inside their circles and listed in a key under the plot.
    from matplotlib.transforms import Bbox
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    ax_bb = ax.get_window_extent(renderer)
    px = fig.dpi / 72.0
    placed_text = []
    node_boxes = []
    for wid, (x, y) in pos.items():
        r = r_focal if wid in focal_ids else node_radius(keep[wid].get("cit"))
        cx, cy = ax.transData.transform((x, y))
        node_boxes.append((wid, Bbox.from_extents(cx - r * px, cy - r * px, cx + r * px, cy + r * px)))

    for fid in sorted(focal_ids, key=lambda f: year_of(works[f])):
        r = r_focal
        near_right = pos[fid][0] > 0.72 * total_w
        sides = [(-r - 3, "right"), (r + 3, "left")] if near_right else [(r + 3, "left"), (-r - 3, "right")]
        for dx, ha in sides:
            t = ax.annotate(flabel[fid], pos[fid], xytext=(dx, 0), textcoords="offset points",
                            ha=ha, va="center", zorder=6, fontsize=8.5, fontweight="bold",
                            color=INK, bbox=dict(boxstyle="round,pad=0.18", fc="white",
                                                 ec="none", alpha=0.9))
            t.update_positions(renderer)
            bb = matplotlib.text.Text.get_window_extent(t, renderer)
            clash = any(bb.overlaps(nb) for nid, nb in node_boxes if nid != fid) or \
                any(bb.overlaps(o) for o in placed_text)
            if not clash and ax_bb.x0 <= bb.x0 and bb.x1 <= ax_bb.x1:
                placed_text.append(bb)
                break
            t.remove()
        else:   # no clean spot: keep it anyway, on the right
            ax.annotate(flabel[fid], pos[fid], xytext=(r + 3, 0), textcoords="offset points",
                        ha="left", va="center", zorder=6, fontsize=8.5, fontweight="bold", color=INK)

    def short(w, label):
        if not label:                                   # no author data: fall back to the title
            t = (w.get("title") or "").strip()
            return f"{t[:34]}{chr(8230) if len(t) > 34 else ''} {w.get('year') or ''}".strip()
        return label

    def rank(w):
        n_links = len(cites.get(w, set()) | refd.get(w, set()))
        return (-n_links if args.label_by == "links" else 0, -(keep[w].get("cit") or 0))

    others = sorted((w for w in keep if w not in focal_ids and w not in second and w not in second_lo),
                    key=rank)[:args.label_top]
    oinfo = fetch_authors(others, author_cache) if others else {}
    tl = {wid: author_label(*oinfo[wid], keep[wid].get("year") or "")
          for wid in others if wid in oinfo and oinfo[wid][0]}
    key_rows = []
    numbers = {wid: n for n, wid in enumerate(others, 1)}
    for n, wid in enumerate(others, 1):
        r = node_radius(keep[wid].get("cit"))
        col = colour_of(wid)
        ax.text(pos[wid][0], pos[wid][1], str(n), ha="center", va="center", zorder=6,
                fontsize=max(4.5, min(7.5, 0.95 * r)), fontweight="bold",
                color=INK if col == BOTH_COLOR else "white")
        w = keep[wid]
        key_rows.append(f"{n}  {short(w, tl.get(wid, ''))}  ({(w.get('cit') or 0):,})")

    # band captions
    if show_up:
        ax.text(0.004, 0.985, "cites a series paper" if len(focal_ids) > 1 else "cites the paper",
                transform=ax.transAxes, fontsize=6.5, color="#777777", ha="left", va="top", style="italic")
    if show_lo:
        ax.text(0.004, 0.015, "cited by a series paper" if len(focal_ids) > 1 else "cited by the paper",
                transform=ax.transAxes, fontsize=6.5, color="#777777", ha="left", va="bottom", style="italic")

    if key_rows:
        half = math.ceil(len(key_rows) / 2)
        legend_h = leg_h                                # space taken by the legend block
        for col_i, rows in enumerate((key_rows[:half], key_rows[half:])):
            for i, line in enumerate(rows):
                y_pt = legend_h + 8.5 * (half - 1 - i)
                fig.text(left + col_i * 0.47, y_pt / H, line, fontsize=6.3, color="#333333",
                         ha="left", va="bottom")
        fig.text(left, (legend_h + 8.5 * half + 1) / H,
                 ("Works linked to most series papers" if args.label_by == "links" else "Most-cited works") + " (total citations in brackets)", fontsize=6.3,
                 color="#777777", style="italic", ha="left", va="bottom")

    if args.title == "citation":
        for i, ln in enumerate(title_lines):
            fig.text(left, 1 - (6 + 10 * i) / H, ln, fontsize=7, color=INK, ha="left", va="top")
    elif args.title:
        fig.text(left, 1 - 6 / H, args.title, fontsize=9.5, fontweight="bold", color=INK, ha="left", va="top")

    # legend: colours + size key
    handles = []
    for fid, lbl in flabel.items():
        n_c = sum(1 for v in cites.values() if fid in v)
        n_r = sum(1 for v in refd.values() if fid in v)
        handles.append(Line2D([], [], marker="o", ls="", markersize=6, mfc=fcolor[fid],
                              mec="white", label=f"{lbl}: " + ", ".join(
                                  t for t in ((f"{n_c} citing" if show_up else ""),
                                              (f"{n_r} cited" if show_lo else "")) if t)))
    if len(focal_ids) > 1:
        n_both = sum(1 for wid in keep if len(cites.get(wid, set()) | refd.get(wid, set())) >= 2)
        handles.append(Line2D([], [], marker="o", ls="", markersize=6, mfc=BOTH_COLOR,
                              mec="white", label=f"linked to several ({n_both})"))
    if level_groups:
        handles.append(Line2D([], [], marker="o", ls="", markersize=6, mfc="#555555",
                              mec="white", label="level 1: direct (circle)"))
    for side, lvl, n, word in level_groups:
        handles.append(Line2D([], [], marker=level_marker(lvl), ls="", markersize=6,
                              mfc=tint("#555555", level_tint(lvl)), mec="white",
                              label=f"level {lvl} {word} ({n})"))
    leg1 = fig.legend(handles=handles, loc="lower left", bbox_to_anchor=(left - 0.005, 0.0),
                      frameon=False, fontsize=6.5, ncol=leg_cols,
                      handletextpad=0.3, columnspacing=1.4, borderaxespad=0.1)
    sizes = size_vals
    size_handles = [Line2D([], [], marker="o", ls="", mfc="#BBBBBB", mec="white",
                           markersize=2 * node_radius(c), label=f"{c:,}") for c in sizes]
    fig.legend(handles=size_handles, title="Citations", loc="lower right",
               bbox_to_anchor=(0.995, 0.0), frameon=False, fontsize=6.5,
               title_fontsize=6.5, ncol=len(sizes), handletextpad=0.1, columnspacing=1.0,
               borderaxespad=0.1, labelspacing=0.3)
    fig.add_artist(leg1)

    slug = re.sub(r"[^a-z0-9]+", "_", (args.title if args.title not in (None, "citation") else re.sub(r" (et al\.|&)", "", " ".join(labels))).lower()).strip("_")[:40]
    out_dir = args.out_dir or os.path.join("reports", "figures", slug)
    os.makedirs(out_dir, exist_ok=True)
    for ext in args.formats:
        if ext == "html":
            continue
        path = os.path.join(out_dir, f"influence_figure.{ext}")
        fig.savefig(path, dpi=args.dpi, facecolor="white")
        print(f"  Written: {path}")

    if "html" in args.formats:
        ax_x0 = left * W
        top_margin = 14.0
        mid = top_margin + top + pad_top
        axis_y = top_margin + ax_h
        info = fetch_authors([w for w in keep], author_cache)
        nodes = []
        for wid, (x, y) in pos.items():
            w = keep[wid]
            focal = wid in focal_ids
            names, n_auth = info.get(wid, ([], 0))
            links = []
            if not focal:
                links += [f"cites {flabel[f]}" for f in sorted(cites.get(wid, ()), key=lambda f: flabel[f])]
                links += [f"cited by {flabel[f]}" for f in sorted(refd.get(wid, ()), key=lambda f: flabel[f])]
            if focal:
                g = "focal"
            else:
                lk = fam.get(wid, set())
                if wid in second or wid in second_lo:
                    g = f"L{lvl_of(wid)}{'c' if wid in second else 'r'}"
                else:
                    g = "both" if len(lk) >= 2 else (next(iter(lk)) if lk else "both")
            doi = (w.get("doi") or "").strip()
            # label goes right unless that would run into the right edge or another series paper
            need = r_focal + 3 + 5.4 * len(flabel.get(wid, "")) + 4
            near_right = focal and ((x + need > total_w) or any(
                0 < pos[o][0] - x < need + r_focal for o in focal_ids if o != wid))
            nodes.append({
                "id": wid, "x": round(ax_x0 + x, 2), "y": round(top_margin + top + pad_top - y, 2),
                "r": r_focal if focal else round(node_radius(w.get("cit")), 2),
                "c": fcolor[wid] if focal else colour_of(wid), "g": g, "focal": focal,
                "shape": "circle" if focal else LEVEL_SHAPE[level_marker(lvl_of(wid))],
                "level": 0 if focal else lvl_of(wid),
                "title": w.get("title") or "", "authors": tip_authors(names, n_auth),
                "authorsAll": "; ".join(names),
                "year": w.get("year") or "", "yearNote": (f"OpenAlex gives {w['year_orig']}; corrected"
                                                         if "year_orig" in w else ""),
                "journal": w.get("journal") or "", "cit": w.get("cit") or 0,
                "url": f"https://doi.org/{doi}" if doi else wid,
                "links": "; ".join(links),
                "label": flabel[wid] if focal else "", "side": "left" if near_right else "right",
                "num": numbers.get(wid, ""),
            })
        groups = []
        for fid, lbl in flabel.items():
            n_c = sum(1 for v in cites.values() if fid in v)
            n_r = sum(1 for v in refd.values() if fid in v)
            groups.append({"key": fid, "label": f"{lbl}: " + ", ".join(
                t for t in ((f"{n_c} citing" if show_up else ""),
                            (f"{n_r} cited" if show_lo else "")) if t), "color": fcolor[fid]})
        if len(focal_ids) > 1:
            groups.append({"key": "both", "color": BOTH_COLOR,
                           "label": f"linked to several ({sum(1 for wid in keep if len(cites.get(wid, set()) | refd.get(wid, set())) >= 2)})"})
        for side, lvl, n, word in level_groups:
            groups.append({"key": f"L{lvl}{side}", "color": tint("#555555", level_tint(lvl)),
                           "shape": LEVEL_SHAPE[level_marker(lvl)],
                           "label": f"level {lvl} {word} ({n})"})
        data = {
            "W": round(W, 2), "H": round(ax_h + 14 + 26, 2), "x0": round(ax_x0, 2),
            "top": top_margin, "mid": round(mid, 2), "axis": round(axis_y, 2),
            "ticks": [{"x": round(ax_x0 + x_slot(t), 2),
                       "label": ("\u2264" if (t == y0 and n_clamped) else "") + str(t)} for t in ticks],
            "nodes": nodes, "edges": [[c, d] for d, c in edges if c in pos and d in pos],
            "groups": groups, "drawEdges": args.edges, "bothColor": BOTH_COLOR,
            "focalWord": "a series paper" if len(focal_ids) > 1 else "the paper",
            "showUp": show_up, "showLo": show_lo,
            "sizes": [f"{c:,}" for c in size_vals],
        }
        if args.title and args.title != "citation":
            title_txt, heading = args.title, None
        else:
            title_txt = " | ".join(c.replace("https://doi.org/", "doi:") for c in fcit)
            heading = fcit
        write_html(os.path.join(out_dir, "influence_figure.html"),
                   title=title_txt, heading=heading,
                   sub=("Papers " + " and ".join(
                       (["citing (above the line)"] if show_up else []) +
                       (["cited by (below the line)"] if show_lo else [])) + " " +
                       " and ".join(labels) + ", by year of publication."),
                   foot=f"Source: OpenAlex, retrieved {datetime.date.today():%d %B %Y}. "
                        "Citation counts and dates are as recorded by OpenAlex.",
                   data=data)
        print(f"  Written: {os.path.join(out_dir, 'influence_figure.html')}")
    con.close()


if __name__ == "__main__":
    main()

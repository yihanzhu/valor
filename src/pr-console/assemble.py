#!/usr/bin/env python3
"""Assemble a PR review-console artifact from a generated logical graph.

The LLM (generate.js workflow) decides CONTENT — plain-English labels, which
component belongs to which container, edges, before/after, quiz. This script
decides LAYOUT deterministically (row-major grid, so boxes never overlap) and
injects everything into template.html. Keeping layout in code is what makes the
"fully automatic" path reliable.

Input JSON (from the generator), shape:
{
  "title": str, "number": int|null, "subtitle": str,
  "context":   {"system": {"id","label":[..],"sub"}, "actors":[node...], "edges":[edge...]},
  "containers":{"items":[node+cap...], "externals":[node...], "edges":[edge...], "play":[id...]},
  "components":{"<containerId>": {"nodes":[codeNode...], "edges":[edge...]}, ...},
  "quiz":[{q,options[4],answer_index,explanation,difficulty}...],
  "ctxcode":{"<componentId>": "excerpt"}          # unchanged files shown for context
}
node:  {"id","label":[..],"sub"?,"impact":"new|chg|ctx","phase":"both|after"?, ...}
codeNode adds: "code":true,"sym","anchor","file","detail":{text,before?,after?}
edge:  {"from","to","kind":"flow|ref","phase":"both|after"?}
"""
import argparse
import html
import json
import os
import re
import sys

COLS = {"context": 4, "container": 4, "component": 3}


def grid(nodes, cols):
    """Row-major placement; guarantees no two nodes share a cell."""
    for i, n in enumerate(nodes):
        n["col"] = i % cols
        n["row"] = i // cols
    rows = max(1, (len(nodes) + cols - 1) // cols)
    return cols, rows


def _detail(n):
    d = n.get("detail")
    if d:
        return d
    out = {"text": n.get("text", "")}
    if n.get("before"):
        out["before"] = n["before"]
    if n.get("after"):
        out["after"] = n["after"]
    return out


def _label(v):
    """Accept a string ('Front door'), a list of lines, or a 'a\\nb' string."""
    if isinstance(v, list):
        return v
    return str(v).split("\n")


IMPACTS = ("new", "chg", "ctx")


def safe_impact(value, default="ctx"):
    """The generator may return any string. Only the three known impacts reach the
    page (the template puts it in a class attribute)."""
    return value if value in IMPACTS else default


_NAME_SAFE = frozenset("abcdefghijklmnopqrstuvwxyz0123456789._-")
_MAX_NAME = 120  # leaves room for the hash and suffix under the 255-byte file name limit


def _fnv1a32(data: bytes) -> str:
    h = 0x811C9DC5
    for b in data:
        h = ((h ^ b) * 0x01000193) & 0xFFFFFFFF
    return "%08x" % h


def diff_filename(path):
    """File name of a per-file diff. Every byte outside [a-z0-9._-] is percent-
    encoded (uppercase too, so a case-insensitive disk cannot merge Foo and foo),
    which is reversible: no two paths share a name (a/b.py vs a__b.py, spaces).
    A name over the limit is cut and given a hash of the whole path. The same rule
    is in generate.js and in commands/pr-console.md."""
    enc = "".join(c if c in _NAME_SAFE else "".join("%%%02X" % b for b in c.encode("utf-8"))
                  for c in path)
    if len(enc) > _MAX_NAME:
        cut = _MAX_NAME
        if enc[cut - 1] == "%":      # never cut inside a %XX escape
            cut -= 1
        elif enc[cut - 2] == "%":
            cut -= 2
        enc = enc[:cut] + "~" + _fnv1a32(path.encode("utf-8"))
    return enc + ".diff"


def norm_node(n, *, code=False):
    o = {
        "id": n["id"],
        "label": _label(n["label"]),
        "impact": safe_impact(n.get("impact")),
        "phase": n.get("phase", "both"),
        "detail": _detail(n),
    }
    if n.get("sub"):
        o["sub"] = n["sub"]
    if n.get("drill"):
        o["drill"] = n["drill"]
    if code:
        o["code"] = True
        o["sym"] = n.get("sym", "")
        o["anchor"] = n.get("anchor", "")
        o["file"] = n.get("file", "")
    return o


def build_scenes(g):
    scenes = {}

    # ---- L1 context ----
    ctx = g["context"]
    sysn = dict(ctx["system"])
    sysn["impact"] = safe_impact(sysn.get("impact"), "chg")
    sysn["phase"] = "both"
    sysn["drill"] = "container"
    nodes = [norm_node(sysn)] + [norm_node(a) for a in ctx.get("actors", [])]
    c, r = grid(nodes, COLS["context"])
    scenes["context"] = {"kind": "context", "level": "L1", "crumb": "Context",
                         "cols": c, "rows": r, "nodes": nodes,
                         "edges": ctx.get("edges", []), "play": [], "caps": {}}

    # ---- L2 containers ----
    cons = g["containers"]
    citems = []
    caps = {}
    for it in cons.get("items", []):
        nn = norm_node(it)
        nn["drill"] = "cmp_" + it["id"]
        nn["impact"] = safe_impact(it.get("impact"), "chg")
        citems.append(nn)
        if it.get("cap"):
            caps[it["id"]] = it["cap"]
    exts = [norm_node(e) for e in cons.get("externals", [])]
    nodes = citems + exts
    c, r = grid(nodes, COLS["container"])
    scenes["container"] = {"kind": "container", "level": "L2", "crumb": "Inside",
                           "cols": c, "rows": r, "nodes": nodes,
                           "edges": cons.get("edges", []),
                           "play": cons.get("play", []), "caps": caps}

    # ---- L3 component scenes, one per container ----
    label_by_id = {it["id"]: _label(it["label"])[0] for it in cons.get("items", [])}
    comps = g.get("components", {})
    if isinstance(comps, list):  # [{containerId, nodes, edges}] -> dict
        comps = {c["containerId"]: {"nodes": c.get("nodes", []), "edges": c.get("edges", [])}
                 for c in comps}
    for cid, comp in comps.items():
        nodes = [norm_node(n, code=True) for n in comp.get("nodes", [])]
        c, r = grid(nodes, COLS["component"])
        scenes["cmp_" + cid] = {"kind": "component", "level": "L3",
                                "crumb": label_by_id.get(cid, cid),
                                "cols": c, "rows": r, "nodes": nodes,
                                "edges": comp.get("edges", []), "play": [], "caps": {}}
    return scenes


def collect_diffs(scenes, diffdir):
    """Map each component node's `file` to its per-file diff text, if present."""
    diffs = {}
    if not diffdir or not os.path.isdir(diffdir):
        return diffs
    for sc in scenes.values():
        if sc["kind"] != "component":
            continue
        for n in sc["nodes"]:
            f = n.get("file")
            if not f or f in diffs:
                continue
            fn = os.path.join(diffdir, diff_filename(f))
            if os.path.exists(fn):
                diffs[f] = open(fn, encoding="utf-8").read().rstrip("\n")
    return diffs


def set_text(template, elem_id, text):
    """Replace the inner text of the element carrying `id="<elem_id>"`.

    The header (PR heading + one-line summary) is per-PR, so it has to come from
    the generator output — template text left in place would label every console
    with whatever PR the template was written against.
    """
    pattern = re.compile(r'(id="%s"[^>]*>)(.*?)(</)' % re.escape(elem_id), re.S)
    if not pattern.search(template):
        print("WARNING: header slot id=%s not found in template" % elem_id, file=sys.stderr)
        return template
    return pattern.sub(
        lambda m: m.group(1) + html.escape(text, quote=False) + m.group(3),
        template, count=1,
    )


SLOTS = ("SCENES", "QUIZ", "DIFFS", "CTXCODE")


def inject_all(template, values):
    """Fill every `/*__KEY__*/[]` / `{}` slot in ONE pass over the template.

    One pass matters: filling slots one after another would search text that an
    earlier slot already put in (a diff that quotes `/*__CTXCODE__*/{}` would
    capture the real slot). Every `<` in the JSON becomes \\u003c, so neither
    `</script>` nor `<!--` + `<script` can change how the HTML parser reads the
    block. Each slot must occur exactly once in the template."""
    payloads = {k: json.dumps(v, ensure_ascii=False).replace("<", "\\u003c") for k, v in values.items()}
    pattern = re.compile(r"/\*__(%s)__\*/(\[\]|\{\})" % "|".join(SLOTS))
    seen = []

    def fill(m):
        seen.append(m.group(1))
        return payloads[m.group(1)]

    out = pattern.sub(fill, template)
    for key in SLOTS:
        if seen.count(key) != 1:
            print("WARNING: template slot /*__%s__*/ found %d times (expected 1)" % (key, seen.count(key)),
                  file=sys.stderr)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--gen", required=True, help="generator output JSON (graph+quiz+ctxcode)")
    ap.add_argument("--diffdir", required=True, help="dir of per-file diffs (path__with__underscores.diff)")
    ap.add_argument("--template", default=os.path.expanduser("~/.valor/pr-console/template.html"))
    ap.add_argument("--out", required=True)
    a = ap.parse_args()

    g = json.load(open(a.gen, encoding="utf-8"))
    scenes = build_scenes(g)
    diffs = collect_diffs(scenes, a.diffdir)
    quiz = g.get("quiz", [])
    ctxcode = g.get("ctxcode", {})

    tpl = open(a.template, encoding="utf-8").read()
    tpl = inject_all(tpl, {"SCENES": scenes, "QUIZ": quiz, "DIFFS": diffs, "CTXCODE": ctxcode})

    # header: tab title, on-page heading, and the one-line summary for a cold
    # reviewer — all per-PR, from the generator output
    title = (g.get("title") or "").strip()
    number = g.get("number")
    if title:
        heading = "PR #%s — %s" % (number, title) if number else title
        # A function replacement: a PR title may hold backslashes (\d, \1) that a
        # replacement STRING would treat as regex escapes.
        safe_title = "<title>%s</title>" % html.escape(heading, quote=False)
        tpl = re.sub(r"<title>.*?</title>", lambda _m: safe_title, tpl, count=1, flags=re.S)
        tpl = set_text(tpl, "prtitle", heading)
    if g.get("subtitle"):
        tpl = set_text(tpl, "prsub", g["subtitle"].strip())

    open(a.out, "w", encoding="utf-8").write(tpl)
    print("wrote %s (%d bytes)" % (a.out, len(tpl)))
    print("scenes: %s | components: %d | quiz: %d | diffs: %d | ctxcode: %d" % (
        ",".join(k for k in scenes), sum(1 for k in scenes if k.startswith("cmp_")),
        len(quiz), len(diffs), len(ctxcode)))


if __name__ == "__main__":
    main()

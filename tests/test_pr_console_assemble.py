"""Tests for the PR review-console assembler (src/pr-console/assemble.py).

The header (tab title, on-page heading, one-line summary) is per-PR and comes
from the generator output. It was previously left as template text, so every
console shipped labelled with whatever PR the template was authored against —
these tests lock the injection in. The directory name has a hyphen, so the
script is exercised through subprocess rather than imported.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "src" / "pr-console" / "assemble.py"
TEMPLATE = REPO / "src" / "pr-console" / "template.html"

PLACEHOLDERS = ("/*__SCENES__*/", "/*__QUIZ__*/", "/*__DIFFS__*/", "/*__CTXCODE__*/")


def _gen(**over):
    """Minimal generator output: one container, one component, one question."""
    gen = {
        "title": "Add jittered retry backoff",
        "number": 123,
        "subtitle": "Retries now back off with jitter instead of hammering the API.",
        "context": {
            "system": {"id": "SYS", "label": "Auth service", "sub": "this system"},
            "actors": [{"id": "CLI", "label": "Client app", "impact": "ctx",
                        "phase": "both", "text": "calls the service"}],
            "edges": [{"from": "CLI", "to": "SYS", "kind": "flow", "phase": "both"}],
        },
        "containers": {
            "items": [{"id": "front", "label": "Front door", "sub": "entry point",
                       "impact": "chg", "phase": "both", "cap": "takes the request"}],
            "externals": [],
            "edges": [],
            "play": ["front"],
        },
        "components": {
            "front": {
                "nodes": [{"id": "retry", "label": "Retry policy", "impact": "new",
                           "phase": "after", "sym": "retry_with_jitter",
                           "anchor": "def retry_with_jitter", "file": "net/transport.py",
                           "text": "backs off with jitter", "before": "", "after": "caps at 30s"}],
                "edges": [],
            },
        },
        "quiz": [{"q": "What changed?", "options": ["a", "b", "c", "d"],
                  "answer_index": 0, "explanation": "because", "difficulty": "easy"}],
        "ctxcode": {},
    }
    gen.update(over)
    return gen


def _assemble(tmp_path, gen):
    (tmp_path / "gen.json").write_text(json.dumps(gen), encoding="utf-8")
    diffdir = tmp_path / "diff_by_file"
    diffdir.mkdir(exist_ok=True)
    out = tmp_path / "console.html"
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--gen", str(tmp_path / "gen.json"),
         "--diffdir", str(diffdir), "--template", str(TEMPLATE), "--out", str(out)],
        capture_output=True, text=True,
    )
    assert proc.returncode == 0, proc.stderr
    return out.read_text(encoding="utf-8"), proc.stderr


def test_template_declares_utf8():
    """Without a charset the browser guesses windows-1252 whenever the server
    doesn't declare one, and every em dash, ✓, ⤢ and ▶ in the console renders as
    mojibake. It must be in the first 1024 bytes."""
    head = TEMPLATE.read_bytes()[:1024].decode("utf-8", "replace").lower()
    assert '<meta charset="utf-8">' in head, "template must declare UTF-8 up front"


def test_assembled_console_declares_utf8(tmp_path):
    html, _ = _assemble(tmp_path, _gen(title="Fix — the em dash case"))
    assert '<meta charset="utf-8">' in html[:1024].lower()
    assert "—" in html


def test_template_keeps_the_header_slots():
    """The injection targets must exist, and the shipped template must not carry
    a hardcoded PR identity (heading, ticket key, repo name)."""
    text = TEMPLATE.read_text(encoding="utf-8")
    assert 'id="prtitle"' in text, "template lost the heading slot"
    assert 'id="prsub"' in text, "template lost the summary slot"
    assert "PR #" not in text.split("<script>")[0], (
        "template header hardcodes a PR number; it must be injected per-PR"
    )


def test_header_is_injected_from_the_generator_output(tmp_path):
    html, stderr = _assemble(tmp_path, _gen())
    assert 'id="prtitle">PR #123 — Add jittered retry backoff<' in html
    assert 'id="prsub">Retries now back off with jitter instead of hammering the API.<' in html
    assert "<title>PR #123 — Add jittered retry backoff</title>" in html
    assert "WARNING" not in stderr


def test_untitled_pr_falls_back_to_the_title_alone(tmp_path):
    html, _ = _assemble(tmp_path, _gen(number=None))
    assert 'id="prtitle">Add jittered retry backoff<' in html
    assert "PR #None" not in html


def test_header_text_is_escaped(tmp_path):
    """A PR title is untrusted text — it must not be able to inject markup."""
    html, _ = _assemble(tmp_path, _gen(title="Fix <script>alert(1)</script> path"))
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html


def test_scenes_quiz_and_diffs_are_injected(tmp_path):
    html, stderr = _assemble(tmp_path, _gen())
    for marker in PLACEHOLDERS:
        assert f"{marker}[]" not in html and f"{marker}{{}}" not in html, (
            f"{marker} was never filled"
        )
    assert "What changed?" in html
    assert "retry_with_jitter" in html
    assert "leftover placeholder" not in stderr


@pytest.mark.parametrize("missing", ["title", "subtitle"])
def test_missing_header_fields_leave_the_default_text(tmp_path, missing):
    """A malformed generator payload degrades to the neutral default rather than
    crashing or emitting a half-written header."""
    gen = _gen()
    del gen[missing]
    html, _ = _assemble(tmp_path, gen)
    assert 'id="prtitle"' in html and 'id="prsub"' in html


# --- hardening (V12) ----------------------------------------------------------
import importlib.util  # noqa: E402
import re  # noqa: E402
import shutil  # noqa: E402
import urllib.parse  # noqa: E402

_spec = importlib.util.spec_from_file_location("pr_console_assemble", SCRIPT)
assemble = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(assemble)


@pytest.mark.parametrize("title", [r"Handle \d in regex", r"Escape \1 and \g<0>", "Back\\slash \\", "Tab\\tnew\\nline"])
def test_a_title_with_backslashes_does_not_stop_generation(tmp_path, title):
    html, _ = _assemble(tmp_path, _gen(title=title))
    import html as htmllib

    shown = htmllib.escape(title, quote=False)
    assert f"<title>PR #123 — {shown}</title>" in html
    assert f'id="prtitle">PR #123 — {shown}<' in html


def test_a_hostile_impact_never_reaches_the_page(tmp_path):
    bad = 'new" onmouseover="alert(1)'
    gen = _gen()
    gen["context"]["actors"][0]["impact"] = bad
    gen["containers"]["items"][0]["impact"] = bad
    gen["components"]["front"]["nodes"][0]["impact"] = bad
    html, _ = _assemble(tmp_path, gen)
    assert "onmouseover" not in html
    scenes = json.loads(re.search(r"const SCENES\s*=\s*(\{.*?\});\n", html, re.S).group(1))
    impacts = {n["impact"] for sc in scenes.values() for n in sc["nodes"]}
    assert impacts <= {"new", "chg", "ctx"}


def test_the_template_only_puts_known_impacts_in_class_attributes():
    text = TEMPLATE.read_text(encoding="utf-8")
    assert "function impOf" in text
    assert not re.search(r"class[=:][^\n]*\$\{(?:n|comp)\.impact\}", text), "raw impact in a class attribute"


def test_generator_schema_makes_impact_an_enum():
    js = (REPO / "src" / "pr-console" / "generate.js").read_text(encoding="utf-8")
    assert "impact:{type:'string'}" not in js
    assert js.count("enum:['new','chg','ctx']") >= 4


def test_an_empty_quiz_has_no_start_button_to_crash_on():
    text = TEMPLATE.read_text(encoding="utf-8")
    assert "if(!QUIZ.length){quizEntry.innerHTML" in text
    assert "if(!QUIZ.length)return;" in text
    assert 'if(sb)sb.onclick=startQuiz' in text  # the button is gone, so it must be looked up safely


def test_empty_quiz_assembles(tmp_path):
    html, _ = _assemble(tmp_path, _gen(quiz=[]))
    assert re.search(r"const QUIZ\s*=\s*\[\]", html)


@pytest.mark.parametrize("a,b", [("a/b.py", "a__b.py"), ("dir one/x y.py", "dir_one/x_y.py"), ("src/é.py", "src/e.py")])
def test_diff_names_never_collide(a, b):
    assert assemble.diff_filename(a) != assemble.diff_filename(b)
    assert "/" not in assemble.diff_filename(a) and " " not in assemble.diff_filename(a)


def test_collect_diffs_finds_files_with_awkward_names(tmp_path):
    d = tmp_path / "d"
    d.mkdir()
    for p in ("a/b.py", "a__b.py", "dir one/x y.py"):
        (d / assemble.diff_filename(p)).write_text(f"diff for {p}\n")
    scenes = {"c": {"kind": "component", "nodes": [{"file": p} for p in ("a/b.py", "a__b.py", "dir one/x y.py")]}}
    got = assemble.collect_diffs(scenes, str(d))
    assert got == {p: f"diff for {p}" for p in ("a/b.py", "a__b.py", "dir one/x y.py")}


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_generate_js_and_assemble_py_name_diffs_the_same_way():
    paths = ["a/b.py", "a__b.py", "dir one/x y.py", "src/é.py", "weird!'()*~name.py", "100%/x.py"]
    js = (REPO / "src" / "pr-console" / "generate.js").read_text(encoding="utf-8")
    line = next(ln for ln in js.splitlines() if ln.startswith("const diffName"))
    out = subprocess.run(["node", "-e", f"{line}\nconsole.log(JSON.stringify({json.dumps(paths)}.map(diffName)))"],
                         capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout) == [urllib.parse.quote(p, safe="") for p in paths]


def _split_snippet():
    text = (REPO / "commands" / "pr-console.md").read_text(encoding="utf-8")
    m = re.search(r"python3 - \"\$WORK\" <<'PY'\n(.*?)\nPY", text, re.S)
    assert m, "diff splitter snippet not found in commands/pr-console.md"
    return m.group(1)


def test_the_documented_diff_splitter_keeps_every_file_including_awkward_names(tmp_path):
    paths = ["a/b.py", "a__b.py", "dir one/x y.py", "new/name.py"]
    raw = "".join(
        f"diff --git a/{p if p != 'new/name.py' else 'old/name.py'} b/{p}\n--- a/{p}\n+++ b/{p}\n@@ -1 +1 @@\n-x\n+y\n"
        for p in paths)
    (tmp_path / "pr_context").mkdir()
    (tmp_path / "diff_by_file").mkdir()
    (tmp_path / "pr_context" / "pr_diff.txt").write_text(raw)
    (tmp_path / "pr_meta.json").write_text(json.dumps({"files": [{"path": p} for p in paths]}))
    r = subprocess.run([sys.executable, "-c", _split_snippet(), str(tmp_path)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert "4 of 4" in r.stdout
    for p in paths:
        body = (tmp_path / "diff_by_file" / assemble.diff_filename(p)).read_text()
        assert f"+++ b/{p}" in body and body.count("diff --git") == 1

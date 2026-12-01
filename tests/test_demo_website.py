"""Tests for the website's demo page, its transcripts, and the embedded console.

The demo page makes a factual claim — that its transcripts are real output and
its review console is the real artifact. These tests keep that claim true: the
committed JSON must match the captures it was built from, every workflow must
have a transcript, and the console must be self-contained (no network calls) with
its quiz answers intact.
"""

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
DEMO = REPO / "examples" / "demo"
CAPTURES = DEMO / "captures"
BUILDER = DEMO / "build_transcripts.py"
SITE = REPO / "website"
SITE_ORIGIN = "https://valor.yihanzhu.com"  # the one canonical host for every self-URL
TRANSCRIPTS = SITE / "demo" / "transcripts.json"
CONSOLE = SITE / "demo" / "pr-console.html"
PAGE = SITE / "demo.html"

COMMAND_STEMS = sorted(p.stem for p in (REPO / "commands").glob("*.md"))


@pytest.fixture(scope="module")
def transcripts():
    return json.loads(TRANSCRIPTS.read_text())


# --- transcripts <-> captures --------------------------------------------


def test_transcripts_are_in_sync_with_the_captures():
    """The committed JSON must be exactly what the builder produces, so a hand
    edit to the page's content can't drift from the recorded captures.
    `--check` compares without writing, so the test never dirties the tree."""
    proc = subprocess.run(
        [sys.executable, str(BUILDER), "--check"],
        capture_output=True, text=True, cwd=REPO,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


@pytest.mark.parametrize("stem", COMMAND_STEMS)
def test_every_command_has_a_transcript(stem, transcripts):
    commands = {e["command"] for e in transcripts["entries"]}
    assert f"/valor-{stem}" in commands, (
        f"no demo transcript for /valor-{stem} — the demo page claims to cover "
        "every workflow"
    )


def test_ambient_coaching_has_a_transcript(transcripts):
    """The always-on layer is the differentiator; it needs its own beat."""
    assert any(e["id"] == "ambient" for e in transcripts["entries"])


def test_transcript_entries_are_well_formed(transcripts):
    acts = set(transcripts["acts"])
    seen = set()
    for entry in transcripts["entries"]:
        for field in ("id", "command", "phrase", "label", "act", "blurb", "output"):
            assert entry.get(field), f"{entry.get('id')}: empty {field}"
        assert entry["act"] in acts, f"{entry['id']}: act not in {acts}"
        assert entry["id"] not in seen, f"duplicate id {entry['id']}"
        seen.add(entry["id"])
        assert len(entry["output"].splitlines()) >= 10, (
            f"{entry['id']}: transcript is too short to show anything"
        )


def test_transcripts_carry_no_unresolved_date_tokens(transcripts):
    for entry in transcripts["entries"]:
        assert "{{" not in entry["output"], f"{entry['id']} has an unrendered token"


def test_transcripts_carry_no_global_version_stamp(transcripts):
    """A single valor_version stamped at build time claimed current output for
    recordings that predate it. Provenance is per capture (captured_with)."""
    assert "valor_version" not in transcripts


def test_every_capture_records_what_it_was_made_with(transcripts):
    import re

    for entry in transcripts["entries"]:
        cw = entry.get("captured_with")
        assert cw, f"{entry['id']}: no captured_with in the capture's front matter"
        assert re.fullmatch(r"\d+\.\d+\.\d+", cw["version"]) and re.fullmatch(r"[0-9a-f]{8}", cw["hash"])


def test_stale_captures_are_reported_but_never_fail_the_build(transcripts, capsys):
    import importlib.util

    spec = importlib.util.spec_from_file_location("bt", REPO / "examples" / "demo" / "build_transcripts.py")
    bt = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bt)
    entries = [dict(e, captured_with={"version": "0.0.1", "hash": "deadbeef"}) for e in transcripts["entries"]]
    stale = bt.stale_captures(entries)
    assert len(stale) == len(entries) and "deadbeef" in stale[0]
    current = [dict(e, captured_with={"version": "9.9.9", "hash": bt.content_hash(e["command"])})
               for e in transcripts["entries"]]
    assert bt.stale_captures(current) == []


def _builder(name):
    import importlib.util

    spec = importlib.util.spec_from_file_location(name, REPO / "examples" / "demo" / "build_transcripts.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _run_builder(monkeypatch, bt, *args):
    monkeypatch.setattr(sys, "argv", ["build_transcripts.py", *args])
    return bt.main()


def test_landing_excerpt_is_generated_from_a_capture_and_check_covers_it(tmp_path, monkeypatch, capsys):
    bt = _builder("bt_sync")
    assert _run_builder(monkeypatch, bt, "--check") == 0
    # a hand edit of the generated excerpt makes --check fail (and the JSON alone does not hide it)
    page = tmp_path / "index.html"
    page.write_text((SITE / "index.html").read_text().replace("Priorities</h4>", "Suggested priorities</h4>", 1))
    monkeypatch.setattr(bt, "INDEX", page)
    capsys.readouterr()
    assert _run_builder(monkeypatch, bt, "--check") == 1
    assert "excerpt" in capsys.readouterr().out


def test_the_cli_prints_the_stale_report_and_still_exits_zero(monkeypatch, capsys):
    bt = _builder("bt_stale")
    monkeypatch.setattr(bt, "stale_captures", lambda entries: ["briefing (recorded with 0.0.1 deadbeef)"])
    assert _run_builder(monkeypatch, bt, "--check") == 0
    out = capsys.readouterr().out
    assert "stale captures" in out and "briefing (recorded with 0.0.1 deadbeef)" in out


def test_an_excerpt_line_that_is_not_in_its_capture_fails_the_build():
    bt = _builder("bt2")
    entries = [{"id": "briefing", "command": "/valor-briefing",
                "output": "### Priorities\n1. A real #check_out line\n### Schedule\n- 10:30 *(deep)*"}]

    def spec(blocks):
        return {"capture": "briefing", "blocks": blocks, "footnote": "f"}

    ok = bt.render_excerpt("x", spec([("Priorities", "list", ["A real #check_out line"])]), entries)
    assert "A real #check_out line" in ok  # literal underscores survive
    for bad in (
        [("Priorities", "list", ["A made-up line"])],
        [("Priorities", "list", ["A real #checkout line"])],      # one character off
        [("Calendar", "list", ["A real #check_out line"])],       # heading the capture does not have
        [("Schedule", "list", ["10:30 (deep)"])],                  # emphasis marks must match too
    ):
        with pytest.raises(SystemExit):
            bt.render_excerpt("x", spec(bad), entries)
    assert "<li>10:30 (deep)</li>" in bt.render_excerpt("x", spec([("Schedule", "list", ["10:30 *(deep)*"])]), entries)


def test_the_excerpt_markers_must_be_exactly_one_pair_in_order():
    bt = _builder("bt3")
    page = (SITE / "index.html").read_text()
    data = bt.build()["entries"]
    start = "<!-- excerpt:hero-briefing:start"
    end = "<!-- excerpt:hero-briefing:end -->"
    assert bt.apply_excerpts(page, data) == page  # the committed page is in sync
    for broken in (page + "\n" + page[page.index(start):page.index(end) + len(end)],   # a second pair
                   page.replace(start, "<!-- nothing:start", 1),                         # no start
                   page.replace(end, "", 1)):                                            # no end
        with pytest.raises(SystemExit):
            bt.apply_excerpts(broken, data)


def test_content_hash_ignores_line_endings(tmp_path, monkeypatch):
    bt = _builder("bt4")
    base = bt.content_hash("/valor-briefing")
    fake = tmp_path / "repo"
    (fake / "commands").mkdir(parents=True)
    (fake / "rules").mkdir()
    def crlf(path):
        return path.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")

    (fake / "commands" / "briefing.md").write_bytes(crlf(REPO / "commands" / "briefing.md"))
    (fake / "rules" / "valor-agent.md").write_bytes(crlf(REPO / "rules" / "valor-agent.md"))
    monkeypatch.setattr(bt, "REPO", fake)
    assert bt.content_hash("/valor-briefing") == base


def test_a_capture_without_provenance_fails_the_build(tmp_path):
    bt = _builder("bt5")
    f = tmp_path / "99-x.md"
    f.write_text("id: x\ncommand: /valor-x\nphrase: p\nlabel: l\nact: A day\nblurb: b\n---\nsome output\n")
    with pytest.raises(SystemExit):
        bt.parse(f)
    f.write_text(f.read_text().replace("blurb: b", "blurb: b\ncaptured_with: 0.1.0 abcd1234"))
    assert bt.parse(f)["captured_with"] == {"version": "0.1.0", "hash": "abcd1234"}


# --- the page ------------------------------------------------------------


def test_page_discloses_that_transcripts_are_recordings():
    """The page must not imply a live agent is answering."""
    text = PAGE.read_text()
    assert "session is recorded" in text
    assert "seeded profile" in text
    assert "no backend" in text
    assert "Recorded session" in text, "the thread itself should say so, not only the dialog"


def test_page_is_an_interactive_session_not_a_menu():
    """The session shape is the point: an input you can type into, suggestions
    that change as it advances, and somewhere to start over."""
    text = PAGE.read_text()
    assert 'id="input"' in text and "<form" in text
    assert 'id="chips"' in text
    assert 'id="thread"' in text
    assert 'id="restart"' in text


def test_demo_page_is_one_immersive_screen():
    """The demo fills the viewport and never scrolls the document — only the
    thread scrolls. A page that grows is what this replaced."""
    text = PAGE.read_text()
    shell = re.search(r"html,\s*body\s*\{(.*?)\}", text, re.S)
    assert shell, "no html/body shell rule"
    assert "height: 100%" in shell.group(1)
    assert "overflow: hidden" in shell.group(1)

    thread_css = re.search(r"\.thread\s*\{(.*?)\}", text, re.S)
    assert thread_css, "no .thread rule on the page"
    assert "overflow-y: auto" in thread_css.group(1)
    assert "min-height: 0" in thread_css.group(1), (
        "a flex child needs min-height:0 or it refuses to shrink and the page grows"
    )
    assert "thread.scrollTop = thread.scrollHeight" in text
    assert "scrollIntoView" not in text, (
        "scrollIntoView moves the page; inside a fixed chat box, set scrollTop instead"
    )


def test_demo_page_keeps_its_prose_short():
    """The demo is for playing with, not reading: the long-form explanation lives
    in a dialog, and the page body stays lean."""
    text = PAGE.read_text()
    assert "<dialog" in text, "the explanation should live in an About dialog"
    body = text.split("<body>", 1)[1].split("<script>", 1)[0]
    body = re.sub(r"<dialog[\s\S]*?</dialog>", "", body)
    words = len(re.sub(r"<[^>]+>", " ", body).split())
    assert words < 120, f"the demo screen carries {words} words of copy; keep it under 120"


def test_console_is_a_view_not_a_section_below():
    """One screen: the console is a switchable view, loaded on demand."""
    text = PAGE.read_text()
    assert 'id="view-console"' in text and 'id="panel-console"' in text
    assert "data-src" in text, "the console iframe should load lazily, on first view"


def test_page_answers_honestly_when_it_has_no_recording():
    """Typing something unrecorded must say so, not improvise."""
    text = PAGE.read_text()
    assert "function sayUnknown" in text
    assert "only have the replies that were captured" in text


def test_page_script_is_scoped():
    """A top-level `function scrollTo(...)` in a classic script replaces
    window.scrollTo — that shipped once and broke every reply. The script must
    stay inside an IIFE so nothing reaches the global object."""
    script = re.search(r"<script>(.*?)</script>", PAGE.read_text(), re.S)
    assert script, "the page lost its script"
    body = script.group(1).strip()
    body = re.sub(r"^/\*.*?\*/\s*", "", body, flags=re.S)  # drop the leading comment
    assert body.startswith("(function"), (
        "the page script must be wrapped in an IIFE (see scripts/check_demo_page.mjs)"
    )
    assert body.rstrip().endswith("})();")


def test_demo_page_harness_exists_and_runs_in_ci():
    """The page's behaviour is checked by driving it in a fake DOM; keep that
    wired into CI, since a unit check on the renderer alone missed the bug."""
    harness = REPO / "scripts" / "check_demo_page.mjs"
    assert harness.exists()
    workflow = (REPO / ".github" / "workflows" / "tests.yml").read_text()
    assert "scripts/verify.sh" in workflow
    verify = (REPO / "scripts" / "verify.sh").read_text()
    assert "node scripts/check_demo_page.mjs" in verify


def test_session_graph_is_navigable(transcripts):
    """Every entry needs a next move, the starts must exist, and nothing may be
    unreachable — otherwise a transcript is dead weight nobody can open."""
    ids = {e["id"] for e in transcripts["entries"]}
    assert transcripts["start"], "no opening suggestions"
    assert set(transcripts["start"]) <= ids

    for entry in transcripts["entries"]:
        assert isinstance(entry["tools"], list)
        assert entry["suggests"], f"{entry['id']} is a dead end"
        assert set(entry["suggests"]) <= ids, f"{entry['id']} suggests unknown ids"

    reachable = set(transcripts["start"])
    frontier = list(reachable)
    by_id = {e["id"]: e for e in transcripts["entries"]}
    while frontier:
        for nxt in by_id[frontier.pop()]["suggests"]:
            if nxt not in reachable:
                reachable.add(nxt)
                frontier.append(nxt)
    assert reachable == ids, f"unreachable transcripts: {sorted(ids - reachable)}"


def test_fixture_tool_chips_are_labelled_as_fixtures(transcripts):
    """Where a transcript's data came from the demo profile rather than a live
    integration, the page shows that instead of implying a real API call."""
    tools = [t for e in transcripts["entries"] for t in e["tools"]]
    assert any(t.startswith("fixture:") for t in tools)
    for tool in tools:
        assert not tool.startswith("gh "), (
            f"{tool!r} implies a live GitHub call; the captures read fixtures"
        )


def test_page_loads_the_transcripts_and_the_console():
    text = PAGE.read_text()
    assert "./demo/transcripts.json" in text
    assert "./demo/pr-console.html" in text


def test_page_is_reachable_from_the_landing_page():
    index = (SITE / "index.html").read_text()
    assert "./demo.html" in index, "the landing page never links to the demo"


def test_landing_page_is_a_straightforward_product_page():
    """One install card, one path to the demo, and no duplicate CTAs — the
    clutter this replaced was three install blocks and six stacked bands."""
    index = (SITE / "index.html").read_text()
    assert index.count("data-copy-install") == 2, (
        "expected exactly one install card (a source + its copy button)"
    )
    for anchor in ("#does", "#install", "./demo.html"):
        assert anchor in index, f"the landing nav lost {anchor}"
    sections = re.findall(r'<section class="[^"]*band', index)
    assert len(sections) <= 4, f"{len(sections)} bands on the landing page; keep it tight"
    assert "oss-card" not in index, "the GitHub vanity-stat cards should be gone"


def test_landing_page_no_longer_claims_invented_tickets():
    """The old mocks used AUTH-### tickets that never existed in any profile.
    Everything shown now comes from the demo profile's fixtures."""
    index = (SITE / "index.html").read_text()
    assert "AUTH-412" not in index and "AUTH-418" not in index


def test_sitemap_lists_the_demo_page():
    assert f"{SITE_ORIGIN}/demo" in (SITE / "sitemap.xml").read_text()


def test_every_absolute_self_url_uses_the_site_origin():
    """The site's canonical host is one value. A hand-typed URL on another host
    (a parked domain, an old name, a lookalike) must fail here, not ship."""
    import re
    from html.parser import HTMLParser

    class Tags(HTMLParser):
        def __init__(self):
            super().__init__()
            self.tags = []

        def handle_starttag(self, tag, attrs):
            self.tags.append((tag, dict(attrs)))

    def find(tags, tag, **want):
        return [
            a for t, a in tags
            if t == tag and all(a.get(k) == v for k, v in want.items())
        ]

    for name, page in (("index.html", ""), ("demo.html", "demo")):
        p = Tags()
        p.feed((SITE / name).read_text())
        expect = f"{SITE_ORIGIN}/{page}"
        canon = find(p.tags, "link", rel="canonical")
        assert len(canon) == 1 and canon[0].get("href") == expect, (name, canon)
        og = find(p.tags, "meta", property="og:url")
        assert len(og) == 1 and og[0].get("content") == expect, (name, og)
        for attr, key in (("property", "og:image"), ("name", "twitter:image")):
            m = find(p.tags, "meta", **{attr: key})
            assert len(m) == 1 and m[0].get("content") == f"{SITE_ORIGIN}/og.svg", (name, key, m)

    locs = set(re.findall(r"<loc>([^<]+)</loc>", (SITE / "sitemap.xml").read_text()))
    assert locs == {f"{SITE_ORIGIN}/", f"{SITE_ORIGIN}/demo"}, locs
    assert (SITE / "robots.txt").read_text().count("Sitemap:") == 1
    assert f"Sitemap: {SITE_ORIGIN}/sitemap.xml" in (SITE / "robots.txt").read_text()
    readme = (REPO / "README.md").read_text()
    assert f"]({SITE_ORIGIN}/demo)" in readme
    assert "valor.sh" not in readme


# --- claim accuracy ------------------------------------------------------
#
# The site makes factual claims about the product. These keep each one tied to
# the thing that makes it true, so a claim can't outlive the behaviour.


def test_site_install_command_matches_the_readme():
    site = re.search(r"data-install-source>([^<]+)<", (SITE / "index.html").read_text())
    assert site, "the landing page lost its install command"
    command = site.group(1).replace("&amp;", "&")
    assert command in (REPO / "README.md").read_text().replace("&amp;", "&"), (
        f"the site's install command is not the documented one: {command}"
    )


def test_every_phrase_the_site_suggests_is_a_real_trigger():
    """The landing page tells you what to say. Each phrase must appear in the
    always-injected agent rule, or the site is teaching a command that isn't."""
    rule = (REPO / "rules" / "valor-agent.md").read_text()
    index = (SITE / "index.html").read_text()
    phrases = re.findall(r'<span class="rail-phrase-pill">([^<]+)</span>', index)
    assert len(phrases) >= 5, "expected the site to suggest several phrases"
    for phrase in phrases:
        stem = phrase.split("#")[0].split("for ")[0].strip()
        assert stem in rule, f'the site suggests "{phrase}" but the agent rule has no such trigger'


def test_site_makes_no_absolutist_privacy_claim():
    """PRIVACY.md opens by saying local-first is *not* "nothing ever leaves your
    machine". The site must not contradict its own trust document."""
    for page in ("index.html", "demo.html"):
        text = (SITE / page).read_text()
        for phrase in ("Nothing leaves your machine", "nothing ever leaves", "100% local data"):
            assert phrase not in text, f"{page} claims {phrase!r}, which PRIVACY.md disclaims"


def test_site_claims_no_undocumented_platform():
    """Windows/WSL support is claimed nowhere in the installer or docs, so the
    site shouldn't be the only place it appears."""
    index = (SITE / "index.html").read_text()
    documented = (REPO / "install.sh").read_text() + (REPO / "README.md").read_text()
    if "Windows" in index:
        assert "Windows" in documented, "the site claims Windows support that nothing documents"


# --- the embedded console ------------------------------------------------


def test_console_is_self_contained():
    """It ships as a page on the site, so it must not reach the network. (An
    `xmlns` is an identifier, not a fetch, so only loading attributes count.)"""
    html = CONSOLE.read_text()
    for pattern in ("fetch(", "XMLHttpRequest", "WebSocket", "<script src", "<link rel"):
        assert pattern not in html, f"console reaches outside itself: {pattern!r}"
    remote = [
        url for url in re.findall(r'(?:src|xlink:href)\s*=\s*"([^"]+)"', html)
        if url.startswith(("http://", "https://", "//"))
    ]
    assert not remote, f"console loads remote resources: {remote}"


def test_console_declares_utf8():
    """The shipped copy must carry the charset too — it's served as a page and
    also opened as a local file, where no header supplies one."""
    assert '<meta charset="utf-8">' in CONSOLE.read_text()[:1024].lower()


def test_console_header_names_the_demo_pr():
    html = CONSOLE.read_text()
    assert 'id="prtitle">PR #418' in html
    assert "<title>PR #418" in html


def test_console_has_scenes_and_a_verified_quiz():
    html = CONSOLE.read_text()
    for key, opener in (("SCENES", "{"), ("QUIZ", "[")):
        assert f"/*__{key}__*/" not in html, f"{key} was never injected"
    match = re.search(r"const QUIZ = (\[.*?\]);\n", html, re.S)
    assert match, "could not find the injected quiz"
    quiz = json.loads(match.group(1))
    assert len(quiz) >= 5, "too few questions to gate an approval on"
    for question in quiz:
        assert len(question["options"]) == 4
        assert 0 <= question["answer_index"] < 4
        assert question["explanation"].strip()


def test_console_inlines_the_real_diffs_but_not_the_tests():
    """Components point at production files; the test file is excluded from the
    diagram by design."""
    html = CONSOLE.read_text()
    match = re.search(r"const DIFFS = (\{.*?\});\n", html, re.S)
    assert match, "could not find the injected diffs"
    diffs = json.loads(match.group(1))
    assert "net/transport.py" in diffs and "api/payments_client.py" in diffs
    assert not any("tests/" in path for path in diffs)


def test_console_code_nodes_anchor_into_their_diff():
    """Each L4 jump must find its line in the inlined diff, or the deepest zoom
    level lands on nothing."""
    html = CONSOLE.read_text()
    scenes = json.loads(re.search(r"const SCENES = (\{.*?\});\n", html, re.S).group(1))
    diffs = json.loads(re.search(r"const DIFFS = (\{.*?\});\n", html, re.S).group(1))
    misses = [
        node["anchor"]
        for scene in scenes.values()
        for node in scene["nodes"]
        if node.get("code") and node["file"] in diffs
        and node["anchor"] not in diffs[node["file"]]
    ]
    assert not misses, f"anchors not present in their diff: {misses}"


def test_the_landing_excerpt_shows_the_captures_whole_confirmation_line_and_no_provenance():
    import html as htmllib
    import re

    page = (SITE / "index.html").read_text()
    block = page.split("excerpt:hero-briefing:start", 1)[1].split("excerpt:hero-briefing:end", 1)[0]
    capture = (REPO / "examples" / "demo" / "captures" / "01-briefing.md").read_text()
    line = next(ln for ln in capture.splitlines() if ln.startswith("**Needs confirmation:**"))
    paragraph = next(p for p in re.findall(r"<p>(.*?)</p>", block, re.S) if "<strong>Needs confirmation:" in p)
    visible = htmllib.unescape(re.sub(r"<[^>]+>", "", paragraph))
    expected = re.sub(r"(\*{1,2})(\S(?:.*?\S)?)\1", r"\2", line)  # emphasis marks only
    assert visible == expected  # the whole line, label and sentence
    footnote = re.search(r'<p class="footnote">(.*?)</p>', block, re.S).group(1)
    assert footnote == "Recorded output from the demo profile."  # no version or date on the page


def test_an_excerpt_line_with_a_code_span_is_refused_and_the_start_marker_needs_a_boundary():
    bt = _builder("bt6")
    entries = [{"id": "c", "command": "/valor-x",
                "output": "### Files\n- touches `src/*.py` and `tests/*.py` *(both)*"}]
    spec = {"capture": "c", "blocks": [("Files", "list", ["touches `src/*.py` and `tests/*.py` *(both)*"])],
            "footnote": "f"}
    with pytest.raises(SystemExit, match="code span"):
        bt.render_excerpt("x", spec, entries)
    spec_line = {"capture": "c", "blocks": [("", "line", ["**A:** `x`"])], "footnote": "f"}
    with pytest.raises(SystemExit):
        bt.render_excerpt("x", spec_line, entries)
    page = (SITE / "index.html").read_text().replace("excerpt:hero-briefing:start", "excerpt:hero-briefing:started", 1)
    with pytest.raises(SystemExit):
        bt.apply_excerpts(page, bt.build()["entries"])

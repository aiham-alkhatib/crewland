"""The replay page in site/: what it must never carry or do.

It is a public static page that draws model output, so: no call to any /api/ endpoint, no HTML
built from strings (all text goes in through textContent), no absolute machine path, no address
off this server, and every sprite it names exists, is WebP, and is one the art script makes.
"""
from __future__ import annotations

import importlib.util
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "site"
TEXT = {".html", ".js", ".css", ".json", ".md", ".py"}
CODE = {".html", ".js", ".css"}

sys.path.insert(0, str(ROOT / "tests"))
from test_public_clean import comments  # noqa: E402

#: Writing HTML from a string, which would parse model output as markup.
HTML_SINKS = re.compile(r"\b(?:innerHTML|outerHTML|insertAdjacentHTML|createContextualFragment)\b|document\.write")
ABSOLUTE = re.compile(r"(?<![A-Za-z])[A-Za-z]:[\\/]|/Users/|/home/|\\\\[A-Za-z]")
URL = re.compile(r"\b(?:https?|wss?|ftp)://[^\s\"'`)<>]*")
#: The SVG namespace is a name, not an address; it is never fetched.
NAMESPACES = {"http://www.w3.org/2000/svg"}
LOOPBACK = re.compile(r"^http://(?:127\.0\.0\.1|localhost)(?::\d+)?(?:/|$)")
ART_REF = re.compile(r"""['"`](art/[^'"`\s]+)['"`]""")
IMAGE_EXT = re.compile(r"""['"`(][^'"`()\s]*\.(?:png|jpe?g|gif|bmp|svg)['"`)]""", re.I)
ARABIC = re.compile(r"[\u0600-\u06ff]")


def files(suffixes=TEXT):
    return sorted(p for p in SITE.rglob("*") if p.is_file() and p.suffix in suffixes and "__pycache__" not in p.parts)


def read(p: Path) -> str:
    return p.read_text(encoding="utf-8")


def art_script():
    spec = importlib.util.spec_from_file_location("make_art", SITE / "tools" / "make_art.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class SiteIsSafe(unittest.TestCase):
    def test_the_site_exists(self) -> None:
        self.assertTrue((SITE / "index.html").is_file())
        self.assertGreater(len(files()), 10)

    def test_no_api_call(self) -> None:
        hits = [f"{p.relative_to(ROOT)}:{n}" for p in files() for n, line in enumerate(read(p).split("\n"), 1) if "/api/" in line]
        self.assertFalse(hits, "a path to /api/ stands at: " + ", ".join(hits))

    def test_no_html_from_strings(self) -> None:
        hits = [f"{p.relative_to(ROOT)}:{n}" for p in files(CODE) for n, line in enumerate(read(p).split("\n"), 1) if HTML_SINKS.search(line)]
        self.assertFalse(hits, "markup written from a string at: " + ", ".join(hits))

    def test_no_absolute_path(self) -> None:
        hits = [f"{p.relative_to(ROOT)}:{n}" for p in files() for n, line in enumerate(read(p).split("\n"), 1) if ABSOLUTE.search(line)]
        self.assertFalse(hits, "an absolute path stands at: " + ", ".join(hits))

    def test_no_address_off_this_server(self) -> None:
        hits = []
        for p in files():
            for n, line in enumerate(read(p).split("\n"), 1):
                for m in URL.finditer(line):
                    url = m.group().rstrip(".,;")
                    if url in NAMESPACES or (p.suffix == ".md" and LOOPBACK.match(url)):
                        continue
                    hits.append(f"{p.relative_to(ROOT)}:{n} {url}")
        self.assertFalse(hits, "an outside address: " + ", ".join(hits))
        for p in files(CODE):
            text = read(p)
            self.assertNotRegex(text, r"@import|src\s*=\s*[\"']//|href\s*=\s*[\"']//", p.name)

    def test_the_page_locks_its_own_requests(self) -> None:
        page = read(SITE / "index.html")
        self.assertRegex(page, r"Content-Security-Policy[^>]*connect-src 'self'")
        self.assertNotIn("unsafe-inline", page)
        self.assertNotRegex(page, r"\sstyle=|\son[a-z]+=", "inline style or handler breaks the policy")
        for src in re.findall(r"<script[^>]*\bsrc=\"([^\"]+)\"", page) + re.findall(r"<link[^>]*\bhref=\"([^\"]+)\"", page):
            if src == "data:,":      # the empty icon, so the browser asks for no favicon
                continue
            self.assertTrue((SITE / src).is_file(), src)
        self.assertNotRegex(page, r"<script>(?!\s*</script>)", "inline script")

    def test_every_art_file_is_named_exists_and_is_webp(self) -> None:
        named = set()
        for p in files(CODE):
            text = read(p)
            # brand/ holds the logo: an SVG icon and PNG sizes for browsers that want them.
            other = [m.group() for m in IMAGE_EXT.finditer(text) if not m.group()[1:].startswith("brand/")]
            self.assertFalse(other, f"{p.name} names an image that is not WebP")
            named |= set(ART_REF.findall(text))
        self.assertTrue(named)
        for ref in named:
            self.assertTrue(ref.endswith(".webp"), ref)
            self.assertTrue((SITE / ref).is_file(), "missing art: " + ref)
        on_disk = {p.relative_to(SITE).as_posix() for p in (SITE / "art").rglob("*") if p.is_file()}
        self.assertEqual(on_disk, named, "art on disk and art the page names differ")
        made = {f"art/{entry[0]}/{entry[2]}" for entry in art_script().ART}
        self.assertEqual(made, named, "the art script and the page disagree")

    def test_scripts_the_city_loads_exist(self) -> None:
        for ref in re.findall(r"'(js/city/[\w.-]+\.js)'", read(SITE / "js" / "mermaids.js")):
            self.assertTrue((SITE / ref).is_file(), ref)

    def test_every_member_of_the_team_has_a_place_and_words(self) -> None:
        """Build members stand on the island, design members are mermaids that work in the city."""
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        import run_example
        run_js = read(SITE / "js" / "run.js")
        cast = set(re.findall(r"^\s{4}(\w+): \{ sprite:", run_js, re.M))
        design = dict(re.findall(r"^\s{4}(\w+): \{ mermaid: '(\w+)' \}", run_js, re.M))
        self.assertEqual(design, {"designer": "purple", "illustrator": "pigment", "critic": "navy"})
        for name, (about, _) in run_example.TEAM.items():
            self.assertIn(name, design if about.startswith("Design department") else cast, name)
        city = read(SITE / "js" / "mermaids.js")
        for sheet in ("WORK", "SWIM"):
            line = re.search(rf"const {sheet} = \{{([^}}]*)\}}", city).group(1)
            self.assertEqual(set(re.findall(r"(\w+): 'art/city/", line)), set(design.values()), sheet)
        words = read(SITE / "js" / "i18n.js")
        en, ar = words.split("const ar = {")
        for part in (en, ar):
            for name in run_example.TEAM:
                self.assertRegex(part, rf"\bname_{name}: '", name)
                self.assertRegex(part, rf"\brole_{name}: '", name)
            for mermaid in design.values():
                self.assertRegex(part, rf"\bchar_{mermaid}: '", mermaid)

    def test_comments_are_english(self) -> None:
        hits = []
        for p in files(CODE | {".py"}):
            for start, body in comments(p, read(p)):
                if ARABIC.search(body):
                    hits.append(f"{p.relative_to(ROOT)}:{start}")
        self.assertFalse(hits, "a comment not in English at: " + ", ".join(hits))

    def test_text_files_use_lf(self) -> None:
        for p in files():
            self.assertNotIn(b"\r\n", p.read_bytes(), p.name)

    def test_runs_name_logs_inside_the_repository(self) -> None:
        import json
        runs = json.loads(read(SITE / "runs.json"))
        self.assertIn(runs["default"], runs["runs"])
        for run in runs["runs"].values():
            log = (SITE / run["log"]).resolve()
            self.assertTrue(log.is_relative_to(ROOT), run["log"])
            self.assertTrue(log.is_file(), run["log"])


if __name__ == "__main__":
    unittest.main()

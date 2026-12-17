"""Tests for the PDF book builder (scripts/build-pdf.py)."""

import base64
import importlib.util
import re
import shutil
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "build-pdf.py"

# Smallest possible valid PNG, enough for path assertions in these tests.
PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def _load_builder():
    spec = importlib.util.spec_from_file_location("build_pdf", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    # dataclasses need the module registered before execution.
    sys.modules["build_pdf"] = module
    spec.loader.exec_module(module)
    return module


build_pdf = _load_builder()


@pytest.fixture(autouse=True)
def no_mermaid_rendering(monkeypatch):
    """Diagram rendering shells out to a browser; tests never need it."""
    monkeypatch.setattr(build_pdf, "ALLOW_MERMAID", False)


@pytest.fixture(scope="module")
def navigation_pages():
    docs = build_pdf.load_docs(REPO_ROOT / "docs.json")
    return build_pdf.collect_pages(docs["navigation"])


@pytest.fixture
def page(tmp_path):
    """Write an MDX page into a throwaway repository and return its PageRef."""

    def _page(body: str, files: dict[str, bytes] | None = None):
        page_dir = tmp_path / "docs"
        page_dir.mkdir(parents=True, exist_ok=True)
        (page_dir / "page.mdx").write_text(body, encoding="utf-8")
        for name, data in (files or {}).items():
            target = tmp_path / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        return tmp_path, build_pdf.PageRef("docs/page", "Test", ())

    return _page


def render(page_factory, body: str, files: dict[str, bytes] | None = None) -> str:
    root, ref = page_factory(body, files)
    return build_pdf.render_page(root, ref, 1)[1]


class TestFrontmatter:
    def test_title_and_description(self, page):
        body = render(page, "---\ntitle: Demo Page\ndescription: A demo\n---\n\nBody text.\n")
        assert body.startswith("## Demo Page")
        assert "*A demo*" in body
        assert "title:" not in body

    def test_page_without_description(self, page):
        body = render(page, "---\ntitle: Bare\n---\n\nBody text.\n")
        assert body.startswith("## Bare")
        assert "Body text." in body


class TestCallouts:
    def test_note_becomes_callout_div(self, page):
        body = render(page, "<Note>Read this</Note>\n")
        assert "::: {.callout .note}" in body
        assert "**Note:** Read this" in body

    def test_warning_becomes_callout_div(self, page):
        body = render(page, "<Warning>Careful</Warning>\n")
        assert "::: {.callout .warning}" in body
        assert "**Warning:** Careful" in body

    def test_tip_inside_text(self, page):
        body = render(page, "Intro paragraph.\n\n<Tip>Pro tip</Tip>\n")
        assert "Intro paragraph." in body
        assert "::: {.callout .tip}" in body

    def test_nested_callouts_stay_balanced(self, page):
        body = render(page, "<Note>Outer <Warning>Inner</Warning> end</Note>\n")
        assert body.count(":::") % 2 == 0


class TestComponents:
    def test_tabs_become_fenced_divs(self, page):
        body = render(
            page,
            '<Tabs>\n<Tab title="Alpha">alpha body</Tab>\n'
            '<Tab title="Beta">beta body</Tab>\n</Tabs>\n',
        )
        assert body.count("::: {.tab}") == 2
        assert "**Alpha**" in body and "alpha body" in body
        assert "**Beta**" in body and "beta body" in body
        assert body.count(":::") % 2 == 0

    def test_accordion_title_is_rendered(self, page):
        body = render(page, '<Accordion title="More info">hidden</Accordion>\n')
        assert "::: {.accordion}" in body
        assert "**More info**" in body
        assert "hidden" in body

    def test_steps_are_numbered(self, page):
        body = render(
            page,
            "<Steps>\n<Step title=\"First\">one</Step>\n"
            "<Step title=\"Second\">two</Step>\n</Steps>\n",
        )
        assert "**Step 1: First**" in body
        assert "**Step 2: Second**" in body

    def test_tree_becomes_ascii_tree(self, page):
        body = render(
            page,
            '<Tree>\n<Tree.Folder name="src">\n<Tree.File name="main.py" />\n'
            "</Tree.Folder>\n</Tree>\n",
        )
        assert "```text" in body
        assert "src/" in body
        assert "  main.py" in body

    def test_mermaid_keeps_source_without_renderer(self, page):
        body = render(page, "```mermaid\nflowchart LR\n  A --> B\n```\n")
        assert "```{.mermaid}" in body
        assert "A --> B" in body

    def test_mermaid_uses_rendered_diagram(self, page, monkeypatch, tmp_path):
        diagram = tmp_path / "diagram.png"
        diagram.write_bytes(b"png")
        monkeypatch.setattr(build_pdf, "render_mermaid", lambda source: diagram)
        body = render(page, "```mermaid\nflowchart LR\n  A --> B\n```\n")
        assert f"![Diagram]({diagram})" in body
        assert "A --> B" not in body

    def test_long_code_lines_are_wrapped(self, page):
        body = render(page, "```python\n" + "x = '" + "a" * 120 + "'\n```\n")
        code_lines = [
            line
            for line in body.split("```")[1].split("\n")
            if line and not line.startswith("{")
        ]
        assert len(code_lines) > 1
        assert all(len(line) <= build_pdf.CODE_WRAP_WIDTH for line in code_lines)
        assert "".join(code_lines).count("a") == 120

    def test_heading_numbers_are_stripped(self, page):
        body = render(page, "## 1. Access the Dashboard\n\nText.\n")
        assert "### Access the Dashboard" in body

    def test_indented_component_content_is_dedented(self, page):
        body = render(
            page,
            '<Tabs>\n  <Tab title="Script">\n    Intro line.\n\n'
            "    - one\n    - two\n  </Tab>\n</Tabs>\n",
        )
        assert "    Intro line." not in body
        assert "\nIntro line." in body
        assert "\n- one" in body

    def test_indented_code_block_is_dedented(self, page):
        body = render(
            page,
            '<Tab title="X">\n    ```python\n    print(1)\n'
            "        deeper = 2\n    ```\n</Tab>\n",
        )
        assert "```{.python}\nprint(1)\n    deeper = 2\n```" in body

    def test_card_titles_render(self, page):
        body = render(page, '<CardGroup>\n<Card title="First card">text</Card>\n</CardGroup>\n')
        assert "**First card**" in body

    def test_jsx_comments_are_dropped(self, page):
        body = render(page, "Before\n\n{/* a comment */}\n\nAfter\n")
        assert "a comment" not in body
        assert "Before" in body and "After" in body

    def test_imports_are_removed(self, page):
        body = render(
            page,
            'import { Thing } from "/snippets/thing.jsx";\n\nBody text.\n',
        )
        assert "import" not in body
        assert "Body text." in body


class TestImages:
    def test_markdown_image_resolves_locally(self, page):
        body = render(
            page,
            "![Diagram](/images/diagram.png)\n",
            files={"images/diagram.png": PNG_BYTES},
        )
        assert "![Diagram](" in body
        assert "images/diagram.png)" in body

    def test_img_component_resolves_locally(self, page):
        body = render(
            page,
            '<img src="/images/shot.png" alt="Shot" />\n',
            files={"images/shot.png": PNG_BYTES},
        )
        assert "![Shot](" in body
        assert "images/shot.png)" in body

    def test_missing_image_becomes_placeholder(self, page):
        body = render(page, "![Gone](/images/gone.png)\n")
        assert "*[Gone]*" in body

    def test_unsupported_format_becomes_placeholder(self, page):
        body = render(page, "![Anim](/images/anim.gif)\n")
        assert "*[Anim]*" in body


class TestCodeAndInline:
    def test_fence_attributes_are_normalized(self, page):
        body = render(
            page,
            '```python title="example.py" icon="python" expandable\nprint("hi")\n```\n',
        )
        assert "```{.python}" in body
        assert 'print("hi")' in body
        assert "title=" not in body.split("print")[0].split("```")[-2]

    def test_code_block_content_is_preserved(self, page):
        code = "def f():\n    return '::: {.callout .note}'\n"
        body = render(page, f"```python\n{code}```\n")
        assert "::: {.callout .note}" in body
        assert "def f():" in body

    def test_template_variables_are_not_math(self, page):
        body = render(page, "Set ${PLUGIN_ROOT} before running.\n")
        assert r"\${PLUGIN_ROOT}" in body

    def test_inline_code_is_untouched(self, page):
        body = render(page, "Use `${VAR}` literally.\n")
        assert "`${VAR}`" in body

    def test_internal_links_are_unwrapped(self, page):
        body = render(page, "See [the guide](/sdk/guides/custom-tools) for details.\n")
        assert "the guide" in body
        assert "/sdk/guides/custom-tools" not in body

    def test_external_links_are_kept(self, page):
        body = render(page, "See [GitHub](https://github.com/OpenHands) for details.\n")
        assert "https://github.com/OpenHands" in body


class TestRepositoryPages:
    def test_every_navigation_page_resolves(self, navigation_pages):
        assert navigation_pages
        missing = [
            page.path
            for page in navigation_pages
            if build_pdf.resolve_page(REPO_ROOT, page.path) is None
        ]
        assert missing == []

    def test_navigation_covers_every_tab(self, navigation_pages):
        docs = build_pdf.load_docs(REPO_ROOT / "docs.json")
        expected = [name for name, _, _ in build_pdf.iter_tabs(docs["navigation"])]
        actual = list(dict.fromkeys(page.tab for page in navigation_pages))
        assert actual == expected

    def test_pages_convert_with_balanced_divs(self, navigation_pages):
        unbalanced = []
        for page in navigation_pages:
            _, body = build_pdf.render_page(REPO_ROOT, page, 2)
            if body.count(":::") % 2:
                unbalanced.append(page.path)
        assert unbalanced == []

    def test_pages_have_no_leftover_jsx(self, navigation_pages):
        leftovers = {}
        for page in navigation_pages:
            _, body = build_pdf.render_page(REPO_ROOT, page, 2)
            prose = re.sub(r"^(`{3,}).*?^\1", "", body, flags=re.S | re.M)
            prose = re.sub(r"`[^`\n]*`", "", prose)
            prose = re.sub(r"(?m)^(    |\t).*$", "", prose)
            match = re.search(
                r"(</?[A-Z][A-Za-z0-9.]*[^>]*>)|(^\s*import .* from )",
                prose,
                re.M,
            )
            if match:
                leftovers[page.path] = match.group(0)[:60]
        assert leftovers == {}

    def test_pages_do_not_leak_frontmatter(self, navigation_pages):
        for page in navigation_pages:
            _, body = build_pdf.render_page(REPO_ROOT, page, 2)
            assert not body.startswith("---"), page.path


class TestBookAssembly:
    def test_markdown_has_title_page_and_headings(self, navigation_pages):
        pages = navigation_pages[:3]
        markdown = build_pdf.build_markdown(
            pages,
            REPO_ROOT,
            title="Test Book",
            subtitle="A subtitle",
            split_tabs=True,
            toc_depth=2,
        )
        assert markdown.startswith("---\n")
        assert "title: \"Test Book\"" in markdown
        assert "\\maketitle" in markdown
        assert "\\tableofcontents" not in markdown  # provided by the template
        assert "toc: true" in markdown
        for page in pages:
            title, _ = build_pdf.render_page(REPO_ROOT, page, 1)
            assert f"# {title}" in markdown

    def test_combined_book_uses_part_numbering(self, navigation_pages):
        markdown = build_pdf.build_markdown(
            navigation_pages[:3],
            REPO_ROOT,
            title="Combined",
            subtitle="Everything",
            split_tabs=False,
            toc_depth=2,
        )
        assert "toc-depth: 2" in markdown

    def test_cli_check_mode(self):
        assert build_pdf.main(["--check"]) == 0


def test_non_latin_script_names_are_spelled_out():
    assert build_pdf.sanitize_text("| 日本語 | `ja` |") == "| Japanese | `ja` |"
    assert build_pdf.sanitize_text("Українська") == "Ukrainian"


def test_unknown_scripts_fall_back_to_a_placeholder():
    assert build_pdf.sanitize_text("مرحبا") == "?????"


def test_table_column_widths_are_balanced():
    tex = (
        "\\begin{longtable}[]{@{}\n"
        "  >{\\raggedright\\arraybackslash}p{(\\linewidth - 6\\tabcolsep)"
        " * \\real{0.0500}}\n"
        "  >{\\raggedright\\arraybackslash}p{(\\linewidth - 6\\tabcolsep)"
        " * \\real{0.9500}}@{}}\n"
        "\\end{longtable}\n"
    )
    balanced = build_pdf.blend_table_widths(tex)
    widths = [float(value) for value in re.findall(r"\\real\{([0-9.]+)\}", balanced)]
    assert widths[0] > 0.05
    assert widths[1] < 0.95
    assert sum(widths) == pytest.approx(1.0)


def test_tables_without_explicit_widths_are_untouched():
    tex = "\\begin{longtable}[]{@{}lll@{}}\na & b & c \\\\\n\\end{longtable}\n"
    assert build_pdf.blend_table_widths(tex) == tex


@pytest.mark.skipif(
    shutil.which("pandoc") is None or shutil.which("tectonic") is None,
    reason="pandoc and tectonic are required for the PDF smoke test",
)
def test_pdf_smoke_build(tmp_path):
    exit_code = build_pdf.main(
        [
            "--tabs",
            "Home",
            "--output-dir",
            str(tmp_path),
            "--pandoc",
            shutil.which("pandoc"),
            "--pdf-engine",
            shutil.which("tectonic"),
        ]
    )
    assert exit_code == 0
    pdf = tmp_path / "home.pdf"
    assert pdf.is_file()
    assert pdf.read_bytes()[:5] == b"%PDF-"

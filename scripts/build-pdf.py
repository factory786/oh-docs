#!/usr/bin/env python3
"""Build PDF books from this Mintlify documentation site.

The navigation order in ``docs.json`` drives the book structure:

    tab -> group -> page

Each page is converted from Mintlify MDX to Pandoc Markdown (callouts, tabs,
cards, steps, snippets, and code blocks included), then pandoc renders the
book with the Tectonic LaTeX engine.

Examples:
    python scripts/build-pdf.py                     # one combined PDF
    python scripts/build-pdf.py --split-tabs        # one PDF per tab
    python scripts/build-pdf.py --tabs SDK,Cloud    # selected tabs only
    python scripts/build-pdf.py --markdown-only     # skip pandoc
    python scripts/build-pdf.py --check             # validate navigation only
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import date
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT_DIR = REPO_ROOT / "build" / "pdf"
LUA_FILTER = Path(__file__).resolve().parent / "pdf" / "pdf-style.lua"
IMAGE_CACHE_DIR = Path(
    os.environ.get("OH_DOCS_PDF_IMAGE_CACHE", Path.home() / ".cache" / "oh-docs-pdf-images")
)
REMOTE_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".pdf"}
IMAGE_MAGIC = (b"\x89PNG", b"\xff\xd8", b"%PDF")
ALLOW_REMOTE_IMAGES = True
ALLOW_MERMAID = True

CALLOUT_LABELS = {
    "note": "Note",
    "warning": "Warning",
    "tip": "Tip",
    "info": "Info",
    "check": "Check",
    "caution": "Caution",
    "danger": "Danger",
}

# Components that only group other content and carry no text of their own.
CONTAINER_COMPONENTS = {
    "Tabs",
    "AccordionGroup",
    "CardGroup",
    "Columns",
    "Frame",
    "CodeGroup",
    "Steps",
    "TabsGroup",
}

# Lowercase HTML tags that pandoc understands but Mintlify pages use inline.
HTML_INLINE_TAGS = {"br", "img", "a", "kbd", "sub", "sup", "details", "summary"}

UNSUPPORTED_IMAGE_SUFFIXES = (".gif", ".svg", ".webp")

# LaTeX cannot break a highlighted code line, so long lines are wrapped to fit.
CODE_WRAP_WIDTH = 82

BLOCK_TOKEN = "\x00OHBLOCK{}\x00"
CODE_TOKEN = "\x00OHSPAN{}\x00"
BLOCK_TOKEN_RE = re.compile(r"\x00OHBLOCK(\d+)\x00")
INLINE_CODE_TOKEN = "\x00OHINLINE{}\x00"
INLINE_CODE_TOKEN_RE = re.compile(r"\x00OHINLINE(\d+)\x00")

HEADER_INCLUDES = r"""
\usepackage[most]{tcolorbox}
\newtcolorbox{ohnote}{enhanced,breakable,colback=blue!3,colframe=blue!45!black,boxrule=0pt,leftrule=2.5pt,arc=1pt,left=6pt,right=6pt,top=4pt,bottom=4pt}
\newtcolorbox{ohwarning}{enhanced,breakable,colback=orange!5,colframe=orange!75!black,boxrule=0pt,leftrule=2.5pt,arc=1pt,left=6pt,right=6pt,top=4pt,bottom=4pt}
\newtcolorbox{ohtip}{enhanced,breakable,colback=green!3,colframe=green!45!black,boxrule=0pt,leftrule=2.5pt,arc=1pt,left=6pt,right=6pt,top=4pt,bottom=4pt}
\newtcolorbox{ohinfo}{enhanced,breakable,colback=black!2,colframe=black!45,boxrule=0pt,leftrule=2.5pt,arc=1pt,left=6pt,right=6pt,top=4pt,bottom=4pt}
\newtcolorbox{ohcheck}{enhanced,breakable,colback=green!3,colframe=green!45!black,boxrule=0pt,leftrule=2.5pt,arc=1pt,left=6pt,right=6pt,top=4pt,bottom=4pt}
\newtcolorbox{ohcard}{enhanced,breakable,colback=black!2,colframe=black!20,boxrule=0pt,leftrule=2pt,arc=0pt,left=6pt,right=6pt,top=3pt,bottom=3pt}
\usepackage{graphicx}
\usepackage{xcolor}
\usepackage{fancyhdr}
\pagestyle{fancy}
\fancyhf{}
\fancyhead[L]{\small\nouppercase{\leftmark}}
\fancyfoot[C]{\thepage}
\renewcommand{\headrulewidth}{0.4pt}
\usepackage[htt]{hyphenat}
\usepackage{microtype}
\setlength{\tabcolsep}{4pt}
\usepackage{fvextra}
\RecustomVerbatimEnvironment{verbatim}{Verbatim}{breakanywhere,breaklines,fontsize=\small}
\DefineVerbatimEnvironment{Highlighting}{Verbatim}{breakanywhere,breaklines,fontsize=\small,commandchars=\\\{\}}
\DefineVerbatimEnvironment{verbatim}{Verbatim}{breaklines}
\setlength{\emergencystretch}{3em}
\sloppy
\usepackage{etoolbox}
\AtBeginEnvironment{longtable}{\footnotesize}
""".strip()

# Fence info flags used by Mintlify that have no meaning for pandoc.
FENCE_FLAGS = {"expandable", "wrap", "focus", "linenums", "highlight"}
FENCE_ATTR_RE = re.compile(r"^[A-Za-z_][\w-]*=")


@dataclass(frozen=True)
class PageRef:
    """A page listed in docs.json navigation."""

    path: str
    tab: str
    groups: tuple[str, ...]


@dataclass
class BookOptions:
    repo_root: Path
    heading_offset: int
    split_tabs: bool


# ---------------------------------------------------------------------------
# Navigation
# ---------------------------------------------------------------------------


def load_docs(docs_path: Path) -> dict:
    return json.loads(docs_path.read_text(encoding="utf-8"))


def iter_tabs(navigation: dict):
    """Yield (tab name, page nodes, group nodes) for every tab."""
    for tab in navigation.get("tabs", []):
        name = tab.get("tab") or tab.get("group") or "Documentation"
        yield name, tab.get("pages", []), tab.get("groups", [])


def collect_pages(navigation: dict) -> list[PageRef]:
    """Flatten docs.json navigation into an ordered list of pages.

    Group ``root`` pages come first inside their group, matching Mintlify.
    External links (``href`` entries) are skipped.
    """
    pages: list[PageRef] = []

    def add(path: str, tab: str, groups: tuple[str, ...]) -> None:
        pages.append(PageRef(path.strip("/"), tab, groups))

    def walk(nodes, tab: str, groups: tuple[str, ...]) -> None:
        for node in nodes:
            if isinstance(node, str):
                add(node, tab, groups)
            elif isinstance(node, dict):
                if "tab" in node:
                    walk(node.get("pages", []), node["tab"], ())
                    walk(node.get("groups", []), node["tab"], ())
                    continue
                if "href" in node and "pages" not in node and "root" not in node:
                    continue
                group_name = node.get("group")
                node_groups = groups + (group_name,) if group_name else groups
                if "root" in node:
                    add(node["root"], tab, node_groups)
                walk(node.get("pages", []), tab, node_groups)
                walk(node.get("groups", []), tab, node_groups)

    for name, tab_pages, tab_groups in iter_tabs(navigation):
        walk(tab_pages, name, ())
        walk(tab_groups, name, ())
    return pages


def resolve_page(repo_root: Path, path: str) -> Path | None:
    for suffix in (".mdx", ".md", "/index.mdx", "/index.md"):
        candidate = repo_root / f"{path}{suffix}"
        if candidate.is_file():
            return candidate
    return None


# ---------------------------------------------------------------------------
# MDX -> Markdown
# ---------------------------------------------------------------------------


FRONTMATTER_RE = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*\r?\n", re.S)
JSX_COMMENT_RE = re.compile(r"\{/\*.*?\*/\}", re.S)
IMPORT_RE = re.compile(
    r"^[ \t]*import[ \t]+(?P<names>[^;\"']+?)[ \t]+from[ \t]+[\"']"
    r"(?P<path>[^\"']+)[\"'];?[ \t]*$",
    re.M,
)
BARE_IMPORT_RE = re.compile(r"^[ \t]*import[ \t]+[\"'][^\"']+[\"'];?[ \t]*$", re.M)
EXPORT_RE = re.compile(r"^[ \t]*export[ \t]+.*$", re.M)
TAG_RE = re.compile(
    r"<(?P<close>/)?(?P<name>[A-Za-z][\w.-]*)"
    r"(?P<attrs>(?:\s+(?:[^>\"']|\"[^\"]*\"|'[^']*')*?)?)"
    r"\s*(?P<selfclose>/)?>",
    re.S,
)
ATTR_RE = re.compile(
    r"([A-Za-z_][\w:-]*)\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|\{([^}]*)\})"
)
TREE_RE = re.compile(r"<Tree>(.*?)</Tree>", re.S)
TREE_TAG_RE = re.compile(
    r"<(Tree\.Folder|Tree\.File)\b([^>]*?)(/?)>|</Tree\.Folder\s*>", re.S
)
CODEBLOCK_RE = re.compile(r"<CodeBlock\b([^>]*)>\s*\{`(.*?)`\}\s*</CodeBlock>", re.S)
JSX_INLINE_EXPR_RE = re.compile(r"\{\s*`([^`]*)`\s*\}")
INLINE_CODE_RE = re.compile(r"(`+)(.+?)\1", re.S)

# Characters the Latin Modern fonts shipped with Tectonic cannot render.
CHAR_REPLACEMENTS = {
    "\u2705": "[x]",  # white heavy check mark
    "\u2713": "[x]",  # check mark
    "\u274c": "[ ]",  # cross mark
    "\u2726": "*",  # black four pointed star
    "\u26a0": "!",  # warning sign
    "\ufe0f": "",  # variation selector
    "\u200b": "",  # zero width space
    "\u200c": "",  # zero width non-joiner
    "\u200d": "",  # zero width joiner
    "\ufeff": "",  # byte order mark
    "\u2500": "-",  # box drawings light horizontal
    "\u2502": "|",  # box drawings light vertical
    "\u251c": "|",  # box drawings light vertical and right
    "\u2514": "`",  # box drawings light up and right
    "\u250c": "+",
    "\u2612": "[x]",  # ballot box with x
    "\u2610": "[ ]",  # ballot box
    "\u25b6": ">",  # black right-pointing triangle
    "\u25ba": ">",  # black right-pointing pointer
    "\u25c0": "<",  # black left-pointing triangle
    "\u25c4": "<",  # black left-pointing pointer
    "\u25b2": "^",  # black up-pointing triangle
    "\u25bc": "v",  # black down-pointing triangle
    "\u2717": "x",  # ballot x
    "\u2718": "x",  # heavy ballot x
    "\u22ee": "...",  # vertical ellipsis
    "\u2198": "\\",  # south east arrow
    "\u2197": "/",  # north east arrow
    "\u23f3": "",  # hourglass with flowing sand
    "\u2510": "+",
    "\u2518": "+",
    "\u2524": "|",
    "\u252c": "+",
    "\u2534": "+",
    "\u253c": "+",
    "\u222a": "U",  # union
    "\u2260": "!=",  # not equal to
    "\u2194": "<->",  # left right arrow
    "\u2139": "i",  # information source
    "\u26a1": "!",  # high voltage
    "\u2728": "*",  # sparkles
    "\u23f1": "",  # stopwatch
    "\u23ed": ">>",  # next track button
}
EMOJI_RE = re.compile("[\U0001F000-\U0001FAFF\u2b00-\u2bff]")

# The PDF fonts cover Latin, not other scripts. Language names are spelled out
# so a language picker table does not print empty cells.
SCRIPT_FALLBACKS = {
    "日本語": "Japanese",
    "简体中文": "Chinese (Simplified)",
    "繁體中文": "Chinese (Traditional)",
    "한국어": "Korean",
    "Українська": "Ukrainian",
}
UNRENDERABLE_RE = re.compile(
    "[\u0400-\u04ff\u0590-\u05ff\u0600-\u06ff\u0900-\u097f\u0e00-\u0e7f"
    "\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff]"
)


def sanitize_text(text: str) -> str:
    """Replace characters that are missing from the default PDF fonts."""
    for word, replacement in SCRIPT_FALLBACKS.items():
        text = text.replace(word, replacement)
    for character, replacement in CHAR_REPLACEMENTS.items():
        text = text.replace(character, replacement)
    text = EMOJI_RE.sub("", text)
    return UNRENDERABLE_RE.sub("?", text)
FENCE_RE = re.compile(r"^[ \t]*(`{3,}|~{3,})(.*)$")


def split_frontmatter(text: str) -> tuple[dict[str, str], str]:
    match = FRONTMATTER_RE.match(text)
    if not match:
        return {}, text
    meta: dict[str, str] = {}
    for line in match.group(1).splitlines():
        if not line.strip() or line.lstrip().startswith("#") or ":" not in line:
            continue
        key, _, value = line.partition(":")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        meta[key.strip()] = value
    return meta, text[match.end() :]


def parse_attrs(raw: str) -> dict[str, str]:
    attrs: dict[str, str] = {}
    for match in ATTR_RE.finditer(raw or ""):
        value = next(group for group in match.groups()[1:] if group is not None)
        attrs[match.group(1)] = value
    return attrs


def normalize_fence_info(info: str) -> str:
    """Convert a Mintlify fence info string to pandoc attributes.

    Mintlify accepts ``bash filename.sh`` and ``python icon="python"
    expandable examples/foo.py``. Pandoc only understands a bare language or a
    braced attribute list, so anything else must be rewritten.
    """
    info = info.strip()
    if not info or info.startswith("{"):
        return info
    try:
        tokens = shlex.split(info)
    except ValueError:
        tokens = info.split()
    if not tokens:
        return ""
    language = tokens[0]
    title_parts = []
    for token in tokens[1:]:
        if token in FENCE_FLAGS or FENCE_ATTR_RE.match(token):
            continue
        if token.startswith("highlight="):
            continue
        title_parts.append(token)
    attributes = [f".{language}"]
    if title_parts:
        attributes.append(f"title={json.dumps(' '.join(title_parts))}")
    return "{" + " ".join(attributes) + "}"


def wrap_code(content: str, width: int = CODE_WRAP_WIDTH) -> str:
    wrapped: list[str] = []
    for line in content.split("\n"):
        while len(line) > width:
            head, tail = line[:width], line[width:]
            if tail.startswith((":::", "```", "~~~")):
                break
            wrapped.append(head)
            line = tail
        wrapped.append(line)
    return "\n".join(wrapped)


def strip_indent(line: str, width: int) -> str:
    removed = 0
    while removed < width and line.startswith(" ", removed):
        removed += 1
    return line[removed:]


def mermaid_command() -> list[str] | None:
    """Return a mermaid CLI command, or None when diagram rendering is off."""
    if not ALLOW_MERMAID or not ALLOW_REMOTE_IMAGES:
        return None
    executable = shutil.which("mmdc")
    if executable:
        return [executable]
    npx = shutil.which("npx")
    if npx:
        return [npx, "-y", "@mermaid-js/mermaid-cli"]
    return None


def render_mermaid(source: str) -> Path | None:
    """Render a mermaid diagram to a cached PNG, or None when unavailable."""
    command = mermaid_command()
    if command is None:
        return None
    digest = hashlib.sha1(source.encode()).hexdigest()
    target = IMAGE_CACHE_DIR / f"mermaid-{digest}.png"
    if target.is_file() and target.stat().st_size:
        return target
    IMAGE_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    source_path = IMAGE_CACHE_DIR / f"mermaid-{digest}.mmd"
    source_path.write_text(source, encoding="utf-8")
    config_path = IMAGE_CACHE_DIR / "puppeteer.json"
    config_path.write_text('{"args": ["--no-sandbox"]}', encoding="utf-8")
    try:
        subprocess.run(
            [
                *command,
                "-p",
                str(config_path),
                "-i",
                str(source_path),
                "-o",
                str(target),
                "-b",
                "white",
                "-s",
                "2",
            ],
            check=True,
            capture_output=True,
            timeout=180,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if target.is_file() and target.stat().st_size:
        return target
    return None


def extract_fences(body: str, blocks: list[str]) -> str:
    """Replace fenced code blocks with tokens so later passes skip them."""
    lines = body.splitlines(keepends=True)
    output: list[str] = []
    index = 0
    while index < len(lines):
        match = FENCE_RE.match(lines[index])
        if not match:
            output.append(lines[index])
            index += 1
            continue
        fence = match.group(1)
        info = normalize_fence_info(match.group(2))
        indent = len(lines[index]) - len(lines[index].lstrip(" "))
        start = index + 1
        index = start
        end = len(lines)
        while index < len(lines):
            closing = FENCE_RE.match(lines[index])
            if (
                closing
                and closing.group(1)[0] == fence[0]
                and len(closing.group(1)) >= len(fence)
                and not closing.group(2).strip()
            ):
                end = index
                index += 1
                break
            index += 1
        content = "".join(strip_indent(line, indent) for line in lines[start:end])
        content = content.rstrip("\n") + "\n"
        if "mermaid" in info:
            diagram = render_mermaid(content)
            if diagram is not None:
                blocks.append(f"![Diagram]({diagram})\n")
                output.append(f"\n{BLOCK_TOKEN.format(len(blocks) - 1)}\n")
                continue
        else:
            content = wrap_code(content.rstrip("\n")) + "\n"
        blocks.append(f"{fence}{info}\n{content}{fence}\n")
        output.append(f"\n{BLOCK_TOKEN.format(len(blocks) - 1)}\n")
    return "".join(output)


def is_external_link(target: str) -> bool:
    return bool(re.match(r"^(https?:|mailto:|ftp:)", target))


def download_image(src: str) -> Path | None:
    """Download a remote image once and return its cached local path."""
    if not ALLOW_REMOTE_IMAGES:
        return None
    suffix = Path(urllib.parse.urlsplit(src).path).suffix.lower()
    if suffix not in REMOTE_IMAGE_SUFFIXES:
        return None
    target = IMAGE_CACHE_DIR / f"{hashlib.sha1(src.encode()).hexdigest()}{suffix}"
    if target.is_file() and target.stat().st_size:
        return target
    request = urllib.request.Request(src, headers={"User-Agent": "oh-docs-pdf-builder"})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            data = response.read()
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        print(f"  warning: could not download {src}: {error}", file=sys.stderr)
        return None
    if not data.startswith(IMAGE_MAGIC):
        return None
    IMAGE_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return target


def image_markdown(
    src: str, alt: str, repo_root: Path, page_dir: Path
) -> str:
    """Return Markdown for an image, or a text placeholder when unsupported."""
    alt = alt or "Image"
    if not src or "img.shields.io" in src:
        return ""
    suffix = Path(src.split("?")[0]).suffix.lower()
    if suffix in UNSUPPORTED_IMAGE_SUFFIXES:
        return f"*[{alt}]*"
    if is_external_link(src):
        cached = download_image(src)
        return f"![{alt}]({cached})" if cached else f"*[{alt}]*"
    local = repo_root / src.lstrip("/") if src.startswith("/") else page_dir / src
    if local.is_file():
        return f"![{alt}]({local.resolve()})"
    return f"*[{alt}]*"


def strip_jsx_comments(text: str) -> str:
    return JSX_COMMENT_RE.sub("", text)


def parse_import_names(raw: str) -> list[str]:
    """Return the local names bound by an import clause."""
    raw = raw.strip()
    if raw.startswith("{"):
        raw = raw.strip("{}")
        names = []
        for part in raw.split(","):
            part = part.strip()
            if part:
                names.append(part.split(" as ")[-1].strip())
        return names
    return [raw.split(" as ")[-1].strip()]


def expand_snippets(body: str, repo_root: Path) -> str:
    """Inline ``import``-ed MDX snippets and drop JSX-only components."""
    imports: dict[str, Path] = {}
    for match in IMPORT_RE.finditer(body):
        path = repo_root / match.group("path").lstrip("/")
        for name in parse_import_names(match.group("names")):
            imports[name] = path
    body = IMPORT_RE.sub("", body)
    body = BARE_IMPORT_RE.sub("", body)
    body = EXPORT_RE.sub("", body)

    for name, snippet_path in imports.items():
        if not snippet_path.is_file():
            continue
        snippet = strip_jsx_comments(snippet_path.read_text(encoding="utf-8"))
        if snippet_path.suffix != ".mdx":
            body = re.sub(
                rf"<{name}\b[^>]*/>",
                "\n\n> **Diagram:** This interactive diagram is available in the "
                "web version of this page.\n\n",
                body,
                flags=re.S,
            )
            continue

        def replace(match: re.Match[str], snippet: str = snippet) -> str:
            attrs = parse_attrs(match.group(1))
            text = snippet
            for key, value in attrs.items():
                text = text.replace("${" + key + "}", value)
            return "\n" + text.strip() + "\n"

        body = re.sub(rf"<{name}\b([^>]*?)/>", replace, body, flags=re.S)
        body = re.sub(
            rf"<{name}\b([^>]*?)>\s*</{name}>", replace, body, flags=re.S
        )
    return body


def convert_tree_blocks(text: str, blocks: list[str]) -> str:
    def render(match: re.Match[str]) -> str:
        lines: list[str] = []
        depth = 0
        for tag in TREE_TAG_RE.finditer(match.group(1)):
            if tag.group(0).startswith("</"):
                depth = max(0, depth - 1)
                continue
            name = parse_attrs(tag.group(2)).get("name", "")
            if tag.group(1) == "Tree.Folder":
                lines.append("  " * depth + name + "/")
                depth += 1
            else:
                lines.append("  " * depth + name)
        block = "\n\n```text\n" + "\n".join(lines) + "\n```\n\n"
        blocks.append(block)
        return BLOCK_TOKEN.format(len(blocks) - 1)

    return TREE_RE.sub(render, text)


def convert_code_blocks(text: str, blocks: list[str]) -> str:
    def render(match: re.Match[str]) -> str:
        attrs = parse_attrs(match.group(1))
        language = attrs.get("language", "text") or "text"
        title = attrs.get("filename") or attrs.get("title")
        content = match.group(2).replace("\\n", "\n").replace("\\`", "`")
        header = f"```{language}" + (f' title="{title}"' if title else "")
        block = f"\n\n{header}\n{wrap_code(content.rstrip())}\n```\n\n"
        blocks.append(block)
        return BLOCK_TOKEN.format(len(blocks) - 1)

    return CODEBLOCK_RE.sub(render, text)


def dedent_block(text: str) -> str:
    """Remove the indentation that only exists because of JSX nesting."""
    lines = text.split("\n")
    indents = [
        len(line) - len(line.lstrip(" ")) for line in lines if line.strip()
    ]
    if not indents:
        return text
    cut = min(indents)
    if cut == 0:
        return text
    return "\n".join(line[cut:] if line.strip() else line for line in lines)


def close_block(output: list[str], body_start: int) -> None:
    """Dedent everything emitted since a component opened."""
    body = dedent_block("".join(output[body_start:]))
    del output[body_start:]
    output.append(body)


def convert_components(
    text: str, repo_root: Path, page_dir: Path, blocks: list[str]
) -> str:
    """Rewrite JSX components as Markdown or pandoc fenced divs."""
    output: list[str] = []
    stack: list[tuple[str, dict[str, str], int]] = []
    step_counters: dict[int, int] = {}
    position = 0

    # Protect inline code so tags such as ``<token>`` survive and code spans
    # cannot be split across tag boundaries.
    code_spans: list[str] = []

    def stash_code(match: re.Match[str]) -> str:
        code_spans.append(match.group(0))
        return CODE_TOKEN.format(len(code_spans) - 1)

    text = INLINE_CODE_RE.sub(stash_code, text)

    def open_tag(name: str, attrs: dict[str, str]) -> str:
        lower = name.lower()
        if lower in CALLOUT_LABELS:
            return (
                f"\n\n::: {{.callout .{lower}}}\n"
                f"**{CALLOUT_LABELS[lower]}:** "
            )
        if name == "Tab":
            tab_title = transform_inline(attrs.get("title", "Tab"), repo_root, page_dir)
            return f"\n\n::: {{.tab}}\n**{tab_title}**\n\n"
        if name == "Accordion":
            return (
                f"\n\n::: {{.accordion}}\n"
                f"**{transform_inline(attrs.get('title', ''), repo_root, page_dir)}**\n\n"
            )
        if name == "Step":
            depth = sum(1 for item, _, _ in stack if item == "Steps")
            step_counters[depth] = step_counters.get(depth, 0) + 1
            title = transform_inline(attrs.get("title", ""), repo_root, page_dir)
            label = f"Step {step_counters[depth]}"
            if title:
                label = f"{label}: {title}"
            return f"\n\n::: {{.step}}\n**{label}**\n\n"
        if name == "Card":
            title = transform_inline(attrs.get("title", ""), repo_root, page_dir)
            href = attrs.get("href", "")
            if href and is_external_link(href):
                title = f"[{title}]({href})"
            return f"\n\n::: {{.card}}\n**{title}**\n\n" if title else "\n\n"
        if name in CONTAINER_COMPONENTS:
            return ""
        if lower == "a":
            href = attrs.get("href", "")
            if href and is_external_link(href):
                return "["
            return ""
        if lower == "summary":
            return "**"
        if lower == "details":
            return "\n\n::: {.details}\n"
        if lower in HTML_INLINE_TAGS:
            return ""
        return ""

    def close_tag(name: str, attrs: dict[str, str]) -> str:
        lower = name.lower()
        if lower in CALLOUT_LABELS or name in {"Tab", "Accordion", "Step", "Card"}:
            return "\n:::\n\n"
        if name in CONTAINER_COMPONENTS:
            return ""
        if lower == "a":
            href = attrs.get("href", "")
            return f"]({href})" if href and is_external_link(href) else ""
        if lower == "summary":
            return "**\n\n"
        if lower == "details":
            return "\n:::\n\n"
        return ""

    def self_closing(name: str, attrs: dict[str, str]) -> str:
        lower = name.lower()
        if lower == "br":
            return "  \n"
        if lower == "img":
            return image_markdown(
                attrs.get("src", ""), attrs.get("alt", ""), repo_root, page_dir
            )
        if name == "Icon":
            return ""
        return ""

    for match in TAG_RE.finditer(text):
        output.append(
            transform_inline(text[position : match.start()], repo_root, page_dir)
        )
        position = match.end()
        name = match.group("name")
        attrs = parse_attrs(match.group("attrs") or "")
        if match.group("close"):
            if any(open_name == name for open_name, _, _ in stack):
                while stack:
                    open_name, open_attrs, body_start = stack.pop()
                    close_block(output, body_start)
                    output.append(close_tag(open_name, open_attrs))
                    if open_name == name:
                        break
        elif match.group("selfclose"):
            output.append(self_closing(name, attrs))
        else:
            output.append(open_tag(name, attrs))
            stack.append((name, attrs, len(output)))
    output.append(transform_inline(text[position:], repo_root, page_dir))
    while stack:
        open_name, open_attrs, body_start = stack.pop()
        close_block(output, body_start)
        output.append(close_tag(open_name, open_attrs))
    result = "".join(output)
    return re.sub(
        r"\x00OHSPAN(\d+)\x00",
        lambda match: code_spans[int(match.group(1))],
        result,
    )


def transform_inline(text: str, repo_root: Path, page_dir: Path) -> str:
    inline_code: list[str] = []

    def stash(match: re.Match[str]) -> str:
        inline_code.append(match.group(0))
        return INLINE_CODE_TOKEN.format(len(inline_code) - 1)

    text = INLINE_CODE_RE.sub(stash, text)
    text = re.sub(r"<br\s*/?>", "  \n", text, flags=re.I)
    # Keep shell-style ${VAR} literal instead of letting Pandoc read it as math.
    text = text.replace("${", "\\${")
    text = text.replace("&nbsp;", " ").replace("&amp;", "&")
    text = re.sub(
        r"!\[([^\]]*)\]\((https?://img\.shields\.io[^)]*)\)", "", text
    )

    def image(match: re.Match[str]) -> str:
        return image_markdown(
            match.group(2).strip(), match.group(1), repo_root, page_dir
        )

    text = re.sub(r"!\[([^\]]*)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)", image, text)
    # Internal links point at site routes that do not exist in the PDF.
    text = re.sub(r"(?<!!)\[([^\]]+)\]\((/[^)]*)\)", r"\1", text)
    text = re.sub(r"(?<!!)\[([^\]]+)\]\(#[^)]*\)", r"\1", text)
    return INLINE_CODE_TOKEN_RE.sub(lambda m: inline_code[int(m.group(1))], text)


def strip_jsx_expressions(text: str) -> str:
    text = JSX_INLINE_EXPR_RE.sub(r"\1", text)
    text = re.sub(r"\{/\*.*?\*/\}", "", text, flags=re.S)
    return text


def shift_headings(text: str, offset: int) -> str:
    if offset <= 0:
        return text

    def shift(match: re.Match[str]) -> str:
        level = min(6, len(match.group(1)) + offset)
        return "#" * level + match.group(2)

    return re.sub(r"^(#{1,6})([ \t])", shift, text, flags=re.M)


def strip_heading_numbers(text: str) -> str:
    """Drop author numbering such as "1. Access the Dashboard" from headings."""
    return re.sub(r"^(#{1,6})[ \t]+\d+\.[ \t]+", r"\1 ", text, flags=re.M)


def restore_blocks(text: str, blocks: list[str]) -> str:
    def restore(match: re.Match[str]) -> str:
        return blocks[int(match.group(1))]

    return BLOCK_TOKEN_RE.sub(restore, text)


def render_page(
    repo_root: Path, page: PageRef, heading_offset: int
) -> tuple[str, str]:
    """Return (page title, Markdown body) for a docs page."""
    file = resolve_page(repo_root, page.path)
    if file is None:
        raise FileNotFoundError(f"Navigation entry not found: {page.path}")
    meta, body = split_frontmatter(file.read_text(encoding="utf-8"))
    title = (
        meta.get("title")
        or meta.get("sidebarTitle")
        or page.path.rsplit("/", 1)[-1].replace("-", " ").title()
    )
    body = expand_snippets(body, repo_root)

    blocks: list[str] = []
    body = extract_fences(body, blocks)
    body = strip_jsx_comments(body)
    body = convert_tree_blocks(body, blocks)
    body = convert_code_blocks(body, blocks)
    body = convert_components(body, repo_root, file.parent, blocks)
    body = strip_jsx_expressions(body)
    body = shift_headings(body, heading_offset)
    body = strip_heading_numbers(body)

    heading = "#" * (1 + heading_offset)
    parts = [f"{heading} {title}"]
    if meta.get("description"):
        parts.append(f"*{meta['description']}*")
    parts.append(body)
    text = "\n\n".join(part.strip("\n") for part in parts if part.strip())
    # Collapse the blank-line padding left by component rewrites (code is stashed).
    text = re.sub(r"\n{3,}", "\n\n", text)
    return sanitize_text(title), sanitize_text(restore_blocks(text, blocks)) + "\n"


# ---------------------------------------------------------------------------
# Book assembly
# ---------------------------------------------------------------------------


def latex_escape(text: str) -> str:
    replacements = {
        "\\": r"\textbackslash{}",
        "&": r"\&",
        "%": r"\%",
        "$": r"\$",
        "#": r"\#",
        "_": r"\_",
        "{": r"\{",
        "}": r"\}",
        "~": r"\textasciitilde{}",
        "^": r"\textasciicircum{}",
    }
    return "".join(replacements.get(character, character) for character in text)


def yaml_header(title: str, subtitle: str, toc_depth: int) -> str:
    logo = REPO_ROOT / "logo" / "light.png"
    logo_line = (
        f"\\includegraphics[width=0.42\\textwidth]{{{logo}}}\\par"
        if logo.is_file()
        else ""
    )
    maketitle = "\n".join(
        [
            "\\makeatletter",
            "\\renewcommand{\\maketitle}{%",
            "\\begin{titlepage}",
            "\\thispagestyle{empty}",
            "\\centering",
            "\\vspace*{2.2cm}",
            logo_line,
            "\\vspace{2cm}",
            f"{{\\Huge\\bfseries {latex_escape(title)}\\par}}",
            "\\vspace{0.8cm}",
            f"{{\\Large {latex_escape(subtitle)}\\par}}",
            "\\vfill",
            "{\\large Generated from \\texttt{docs.json}\\par}",
            "\\vspace{0.3cm}",
            "{\\large \\today\\par}",
            "\\end{titlepage}",
            "}",
            "\\makeatother",
        ]
    )
    includes = "\n".join(
        "  " + line
        for line in (HEADER_INCLUDES + "\n" + maketitle).splitlines()
    )
    return (
        "---\n"
        f"title: {json.dumps(title)}\n"
        'author: "OpenHands"\n'
        "lang: en-US\n"
        "documentclass: report\n"
        "classoption:\n"
        "  - oneside\n"
        "  - openany\n"
        'geometry: "margin=1in"\n'
        "colorlinks: true\n"
        "linkcolor: RoyalBlue\n"
        "urlcolor: RoyalBlue\n"
        "toccolor: black\n"
        "toc: true\n"
        f"toc-depth: {toc_depth}\n"
        "numbersections: true\n"
        "secnumdepth: 3\n"
        "header-includes: |\n"
        f"{includes}\n"
        "---\n\n"
    )


def group_title(groups: tuple[str, ...]) -> str:
    return " › ".join(groups) if groups else "Overview"


def build_markdown(
    pages: list[PageRef],
    repo_root: Path,
    *,
    title: str,
    subtitle: str,
    split_tabs: bool,
    toc_depth: int,
) -> str:
    heading_offset = 1 if split_tabs else 2
    chunks = [yaml_header(title, subtitle, toc_depth)]
    current_tab: str | None = None
    current_group: str | None = None

    for page in pages:
        if split_tabs:
            if group_title(page.groups) != current_group:
                current_group = group_title(page.groups)
                chunks.append(f"# {current_group}\n")
        else:
            if page.tab != current_tab:
                current_tab = page.tab
                current_group = None
                chunks.append(f"# {page.tab}\n")
            if group_title(page.groups) != current_group:
                current_group = group_title(page.groups)
                chunks.append(f"## {current_group}\n")

        _, body = render_page(repo_root, page, heading_offset)
        chunks.append(body)
    return "\n".join(chunks)


def slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or "book"


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


LONGTABLE_PREAMBLE_RE = re.compile(r"\\begin\{longtable\}\[\]\{@\{\}.*?@\{\}\}", re.S)
REAL_WIDTH_RE = re.compile(r"\\real\{([0-9.]+)\}")


def blend_table_widths(tex: str, blend: float = 0.5) -> str:
    """Pull LaTeX table column widths toward an even split.

    Pandoc sizes columns from cell length, which squeezes narrow columns below
    the width of the code tokens they hold, so text runs into the next column.
    """

    def rewrite(match: re.Match[str]) -> str:
        widths = [float(width) for width in REAL_WIDTH_RE.findall(match.group(0))]
        if len(widths) < 2:
            return match.group(0)
        count = len(widths)
        blended = [blend * width + (1 - blend) / count for width in widths]
        total = sum(blended)
        shares = iter([value / total for value in blended])
        return REAL_WIDTH_RE.sub(lambda _: "\\real{%.4f}" % next(shares), match.group(0))

    return LONGTABLE_PREAMBLE_RE.sub(rewrite, tex)


def render_pdf(
    markdown_path: Path,
    pdf_path: Path,
    *,
    pandoc: str,
    pdf_engine: str,
    top_level_division: str,
    lua_filter: Path | None,
) -> None:
    # Pandoc writes the LaTeX so that table widths can be balanced before the
    # engine runs; --pdf-engine cannot do that.
    tex_path = pdf_path.with_suffix(".tex")
    command = [
        pandoc,
        str(markdown_path),
        "--standalone",
        "--output",
        str(tex_path),
        # Mintlify (CommonMark) allows lists directly after a paragraph line.
        # task_lists makes pandoc emit ☒/☐ for list markers, which the PDF fonts
        # lack; without it the checkbox prints as literal [x] / [ ].
        # autolink_bare_uris turns bare URLs into \url{}, which can wrap.
        "--from=markdown+lists_without_preceding_blankline-task_lists"
        "+autolink_bare_uris",
        f"--top-level-division={top_level_division}",
        "--highlight-style=tango",
        "--resource-path",
        str(REPO_ROOT),
    ]
    if lua_filter and lua_filter.is_file():
        command.extend(["--lua-filter", str(lua_filter)])
    print("  $ " + " ".join(command))
    subprocess.run(command, check=True)
    tex_path.write_text(blend_table_widths(tex_path.read_text()))
    engine_command = [pdf_engine, tex_path.name]
    print("  $ " + " ".join(engine_command))
    subprocess.run(engine_command, check=True, cwd=tex_path.parent)
    tex_path.unlink()


def select_pages(pages: list[PageRef], tabs: list[str] | None) -> list[PageRef]:
    if not tabs:
        return pages
    wanted = {tab.lower() for tab in tabs}
    available = {page.tab.lower() for page in pages}
    unknown = wanted - available
    if unknown:
        raise SystemExit(
            f"Unknown tab(s): {', '.join(sorted(unknown))}. "
            f"Available: {', '.join(sorted({page.tab for page in pages}))}"
        )
    return [page for page in pages if page.tab.lower() in wanted]


def dedupe(pages: list[PageRef]) -> list[PageRef]:
    seen: set[str] = set()
    unique: list[PageRef] = []
    for page in pages:
        if page.path in seen:
            continue
        seen.add(page.path)
        unique.append(page)
    return unique


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build PDF books from docs.json navigation.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--docs-json", default="docs.json")
    parser.add_argument("--repo-root", default=str(REPO_ROOT))
    parser.add_argument("--output-dir", default=str(DEFAULT_OUTPUT_DIR))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--split-tabs",
        dest="split_tabs",
        action="store_true",
        default=None,
        help="Write one PDF per tab (default).",
    )
    mode.add_argument(
        "--combined",
        dest="split_tabs",
        action="store_false",
        help="Write a single PDF containing every tab.",
    )
    parser.add_argument(
        "--tabs",
        help="Comma-separated tab names to include (case-insensitive).",
    )
    parser.add_argument(
        "--title",
        default="OpenHands",
        help="Title prefix for the generated books.",
    )
    parser.add_argument("--toc-depth", type=int, default=None)
    parser.add_argument(
        "--markdown-only",
        action="store_true",
        help="Write the intermediate Markdown but do not run pandoc.",
    )
    parser.add_argument(
        "--keep-markdown",
        action="store_true",
        help="Keep the intermediate Markdown next to the PDF.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Validate that every docs.json page exists and converts, then exit.",
    )
    parser.add_argument("--pandoc", default="pandoc")
    parser.add_argument("--pdf-engine", default="tectonic")
    parser.add_argument(
        "--no-lua-filter",
        action="store_true",
        help="Render without the callout styling filter.",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Do not download remote images; use placeholders instead.",
    )
    parser.add_argument(
        "--no-mermaid",
        action="store_true",
        help="Keep mermaid diagrams as source instead of rendering them.",
    )
    args = parser.parse_args(argv)
    if args.split_tabs is None:
        args.split_tabs = True

    global ALLOW_REMOTE_IMAGES, ALLOW_MERMAID
    ALLOW_REMOTE_IMAGES = not args.offline
    ALLOW_MERMAID = not args.no_mermaid and not args.check

    repo_root = Path(args.repo_root).resolve()
    docs = load_docs(repo_root / args.docs_json)
    pages = collect_pages(docs.get("navigation", {}))
    pages = select_pages(pages, args.tabs.split(",") if args.tabs else None)

    missing = [page.path for page in pages if resolve_page(repo_root, page.path) is None]
    if missing:
        print("Missing pages referenced by docs.json:", file=sys.stderr)
        for path in missing:
            print(f"  - {path}", file=sys.stderr)
        return 1

    if args.check:
        for page in pages:
            render_page(repo_root, page, 2)
        print(
            f"OK: {len(pages)} navigation pages across "
            f"{len({page.tab for page in pages})} tab(s) convert cleanly."
        )
        return 0

    output_dir = Path(args.output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    pandoc = shutil.which(args.pandoc) or args.pandoc
    engine = shutil.which(args.pdf_engine) or args.pdf_engine
    if not args.markdown_only:
        if shutil.which(args.pandoc) is None:
            print(
                f"pandoc not found ({args.pandoc!r}). Install pandoc or pass --pandoc.",
                file=sys.stderr,
            )
            return 1
        if shutil.which(args.pdf_engine) is None:
            print(
                f"PDF engine not found ({args.pdf_engine!r}). "
                "Install tectonic or pass --pdf-engine.",
                file=sys.stderr,
            )
            return 1
    lua_filter = None if args.no_lua_filter else LUA_FILTER

    if args.split_tabs:
        books = []
        seen_tabs: set[str] = set()
        for page in pages:
            if page.tab in seen_tabs:
                continue
            seen_tabs.add(page.tab)
            tab_pages = dedupe([p for p in pages if p.tab == page.tab])
            books.append(
                (
                    page.tab,
                    tab_pages,
                    f"{args.title} {page.tab}",
                    f"Documentation for the {page.tab} tab",
                    args.toc_depth if args.toc_depth is not None else 2,
                )
            )
    else:
        books = [
            (
                "OpenHands Documentation",
                dedupe(pages),
                "OpenHands Documentation",
                "Complete documentation for the OpenHands ecosystem",
                args.toc_depth if args.toc_depth is not None else 2,
            )
        ]

    for name, book_pages, book_title, book_subtitle, toc_depth in books:
        slug = slugify(name)
        markdown_path = output_dir / f"{slug}.md"
        pdf_path = output_dir / f"{slug}.pdf"
        print(f"Building {book_title!r} ({len(book_pages)} pages)")
        markdown = build_markdown(
            book_pages,
            repo_root,
            title=book_title,
            subtitle=book_subtitle,
            split_tabs=args.split_tabs,
            toc_depth=toc_depth,
        )
        markdown_path.write_text(markdown, encoding="utf-8")
        print(f"  markdown: {markdown_path} ({len(markdown):,} chars)")
        if not args.markdown_only:
            render_pdf(
                markdown_path,
                pdf_path,
                pandoc=pandoc,
                pdf_engine=engine,
                top_level_division="chapter" if args.split_tabs else "part",
                lua_filter=lua_filter,
            )
            print(f"  pdf: {pdf_path}")
        if not args.keep_markdown and not args.markdown_only:
            markdown_path.unlink()
    return 0


if __name__ == "__main__":
    sys.exit(main())

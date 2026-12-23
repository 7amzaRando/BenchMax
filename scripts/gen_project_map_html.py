#!/usr/bin/env python
"""Render docs/PROJECT_MAP.md into the standalone docs/PROJECT_MAP.html page.

The HTML used to be a hand-maintained copy that drifted (it was still v2.0.3
while the Markdown was v3.1.0). It is now a build artifact of the Markdown:

    python scripts/gen_project_map_html.py           # write the HTML
    python scripts/gen_project_map_html.py --check   # exit 1 on drift

No external assets: the page embeds its CSS and loads the vendored
``docs/mermaid.min.js`` (MIT) so the Mermaid diagrams render offline like the
rest of BenchMax.
"""

from __future__ import annotations

import argparse
import html
import re
from pathlib import Path
from typing import List

ROOT = Path(__file__).resolve().parents[1]
MD_PATH = ROOT / "docs" / "PROJECT_MAP.md"
HTML_PATH = ROOT / "docs" / "PROJECT_MAP.html"


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def _inline(text: str) -> str:
    """Escape HTML then apply the inline Markdown the map actually uses."""
    text = html.escape(text, quote=False)
    # code spans first so their contents are not styled
    parts = re.split(r"(`[^`]+`)", text)
    out: List[str] = []
    for part in parts:
        if part.startswith("`") and part.endswith("`") and len(part) > 1:
            out.append(f"<code>{part[1:-1]}</code>")
            continue
        part = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r'<a href="\2">\1</a>', part)
        part = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", part)
        part = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<em>\1</em>", part)
        out.append(part)
    return "".join(out)


def _table(lines: List[str]) -> str:
    rows = []
    for line in lines:
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        rows.append(cells)
    header, body = rows[0], rows[2:] if len(rows) > 1 else []
    out = ["<table>", "<thead><tr>"]
    out += [f"<th>{_inline(c)}</th>" for c in header]
    out += ["</tr></thead>", "<tbody>"]
    for row in body:
        out.append("<tr>" + "".join(f"<td>{_inline(c)}</td>" for c in row) + "</tr>")
    out.append("</tbody></table>")
    return "\n".join(out)


def _render_list(lines: List[str]) -> str:
    """Nested ul/ol from indented Markdown list lines."""
    items = []
    for line in lines:
        indent = len(line) - len(line.lstrip(" "))
        ordered = bool(re.match(r"\s*\d+\.\s", line))
        content = re.sub(r"^\s*(?:[-*]|\d+\.)\s+", "", line).rstrip()
        items.append({"indent": indent, "ordered": ordered, "content": content})

    def emit(index: int, indent: int, tag: str):
        out = [f"<{tag}>"]
        while index < len(items) and items[index]["indent"] == indent:
            item = items[index]
            index += 1
            inner = ""
            if index < len(items) and items[index]["indent"] > indent:
                child = items[index]
                inner, index = emit(index, child["indent"],
                                    "ol" if child["ordered"] else "ul")
            out.append(f"<li>{_inline(item['content'])}{inner}</li>")
        out.append(f"</{tag}>")
        return "".join(out), index

    tag = "ol" if items[0]["ordered"] else "ul"
    rendered, _ = emit(0, items[0]["indent"], tag)
    return rendered


_GENERATED_MARKER_RE = re.compile(r"<!-- (?:BEGIN|END) GENERATED:[\w-]+ -->")


def render(markdown: str) -> str:
    # Generated-block markers are build metadata for scripts/gen_docs.py.
    # Markdown hides them as HTML comments; the rendered page must not print
    # them as text (inline markers inside headings/tables would show up).
    markdown = _GENERATED_MARKER_RE.sub("", markdown)
    lines = markdown.splitlines()
    body: List[str] = []
    toc: List[tuple[str, str]] = []
    i = 0
    in_quote = False

    def close_quote():
        nonlocal in_quote
        if in_quote:
            body.append("</blockquote>")
            in_quote = False

    while i < len(lines):
        line = lines[i]
        if line.startswith("```"):
            close_quote()
            lang = line.strip("`").strip()
            i += 1
            code = []
            while i < len(lines) and not lines[i].startswith("```"):
                code.append(lines[i])
                i += 1
            i += 1
            if lang == "mermaid":
                # mermaid.js reads the element's textContent and replaces it
                # with the rendered SVG (class="mermaid" is its selector).
                body.append(f'<pre class="mermaid">{html.escape(chr(10).join(code))}</pre>')
            else:
                body.append(f'<pre class="code"><code>{html.escape(chr(10).join(code))}</code></pre>')
            continue
        if re.match(r"^#{1,6} ", line):
            close_quote()
            level = len(line) - len(line.lstrip("#"))
            text = line[level:].strip()
            anchor = _slug(text)
            if level == 2:
                toc.append((anchor, text))
            body.append(f'<h{level} id="{anchor}">{_inline(text)}</h{level}>')
            i += 1
            continue
        if line.strip().startswith("|") and i + 1 < len(lines) and re.match(
                r"^\s*\|[\s:-]+\|", lines[i + 1]):
            close_quote()
            table = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                table.append(lines[i])
                i += 1
            body.append(_table(table))
            continue
        if re.match(r"^\s*(?:[-*]|\d+\.)\s+", line):
            close_quote()
            group = []
            while i < len(lines) and (re.match(r"^\s*(?:[-*]|\d+\.)\s+", lines[i])
                                      or (lines[i].startswith("  ") and lines[i].strip()
                                          and group)):
                group.append(lines[i])
                i += 1
            body.append(_render_list(group))
            continue
        if line.startswith("> "):
            if not in_quote:
                body.append("<blockquote>")
                in_quote = True
            body.append(f"<p>{_inline(line[2:])}</p>")
            i += 1
            continue
        if line.strip() in ("---", "***"):
            close_quote()
            body.append("<hr/>")
            i += 1
            continue
        if not line.strip():
            close_quote()
            i += 1
            continue
        close_quote()
        para = []
        while i < len(lines) and lines[i].strip() and not re.match(
                r"^(#{1,6} |\||> |\s*(?:[-*]|\d+\.)\s|```|---)", lines[i]):
            para.append(lines[i].strip())
            i += 1
        if not para:
            # A line that only looked like a block start (e.g. a lone "|"):
            # consume it so the outer loop always makes progress.
            para.append(lines[i].strip())
            i += 1
        body.append(f"<p>{_inline(' '.join(para))}</p>")

    close_quote()
    nav = "\n".join(f'<a href="#{a}">{html.escape(t)}</a>' for a, t in toc)
    title = re.search(r"^# (.+)$", markdown, re.MULTILINE)
    title_text = html.escape(title.group(1).strip()) if title else "BenchMax Project Map"
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>{title_text}</title>
<meta name="generator" content="scripts/gen_project_map_html.py from docs/PROJECT_MAP.md"/>
<style>
:root {{ color-scheme: light dark; --fg:#1d2330; --muted:#5b6472; --bg:#ffffff;
  --card:#f5f7fa; --border:#d9dee7; --accent:#2f6feb; --code-bg:#f0f2f6; }}
@media (prefers-color-scheme: dark) {{ :root {{ --fg:#e6e9ef; --muted:#9aa4b2;
  --bg:#12151b; --card:#1a1f27; --border:#2b3340; --accent:#6ea8ff; --code-bg:#0f1318; }} }}
* {{ box-sizing: border-box; }}
body {{ margin:0; background:var(--bg); color:var(--fg);
  font:16px/1.6 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; }}
main {{ max-width: 1080px; margin: 0 auto; padding: 32px 20px 80px; }}
h1 {{ font-size: 2rem; line-height:1.2; margin: 8px 0 24px; }}
h2 {{ margin-top: 48px; padding-top: 8px; border-top: 1px solid var(--border); }}
h3 {{ margin-top: 32px; }}
a {{ color: var(--accent); }}
code {{ background: var(--code-bg); padding: .12em .35em; border-radius: 4px;
  font: .88em/1.4 ui-monospace, "Cascadia Code", Consolas, monospace; }}
pre {{ background: var(--code-bg); border: 1px solid var(--border); border-radius: 8px;
  padding: 14px 16px; overflow-x: auto; }}
pre code {{ background: none; padding: 0; font-size: .82rem; }}
pre.mermaid {{ background: none; border: 0; padding: 0; text-align: center;
  overflow-x: auto; }}
pre.mermaid:not([data-processed]) {{ color: var(--muted); text-align: left; }}
table {{ border-collapse: collapse; width: 100%; margin: 18px 0; font-size: .92rem; }}
th, td {{ border: 1px solid var(--border); padding: 7px 10px; text-align: left;
  vertical-align: top; }}
th {{ background: var(--card); }}
blockquote {{ margin: 18px 0; padding: 10px 16px; border-left: 3px solid var(--accent);
  background: var(--card); color: var(--muted); }}
blockquote p {{ margin: 4px 0; }}
hr {{ border: 0; border-top: 1px solid var(--border); margin: 32px 0; }}
nav.toc {{ background: var(--card); border: 1px solid var(--border); border-radius: 10px;
  padding: 12px 18px; margin-bottom: 24px; font-size: .9rem; }}
nav.toc a {{ display: inline-block; margin: 2px 14px 2px 0; text-decoration: none; }}
</style>
</head>
<body><main>
<nav class="toc"><strong>On this page:</strong><br/>{nav}</nav>
{chr(10).join(body)}
</main>
<script src="mermaid.min.js"></script>
<script>
if (window.mermaid) {{
  mermaid.initialize({{ startOnLoad: true,
    theme: matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "default" }});
}}
</script>
</body>
</html>
"""


def check() -> bool:
    if not HTML_PATH.exists():
        return False
    return HTML_PATH.read_text(encoding="utf-8") == render(
        MD_PATH.read_text(encoding="utf-8"))


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    if args.check:
        ok = check()
        print("PROJECT_MAP.html is current" if ok else
              "PROJECT_MAP.html is stale - run: python scripts/gen_project_map_html.py")
        return 0 if ok else 1
    HTML_PATH.write_text(render(MD_PATH.read_text(encoding="utf-8")), encoding="utf-8")
    print(f"wrote {HTML_PATH.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

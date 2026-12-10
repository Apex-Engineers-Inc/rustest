"""Build the documentation site.

    uv run poe docs-build        # build once into site/_site
    uv run poe docs              # build, serve on http://localhost:3000, rebuild on change

The pages are ``user_guide/*.md``, rendered with markdown-it into ``site/templates/``. They
stay plain ``.md`` because rustest runs every Python block in them as a test in CI. The
sidebar is ``site/nav.toml``. The API reference is generated from ``python/rustest`` by
``scripts/api_json.py`` on every build, so it cannot drift from the code. Styling is Tailwind
(``site/styles.css``), compiled by Tailwind's standalone binary, so there is no Node.

Markdown beyond CommonMark that the pages use, and what it becomes here:

- ``::: {.callout-note title="..."}`` (also tip, warning, important, caution): an aside.
- ``::: {.panel-tabset}`` with ``####`` headings inside: tabs (``site/static/site.js``).
- ``{{< termshow file="name" ... >}}``: the recording ``demos/name.termshow``, played by
  asciinema-player.
"""

from __future__ import annotations

import html
import json
import os
import re
import shutil
import subprocess
import sys
import time
import tomllib
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from typing import Any, override

import jinja2
from markdown_it import MarkdownIt
from markdown_it.token import Token
from mdit_py_plugins.anchors import anchors_plugin
from mdit_py_plugins.container import container_plugin
from pygments import highlight
from pygments.formatters.html import HtmlFormatter
from pygments.lexers import get_lexer_by_name
from pygments.util import ClassNotFound

sys.path.insert(0, str(Path(__file__).resolve().parent))
import api_json  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
GUIDE = ROOT / "user_guide"
SITE = ROOT / "site"
DEMOS = ROOT / "demos"
OUT = SITE / "_site"

# The previous site's addresses (0.18 and earlier), each answered by a page that redirects to
# where its content lives now, so links to the old site keep working.
OLD_URLS: dict[str, str] = {
    "getting-started/installation": "user-guide/installation.html",
    "getting-started/quickstart": "user-guide/quickstart.html",
    **{
        f"guide/{name}": f"user-guide/{name}.html"
        for name in (
            "writing-tests project-structure fixtures parametrization marks async-testing"
            " test-classes assertions markdown-testing cli llm-output python-api"
        ).split()
    },
    **{
        f"api/{name}": "reference/index.html"
        for name in ("overview decorators core reporting").split()
    },
    "api/approx": "reference/approx.html",
    **{
        f"advanced/{name}": f"user-guide/{name}.html"
        for name in ("performance comparison development").split()
    },
    "CHANGELOG": "user-guide/changelog.html",
    "migration-guide": "user-guide/migration-guide.html",
}

# The Tailwind release pytailwindcss downloads. Bump it here to update Tailwind.
TAILWIND_VERSION = "v4.3.5"
CODE_STYLE = "github-dark"

CALLOUT_COLOURS = {
    "note": "border-patina-600 dark:border-patina-400",
    "tip": "border-patina-600 dark:border-patina-400",
    "warning": "border-amber-500",
    "caution": "border-amber-500",
    "important": "border-oxide-600 dark:border-oxide-400",
}
# The comparison tables' verdict words get rustest's own pass/fail glyph. Only a whole
# word followed by nothing or punctuation counts: "No tests were collected" is left alone.
VERDICT = re.compile(r"<td>(Yes|Partly|No|Handed to pytest)(?=</td>|[,.;:])")
VERDICT_MARK = {
    "Yes": '<span aria-hidden="true" class="mr-1.5 font-mono font-bold text-patina-600 dark:text-patina-400">✓</span>',
    "Partly": '<span aria-hidden="true" class="mr-1.5 font-mono font-bold text-amber-600 dark:text-amber-400">◐</span>',
    "No": '<span aria-hidden="true" class="mr-1.5 font-mono font-bold text-zinc-400">✗</span>',
    "Handed to pytest": '<span aria-hidden="true" class="mr-1.5 font-mono font-bold text-oxide-600 dark:text-oxide-400">↪</span>',
}
TERMSHOW = re.compile(r"\{\{<\s*termshow\s+file=\"([^\"]+)\"[^>]*>\}\}")
# A link to another page's .md, made relative to the built site. An absolute URL (a file on
# GitHub) is left as it is.
MD_LINK = re.compile(r'href="(?![a-z]+:)(?:[^"#]*/)?([\w.-]+)\.md(#[^"]*)?"')


# ─── Markdown ────────────────────────────────────────────────────────────────────


def slugify(text: str) -> str:
    """Pandoc's rule, which the pages' existing `#fragment` links were written against."""
    text = re.sub(r"[^\w\s-]", "", text.lower()).strip()
    return re.sub(r"\s+", "-", text)


def _highlight(code: str, lang: str, _attrs: str) -> str:
    try:
        lexer = get_lexer_by_name(lang or "text")
    except ClassNotFound:
        lexer = get_lexer_by_name("text")
    body = highlight(code, lexer, HtmlFormatter(nowrap=True))
    return f'<pre class="highlight"><code>{body}</code></pre>'


def _callout(self: Any, tokens: list[Token], idx: int, _options: Any, _env: Any) -> str:
    token = tokens[idx]
    if token.nesting == -1:
        return "</aside>\n"
    kind = re.search(r"\.callout-(\w+)", token.info)
    title = re.search(r'title="((?:[^"\\]|\\.)*)"', token.info)
    colour = CALLOUT_COLOURS.get(kind.group(1) if kind else "note", CALLOUT_COLOURS["note"])
    head = ""
    if title:
        text = MD.renderInline(title.group(1).replace('\\"', '"'))
        head = f'<p class="!mb-2 !mt-4 font-semibold text-zinc-950 dark:text-white">{text}</p>'
    return (
        f'<aside class="my-7 rounded-r-lg border-l-[3px] bg-zinc-50 px-5 py-px '
        f'dark:bg-zinc-900/60 {colour}">{head}\n'
    )


def _tabset(self: Any, tokens: list[Token], idx: int, _options: Any, _env: Any) -> str:
    return '<div data-tabset class="my-7">\n' if tokens[idx].nesting == 1 else "</div>\n"


MD = MarkdownIt("commonmark", {"html": True, "highlight": _highlight}).enable(
    ["table", "strikethrough"]
)
anchors_plugin(MD, min_level=2, max_level=4, slug_func=slugify)
container_plugin(MD, "callout", validate=lambda params, *_: "{.callout-" in params, render=_callout)
container_plugin(
    MD, "tabset", validate=lambda params, *_: "{.panel-tabset" in params, render=_tabset
)


def render_markdown(source: str, root: str) -> tuple[str, str, list[dict[str, Any]]]:
    """Return (title, body html, table of contents) for one page's markdown."""
    source = TERMSHOW.sub(
        lambda m: f'<div class="not-prose my-7 max-w-2xl overflow-hidden rounded-xl bg-[#0d1117] p-1 '
        f'ring-1 ring-zinc-900/10 dark:ring-white/10" data-cast="{m.group(1)}"></div>',
        source,
    )
    tokens = MD.parse(source)
    title, toc = "", []
    for i, tok in enumerate(tokens):
        if tok.type != "heading_open":
            continue
        text = tokens[i + 1].content
        plain = re.sub(r"`([^`]*)`", r"\1", text)
        if tok.tag == "h1" and not title:
            title = plain
        elif tok.tag in ("h2", "h3") and bool(tok.attrs.get("id")):
            toc.append({"id": tok.attrs["id"], "text": plain, "level": int(tok.tag[1])})
    body = MD.renderer.render(tokens, MD.options, {})
    body = MD_LINK.sub(lambda m: f'href="{page_href(m.group(1), root)}{m.group(2) or ""}"', body)
    body = VERDICT.sub(lambda m: f"<td>{VERDICT_MARK[m.group(1)]}{m.group(1)}", body)
    return title, body, toc


def page_href(stem: str, root: str) -> str:
    if stem == "reference":
        return f"{root}reference/index.html"
    return f"{root}index.html" if stem == "index" else f"{root}user-guide/{stem}.html"


# ─── API reference ───────────────────────────────────────────────────────────────


def _code(code: str, lang: str = "python") -> str:
    return f'<div class="not-prose my-4">{_highlight(code, lang, "")}</div>'.replace(
        '<pre class="highlight">',
        '<pre class="highlight overflow-x-auto rounded-xl border border-zinc-800 '
        'bg-[#0d1117] p-4 text-[13.5px] leading-relaxed text-zinc-100">',
    )


def _looks_like_code(text: str) -> bool:
    lines = [ln for ln in text.splitlines() if ln.strip()]
    return (
        bool(lines)
        and "```" not in text
        and any(
            ln.lstrip().startswith(("@", "def ", "with ", "import ", "from ", "assert ", ">>>"))
            for ln in lines
        )
    )


REST_ROLE = re.compile(r":(?:func|class|meth|attr|data|mod|exc|obj):`~?([^`]+)`")


def _docstring_md(text: str) -> str:
    """Docstrings are reST-flavoured; turn its inline roles into markdown code spans."""
    return REST_ROLE.sub(r"`\1`", text)


def render_sections(sections: list[dict[str, Any]]) -> str:
    out = []
    for s in sections:
        kind = s["kind"]
        if kind == "text":
            out.append(MD.render(_docstring_md(s["text"])))
        elif kind == "admonition":
            text = s["text"] or ""
            out.append(f"<h4>{html.escape(s['title'])}</h4>")
            out.append(_code(text) if _looks_like_code(text) else MD.render(text))
        elif kind == "examples":
            out.append("<h4>Examples</h4>")
            for sub, text in s["items"]:
                out.append(_code(text, "pycon") if sub == "examples" else MD.render(text))
        elif s.get("items"):
            label = {"parameters": "Parameters", "attributes": "Attributes"}.get(
                kind, kind.capitalize()
            )
            rows = []
            for item in s["items"]:
                name = item.get("name") or ""
                ann = item.get("annotation") or ""
                default = item.get("default")
                head = f"<code>{html.escape(name)}</code>" if name else ""
                if ann:
                    sep = " " if name else ""
                    head += f'{sep}<span class="font-mono text-xs text-zinc-500">{html.escape(ann)}</span>'
                if default:
                    head += (
                        f' <span class="font-mono text-xs text-zinc-500">= '
                        f"{html.escape(default)}</span>"
                    )
                rows.append(
                    f'<div class="py-3"><dt>{head}</dt>'
                    f'<dd class="!mt-1 !pl-0 [&>p]:!my-0">{MD.render(item.get("description") or "")}</dd></div>'
                )
            out.append(f"<h4>{label}</h4>")
            out.append(
                '<dl class="not-prose divide-y divide-zinc-200 text-[0.95rem] '
                "dark:divide-zinc-800 [&_code]:font-mono [&_code]:text-sm "
                "[&_code]:font-semibold [&_code]:text-zinc-950 dark:[&_code]:text-white "
                '[&_dd]:text-zinc-600 dark:[&_dd]:text-zinc-400">' + "".join(rows) + "</dl>"
            )
    return "\n".join(out)


def _signature_block(obj: dict[str, Any]) -> str:
    sig = obj.get("signature")
    if not sig:
        return ""
    return _code(sig)


def render_object(obj: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    kind = {"class": "class", "function": "function", "attribute": "object", "module": "module"}[
        obj["kind"]
    ]
    source = f'<a href="{obj["source"]}" class="text-sm">Source</a>' if obj.get("source") else ""
    parts = [
        f'<h1 id="{obj["name"]}" class="font-mono !text-3xl">{html.escape(obj["name"])}</h1>',
        f'<p class="!mt-0 flex gap-4 text-sm text-zinc-500"><span>{kind} '
        f"<code>rustest.{html.escape(obj['name'])}</code></span>{source}</p>",
        _signature_block(obj),
        render_sections(obj["sections"]),
    ]
    toc = []
    members = obj.get("members") or []
    if members:
        parts.append('<h2 id="members">Members</h2>')
        toc.append({"id": "members", "text": "Members", "level": 2})
        for m in members:
            anchor = f"{obj['name']}.{m['name']}"
            parts.append(
                f'<h3 id="{anchor}" class="font-mono">{html.escape(m["name"])}</h3>'
                + _signature_block(m)
                + render_sections(m["sections"])
            )
            toc.append({"id": anchor, "text": m["name"], "level": 3})
    return "\n".join(parts), toc


def reference_groups(objects: list[dict[str, Any]], root: str) -> list[dict[str, Any]]:
    # An outcome is an exception class, or a subclass of one (`XFailed(Failed)`).
    outcomes: set[str] = set()
    for _ in range(3):
        for o in objects:
            bases = [b.rsplit(".", 1)[-1] for b in o.get("bases", [])]
            if any("Exception" in b or b.endswith("Error") or b in outcomes for b in bases):
                outcomes.add(o["name"])

    def is_outcome(o: dict[str, Any]) -> bool:
        return o["name"] in outcomes

    buckets = [
        ("Functions and decorators", [o for o in objects if o["kind"] != "class"]),
        ("Classes", [o for o in objects if o["kind"] == "class" and not is_outcome(o)]),
        ("Test outcomes", [o for o in objects if o["kind"] == "class" and is_outcome(o)]),
    ]
    return [
        {
            "title": title,
            "items": [
                {"title": o["name"], "href": f"{root}reference/{o['name']}.html"}
                for o in sorted(items, key=lambda o: o["name"].lower())
            ],
        }
        for title, items in buckets
        if items
    ]


# ─── Build ───────────────────────────────────────────────────────────────────────


def _cast(termshow: Path) -> str:
    """A `.termshow` recording as asciicast v2, the format asciinema-player reads."""
    lines = termshow.read_text(encoding="utf-8").splitlines()
    header = json.loads(lines[0])
    term = header.get("term", {})
    cast = {
        "version": 2,
        "width": term.get("cols", 80),
        "height": term.get("rows", 24),
        "title": header.get("title", ""),
        # GitHub's dark palette, the same one the code blocks use.
        "theme": {
            "fg": "#e6edf3",
            "bg": "#0d1117",
            "palette": "#484f58:#ff7b72:#3fb950:#d29922:#58a6ff:#bc8cff:#39c5cf:#b1bac4:"
            "#6e7681:#ffa198:#56d364:#e3b341:#79c0ff:#d2a8ff:#56d4dd:#ffffff",
        },
    }
    events = [ln for ln in lines[1:] if ln.strip()]
    clock, out = 0.0, [json.dumps(cast)]
    for line in events:
        delta, kind, data = json.loads(line)
        clock += delta
        out.append(json.dumps([round(clock, 6), kind, data]))
    return "\n".join(out) + "\n"


# ─── Home page data ──────────────────────────────────────────────────────────────

# The suites table in performance.md grades fastapi on its engine-only run. As a user runs
# it, the session is handed to pytest and matches; the page's scoreboard says so, and the
# home page shows the scoreboard.
AS_A_USER_RUNS_IT = {"fastapi": ("MATCH", "3,289 ids; its plugin sends the run to pytest")}
SUITE_ROW = re.compile(r"^\| \d+ \| ([\w-]+) \| (MATCH|EXPLAINED|DIVERGE) \|.*\| ([^|]+) \|$", re.M)


def suites() -> list[dict[str, str]]:
    """The sixteen-suite sweep, read from the table that documents it."""
    text = (GUIDE / "performance.md").read_text(encoding="utf-8")
    rows: list[dict[str, str]] = []
    for name, verdict, note in SUITE_ROW.findall(text):
        verdict, note = AS_A_USER_RUNS_IT.get(name, (verdict, note))
        rows.append({"name": name, "verdict": verdict, "note": MD.renderInline(note.strip())})
    return rows


TIMINGS = ROOT / "conformance" / "real" / "timings.json"


def timings() -> dict[str, Any]:
    """The home page's race and speed chart, from ``python -m conformance.bench.real_timings``.

    Rows run by rustest come first, fastest first-run ratio at the top; a suite handed to
    pytest comes last. The hero races the median row, so it is neither the best case nor
    the worst. ``scale`` is how far past pytest's time the chart reaches: the longest
    rustest bar, capped so one slow outlier cannot squeeze every other row. A bar past the
    cap runs to the edge and fades out; its row's text gives the true figure.
    """
    if not TIMINGS.exists():
        return {"suites": []}
    data = json.loads(TIMINGS.read_text(encoding="utf-8"))
    runs = ("first", "second")
    for row in data["suites"]:
        row["ratio"] = {k: row["pytest"][k] / row["rustest"][k] for k in runs}
    ran = sorted(
        (r for r in data["suites"] if not r["handed_to_pytest"]),
        key=lambda r: r["ratio"]["first"],
        reverse=True,
    )
    data["scale"] = min(1.25, max(1.0, *(1 / r["ratio"][k] for r in ran for k in runs)))
    data["hero"] = ran[len(ran) // 2]
    data["suites"] = ran + [r for r in data["suites"] if r["handed_to_pytest"]]
    return data


def _tailwind(dest: Path) -> None:
    exe = shutil.which("tailwindcss", path=str(Path(sys.executable).parent)) or shutil.which(
        "tailwindcss"
    )
    if exe is None:
        raise SystemExit("tailwindcss not found: run through `uv run --group docs`")
    env = {**os.environ, "TAILWINDCSS_VERSION": TAILWIND_VERSION}
    subprocess.run(
        [exe, "-i", str(SITE / "styles.css"), "-o", str(dest), "--minify"],
        check=True,
        env=env,
        cwd=SITE,
        capture_output=True,
    )


def build() -> None:
    started = time.perf_counter()
    nav = tomllib.loads((SITE / "nav.toml").read_text(encoding="utf-8"))
    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(SITE / "templates"),
        autoescape=True,
        undefined=jinja2.StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )

    tmp = OUT.with_name("_site.tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    shutil.copytree(SITE / "static", tmp)
    (tmp / "user-guide").mkdir()
    (tmp / "reference").mkdir()
    (tmp / "casts").mkdir()

    # Guide pages, in sidebar order; a page missing from nav.toml still builds.
    order = [p["page"] for s in nav["section"] for p in s["pages"]]
    labels = {p["page"]: p["title"] for s in nav["section"] for p in s["pages"]}
    unlisted = sorted(p.name for p in GUIDE.glob("*.md") if p.name not in labels)
    pages = order + unlisted
    search: list[dict[str, str]] = []
    full_text: list[str] = []

    def groups(root: str) -> list[dict[str, Any]]:
        return [
            {
                "title": s["title"],
                "items": [
                    {"title": p["title"], "href": page_href(Path(p["page"]).stem, root)}
                    for p in s["pages"]
                ],
            }
            for s in nav["section"]
        ]

    for i, name in enumerate(pages):
        stem = Path(name).stem
        source = (GUIDE / name).read_text(encoding="utf-8")
        full_text.append(source)
        home = stem == "index"
        root = "" if home else "../"
        title, body, toc = render_markdown(source, root)
        title = title or labels.get(name, stem)
        href = page_href(stem, root)
        crumb = next(
            (s["title"] for s in nav["section"] if name in [p["page"] for p in s["pages"]]), ""
        )

        def link(j: int, root: str = root) -> dict[str, str] | None:
            if 0 <= j < len(order):
                return {"title": labels[order[j]], "href": page_href(Path(order[j]).stem, root)}
            return None

        if home:
            out_html = env.get_template("home.html").render(
                root=root,
                title="rustest",
                description=None,
                sidebar=False,
                section="home",
                timings=timings(),
                suites=suites(),
            )
            (tmp / "index.html").write_text(out_html, encoding="utf-8")
        else:
            idx = order.index(name) if name in order else -1
            out_html = env.get_template("page.html").render(
                root=root,
                title=title,
                description=None,
                sidebar=True,
                section="guide",
                body=body,
                toc_entries=toc,
                sidebar_groups=groups(root),
                current=href,
                crumb=crumb,
                prev=link(idx - 1) if idx >= 0 else None,
                next=link(idx + 1) if idx >= 0 else None,
            )
            (tmp / "user-guide" / f"{stem}.html").write_text(out_html, encoding="utf-8")
        url = "index.html" if home else f"user-guide/{stem}.html"
        search.append({"title": labels.get(name, title), "page": "Guide", "url": url})
        for e in toc:
            search.append(
                {"title": e["text"], "page": labels.get(name, title), "url": f"{url}#{e['id']}"}
            )

    # The API reference.
    objects = api_json.collect()
    root = "../"
    ref_groups = reference_groups(objects, root)
    index_body = [
        "<h1>API reference</h1>",
        "<p>Everything <code>rustest</code> exports, generated from the source's docstrings on "
        "every build. Most of it mirrors pytest's API under the same names.</p>",
    ]
    for g in ref_groups:
        index_body.append(f'<h2 id="{slugify(g["title"])}">{g["title"]}</h2>')
        index_body.append('<ul class="not-prose grid gap-x-8 gap-y-1 sm:grid-cols-2">')
        for item, obj in (
            (it, next(o for o in objects if o["name"] == it["title"])) for it in g["items"]
        ):
            summary = next(
                (s["text"] for s in obj["sections"] if s["kind"] == "text" and s["text"].strip()),
                "",
            )
            first = summary.strip().split("\n\n")[0].replace("\n", " ")
            summary = MD.renderInline(_docstring_md(first))
            index_body.append(
                f'<li class="py-2"><a class="font-mono font-semibold text-oxide-700 hover:underline '
                f'dark:text-oxide-400" href="{item["href"]}">{item["title"]}</a>'
                f'<p class="mt-0.5 line-clamp-2 text-sm text-zinc-600 dark:text-zinc-400">{summary}</p></li>'
            )
        index_body.append("</ul>")
    (tmp / "reference" / "index.html").write_text(
        env.get_template("page.html").render(
            root=root,
            title="API reference",
            description=None,
            sidebar=True,
            section="reference",
            body="\n".join(index_body),
            toc_entries=[
                {"id": slugify(g["title"]), "text": g["title"], "level": 2} for g in ref_groups
            ],
            sidebar_groups=ref_groups,
            current=f"{root}reference/index.html",
            crumb="",
            prev=None,
            next=None,
        ),
        encoding="utf-8",
    )
    search.append({"title": "API reference", "page": "Reference", "url": "reference/index.html"})
    for obj in objects:
        body, toc = render_object(obj)
        href = f"{root}reference/{obj['name']}.html"
        (tmp / "reference" / f"{obj['name']}.html").write_text(
            env.get_template("page.html").render(
                root=root,
                title=obj["name"],
                description=None,
                sidebar=True,
                section="reference",
                body=body,
                toc_entries=toc,
                sidebar_groups=ref_groups,
                current=href,
                crumb="API reference",
                prev=None,
                next=None,
            ),
            encoding="utf-8",
        )
        url = f"reference/{obj['name']}.html"
        search.append({"title": obj["name"], "page": "API reference", "url": url})
        for m in obj.get("members") or []:
            search.append(
                {
                    "title": f"{obj['name']}.{m['name']}",
                    "page": "API reference",
                    "url": f"{url}#{obj['name']}.{m['name']}",
                }
            )

    for termshow in DEMOS.glob("*.termshow"):
        (tmp / "casts" / f"{termshow.stem}.cast").write_text(_cast(termshow), encoding="utf-8")

    (tmp / "search.json").write_text(json.dumps(search), encoding="utf-8")
    (tmp / "pygments.css").write_text(
        HtmlFormatter(style=CODE_STYLE).get_style_defs(".highlight"), encoding="utf-8"
    )
    llms = ["# rustest", "", "> Run your existing pytest suite unchanged.", ""]
    llms += [f"- [{labels.get(p, p)}](user-guide/{Path(p).stem}.html)" for p in pages]
    (tmp / "llms.txt").write_text("\n".join(llms) + "\n", encoding="utf-8")
    (tmp / "llms-full.txt").write_text("\n\n".join(full_text), encoding="utf-8")
    for old, new in OLD_URLS.items():
        stub = tmp / old / "index.html"
        stub.parent.mkdir(parents=True, exist_ok=True)
        target = "../" * old.count("/") + new
        stub.write_text(
            f'<!DOCTYPE html><meta charset="utf-8"><title>Moved</title>'
            f'<link rel="canonical" href="{target}">'
            f'<meta http-equiv="refresh" content="0; url={target}">'
            f'<p>This page moved to <a href="{target}">{target}</a>.</p>\n',
            encoding="utf-8",
        )
    _tailwind(tmp / "site.css")

    # Sync rather than swap directories: on Windows a directory the dev server has files
    # open in cannot be removed or renamed over.
    shutil.copytree(tmp, OUT, dirs_exist_ok=True)
    fresh = {p.relative_to(tmp) for p in tmp.rglob("*")}
    for stale in sorted(OUT.rglob("*"), reverse=True):
        if stale.relative_to(OUT) not in fresh:
            stale.rmdir() if stale.is_dir() else stale.unlink()
    shutil.rmtree(tmp, ignore_errors=True)
    took = time.perf_counter() - started
    print(f"built {len(pages)} pages and {len(objects)} reference entries in {took:.1f}s -> {OUT}")


# ─── Serve ───────────────────────────────────────────────────────────────────────


def _snapshot() -> dict[Path, float]:
    watched = [GUIDE, SITE / "templates", SITE / "static", DEMOS, ROOT / "python" / "rustest"]
    files = [
        SITE / "styles.css",
        SITE / "nav.toml",
        Path(__file__),
        ROOT / "scripts" / "api_json.py",
    ]
    for d in watched:
        files += [p for p in d.rglob("*") if p.is_file() and "__pycache__" not in p.parts]
    return {p: p.stat().st_mtime for p in files if p.exists()}


def serve(port: int = 3000) -> None:
    build()

    class Quiet(SimpleHTTPRequestHandler):
        @override
        def log_message(self, format: str, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", port), partial(Quiet, directory=str(OUT)))
    Thread(target=server.serve_forever, daemon=True).start()
    print(f"serving http://localhost:{port}/  (rebuilds on change; Ctrl+C to stop)")
    seen = _snapshot()
    try:
        while True:
            time.sleep(1)
            now = _snapshot()
            if now != seen:
                seen = now
                try:
                    build()
                except Exception as exc:  # keep serving the last good build
                    print(f"build failed: {exc}", file=sys.stderr)
    except KeyboardInterrupt:
        server.shutdown()


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else "build"
    if command == "serve":
        serve()
    elif command == "build":
        build()
    else:
        raise SystemExit(f"usage: build_site.py [build|serve], not {command!r}")

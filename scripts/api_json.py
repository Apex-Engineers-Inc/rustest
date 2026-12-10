"""Write the API reference data the documentation site renders.

    python scripts/api_json.py site/src/lib/generated/api.json

griffe reads ``python/rustest`` statically -- nothing is imported, so the compiled extension
does not have to be built -- and parses each docstring in Google style. The site prerenders
one page per public name from this file, which is regenerated on every build, so the
reference cannot drift from the code.

"Public" is ``rustest.__all__``. A name added there gets a page on the next build; one
removed loses it.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

import griffe

ROOT = Path(__file__).resolve().parent.parent
REPO = "https://github.com/Apex-Engineers-Inc/rustest/blob/main"

# `main` is the console-script entry point; it is exported for `python -m rustest`, not
# for anyone to call.
SKIP = {"main"}


def _section(section: griffe.DocstringSection) -> dict[str, Any]:
    kind = section.kind.value
    value = section.value
    if kind == "text":
        return {"kind": "text", "text": value}
    if kind in ("parameters", "other parameters", "attributes"):
        return {
            "kind": "parameters" if kind != "attributes" else "attributes",
            "items": [
                {
                    "name": p.name,
                    "annotation": str(p.annotation) if p.annotation else None,
                    "default": str(p.default) if getattr(p, "default", None) else None,
                    "description": p.description,
                }
                for p in value
            ],
        }
    if kind in ("returns", "yields", "raises", "warns"):
        return {
            "kind": kind,
            "items": [
                {
                    "name": getattr(r, "name", "") or "",
                    "annotation": str(r.annotation) if r.annotation else None,
                    "description": r.description,
                }
                for r in value
            ],
        }
    if kind == "examples":
        return {"kind": "examples", "items": [[k.value, text] for k, text in value]}
    if kind == "admonition":
        return {"kind": "admonition", "title": section.title or "", "text": value.description}
    return {"kind": "text", "text": str(value)}


def _signature(obj: griffe.Object) -> str | None:
    func = obj
    if isinstance(obj, griffe.Class):
        init = obj.members.get("__init__")
        if not isinstance(init, griffe.Function):
            return f"{obj.name}()"
        func = init
    if not isinstance(func, griffe.Function):
        return None
    parts: list[str] = []
    star_done = False
    for p in func.parameters:
        if p.name in ("self", "cls") and func is not obj:
            continue
        kind = p.kind.value if p.kind else ""
        if kind == "keyword-only" and not star_done:
            parts.append("*")
            star_done = True
        prefix = {"variadic positional": "*", "variadic keyword": "**"}.get(kind, "")
        if kind == "variadic positional":
            star_done = True
        text = prefix + p.name
        if p.annotation:
            text += f": {p.annotation}"
        if p.default is not None:
            text += f" = {p.default}" if p.annotation else f"={p.default}"
        parts.append(text)
    ret = f" -> {func.returns}" if isinstance(obj, griffe.Function) and bool(func.returns) else ""
    one_line = f"{obj.name}({', '.join(parts)}){ret}"
    if len(one_line) <= 80:
        return one_line
    # Black's layout: one parameter per line once the signature stops fitting.
    lines = "".join(f"    {p},\n" for p in parts)
    return f"{obj.name}(\n{lines}){ret}"


def _entry(obj: griffe.Object, *, name: str | None = None) -> dict[str, Any]:
    doc = obj.docstring
    sections = [_section(s) for s in doc.parse(griffe.Parser.google)] if doc else []
    source = None
    if obj.relative_filepath and bool(obj.lineno):
        rel = (Path("python") / obj.relative_filepath).as_posix()
        source = f"{REPO}/{rel}#L{obj.lineno}-L{obj.endlineno or obj.lineno}"
    signature = _signature(obj)
    if bool(signature) and bool(name) and name != obj.name:
        # An exported alias (`FixtureRequest = SubRequest`): show the name users import.
        signature = name + signature[len(obj.name) :]
    entry: dict[str, Any] = {
        "name": name or obj.name,
        "path": obj.path,
        "kind": obj.kind.value,
        "signature": signature,
        "sections": sections,
        "source": source,
    }
    if isinstance(obj, griffe.Class):
        entry["bases"] = [str(b) for b in obj.bases]
        entry["members"] = [
            _entry(m)
            for m in obj.members.values()
            if isinstance(m, griffe.Object)
            and not m.name.startswith("_")
            and m.kind.value in ("function", "attribute")
            and (bool(m.docstring) or m.kind.value == "function")
        ]
    return entry


def collect() -> list[dict[str, Any]]:
    """One entry per name in ``rustest.__all__``, in that order."""
    package = griffe.load(
        "rustest",
        search_paths=[str(ROOT / "python")],
        docstring_parser=griffe.Parser.google,
        resolve_aliases=True,
        resolve_external=False,
    )
    exports = [str(n) for n in (package.exports or [])]
    objects = []
    for name in exports:
        if name in SKIP:
            continue
        member = package.members[name]
        target = member.final_target if isinstance(member, griffe.Alias) else member
        # `approx` is both an exported function and the submodule defining it; griffe
        # hands back the module, and the page belongs to the function.
        if isinstance(target, griffe.Module) and name in target.members:
            inner = target.members[name]
            target = inner.final_target if isinstance(inner, griffe.Alias) else inner
        entry = _entry(target, name=name)
        # `mark = MarkGenerator()`: an instance documents nothing itself, its class does.
        if isinstance(target, griffe.Attribute) and not bool(target.docstring):
            call = re.fullmatch(r"(\w+)\(\)", str(target.value or ""))
            cls = (
                target.parent.members.get(call.group(1))
                if call and target.parent is not None
                else None
            )
            if isinstance(cls, griffe.Class):
                from_class = _entry(cls)
                entry["sections"] = from_class["sections"]
                entry["members"] = from_class["members"]
        objects.append(entry)
    return objects


def main(out: str) -> int:
    objects = collect()
    path = Path(out)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"objects": objects}, indent=1), encoding="utf-8")
    print(f"api_json: {len(objects)} objects -> {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "site/src/lib/generated/api.json"))

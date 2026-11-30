#!/usr/bin/env python3
# Copyright 2026 Avunu LLC (avu.nu)
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
"""Measure how much of llamaindex_document_import is the same code as the Frappe app.

llamaindex_document_import is a port of Avunu/llamaindex_integration. Its services keep
the Frappe modules' names and function names, so each top-level function, class and
constant can be compared with its Frappe counterpart. They are compared as parsed code
(the AST), so indentation, line wrapping and comments do not count. A name is:

- identical: the same code and the same docstring;
- same code: the same code, with a different docstring;
- env only: the same code once Odoo's env parameter is taken out, and
  frappe.get_meta(...) is read as get_meta(env, ...);
- changed: different code;
- Frappe only, or Odoo only.

The report decides what moves next into the shared library, Avunu/llamaindex-edi. The
client, the schema rules and the pure helpers are already there, and both apps import
them, so only the files that are still ported are compared. It is not a CI gate.

Usage: tools/check_frappe_parity.py --frappe <checkout of Avunu/llamaindex_integration>
"""

import argparse
import ast
import inspect
import os
import sys
from pathlib import Path

ADDON = Path(__file__).resolve().parent.parent / "llamaindex_document_import"
FRAPPE_PACKAGE = "llamaindex_integration"

# Odoo file (in the addon) to Frappe file (in the app's package).
PAIRS = {
    "services/entity_resolver.py": "services/entity_resolver.py",
    "services/document_creator.py": "services/document_creator.py",
    "services/tasks.py": "tasks.py",
}

# Imports differ by framework, and are not code that could be shared.
_SKIPPED = (ast.Import, ast.ImportFrom)


def definitions(path: Path) -> dict[str, tuple[ast.AST, int]]:
    """Top-level functions, classes and assigned names, with their line counts."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: dict[str, tuple[ast.AST, int]] = {}
    for node in tree.body:
        if isinstance(node, _SKIPPED):
            continue
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            names = [node.name]
        elif isinstance(node, ast.Assign):
            names = [t.id for t in node.targets if isinstance(t, ast.Name)]
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names = [node.target.id]
        else:
            continue
        lines = (node.end_lineno or node.lineno) - node.lineno + 1
        for name in names:
            found[name] = (node, lines)
    return found


def _without_docstrings(node: ast.AST) -> ast.AST:
    node = ast.parse(ast.unparse(node))
    for sub in ast.walk(node):
        body = getattr(sub, "body", None)
        if (
            isinstance(sub, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
            and body
            and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)
        ):
            sub.body = body[1:] or [ast.Pass()]
    return node


def _dump(node: ast.AST) -> str:
    """The node's code. Docstrings are cleaned, so tabs and spaces compare equal."""
    node = ast.parse(ast.unparse(node))
    for sub in ast.walk(node):
        body = getattr(sub, "body", None)
        if (
            isinstance(sub, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
            and body
            and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)
        ):
            body[0].value.value = inspect.cleandoc(body[0].value.value)
    return ast.dump(node, include_attributes=False)


class _WithoutEnv(ast.NodeTransformer):
    """Take Odoo's env out: env parameters and env arguments, and frappe.get_meta."""

    def visit_arguments(self, node: ast.arguments) -> ast.arguments:
        self.generic_visit(node)
        node.args = [arg for arg in node.args if arg.arg != "env"]
        return node

    def visit_Call(self, node: ast.Call) -> ast.Call:
        self.generic_visit(node)
        node.args = [arg for arg in node.args if not _is_env(arg)]
        if isinstance(node.func, ast.Attribute) and isinstance(
            node.func.value, ast.Name
        ):
            if (node.func.value.id, node.func.attr) == ("frappe", "get_meta"):
                node.func = ast.Name(id="get_meta", ctx=ast.Load())
        return node


def _is_env(node: ast.AST) -> bool:
    return (isinstance(node, ast.Name) and node.id == "env") or (
        isinstance(node, ast.Attribute) and node.attr == "env"
    )


def _env_free(node: ast.AST) -> str:
    tree = _WithoutEnv().visit(ast.parse(ast.unparse(_without_docstrings(node))))
    return ast.dump(tree, include_attributes=False)


def compare(odoo: Path, frappe: Path) -> list[tuple[str, str, int]]:
    """(name, verdict, Frappe line count, or the Odoo one for an Odoo-only name)."""
    ours, theirs = definitions(odoo), definitions(frappe)
    rows = []
    for name, (node, lines) in theirs.items():
        if name not in ours:
            rows.append((name, "Frappe only", lines))
            continue
        other = ours[name][0]
        if _dump(node) == _dump(other):
            verdict = "identical"
        elif _dump(_without_docstrings(node)) == _dump(_without_docstrings(other)):
            verdict = "same code"
        elif _env_free(node) == _env_free(other):
            verdict = "env only"
        else:
            verdict = "changed"
        rows.append((name, verdict, lines))
    rows += [
        (name, "Odoo only", lines)
        for name, (_n, lines) in ours.items()
        if name not in theirs
    ]
    return rows


VERDICTS = ("identical", "same code", "env only", "changed", "Frappe only", "Odoo only")


def _out(text: str = "") -> None:
    sys.stdout.write(f"{text}\n")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--frappe",
        default=os.environ.get("FRAPPE_LLAMAINDEX"),
        help="checkout of Avunu/llamaindex_integration (default: $FRAPPE_LLAMAINDEX)",
    )
    parser.add_argument(
        "--names", action="store_true", help="list every name, not only totals"
    )
    args = parser.parse_args()
    if not args.frappe:
        parser.error("give --frappe or set FRAPPE_LLAMAINDEX")
    package = Path(args.frappe) / FRAPPE_PACKAGE

    totals = dict.fromkeys(VERDICTS, 0)
    lines_by = dict.fromkeys(VERDICTS, 0)
    for odoo_file, frappe_file in PAIRS.items():
        rows = compare(ADDON / odoo_file, package / frappe_file)
        counts = {
            verdict: sum(1 for row in rows if row[1] == verdict) for verdict in VERDICTS
        }
        summary = ", ".join(f"{counts[v]} {v}" for v in VERDICTS if counts[v])
        _out(f"{odoo_file}: {summary}")
        if args.names:
            for name, verdict, lines in rows:
                _out(f"    {verdict:<12} {name} ({lines} lines)")
        for _name, verdict, lines in rows:
            totals[verdict] += 1
            lines_by[verdict] += lines

    compared = sum(lines_by[v] for v in VERDICTS if v != "Odoo only")
    same = lines_by["identical"] + lines_by["same code"]
    env_only = lines_by["env only"]
    _out()
    for verdict in VERDICTS:
        _out(f"{verdict:<12} {totals[verdict]:>4} names {lines_by[verdict]:>5} lines")
    if compared:
        _out(
            f"\n{same} of the {compared} Frappe lines compared are the same code in "
            f"Odoo ({100 * same / compared:.0f}%), and {env_only} more differ only by "
            f"the env parameter ({100 * (same + env_only) / compared:.0f}% together)."
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())

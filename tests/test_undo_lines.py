"""No undo line starts with a bare order: "Turn it on again." alone read as an instruction."""
import ast
from pathlib import Path

import tidewater_s3

ORDERS = ("Turn", "Add", "Change", "Stop", "Remove", "Make", "Choose")


def starts(node):
    """The first words of every text an expression can give: both sides of an if, the fixed start of an f-string."""
    if isinstance(node, ast.IfExp):
        return starts(node.body) + starts(node.orelse)
    if isinstance(node, ast.JoinedStr):
        return starts(node.values[0]) if node.values else []
    if isinstance(node, ast.BinOp):
        return starts(node.left)
    return [node.value] if isinstance(node, ast.Constant) and isinstance(node.value, str) else []


def undo_lines():
    for path in sorted(Path(tidewater_s3.__file__).parent.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.keyword) and node.arg == "undo":
                value, line = node.value, node.value.lineno
            elif isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "undo" for t in node.targets):
                value, line = node.value, node.lineno
            else:
                continue
            for text in starts(value):
                yield f"{path.name}:{line}", text


def test_no_undo_line_starts_with_a_bare_order():
    lines = list(undo_lines())
    assert len(lines) > 15      # the search still finds them
    assert [(at, text) for at, text in lines if text.split(" ")[0].rstrip(".,:;") in ORDERS] == []

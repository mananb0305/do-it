"""The speed path must be general: no constant in it may come from an app or from a fixture that measures it."""
import ast
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src" / "do_it"
sys.path.insert(0, str(ROOT / "scripts"))
import click_grid  # noqa: E402
import dots_grid  # noqa: E402

REFLEX = sorted((SRC / "reflex").glob("*.py"))
HELPERS = [SRC / "capture" / "color.py", SRC / "safety" / "scope.py"]
STRUCTURAL = {0, 1, 2}
UNKNOWN_HERE = re.compile(r"linux|scripts|live|atspi|desk\b|app\b")
FIXTURE_WORDS = re.compile(r"grid|\bdots?\b|\bcells?\b|\blit\b|#[0-9a-f]{6}\b", re.I)
CLICK_GRID_COLORS = [(0.12, 0.44, 0.92), (0.9, 0.9, 0.9), click_grid.LIT, click_grid.IDLE, click_grid.BOARD]
COLORS = [*CLICK_GRID_COLORS, *dots_grid.HOT, *dots_grid.MUTED, dots_grid.BOARD]
SIZES = {click_grid.CELL, click_grid.WIDTH, click_grid.HEIGHT, dots_grid.WIDTH, dots_grid.HEIGHT, dots_grid.COUNT,
         *dots_grid.RADIUS, round(click_grid.CELL / 1.5)}


def docstrings(tree):
    return {id(n.body[0].value) for n in ast.walk(tree)
            if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef)) and n.body
            and isinstance(n.body[0], ast.Expr)}


def numbers(node):
    return [n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and type(n.value) in (int, float)]


def fixture_constants(source):
    tree = ast.parse(source)
    docs = docstrings(tree)
    found = [f"size {v}" for v in numbers(tree) if v in SIZES]
    for node in ast.walk(tree):
        if isinstance(node, (ast.Tuple, ast.List)):
            v = numbers(node)
            for c in COLORS:
                if len(v) == 3 and (max(abs(a - b) for a, b in zip(v, c)) < 0.01
                                    or max(abs(a - 255 * b) for a, b in zip(v, c)) < 2):
                    found.append(f"colour {v}")
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs \
                and FIXTURE_WORDS.search(node.value):
            found.append(f"text {node.value!r}")
    return found


def app_constants(source):
    tree = ast.parse(source)
    found = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [a.name for a in node.names] + [getattr(node, "module", None) or ""]
            found += [f"import {n}" for n in names if UNKNOWN_HERE.search(n)]
    tree.body = [n for n in tree.body if not (isinstance(n, ast.ClassDef) and n.name == "Tuning")]
    return found + [f"number {v}" for v in numbers(tree) if v not in STRUCTURAL]


@pytest.mark.parametrize("path", REFLEX, ids=lambda p: p.name)
def test_the_reflex_code_knows_no_app_and_no_number_outside_its_tuning(path):
    assert app_constants(path.read_text()) == []


@pytest.mark.parametrize("path", REFLEX + HELPERS, ids=lambda p: p.name)
def test_nothing_in_the_speed_path_comes_from_a_fixture(path):
    assert fixture_constants(path.read_text()) == []


@pytest.mark.parametrize("planted", [
    "BLUE = (30, 112, 235)", "LIT = (0.12, 0.44, 0.92)", "CELL = 150", "SIDE = 100", "name = 'click_grid'",
    "color = '#1e70eb'", "hot = [0.98, 0.72, 0.1]",
])
def test_the_fixture_scan_catches_a_planted_constant(planted):
    assert fixture_constants(planted)


@pytest.mark.parametrize("planted", ["x = y + 37", "if w > 0.7: pass", "from ..linux.hyprland import ask",
                                     "import do_it.linux.atspi"])
def test_the_app_scan_catches_a_planted_constant(planted):
    assert app_constants(planted)


def calls(name):
    out = []
    for path in SRC.rglob("*.py"):
        for fn in ast.walk(ast.parse(path.read_text())):
            if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                out += [(path.relative_to(SRC).as_posix(), fn.name) for n in ast.walk(fn)
                        if isinstance(n, ast.Call) and ast.unparse(n.func).split(".")[-1] == name]
    return out


def test_only_a_line_a_model_sent_can_make_an_order():
    assert calls("Order") == [("reflex/__init__.py", "parse")]
    assert [c for c in calls("parse") if c[0] not in ("reflex/__init__.py",)] == [("server/dispatch.py", "standing_order")]
    assert calls("Running") == [("server/session.py", "arm")]

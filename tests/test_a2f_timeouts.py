"""a2f/server.py runs on Python 3.10 (the image's Ubuntu 22.04), where ``asyncio.wait_for`` raises
``asyncio.TimeoutError``, a different class from the builtin ``TimeoutError`` until 3.11.

The tests run on a newer Python, where the two are one class, so a timeout caught as the builtin alone
passes here and escapes in the image: a wedged worker is kept, and a busy or silent client gets an
internal-error close instead of its refusal. So the source is checked instead.
"""

from __future__ import annotations

import ast
import asyncio
import importlib.util
from pathlib import Path

import pytest

SERVER = Path(__file__).parent.parent / "a2f" / "server.py"


def test_every_timeout_is_caught_as_both_classes() -> None:
    bare = _lone_timeouts(SERVER.read_text(encoding="utf-8"))
    assert bare == [], f"a2f/server.py names one TimeoutError class alone on lines {bare}: catch TIMEOUT"


def _lone_timeouts(source: str) -> list[int]:
    """Lines naming a TimeoutError class outside the TIMEOUT tuple: bare (``TimeoutError``), qualified
    (``asyncio.TimeoutError``, ``builtins.TimeoutError``), imported under any name (``from asyncio import
    TimeoutError as TE``) or looked up by string (``getattr(asyncio, "TimeoutError")``), each of which is only one
    of the two classes on 3.10."""
    tree = ast.parse(source)
    aliases = {
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
        if alias.name == "TimeoutError"
    }
    return sorted(
        {
            node.lineno
            for node in ast.walk(tree)
            if (
                (isinstance(node, ast.Name) and node.id in aliases | {"TimeoutError"})
                or (isinstance(node, ast.Attribute) and node.attr == "TimeoutError")
                or (isinstance(node, ast.ImportFrom) and any(a.name == "TimeoutError" for a in node.names))
                or (isinstance(node, ast.Constant) and node.value == "TimeoutError")
            )
            and not _is_the_timeout_tuple(tree, node)
        }
    )


@pytest.mark.parametrize(
    ("source", "lines"),
    [
        ("import asyncio\nTIMEOUT = (TimeoutError, asyncio.TimeoutError)\n", []),
        ("import asyncio\nTIMEOUT: tuple = (TimeoutError, asyncio.TimeoutError)\n", []),
        ("try:\n    pass\nexcept TimeoutError:\n    pass\n", [3]),
        ("import asyncio\ntry:\n    pass\nexcept asyncio.TimeoutError:\n    pass\n", [4]),
        ("import builtins\ntry:\n    pass\nexcept (builtins.TimeoutError, OSError):\n    pass\n", [4]),
        ("from asyncio import TimeoutError as TE\ntry:\n    pass\nexcept TE:\n    pass\n", [1, 4]),
        ("from asyncio import TimeoutError\n", [1]),
        ("import asyncio\nTE = getattr(asyncio, 'TimeoutError')\n", [2]),
    ],
)
def test_the_guard_sees_a_qualified_timeout_too(source: str, lines: list[int]) -> None:
    assert _lone_timeouts(source) == lines


def test_the_timeout_tuple_holds_asyncio_s_class() -> None:
    spec = importlib.util.spec_from_file_location("a2f_server_timeouts", SERVER)
    assert spec is not None and spec.loader is not None
    server = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(server)
    assert asyncio.TimeoutError in server.TIMEOUT
    assert TimeoutError in server.TIMEOUT


def _is_the_timeout_tuple(tree: ast.Module, name: ast.AST) -> bool:
    for node in tree.body:
        # ``TIMEOUT = (...)`` and the annotated ``TIMEOUT: tuple = (...)`` are both the tuple.
        targets = (
            node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, ast.AnnAssign) else []
        )
        if any(isinstance(t, ast.Name) and t.id == "TIMEOUT" for t in targets) and node.value is not None:
            return any(child is name for child in ast.walk(node.value))
    return False

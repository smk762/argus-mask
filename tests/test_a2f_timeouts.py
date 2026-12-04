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

SERVER = Path(__file__).parent.parent / "a2f" / "server.py"


def test_every_timeout_is_caught_as_both_classes() -> None:
    tree = ast.parse(SERVER.read_text())
    bare = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Name) and node.id == "TimeoutError" and not _is_the_timeout_tuple(tree, node)
    ]
    assert bare == [], f"a2f/server.py names the builtin TimeoutError alone on lines {bare}: catch TIMEOUT"


def test_the_timeout_tuple_holds_asyncio_s_class() -> None:
    spec = importlib.util.spec_from_file_location("a2f_server_timeouts", SERVER)
    assert spec is not None and spec.loader is not None
    server = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(server)
    assert asyncio.TimeoutError in server.TIMEOUT
    assert TimeoutError in server.TIMEOUT


def _is_the_timeout_tuple(tree: ast.Module, name: ast.Name) -> bool:
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "TIMEOUT" for t in node.targets):
            return any(child is name for child in ast.walk(node.value))
    return False

"""The structure described in docs/architecture.md, checked so that it stays true."""

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "quartermaster"
MODULES = sorted(path for path in PACKAGE.rglob("*.py") if "__pycache__" not in path.parts)
LAYERS = {
    "vendor": -1,
    "system": 0,
    "logbook": 1, "radio": 1,
    "aircraft": 2, "alerts": 2,
    "lora": 3, "nodes": 3, "sdr": 3,
    "online": 4,
    "modes": 5,
    "ui": 6,
}
# Settings are checked against the catalogs they name (kinds of alert, tones, a JCMK core's address), read when a
# setting is loaded rather than when config is imported.
CALL_TIME = {("system/config.py", "alerts"), ("system/config.py", "nodes")}


def dotted(path):
    parts = list(path.relative_to(ROOT).with_suffix("").parts)
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def imports(path):
    """(module, line, at the top of the file) for every quartermaster module the file imports."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    top = {id(node) for node in tree.body}
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "quartermaster":
            found.append((node.module, node.lineno, id(node) in top))
        elif isinstance(node, ast.Import):
            found += [(alias.name, node.lineno, id(node) in top) for alias in node.names
                      if alias.name.split(".")[0] == "quartermaster"]
    return found


def layer(module):
    parts = module.split(".")
    return parts[1] if len(parts) > 2 or (len(parts) == 2 and parts[1] in LAYERS) else None


def test_every_package_has_a_place_in_the_layers():
    packages = {path.name for path in PACKAGE.iterdir() if (path / "__init__.py").is_file()}
    assert packages == set(LAYERS)
    assert not [path.name for path in PACKAGE.glob("*.py") if path.name not in ("__init__.py", "__main__.py")]


@pytest.mark.parametrize("path", MODULES, ids=lambda p: str(p.relative_to(PACKAGE)))
def test_every_module_says_what_it_is_for(path):
    assert ast.get_docstring(ast.parse(path.read_text(encoding="utf-8")))


@pytest.mark.parametrize("path", [p for p in MODULES if p.parent != PACKAGE], ids=lambda p: str(p.relative_to(PACKAGE)))
def test_a_package_imports_only_the_layers_below_it(path):
    own = path.relative_to(PACKAGE).parts[0]
    where = "/".join(path.relative_to(PACKAGE).parts)
    upward = []
    for module, line, at_top in imports(path):
        other = layer(module)
        if other is None or other == own or LAYERS[other] < LAYERS[own]:
            continue
        if (where, other) in CALL_TIME and not at_top:
            continue
        upward.append("%s:%d imports %s" % (where, line, module))
    assert upward == []


@pytest.mark.parametrize("path", MODULES, ids=lambda p: str(p.relative_to(PACKAGE)))
def test_imports_name_the_module_they_come_from(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    relative = [node.lineno for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.level]
    assert relative == []


@pytest.mark.parametrize("path", MODULES, ids=lambda p: str(p.relative_to(PACKAGE)))
def test_no_module_is_taken_half_loaded_from_another_thread(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    lookups = [node.lineno for node in ast.walk(tree)
               if isinstance(node, ast.Attribute) and node.attr == "modules"
               and isinstance(node.value, ast.Name) and node.value.id == "sys"]
    assert lookups == []


def test_the_radio_helper_stands_alone():
    """systemd runs it with `python3 -I` from /usr/lib/quartermaster, where the app's package is not importable."""
    path = ROOT / "packaging" / "radiod.py"
    assert imports(path) == []
    assert all(not isinstance(node, ast.ImportFrom) or not node.level
               for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))))


def test_the_layers_hold_across_whole_import_chains():
    """Nothing below the UI reaches a screen, even through other modules."""
    known = {dotted(path) for path in MODULES}
    graph = {}
    for path in MODULES:
        targets = set()
        for module, _, _ in imports(path):
            targets.add(module if module in known else module.rpartition(".")[0])
        graph[dotted(path)] = targets & known
    for start in [name for name in graph if layer(name) not in (None, "ui")]:
        seen, stack = set(), [start]
        while stack:
            name = stack.pop()
            if name not in seen:
                seen.add(name)
                stack.extend(graph.get(name, ()))
        assert not [name for name in seen if layer(name) == "ui"], start

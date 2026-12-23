"""Which part of TreeAudit may import which (docs/ARCHITECTURE.md, "Règles de dépendance").

The imports are read from the source, never executed. A new dependency
between packages makes this test fail until it is added to ALLOWED on
purpose, with the reason it is needed.
"""

from __future__ import annotations

import ast
from collections import defaultdict
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src" / "treeaudit"

# Package (or top-level module) -> what it may import. Inside one package,
# anything goes.
ALLOWED: dict[str, set[str]] = {
    "__main__": {"entry"},
    "entry": {"cli", "core"},
    "cli": {
        "app",
        "archive",
        "bench",
        "core",
        "db",
        "duplicates",
        "filters",
        "gateway",
        "organize",
        "parasites",
        "roots",
        "scanner",
        "shellcmd",
        "web",
    },
    "web": {
        "app",
        "archive",
        "compare",
        "core",
        "db",
        "duplicates",
        "filters",
        "organize",
        "parasites",
        "photos",
        "preview",
        "projects",
        "roots",
        "scanner",
        "shellcmd",
        "similar",
    },
    "gateway": {"core"},
    # The application layer (D-075): what an interface asks for, in plain
    # Python objects, whatever the interface (web pages today, a window next).
    "app": {
        "archive",
        "compare",
        "core",
        "db",
        "duplicates",
        "filters",
        "organize",
        "parasites",
        "photos",
        "preview",
        "projects",
        "roots",
        "scanner",
        "shellcmd",
        "similar",
    },
    "archive": {"core", "duplicates", "roots", "scanner"},
    # compare: two analyses side by side, from the index alone (D-079).
    "compare": set(),
    # db -> core: a node shows the size of core.sizes (D-047).
    "db": {"core", "scanner"},
    # projects: software is recognised by its content, as on the projects page (D-068).
    "duplicates": {"core", "db", "projects", "roots", "scanner", "shellcmd"},
    "filters": {"core", "db", "shellcmd"},
    # organize -> db: the plan reads the photo dates with the entries (D-071).
    "organize": {"core", "db", "duplicates", "shellcmd"},
    "parasites": {"core", "db", "scanner", "shellcmd"},
    # photos: the date a photo was taken (D-071). The reader needs nothing; the
    # job opens the files as duplicates do (TreeReader, disk order).
    "photos": {"core", "db", "duplicates", "roots", "scanner"},
    "preview": {"db", "duplicates"},
    "projects": {"parasites"},
    "roots": {"core"},
    "scanner": {"core", "db", "roots", "shellcmd"},
    # duplicates: images inside software or a git repository are protected (D-069).
    "similar": {"db", "duplicates"},
    "core": set(),
    "shellcmd": set(),
    "bench": set(),
}

# The interfaces and what starts them: the engine never depends on them.
INTERFACES = {"__main__", "entry", "cli", "web", "gateway"}

# The one accepted cycle: db stores the records scanner.models defines, and
# scanner.runner writes them through db. Moving the models to core would
# break it; not worth the churn while both packages change together.
ACCEPTED_CYCLES = {frozenset({"db", "scanner"})}


def _unit(module: str) -> str:
    """'core.sizes' -> 'core'; 'cli' -> 'cli'."""
    return module.split(".")[0]


def _imports() -> dict[str, set[str]]:
    found: dict[str, set[str]] = defaultdict(set)
    for path in SRC.rglob("*.py"):
        source = _unit(".".join(path.relative_to(SRC).with_suffix("").parts))
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            targets: list[str] = []
            if isinstance(node, ast.ImportFrom) and node.module:
                assert node.level == 0, f"{path}: relative import"
                if node.module == "treeaudit":
                    targets = [alias.name for alias in node.names]
                elif node.module.startswith("treeaudit."):
                    targets = [node.module.removeprefix("treeaudit.")]
            elif isinstance(node, ast.Import):
                targets = [
                    alias.name.removeprefix("treeaudit.")
                    for alias in node.names
                    if alias.name.startswith("treeaudit.")
                ]
            for target in targets:
                unit = _unit(target)
                if unit != source and ((SRC / unit).is_dir() or (SRC / f"{unit}.py").is_file()):
                    found[source].add(unit)
    return found


def test_every_package_is_listed() -> None:
    units = {p.name for p in SRC.iterdir() if p.is_dir() and (p / "__init__.py").exists()}
    units |= {p.stem for p in SRC.glob("*.py") if p.stem != "__init__"}
    assert units == set(ALLOWED)


def test_only_the_allowed_dependencies() -> None:
    unexpected = {
        f"{source} -> {target}"
        for source, targets in _imports().items()
        for target in targets - ALLOWED[source]
    }
    assert not unexpected, f"add to ALLOWED on purpose, or remove: {sorted(unexpected)}"


def test_the_engine_never_imports_an_interface() -> None:
    for source, targets in ALLOWED.items():
        if source not in INTERFACES:
            assert not targets & INTERFACES, source


def test_only_the_interfaces_use_the_application_layer() -> None:
    """app serves the interfaces; the engine below it never calls back up."""
    users = {source for source, targets in ALLOWED.items() if "app" in targets}
    assert users <= INTERFACES


def test_the_application_layer_knows_no_interface_toolkit() -> None:
    """No HTTP, no template, no window in app/: the same code serves both
    interfaces (docs/REVUE_ARCHITECTURE.md, A.5)."""
    forbidden = ("fastapi", "starlette", "jinja2", "pydantic", "PySide6", "PyQt6")
    for path in (SRC / "app").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            elif isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            else:
                continue
            assert not any(n.split(".")[0] in forbidden for n in names), path


WEB_ADDRESSES = ("/scans/", "/dupes/", "/api/", "/jobs/", "/?")


def test_no_web_address_below_the_interfaces() -> None:
    """Where to go after a job is the interface's choice: an outcome says
    what was produced, never a page address (docs/REVUE_ARCHITECTURE.md, A.2)."""
    found = set()
    for path in SRC.rglob("*.py"):
        if _unit(".".join(path.relative_to(SRC).with_suffix("").parts)) in INTERFACES:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            parts = node.values if isinstance(node, ast.JoinedStr) else [node]
            for part in parts:
                if (
                    isinstance(part, ast.Constant)
                    and isinstance(part.value, str)
                    and part.value.startswith(WEB_ADDRESSES)
                ):
                    found.add(f"{path.relative_to(SRC)}:{part.lineno}")
    assert not found


def test_core_depends_on_nothing_else() -> None:
    assert ALLOWED["core"] == set()


def test_no_cycle_but_the_accepted_one() -> None:
    graph = _imports()
    cycles = {
        frozenset({a, b}) for a, targets in graph.items() for b in targets if a in graph.get(b, ())
    }
    assert cycles == ACCEPTED_CYCLES


def test_the_checker_sees_the_known_dependencies() -> None:
    """Sanity check of the reader itself: the graph is not empty and sees the
    known edges, so an empty result cannot pass the tests above."""
    graph = _imports()
    assert "web" in graph["cli"] and "core" in graph["roots"] and "entry" in graph["__main__"]


def test_the_application_never_imports_the_development_tools() -> None:
    """tools/ is not shipped (D-066): an import from it would fail in the
    AppImage and the Docker image, never in the tests, where it is on the path."""
    for path in SRC.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            elif isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            else:
                continue
            assert not any(n == "tools" or n.startswith("tools.") for n in names), path

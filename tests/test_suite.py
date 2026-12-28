"""Meta-tests of the Tapo / Kasa suite and of the rules it holds the code to.

The nightly job of the conformance workflow runs the property tests alone,
under the Hypothesis profile that looks much further than the one of a
change. It selects them by the hypothesis marker, which Hypothesis adds by
itself to the tests it runs through given, but not to a test function that
runs a state machine: such a function carries the marker explicitly. Each
property test then takes the number of examples of the profile, which a test
that fixes its own number escapes, the nightly run included.

Both rules are read from the syntax of the test modules, so that a property
test cannot drop out of the nightly run unnoticed. The histories of a hub
entry, whose processes take too much memory to share a runner, are left out of
that job for one with a runner per set of hubs, whose list is held to the one
of the test.

The workflow of every change fails when a module of the integration is not
covered in full, branches included. Its check is taken from the workflow
file and run on coverage reports written by hand, so that a lower floor
cannot come back unnoticed.

Every constant of the integration and of the suite is declared final in the
bare form and takes its type from its value, so that the two forms of the
annotation never mix.

The integration names the arguments of the Home Assistant actions by the
enums of their components. Home Assistant deprecates, one release after
another, the constants these enums replace, and its warning asks the user to
report the integration.
"""

import ast
from enum import EnumType
from importlib import import_module
import json
from pathlib import Path
import subprocess
import sys
from typing import Final

from custom_components import tapo_kasa
import pytest
import yaml

from . import test_hub_machine

# Test modules of the suite, those of the conformance replay included.
MODULES: Final = sorted(Path(__file__).parent.rglob("test_*.py"))

# Root of the repository, and every Python module of the integration and of
# the suite, the helpers of the tests included.
ROOT: Final = Path(__file__).parents[1]
SOURCES: Final = sorted(
    [
        *Path(tapo_kasa.__file__).parent.rglob("*.py"),
        *Path(__file__).parent.rglob("*.py"),
    ]
)

# Annotation of a constant, which takes no type in brackets.
FINAL: Final = "Final"

# Package of the Home Assistant components, and the end of the name of the enum
# of the arguments of the actions of one.
COMPONENTS: Final = "homeassistant.components."
ARGUMENTS: Final = "ServiceArgument"

# Workflow of every change, the step of its tests job that checks the
# coverage of each module, and the marks around the script that step passes
# to Python on its standard input.
WORKFLOW: Final = ROOT / ".github" / "workflows" / "validate.yml"
COVERAGE_STEP: Final = "Check the coverage of each module"
SCRIPT_START: Final = "<<'PY'\n"
SCRIPT_END: Final = "\nPY"

# Workflow of the nightly run, and the test its job of the property tests
# leaves to the job that plays each set of hubs on a runner of its own.
NIGHTLY_WORKFLOW: Final = ROOT / ".github" / "workflows" / "conformance.yml"
HISTORIES: Final = (
    "tests/test_hub_machine.py::"
    f"{test_hub_machine.test_random_histories_of_a_hub_entry.__name__}"
)

# Directory of the integration as the coverage report names its modules.
PACKAGE: Final = "custom_components/tapo_kasa/"

# Function of Hypothesis that runs a state machine, and the decorator by
# which the test that calls it joins the nightly selection.
MACHINE_RUNNER: Final = "run_state_machine_as_test"
NIGHTLY_MARKER: Final = "pytest.mark.hypothesis"

# Settings of Hypothesis and the one of them that only a profile may fix.
SETTINGS: Final = "settings"
EXAMPLES: Final = "max_examples"


def _name(node: ast.expr) -> str | None:
    """Return the name a call is made through, whether bare or as an attribute."""
    return (
        node.id
        if isinstance(node, ast.Name)
        else node.attr
        if isinstance(node, ast.Attribute)
        else None
    )


def _calls(node: ast.AST, name: str) -> list[ast.Call]:
    """Return the calls under a node made through a name."""
    return [
        call
        for call in ast.walk(node)
        if isinstance(call, ast.Call) and _name(call.func) == name
    ]


def _tree(module: Path) -> ast.Module:
    """Parse a module of the suite or of the integration."""
    return ast.parse(module.read_text(encoding="utf-8"), filename=str(module))


def _bracketed_finals(tree: ast.Module) -> list[int]:
    """Return the lines where an annotation gives Final a type in brackets."""
    return [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.AnnAssign)
        and isinstance(node.annotation, ast.Subscript)
        and _name(node.annotation.value) == FINAL
    ]


def _constant_arguments(tree: ast.Module) -> list[str]:
    """Return the constants imported from a component whose enum names the argument."""
    return [
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        and node.module is not None
        and node.module.startswith(COMPONENTS)
        for module in [import_module(node.module)]
        for alias in node.names
        if alias.name.startswith("ATTR_")
        and any(
            getattr(module, alias.name) in [*enum]
            for name, enum in vars(module).items()
            if isinstance(enum, EnumType) and name.endswith(ARGUMENTS)
        )
    ]


def _coverage_check() -> str:
    """Return the script by which the workflow checks the coverage of each module."""
    jobs = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    run: str = next(
        step["run"]
        for step in jobs["tests"]["steps"]
        if step.get("name") == COVERAGE_STEP
    )
    return run.partition(SCRIPT_START)[2].rpartition(SCRIPT_END)[0]


@pytest.mark.parametrize("module", MODULES, ids=lambda module: module.stem)
def test_state_machines_join_the_nightly_run(module: Path) -> None:
    """Test that every test running a state machine carries the nightly marker."""
    assert [
        function.name
        for function in ast.walk(_tree(module))
        if isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef)
        and _calls(function, MACHINE_RUNNER)
        and NIGHTLY_MARKER not in map(ast.unparse, function.decorator_list)
    ] == []


@pytest.mark.parametrize("module", MODULES, ids=lambda module: module.stem)
def test_profiles_decide_the_examples(module: Path) -> None:
    """Test that no property test fixes its own number of examples."""
    assert [
        call.lineno
        for call in _calls(_tree(module), SETTINGS)
        if any(keyword.arg == EXAMPLES for keyword in call.keywords)
    ] == []


def test_nightly_run_plays_every_hub() -> None:
    """Test that the histories one nightly job leaves out are all played by the other."""
    jobs = yaml.safe_load(NIGHTLY_WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    selected, played = (
        jobs[job]["steps"][-1]["run"].split() for job in ("properties", "histories")
    )

    assert selected[selected.index("--deselect") + 1] == HISTORIES
    assert played[-1] == f'"{HISTORIES}[$HUB]"'
    assert jobs["histories"]["strategy"]["matrix"]["hub"] == [*test_hub_machine.HUBS]
    assert jobs["histories"]["if"] == jobs["properties"]["if"]


def test_selection_is_read_from_the_syntax() -> None:
    """Test that both rules find what they look for in a module that breaks them."""
    tree = ast.parse(
        "@settings(max_examples=40)\n"
        "@given(st.none())\n"
        "def test_property(value): ...\n"
        "def test_machine():\n"
        "    run_state_machine_as_test(Machine, settings=settings())\n"
        "@pytest.mark.hypothesis\n"
        "def test_marked_machine():\n"
        "    hypothesis.stateful.run_state_machine_as_test(Machine)\n"
    )
    functions = {
        function.name: function
        for function in tree.body
        if isinstance(function, ast.FunctionDef)
    }

    assert [call.lineno for call in _calls(tree, SETTINGS) if call.keywords] == [1]
    assert {
        name for name, function in functions.items() if _calls(function, MACHINE_RUNNER)
    } == {"test_machine", "test_marked_machine"}
    assert [
        ast.unparse(decorator)
        for decorator in functions["test_marked_machine"].decorator_list
    ] == [NIGHTLY_MARKER]


def test_constants_are_final_alike() -> None:
    """Test that no constant of the integration or of the suite types Final in brackets."""
    assert [
        f"{source.relative_to(ROOT)}:{line}"
        for source in SOURCES
        for line in _bracketed_finals(_tree(source))
    ] == []


def test_bracketed_final_is_found() -> None:
    """Test that the rule on constants finds both spellings of a typed Final."""
    assert _bracketed_finals(
        ast.parse(
            "A: Final = 1\n"
            "B: Final[int] = 2\n"
            "C: typing.Final[int] = 3\n"
            "D: ClassVar[int] = 4\n"
        )
    ) == [2, 3]


def test_action_arguments_come_from_their_enum() -> None:
    """Test that the integration imports no constant an enum of the arguments replaces."""
    assert [
        f"{source.relative_to(ROOT)}: {name}"
        for source in sorted(Path(tapo_kasa.__file__).parent.rglob("*.py"))
        for name in _constant_arguments(_tree(source))
    ] == []


def test_constant_argument_is_found() -> None:
    """Test that the rule on the arguments leaves the other names of a component."""
    assert _constant_arguments(
        ast.parse(
            "from homeassistant.components.select import ATTR_OPTION, SelectEntity\n"
            "from homeassistant.components.sensor import ATTR_STATE_CLASS\n"
            "from homeassistant.const import ATTR_ENTITY_ID\n"
            "from .const import DOMAIN\n"
        )
    ) == ["ATTR_OPTION"]


@pytest.mark.parametrize(
    ("percents", "short"),
    [
        pytest.param(
            {"coordinator.py": 100.0, "client/device.py": 100.0}, [], id="complete"
        ),
        pytest.param(
            {"coordinator.py": 96.0, "hub_events.py": 100.0},
            ["coordinator.py"],
            id="module",
        ),
        pytest.param(
            {"client/device.py": 99.5, "config_flow.py": 99.9, "entity.py": 100.0},
            ["client/device.py", "config_flow.py"],
            id="client_and_flow",
        ),
    ],
)
def test_coverage_check(
    tmp_path: Path, percents: dict[str, float], short: list[str]
) -> None:
    """Test that the workflow fails a change that leaves any module partly covered.

    The check names every module short of full coverage, and only those.
    """
    (tmp_path / "coverage.json").write_text(
        json.dumps(
            {
                "files": {
                    f"{PACKAGE}{name}": {"summary": {"percent_covered": percent}}
                    for name, percent in percents.items()
                }
            }
        ),
        encoding="utf-8",
    )
    done = subprocess.run(
        [sys.executable, "-I", "-c", _coverage_check()],
        cwd=tmp_path,
        capture_output=True,
        check=False,
        text=True,
        timeout=60,
    )

    assert (done.returncode, done.stderr) == (1 if short else 0, "")
    assert [name for name in percents if f"{PACKAGE}{name}:" in done.stdout] == short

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

A change fails when a module of the integration is not covered in full,
branches included. The floor of the coverage report applies to the total of
the modules, and coverage takes a floor of 100 as an exact total, which a
single line or branch left untested in any of them misses: the floor and the
measure are held here, so that a lower one cannot come back unnoticed.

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
from pathlib import Path
import shlex
import tomllib
from types import SimpleNamespace
from typing import Final
from unittest.mock import Mock, patch

from custom_components import tapo_kasa
import pytest
import yaml

from . import test_hub_machine
from .conftest import pytest_configure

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

# Workflow of every change, and the settings of the tools, those of the
# coverage included.
WORKFLOW: Final = ROOT / ".github" / "workflows" / "validate.yml"
PROJECT: Final = ROOT / "pyproject.toml"

# Workflow of the nightly run, and the test its job of the property tests
# leaves to the job that plays each set of hubs on a runner of its own.
NIGHTLY_WORKFLOW: Final = ROOT / ".github" / "workflows" / "conformance.yml"
HISTORIES: Final = (
    "tests/test_hub_machine.py::"
    f"{test_hub_machine.test_random_histories_of_a_hub_entry.__name__}"
)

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


def test_every_module_is_covered_in_full() -> None:
    """Test that a change that leaves a line or a branch untested fails.

    The arguments the workflow passes to pytest replace those of the shared
    one, the measure of the coverage included, and could replace the floor.
    """
    coverage = tomllib.loads(PROJECT.read_text(encoding="utf-8"))["tool"]["coverage"]
    jobs = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]

    assert coverage["run"] == {"branch": True, "source": [tapo_kasa.__name__]}
    assert coverage["report"]["fail_under"] == 100
    arguments = jobs["validate"]["with"]["pytest-args"].split()
    assert "--cov" in arguments
    assert not [
        argument
        for argument in arguments
        if argument.startswith(("--cov-fail-under", "--no-cov"))
    ]


def test_every_change_runs_the_whole_suite() -> None:
    """Test that the long tests, run apart to save time, are still run."""
    jobs = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]

    assert [
        shlex.split(jobs["validate"]["with"][arguments])[-2:]
        for arguments in ("pytest-args", "long-tests-args")
    ] == [["-m", "not long"], ["-m", "long"]]


@pytest.mark.parametrize(
    ("version", "selected", "run"),
    [
        pytest.param("2026.12.4", "", "not exhaustive", id="stable"),
        pytest.param("2027.1.0b2", "", "not exhaustive", id="beta"),
        pytest.param(
            "2027.2.0.dev0", "", "not exhaustive and not long", id="development"
        ),
        pytest.param("2026.12.4", "exhaustive", "exhaustive", id="fault_plan"),
        pytest.param(
            "2027.2.0.dev0",
            "hypothesis",
            "(hypothesis) and not exhaustive",
            id="properties",
        ),
        pytest.param(
            "2026.12.4", "not long", "(not long) and not exhaustive", id="quick"
        ),
    ],
)
def test_tests_left_out_unless_selected(version: str, selected: str, run: str) -> None:
    """Test which tests a run leaves out, by version and by selection."""
    config = Mock(option=SimpleNamespace(markexpr=selected))
    with patch("tests.conftest.__version__", version):
        pytest_configure(config)

    assert config.option.markexpr == run

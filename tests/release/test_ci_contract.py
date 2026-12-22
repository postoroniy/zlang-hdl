from __future__ import annotations

import copy
import json
from pathlib import Path
import re
import subprocess
import tomllib
import xml.etree.ElementTree as ET

import pytest
import yaml

from tools import run_deterministic_regression
from tools.audit_workflow_structure import (
    codeql_version_failures, hosted_lane_contract_failures, protected_context_contract_failures,
)
from tools.release_status import StatusError, _check_solver_pin


ROOT = Path(__file__).resolve().parents[2]
MAKEFILE = ROOT / "Makefile"


def test_oss_cad_workflows_match_reviewed_suite_pin() -> None:
    status = json.loads((ROOT / "release/status.json").read_text(encoding="utf-8"))
    suite = status["oss_cad_suite"]
    assert len(suite["linux_x64_sha256"]) == 64
    assert all(c in "0123456789abcdef" for c in suite["linux_x64_sha256"])
    setups = 0
    for path in sorted((ROOT / ".github/workflows").glob("*.yml")):
        workflow = yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
        for job in workflow.get("jobs", {}).values():
            for step in job.get("steps", ()):
                if step.get("uses", "").startswith("YosysHQ/setup-oss-cad-suite@"):
                    assert step["with"]["version"] == suite["version"], path
                    setups += 1
    assert setups > 0

    fast_steps = yaml.load(
        (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"),
        Loader=yaml.BaseLoader,
    )["jobs"]["fast-core"]["steps"]
    [(setup_index, setup)] = [
        (index, step) for index, step in enumerate(fast_steps)
        if re.fullmatch(r"YosysHQ/setup-oss-cad-suite@[0-9a-f]{40}", step.get("uses", ""))
    ]
    assert "if" not in setup
    assert setup.get("continue-on-error", "false") == "false"
    lane_index = next(index for index, step in enumerate(fast_steps)
                      if "make -s ci-fast-core" in step.get("run", ""))
    assert setup_index < lane_index


def _junit(path: Path, name: str) -> None:
    path.write_text(
        f'<testsuite tests="1"><testcase name="{name}"/></testsuite>',
        encoding="utf-8",
    )


def _status_root(path: Path) -> Path:
    release = path / "release"
    release.mkdir(parents=True)
    (release / "status.json").write_text(
        json.dumps(
            {
                "schema": 3,
                "validation": {
                    "minimum_tests_passed": 2,
                    "minimum_tests_collected": 2,
                    "maximum_tests_skipped": 0,
                },
            }
        ),
        encoding="utf-8",
    )
    return path


def test_makefile_owns_every_hosted_lane_entry_point() -> None:
    text = MAKEFILE.read_text(encoding="utf-8")
    for target in (
        "ci-bootstrap",
        "ci-fast-core",
        "ci-full-regression",
        "ci-performance-regression",
        "ci-hosted-edge",
        "ci-random-smoke",
        "ci-editor",
        "ci-test-floor",
        "ci-contract-smoke",
    ):
        assert f"{target}:" in text
    assert (
        "release-sanity: release-dependency-floor release-regressions "
        "community-pdf-check " in text
    )
    assert "ci-contract-smoke" in text
    full_regression = text.split("ci-full-regression:", 1)[1].split(
        "\nci-performance-regression:", 1
    )[0]
    assert "-m tools.run_deterministic_regression" in full_regression
    assert "-m tools.release_status check-junit" in full_regression
    assert '--junit "$(CI_JUNIT)"' in full_regression
    release_workflow = (ROOT / ".github/workflows/release.yml").read_text(
        encoding="utf-8"
    )
    assert '"$OSV_SCANNER_IMAGE" scan source --format=json --all-packages' in release_workflow
    assert "--sbom /scan/zlang-native-sim.cdx.json" in release_workflow
    assert "-L /scan/zlang-native-sim.cdx.json" not in release_workflow
    release_twice = text.split("test-release-twice:", 1)[1].split(
        "\neditor-test:", 1
    )[0]
    assert release_twice.count("-m 'not performance'") == 2
    assert release_twice.count("-m performance") == 2
    assert release_twice.count("--performance-junit") == 2


def test_dependency_pins_have_one_repository_owner() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    test_dependencies = set(project["project"]["optional-dependencies"]["test"])
    assert "build==1.6.1" in test_dependencies
    assert "PyYAML==6.0.5" in test_dependencies
    editor_toolchain = json.loads(
        (ROOT / "editors/vscode/zlang-hdl/editor-toolchain.json").read_text(encoding="utf-8"),
    )
    node = editor_toolchain["node"]
    assert re.fullmatch(r"24\.\d+\.\d+", node) and int(node.split(".")[1]) >= 5
    for name in ("ci.yml", "release.yml"):
        workflow = yaml.load(
            (ROOT / ".github/workflows" / name).read_text(encoding="utf-8"), Loader=yaml.BaseLoader,
        )
        node_pins = [
            step["with"]["node-version"] for job in workflow["jobs"].values() for step in job.get("steps", ())
            if step.get("uses", "").startswith("actions/setup-node@")
        ]
        assert node_pins == [node], name
    status = json.loads((ROOT / "release/status.json").read_text(encoding="utf-8"))
    _check_solver_pin(project, status["eda_toolchain"])
    assert project["project"]["optional-dependencies"]["formal"] == [
        next(item for item in test_dependencies if item.startswith("z3-solver=="))
    ]

    makefile = MAKEFILE.read_text(encoding="utf-8")
    for pin in (
        "PIP_VERSION ?= 26.2.1",
        "SETUPTOOLS_VERSION ?= 84.2.1",
        "RUFF_VERSION ?= 0.12.12",
        "PIP_AUDIT_VERSION ?= 2.10.1",
        "TWINE_VERSION ?= 6.2.0",
        "WHEEL_VERSION ?= 0.46.3",
        "CYCLONEDX_BOM_VERSION ?= 7.0.0",
    ):
        assert pin in makefile

    migrated = "\n".join(
        (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
        for name in ("ci.yml", "daily-regression.yml", "eda.yml", "release.yml")
    )
    for obsolete_or_duplicated in (
        "build==",
        "z3-solver==",
        "ruff==",
        "setuptools==",
        "twine==",
        "wheel==",
    ):
        assert obsolete_or_duplicated not in migrated


@pytest.mark.parametrize("dependencies", (
    ["z3-solver==5.1.0.0"], [], ["z3-solver>=5.3.3"],
    ["z3-solver==5.3.3.0", "z3-solver==5.3.3.1"],
))
def test_solver_pin_rejects_stale_missing_ranged_or_duplicate_dependencies(dependencies) -> None:
    project = {"project": {"optional-dependencies": {"test": dependencies}}}
    with pytest.raises(StatusError, match="z3-solver pin must match"):
        _check_solver_pin(project, {"z3": "5.3.3"})


@pytest.mark.parametrize("invalid", ("missing", "ranged", "duplicate", "stale", "different-build"))
def test_formal_extra_rejects_inconsistent_solver_packages(invalid) -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())
    status = json.loads((ROOT / "release/status.json").read_text())
    extras = project["project"]["optional-dependencies"]
    pin = extras["formal"][0]
    choices = {
        "missing": [],
        "ranged": [pin.replace("==", ">=")],
        "duplicate": [pin, pin],
        "stale": ["z3-solver==4.8.12.0"],
        "different-build": [pin.rsplit(".", 1)[0] + ".999"],
    }
    extras["formal"] = choices[invalid]
    with pytest.raises(StatusError, match="z3-solver pin must match"):
        _check_solver_pin(project, status["eda_toolchain"])


def test_legacy_solver_metadata_without_formal_extra_remains_valid() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())
    del project["project"]["optional-dependencies"]["formal"]
    status = json.loads((ROOT / "release/status.json").read_text())
    _check_solver_pin(project, status["eda_toolchain"])


def test_codeql_actions_use_one_reviewed_revision() -> None:
    assert not codeql_version_failures(ROOT / ".github/workflows/codeql.yml")


@pytest.mark.parametrize("analyze_ref", ("b" * 40, "v4", ""))
def test_workflow_audit_rejects_mixed_or_unpinned_codeql(tmp_path, analyze_ref) -> None:
    workflows = tmp_path / ".github/workflows"
    workflows.mkdir(parents=True)
    path = workflows / "codeql.yml"
    path.write_text(
        "jobs:\n  analyze:\n    steps:\n"
        f"      - uses: github/codeql-action/init@{'a' * 40}\n"
        f"      - uses: github/codeql-action/analyze@{analyze_ref}\n",
        encoding="utf-8",
    )
    assert codeql_version_failures(path)
    completed = subprocess.run(
        ("python", "-m", "tools.audit_workflow_structure", "--root", str(tmp_path)),
        cwd=ROOT, capture_output=True, text=True, check=False,
    )
    assert completed.returncode != 0
    assert "CodeQL actions" in completed.stderr


def test_dependabot_groups_codeql_and_defers_incompatible_compiler_api() -> None:
    import yaml

    config = yaml.safe_load((ROOT / ".github/dependabot.yml").read_text())
    updates = {item["package-ecosystem"]: item for item in config["updates"]}
    assert "github/codeql-action/*" in updates["github-actions"]["groups"]["codeql"]["patterns"]
    assert {"dependency-name": "typescript", "update-types": ["version-update:semver-major"]} in updates["npm"]["ignore"]


def test_bootstrap_isolates_external_release_tool_builds() -> None:
    completed = subprocess.run(
        ("make", "-n", "venv", "native-release-install"),
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )

    # The bootstrap runner is deliberately opaque to make -n: inspecting it
    # must not execute provisioning or recursive Make. Check both pip and uv.
    bootstrap = (ROOT / "tools/bootstrap_local_env.sh").read_text()
    pip_commands = [
        line.strip()
        for line in (bootstrap + "\n" + completed.stdout).splitlines()
        if " -m pip install " in line
    ]
    # The bootstrap owns three package-index installs.  A fourth command comes
    # from the deliberately recursive native-release-install target, which
    # installs the already reviewed local wheel without resolving dependencies.
    assert len(pip_commands) == 4
    editable = next(line for line in pip_commands if ' -e "$project_requirement"' in line)
    release_tools = next(
        line for line in pip_commands if '"$@"' in line
    )
    native_runtime = next(
        line for line in pip_commands if 'purpose "native-release-install"' in line
    )
    assert "--no-build-isolation" in editable
    assert "--no-build-isolation" not in release_tools
    assert "reuse==5.1.1" in completed.stdout
    uv_editable = next(line for line in bootstrap.splitlines() if "uv pip" in line and ' -e "$project_requirement"' in line)
    assert "--no-build-isolation" in uv_editable
    assert "--force-reinstall --no-deps" in completed.stdout
    assert '"${wheels[0]}"' in completed.stdout
    assert "native-release-install" in native_runtime


def test_split_suite_floor_runs_without_site_packages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    status_root = _status_root(tmp_path / "status-root")
    deterministic = tmp_path / "deterministic.xml"
    performance = tmp_path / "performance.xml"
    commands = []
    raw_reports = []

    def record_pytest(command):
        assert "tools.pytest_no_skips" in command
        isolated = not commands
        case = command[-1] if isolated else command[command.index("--deselect") + 1]
        assert command[command.index("-n") + 1] == ("0" if isolated else "4")
        if not isolated:
            assert case == commands[0][-1] and "--dist=loadscope" in command
        commands.append(command)
        raw = Path(command[command.index("--junitxml") + 1])
        raw_reports.append(raw)
        root = ET.Element("testsuites")
        suite = ET.SubElement(root, "testsuite", tests="1", failures="0", errors="0", skipped="0", time="1")
        module, name = case.split("::")
        ET.SubElement(suite, "testcase", classname=module[:-3].replace("/", "."), name=name if isolated else "parallel")
        ET.ElementTree(root).write(raw)
        return subprocess.CompletedProcess(command, 0)

    with monkeypatch.context() as patch:
        patch.setattr(subprocess, "run", record_pytest)
        assert run_deterministic_regression.main(["--workers", "4", "--junit", str(deterministic)]) == 0
    assert len(commands) == 2
    with pytest.raises(ValueError, match="same testcase"):
        run_deterministic_regression._publish_reports(raw_reports[:1] * 2, tmp_path / "duplicate.xml")
    _junit(performance, "performance")

    completed = subprocess.run(
        (
            "make",
            "-s",
            "ci-test-floor",
            f"CI_STATUS_ROOT={status_root}",
            f"CI_DETERMINISTIC_JUNIT={deterministic}",
            f"CI_PERFORMANCE_JUNIT={performance}",
        ),
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "release test reports valid"


def test_random_lane_preserves_command_option_prefixes() -> None:
    completed = subprocess.run(
        (
            "make",
            "-n",
            "ci-random-smoke",
            "CI_RANDOM_SUITE=expressions",
            "CI_RANDOM_MASTER_SEED=contract",
            "CI_RANDOM_TESTS=1",
        ),
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    assert '"--suite" "expressions"' in completed.stdout
    assert '"--master-seed" "contract"' in completed.stdout
    assert '"--tests" "1"' in completed.stdout


@pytest.mark.parametrize("missing", ("deterministic", "performance"))
def test_split_suite_floor_requires_both_reports(
    tmp_path: Path, missing: str
) -> None:
    deterministic = "" if missing == "deterministic" else str(tmp_path / "d.xml")
    performance = "" if missing == "performance" else str(tmp_path / "p.xml")
    completed = subprocess.run(
        (
            "make",
            "-s",
            "ci-test-floor",
            f"CI_DETERMINISTIC_JUNIT={deterministic}",
            f"CI_PERFORMANCE_JUNIT={performance}",
        ),
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 2
    assert "requires CI_DETERMINISTIC_JUNIT and CI_PERFORMANCE_JUNIT" in completed.stderr


def test_workflow_contract_rejects_direct_hosted_commands(tmp_path: Path) -> None:
    path = tmp_path / "ci.yml"
    path.write_text(
        "jobs:\n"
        "  fast-core:\n"
        "    steps:\n"
        "      - run: make -s ci-bootstrap\n"
        "      - run: python -m pytest -q\n",
        encoding="utf-8",
    )

    failures = hosted_lane_contract_failures(path)

    assert any("must invoke Make target 'native-release-install'" in item for item in failures)
    assert any("must invoke Make target 'ci-fast-core'" in item for item in failures)
    assert any("must not bypass its Make lane" in item for item in failures)


def test_editor_workflow_contract_requires_native_runtime_install(
    tmp_path: Path,
) -> None:
    path = tmp_path / "ci.yml"
    path.write_text(
        "jobs:\n"
        "  lexical-editor:\n"
        "    steps:\n"
        "      - run: make -s ci-bootstrap\n"
        "      - run: make -s ci-editor\n",
        encoding="utf-8",
    )

    failures = hosted_lane_contract_failures(path)

    assert any(
        "job 'lexical-editor' must invoke Make target 'native-release-install'"
        in item
        for item in failures
    )


def test_workflow_contract_requires_pdf_tools_for_status_lanes(
    tmp_path: Path,
) -> None:
    path = tmp_path / "ci.yml"
    path.write_text(
        "jobs:\n"
        "  fast-core:\n"
        "    steps:\n"
        "      - run: make -s ci-bootstrap\n"
        "      - run: make -s native-release-install\n"
        "      - run: make -s ci-fast-core\n",
        encoding="utf-8",
    )

    failures = hosted_lane_contract_failures(path)

    assert any(
        "job 'fast-core' must provision PDF inspection" in item
        for item in failures
    )



@pytest.mark.parametrize("filename, job", [
    ("ci.yml", "fast-core"), ("ci.yml", "full-regression"),
    ("ci.yml", "performance-regression"), ("eda.yml", "real-tools"),
    ("daily-regression.yml", "deterministic"), ("release.yml", "eda"),
])
def test_ancestry_lanes_require_complete_checkout_history(tmp_path, filename, job):
    source = ROOT / ".github/workflows" / filename
    workflow = yaml.load(source.read_text(), Loader=yaml.BaseLoader)
    assert not hosted_lane_contract_failures(source)
    checkout = next(step for step in workflow["jobs"][job]["steps"]
                    if step.get("uses", "").startswith("actions/checkout@"))
    for depth in (None, "1", "2"):
        if depth is None:
            checkout["with"].pop("fetch-depth", None)
        else:
            checkout["with"]["fetch-depth"] = depth
        mutated = tmp_path / filename
        mutated.write_text(yaml.safe_dump(workflow))
        assert any("complete Git history" in failure
                   for failure in hosted_lane_contract_failures(mutated))


@pytest.mark.parametrize("filename, job", [
    ("ci.yml", "full-regression"), ("eda.yml", "real-tools"),
    ("daily-regression.yml", "deterministic"), ("release.yml", "eda"),
])
def test_full_regression_lanes_require_qualified_worker_count(tmp_path, filename, job):
    source = ROOT / ".github/workflows" / filename
    workflow = yaml.load(source.read_text(), Loader=yaml.BaseLoader)
    assert not hosted_lane_contract_failures(source)
    checked = 0
    for step in workflow["jobs"][job]["steps"]:
        command = step.get("run", "")
        if "make -s ci-full-regression" not in command:
            continue
        for occurrence in re.finditer(r"\bWORKERS=4\b", command):
            checked += 1
            for replacement in ("", "WORKERS=8", "WORKERS=16", "WORKERS=auto"):
                step["run"] = (command[:occurrence.start()] + replacement
                               + command[occurrence.end():])
                mutated = tmp_path / filename
                mutated.write_text(yaml.safe_dump(workflow))
                assert any("requires explicit WORKERS=4" in failure
                           for failure in hosted_lane_contract_failures(mutated))
            step["run"] = command
    assert checked == (2 if filename == "release.yml" else 1)


def test_eda_retains_both_regression_reports_even_on_failure():
    path = ROOT / ".github/workflows/eda.yml"
    workflow = yaml.load(path.read_text(), Loader=yaml.BaseLoader)
    uploads = [step for step in workflow["jobs"]["real-tools"]["steps"]
               if step.get("uses", "").startswith("actions/upload-artifact@")]
    assert len(uploads) == 1
    assert uploads[0]["if"] == "always()"
    assert set(uploads[0]["with"]["path"].split()) == {
        "build/eda.xml", "build/eda-performance.xml", "build/fpga-acceptance/",
    }
    assert "${{ github.run_attempt }}" in uploads[0]["with"]["name"]


@pytest.mark.parametrize("filename", ("codeql.yml", "dependency-review.yml", "dco.yml"))
def test_required_contexts_have_real_unfiltered_fail_closed_producers(filename):
    assert not protected_context_contract_failures(ROOT / ".github/workflows" / filename)


def test_required_context_contract_rejects_bypass_mutations(tmp_path):
    def reject(filename, mutate):
        source = ROOT / ".github/workflows" / filename
        workflow = yaml.load(source.read_text(), Loader=yaml.BaseLoader)
        mutate(workflow)
        path = tmp_path / filename
        path.write_text(yaml.safe_dump(workflow))
        assert protected_context_contract_failures(path), (filename, workflow)

    for filename in ("codeql.yml", "dependency-review.yml", "dco.yml"):
        reject(filename, lambda w: w["on"].pop("push"))
        reject(filename, lambda w: w["on"]["push"].update(paths=["src/**"]))
    for result in ("success()", "${{ needs.analyze.result == 'success' }}"):
        reject("codeql.yml", lambda w: w["jobs"]["codeql-status"].update({"if": result}))
    reject("codeql.yml", lambda w: w["jobs"]["codeql-status"].update(needs=[]))
    reject("codeql.yml", lambda w: w["jobs"]["codeql-status"]["steps"][0].update(run="true"))
    reject("codeql.yml", lambda w: w["jobs"]["codeql-status"].update({"continue-on-error": "true"}))
    reject("codeql.yml", lambda w: w["jobs"]["analyze"].update({"if": "false"}))
    reject("codeql.yml", lambda w: w["jobs"]["analyze"]["steps"][-1].update({"continue-on-error": "true"}))
    reject("codeql.yml", lambda w: w["jobs"]["analyze"]["steps"].pop())
    for field in ("base-ref", "head-ref", "fail-on-severity"):
        reject("dependency-review.yml", lambda w: w["jobs"]["review"]["steps"][-1]["with"].pop(field))
    reject("dependency-review.yml", lambda w: w["jobs"]["review"]["steps"][-1]["with"].update({"fail-on-severity": "high"}))
    reject("dependency-review.yml", lambda w: w["jobs"]["review"]["steps"][-1]["with"].update({"vulnerability-check": "false"}))
    reject("dependency-review.yml", lambda w: w["jobs"]["review"]["steps"][-1].update({"if": "false"}))
    reject("dependency-review.yml", lambda w: w["jobs"]["review"].update({"continue-on-error": "true"}))
    reject("dco.yml", lambda w: w["jobs"]["dco"].update(name="dummy"))
    reject("dco.yml", lambda w: w["jobs"]["dco"]["steps"][0]["with"].update({"fetch-depth": "1"}))
    reject("dco.yml", lambda w: w["jobs"]["dco"]["steps"][0]["with"].update({"ref": "${{ github.event.pull_request.base.sha }}"}))
    reject("dco.yml", lambda w: w["jobs"]["dco"]["steps"][-1]["env"].pop("GH_TOKEN"))
    reject("dco.yml", lambda w: w["jobs"]["dco"]["steps"][-1]["env"].update({"BASE_SHA": "${{ github.sha }}"}))
    reject("dco.yml", lambda w: w["jobs"]["dco"]["steps"][-1].update(run="true"))
    reject("dco.yml", lambda w: w["jobs"]["dco"]["steps"][-1].update({"continue-on-error": "true"}))
    reject("dco.yml", lambda w: w["jobs"]["dco"].update(permissions={"contents": "write"}))
    reject("dco.yml", lambda w: w["permissions"].pop("checks"))
    reject("dco.yml", lambda w: w["permissions"].pop("pull-requests"))
    reject("dco.yml", lambda w: w["permissions"].update(checks="write"))
    reject("dco.yml", lambda w: w["permissions"].update({"pull-requests": "write"}))
    reject("dependency-review.yml", lambda w: w["jobs"]["review"]["permissions"].update(checks="read"))
    source = ROOT / ".github/workflows/dco.yml"
    workflow = yaml.load(source.read_text(), Loader=yaml.BaseLoader)
    original = workflow["jobs"]["dco"]["steps"][-1]["run"]
    for before, after in (
        ('base=$(git merge-base "$BASE_SHA" HEAD)', 'base=$BASE_SHA'),
        ('base=$BASE_SHA', 'base=HEAD'),
        ('--base "$base"', '--base HEAD'),
        ('--github-repository "$REPOSITORY"', '--github-repository "$REPOSITORY" || true'),
    ):
        mutated = copy.deepcopy(workflow)
        mutated["jobs"]["dco"]["steps"][-1]["run"] = original.replace(before, after)
        path = tmp_path / "dco.yml"
        path.write_text(yaml.safe_dump(mutated))
        assert protected_context_contract_failures(path), (before, after)


def test_codeql_alias_guard_executes_success_only():
    source = ROOT / ".github/workflows/codeql.yml"
    assert not protected_context_contract_failures(source)
    workflow = yaml.load(source.read_text(), Loader=yaml.BaseLoader)
    guard = workflow["jobs"]["codeql-status"]["steps"][0]["run"]
    for result in ("success", "failure", "cancelled", "skipped"):
        completed = subprocess.run(("bash", "-e", "-c", guard),
                                   env={"ANALYZE_RESULT": result},
                                   capture_output=True, text=True, check=False)
        assert (completed.returncode == 0) is (result == "success"), result

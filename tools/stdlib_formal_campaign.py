"""Execute and collect the public daily stdlib formal campaign."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
from xml.etree import ElementTree

from tools.stdlib_formal_coverage import (
    ADDITIONAL_EVIDENCE,
    EVIDENCE,
    ROOT,
    catalog,
    component_compiler_sha256,
    component_receipts_from_junit,
    component_recipe_sha256,
    confirmed_cases_from_junit,
)

LANES = ("canonical", "seeded")
ARTIFACT = "stdlib-formal-complete"
TESTS = (
    "tests/integration/test_stdlib_axi4_z3.py",
    "tests/integration/test_stdlib_stream_z3.py",
    "tests/integration/test_stdlib_formal_coverage.py",
    "tests/integration/test_stdlib_component_proofs.py",
    "tests/integration/test_ztpu_axi_burst.py::"
    "test_root_ready_valid_safety_verification_executes_with_real_sby_z3",
)


def digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def save(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, sort_keys=True, indent=2) + "\n")


def identity(seed: str, revision: str) -> dict[str, str]:
    if not re.fullmatch(r"[A-Za-z0-9._:-]{1,96}", seed):
        raise ValueError("formal seed must be 1–96 letters, digits, or ._:-")
    if not re.fullmatch(r"[a-f0-9]{40}", revision):
        raise ValueError("expected a full public commit SHA")
    actual = subprocess.check_output(("git", "rev-parse", "HEAD"), cwd=ROOT, text=True).strip()
    if revision != actual:
        raise ValueError("the checkout differs from the requested revision")
    return {
        "revision": revision,
        "seed": seed,
        "compiler_sha256": component_compiler_sha256(),
        "recipe_sha256": component_recipe_sha256(),
        "campaign_sha256": digest(Path(__file__).read_bytes()),
        "ledger_sha256": digest((ROOT / "tools/stdlib_formal_coverage.py").read_bytes()),
    }


def seeded_profiles(seed: str) -> dict[str, int]:
    # Both choices are legal by construction and avoid the canonical profiles.
    random_bytes = hashlib.sha256(seed.encode()).digest()
    return {"pwm-duty": (0, 1, 3, 4)[random_bytes[0] % 4],
            "ram-width": (1, 2, 4, 5, 6, 7, 8, 9)[random_bytes[1] % 8]}


def run_seeded(output: Path, seed: str) -> dict[str, dict]:
    from tests.integration.test_stdlib_component_proofs import (
        DUAL_PORT, DUAL_PORT_CONTRACT, PWM, PWM_CONTRACT,
    )
    from tests.support.stdlib_formal import run
    from zlang.backend.systemverilog import emit_artifact
    from zlang.compiler import compile_source
    from zlang.ir.formal import ProofMode

    profiles = seeded_profiles(seed)
    duty, width = profiles["pwm-duty"], profiles["ram-width"]
    cases = {
        "pwm-duty": ("PwmDut", PWM.replace("DUTY=2", f"DUTY={duty}"),
                     PWM_CONTRACT.replace("!reference_phase[1]", f"(reference_phase < 3'd{duty})")),
        "ram-width": ("RamDut", DUAL_PORT.replace("u3", f"u{width}"),
                      DUAL_PORT_CONTRACT.replace("[2:0]", f"[{width - 1}:0]")),
    }
    results = {}
    for name, (top, source, harness) in cases.items():
        directory = output / name
        directory.mkdir()
        (directory / "source.zhl").write_text(source)
        compiled = compile_source(source, top=top)
        artifact = emit_artifact(compiled.ir, selected_ir_identity=compiled.selected_ir_identity)
        result = run(artifact.text, harness, directory, ProofMode.PROVE)
        results[name] = {
            "parameter": profiles[name],
            "status": result.status.value,
            "reason": result.reason,
            "source_sha256": digest(source.encode()),
            "rtl_sha256": artifact.artifact_hash,
            "harness_sha256": digest(harness.encode()),
            "proof_input_sha256": digest((artifact.text + harness).encode()),
            "selected_ir": compiled.selected_ir_identity,
            "dependencies": dict(artifact.library_dependencies),
            "tools": dict(result.tool_versions),
            "assumptions": "initial synchronous reset edge",
        }
    return results


def junit_cases(path: Path) -> set[str]:
    names = set()
    for case in ElementTree.parse(path).getroot().iter("testcase"):
        classname, name = case.get("classname"), case.get("name")
        if not classname or not name:
            raise ValueError("JUnit case has no identity")
        key = f"{classname.replace('.', '/')}.py::{name}"
        if key in names:
            raise ValueError(f"duplicate JUnit case: {key}")
        names.add(key)
    return names


def verify_seeded(shard: Path, results: dict, seed: str, ledger: dict) -> bool:
    profiles = seeded_profiles(seed)
    if set(results) != set(profiles):
        raise ValueError("seeded receipt does not name the expected cases")
    source_hashes = {row["source"]: row["source_sha256"] for row in ledger["entries"]}
    for name, parameter in profiles.items():
        receipt = results[name]
        unit = {"pwm-duty": "std.peripheral.pwm", "ram-width": "std.storage.core"}[name]
        dependencies = receipt["dependencies"]
        if receipt["parameter"] != parameter or unit not in dependencies or not receipt["tools"]:
            raise ValueError(f"wrong specialization or missing identity in {name}")
        for dependency, checksum in dependencies.items():
            path = "stdlib/" + dependency.removeprefix("std.").replace(".", "/") + ".zhl"
            if source_hashes.get(path) != checksum:
                raise ValueError(f"stale library dependency in {name}: {dependency}")
        for filename, key in (("source.zhl", "source_sha256"), ("contract.v", "proof_input_sha256")):
            file = shard / name / filename
            if digest(file.read_bytes()) != receipt[key]:
                raise ValueError(f"stale solver input in {name}")
    return all(receipt["status"] == "proven" for receipt in results.values())


def run_lane(args) -> int:
    output = args.directory.resolve()
    output.mkdir(parents=True, exist_ok=False)
    payload = {"identity": identity(args.seed, args.revision), "lane": args.lane}
    if args.lane == "canonical":
        from zlang.formal import FormalToolchainContext

        context = FormalToolchainContext.discover()
        payload["tool_versions"] = dict(context.versions)
        payload["missing_tools"] = list(context.missing)
        result = subprocess.run(
            (sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-p", "tools.pytest_no_skips",
             "-q", "-o", "junit_family=legacy", "--basetemp", str(output / "work"),
             "--junitxml", str(output / "junit.xml"), *TESTS),
            cwd=ROOT, check=False,
        )
        payload["exit_code"] = result.returncode
        payload["junit_sha256"] = digest((output / "junit.xml").read_bytes())
        ok = result.returncode == 0
    else:
        payload["results"] = run_seeded(output, args.seed)
        ok = all(result["status"] == "proven" for result in payload["results"].values())
    save(output / "shard.json", payload)
    return 0 if ok else 1


def collect(args) -> int:
    expected = identity(args.seed, args.revision)
    shards = {}
    for path in args.directory.glob("*/shard.json"):
        receipt = json.loads(path.read_text())
        lane = receipt["lane"]
        if lane not in LANES or lane in shards or receipt["identity"] != expected:
            raise ValueError(f"unexpected, duplicate or stale shard: {path}")
        shards[lane] = (path.parent, receipt)
    if set(shards) != set(LANES):
        raise ValueError("missing formal campaign shard")
    canonical_path, canonical = shards["canonical"]
    junit = canonical_path / "junit.xml"
    if digest(junit.read_bytes()) != canonical["junit_sha256"]:
        raise ValueError("canonical JUnit hash differs")
    required = {record["case"] for record in (*EVIDENCE.values(), *ADDITIONAL_EVIDENCE.values())}
    missing = required - junit_cases(junit)
    if missing:
        raise ValueError("missing canonical cases: " + ", ".join(sorted(missing)))
    ledger = catalog(confirmed_cases_from_junit(junit), component_receipts_from_junit(junit))
    ledger["tool_versions"] = canonical["tool_versions"]
    ledger["missing_tools"] = canonical["missing_tools"]
    canonical_ok = canonical["exit_code"] == 0 and not any(
        evidence["status"] == "evidence-unchecked"
        for row in ledger["entries"]
        for evidence in (row, *row.get("additional_evidence", ()))
    )
    seeded_path, seeded = shards["seeded"]
    seeded_ok = verify_seeded(seeded_path, seeded["results"], args.seed, ledger)
    save(args.output, {
        "identity": expected,
        "complete": True,
        "outcome": "passed" if canonical_ok and seeded_ok else "failed",
        "module_dispositions": dict(Counter(
            row["disposition"] for row in ledger["entries"] if "::module:" in row["identity"]
        )),
        "ledger": ledger,
        "seeded": seeded["results"],
    })
    return 0 if canonical_ok and seeded_ok else 1


def freshness(artifacts: list[dict], *, now: datetime, run_id: int, branch: str) -> str:
    timestamps = [
        datetime.fromisoformat(item["created_at"].replace("Z", "+00:00"))
        for item in artifacts
        if item["name"] == ARTIFACT and not item["expired"]
        and item["workflow_run"]["head_branch"] == branch
        and item["workflow_run"]["id"] != run_id
    ]
    prior = max((time for time in timestamps if time <= now), default=None)
    if prior is None:
        return "No prior complete stdlib formal campaign found for this branch."
    age = now - prior
    if age > timedelta(hours=24):
        return f"24-hour freshness gap: the last complete stdlib formal campaign was {age} ago."
    return ""


def check_freshness(args) -> int:
    warning = freshness(
        json.loads(args.artifacts.read_text())["artifacts"],
        now=datetime.now(timezone.utc), run_id=args.run_id, branch=args.branch,
    )
    print(f"::warning::{warning}" if warning else "Previous formal campaign is within 24 hours.")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for command, handler in (("run", run_lane), ("collect", collect)):
        sub = commands.add_parser(command)
        sub.set_defaults(handler=handler)
        sub.add_argument("--seed", required=True)
        sub.add_argument("--revision", required=True)
        sub.add_argument("--directory", type=Path, required=True)
        if command == "run":
            sub.add_argument("--lane", choices=LANES, required=True)
        else:
            sub.add_argument("--output", type=Path, required=True)
    sub = commands.add_parser("freshness")
    sub.set_defaults(handler=check_freshness)
    sub.add_argument("--artifacts", type=Path, required=True)
    sub.add_argument("--run-id", type=int, required=True)
    sub.add_argument("--branch", required=True)
    args = parser.parse_args()
    try:
        sys.exit(args.handler(args))
    except (ValueError, OSError, KeyError, ElementTree.ParseError, subprocess.SubprocessError) as error:
        parser.exit(1, f"Formal campaign: {error}\n")


if __name__ == "__main__":
    main()

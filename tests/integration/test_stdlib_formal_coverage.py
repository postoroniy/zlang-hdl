"""The coverage ledger must include every current stdlib declaration."""

from __future__ import annotations

import hashlib
from pathlib import Path
import subprocess
import sys

from tools.stdlib_formal_coverage import (
    EVIDENCE,
    component_compiler_sha256,
    component_recipe_sha256,
    ROOT,
    STDLIB,
    catalog,
    confirmed_cases_from_junit,
)


def test_stdlib_formal_catalog_is_complete_and_fail_closed() -> None:
    report = catalog()
    assert report["schema"] == 1
    entries = report["entries"]
    identities = [item["identity"] for item in entries]
    assert identities == sorted(set(identities))
    sources = {item["source"] for item in entries}
    assert sources == {
        str(path.relative_to(STDLIB.parent))
        for path in Path(STDLIB).rglob("*.zhl")
    }
    assert set(EVIDENCE) <= set(identities)
    assert all(
        item["source_sha256"]
        == hashlib.sha256((ROOT / item["source"]).read_bytes()).hexdigest()
        for item in entries
    )
    assert all(item["status"] in {
        "evidence-unchecked", "unverified", "static-only", "blocked",
        "unsupported",
    } for item in entries)
    assert all(
        "proof_level" not in item
        for item in entries if item["status"] == "evidence-unchecked"
    )
    assert any(item["status"] == "unverified" for item in entries)
    assert not any(
        item["identity"].startswith("std.bus.axi4::module:")
        and item["status"] == "proven"
        for item in entries
    )
    raw_by_identity = {item["identity"]: item for item in entries}
    verified = catalog({
        evidence["case"]: (
            raw_by_identity[identity]["source"],
            raw_by_identity[identity]["source_sha256"],
        )
        for identity, evidence in EVIDENCE.items()
    })
    by_identity = {item["identity"]: item for item in verified["entries"]}
    assert by_identity[
        "std.bus.axi4::function:axi4_response_is_error"
    ]["status"] == "proven"
    assert by_identity[
        "std.stream.core::module:RvRegisterSlice"
    ]["status"] == "partial"
    assert by_identity[
        "std.bus.axi4_subordinate::module:AXI4ReadSubordinate"
    ]["status"] == "partial"
    assert by_identity[
        "std.bus.axi4::module:AXI4ReadManager"
    ]["status"] == "blocked"
    assert by_identity[
        "std.storage.core::module:StorageAsyncFifo"
    ]["status"] == "unsupported"


def test_junit_evidence_rejects_failed_and_skipped_cases(tmp_path: Path) -> None:
    report = tmp_path / "result.xml"
    source = ROOT / "stdlib/bus/axi4.zhl"
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    report.write_text(
        '<testsuites><testsuite>'
        '<testcase classname="tests.integration.test_stdlib_axi4_z3" '
        'name="test_axi4_response_code_contract_and_mutation_with_z3">'
        '<properties><property name="stdlib_source" '
        'value="stdlib/bus/axi4.zhl"/>'
        f'<property name="stdlib_source_sha256" value="{digest}"/>'
        '</properties></testcase>'
        '<testcase classname="tests.integration.test_stdlib_stream_z3" '
        'name="test_register_slice_ready_valid_proof_and_mutation">'
        '<failure/></testcase>'
        '<testcase classname="tests.integration.test_ztpu_axi_burst" '
        'name="skipped_case"><skipped/></testcase>'
        '</testsuite></testsuites>'
    )
    confirmed = confirmed_cases_from_junit(report)
    assert confirmed == {
        EVIDENCE["std.bus.axi4::function:axi4_response_is_error"]["case"]: (
            "stdlib/bus/axi4.zhl", digest,
        )
    }
    by_identity = {
        item["identity"]: item for item in catalog(confirmed)["entries"]
    }
    assert by_identity[
        "std.stream.core::module:RvRegisterSlice"
    ]["status"] == "evidence-unchecked"
    stale = dict(confirmed)
    case = EVIDENCE["std.bus.axi4::function:axi4_response_is_error"]["case"]
    stale[case] = ("stdlib/bus/axi4.zhl", "0" * 64)
    assert {
        item["identity"]: item for item in catalog(stale)["entries"]
    }["std.bus.axi4::function:axi4_response_is_error"]["status"] == (
        "evidence-unchecked"
    )
    command = subprocess.run(
        (sys.executable, str(ROOT / "tools/stdlib_formal_coverage.py"),
         "--junit", str(report)),
        cwd=ROOT, capture_output=True, text=True, check=False,
    )
    assert command.returncode != 0
    assert "formal evidence cases did not pass" in command.stderr

def test_component_evidence_requires_current_proof_receipt() -> None:
    key = "std.peripheral.pwm::module:Pwm16"
    case = EVIDENCE[key]["case"]
    source = "stdlib/peripheral/pwm.zhl"
    digest = hashlib.sha256((ROOT / source).read_bytes()).hexdigest()
    confirmed = {case: (source, digest)}
    dependency = ROOT / "stdlib/peripheral/regbus.zhl"
    imports = (
        '{"std.peripheral.pwm": "' + digest + '", "std.peripheral.regbus": "'
        + hashlib.sha256(dependency.read_bytes()).hexdigest() + '"}'
    )
    receipt = {
        "source": source,
        "source_sha256": digest,
        "selected_ir": "selected:" + "1" * 64,
        "rtl_sha256": "2" * 64,
        "harness_sha256": "3" * 64,
        "proof_input_sha256": "4" * 64,
        "recipe_sha256": component_recipe_sha256(),
        "compiler_sha256": component_compiler_sha256(),
        "result": "proven",
        "mutation_result": "failed",
        "dependencies": imports,
        "tool_versions": '{"yosys": "test fixture"}',
    }

    def entry(receipts):
        return next(row for row in catalog(confirmed, receipts)["entries"] if row["identity"] == key)

    assert entry({})["status"] == "evidence-unchecked"
    result = entry({case: receipt})
    assert result["status"] == "partial"
    assert result["proof_level"] == "proven"
    assert result["receipt"] == receipt
    for key_to_change, value in (
        ("recipe_sha256", "0" * 64),
        ("compiler_sha256", "0" * 64),
        ("result", "bounded_pass"),
        ("dependencies", imports.replace(hashlib.sha256(dependency.read_bytes()).hexdigest(), "0" * 64)),
        ("mutation_result", "unknown"),
    ):
        wrong = {**receipt, key_to_change: value}
        assert entry({case: wrong})["status"] == "evidence-unchecked"


def test_formal_campaign_inventory_has_a_disposition_for_every_module() -> None:
    modules = [e for e in catalog()["entries"] if "::module:" in e["identity"]]
    assert modules
    for module in modules:
        assert module["proof_owner"].startswith("stdlib/")
        if module["disposition"] == "open-proof-gap":
            assert module["proof_gap"]
        elif module["disposition"] == "formal-contract":
            assert module["case"]
        else:
            assert module["disposition"] == "declaration-validation"
            assert module["status"] == "static-only"


def test_formal_campaign_checks_freshness_and_shard_admission(tmp_path, monkeypatch) -> None:
    from argparse import Namespace
    from datetime import datetime, timezone
    import json

    import pytest

    from tools import stdlib_formal_campaign as campaign

    now = datetime(2026, 12, 22, 16, tzinfo=timezone.utc)
    artifact = {
        "name": campaign.ARTIFACT,
        "expired": False,
        "workflow_run": {"head_branch": "main", "id": 1},
        "created_at": "2026-12-21T17:00:00Z",
    }
    assert not campaign.freshness([artifact], now=now, run_id=2, branch="main")
    assert "No prior" in campaign.freshness([artifact], now=now, run_id=1, branch="main")
    stale = {**artifact, "created_at": "2026-12-21T15:59:59Z"}
    assert "24-hour freshness gap" in campaign.freshness([stale], now=now, run_id=2, branch="main")
    profiles = campaign.seeded_profiles("replay")
    assert profiles == campaign.seeded_profiles("replay")
    assert profiles["pwm-duty"] in {0, 1, 3, 4} and profiles["ram-width"] != 3

    expected = {"revision": "a" * 40, "seed": "replay"}
    monkeypatch.setattr(campaign, "identity", lambda *_: expected)
    args = Namespace(directory=tmp_path, output=tmp_path / "result.json", **expected)
    with pytest.raises(ValueError, match="missing formal campaign shard"):
        campaign.collect(args)
    shard = tmp_path / "one"
    shard.mkdir()
    report = shard / "shard.json"
    report.write_text(json.dumps({"identity": {**expected, "seed": "stale"}, "lane": "canonical"}))
    with pytest.raises(ValueError, match="stale shard"):
        campaign.collect(args)
    report.write_text(json.dumps({"identity": expected, "lane": "canonical"}))
    duplicate = tmp_path / "duplicate"
    duplicate.mkdir()
    (duplicate / "shard.json").write_bytes(report.read_bytes())
    with pytest.raises(ValueError, match="duplicate"):
        campaign.collect(args)
    assert not args.output.exists()

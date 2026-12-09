"""Optional bounded Yosys elaboration/synthesis and exact macro topology check."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import time

from zlang.backend.publication import publish_relative_files, validate_relative_hashes
from zlang.common.subprocess import run_bounded_process, subprocess_text
from zlang.export_profile import ProjectExportError
from zlang.export_topology import validate_synthesis_topology
from zlang.fpga_toolchain import load_toolchain


SYNTHESIS_TIMEOUT = 30


def check_synthesis(output: Path, receipt: dict, toolchain_manifest: Path):
    """Preserve hierarchy and prove the declared macro multiset, not timing/PPA.

    SRAM internals may be executable RTL models or declared black boxes. This
    gate checks instantiated cells, not their equivalence or foundry behavior.
    """
    validate_relative_hashes(
        output, tuple((Path(name), digest) for name, digest in receipt["files"].items())
    )
    try:
        if not toolchain_manifest.is_file():
            raise FileNotFoundError(
                f"UNAVAILABLE: pinned toolchain manifest '{toolchain_manifest}'"
            )
        tools = load_toolchain(toolchain_manifest)
    except Exception:
        receipt["synthesis"] = "UNAVAILABLE"
        raise
    script = (
        f"read_verilog -sv src/project.sv\nhierarchy -check -top {receipt['top']}\n"
        "proc\nopt_clean\nmemory_collect\nopt_clean\ncheck -assert\nwrite_json synthesized.json\n"
    )
    publish_relative_files(
        output, ((Path("synthesize.ys"), script.encode()),), existing="identical"
    )
    args = [str(tools.executable("yosys")), "-Q", "-T", "-s", "synthesize.ys"]
    stage = {
        "name": "synthesis_topology",
        "argv": ["yosys", "-Q", "-T", "-s", "synthesize.ys"],
        "timeout_seconds": SYNTHESIS_TIMEOUT,
        "state": "running",
    }
    receipt["stages"].append(stage)
    receipt.update(state="synthesizing", synthesis="RUNNING")
    publish_relative_files(
        output,
        (
            (
                Path("receipt.json"),
                (json.dumps(receipt, sort_keys=True, indent=2) + "\n").encode(),
            ),
        ),
        existing="replace",
    )
    stdout, stderr = "", ""
    started = time.monotonic()
    try:
        result = run_bounded_process(
            args,
            cwd=output,
            env=tools.environment(output),
            timeout=SYNTHESIS_TIMEOUT,
            capture_output=True,
            text=True,
        )
        stdout, stderr = result.stdout, result.stderr
        stage.update(
            returncode=result.returncode,
            state="executed" if result.returncode == 0 else "failed",
        )
    except subprocess.TimeoutExpired as error:
        stdout, stderr = error.stdout, error.stderr
        stage.update(returncode=None, state="timeout")
    except Exception as error:
        stdout, stderr = "", str(error)
        stage.update(returncode=None, state="error")
        receipt["synthesis"] = (
            "UNAVAILABLE" if isinstance(error, FileNotFoundError) else "ERROR"
        )
        raise
    finally:
        stage["seconds"] = round(time.monotonic() - started, 6)
        logs = {
            "synthesis.stdout.log": subprocess_text(stdout).encode(),
            "synthesis.stderr.log": subprocess_text(stderr).encode(),
        }
        publish_relative_files(
            output,
            ((Path(name), payload) for name, payload in logs.items()),
            existing="identical",
        )
        receipt["files"].update(
            {
                name: hashlib.sha256(payload).hexdigest()
                for name, payload in logs.items()
            }
        )
    if stage["state"] != "executed":
        receipt["synthesis"] = stage["state"]
        raise ProjectExportError("synthesis did not complete; see retained stage logs")
    try:
        tools.verify()
        topology = validate_synthesis_topology(
            json.loads((output / "synthesized.json").read_text()),
            receipt["top"],
            receipt["expected_macros"],
        )
        validate_relative_hashes(
            output,
            tuple((Path(name), digest) for name, digest in receipt["files"].items()),
        )
    except Exception:
        stage["state"] = "failed"
        receipt["synthesis"] = "FAILED"
        raise
    stage.update(state="passed", topology=topology)
    receipt.update(
        state="synthesis_checked",
        synthesis="PASS",
        toolchain_identity=tools.identity,
        tools=[tools.tool_record("yosys")],
    )
    for name in ("synthesize.ys", "synthesized.json"):
        receipt["files"][name] = hashlib.sha256(
            (output / name).read_bytes()
        ).hexdigest()
    publish_relative_files(
        output,
        (
            (
                Path("receipt.json"),
                (
                    json.dumps(receipt, sort_keys=True, indent=2, allow_nan=False)
                    + "\n"
                ).encode(),
            ),
        ),
        existing="replace",
    )

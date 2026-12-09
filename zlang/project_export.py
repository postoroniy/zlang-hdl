"""Neutral project export orchestration with an explicit format wrapper."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from zlang._version import __version__
from zlang.backend.external import load_profile_external_mappings
from zlang.backend.publication import publish_relative_files
from zlang.backend.systemverilog import emit_artifact, emit_target_artifact
from zlang.common import stable_digest
from zlang.compiler import create_file_compilation_session
from zlang.export_profile import ProjectExportError, parse_export_profile
from zlang.workspace import load_project_workspace


def _json(data):
    return (json.dumps(data, indent=2, sort_keys=True, allow_nan=False) + "\n").encode()


def _compiler_identity():
    root = Path(__file__).parent
    return stable_digest(
        [
            (
                path.relative_to(root).as_posix(),
                hashlib.sha256(path.read_bytes()).hexdigest(),
            )
            for path in sorted(root.rglob("*.py"))
        ]
    )


def _publish(output, files):
    publish_relative_files(
        output,
        ((Path(name), payload) for name, payload in files.items()),
        existing="replace",
    )


def export_project(
    source,
    *,
    project,
    profile,
    output,
    format="tiny-tapeout",
    top=None,
    pdk_root=None,
    toolchain_manifest=None,
):
    """Export one source snapshot into a fresh directory, without remote actions.

    A failed attempt retains a terminal receipt. An existing output is never
    resumed or overwritten. Synthesis runs only when explicitly requested by
    supplying a pinned toolchain manifest.
    """
    if format != "tiny-tapeout":
        raise ProjectExportError(f"unsupported project export format '{format}'")
    # Explicit dispatch to a real implementation, not a plugin loader.
    from zlang.export_formats.tiny_tapeout import prepare_project

    output = Path(output).absolute()
    if output.exists() or output.is_symlink():
        raise ProjectExportError("project export output directory must be fresh")
    if any(parent.is_symlink() for parent in output.parents):
        raise ProjectExportError("export output must not contain symlink parents")
    output.mkdir(parents=True)
    receipt = {
        "schema": "zlang-project-export-v1",
        "state": "preparing",
        "stages": [],
        "format": format,
        "synthesis": "NOT_RUN",
        "routing": "NOT_RUN",
        "signoff": "NOT_RUN",
        "hardware": "NOT_RUN",
    }
    files = {}
    try:
        _publish(output, {"receipt.json": _json(receipt)})
        before = _compiler_identity()
        workspace = load_project_workspace(Path(source), project=Path(project))
        if workspace is None:
            raise ProjectExportError("project export requires zlang.toml and its lock")
        selected = parse_export_profile(workspace.manifest, profile)
        if selected is None or selected.format != format:
            raise ProjectExportError("selected profile has no matching export table")
        session = create_file_compilation_session(
            source, project=project, profile=profile, top=top
        )
        inputs = {
            path: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in session.physical_inputs.all_paths
        }
        from zlang.project import ProjectManifest, ProjectLock

        if (
            ProjectManifest.load(workspace.manifest.path).to_data()
            != workspace.manifest.to_data()
            or ProjectLock.load(workspace.lock_path).to_data()
            != workspace.lock.to_data()
        ):
            raise ProjectExportError("project manifest/lock changed during export")
        if any(
            inputs.get(item.source_path.resolve()) != item.digest
            for item in (*workspace.root_modules, *workspace.dependency_modules)
        ):
            raise ProjectExportError("workspace source changed before compilation")
        result = session.materialize()
        for path in result.physical_inputs.stdlib_sources:
            inputs.setdefault(path, hashlib.sha256(path.read_bytes()).hexdigest())
        mappings = load_profile_external_mappings(
            workspace.manifest, workspace.lock, profile, result.ir
        )
        graph = result.implementation_graph
        if graph is None or graph.is_generic:
            artifact = emit_artifact(
                result.ir,
                selected_ir_identity=result.selected_ir_identity,
                external_mappings=mappings,
            )
        else:
            artifact = emit_target_artifact(
                result.ir,
                graph,
                selected_ir_identity=result.selected_ir_identity,
                external_mappings=mappings,
            )
        files, details = prepare_project(
            result=result,
            artifact=artifact,
            workspace=workspace,
            profile_name=profile,
            profile=selected,
            mappings=mappings,
            pdk_root=pdk_root,
        )
        if _compiler_identity() != before or any(
            hashlib.sha256(path.read_bytes()).hexdigest() != digest
            for path, digest in inputs.items()
        ):
            raise ProjectExportError("compiler or source inputs changed during export")
        license_path = workspace.manifest.project_root / "LICENSE"
        if license_path.is_file() and not license_path.is_symlink():
            files["LICENSE"] = license_path.read_bytes()
        root = workspace.manifest.project_root.resolve()
        receipt.update(
            details,
            compiler_source_identity=before,
            selected_ir_identity=result.selected_ir_identity,
            backend_artifact_hash=artifact.artifact_hash,
            dependency_closure=(
                artifact.dependency_closure.to_data()
                if artifact.dependency_closure
                else None
            ),
            inputs=sorted(
                [
                    {
                        "path": path.relative_to(root).as_posix()
                        if path.is_relative_to(root)
                        else "dependency/" + path.name,
                        "sha256": digest,
                    }
                    for path, digest in inputs.items()
                ],
                key=lambda row: (row["path"], row["sha256"]),
            ),
            files={
                name: hashlib.sha256(payload).hexdigest()
                for name, payload in sorted(files.items())
            },
            state="prepared",
        )
        _publish(output, {**files, "receipt.json": _json(receipt)})
        if toolchain_manifest is not None:
            from zlang.export_synthesis import check_synthesis

            check_synthesis(output, receipt, Path(toolchain_manifest))
        return receipt
    except Exception as error:
        if receipt["synthesis"] == "RUNNING":
            receipt["synthesis"] = (
                "UNAVAILABLE" if isinstance(error, FileNotFoundError) else "ERROR"
            )
        for stage in receipt["stages"]:
            if stage["state"] == "running":
                stage.update(state="error", returncode=None)
        receipt.update(
            state="unavailable" if isinstance(error, FileNotFoundError) else "failed",
            error={"type": type(error).__name__, "message": str(error)},
        )
        _publish(output, {"receipt.json": _json(receipt)})
        raise


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="zlang export", description=__doc__)
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )
    parser.add_argument("source", type=Path)
    parser.add_argument("--format", required=True, choices=("tiny-tapeout",))
    parser.add_argument("--project", required=True, type=Path)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--top")
    parser.add_argument("--pdk-root", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--synthesize", action="store_true")
    parser.add_argument("--toolchain-manifest", type=Path)
    args = parser.parse_args(argv)
    if args.synthesize != (args.toolchain_manifest is not None):
        parser.error("--synthesize and --toolchain-manifest must be supplied together")
    try:
        receipt = export_project(
            args.source,
            project=args.project,
            profile=args.profile,
            output=args.output,
            format=args.format,
            top=args.top,
            pdk_root=args.pdk_root,
            toolchain_manifest=args.toolchain_manifest,
        )
    except Exception as error:
        parser.exit(1, f"Project export failed: {type(error).__name__}: {error}\n")
    print(f"Project {receipt['state']}: {args.output}; routing/signoff not run")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

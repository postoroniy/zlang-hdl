"""Explicit trusted Python wrappers for a single compile action, API v1."""

from __future__ import annotations

import ctypes
import hashlib
import io
import json
import os
from pathlib import Path
import secrets
import shutil
import stat
import sys
from contextlib import redirect_stderr, redirect_stdout
from types import ModuleType

from zlang._version import __version__
from zlang.backend.publication import _open_root
from zlang.diagnostics import DiagnosticError
from zlang.project_export import _compiler_identity

RECEIPT = "zlang-export.json"


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _wrapper_bytes(path):
    parent = _open_root(path.parent, create=False)
    try:
        fd = os.open(
            path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent
        )
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ValueError("expected regular Python file")
            return stream.read()
    finally:
        os.close(parent)


def validate_request(args):
    if not sys.platform.startswith("linux"):
        raise ValueError("--export requires Linux atomic directory publication")
    if args.output.exists() or args.output.is_symlink():
        raise ValueError("--export requires a fresh output directory")
    if ".." in args.output.parts or any(
        p.is_symlink() for p in args.output.absolute().parents
    ):
        raise ValueError("unsafe or symlinked output parent")
    name = args.export
    if (
        name.parent != Path("wrappers")
        or name.suffix != ".py"
        or not name.stem.isidentifier()
    ):
        raise ValueError("--export expects a project-relative wrappers/NAME.py")
    project = args.project.absolute()
    if project.is_dir():
        project /= "zlang.toml"
    if project.name != "zlang.toml":
        raise ValueError("expected zlang.toml or its directory")
    if project.resolve() != project:
        raise ValueError("expected non-symlinked project manifest")
    args.export_project = project
    args.export_manifest_digest = _digest(project.read_bytes())
    args.export_lock_digest = _digest(project.with_name("zlang.lock").read_bytes())
    args.wrapper_path = project.parent / name
    try:
        payload = _wrapper_bytes(args.wrapper_path)
    except (OSError, ValueError) as error:
        raise ValueError(f"missing or symlinked export wrapper: {name}") from error
    digest = _digest(payload)
    if args.wrapper_sha256 is not None and args.wrapper_sha256 != digest:
        raise ValueError("wrapper SHA-256 mismatch")
    args.wrapper_sha256 = digest


def snapshot(inputs, args, source_digest):
    project = inputs.project_manifest
    if project != args.export_project or inputs.project_lock != project.with_name(
        "zlang.lock"
    ):
        raise DiagnosticError(
            "expected locked zlang.toml project", code="ZL-EXPORT-INPUT"
        )
    hashes = {path: _digest(path.read_bytes()) for path in inputs.all_paths}
    if (
        hashes[project] != args.export_manifest_digest
        or hashes[inputs.project_lock] != args.export_lock_digest
    ):
        raise DiagnosticError(
            "manifest or lock changed during export", code="ZL-EXPORT-INPUT"
        )
    if hashes.get(inputs.root_source) != source_digest:
        raise DiagnosticError("source changed during export", code="ZL-EXPORT-INPUT")
    return hashes


def _invoke(path, payload, kwargs):
    # Only reviewed, explicitly requested code. Executing the hashed bytes
    # avoids a second import lookup or stale .pyc. This is not isolation.
    module = ModuleType("_zlang_export_" + secrets.token_hex(12))
    module.__file__ = str(path)
    name = module.__name__
    sys.modules[name] = module
    try:
        exec(compile(payload, str(path), "exec", dont_inherit=True), vars(module))
        version = getattr(module, "ZLANG_EXPORT_API", 1)
        if type(version) is not int or version != 1:
            raise ValueError("unsupported ZLANG_EXPORT_API (expected 1)")
        if not callable(getattr(module, "export", None)):
            raise ValueError("missing callable export")
        if module.export(**kwargs) is not None:
            raise ValueError("export must return None")
    finally:
        sys.modules.pop(name, None)


def _inventory(root):
    if not root.exists() or not stat.S_ISDIR(root.lstat().st_mode):
        raise ValueError("wrapper must create an output directory")
    files = {}
    pending = [root]
    while pending:
        for path in pending.pop().iterdir():
            info = path.lstat()
            relative = path.relative_to(root).as_posix()
            if stat.S_ISDIR(info.st_mode):
                pending.append(path)
            elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                with path.open("rb") as stream:
                    files[relative] = hashlib.file_digest(stream, "sha256").hexdigest()
            else:
                raise ValueError(f"unsafe wrapper output: {relative}")
    return files


def _publish(parent, stage, output):
    # An existence check followed by rename can replace an empty directory
    # created by another exporter. Linux RENAME_NOREPLACE closes that race.
    rename = ctypes.CDLL(None, use_errno=True).renameat2
    if rename(parent, os.fsencode(stage), parent, os.fsencode(output), 1):
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), output)


def _discard(parent, name):
    try:
        mode = os.stat(name, dir_fd=parent, follow_symlinks=False).st_mode
    except FileNotFoundError:
        return
    if stat.S_ISDIR(mode):
        shutil.rmtree(name, dir_fd=parent)
    else:
        os.unlink(name, dir_fd=parent)


def run_wrapper(args, compiled, artifact):
    result = compiled.result
    project = result.physical_inputs.project_manifest
    output = args.output.absolute()
    stage = output.with_name(".zlang-export-" + secrets.token_hex(16))
    payload = _wrapper_bytes(args.wrapper_path)
    if _digest(payload) != args.wrapper_sha256:
        raise ValueError("wrapper changed during compilation")
    hashes = compiled.export_inputs
    compiler = _compiler_identity()
    rtl = _digest(artifact.text.encode())
    companions = {item.logical_path: item.file_hash for item in artifact.companions}

    def verify_inputs():
        if (
            snapshot(result.physical_inputs, args, compiled.source_digest) != hashes
            or _digest(_wrapper_bytes(args.wrapper_path)) != args.wrapper_sha256
            or _compiler_identity() != compiler
        ):
            raise ValueError("inputs changed during export")

    verify_inputs()
    parent = _open_root(output.parent, create=True)
    published = False
    try:
        log = io.StringIO()
        try:
            with redirect_stdout(log), redirect_stderr(log):
                _invoke(
                    args.wrapper_path,
                    payload,
                    dict(
                        ir=result.ir,
                        artifact=artifact,
                        project=project,
                        profile=args.profile,
                        output=stage,
                        argv=list(args.wrapper_args),
                        wrapper_sha256=args.wrapper_sha256,
                    ),
                )
        except SystemExit as error:
            raise ValueError(
                f"wrapper exited ({error.code}): {log.getvalue()[-1000:]}"
            ) from error
        if not os.path.samestat(os.fstat(parent), output.parent.stat()):
            raise ValueError("output parent changed")
        files = _inventory(stage)
        if not any(
            key.endswith((".sv", ".v")) and value == rtl for key, value in files.items()
        ):
            raise ValueError("missing byte-exact emitted RTL")
        if any(files.get(key) != value for key, value in companions.items()):
            raise ValueError("missing or changed companion")
        receipt = {
            "schema": "zlang-compile-export-v1",
            "compiler": __version__,
            "compiler_identity": compiler,
            "profile": args.profile,
            "top": artifact.module,
            "wrapper": args.export.as_posix(),
            "wrapper_sha256": args.wrapper_sha256,
            "argv_sha256": _digest(json.dumps(args.wrapper_args).encode()),
            "selected_ir_identity": artifact.selected_ir_identity,
            "rtl_sha256": rtl,
            "inputs": {
                path.relative_to(project.parent).as_posix(): digest
                for path, digest in hashes.items()
                if path.is_relative_to(project.parent)
            },
            "external_input_hashes": sorted(
                digest
                for path, digest in hashes.items()
                if not path.is_relative_to(project.parent)
            ),
            "files": files,
        }
        with (stage / RECEIPT).open("x", encoding="utf-8") as stream:
            json.dump(receipt, stream, sort_keys=True, indent=2)
            stream.write("\n")
        verify_inputs()
        _publish(parent, stage.name, output.name)
        published = True
    finally:
        try:
            if not published:
                _discard(parent, stage.name)
        finally:
            os.close(parent)

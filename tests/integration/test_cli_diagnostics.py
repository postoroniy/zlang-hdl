from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from zlang.diagnostics import DiagnosticError
from zlang.workspace import load_project_workspace, update_project_lock


ROOT = Path(__file__).resolve().parents[2]


def _run(source: Path, diagnostic_format: str = "text", *extra: str):
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "zlang.cli",
            "--diagnostic-format",
            diagnostic_format,
            *extra,
            str(source),
        ],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )


def test_json_parse_diagnostic_is_one_stable_object(tmp_path: Path) -> None:
    source = tmp_path / "bad.zhl"
    source.write_text("module Bad { out y:u8 y= }")
    result = _run(source, "json")

    assert result.returncode == 1
    assert result.stdout == ""
    payload = json.loads(result.stderr)
    assert payload == {
        "schema": "zlang-diagnostic-v1",
        "severity": "error",
        "code": "ZL-PARSE-001",
        "message": payload["message"],
        "primary": {
            "construct": "syntax error",
            "digest": None,
            "source_unit": None,
            "span": {
                "start_line": 1,
                "start_column": 26,
                "end_line": 1,
                "end_column": 27,
            },
        },
        "notes": [],
        "fixes": [],
    }
    assert payload["message"].startswith("syntax error at line 1, column")


def test_combinational_cycle_has_a_located_path_and_an_advisory_fix(tmp_path: Path) -> None:
    source = tmp_path / "feedback.zhl"
    source.write_text(
        "module Loop {\n"
        "    in rx:rv<u8> out tx:rv<u8>\n"
        "    tx.payload=rx.payload\n"
        "    tx.valid=rx.ready\n"
        "    rx.ready=tx.valid\n"
        "}\n"
    )
    rtl = tmp_path / "feedback.sv"
    checked = _run(source, "json", "--check")
    emitted = _run(source, "text", "--systemverilog", str(rtl))
    assert checked.returncode == emitted.returncode == 1
    assert not rtl.exists()
    diagnostic = json.loads(checked.stderr)
    assert diagnostic["code"] == "ZL-SEMANTIC-COMBINATIONAL-CYCLE"
    assert diagnostic["message"] == "combinational ready/valid dependency cycle: tx.valid -> rx.ready -> tx.valid"
    assert diagnostic["primary"]["span"]["start_line"] == 5
    assert diagnostic["primary"]["span"]["start_column"] == 14
    assert "same cycle" in diagnostic["notes"][0]
    assert "registered state" in diagnostic["fixes"][0]
    assert f"{source}:5:14: error[{diagnostic['code']}]" in emitted.stderr
    assert diagnostic["message"] in emitted.stderr
    assert diagnostic["fixes"][0] in emitted.stderr


def test_duplicate_project_import_keeps_location_across_index_cache_and_overlay(
    tmp_path: Path, monkeypatch,
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    project = tmp_path / "project"
    sources = project / "src"
    sources.mkdir(parents=True)
    (project / "zlang.toml").write_text(
        'schema=1\n[project]\nname="demo"\nversion="1"\nsource-root="src"\n'
    )
    top = sources / "top.zhl"
    leaf = sources / "leaf.zhl"
    top.write_text("import demo.leaf\nmodule Top { out y:bit y=0 }\n")
    imports = "import std.bus.reg as first\n"
    body = "module Leaf { out value:bit value=0 }\n"
    leaf.write_text(imports + body)
    update_project_lock(project)
    lock = project / "zlang.lock"
    original_lock = lock.read_bytes()
    assert _run(top, "json", "--check", "--project", str(project)).returncode == 0

    for alias in ("first", "second"):
        repeated = f"import std.bus.reg as {alias}"
        invalid = imports + repeated + "\n" + body
        with pytest.raises(DiagnosticError) as overlay:
            load_project_workspace(top, project=project, source_overlays={leaf: invalid})
        error = overlay.value
        assert error.code == "ZL-IMPORT-DUPLICATE"
        assert error.physical_source == leaf
        assert bool(error.machine_fixes) == (alias == "first")
        leaf.write_text(invalid)
        for _ in range(2):  # Separate processes exercise cold and deferred parse-index reads.
            result = _run(top, "json", "--check", "--project", str(project))
            assert result.returncode == 1 and result.stdout == ""
            payload = json.loads(result.stderr)
            assert payload["code"] == error.code
            assert payload["primary"] == error.primary.to_data()
            assert payload["primary"]["source_unit"] == "demo.leaf"
            assert payload["primary"]["span"] == {
                "start_line": 2, "start_column": 1, "end_line": 2,
                "end_column": len(repeated) + 1,
            }
        with pytest.raises(DiagnosticError) as failed_update:
            update_project_lock(project)
        assert failed_update.value.primary == error.primary
        assert lock.read_bytes() == original_lock
        leaf.write_text(imports + body)
    assert _run(top, "json", "--check", "--project", str(project)).returncode == 0


@pytest.mark.parametrize("diagnostic_format", ("text", "json"))
@pytest.mark.parametrize("extra", ((), ("--check",)))
@pytest.mark.parametrize("body,code,message,column", (
    ("    values = vec![]\n    values", "ZL-PARSE-001", "only immutable inferred bindings", 17),
    ("    value = 1", "ZL-PARSE-001", "callable body requires one final result expression", 5),
    ("    []", "ZL-SEMANTIC-001", "empty vector literal has no element type", 5),
))
def test_callable_errors_are_cli_diagnostics_without_tracebacks(
    tmp_path, diagnostic_format, extra, body, code, message, column,
):
    source = tmp_path / "invalid.zhl"
    source.write_text("fn build() {\n" + body + "\n}\n")
    result = _run(source, diagnostic_format, *extra)
    assert result.returncode == 1
    assert result.stdout == ""
    assert "Traceback" not in result.stderr and "VisitError" not in result.stderr
    if diagnostic_format == "json":
        payload = json.loads(result.stderr)
        assert payload["code"] == code
        assert message in payload["message"]
        assert payload["primary"]["span"]["start_line"] == 2
        assert payload["primary"]["span"]["start_column"] == column
    else:
        assert result.stderr.startswith(f"zlang: {source}:2:{column}: error[{code}]: ")
        assert message in result.stderr


def test_json_semantic_diagnostic_carries_code_origin_and_fix(tmp_path: Path) -> None:
    source = tmp_path / "bad_width.zhl"
    source.write_text("module Bad { in a:u8 out y:u8 y=a+a }")
    result = _run(source, "json")

    assert result.returncode == 1
    payload = json.loads(result.stderr)
    assert payload["code"] == "ZL-WIDTH-ASSIGNMENT"
    assert payload["message"] == "cannot assign u9 expression to u8 output 'y'"
    assert payload["primary"]["construct"] == "operator +"
    assert payload["fixes"] == ["use an explicit exact-width conversion"]


def test_text_format_default_and_explicit_are_byte_compatible(tmp_path: Path) -> None:
    source = tmp_path / "bad_width.zhl"
    source.write_text("module Bad { in a:u8 out y:u8 y=a+a }")
    default = subprocess.run(
        [sys.executable, "-m", "zlang.cli", str(source)],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    explicit = _run(source, "text")

    assert explicit.returncode == default.returncode == 1
    assert explicit.stdout == default.stdout == ""
    assert explicit.stderr == default.stderr
    assert explicit.stderr == (
        f"zlang: {source}:1:33: error[ZL-WIDTH-ASSIGNMENT]: "
        "cannot assign u9 expression to u8 output 'y'\n"
    )


def test_text_parse_diagnostic_reports_physical_file_line_and_column(
    tmp_path: Path,
) -> None:
    source = tmp_path / "bad_parse.zhl"
    source.write_text("module Bad {\n  out y:u8\n  y =\n}\n")

    result = _run(source)

    assert result.returncode == 1
    assert result.stderr.startswith(
        f"zlang: {source}:4:1: error[ZL-PARSE-001]: syntax error at line 4, column 1:"
    )


def test_transitive_project_diagnostic_reports_imported_file_and_exact_span(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    sources = project / "src"
    sources.mkdir(parents=True)
    (project / "zlang.toml").write_text(
        'schema=1\n[project]\nname="demo"\nversion="1"\nsource-root="src"\n'
    )
    leaf = sources / "leaf.zhl"
    leaf.write_text(
        "module Leaf {\n"
        "  in a:u8\n"
        "  out y:u8\n"
        "  y = missing\n"
        "}\n"
    )
    helper = sources / "helper.zhl"
    helper.write_text(
        "import demo.leaf\n"
        "module Helper {\n"
        "  in a:u8\n"
        "  out y:u8\n"
        "  child : Leaf\n"
        "  a -> child.a\n"
        "  child.y -> y\n"
        "}\n"
    )
    top = sources / "top.zhl"
    top.write_text(
        "import demo.helper\n"
        "module Top {\n"
        "  in a:u8\n"
        "  out y:u8\n"
        "  child : Helper\n"
        "  a -> child.a\n"
        "  child.y -> y\n"
        "}\n"
    )
    update_project_lock(project / "zlang.toml")

    text = _run(top)
    structured = _run(top, "json")

    assert text.returncode == structured.returncode == 1
    assert text.stderr == (
        f"zlang: {leaf}:4:7: error[ZL-SEMANTIC-001]: "
        "unknown input 'missing'\n"
    )
    payload = json.loads(structured.stderr)
    assert payload["code"] == "ZL-SEMANTIC-001"
    assert payload["primary"]["source_unit"] == "demo.leaf"
    assert payload["primary"]["span"] == {
        "start_line": 4,
        "start_column": 7,
        "end_line": 4,
        "end_column": 14,
    }


def test_project_parse_diagnostic_reports_the_actual_imported_file(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    sources = project / "src"
    sources.mkdir(parents=True)
    manifest = project / "zlang.toml"
    manifest.write_text(
        'schema=1\n[project]\nname="demo"\nversion="1"\nsource-root="src"\n'
    )
    leaf = sources / "leaf.zhl"
    leaf.write_text("module Leaf { out y:u8 y=0 }\n")
    top = sources / "top.zhl"
    top.write_text(
        "import demo.leaf\n"
        "module Top {\n"
        "  out y:u8\n"
        "  y = 0\n"
        "}\n"
    )
    update_project_lock(manifest)
    leaf.write_text(
        "module Leaf {\n"
        "  out y:u8\n"
        "  y =\n"
        "}\n"
    )

    text = _run(top)
    structured = _run(top, "json")

    assert text.returncode == structured.returncode == 1
    assert text.stderr.startswith(
        f"zlang: {leaf.resolve()}:4:1: error[ZL-PARSE-001]: "
        "syntax error at line 4, column 1:"
    )
    assert str(top) not in text.stderr
    payload = json.loads(structured.stderr)
    assert payload["code"] == "ZL-PARSE-001"
    assert payload["primary"]["source_unit"] == "demo.leaf"
    assert payload["primary"]["span"] == {
        "start_line": 4,
        "start_column": 1,
        "end_line": 4,
        "end_column": 2,
    }


def test_json_top_selection_and_io_errors_have_stable_codes(tmp_path: Path) -> None:
    source = tmp_path / "good.zhl"
    source.write_text("module Good { out y:u8 y=0 }")
    top = _run(source, "json", "--top", "Missing")
    assert top.returncode == 1
    assert json.loads(top.stderr)["code"] == "ZL-TOP-001"

    missing = _run(tmp_path / "missing.zhl", "json")
    assert missing.returncode == 1
    payload = json.loads(missing.stderr)
    assert payload["code"] == "ZL-IO-001"
    assert payload["message"].startswith("cannot read source file 'missing.zhl':")


def test_legacy_source_suffixes_are_rejected_before_file_io(tmp_path: Path) -> None:
    for suffix in (".zl", ".zlang"):
        source = tmp_path / f"legacy{suffix}"
        source.write_text("module Legacy { out y:u8 y=0 }")

        result = _run(source, "json")

        assert result.returncode == 1
        assert result.stdout == ""
        payload = json.loads(result.stderr)
        assert payload["code"] == "ZL-SOURCE-EXTENSION"
        assert "rename the file to 'legacy.zhl'" in payload["message"]
        assert payload["fixes"] == ["rename the source file to use '.zhl'"]

        missing = _run(tmp_path / f"also-legacy{suffix}", "json")
        assert json.loads(missing.stderr)["code"] == "ZL-SOURCE-EXTENSION"


@pytest.mark.parametrize("diagnostic_format", ("text", "json"))
def test_mixed_register_writers_include_file_line_and_column(tmp_path, diagnostic_format):
    source = tmp_path / "accumulator.zhl"
    source.write_text(
        "module Accumulator {\n"
        "    clock clk reset rst\n"
        "    in enable : bit\n"
        "    in value : u8\n"
        "    out reg total : u9 = 0\n"
        "    total <- 0\n"
        "    when enable {\n"
        "        total <- truncate<9>(total + value)\n"
        "    }\n}\n"
    )
    result = _run(source, diagnostic_format, "--check")
    assert result.returncode == 1
    assert result.stdout == ""
    if diagnostic_format == "json":
        diagnostic = json.loads(result.stderr)
        assert diagnostic["primary"]["source_unit"] == source.name
        assert diagnostic["primary"]["span"] == {
            "start_line": 8, "start_column": 9,
            "end_line": 8, "end_column": 14,
        }
    else:
        assert result.stderr.startswith(
            f"zlang: {source}:8:9: error[ZL-SEMANTIC-001]: "
        )
    assert "register 'total' has both a rule action and next-state assignment" in result.stderr

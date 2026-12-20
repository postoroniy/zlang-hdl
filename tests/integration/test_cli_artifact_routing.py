"""CLI publication policy tests.

The compiler may construct all requested backend/report artifacts internally,
but only an explicit sink (or the legacy no-option invocation) controls what
is published to stdout.
"""

from contextlib import redirect_stderr, redirect_stdout
import json
import hashlib
import io
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from zlang.cli import main


ROOT = Path(__file__).resolve().parents[2]
VERILATOR = shutil.which("verilator")


class CliArtifactRoutingTests(unittest.TestCase):
    source = str(ROOT / "examples/alu.zhl")

    def invoke(self, arguments: list[str]) -> tuple[int, str]:
        captured = io.StringIO()
        with redirect_stdout(captured):
            status = main([self.source, *arguments])
        return status, captured.getvalue()

    def invoke_with_stderr(self, arguments: list[str]) -> tuple[int, str, str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            status = main([self.source, *arguments])
        return status, stdout.getvalue(), stderr.getvalue()

    def test_no_option_rejects_implicit_artifact_emission(self) -> None:
        stderr = io.StringIO()
        with redirect_stderr(stderr), self.assertRaises(SystemExit) as raised:
            self.invoke([])
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("select --check, --systemverilog", stderr.getvalue())


    def test_lint_diagnostics_block_publication_even_on_zero_exit(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "ALU.sv"
            output.write_bytes(b"previous RTL")
            source_map = Path(temporary) / "ALU.sv.zmap.json"
            source_map.write_bytes(b"previous source map")
            manifest = Path(temporary) / "ALU.json"
            for code, returncode in (("WIDTHEXPAND", 1), ("UNSIGNED", 0)):
                with self.subTest(code=code), patch(
                    "zlang.toolchain.subprocess.run",
                    return_value=subprocess.CompletedProcess(
                        [], returncode, "", f"%Warning-{code}: synthetic lint diagnostic",
                    ),
                ) as lint:
                    stderr = io.StringIO()
                    with redirect_stderr(stderr), self.assertRaises(SystemExit) as raised:
                        self.invoke([
                            "--systemverilog", str(output),
                            "--source-map", str(source_map),
                            "--implementation-manifest", str(manifest),
                            "--verilator-lint", "--verilator", "verilator",
                        ])
                    self.assertEqual(raised.exception.code, 2)
                    self.assertIn(code, stderr.getvalue())
                    self.assertEqual(lint.call_args.args[0][:2], ["verilator", "--lint-only"])
                    self.assertNotIn("-Wno-fatal", lint.call_args.args[0])
                    self.assertEqual(output.read_bytes(), b"previous RTL")
                    self.assertEqual(source_map.read_bytes(), b"previous source map")
                    self.assertFalse(manifest.exists())

    def test_explicit_backend_can_publish_structured_source_map(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "ALU.sv"
            source_map = Path(temporary) / "ALU.sv.zmap.json"
            status, stdout = self.invoke(
                [
                    "--systemverilog", str(output),
                    "--source-map", str(source_map),
                ]
            )
            self.assertEqual(status, 0)
            self.assertEqual(stdout, "")
            payload = json.loads(source_map.read_text())
            self.assertEqual(payload["backend"], "direct_systemverilog")
            self.assertEqual(
                payload["artifact_hash"],
                hashlib.sha256(output.read_text().encode()).hexdigest(),
            )
            self.assertTrue(payload["entries"])
            self.assertEqual(
                payload["entries"][0]["source_origin"]["source_unit"],
                Path(self.source).name,
            )
            self.assertEqual(
                payload["entries"][0]["source_origin"]["digest"],
                hashlib.sha256(Path(self.source).read_bytes()).hexdigest(),
            )

    def test_source_map_requires_one_explicit_backend_output(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            source_map = Path(temporary) / "ALU.zmap.json"
            with self.assertRaises(SystemExit) as raised:
                self.invoke(["--source-map", str(source_map)])
            self.assertEqual(raised.exception.code, 2)
            self.assertFalse(source_map.exists())


    def test_check_reports_success_without_emitting_backend_text(self) -> None:
        status, stdout, stderr = self.invoke_with_stderr(["--check"])
        self.assertEqual(status, 0)
        self.assertIn("zlang: ok:", stdout)
        self.assertIn("syntax and semantics valid", stdout)
        self.assertIn("1 module", stdout)
        self.assertEqual(stderr, "")

    def test_check_validates_modules_not_selected_by_default(self) -> None:
        source = (
            "module Broken { in a:u8 out y:u8 y = missing } "
            "module DefaultTop { in a:u8 out y:u8 y = a }"
        )
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "multi.zhl"
            path.write_text(source)
            stdout = io.StringIO()
            stderr = io.StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                status = main([str(path), "--check"])
            self.assertEqual(status, 1)
            self.assertEqual(stdout.getvalue(), "")
            self.assertIn("while checking module 'Broken'", stderr.getvalue())
            self.assertIn("unknown input 'missing'", stderr.getvalue())
            self.assertIn(
                f"zlang: {path}:1:38: error[ZL-SEMANTIC-001]",
                stderr.getvalue(),
            )

    def test_check_with_top_checks_only_the_selected_module(self) -> None:
        source = (
            "module Broken { in a:u8 out y:u8 y = missing } "
            "module DefaultTop { in a:u8 out y:u8 y = a }"
        )
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "multi.zhl"
            path.write_text(source)
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                status = main([str(path), "--check", "--top", "DefaultTop"])
            self.assertEqual(status, 0)
            self.assertIn("top DefaultTop", stdout.getvalue())


    def test_check_rejects_artifact_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "ALU.sv"
            with self.assertRaises(SystemExit) as raised:
                self.invoke(["--check", "--systemverilog", str(output)])
            self.assertEqual(raised.exception.code, 2)
            self.assertFalse(output.exists())

    def test_removed_systemverilog_alias_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "ALU-compat.sv"
            with self.assertRaises(SystemExit) as raised:
                self.invoke(["--experimental-systemverilog", str(output)])
            self.assertEqual(raised.exception.code, 2)
            self.assertFalse(output.exists())




    def test_report_only_output_is_a_silent_explicit_sink(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "ALU.ir"
            status, stdout = self.invoke(["--high-level-ir", str(output)])
            self.assertEqual(status, 0)
            self.assertEqual(stdout, "")
            self.assertTrue(output.is_file())
            self.assertIn("stage high_level", output.read_text())


if __name__ == "__main__":
    unittest.main()

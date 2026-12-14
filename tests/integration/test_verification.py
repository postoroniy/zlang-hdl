from contextlib import redirect_stdout
import io
from pathlib import Path
import tempfile
import unittest

from zlang.cli import main


ROOT = Path(__file__).resolve().parents[2]


class VerificationIntegrationTests(unittest.TestCase):
    def test_cli_writes_bindable_contract_artifact(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            rtl_path = root / "ContractedAdd.sv"
            sva_path = root / "ContractedAdd.contracts.sv"
            with redirect_stdout(io.StringIO()):
                status = main(
                    [
                        str(ROOT / "examples/contracted_add.zhl"),
                        "--systemverilog",
                        str(rtl_path),
                        "--contracts-sva",
                        str(sva_path),
                    ]
                )

            self.assertEqual(status, 0)
            self.assertIn("module ContractedAdd", rtl_path.read_text())
            contracts = sva_path.read_text()
            self.assertTrue(contracts.startswith("`default_nettype none\n"))
            self.assertTrue(contracts.endswith("`default_nettype wire\n"))
            module_header, _ = contracts.split(");", 1)
            self.assertIn("input wire logic clk", module_header)
            self.assertNotRegex(module_header, r"\binput\b(?!\s+wire\s+logic\b)")
            self.assertEqual(
                contracts,
                (ROOT / "examples/generated/ContractedAdd.contracts.sv").read_text(),
            )


if __name__ == "__main__":
    unittest.main()

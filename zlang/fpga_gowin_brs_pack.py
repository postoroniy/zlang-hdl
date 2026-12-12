"""Pack BRS-100 r1.0 with the explicit voltage on clock pad 52.

Run as a script with the verified OSS CAD Suite's bundled Python. Apicula's
pinned GW1N-9C packer only records BANK_VCCIO from outputs, then falls back
to 1.2 V for this input-only bank. Supply the routed input's explicit value
before Apicula performs its normal bank validation and fuse generation.
"""

from __future__ import annotations

import json
from pathlib import Path


# GW1N-9C tile coordinates (row, column) and expected fuse values for
# clock pad 52 at LVCMOS33 and bank 1 at 3.3 V, using the pinned chip DB.
_CLOCK_FUSES = {
    "bank_control": ((0, 46), ((10, 62, 0), (11, 62, 1), (12, 62, 0), (13, 62, 0))),
    "clock_pad": ((16, 46), ((5, 63, 1), (9, 65, 1), (13, 62, 0))),
}


def clock_fuse_readback(tiles: dict) -> dict:
    """Check both voltage-sensitive fuse groups in the decoded bitstream."""
    result = {"bank": 1, "pad": "52", "bank_vccio": "3.3"}
    for name, (tile, expected) in _CLOCK_FUSES.items():
        bitmap = tiles[tile]
        observed = [[row, col, int(bitmap[row][col])] for row, col, _ in expected]
        if observed != [list(fuse) for fuse in expected]:
            raise ValueError(f"BRS-100 packed clock {name} fuses do not match 3.3 V")
        result[name] = {"tile": list(tile), "bits": observed}
    return result


def main() -> None:
    from apycula import bslib, chipdb, gowin_pack

    class BrsClockDevice(gowin_pack.GW1N_9C):
        def check_io_banks(self):
            bank = self.io_banks[1]
            if bank.has_outputs or bank.has_lvds_outputs or len(bank.bels) != 1:
                raise ValueError("BRS-100 clock bank must contain only the pad 52 input")
            clock = bank.bels[0]
            if (clock.x, clock.y, clock.idx_str, clock.cell.typ) != (46, 16, "A", "IBUF"):
                raise ValueError("BRS-100 clock input is not at pad 52")
            if (clock.cell.attrs.get("IO_TYPE"), clock.cell.attrs.get("BANK_VCCIO")) != (
                "LVCMOS33", "3.3",
            ):
                raise ValueError("BRS-100 clock requires routed LVCMOS33 and explicit BANK_VCCIO=3.3")
            bank.check_or_set_attr(clock, "BANK_VCCIO")
            super().check_io_banks()
            if bank.bank_vccio != "3.3":
                raise ValueError("BRS-100 packer did not honor the clock bank voltage")

    args = gowin_pack.CliArgs()
    routed = gowin_pack.Netlist(args)
    if args.get_device() != "GW1N-9C":
        raise ValueError("BRS-100 clock packer requires GW1N-9C")
    device = BrsClockDevice(args, routed)
    bitstream = gowin_pack.create_output_bitstream(args, device)
    pack = gowin_pack.Pack(args, routed, device)
    pack.route()
    pack.set_const_fuses()
    pack.place()
    bitstream.set_fuses(pack.get_fuses())
    bitstream.write()

    bitmap, *_ = bslib.read_bitstream(args.get_output_filename())
    readback = clock_fuse_readback(chipdb.tile_bitmap(device.chipdb.db, bitmap, empty=True))
    Path("clock-bank-fuses.json").write_text(json.dumps(readback, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()

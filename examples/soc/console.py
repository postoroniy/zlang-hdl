"""Stop-and-wait register console for the BRS-100 SoC example."""

import argparse
from contextlib import contextmanager
from functools import reduce
import operator
import os
from pathlib import Path
import select
import struct
import termios
import time


BYTE_SPACING = 0.001
REPLY_TIMEOUT = 1.0


def checksum(payload):
    return reduce(operator.xor, payload, 0)


def request(sequence, opcode, address=0, data=0, mask=0):
    if opcode not in (1, 2, 3) or not 0 <= mask <= 15:
        raise ValueError("invalid opcode or byte mask")
    payload = struct.pack("<BBIIB", sequence, opcode, address, data, mask)
    return bytes([0xA5]) + payload + bytes([checksum(payload)])


def reply(frame, sequence):
    if (len(frame) != 8 or frame[0] != 0x5A or frame[1] != sequence
            or frame[-1] != checksum(frame[1:-1])):
        raise ValueError("bad reply framing, sequence or checksum")
    return frame[2], int.from_bytes(frame[3:7], "little")


@contextmanager
def serial_port(path):
    fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    try:
        saved = termios.tcgetattr(fd)
        settings = termios.tcgetattr(fd)
        settings[:6] = [0, 0, termios.CS8 | termios.CREAD | termios.CLOCAL, 0,
                        termios.B115200, termios.B115200]
        settings[6][termios.VMIN] = 0
        settings[6][termios.VTIME] = 0
        termios.tcsetattr(fd, termios.TCSANOW, settings)
        try:
            termios.tcflush(fd, termios.TCIFLUSH)
            yield fd
        finally:
            termios.tcsetattr(fd, termios.TCSANOW, saved)
    finally:
        os.close(fd)


def transact(fd, packet):
    for byte in packet:
        if os.write(fd, bytes([byte])) != 1:
            raise OSError("serial write did not complete")
        # A stop-and-wait request is always paced. No automatic write retries.
        time.sleep(BYTE_SPACING)
    deadline = time.monotonic() + REPLY_TIMEOUT
    frame = bytearray()
    while len(frame) < 8:
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not select.select([fd], [], [], remaining)[0]:
            raise TimeoutError("timed out waiting for the BRS reply")
        part = os.read(fd, 8 - len(frame))
        if not part:
            raise OSError("serial link closed during response")
        frame.extend(part)
    return reply(frame, packet[1])


def number(value):
    return int(value, 0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", required=True, type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status")
    commands.add_parser("read").add_argument("address", type=number)
    write = commands.add_parser("write")
    write.add_argument("address", type=number)
    write.add_argument("data", type=number)
    write.add_argument("--mask", type=number, default=15)
    args = parser.parse_args()
    try:
        if args.command == "status":
            packet = request(1, 3)
        elif args.command == "read":
            packet = request(1, 1, args.address)
        else:
            packet = request(1, 2, args.address, args.data, args.mask)
        with serial_port(args.port) as fd:
            code, data = transact(fd, packet)
    except (OSError, ValueError, struct.error, termios.error) as error:
        parser.exit(1, f"{error}\n")
    if code != 0:
        parser.exit(1, f"request failed, response status {code}\n")
    if args.command == "status":
        if data != 1:
            parser.exit(1, f"hardware self-test did not pass, result {data}\n")
        print("SoC self-test PASS")
    elif args.command == "read":
        print(f"0x{data:08x}")
    else:
        print("write accepted")


if __name__ == "__main__":
    main()

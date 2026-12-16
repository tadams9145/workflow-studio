"""Use a free port for the headless keyboard journey and check closure."""

import socket
import subprocess
import sys
from pathlib import Path


def run() -> None:
    address = "127.0.0.1"
    with socket.socket() as probe:
        probe.bind((address, 0))
        port = probe.getsockname()[1]
    try:
        subprocess.run(
            [sys.executable, "scripts/access_keyboard_browser_check.py", "--port", str(port)],
            cwd=Path(__file__).resolve().parents[2],
            check=True,
        )
    finally:
        with socket.socket() as probe:
            probe.settimeout(2)
            if probe.connect_ex((address, port)) == 0:
                raise RuntimeError("The keyboard check port is still busy")
            print("Keyboard check port closed.")


if __name__ == "__main__":
    run()

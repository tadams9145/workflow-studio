"""Synthetic pricing data: the 43 cases, their answer key and their source records (AR-17).

No production image installs this package.
"""

from importlib.resources import files


def answer_key_bytes() -> bytes:
    """The cases' answer key exactly as stored."""
    return files(__package__).joinpath("answer_key.json").read_bytes()

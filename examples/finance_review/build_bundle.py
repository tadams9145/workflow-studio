"""Write a Studio-importable bundle for the synthetic ACR Finance Review Desk."""

import argparse
from pathlib import Path

from examples.finance_review.catalog import make_bundle


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    make_bundle().write(args.output)


if __name__ == "__main__":
    main()

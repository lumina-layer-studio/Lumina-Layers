"""Convert ordered Lumina Box archive directories to local Stage-A v2 packages."""

import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.box_stage_a_conversion import export_box_stage_a_packages


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("archives", nargs="+", type=Path, help="Box archive directories, primary palette first")
    args = parser.parse_args()
    for package in export_box_stage_a_packages(args.archives, args.output_dir):
        print(package.path)


if __name__ == "__main__":
    main()

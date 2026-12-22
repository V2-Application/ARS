"""Part 4e A/B check — kept for FSD FS-LAR-24 references.

Same as `listing_build_parity_check.py --preset 4e` (see that script for how
to produce the two sessions). Read only.

Usage (from backend/):
    python scripts/part4e_parity_check.py 20261021_101500_123 20261021_123000_456
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from listing_build_parity_check import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(default_preset="4e"))

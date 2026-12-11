"""Unit tests. The scripts are modules in scripts/, which this puts on the import path."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

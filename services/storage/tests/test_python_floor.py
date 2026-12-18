"""The storage code must parse as the oldest supported Python, 3.11 (the floor the README states)."""

from __future__ import annotations

import ast
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src"


class PythonFloor(unittest.TestCase):
    def test_every_source_file_parses_as_python_3_11(self) -> None:
        files = sorted(SRC.rglob("*.py"))
        self.assertGreater(len(files), 10)
        for path in files:
            with self.subTest(file=path.name):
                ast.parse(path.read_text(encoding="utf-8"), filename=str(path), feature_version=(3, 11))


if __name__ == "__main__":
    unittest.main()

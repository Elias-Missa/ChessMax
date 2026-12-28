"""A program that played with Maia can end: Ctrl+C on the server once hung."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

# Just enough of lc0: it says it is ready and prints a policy.
LC0 = """#!{python}
import sys
for line in sys.stdin:
    word = line.split()[0] if line.split() else ""
    if word == "uci":
        print("option name VerboseMoveStats type check default false\\nuciok", flush=True)
    elif word == "isready":
        print("readyok", flush=True)
    elif word == "go":
        print("info string e2e4  (322 ) N: 0 (+ 0) (P: 100.00%) (WL: -)\\nbestmove e2e4", flush=True)
    elif word == "quit":
        break
"""


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in for lc0 is a script with a first line")
def test_a_program_that_used_maia_can_exit(tmp_path: Path) -> None:
    lc0 = tmp_path / "lc0"
    lc0.write_text(LC0.format(python=sys.executable), encoding="utf-8")
    lc0.chmod(0o755)
    (tmp_path / "maia-1500.pb.gz").write_bytes(b"")
    code = (
        "from server import maia\n"
        "start = 'rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1'\n"
        "print(maia.best_move(start, 1500))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=20,
        env={**os.environ, "CHESS_TRAINER_LC0": str(lc0), "CHESS_TRAINER_MAIA_WEIGHTS_DIR": str(tmp_path)},
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "('e2e4', 'maia')"

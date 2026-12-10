import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent


def test_migrations_apply_and_roll_back(tmp_path):
    env = {"DATABASE_URL": f"sqlite+aiosqlite:///{tmp_path / 'm.db'}", "PATH": ""}
    for command in (["upgrade", "head"], ["downgrade", "base"], ["upgrade", "head"]):
        result = subprocess.run(
            [sys.executable, "-m", "alembic", *command], cwd=BACKEND, env=env, capture_output=True, text=True
        )
        assert result.returncode == 0, result.stderr

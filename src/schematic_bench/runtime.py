"""Resolve benchmark tool executables without checkout-specific paths."""

import json
import os
import shutil
import subprocess
from pathlib import Path


def executable(value: str | None, default: str, env_var: str) -> str:
    requested = value or os.environ.get(env_var) or default
    found = shutil.which(requested)
    if not found:
        raise ValueError(f"Cannot find {default}; provide its path or set {env_var}.")
    return str(Path(found).resolve())


def version(command: str, flag: str) -> str:
    result = subprocess.run([command, flag], capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=30)
    if result.returncode or not result.stdout.strip():
        raise ValueError(f"{Path(command).name} did not report a version.")
    return result.stdout.strip()


def write_json(path: Path, value) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                    encoding="utf-8")

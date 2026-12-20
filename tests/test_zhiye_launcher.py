"""Exercise the Windows launcher under Windows PowerShell and/or PowerShell Core."""
import shutil
import subprocess
from pathlib import Path

import pytest

SHELLS = [path for name in ("powershell.exe", "pwsh") if (path := shutil.which(name))]


@pytest.mark.parametrize("shell", SHELLS)
def test_startup_and_port_recovery(shell, tmp_path):
    result = subprocess.run(
        [shell, "-NoProfile", "-NonInteractive", "-File", str(Path(__file__).with_name("zhiye_launcher.ps1"))],
        capture_output=True, cwd=tmp_path, timeout=45,
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert b"launcher scenarios passed" in result.stdout
    assert b"http://localhost:9475/" in result.stdout

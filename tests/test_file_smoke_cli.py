from pathlib import Path
import subprocess
import sys


def test_smoke_cli_documents_manual_and_provider_modes():
    result = subprocess.run([sys.executable, str(Path(__file__).parents[1] / 'scripts/document_smoke.py'), '--help'],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert '--password-file' in result.stdout
    assert '--generate' in result.stdout
    assert '--resume-job' in result.stdout

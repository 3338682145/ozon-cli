"""Invoke the CLI in its own interpreter without changing the caller's import path."""
from pathlib import Path
import subprocess
import sys


def run(args, **options):
    """Run CLI arguments with subprocess.run options and return a CompletedProcess."""
    package = Path(__file__).resolve().parent
    script = package / '_runtime' / 'cli.py'
    # An editable installation points at src/ozon_cli in a source checkout.
    if package.parent.name == 'src' and (package.parent.parent / 'pyproject.toml').is_file():
        script = package.parent.parent / 'cli.py'
    return subprocess.run([sys.executable, '-EsB', str(script), *args], shell=False, **options)


def main():
    return run(sys.argv[1:]).returncode

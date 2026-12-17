"""Set both package versions and the provider pin, then regenerate uv.lock."""
import argparse
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def order(version):
    if not re.fullmatch(r"(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}|1\.0\.0b[1-9][0-9]{0,5}", version):
        raise SystemExit("Expected MAJOR.MINOR.PATCH or 1.0.0bN")
    base, _, beta = version.partition("b")
    return (*map(int, base.split(".")), not beta, int(beta or 0))


def bump(version):
    files = [ROOT / each for each in ("exchange_mail/__init__.py", "pyproject.toml",
                                       "hx_live_provider/pyproject.toml", "uv.lock")]
    original = {path: path.read_text() for path in files}
    current = re.search(r'^__version__ = "([0-9.b]+)"$', original[files[0]], re.M)[1]
    if order(version) <= order(current):
        raise SystemExit("Choose a newer version")
    replacements = {}
    for path, field in zip(files, ("__version__", "version", "version")):
        old = f'{field} = "{current}"'
        if original[path].count(old) != 1:
            raise SystemExit(f"Version mismatch in {path}")
        replacements[path] = original[path].replace(old, f'{field} = "{version}"')
    pin = f'"exchange-mail=={current}"'
    if pin not in replacements[files[2]]:
        raise SystemExit("Provider pin mismatch")
    replacements[files[2]] = replacements[files[2]].replace(pin, f'"exchange-mail=={version}"')
    try:
        for path, text in replacements.items():
            path.write_text(text)
        subprocess.run(["uv", "lock"], cwd=ROOT, check=True)
    except BaseException:
        for path, text in original.items():
            path.write_text(text)
        raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("version")
    bump(parser.parse_args().version)

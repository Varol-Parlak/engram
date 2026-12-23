"""Run the built Windows GUI executable without installing it or reading user data."""
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory


def main():
    executable = Path("dist/EngramSetup.exe").resolve(strict=True)
    with TemporaryDirectory() as directory:
        subprocess.run([str(executable), "--smoke-test", directory], check=True, timeout=80)
        marker = Path(directory) / "smoke-test.ok"
        print(marker.read_text(encoding="utf-8").strip())


if __name__ == "__main__":
    main()

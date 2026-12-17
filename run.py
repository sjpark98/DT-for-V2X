"""One-command launcher for a checkout or a downloaded GitHub source ZIP."""

from __future__ import annotations

import hashlib
import importlib.metadata as metadata
import io
import os
import subprocess
import sys
import venv
from pathlib import Path
from urllib.request import urlopen
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parent
PIN = "ed26f04f463ceb5d2bee4357147da3ce30248f0c"
SOURCE_SHA256 = "3b6643ec1c5ab20b0897ef787fd9ca565ae0c5c603339d676a207e97ccd4e497"


def prepare_baker():
    folder = ROOT / "third_party" / "scene-baker"
    if (folder / "scenebaker/__init__.py").is_file():
        return
    print("Preparing SceneBaker from github.com/hslyu/sionna-scene-baker", flush=True)
    if (ROOT / ".git").exists():
        subprocess.run(
            ["git", "submodule", "update", "--init", "--", "third_party/scene-baker"],
            cwd=ROOT,
            env={**os.environ, "GIT_LFS_SKIP_SMUDGE": "1"},
            check=True,
        )
        return
    # A GitHub source archive contains an empty submodule directory.
    url = f"https://codeload.github.com/hslyu/sionna-scene-baker/zip/{PIN}"
    with urlopen(url, timeout=60) as response:
        data = response.read()
    if hashlib.sha256(data).hexdigest() != SOURCE_SHA256:
        raise SystemExit(
            "SceneBaker ZIP checksum mismatch. Use the Git clone instructions in README.md."
        )
    with ZipFile(io.BytesIO(data)) as z:
        for name in z.namelist():
            sub = Path(name).relative_to(f"sionna-scene-baker-{PIN}")
            if (
                name.endswith("/")
                or not sub.parts
                or sub.parts[0] not in ("scenebaker", "src", "LICENSE", "README.md")
            ):
                continue
            dest = folder / sub
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(z.read(name))


def ready():
    try:
        from packaging.requirements import Requirement

        for line in (ROOT / "requirements.txt").read_text().splitlines():
            if not line.strip() or line.startswith("#"):
                continue
            req = Requirement(line)
            if not req.specifier.contains(metadata.version(req.name)):
                return False
        return True
    except (ImportError, metadata.PackageNotFoundError):
        return False


def prepare_python():
    if ready():
        return
    # Install only into a project-owned environment, leaving the caller's Python intact.
    folder = ROOT / ".dt-runtime"
    exe = folder / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if Path(sys.prefix).resolve() == folder.resolve():
        raise SystemExit(
            "The local environment is incomplete. Install requirements.txt in a clean Python 3.11 environment."
        )
    if not exe.exists():
        print("Creating the local Python environment in .dt-runtime", flush=True)
        venv.create(folder, with_pip=True)
    if subprocess.run(
        [str(exe), "-c", "import run; raise SystemExit(not run.ready())"], cwd=ROOT
    ).returncode:
        pip = [str(exe), "-m", "pip", "install", "--disable-pip-version-check"]
        if sys.platform.startswith("linux") and os.uname().machine == "x86_64":
            subprocess.run(
                [*pip, "--index-url", "https://download.pytorch.org/whl/cpu", "torch==2.9.1"],
                check=True,
            )
        subprocess.run([*pip, "-r", str(ROOT / "requirements.txt")], check=True)
    os.execv(str(exe), [str(exe), str(ROOT / "run.py"), *sys.argv[1:]])


if __name__ == "__main__":
    if sys.version_info < (3, 11):
        raise SystemExit("Run this launcher with Python 3.11 or later.")
    prepare_baker()
    prepare_python()
    from dt_v2x.__main__ import main

    main(launcher=True)

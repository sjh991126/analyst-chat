"""Build a standalone Shade Tracker HK executable with PyInstaller.

    pip install pyinstaller
    python tools/build_exe.py

Produces dist/ShadeTrackerHK (ShadeTrackerHK.exe on Windows): one file,
double-clickable, no Python required on the machine that runs it. Build on
the platform you are shipping to -- PyInstaller does not cross-compile, so
a Windows .exe must be built on Windows.

Why this works without touching the app: server.py and hkdata.py resolve
static/ and data/ relative to their own __file__. In a frozen build the
modules and the folders added below all land in the same extraction
directory, so those relative paths keep resolving. If you restructure the
tree, keep that property.
"""
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NAME = "ShadeTrackerHK"


def main():
    if shutil.which("pyinstaller") is None:
        sys.exit("PyInstaller is not installed. Run:  pip install pyinstaller")

    sep = os.pathsep      # ';' on Windows, ':' elsewhere -- PyInstaller's rule
    # Absolute source paths: PyInstaller resolves relative --add-data against
    # the spec file's directory, which --specpath moves into build/.
    cmd = [
        "pyinstaller",
        "--onefile",
        "--name", NAME,
        "--distpath", os.path.join(ROOT, "dist"),
        "--workpath", os.path.join(ROOT, "build"),
        "--specpath", os.path.join(ROOT, "build"),
        "--add-data", os.path.join(ROOT, "data") + sep + "data",
        "--add-data", os.path.join(ROOT, "static") + sep + "static",
        os.path.join(ROOT, "desktop.py"),
    ]
    print(" ".join(cmd))
    result = subprocess.run(cmd, cwd=ROOT)
    if result.returncode != 0:
        sys.exit(result.returncode)

    exe = os.path.join(ROOT, "dist",
                       NAME + (".exe" if os.name == "nt" else ""))
    print()
    print("Built: %s" % exe)
    print("Copy that one file anywhere and run it -- it starts the server")
    print("on 127.0.0.1 and opens your browser.")


if __name__ == "__main__":
    main()

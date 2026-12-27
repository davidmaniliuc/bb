#!/usr/bin/env python3
"""Put the built bb, its licences and its skill in the archive that people download.

usage: tools/package.py NAME [BINARY [FOLDER]]

NAME is the archive's name without its ending, such as bb-linux-x86_64. BINARY is ./bb unless given.
Writes NAME.tar.gz, or .zip for Windows, in FOLDER (dist unless given), with everything in a folder called NAME.
"""
import pathlib
import shutil
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
name = sys.argv[1]
windows = "windows" in name
program = "bb.exe" if windows else "bb"
binary = pathlib.Path(sys.argv[2]) if len(sys.argv) > 2 else ROOT / program
with tempfile.TemporaryDirectory() as tmp:
    folder = pathlib.Path(tmp) / name
    folder.mkdir()
    shutil.copy2(binary, folder / program)
    for file in ("LICENSE", "THIRD-PARTY-NOTICES.md"):
        shutil.copy2(ROOT / file, folder)
    shutil.copytree(ROOT / "skills", folder / "skills")
    out = pathlib.Path(sys.argv[3]) if len(sys.argv) > 3 else ROOT / "dist"
    out.mkdir(exist_ok=True)
    print(shutil.make_archive(str(out / name), "zip" if windows else "gztar", tmp, name))

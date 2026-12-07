"""Build the optional native core: `python -m free_router.native.build`.

Uses cc / gcc / clang from PATH, or on Windows MSVC found through vswhere (Build Tools are enough).
The result (_frcore.dll / .so / .dylib) is placed next to this file and picked up automatically.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile

from . import LIB_PATH

SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "frcore.c")
TIMEOUT = 300


def _run(cmd, **kw):
    print("+", cmd if isinstance(cmd, str) else " ".join(cmd))
    return subprocess.run(cmd, timeout=TIMEOUT, **kw)


def _msvc_vcvars():
    vswhere = os.path.join(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
                           "Microsoft Visual Studio", "Installer", "vswhere.exe")
    if not os.path.isfile(vswhere):
        return None
    r = subprocess.run([vswhere, "-latest", "-products", "*", "-requires",
                        "Microsoft.VisualStudio.Component.VC.Tools.x86.x64", "-property", "installationPath"],
                       capture_output=True, text=True, timeout=60)
    path = r.stdout.strip().splitlines()[0] if r.stdout.strip() else ""
    bat = os.path.join(path, "VC", "Auxiliary", "Build", "vcvars64.bat")
    return bat if os.path.isfile(bat) else None


def build() -> str:
    out = LIB_PATH
    if sys.platform == "win32":
        bat = _msvc_vcvars()
        if bat:
            with tempfile.TemporaryDirectory() as td:
                # one raw command line: cmd /s strips the outer quotes and keeps the inner ones
                inner = f'call "{bat}" >nul && cl /nologo /O2 /LD "{SRC}" /Fe"{out}" /link /NOLOGO'
                r = _run(f'cmd /d /s /c "{inner}"', cwd=td)
            for ext in (".lib", ".exp"):  # MSVC import-library leftovers next to the DLL
                junk = os.path.splitext(out)[0] + ext
                if os.path.isfile(junk):
                    os.remove(junk)
            if r.returncode == 0 and os.path.isfile(out):
                return out
        cc = shutil.which("gcc") or shutil.which("clang")
        if cc:
            r = _run([cc, "-O2", "-shared", "-o", out, SRC])
            if r.returncode == 0:
                return out
        raise SystemExit("no C compiler found (install Visual Studio Build Tools with C++, or gcc/clang)")
    cc = os.environ.get("CC") or shutil.which("cc") or shutil.which("gcc") or shutil.which("clang")
    if not cc:
        raise SystemExit("no C compiler found (cc / gcc / clang)")
    flags = ["-O2", "-shared", "-fPIC"] + (["-undefined", "dynamic_lookup"] if sys.platform == "darwin" else [])
    r = _run([cc, *flags, "-o", out, SRC])
    if r.returncode != 0:
        raise SystemExit(f"compile failed ({r.returncode})")
    return out


if __name__ == "__main__":
    path = build()
    print("built", path)

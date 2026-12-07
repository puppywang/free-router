"""Optional native core (C, loaded with ctypes). Everything works without it, only slower.

Build: `python -m free_router.native.build`. Disable at run time with FREE_ROUTER_NATIVE=0.
"""
from __future__ import annotations

import ctypes
import os
import sys

import numpy as np

_HERE = os.path.dirname(os.path.abspath(__file__))
LIB_NAME = {"win32": "_frcore.dll", "darwin": "_frcore.dylib"}.get(sys.platform, "_frcore.so")
LIB_PATH = os.path.join(_HERE, LIB_NAME)

_lib = None
_tried = False


def _bind(lib):
    dp = ctypes.POINTER(ctypes.c_double)
    ip = ctypes.POINTER(ctypes.c_int)
    up = ctypes.POINTER(ctypes.c_ubyte)
    lib.fr_ctx_new.restype = ctypes.c_void_p
    lib.fr_ctx_new.argtypes = [ctypes.c_int]
    lib.fr_ctx_free.restype = None
    lib.fr_ctx_free.argtypes = [ctypes.c_void_p]
    lib.fr_astar.restype = ctypes.c_int
    lib.fr_astar.argtypes = ([ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int] + [dp] * 9 + [dp, dp]
                             + [ctypes.c_double] * 3 + [ip, ctypes.c_int, up, ctypes.c_int, ctypes.c_int]
                             + [ctypes.c_int] * 4 + [ip, ctypes.c_int])
    lib.fr_version.restype = ctypes.c_int
    return lib


def load():
    """The native library, or None (not built, disabled, or failed to load)."""
    global _lib, _tried
    if _tried:
        return _lib
    _tried = True
    if os.environ.get("FREE_ROUTER_NATIVE", "1") == "0" or not os.path.isfile(LIB_PATH):
        return None
    try:
        _lib = _bind(ctypes.CDLL(LIB_PATH))
    except OSError:
        _lib = None
    return _lib


def available() -> bool:
    return load() is not None


def _dptr(a: np.ndarray):
    return a.ctypes.data_as(ctypes.POINTER(ctypes.c_double))


class AStar:
    """Native A* bound to one router's arrays (numpy float64, contiguous; mutated in place by the router)."""

    def __init__(self, L, ny, nx, arrays: dict, lcH, lcV, via_cost):
        self.lib = load()
        self.L, self.ny, self.nx = L, ny, nx
        self.N = L * ny * nx
        self.ctx = self.lib.fr_ctx_new(self.N)
        if not self.ctx:
            raise MemoryError("fr_ctx_new failed")
        self.rebind(arrays)
        self.lcH = np.ascontiguousarray(lcH, dtype=np.float64)
        self.lcV = np.ascontiguousarray(lcV, dtype=np.float64)
        self.via_cost = float(via_cost)
        self.path = np.zeros(self.N + 1, dtype=np.int32)
        self.target = np.zeros(self.N, dtype=np.uint8)

    def rebind(self, a: dict):
        """(Re)point at the router's arrays: capH capV capC occH occV occC histH histV histC."""
        self._keep = a
        self.ptrs = [_dptr(a[k]) for k in ("capH", "capV", "capC", "occH", "occV", "occC", "histH", "histV", "histC")]

    def __call__(self, sources, goal, bbox, w, pres):
        src = np.asarray(sources, dtype=np.int32)
        ip = ctypes.POINTER(ctypes.c_int)
        n = self.lib.fr_astar(self.ctx, self.L, self.ny, self.nx, *self.ptrs, _dptr(self.lcH), _dptr(self.lcV),
                              self.via_cost, float(pres), float(w), src.ctypes.data_as(ip), len(src),
                              self.target.ctypes.data_as(ctypes.POINTER(ctypes.c_ubyte)), int(goal[0]), int(goal[1]),
                              int(bbox[0]), int(bbox[1]), int(bbox[2]), int(bbox[3]),
                              self.path.ctypes.data_as(ip), len(self.path))
        if n == -1:
            return None
        if n < 0:
            raise RuntimeError(f"fr_astar failed ({n})")
        return self.path[:n].tolist()

    def __del__(self):
        try:
            if self.ctx:
                self.lib.fr_ctx_free(self.ctx)
                self.ctx = None
        except Exception:
            pass

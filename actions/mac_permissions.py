"""
Permisos del Mac para que Lumi pueda manejar el ordenador: Accesibilidad (ratón y teclado), Grabación de pantalla,
Acceso total al disco, Automatización y Micrófono. macOS solo deja que los dé la persona, en Ajustes del Sistema:
aquí se comprueba cuáles faltan, se pide el permiso (aparece Lumi en la lista) y se abre el panel justo.
"""
from __future__ import annotations

import ctypes
import subprocess
import sys
from pathlib import Path

PANES = {
    "accessibility": "Privacy_Accessibility",
    "screen": "Privacy_ScreenCapture",
    "disk": "Privacy_AllFiles",
    "automation": "Privacy_Automation",
    "microphone": "Privacy_Microphone",
}
APP_BUNDLE = Path(__file__).resolve().parent.parent.parent / "Lumi.app"


def _cf(lib: str):
    return ctypes.cdll.LoadLibrary(f"/System/Library/Frameworks/{lib}.framework/{lib}")


def status() -> dict:
    if sys.platform != "darwin":
        return {"mac": False}
    out = {"mac": True, "app": str(APP_BUNDLE) if APP_BUNDLE.exists() else ""}
    try:
        ax = _cf("ApplicationServices")
        ax.AXIsProcessTrusted.restype = ctypes.c_bool
        out["accessibility"] = bool(ax.AXIsProcessTrusted())
    except Exception:
        out["accessibility"] = None
    try:
        cg = _cf("CoreGraphics")
        cg.CGPreflightScreenCaptureAccess.restype = ctypes.c_bool
        out["screen"] = bool(cg.CGPreflightScreenCaptureAccess())
    except Exception:
        out["screen"] = None
    try:                                # Full Disk Access: can we read a protected folder?
        list((Path.home() / "Library" / "Safari").iterdir())
        out["disk"] = True
    except PermissionError:
        out["disk"] = False
    except Exception:
        out["disk"] = None
    return out


def request(kind: str) -> dict:
    """Ask macOS for the permission (so Lumi appears in the list) and open the right pane of System Settings."""
    if sys.platform != "darwin":
        return {"ok": False, "msg": "Esto es solo para Mac."}
    try:
        if kind == "accessibility":
            ax = _cf("ApplicationServices")
            cf = _cf("CoreFoundation")
            cf.CFDictionaryCreate.restype = ctypes.c_void_p
            cf.CFStringCreateWithCString.restype = ctypes.c_void_p
            key = cf.CFStringCreateWithCString(None, b"AXTrustedCheckOptionPrompt", 0x08000100)
            true = ctypes.c_void_p.in_dll(cf, "kCFBooleanTrue")
            keys = (ctypes.c_void_p * 1)(key)
            vals = (ctypes.c_void_p * 1)(true)
            d = cf.CFDictionaryCreate(None, keys, vals, 1, None, None)
            ax.AXIsProcessTrustedWithOptions.argtypes = [ctypes.c_void_p]
            ax.AXIsProcessTrustedWithOptions(d)
        elif kind == "screen":
            cg = _cf("CoreGraphics")
            cg.CGRequestScreenCaptureAccess()
        elif kind == "automation":      # touching System Events makes macOS ask
            subprocess.run(["osascript", "-e", 'tell application "System Events" to get name of first process'],
                           capture_output=True, timeout=20)
    except Exception as e:
        print(f"[Lumi] Permiso {kind}: {e}")
    pane = PANES.get(kind)
    if pane:
        subprocess.Popen(["open", f"x-apple.systempreferences:com.apple.preference.security?{pane}"])
    return {"ok": True, "msg": "Active a Lumi (o Python) en la lista que se ha abierto. Si no aparece, pulse «+» y elija Lumi.app."}


def reveal_app() -> dict:
    if APP_BUNDLE.exists():
        subprocess.Popen(["open", "-R", str(APP_BUNDLE)])
        return {"ok": True, "msg": "Lumi.app está seleccionada en el Finder: arrástrela a la lista si hace falta."}
    return {"ok": False, "msg": "No encuentro Lumi.app."}

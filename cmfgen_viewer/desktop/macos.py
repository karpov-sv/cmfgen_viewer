"""macOS integration that needs no extra packages.

The menu bar names the application after its bundle; a script run by a plain
`python3` has none, so macOS shows "python3". `set_app_name` sets the bundle
name through the Objective-C runtime (via ctypes, so pyobjc is not needed).
It must run before Tk starts, which creates the application object.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import sys


def set_app_name(name: str) -> bool:
    """Name the application in the macOS menu bar; False where that is not possible."""
    if sys.platform != "darwin":
        return False
    try:
        objc = ctypes.cdll.LoadLibrary(ctypes.util.find_library("objc"))
        ctypes.cdll.LoadLibrary(ctypes.util.find_library("Foundation"))
        objc.objc_getClass.restype = ctypes.c_void_p
        objc.objc_getClass.argtypes = [ctypes.c_char_p]
        objc.sel_registerName.restype = ctypes.c_void_p
        objc.sel_registerName.argtypes = [ctypes.c_char_p]
        address = ctypes.cast(objc.objc_msgSend, ctypes.c_void_p).value

        # objc_msgSend must be called through a prototype matching each message (arm64).
        def send(receiver, selector, restype=ctypes.c_void_p, *args):
            argtypes = [ctypes.c_char_p if isinstance(a, bytes) else ctypes.c_void_p for a in args]
            function = ctypes.CFUNCTYPE(restype, ctypes.c_void_p, ctypes.c_void_p, *argtypes)(address)
            return function(receiver, objc.sel_registerName(selector), *args)

        def string(text):
            return send(objc.objc_getClass(b"NSString"), b"stringWithUTF8String:", ctypes.c_void_p, text.encode())

        bundle = send(objc.objc_getClass(b"NSBundle"), b"mainBundle")
        info = send(bundle, b"infoDictionary") if bundle else None
        if not info:
            return False
        send(info, b"setObject:forKey:", None, string(name), string("CFBundleName"))
        return True
    except (OSError, AttributeError, TypeError):
        return False

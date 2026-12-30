import base64
import ctypes
import os


PREFIX = "dpapi:"


class SecretUnreadable(Exception):
    """密文来自其他电脑或其他系统账号，当前账号无法解开。"""


class _Blob(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("data", ctypes.c_void_p)]


def _call(name: str, data: bytes) -> bytes:
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    function = getattr(crypt32, name)
    function.argtypes = [ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                         ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(_Blob)]
    function.restype = ctypes.c_int
    buffer = ctypes.create_string_buffer(data, len(data))
    source = _Blob(len(data), ctypes.cast(buffer, ctypes.c_void_p))
    target = _Blob()
    # 标志 1 禁止系统弹窗，后台线程里不能等待用户操作。
    if not function(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target)):
        raise OSError(ctypes.get_last_error(), name)
    try:
        return ctypes.string_at(target.data, target.size)
    finally:
        kernel32.LocalFree(target.data)


def protect(value: str | None) -> str | None:
    # 系统加密只在 Windows 可用，其他系统沿用原样保存。
    if not value or os.name != "nt":
        return value
    return PREFIX + base64.b64encode(_call("CryptProtectData", value.encode("utf-8"))).decode("ascii")


def reveal(value: str | None) -> str | None:
    if not value or not value.startswith(PREFIX):
        return value
    if os.name != "nt":
        raise SecretUnreadable()
    try:
        return _call("CryptUnprotectData", base64.b64decode(value.removeprefix(PREFIX), validate=True)).decode("utf-8")
    except (OSError, ValueError):
        raise SecretUnreadable() from None


def needs_protection(value: str | None) -> bool:
    return bool(value) and os.name == "nt" and not value.startswith(PREFIX)

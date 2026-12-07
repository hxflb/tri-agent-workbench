"""User-scoped Windows DPAPI storage. An empty record means explicit sign-out."""
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
from tempfile import NamedTemporaryFile


class Blob(ctypes.Structure):
    _fields_ = [('size', wintypes.DWORD), ('data', ctypes.c_void_p)]


def transform(data, *, protect):
    crypto = ctypes.WinDLL('crypt32', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    operation = crypto.CryptProtectData if protect else crypto.CryptUnprotectData
    operation.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.POINTER(Blob),
                          ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    operation.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    buffer = ctypes.create_string_buffer(data)
    source = Blob(len(data), ctypes.addressof(buffer))
    result = Blob()
    try:
        if not operation(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(result)):
            raise OSError('Windows 无法保护或读取此凭据。')
        return ctypes.string_at(result.data, result.size)
    finally:
        ctypes.memset(buffer, 0, len(buffer))
        if result.data:
            ctypes.memset(result.data, 0, result.size)
            kernel.LocalFree(result.data)


class CredentialStore:
    def __init__(self, root):
        self.path = Path(root) / 'openai.dpapi'

    def load(self):
        try:
            data = self.path.read_bytes()
        except FileNotFoundError:
            return None
        return transform(data, protect=False).decode('ascii') if data else ''

    def save(self, key):
        data = transform(key.encode('ascii'), protect=True) if key else b''
        with NamedTemporaryFile(dir=self.path.parent, delete=False) as temp:
            name = Path(temp.name)
        try:
            name.write_bytes(data)
            os.replace(name, self.path)
        finally:
            name.unlink(missing_ok=True)

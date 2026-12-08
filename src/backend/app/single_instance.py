"""Windows desktop instance ownership and activation, independent of the launcher."""

from contextlib import contextmanager
import ctypes
from ctypes import wintypes


DESKTOP_INSTANCE_NAME = r'Local\TriAgentWorkbench'
DESKTOP_ACTIVATION_EVENT = DESKTOP_INSTANCE_NAME + '.Activate'


@contextmanager
def desktop_instance(name=DESKTOP_INSTANCE_NAME):
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateEventW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR)
    kernel.CreateEventW.restype = wintypes.HANDLE
    kernel.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    for operation in (kernel.SetEvent, kernel.ReleaseMutex, kernel.CloseHandle):
        operation.argtypes = (wintypes.HANDLE,)
        operation.restype = wintypes.BOOL

    activation = kernel.CreateEventW(None, False, False, name + '.Activate')
    if not activation:
        raise ctypes.WinError(ctypes.get_last_error())
    mutex = None
    owns_instance = False
    try:
        mutex = kernel.CreateMutexW(None, False, name + '.Instance')
        if not mutex:
            raise ctypes.WinError(ctypes.get_last_error())
        status = kernel.WaitForSingleObject(mutex, 0)
        if status == 0x102:
            if not kernel.SetEvent(activation):
                raise ctypes.WinError(ctypes.get_last_error())
        elif status in (0, 0x80):
            owns_instance = True
        else:
            raise ctypes.WinError(ctypes.get_last_error())
        yield owns_instance
    finally:
        kernel.CloseHandle(activation)
        if owns_instance:
            kernel.ReleaseMutex(mutex)
        if mutex:
            kernel.CloseHandle(mutex)

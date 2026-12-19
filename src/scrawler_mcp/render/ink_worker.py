"""Run handwriting in a disposable process that exits together with its launcher."""

import argparse
import ctypes
from ctypes import wintypes
import os
import sys
from threading import Thread
import time


def stop_with_launcher(pid):
    if sys.platform != "win32":
        # Linux and macOS have no process handle: the launcher is the direct
        # parent, and an orphan gets another one.
        if os.getppid() != pid:
            raise SystemExit("The handwriting launcher has already exited.")

        def wait_for_launcher():
            while os.getppid() == pid:
                time.sleep(0.5)
            # The cache is written by atomic replacement. An orphaned worker
            # can exit immediately.
            os._exit(130)

        Thread(
            target=wait_for_launcher,
            name="Scrawler launcher monitor",
            daemon=True,
        ).start()
        return
    synchronize = 0x00100000
    infinite = 0xFFFFFFFF
    wait_timeout = 258
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = (
        wintypes.DWORD,
        wintypes.BOOL,
        wintypes.DWORD,
    )
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.CloseHandle.restype = wintypes.BOOL
    handle = kernel.OpenProcess(synchronize, False, pid)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    if kernel.WaitForSingleObject(handle, 0) != wait_timeout:
        kernel.CloseHandle(handle)
        raise SystemExit("The handwriting launcher has already exited.")

    def wait_for_launcher():
        result = kernel.WaitForSingleObject(handle, infinite)
        kernel.CloseHandle(handle)
        if result == 0:
            # The cache is written by atomic replacement. An orphaned worker
            # can exit immediately and Windows releases its CUDA context.
            os._exit(130)

    Thread(
        target=wait_for_launcher, name="Scrawler launcher monitor", daemon=True
    ).start()


def wants_no_mkldnn(environ) -> bool:
    """Whether SCRAWLER_DISABLE_MKLDNN asks to switch oneDNN off."""
    return environ.get("SCRAWLER_DISABLE_MKLDNN", "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def disable_mkldnn_if_requested():
    """SCRAWLER_DISABLE_MKLDNN=1: oneDNN stays off for this process.

    Some virtual machines report an ARM processor on which the LSTM of the recogniser fails with
    "could not create a primitive"; the generic CPU kernels work there.
    """
    if wants_no_mkldnn(os.environ):
        import torch

        torch.backends.mkldnn.enabled = False


def main():
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--launcher-pid", type=int, required=True)
    args, ink_args = parser.parse_known_args()
    stop_with_launcher(args.launcher_pid)
    disable_mkldnn_if_requested()
    sys.argv[1:] = ink_args

    from scrawler_mcp.render.ink import main as generate_ink

    generate_ink()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        raise SystemExit(130)

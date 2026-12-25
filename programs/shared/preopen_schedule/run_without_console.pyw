"""Run a scheduled Windows command without opening a console window."""

import ctypes
import subprocess


SYSTEM_EXECUTABLES = {
    r"c:\windows\system32\cmd.exe",
    r"c:\windows\system32\windowspowershell\v1.0\powershell.exe",
}


def run_child(command_line):
    _, marker, child_command_line = command_line.partition(" -- ")
    if not marker or not child_command_line.startswith('"'):
        return 2

    executable, _, arguments = child_command_line[1:].partition('"')
    if executable.casefold() not in SYSTEM_EXECUTABLES or not arguments.startswith(" "):
        return 2

    try:
        # Pass the original command line through so cmd.exe sees its original quotes.
        return subprocess.run(
            child_command_line,
            executable=executable,
            shell=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
            check=False,
        ).returncode
    except (OSError, ValueError):
        return 1


if __name__ == "__main__":
    kernel32 = ctypes.WinDLL("kernel32")
    get_command_line = kernel32.GetCommandLineW
    get_command_line.argtypes = []
    get_command_line.restype = ctypes.c_wchar_p

    exit_process = kernel32.ExitProcess
    exit_process.argtypes = [ctypes.c_uint32]
    exit_process.restype = None
    exit_process(run_child(get_command_line()))

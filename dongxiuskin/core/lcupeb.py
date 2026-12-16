"""DongxiuSkinLcuPeb - 从 LeagueClientUx.exe 的 PEB 读命令行，提取 LCU 凭据。

原版 ikun换肤.exe 用 Win32 API 读 PEB 拿 --app-port / --remoting-auth-token；
lockfile 被独占、WMI 命令行被隔离时，这条路仍可用（同用户进程可读 PEB）。

实现：NtQueryInformationProcess(ProcessBasicInformation) -> PEB
      -> ProcessParameters (RTL_USER_PROCESS_PARAMETERS)
      -> CommandLine (UNICODE_STRING) -> ReadProcessMemory

纯 ctypes，无编译器依赖。
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass


# --- Windows 结构 ---
class UNICODE_STRING(ctypes.Structure):
    _fields_ = [
        ("Length", wintypes.USHORT),
        ("MaximumLength", wintypes.USHORT),
        ("Buffer", ctypes.c_void_p),
    ]


class PROCESS_BASIC_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("Reserved1", ctypes.c_void_p),
        ("PebBaseAddress", ctypes.c_void_p),
        ("Reserved2", ctypes.c_void_p * 2),
        ("UniqueProcessId", ctypes.c_void_p),
        ("InheritedFromUniqueProcessId", ctypes.c_void_p),
    ]


# x64 PEB: ProcessParameters at PEB+0x20
PEB_PROCESS_PARAMETERS_OFFSET = 0x20
# RTL_USER_PROCESS_PARAMETERS: CommandLine at +0x70 (x64)
RTL_COMMANDLINE_OFFSET = 0x70

PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_VM_READ = 0x0010
ProcessBasicInformation = 0

_ntdll = ctypes.WinDLL("ntdll", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

_ntdll.NtQueryInformationProcess.argtypes = [
    wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.ULONG, ctypes.POINTER(wintypes.ULONG)]
_ntdll.NtQueryInformationProcess.restype = ctypes.c_long
_kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_kernel32.OpenProcess.restype = wintypes.HANDLE
_kernel32.ReadProcessMemory.argtypes = [
    wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
_kernel32.ReadProcessMemory.restype = wintypes.BOOL
_kernel32.QueryFullProcessImageNameW.argtypes = [
    wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
_kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL


def _read_mem(h_proc: int, addr: int, size: int) -> bytes | None:
    buf = ctypes.create_string_buffer(size)
    got = ctypes.c_size_t(0)
    if not _kernel32.ReadProcessMemory(h_proc, ctypes.c_void_p(addr), buf, size, ctypes.byref(got)):
        return None
    return buf.raw[:got.value]


@dataclass
class DongxiuSkinUxCmdline:
    ok: bool
    command_line: str
    port: int = 0
    token: str = ""
    game_dir: str = ""
    error: str = ""


def dongxiuskin_read_ux_cmdline(pid: int) -> DongxiuSkinUxCmdline:
    """从目标进程 PEB 读命令行，提取 --app-port / --remoting-auth-token。"""
    h = _kernel32.OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, False, pid)
    if not h:
        return DongxiuSkinUxCmdline(False, "", error=f"OpenProcess err={ctypes.get_last_error()}")

    try:
        pbi = PROCESS_BASIC_INFORMATION()
        ret_len = wintypes.ULONG(0)
        st = _ntdll.NtQueryInformationProcess(
            h, ProcessBasicInformation, ctypes.byref(pbi), ctypes.sizeof(pbi), ctypes.byref(ret_len))
        if st != 0 or not pbi.PebBaseAddress:
            return DongxiuSkinUxCmdline(False, "", error=f"NtQueryInformationProcess st={st:#x}")

        peb = int(pbi.PebBaseAddress)
        raw = _read_mem(h, peb + PEB_PROCESS_PARAMETERS_OFFSET, 8)
        if not raw:
            return DongxiuSkinUxCmdline(False, "", error="read PEB.ProcessParameters failed")
        pp = struct_unpack_u64(raw)

        raw = _read_mem(h, pp + RTL_COMMANDLINE_OFFSET, ctypes.sizeof(UNICODE_STRING))
        if not raw or len(raw) < ctypes.sizeof(UNICODE_STRING):
            return DongxiuSkinUxCmdline(False, "", error="read CommandLine UNICODE_STRING failed")
        us = UNICODE_STRING.from_buffer_copy(raw)
        if not us.Buffer or not us.Length:
            return DongxiuSkinUxCmdline(False, "", error="CommandLine empty")

        cmd_bytes = _read_mem(h, int(us.Buffer), us.Length)
        if not cmd_bytes:
            return DongxiuSkinUxCmdline(False, "", error="read CommandLine buffer failed")
        cmd = cmd_bytes.decode("utf-16-le", "replace")

        port = 0
        token = ""
        game_dir = ""
        import re
        from pathlib import Path
        m = re.search(r"--app-port=(\d+)", cmd)
        if m:
            port = int(m.group(1))
        m = re.search(r'--remoting-auth-token=([^\s"]+)', cmd)
        if m:
            token = m.group(1)
        # 优先用内核 QueryFullProcessImageNameW 获取 LeagueClientUx.exe 的真实 NTFS Unicode 路径
        # （完全免疫 WeGame 命令行 --install-directory= 里的 GBK/UTF-8 乱码，如 鑻遍泟鑱旂洘）
        try:
            buf_len = wintypes.DWORD(1024)
            img_buf = ctypes.create_unicode_buffer(buf_len.value)
            if _kernel32.QueryFullProcessImageNameW(h, 0, img_buf, ctypes.byref(buf_len)):
                exe_p = Path(img_buf.value)
                cand = exe_p.parent.parent
                if (cand / "Game").exists():
                    game_dir = cand.as_posix()
        except Exception:
            pass
        if not game_dir:
            m_exe = re.search(r'"([^"]*LeagueClientUx\.exe)"|([^\s"]*LeagueClientUx\.exe)', cmd, re.I)
            if m_exe:
                exe_p = Path((m_exe.group(1) or m_exe.group(2) or "").strip())
                cand = exe_p.parent.parent
                if (cand / "Game").exists():
                    game_dir = cand.as_posix()
        if not game_dir:
            m_dir = re.search(r'"--install-directory=([^"]+)"|--install-directory=([^\s"]+)', cmd)
            if m_dir:
                raw_d = (m_dir.group(1) or m_dir.group(2) or "").strip()
                if raw_d:
                    p = Path(raw_d)
                    if p.name.lower() == "leagueclient":
                        p = p.parent
                    if (p / "Game").exists():
                        game_dir = p.as_posix()
        return DongxiuSkinUxCmdline(True, cmd, port, token, game_dir)
    finally:
        _kernel32.CloseHandle(h)


def struct_unpack_u64(raw: bytes) -> int:
    return int.from_bytes(raw[:8], "little")


def dongxiuskin_find_ux_pids() -> list[int]:
    """枚举 LeagueClientUx.exe 的 PID。"""
    import subprocess
    out = subprocess.run(
        ["tasklist", "/FI", "IMAGENAME eq LeagueClientUx.exe", "/FO", "CSV", "/NH"],
        capture_output=True, timeout=8,
    ).stdout.decode("utf-8", "replace")
    pids: list[int] = []
    for line in out.splitlines():
        parts = [p.strip('" ') for p in line.split(",")]
        if len(parts) >= 2 and parts[0].lower() == "leagueclientux.exe":
            try:
                pids.append(int(parts[1]))
            except ValueError:
                pass
    return pids


def dongxiuskin_lcu_from_peb() -> DongxiuSkinUxCmdline:
    """从任一 UX 进程 PEB 拿 LCU 凭据。"""
    for pid in dongxiuskin_find_ux_pids():
        r = dongxiuskin_read_ux_cmdline(pid)
        if r.ok and r.port > 0 and r.token:
            return r
    return DongxiuSkinUxCmdline(False, "", error="no UX cmdline with port/token")

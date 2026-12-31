"""The few Win32 calls Ahmad needs: accounts, file and pipe permissions, and who is on the other end of a
pipe. Stdlib ctypes only."""

from __future__ import annotations

import ctypes
import functools
import os
import re
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from ctypes import wintypes as wt
from pathlib import Path

_advapi = ctypes.WinDLL("advapi32", use_last_error=True)
_kernel = ctypes.WinDLL("kernel32", use_last_error=True)

SYSTEM = "S-1-5-18"
ADMINISTRATORS = "S-1-5-32-544"
_OWNER_RIGHTS = "S-1-3-4"
_CREATOR_OWNER = "S-1-3-0"  # a placeholder: whoever creates the item
_FILE_OBJECT, _KERNEL_OBJECT = 1, 6  # SE_OBJECT_TYPE
_OWNER, _DACL, _PROTECTED_DACL = 0x1, 0x4, 0x80000000  # SECURITY_INFORMATION
_TOKEN_QUERY, _TOKEN_USER = 0x8, 1
_SID_TYPE_USER = 1
_INVALID_HANDLE = wt.HANDLE(-1).value
# CreateNamedPipeW: a duplex, overlapped byte pipe that refuses clients from other machines
_PIPE_OPEN_MODE = 0x3 | 0x40000000
_PIPE_FIRST_INSTANCE = 0x00080000
_PIPE_REJECT_REMOTE = 0x8
_PIPE_UNLIMITED = 255
_PIPE_BUFFER = 64 * 1024


class _SecurityAttributes(ctypes.Structure):
    _fields_ = [("length", wt.DWORD), ("descriptor", ctypes.c_void_p), ("inherit", wt.BOOL)]


def awake() -> float:
    """Seconds the laptop has run since it started, without the time it slept, which time.monotonic counts."""
    t = ctypes.c_ulonglong()
    _kernel.QueryUnbiasedInterruptTime(ctypes.byref(t))
    return t.value / 1e7


def api(dll, name: str, restype, *argtypes):
    f = getattr(dll, name)
    f.restype, f.argtypes = restype, argtypes
    return f


_ticks = api(_kernel, "GetTickCount64", ctypes.c_ulonglong)


class _LastInput(ctypes.Structure):
    _fields_ = [("size", wt.UINT), ("tick", wt.DWORD)]


def ticks() -> int:
    """Milliseconds since Windows started: one count for every program on the laptop."""
    return _ticks()


def last_input() -> int | None:
    """When the mouse, keyboard or touch screen was last used on this desktop, in Windows' own count of
    milliseconds: another number means that there was input."""
    last = _LastInput(ctypes.sizeof(_LastInput))
    return last.tick if ctypes.windll.user32.GetLastInputInfo(ctypes.byref(last)) else None


def idle() -> float:
    """Seconds since then."""
    if (tick := last_input()) is None:
        return float("inf")
    return ((ticks() - tick) & 0xFFFFFFFF) / 1000  # the count starts over at 49 days


def display_held() -> bool:
    """Whether a program asks Windows to keep the display on, as players and browsers do during a video."""
    state = wt.ULONG()
    failed = ctypes.windll.powrprof.CallNtPowerInformation(16, None, 0, ctypes.byref(state), 4)
    return not failed and bool(state.value & 2)  # SystemExecutionState, ES_DISPLAY_REQUIRED


_P = ctypes.POINTER
_V = ctypes.c_void_p
_free = api(_kernel, "LocalFree", _V, _V)
_close = api(_kernel, "CloseHandle", wt.BOOL, wt.HANDLE)
_this_process = api(_kernel, "GetCurrentProcess", wt.HANDLE)
_this_thread = api(_kernel, "GetCurrentThread", wt.HANDLE)
_create_pipe = api(
    _kernel, "CreateNamedPipeW", wt.HANDLE, wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD,
    wt.DWORD, _P(_SecurityAttributes),
)  # fmt: skip
_sid_to_text = api(_advapi, "ConvertSidToStringSidW", wt.BOOL, _V, _P(_V))
_text_to_sid = api(_advapi, "ConvertStringSidToSidW", wt.BOOL, wt.LPCWSTR, _P(_V))
_process_token = api(_advapi, "OpenProcessToken", wt.BOOL, wt.HANDLE, wt.DWORD, _P(wt.HANDLE))
_thread_token = api(_advapi, "OpenThreadToken", wt.BOOL, wt.HANDLE, wt.DWORD, wt.BOOL, _P(wt.HANDLE))
_token_info = api(
    _advapi, "GetTokenInformation", wt.BOOL, wt.HANDLE, ctypes.c_int, _V, wt.DWORD, _P(wt.DWORD)
)
_lookup_account = api(
    _advapi, "LookupAccountNameW", wt.BOOL, wt.LPCWSTR, wt.LPCWSTR, _V, _P(wt.DWORD), wt.LPWSTR,
    _P(wt.DWORD), _P(wt.DWORD),
)  # fmt: skip
_text_to_sd = api(
    _advapi, "ConvertStringSecurityDescriptorToSecurityDescriptorW", wt.BOOL, wt.LPCWSTR, wt.DWORD,
    _P(_V), _V,
)  # fmt: skip
_sd_to_text = api(
    _advapi, "ConvertSecurityDescriptorToStringSecurityDescriptorW", wt.BOOL, _V, wt.DWORD, wt.DWORD,
    _P(_V), _V,
)  # fmt: skip
_sd_dacl = api(_advapi, "GetSecurityDescriptorDacl", wt.BOOL, _V, _P(wt.BOOL), _P(_V), _P(wt.BOOL))
_set_named = api(
    _advapi, "SetNamedSecurityInfoW", wt.DWORD, wt.LPCWSTR, ctypes.c_int, wt.DWORD, _V, _V, _V, _V
)
_get_named = api(
    _advapi, "GetNamedSecurityInfoW", wt.DWORD, wt.LPCWSTR, ctypes.c_int, wt.DWORD, _P(_V), _P(_V),
    _P(_V), _P(_V), _P(_V),
)  # fmt: skip
_get_handle = api(
    _advapi, "GetSecurityInfo", wt.DWORD, wt.HANDLE, ctypes.c_int, wt.DWORD, _P(_V), _P(_V), _P(_V),
    _P(_V), _P(_V),
)  # fmt: skip
_impersonate = api(_advapi, "ImpersonateNamedPipeClient", wt.BOOL, wt.HANDLE)
_revert = api(_advapi, "RevertToSelf", wt.BOOL)


def _check(ok) -> None:
    if not ok:
        raise ctypes.WinError(ctypes.get_last_error())


def _check_code(code: int) -> None:
    if code:
        raise ctypes.WinError(code)


def _take(text: ctypes.c_void_p) -> str:
    """Copy a string Windows allocated for us, then free it."""
    try:
        return ctypes.wstring_at(text)
    finally:
        _free(text)


def _sid_text(sid) -> str:
    text = _V()
    _check(_sid_to_text(sid, ctypes.byref(text)))
    return _take(text)


def canonical_sid(sid: str) -> str:
    """'SY' or 'S-1-5-18' -> 'S-1-5-18'. SDDL writes well-known accounts as two-letter aliases."""
    p = _V()
    _check(_text_to_sid(sid, ctypes.byref(p)))
    try:
        return _sid_text(p)
    finally:
        _free(p)


def _token_sid(token) -> str:
    size = wt.DWORD()
    _token_info(token, _TOKEN_USER, None, 0, ctypes.byref(size))  # fails, and says how big
    buf = ctypes.create_string_buffer(size.value)
    _check(_token_info(token, _TOKEN_USER, buf, size, ctypes.byref(size)))
    return _sid_text(_V.from_buffer(buf))  # TOKEN_USER starts with the pointer to the SID


@functools.cache
def current_sid() -> str:
    token = wt.HANDLE()
    _check(_process_token(_this_process(), _TOKEN_QUERY, ctypes.byref(token)))
    try:
        return _token_sid(token)
    finally:
        _close(token)


def account_sid(name: str) -> str | None:
    """The SID of a user account, or None if there is no such user."""
    if not name:
        return None
    # a computer can share a user's name, so also try the name qualified with this computer's
    for candidate in (name, f"{os.environ.get('COMPUTERNAME', '.')}\\{name}"):
        sid = ctypes.create_string_buffer(256)
        domain = ctypes.create_unicode_buffer(256)
        sid_size, domain_size, kind = wt.DWORD(256), wt.DWORD(256), wt.DWORD()
        found = _lookup_account(
            None, candidate, sid, ctypes.byref(sid_size), domain, ctypes.byref(domain_size),
            ctypes.byref(kind),
        )  # fmt: skip
        if found and kind.value == _SID_TYPE_USER:
            return _sid_text(sid)
    return None


@contextmanager
def _descriptor(sddl: str) -> Iterator[ctypes.c_void_p]:
    sd = _V()
    _check(_text_to_sd(sddl, 1, ctypes.byref(sd), None))
    try:
        yield sd
    finally:
        _free(sd)


def _dacl_text(sd) -> str:
    text = _V()
    _check(_sd_to_text(sd, 1, _DACL, ctypes.byref(text), None))
    return _take(text)


def _allowed(sddl: str, passed_on: bool = False) -> set[str]:
    """Every account an SDDL DACL lets into the object; with passed_on, also into what is made in it."""
    if "NO_ACCESS_CONTROL" in sddl:
        return {canonical_sid("WD")}  # no DACL at all: everyone
    out = set()
    for ace in re.findall(r"\(([^()]*)\)", sddl):
        fields = ace.split(";")
        if len(fields) < 6:
            out.add(ace)  # an entry we can't read counts against the object
            continue
        kind, trustee = fields[0], fields[5]
        flags = {fields[1][i : i + 2] for i in range(0, len(fields[1]), 2)}
        # IO: not for the object itself, only for the files or folders made inside it.
        if kind in ("A", "OA", "XA", "ZA") and (passed_on or "IO" not in flags):
            out.add(canonical_sid(trustee))
    return out


def file_sids(path: Path) -> set[str]:
    dacl, sd = _V(), _V()
    _check_code(
        _get_named(str(path), _FILE_OBJECT, _DACL, None, None, ctypes.byref(dacl), None, ctypes.byref(sd))
    )
    try:
        return _allowed(_dacl_text(sd), passed_on=True)
    finally:
        _free(sd)


def others_with_access(path: Path) -> list[str]:
    """Accounts that can open it, or what is made in it, beyond this one, SYSTEM and Administrators."""
    return sorted(file_sids(path) - {current_sid(), SYSTEM, ADMINISTRATORS, _OWNER_RIGHTS, _CREATOR_OWNER})


def make_private(path: Path) -> None:
    """Only this account, SYSTEM and Administrators. Inheritance is cut, so a looser parent can't leak in;
    a folder passes the same list on to what is created inside it."""
    flags = "OICI" if path.is_dir() else ""
    sddl = "D:P" + "".join(f"(A;{flags};FA;;;{sid})" for sid in (current_sid(), SYSTEM, ADMINISTRATORS))
    with _descriptor(sddl) as sd:
        present, defaulted, dacl = wt.BOOL(), wt.BOOL(), _V()
        _check(_sd_dacl(sd, ctypes.byref(present), ctypes.byref(dacl), ctypes.byref(defaulted)))
        _check_code(_set_named(str(path), _FILE_OBJECT, _DACL | _PROTECTED_DACL, None, None, dacl, None))


def make_private_dir(path: Path) -> None:
    """Make a missing folder, private from the start. One that already exists is left as it is."""
    if not path.exists():
        path.mkdir(parents=True, exist_ok=True)
        make_private(path)


def _handle_info(handle: int, info: int) -> tuple[ctypes.c_void_p, ctypes.c_void_p]:
    owner, sd = _V(), _V()
    _check_code(
        _get_handle(handle, _KERNEL_OBJECT, info, ctypes.byref(owner), None, None, None, ctypes.byref(sd))
    )
    return owner, sd


def handle_owner(handle: int) -> str:
    owner, sd = _handle_info(handle, _OWNER)
    try:
        return _sid_text(owner)
    finally:
        _free(sd)


def handle_sids(handle: int) -> set[str]:
    _, sd = _handle_info(handle, _DACL)
    try:
        return _allowed(_dacl_text(sd))
    finally:
        _free(sd)


def create_pipe(address: str, sddl: str, first: bool) -> int:
    """One server instance of a named pipe. `first` fails if anyone already holds the name."""
    open_mode = _PIPE_OPEN_MODE | (_PIPE_FIRST_INSTANCE if first else 0)
    with _descriptor(sddl) as sd:
        attrs = _SecurityAttributes(ctypes.sizeof(_SecurityAttributes), sd, False)
        handle = _create_pipe(
            address, open_mode, _PIPE_REJECT_REMOTE, _PIPE_UNLIMITED, _PIPE_BUFFER, _PIPE_BUFFER, 0,
            ctypes.byref(attrs),
        )  # fmt: skip
        if handle == _INVALID_HANDLE:
            raise ctypes.WinError(ctypes.get_last_error())
    return handle


def client_sid(handle: int) -> str:
    """The account on the other end of a server pipe, as Windows reports it. Only works once something has
    been read from the pipe. Impersonation needs no right to open the client's process, so it also works
    when the server and the client are different ordinary accounts."""
    _check(_impersonate(handle))
    try:
        token = wt.HANDLE()
        _check(_thread_token(_this_thread(), _TOKEN_QUERY, True, ctypes.byref(token)))
        try:
            return _token_sid(token)
        finally:
            _close(token)
    finally:
        if not _revert():
            os._exit(70)  # never carry on while still wearing a client's identity


# the folders OneDrive, or a folder's Location tab, can move out of the home folder
_FOLDER_IDS = {
    "Desktop": "B4BFCC3A-DB2C-424C-B029-7FE99A87C641",
    "Documents": "FDD39AD0-238F-46AF-ADB4-6C85480369C7",
    "Downloads": "374DE290-123F-4565-9164-39C4925E467B",
    "Pictures": "33E28130-4E1E-4676-835A-98395C3BC3BB",
    "Music": "4BD8D571-6D19-48D3-BE97-422220080E43",
    "Videos": "18989B1D-99B5-455B-841C-AB7C74E4DDFB",
}
_folder_path = api(
    ctypes.WinDLL("shell32"), "SHGetKnownFolderPath", ctypes.c_long, _V, wt.DWORD, wt.HANDLE, _P(_V)
)
_task_free = api(ctypes.WinDLL("ole32"), "CoTaskMemFree", None, _V)


def known_folder(name: str) -> Path | None:
    """Where Windows keeps this account's Desktop, Documents and so on now."""
    guid = (ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID(_FOLDER_IDS[name]).bytes_le)
    out = _V()
    try:
        failed = _folder_path(ctypes.byref(guid), 0, None, ctypes.byref(out))
        return None if failed else Path(ctypes.wstring_at(out))
    finally:
        _task_free(out)


def real_folder(path: Path) -> Path:
    """`path` in the folder Windows really shows: what was said as ~/Desktop may live in OneDrive."""
    home = Path.home().resolve()
    for name in _FOLDER_IDS:
        if path.is_relative_to(home / name):
            moved = known_folder(name)
            return moved / path.relative_to(home / name) if moved else path
    return path

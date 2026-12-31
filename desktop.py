"""The Windows side you can see: a tray icon while DuoSpeaker runs, and the control page in its own window."""
import ctypes, os, re, subprocess, threading, time, webbrowser, winreg
from ctypes import wintypes as w
from pathlib import Path

import comtypes
from comtypes import COMMETHOD, GUID, HRESULT, IUnknown

ICON = Path(__file__).resolve().parent / "duo.ico"
APP_ID = "DuoSpeaker.ControlWindow"
user, shell, kernel = (ctypes.WinDLL(n, use_last_error=True) for n in ("user32", "shell32", "kernel32"))
LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)


class WNDCLASS(ctypes.Structure):
    _fields_ = [("style", w.UINT), ("proc", WNDPROC), ("cls", ctypes.c_int), ("wnd", ctypes.c_int),
                ("inst", w.HINSTANCE), ("icon", w.HICON), ("cursor", w.HANDLE), ("brush", w.HBRUSH),
                ("menu", w.LPCWSTR), ("name", w.LPCWSTR)]


class NOTIFYICONDATA(ctypes.Structure):
    _fields_ = [("size", w.DWORD), ("hwnd", w.HWND), ("id", w.UINT), ("flags", w.UINT), ("callback", w.UINT),
                ("icon", w.HICON), ("tip", w.WCHAR * 128), ("state", w.DWORD), ("mask", w.DWORD),
                ("info", w.WCHAR * 256), ("version", w.UINT), ("title", w.WCHAR * 64), ("infoflags", w.DWORD),
                ("guid", ctypes.c_byte * 16), ("balloon", w.HICON)]


class PROPERTYKEY(ctypes.Structure):
    _fields_ = [("fmtid", GUID), ("pid", w.DWORD)]


class PROPVARIANT(ctypes.Structure):
    _fields_ = [("vt", ctypes.c_ushort), ("reserved", ctypes.c_ushort * 3), ("text", w.LPCWSTR), ("rest", ctypes.c_void_p)]


class IPropertyStore(IUnknown):
    _iid_ = GUID("{886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99}")
    _methods_ = [COMMETHOD([], HRESULT, "GetCount", (["in"], ctypes.POINTER(w.DWORD))),
                 COMMETHOD([], HRESULT, "GetAt", (["in"], w.DWORD), (["in"], ctypes.POINTER(PROPERTYKEY))),
                 COMMETHOD([], HRESULT, "GetValue", (["in"], ctypes.POINTER(PROPERTYKEY)), (["in"], ctypes.POINTER(PROPVARIANT))),
                 COMMETHOD([], HRESULT, "SetValue", (["in"], ctypes.POINTER(PROPERTYKEY)), (["in"], ctypes.POINTER(PROPVARIANT))),
                 COMMETHOD([], HRESULT, "Commit")]


def declare(lib, name, result, *args):
    f = getattr(lib, name)
    f.restype, f.argtypes = result, args


declare(kernel, "GetModuleHandleW", w.HMODULE, w.LPCWSTR)
declare(user, "RegisterClassW", w.ATOM, ctypes.POINTER(WNDCLASS))
declare(user, "CreateWindowExW", w.HWND, w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, ctypes.c_int, w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID)
declare(user, "DefWindowProcW", LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
declare(user, "LoadImageW", w.HANDLE, w.HINSTANCE, w.LPCWSTR, w.UINT, ctypes.c_int, ctypes.c_int, w.UINT)
declare(user, "CreatePopupMenu", w.HMENU)
declare(user, "AppendMenuW", w.BOOL, w.HMENU, w.UINT, ctypes.c_size_t, w.LPCWSTR)
declare(user, "SetMenuDefaultItem", w.BOOL, w.HMENU, w.UINT, w.UINT)
declare(user, "TrackPopupMenu", ctypes.c_int, w.HMENU, w.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, w.HWND, w.LPVOID)
declare(user, "SetForegroundWindow", w.BOOL, w.HWND)
declare(user, "FindWindowW", w.HWND, w.LPCWSTR, w.LPCWSTR)
declare(user, "IsIconic", w.BOOL, w.HWND)
declare(user, "ShowWindow", w.BOOL, w.HWND, ctypes.c_int)
declare(user, "PostMessageW", w.BOOL, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
declare(user, "SetThreadDpiAwarenessContext", w.HANDLE, w.HANDLE)
declare(shell, "Shell_NotifyIconW", w.BOOL, w.DWORD, ctypes.POINTER(NOTIFYICONDATA))

declare(shell, "SHGetPropertyStoreForWindow", HRESULT, w.HWND, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.POINTER(IPropertyStore)))
declare(shell, "SHGetPropertyStoreFromParsingName", HRESULT, w.LPCWSTR, w.LPVOID, ctypes.c_int, ctypes.POINTER(GUID),
        ctypes.POINTER(ctypes.POINTER(IPropertyStore)))

WM_CLOSE, WM_DESTROY, WM_NULL, WM_LBUTTONUP, WM_RBUTTONUP, WM_TRAY = 0x10, 2, 0, 0x202, 0x205, 0x8001
OPEN, OFF = 1, 2


def default_browser():
    """The default browser's program, if it is one that can show a page as an app window."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\http\UserChoice") as k:
            prog = winreg.QueryValueEx(k, "ProgId")[0]
        command = winreg.QueryValue(winreg.HKEY_CLASSES_ROOT, prog + r"\shell\open\command")
    except OSError:
        return None
    m = re.match(r'"([^"]+)"', command)
    names = ("brave.exe", "chrome.exe", "msedge.exe", "vivaldi.exe")
    return m[1] if m and os.path.basename(m[1]).lower() in names and os.path.exists(m[1]) else None


def set_app_id(store):
    key = PROPERTYKEY(GUID("{9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3}"), 5)  # System.AppUserModel.ID
    store.SetValue(ctypes.byref(key), ctypes.byref(PROPVARIANT(vt=31, text=APP_ID)))
    store.Commit()


def brand_window(hwnd):
    """Makes the taskbar treat the window as DuoSpeaker, not as the browser."""
    store = ctypes.POINTER(IPropertyStore)()
    shell.SHGetPropertyStoreForWindow(hwnd, ctypes.byref(IPropertyStore._iid_), ctypes.byref(store))
    set_app_id(store)


def brand_shortcut(path):
    """The Start menu shortcut shares the window's ID, so Windows uses its icon and command when the window is pinned."""
    store = ctypes.POINTER(IPropertyStore)()
    shell.SHGetPropertyStoreFromParsingName(str(path), None, 2, ctypes.byref(IPropertyStore._iid_), ctypes.byref(store))
    set_app_id(store)


def find_window():
    return user.FindWindowW("Chrome_WidgetWin_1", "DuoSpeaker")  # a normal tab's title ends with the browser's name


def open_window(url):
    """Shows the control page in its own window, reusing the one that is already open."""
    hwnd = find_window()
    exe = None if hwnd else default_browser()
    if hwnd:
        if user.IsIconic(hwnd):
            user.ShowWindow(hwnd, 9)
        user.SetForegroundWindow(hwnd)
    elif exe:
        subprocess.Popen([exe, f"--app={url}", "--window-size=1080,860"], close_fds=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        webbrowser.open(url)
        return
    threading.Thread(target=brand_when_open, name="brand").start()


def brand_when_open():
    comtypes.CoInitialize()
    for _ in range(100):
        hwnd = find_window()
        if hwnd:
            try:
                brand_window(hwnd)
            except (OSError, comtypes.COMError) as e:
                print(f"The taskbar will show the browser's icon: {e}")
            return
        time.sleep(0.1)


class Tray(threading.Thread):
    """Left click opens the window; right click offers Open and Turn off."""

    def __init__(self, on_open, on_off):
        super().__init__(daemon=True, name="tray")
        self.actions, self.hwnd, self.ready = {OPEN: on_open, OFF: on_off}, None, threading.Event()

    def run(self):
        try:
            user.SetThreadDpiAwarenessContext(w.HANDLE(-4))  # sharp icon and menu on scaled screens
            inst = kernel.GetModuleHandleW(None)
            self.proc = WNDPROC(self.message)  # kept alive here: Windows calls it
            user.RegisterClassW(ctypes.byref(WNDCLASS(proc=self.proc, inst=inst, name="DuoSpeakerTray")))
            self.restarted = user.RegisterWindowMessageW("TaskbarCreated")
            hwnd = user.CreateWindowExW(0, "DuoSpeakerTray", "DuoSpeaker tray", 0, 0, 0, 0, 0, None, None, inst, None)
            if not hwnd:
                raise ctypes.WinError(ctypes.get_last_error())
            size = user.GetSystemMetricsForDpi(49, user.GetDpiForSystem())
            self.data = NOTIFYICONDATA(size=ctypes.sizeof(NOTIFYICONDATA), hwnd=hwnd, id=1, flags=7, callback=WM_TRAY,
                                       icon=user.LoadImageW(None, str(ICON), 1, size, size, 0x10), tip="DuoSpeaker is on")
            self.hwnd = hwnd
            if not self.show():
                print("Windows did not accept the tray icon.")
        except OSError as e:
            print(f"No tray icon: {e}")
            return
        finally:
            self.ready.set()
        msg = w.MSG()
        while user.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user.DispatchMessageW(ctypes.byref(msg))

    def show(self):
        return shell.Shell_NotifyIconW(0, ctypes.byref(self.data))

    def message(self, hwnd, msg, wp, lp):
        if msg == WM_TRAY and lp == WM_LBUTTONUP:
            self.actions[OPEN]()
        elif msg == WM_TRAY and lp == WM_RBUTTONUP:
            self.menu(hwnd)
        elif msg == WM_CLOSE:
            shell.Shell_NotifyIconW(2, ctypes.byref(self.data))
            user.DestroyWindow(w.HWND(hwnd))
        elif msg == WM_DESTROY:
            user.PostQuitMessage(0)
        elif self.hwnd and msg == self.restarted:  # Explorer restarted and forgot its icons
            self.show()
        else:
            return user.DefWindowProcW(hwnd, msg, wp, lp)
        return 0

    def menu(self, hwnd):
        m, p = user.CreatePopupMenu(), w.POINT()
        user.AppendMenuW(m, 0, OPEN, "Open DuoSpeaker")
        user.AppendMenuW(m, 0, OFF, "Turn off")
        user.SetMenuDefaultItem(m, OPEN, 0)
        user.GetCursorPos(ctypes.byref(p))
        user.SetForegroundWindow(hwnd)  # otherwise the menu stays open when you click elsewhere
        chosen = user.TrackPopupMenu(m, 0x100 | 0x2, p.x, p.y, 0, hwnd, None)
        user.PostMessageW(hwnd, WM_NULL, 0, 0)
        user.DestroyMenu(w.HMENU(m))
        if chosen in self.actions:
            self.actions[chosen]()

    def stop(self):
        self.ready.wait(2)
        if self.hwnd and self.is_alive():
            user.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)
            self.join(2)

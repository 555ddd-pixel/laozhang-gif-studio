# -*- coding: utf-8 -*-
"""
capture.py — 老张的GIF工坊：屏幕区域 / 窗口画面捕获（Windows）
  - list_windows()   枚举可捕获的顶层窗口（按 Z 序，最上层在前）
  - window_size()    读取窗口 / 客户区尺寸
  - grab_region()    抓取屏幕上的指定矩形（物理像素坐标）
  - grab_window()    抓取某个窗口的画面（PrintWindow，支持被遮挡；失败回退屏幕抓取）
所有抓取结果统一为 BGR 顺序的 numpy 数组（H, W, 3），与 OpenCV 一致。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os

import numpy as np
from PIL import ImageGrab

try:
    import win32gui
    import win32ui
    _HAS_WIN32 = True
except Exception:  # 非 Windows 或 pywin32 缺失
    win32gui = None
    win32ui = None
    _HAS_WIN32 = False

DWMWA_EXTENDED_FRAME_BOUNDS = 9
DWMWA_CLOAKED = 14
PW_RENDERFULLCONTENT = 2
_SKIP_CLASSES = {
    "Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd",
    "Windows.UI.Core.CoreWindow", "ForegroundStaging", "MultitaskingViewFrame",
}

if _HAS_WIN32:
    _user32 = ctypes.windll.user32
    try:
        _user32.PrintWindow.argtypes = [wt.HWND, wt.HDC, wt.UINT]
        _user32.PrintWindow.restype = wt.BOOL
    except Exception:
        pass
    try:
        _k32 = ctypes.windll.kernel32
        _k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
        _k32.OpenProcess.restype = wt.HANDLE
        _k32.CloseHandle.argtypes = [wt.HANDLE]
        _k32.CloseHandle.restype = wt.BOOL
        _k32.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
        _k32.QueryFullProcessImageNameW.restype = wt.BOOL
    except Exception:
        _k32 = None
else:
    _user32 = None
    _k32 = None


class _RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


def _require_win32():
    if not _HAS_WIN32:
        raise RuntimeError("窗口捕获仅支持 Windows（缺少 pywin32）")


# --------------------------------------------------------------------------
# 窗口枚举
# --------------------------------------------------------------------------
def _proc_name(pid: int) -> str:
    if _k32 is None:
        return ""
    h = None
    try:
        h = _k32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ""
        buf = ctypes.create_unicode_buffer(1024)
        size = wt.DWORD(1024)
        if _k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value)
    except Exception:
        pass
    finally:
        if h:
            try:
                _k32.CloseHandle(h)
            except Exception:
                pass
    return ""


def _is_cloaked(hwnd: int) -> bool:
    try:
        val = wt.DWORD(0)
        hr = ctypes.windll.dwmapi.DwmGetWindowAttribute(
            wt.HWND(hwnd), ctypes.c_uint(DWMWA_CLOAKED), ctypes.byref(val), ctypes.sizeof(val))
        return hr == 0 and val.value != 0
    except Exception:
        return False


def _visible_bounds(hwnd: int):
    """返回 (可见边界(l,t,r,b), 窗口矩形(l,t,r,b))；可见边界去掉 DWM 阴影留白。"""
    l, t, r, b = win32gui.GetWindowRect(hwnd)
    wr = (int(l), int(t), int(r), int(b))
    try:
        rc = _RECT()
        hr = ctypes.windll.dwmapi.DwmGetWindowAttribute(
            wt.HWND(hwnd), ctypes.c_uint(DWMWA_EXTENDED_FRAME_BOUNDS),
            ctypes.byref(rc), ctypes.sizeof(rc))
        if hr == 0 and rc.right > rc.left and rc.bottom > rc.top:
            return (int(rc.left), int(rc.top), int(rc.right), int(rc.bottom)), wr
    except Exception:
        pass
    return wr, wr


def list_windows(exclude_pids=()):
    """枚举可见、带标题、非最小化的顶层窗口（Z 序，最上层在前）。"""
    _require_win32()
    excl = set(int(p) for p in exclude_pids)
    out = []

    def _cb(hwnd, _out):
        try:
            if not win32gui.IsWindowVisible(hwnd):
                return True
            if win32gui.GetWindowTextLength(hwnd) <= 0:
                return True
            if win32gui.IsIconic(hwnd):
                return True
            cls = win32gui.GetClassName(hwnd) or ""
            if cls in _SKIP_CLASSES:
                return True
            if _is_cloaked(hwnd):
                return True
            _, pid = win32process_GetWindowThreadProcessId(hwnd)
            if pid in excl:
                return True
            (vl, vt, vr, vb), _ = _visible_bounds(hwnd)
            w, h = vr - vl, vb - vt
            if w < 120 or h < 80 or w > 16000 or h > 16000:
                return True
            title = (win32gui.GetWindowText(hwnd) or "").strip()
            if not title:
                return True
            out.append({
                "hwnd": int(hwnd),
                "title": title,
                "cls": cls,
                "pid": int(pid),
                "proc": _proc_name(pid),
                "rect": (int(vl), int(vt), int(vr), int(vb)),
                "width": int(w),
                "height": int(h),
            })
        except Exception:
            pass
        return True

    win32gui.EnumWindows(_cb, out)
    return out


def win32process_GetWindowThreadProcessId(hwnd):
    """不依赖 win32process，直接调 user32 取 (tid, pid)。"""
    pid = wt.DWORD(0)
    tid = _user32.GetWindowThreadProcessId(wt.HWND(hwnd), ctypes.byref(pid))
    return int(tid), int(pid.value)


# --------------------------------------------------------------------------
# 尺寸
# --------------------------------------------------------------------------
def window_size(hwnd: int, client_only: bool = True):
    """返回 (宽, 高)：client_only=True 为窗口内容区，否则为窗口整体（去阴影）。"""
    _require_win32()
    hwnd = int(hwnd)
    if not win32gui.IsWindow(hwnd):
        raise RuntimeError("窗口已关闭")
    if win32gui.IsIconic(hwnd):
        raise RuntimeError("窗口已最小化，无法捕获")
    if client_only:
        l, t, r, b = win32gui.GetClientRect(hwnd)
        w, h = int(r - l), int(b - t)
        if w > 1 and h > 1:
            return w, h
    (l, t, r, b), _ = _visible_bounds(hwnd)
    return int(r - l), int(b - t)


# --------------------------------------------------------------------------
# 抓取：屏幕区域
# --------------------------------------------------------------------------
def grab_region(x: int, y: int, w: int, h: int) -> np.ndarray:
    """抓取屏幕区域（物理像素坐标），返回 BGR 数组。"""
    x, y, w, h = int(x), int(y), int(w), int(h)
    if w < 2 or h < 2:
        raise RuntimeError("选择区域太小")
    img = ImageGrab.grab(bbox=(x, y, x + w, y + h), all_screens=True)
    if img is None:
        raise RuntimeError("屏幕抓取失败")
    rgb = np.asarray(img.convert("RGB"), dtype=np.uint8)
    if rgb.ndim != 3 or rgb.shape[0] < 2 or rgb.shape[1] < 2:
        raise RuntimeError("屏幕抓取结果为空")
    return np.ascontiguousarray(rgb[:, :, ::-1])


# --------------------------------------------------------------------------
# 抓取：窗口画面
# --------------------------------------------------------------------------
def _print_window(hwnd: int, W: int, H: int):
    hwnd_dc = win32gui.GetWindowDC(hwnd)
    if not hwnd_dc:
        raise RuntimeError("无法获取窗口设备上下文")
    mfc_dc = None
    save_dc = None
    bmp = None
    try:
        mfc_dc = win32ui.CreateDCFromHandle(hwnd_dc)
        save_dc = mfc_dc.CreateCompatibleDC()
        bmp = win32ui.CreateBitmap()
        bmp.CreateCompatibleBitmap(mfc_dc, W, H)
        save_dc.SelectObject(bmp)
        ok = bool(_user32.PrintWindow(int(hwnd), save_dc.GetSafeHdc(), PW_RENDERFULLCONTENT))
        bits = bmp.GetBitmapBits(True)
        arr = np.frombuffer(bits, dtype=np.uint8)
        need = W * H * 4
        if arr.size < need:
            arr = np.zeros(need, dtype=np.uint8)
        arr = np.ascontiguousarray(arr[:need].reshape(H, W, 4)[:, :, :3])
        return ok, arr
    finally:
        try:
            if bmp is not None:
                win32gui.DeleteObject(bmp.GetHandle())
        except Exception:
            pass
        try:
            if save_dc is not None:
                save_dc.DeleteDC()
        except Exception:
            pass
        try:
            if mfc_dc is not None:
                mfc_dc.DeleteDC()
        except Exception:
            pass
        try:
            win32gui.ReleaseDC(hwnd, hwnd_dc)
        except Exception:
            pass


def grab_window(hwnd: int, client_only: bool = True) -> np.ndarray:
    """
    抓取窗口画面（BGR 数组）。
    优先 PrintWindow(PW_RENDERFULLCONTENT)，窗口被遮挡也能拿到内容；
    失败或全黑时回退到可见边界的屏幕抓取。client_only=True 时裁掉标题栏与边框。
    """
    _require_win32()
    hwnd = int(hwnd)
    if not win32gui.IsWindow(hwnd):
        raise RuntimeError("窗口已关闭")
    if win32gui.IsIconic(hwnd):
        raise RuntimeError("窗口已最小化，无法捕获")
    (vl, vt, vr, vb), (wl, wt, wr, wb) = _visible_bounds(hwnd)
    W, H = wr - wl, wb - wt
    if W < 8 or H < 8 or W > 12000 or H > 12000:
        raise RuntimeError("窗口尺寸异常，无法捕获")

    ok, arr = _print_window(hwnd, W, H)
    mean = float(arr.mean()) if arr.size else 0.0
    if (not ok) or mean < 0.05:
        try:
            fb = grab_region(vl, vt, max(2, vr - vl), max(2, vb - vt))
            if fb.size and (not ok or float(fb.mean()) > mean):
                arr = fb
                wl, wt = vl, vt
        except Exception:
            pass
    if arr.size == 0:
        raise RuntimeError("未能捕获到窗口画面")

    if client_only:
        try:
            cl, ct, cr, cb = win32gui.GetClientRect(hwnd)
            cw, ch = int(cr - cl), int(cb - ct)
            if cw > 1 and ch > 1:
                cx, cy = win32gui.ClientToScreen(hwnd, (0, 0))
                ox, oy = int(cx) - wl, int(cy) - wt
                ah, aw = arr.shape[:2]
                if 0 <= ox and 0 <= oy and ox + cw <= aw and oy + ch <= ah:
                    arr = np.ascontiguousarray(arr[oy:oy + ch, ox:ox + cw])
        except Exception:
            pass
    return arr

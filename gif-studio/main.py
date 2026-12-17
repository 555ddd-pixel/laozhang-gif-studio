# -*- coding: utf-8 -*-
"""
老张的GIF工坊 — 桌面版（PySide6 / Qt Widgets）
用视频截图 + OpenCV 解码 + Pillow 编码，把视频片段变成循环 GIF。
"""
from __future__ import annotations

import os
import sys
import time
import ctypes
import ctypes.wintypes as wt
import threading

import cv2
from PySide6.QtCore import (
    Qt, QTimer, QPointF, QRect, QRectF, QSize, Signal, QThread, QBuffer, QByteArray, QIODevice,
    QAbstractNativeEventFilter,
)
from PySide6.QtGui import (
    QImage, QPixmap, QPainter, QColor, QPen, QBrush, QLinearGradient, QFont,
    QPainterPath, QIcon, QMovie, QCursor, QKeyEvent, QGuiApplication,
)
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QLabel, QPushButton, QVBoxLayout,
    QHBoxLayout, QGridLayout, QFrame, QDoubleSpinBox, QSpinBox, QComboBox,
    QCheckBox, QProgressBar, QFileDialog, QScrollArea, QSizePolicy,
    QAbstractSpinBox, QLineEdit, QMessageBox, QDialog, QTreeWidget, QTreeWidgetItem,
    QHeaderView, QAbstractItemView,
)

import gif_engine as GE
import capture as CAP

# ==========================================================================
# 常量 / 工具
# ==========================================================================
APP_NAME = "老张的GIF工坊"
FPS_CHOICES = [8, 10, 12, 15, 18, 20, 24, 30]
WIDTH_PRESETS = [240, 320, 400, 480, 640]
DEFAULT_FPS = 15
CAPTURE_MAX_SECONDS = 30  # 屏幕 / 窗口捕获单次最长录制秒数（防止内存占用过大）
HOTKEY_F9_ID = 0x4A21      # 全局热键 F9：浮动控制条录制时开始 / 停止
VK_F9 = 0x78
WM_HOTKEY = 0x0312


def capture_prep(out_w):
    """捕获帧预处理：立刻缩到输出宽度，录制时内存占用与 GIF 输出体积同级。"""
    req = max(8, int(out_w))

    def _prep(fr):
        h, w = fr.shape[:2]
        tw = max(8, min(req, w))
        if tw == w:
            return fr
        th = max(2, int(round(tw * h / float(w))))
        interp = cv2.INTER_AREA if tw < w else cv2.INTER_LINEAR
        return cv2.resize(fr, (tw, th), interpolation=interp)

    return _prep


def clamp(v, a, b):
    return a if v < a else (b if v > b else v)


def clamp01(v):
    return 0.0 if v < 0 else (1.0 if v > 1 else v)


def fmt_time(sec):
    sec = max(0.0, float(sec or 0.0))
    m = int(sec // 60)
    s = sec - m * 60
    return "%02d:%05.2f" % (m, s)


def fmt_bytes(n):
    n = float(n or 0)
    if n < 1024:
        return "%d B" % int(n)
    if n < 1048576:
        return "%.1f KB" % (n / 1024.0)
    return "%.2f MB" % (n / 1048576.0)


def is_full_crop(c):
    return c["x"] < 0.001 and c["y"] < 0.001 and c["w"] > 0.999 and c["h"] > 0.999


def rect_from(ax, ay, px, py, mn=0.04):
    x1, x2 = (ax, px) if ax <= px else (px, ax)
    y1, y2 = (ay, py) if ay <= py else (py, ay)
    if x2 - x1 < mn:
        if x1 + mn <= 1.0:
            x2 = x1 + mn
        else:
            x2, x1 = 1.0, 1.0 - mn
    if y2 - y1 < mn:
        if y1 + mn <= 1.0:
            y2 = y1 + mn
        else:
            y2, y1 = 1.0, 1.0 - mn
    return {"x": x1, "y": y1, "w": x2 - x1, "h": y2 - y1}


def bgr_to_qimage(frame):
    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
    h, w, ch = rgb.shape
    return QImage(rgb.data, w, h, ch * w, QImage.Format.Format_RGB888).copy()


def cover_qimage(frame, w=168, h=96):
    """把 BGR 帧裁成居中 cover 缩略图并转 QImage。"""
    fh, fw = frame.shape[:2]
    k = max(w / float(fw), h / float(fh))
    sw, sh = max(1, int(w / k)), max(1, int(h / k))
    x0 = (fw - sw) // 2
    y0 = (fh - sh) // 2
    roi = frame[y0:y0 + sh, x0:x0 + sw]
    small = cv2.resize(roi, (w, h), interpolation=cv2.INTER_AREA)
    return bgr_to_qimage(small)


def make_app_icon():
    pm = QPixmap(64, 64)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    g = QLinearGradient(0, 0, 64, 64)
    g.setColorAt(0, QColor("#7c5cff"))
    g.setColorAt(1, QColor("#22d3ee"))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QBrush(g))
    p.drawRoundedRect(QRectF(2, 2, 60, 60), 16, 16)
    f = QFont("Microsoft YaHei UI")
    f.setPixelSize(19)
    f.setBold(True)
    p.setFont(f)
    p.setPen(QColor("#070912"))
    p.drawText(QRectF(2, 2, 60, 60), Qt.AlignmentFlag.AlignCenter, "GIF")
    p.end()
    return QIcon(pm)


# ==========================================================================
# 后台导出线程
# ==========================================================================
class ExportWorker(QThread):
    progress = Signal(float, str)
    done = Signal(dict)
    failed = Signal(str)

    def __init__(self, params, parent=None):
        super().__init__(parent)
        self.params = params

    def run(self):
        try:
            res = GE.export_gif(progress=lambda f, s: self.progress.emit(float(f), str(s)), **self.params)
            self.done.emit(res)
        except Exception as e:  # noqa: BLE001
            self.failed.emit(str(e) or e.__class__.__name__)


# ==========================================================================
# 后台捕获线程：按目标帧率循环抓帧、预处理并保存
# ==========================================================================
class CaptureWorker(QThread):
    frame = Signal(int, object, float)   # 序号, BGR 帧, 已录制秒数
    failed = Signal(str)

    def __init__(self, grab_fn, hz, max_frames, prep=None, parent=None):
        super().__init__(parent)
        self.grab_fn = grab_fn
        self.hz = max(1.0, float(hz))
        self.max_frames = max(1, int(max_frames))
        self.prep = prep
        self._stop = threading.Event()
        self.frames = []
        self.times = []
        self.hit_limit = False
        self.error = None

    def stop(self):
        self._stop.set()

    def run(self):
        period = 1.0 / self.hz
        t0 = time.perf_counter()
        nxt = t0
        while not self._stop.is_set():
            now = time.perf_counter()
            if now < nxt:
                wait_ms = int(min(20.0, max(1.0, (nxt - now) * 1000.0)))
                self.msleep(wait_ms)
                continue
            try:
                fr = self.grab_fn()
                if self.prep is not None and fr is not None:
                    fr = self.prep(fr)
            except Exception as e:  # noqa: BLE001
                if not self._stop.is_set():
                    self.error = str(e) or e.__class__.__name__
                    self.failed.emit(self.error)
                break
            if fr is None:
                break
            ts = time.perf_counter()
            self.frames.append(fr)
            self.times.append(ts)
            self.frame.emit(len(self.frames) - 1, fr, ts - t0)
            if len(self.frames) >= self.max_frames:
                self.hit_limit = True
                break
            nxt += period
            if nxt < time.perf_counter() - period:
                nxt = time.perf_counter() + period


# ==========================================================================
# 后台编码线程：把捕获到的帧序列写成 GIF
# ==========================================================================
class FrameEncodeWorker(QThread):
    progress = Signal(float, str)
    done = Signal(dict)
    failed = Signal(str)

    def __init__(self, frames, times, params, parent=None):
        super().__init__(parent)
        self.frames = frames
        self.times = times
        self.params = params

    def run(self):
        try:
            res = GE.encode_frames(
                self.frames, times=self.times,
                progress=lambda f, s: self.progress.emit(float(f), str(s)), **self.params)
            self.frames = []
            self.times = []
            self.done.emit(res)
        except Exception as e:  # noqa: BLE001
            self.frames = []
            self.times = []
            self.failed.emit(str(e) or e.__class__.__name__)


# ==========================================================================
# 全屏框选覆盖层：在屏幕上拖一个矩形，只捕获框内画面
# ==========================================================================
class RegionOverlay(QDialog):
    def __init__(self, parent=None):
        super().__init__(None)
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint
                            | Qt.WindowType.WindowStaysOnTopHint
                            | Qt.WindowType.Tool)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setMouseTracking(True)
        self.result_rect = None      # 全局逻辑坐标 (QRect)
        self.dpr = 1.0
        screens = QGuiApplication.screens()
        vg = QRect()
        for s in screens:
            vg = vg.united(s.geometry())
        self._vg = vg
        self._screens = []
        dpr = 1.0
        for s in screens:
            try:
                pm = s.grabWindow(0)
            except Exception:
                pm = QPixmap()
            dpr = max(dpr, float(s.devicePixelRatio() or 1.0))
            self._screens.append((QRect(s.geometry()), pm))
        self.dpr = dpr
        self.setGeometry(vg)
        self._origin = None
        self._cur = None
        self._sel = QRect()

    # ---- 坐标 ----
    def _local_sel(self):
        if self._origin is None or self._cur is None:
            return QRect()
        return QRect(self._origin, self._cur).normalized().intersected(QRect(0, 0, self.width(), self.height()))

    def _screen_target(self, geom):
        return QRect(geom.x() - self._vg.x(), geom.y() - self._vg.y(), geom.width(), geom.height())

    # ---- 绘制 ----
    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        p.fillRect(self.rect(), QColor(5, 7, 14))
        for geom, pm in self._screens:
            if pm is not None and not pm.isNull():
                p.drawPixmap(self._screen_target(geom), pm, pm.rect())
        p.fillRect(self.rect(), QColor(4, 6, 16, 150))

        sel = self._sel
        if sel.width() > 0 and sel.height() > 0:
            # 选区内部重画原图（不加暗幕）
            for geom, pm in self._screens:
                if pm is None or pm.isNull():
                    continue
                tgt = self._screen_target(geom)
                inter = tgt.intersected(sel)
                if inter.isEmpty():
                    continue
                fx = (inter.x() - tgt.x()) / float(max(1, tgt.width()))
                fy = (inter.y() - tgt.y()) / float(max(1, tgt.height()))
                fw = inter.width() / float(max(1, tgt.width()))
                fh = inter.height() / float(max(1, tgt.height()))
                src = QRectF(fx * pm.width(), fy * pm.height(), fw * pm.width(), fh * pm.height())
                p.drawPixmap(QRectF(inter), pm, src)
            pen = QPen(QColor("#22d3ee"))
            pen.setWidthF(2.0)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(QRectF(sel).adjusted(1, 1, -1, -1))
            # 四角角标
            white = QPen(QColor("#ffffff"))
            white.setWidthF(3.0)
            p.setPen(white)
            L = max(10.0, min(22.0, sel.width() / 1.8, sel.height() / 1.8))
            x1, y1 = sel.left() + 1.0, sel.top() + 1.0
            x2, y2 = sel.right() - 1.0, sel.bottom() - 1.0
            for (cx, cy, dx, dy) in ((x1, y1, 1, 1), (x2, y1, -1, 1), (x1, y2, 1, -1), (x2, y2, -1, -1)):
                p.drawLine(QPointF(cx, cy), QPointF(cx + dx * L, cy))
                p.drawLine(QPointF(cx, cy), QPointF(cx, cy + dy * L))
            # 尺寸标签
            sw = max(1, int(round(sel.width() * self.dpr)))
            sh = max(1, int(round(sel.height() * self.dpr)))
            txt = "%d × %d 像素" % (sw, sh)
            f = QFont("Microsoft YaHei UI")
            f.setPixelSize(12)
            f.setBold(True)
            p.setFont(f)
            fm = p.fontMetrics()
            tw, th = fm.horizontalAdvance(txt) + 18, fm.height() + 8
            lx = clamp(sel.left(), 6, max(6, self.width() - tw - 6))
            ly = sel.top() - th - 8
            if ly < 6:
                ly = min(self.height() - th - 6, sel.top() + 8)
            box = QRectF(lx, ly, tw, th)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(12, 15, 30, 232))
            p.drawRoundedRect(box, 7, 7)
            p.setPen(QPen(QColor("#7c5cff"), 1.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(box, 7, 7)
            p.setPen(QColor("#eef1fa"))
            p.drawText(box, Qt.AlignmentFlag.AlignCenter, txt)

        # 顶部提示条
        hint = "拖动鼠标框选要录制的画面区域  ·  松开即确认  ·  Esc 取消"
        f2 = QFont("Microsoft YaHei UI")
        f2.setPixelSize(13)
        f2.setBold(True)
        p.setFont(f2)
        fm2 = p.fontMetrics()
        hw = fm2.horizontalAdvance(hint) + 36
        box2 = QRectF((self.width() - hw) / 2.0, 24, hw, 40)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(10, 13, 26, 225))
        p.drawRoundedRect(box2, 12, 12)
        p.setPen(QPen(QColor(255, 255, 255, 30), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(box2, 12, 12)
        p.setPen(QColor("#e8ecf8"))
        p.drawText(box2, Qt.AlignmentFlag.AlignCenter, hint)
        p.end()

    # ---- 交互 ----
    def mousePressEvent(self, ev):
        if ev.button() == Qt.MouseButton.LeftButton:
            self._origin = ev.position().toPoint()
            self._cur = self._origin
            self._sel = QRect()
            self.update()
            ev.accept()
            return
        if ev.button() == Qt.MouseButton.RightButton:
            self.reject()
            ev.accept()
            return
        super().mousePressEvent(ev)

    def mouseMoveEvent(self, ev):
        if self._origin is not None:
            self._cur = ev.position().toPoint()
            self._sel = self._local_sel()
            self.update()
        ev.accept()

    def mouseReleaseEvent(self, ev):
        if ev.button() == Qt.MouseButton.LeftButton and self._origin is not None:
            self._cur = ev.position().toPoint()
            r = self._local_sel()
            if r.width() >= 12 and r.height() >= 12:
                self.result_rect = r.translated(self._vg.topLeft())
                self.accept()
            else:
                self._origin = None
                self._cur = None
                self._sel = QRect()
                self.update()
            ev.accept()
            return
        super().mouseReleaseEvent(ev)

    def keyPressEvent(self, ev):
        if ev.key() == Qt.Key.Key_Escape:
            self.reject()
            ev.accept()
            return
        if ev.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            r = self._sel
            if r.width() >= 12 and r.height() >= 12:
                self.result_rect = r.translated(self._vg.topLeft())
                self.accept()
            ev.accept()
            return
        super().keyPressEvent(ev)

    def showEvent(self, ev):
        super().showEvent(ev)
        try:
            self.activateWindow()
            self.raise_()
            self.setFocus()
            self.grabMouse()
            self.grabKeyboard()
        except Exception:
            pass

    def hideEvent(self, ev):
        try:
            self.releaseMouse()
            self.releaseKeyboard()
        except Exception:
            pass
        super().hideEvent(ev)


# ==========================================================================
# 窗口选择对话框：列出当前所有可见窗口，选中后直接捕获其画面
# ==========================================================================
class WindowPickerDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("选择要捕获的窗口")
        self.setModal(True)
        self.resize(660, 480)
        self.setStyleSheet(APP_QSS)
        self._wins = []
        v = QVBoxLayout(self)
        v.setContentsMargins(16, 14, 16, 14)
        v.setSpacing(10)
        self.head = QLabel("选择一个已打开的窗口，软件会实时抓取该窗口的画面并录成 GIF（窗口被其他窗口遮挡也能捕获）。")
        self.head.setObjectName("Hint")
        self.head.setWordWrap(True)
        v.addWidget(self.head)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(3)
        self.tree.setHeaderLabels(["窗口", "进程", "尺寸"])
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tree.setAllColumnsShowFocus(True)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.tree.header().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.tree.itemDoubleClicked.connect(lambda *_: self._accept_if_selected())
        v.addWidget(self.tree, 1)

        self.client_chk = QCheckBox("只捕获窗口内容区（去掉标题栏、边框与阴影）")
        self.client_chk.setChecked(True)
        v.addWidget(self.client_chk)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.refresh_btn = QPushButton("刷新列表")
        self.refresh_btn.clicked.connect(self.reload)
        self.state_label = QLabel("")
        self.state_label.setObjectName("Hint")
        row.addWidget(self.refresh_btn)
        row.addWidget(self.state_label, 1)
        self.cancel_btn = QPushButton("取消")
        self.cancel_btn.clicked.connect(self.reject)
        self.ok_btn = QPushButton("开始捕获")
        self.ok_btn.setObjectName("primary")
        self.ok_btn.setFixedHeight(38)
        self.ok_btn.clicked.connect(self._accept_if_selected)
        row.addWidget(self.cancel_btn)
        row.addWidget(self.ok_btn)
        v.addLayout(row)
        self.reload()

    def reload(self):
        self.tree.clear()
        try:
            self._wins = CAP.list_windows(exclude_pids={os.getpid()})
        except Exception as e:  # noqa: BLE001
            self._wins = []
            self.state_label.setText("枚举窗口失败：%s" % e)
        for w in self._wins:
            title = w["title"]
            if len(title) > 80:
                title = title[:79] + "…"
            item = QTreeWidgetItem([title, w["proc"] or ("PID %d" % w["pid"]),
                                    "%d × %d" % (w["width"], w["height"])])
            item.setData(0, Qt.ItemDataRole.UserRole, w)
            item.setToolTip(0, w["title"])
            item.setToolTip(1, "%s (PID %d)  ·  %s" % (w["proc"] or "?", w["pid"], w["cls"]))
            self.tree.addTopLevelItem(item)
        if self._wins:
            self.tree.setCurrentItem(self.tree.topLevelItem(0))
            self.state_label.setText("共 %d 个可见窗口（最上层排在前面）" % len(self._wins))
        else:
            self.state_label.setText("没有找到可捕获的窗口")
        self.ok_btn.setEnabled(bool(self._wins))

    def selected(self):
        item = self.tree.currentItem()
        if item is None:
            return None
        return item.data(0, Qt.ItemDataRole.UserRole)

    def client_only(self):
        return bool(self.client_chk.isChecked())

    def _accept_if_selected(self):
        if self.selected() is not None:
            self.accept()
            return
        self.reload()
        if self.selected() is not None:
            self.accept()


# ==========================================================================
# 全局热键过滤（F9：浮动控制条开始 / 停止录制）
# ==========================================================================
class HotkeyFilter(QAbstractNativeEventFilter):
    def __init__(self, studio):
        super().__init__()
        self.studio = studio

    def nativeEventFilter(self, etype, message):
        try:
            if etype in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
                msg = wt.MSG.from_address(int(message))
                if msg.message == WM_HOTKEY and int(msg.wParam) == HOTKEY_F9_ID:
                    self.studio._on_hotkey_f9()
                    return True, 0
        except Exception:
            pass
        return False, 0


# ==========================================================================
# 浮动捕获控制条：屏幕框选后主窗口隐藏，用这个悬浮小条控制录制 / 退出
# ==========================================================================
class CaptureFloatBar(QWidget):
    def __init__(self, studio, cfg, dpr=1.0):
        super().__init__(None)
        self.studio = studio
        self.cfg = cfg
        self._drag = None
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint
                            | Qt.WindowType.WindowStaysOnTopHint
                            | Qt.WindowType.Tool
                            | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setWindowTitle(APP_NAME + " · 捕获控制")
        self.setStyleSheet(APP_QSS)
        self.setFixedWidth(560)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 11)
        lay.setSpacing(6)
        row = QHBoxLayout()
        row.setSpacing(10)
        self.rec_btn = QPushButton("● 开始录制")
        self.rec_btn.setObjectName("recBtn")
        self.rec_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.rec_btn.setFixedHeight(38)
        self.rec_btn.setMinimumWidth(138)
        self.rec_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.rec_btn.setToolTip("开始 / 停止录制并生成 GIF（也可以按 F9）")
        self.rec_btn.clicked.connect(self.studio.toggle_record)
        self.rec_time = QLabel("00:00.00")
        self.rec_time.setObjectName("CurTime")
        self.rec_frames = QLabel("0 帧")
        self.rec_frames.setObjectName("Chip")
        self.exit_btn = QPushButton("退出捕获")
        self.exit_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.exit_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.exit_btn.clicked.connect(self.studio._on_float_exit)
        row.addWidget(self.rec_btn)
        row.addWidget(self.rec_time)
        row.addWidget(self.rec_frames)
        row.addStretch(1)
        row.addWidget(self.exit_btn)
        lay.addLayout(row)

        self.status = QLabel("")
        self.status.setObjectName("Hint")
        self.status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        lay.addWidget(self.status)

        self._ticks = 0
        self.adjustSize()
        self._place(cfg, dpr)
        self._sync()
        self._timer = QTimer(self)
        self._timer.setInterval(100)
        self._timer.timeout.connect(self._sync)
        self._timer.start()

    # ---- 圆角背景 ----
    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(QPen(QColor("#2e3763"), 1))
        p.setBrush(QColor(13, 17, 36, 246))
        p.drawRoundedRect(QRectF(0.5, 0.5, self.width() - 1, self.height() - 1), 14, 14)
        p.end()

    def _place(self, cfg, dpr):
        x, y, w, h = cfg.get("rect", (0, 0, 200, 200))
        d = max(0.5, float(dpr or 1.0))
        lr = QRect(int(round(x / d)), int(round(y / d)), int(round(w / d)), int(round(h / d)))
        scr = QGuiApplication.screenAt(lr.center()) or QGuiApplication.primaryScreen()
        avail = scr.availableGeometry() if scr is not None else QRect(0, 0, 1920, 1080)
        self.adjustSize()
        bw = max(self.width(), self.sizeHint().width())
        bh = max(self.height(), self.sizeHint().height())
        self.resize(bw, bh)
        bx = clamp(lr.center().x() - bw // 2, avail.left(), max(avail.left(), avail.right() - bw + 1))
        by = lr.bottom() + 12
        if by + bh > avail.bottom() + 1:
            by = lr.top() - bh - 12
            if by < avail.top():
                by = clamp(lr.top(), avail.top(), max(avail.top(), avail.bottom() - bh + 1))
        self.move(int(bx), int(by))

    def _set_rec_prop(self, on):
        self.rec_btn.setProperty("recording", "true" if on else "false")
        st = self.rec_btn.style()
        if st is not None:
            st.unpolish(self.rec_btn)
            st.polish(self.rec_btn)

    def _sync(self):
        st = self.studio
        if not st.capture_mode:
            return
        # 定期把自己抬回最顶（有些播放器 / 全屏程序会抢置顶），保证控制条始终可点
        self._ticks += 1
        if self._ticks % 8 == 0 and self.isVisible():
            try:
                self.raise_()
            except Exception:
                pass
        if st.exporting:
            self.rec_btn.setEnabled(False)
            self.rec_btn.setText("正在生成 GIF…")
            self._set_rec_prop(False)
            self.exit_btn.setText("退出捕获")
            self.exit_btn.setEnabled(False)
            self.status.setText("正在把录制的画面编码为 GIF…")
            self.status.setToolTip("")
        elif st.cap_recording:
            self.rec_btn.setEnabled(True)
            self.rec_btn.setText("■ 停止并生成")
            self._set_rec_prop(True)
            self.exit_btn.setText("退出捕获")
            self.exit_btn.setEnabled(True)
            self.rec_time.setText(fmt_time(st.cap_elapsed))
            self.rec_frames.setText("%d 帧" % st.cap_count)
            self.status.setText("● 录制中… 点「停止并生成」或按 F9 结束（最长 %d 秒）" % int(st.CAP_MAX_SECONDS))
            self.status.setToolTip("")
        else:
            res = st._float_result
            self.rec_btn.setEnabled(True)
            self.rec_btn.setText("● 再录一段" if res else "● 开始录制")
            self._set_rec_prop(False)
            self.exit_btn.setText("查看结果并退出" if res else "退出捕获")
            self.exit_btn.setEnabled(True)
            if st.cap_elapsed > 0:
                self.rec_time.setText(fmt_time(st.cap_elapsed))
                self.rec_frames.setText("%d 帧" % st.cap_count)
            else:
                self.rec_time.setText("00:00.00")
                self.rec_frames.setText("0 帧")
            if res:
                self.status.setText("已生成 %d × %d · %d 帧 · %s · 已保存到桌面，点右上角查看结果" % (
                    res["width"], res["height"], res["frames"], fmt_bytes(res["size"])))
                self.status.setToolTip(res["path"])
            else:
                self.status.setText("只录制框内画面 · 点「开始录制」或按 F9 开始 · 可拖动本控制条")
                self.status.setToolTip("")

    # ---- 可拖动 ----
    def mousePressEvent(self, ev):
        if ev.button() == Qt.MouseButton.LeftButton:
            self._drag = (ev.globalPosition().toPoint(), self.pos())
            ev.accept()

    def mouseMoveEvent(self, ev):
        if self._drag is not None:
            g = ev.globalPosition().toPoint()
            self.move(self._drag[1] + (g - self._drag[0]))
            ev.accept()

    def mouseReleaseEvent(self, ev):
        self._drag = None
        ev.accept()

    def close_bar(self):
        try:
            self._timer.stop()
        except Exception:
            pass
        self.close()


# ==========================================================================
# 预览画布（显示当前帧 + 裁剪框交互）
# ==========================================================================
class PreviewWidget(QWidget):
    def __init__(self, studio):
        super().__init__(studio)
        self.studio = studio
        self._img = None
        self._drag = None
        self.setMinimumHeight(280)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMouseTracking(True)

    def set_frame(self, qimg):
        self._img = qimg
        self.update()

    def clear_frame(self):
        self._img = None
        self.update()

    def stage_rect(self):
        pad = 14
        w, h = max(1, self.width()), max(1, self.height())
        if self._img is None or self._img.isNull():
            return QRectF(pad, pad, max(10, w - 2 * pad), max(10, h - 2 * pad))
        vw, vh = max(1, self._img.width()), max(1, self._img.height())
        k = min((w - 2 * pad) / float(vw), (h - 2 * pad) / float(vh))
        dw, dh = vw * k, vh * k
        return QRectF((w - dw) / 2.0, (h - dh) / 2.0, dw, dh)

    def crop_px(self):
        st = self.studio
        r = self.stage_rect()
        c = st.crop
        return QRectF(r.left() + c["x"] * r.width(), r.top() + c["y"] * r.height(),
                      c["w"] * r.width(), c["h"] * r.height())

    # ---- 绘制 ----
    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        outer = QPainterPath()
        outer.addRoundedRect(QRectF(0, 0, self.width(), self.height()), 16, 16)
        p.fillPath(outer, QColor("#0a0d19"))

        if self._img is None or self._img.isNull():
            pen = QPen(QColor(255, 255, 255, 24))
            pen.setWidth(1)
            pen.setStyle(Qt.PenStyle.DashLine)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(QRectF(6.5, 6.5, self.width() - 13, self.height() - 13), 14, 14)
            self._paint_empty(p)
            p.end()
            return

        st = self.studio
        stage = self.stage_rect()
        clip = QPainterPath()
        clip.addRoundedRect(stage, 12, 12)
        p.save()
        p.setClipPath(clip)
        p.drawImage(stage, self._img)
        p.restore()

        if st.capture_mode:
            p.end()
            return

        cr = self.crop_px()
        full = is_full_crop(st.crop)
        if not full:
            mask = QPainterPath()
            mask.setFillRule(Qt.FillRule.OddEvenFill)
            mask.addRect(stage)
            mask.addRect(cr)
            p.save()
            p.setClipPath(clip)
            p.fillPath(mask, QColor(4, 6, 16, 150))
            p.restore()

        # 裁剪框边线
        pen = QPen(QColor("#22d3ee"))
        pen.setWidthF(1.6)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(cr.adjusted(0.8, 0.8, -0.8, -0.8))

        # 四角角标
        white = QPen(QColor("#ffffff"))
        white.setWidthF(3.0)
        white.setCapStyle(Qt.PenCapStyle.SquareCap)
        p.setPen(white)
        L = max(6.0, min(18.0, cr.width() / 3.2, cr.height() / 3.2))
        x1, y1 = cr.left() + 2.0, cr.top() + 2.0
        x2, y2 = cr.right() - 2.0, cr.bottom() - 2.0
        for (cx, cy, dx, dy) in ((x1, y1, 1, 1), (x2, y1, -1, 1), (x1, y2, 1, -1), (x2, y2, -1, -1)):
            p.drawLine(QPointF(cx, cy), QPointF(cx + dx * L, cy))
            p.drawLine(QPointF(cx, cy), QPointF(cx, cy + dy * L))
        p.end()

    def _paint_empty(self, p):
        cx, cy = self.width() / 2.0, self.height() / 2.0
        g = QLinearGradient(cx - 39, cy - 100, cx + 39, cy - 22)
        g.setColorAt(0, QColor("#7c5cff"))
        g.setColorAt(1, QColor("#22d3ee"))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(g))
        p.drawRoundedRect(QRectF(cx - 39, cy - 102, 78, 78), 22, 22)
        f = QFont("Microsoft YaHei UI")
        f.setPixelSize(21)
        f.setBold(True)
        p.setFont(f)
        p.setPen(QColor("#070912"))
        p.drawText(QRectF(cx - 39, cy - 102, 78, 78), Qt.AlignmentFlag.AlignCenter, "GIF")
        f2 = QFont("Microsoft YaHei UI")
        f2.setPixelSize(18)
        f2.setBold(True)
        p.setFont(f2)
        f2 = QFont("Microsoft YaHei UI")
        f2.setPixelSize(18)
        f2.setBold(True)
        p.setFont(f2)
        p.setPen(QColor("#eef1fa"))
        if getattr(self.studio, "capture_mode", False):
            p.drawText(QRectF(0, cy - 4, self.width(), 30), Qt.AlignmentFlag.AlignHCenter, "正在等待捕获画面…")
            f3 = QFont("Microsoft YaHei UI")
            f3.setPixelSize(12)
            p.setFont(f3)
            p.setPen(QColor("#8a93b2"))
            p.drawText(QRectF(0, cy + 28, self.width(), 24), Qt.AlignmentFlag.AlignHCenter,
                       "请确认窗口未最小化、未被关闭，或重新选择区域 / 窗口")
            return
        p.drawText(QRectF(0, cy - 4, self.width(), 30), Qt.AlignmentFlag.AlignHCenter, "把视频拖到这里")
        f3 = QFont("Microsoft YaHei UI")
        f3.setPixelSize(12)
        p.setFont(f3)
        p.setPen(QColor("#8a93b2"))
        p.drawText(QRectF(0, cy + 28, self.width(), 24), Qt.AlignmentFlag.AlignHCenter,
                   "或点击右上角「打开视频」")
        p.setPen(QColor("#67708c"))
        p.drawText(QRectF(0, cy + 54, self.width(), 24), Qt.AlignmentFlag.AlignHCenter,
                   "支持 MP4 / WebM / MOV / AVI · 全程本机处理，不上传")

    # ---- 交互 ----
    def _norm(self, pos):
        r = self.stage_rect()
        return ((pos.x() - r.left()) / max(1.0, r.width()), (pos.y() - r.top()) / max(1.0, r.height()))

    def _corner_at(self, pos):
        cr = self.crop_px()
        for k, pt in (("nw", cr.topLeft()), ("ne", cr.topRight()), ("sw", cr.bottomLeft()), ("se", cr.bottomRight())):
            if abs(pos.x() - pt.x()) <= 11 and abs(pos.y() - pt.y()) <= 11:
                return k
        return None

    def mousePressEvent(self, ev):
        if ev.button() != Qt.MouseButton.LeftButton:
            return
        st = self.studio
        if not st.info or st.exporting or st.capture_mode:
            return
        self.studio.setFocus()
        pos = ev.position()
        corner = self._corner_at(pos)
        nx, ny = self._norm(pos)
        nx, ny = clamp01(nx), clamp01(ny)
        if corner:
            mode = corner
        elif (not is_full_crop(st.crop)) and self.crop_px().contains(pos):
            mode = "move"
        else:
            mode = "draw"
        self._drag = {"mode": mode, "crop0": dict(st.crop), "origin": (nx, ny), "press": (nx, ny)}
        ev.accept()

    def mouseMoveEvent(self, ev):
        st = self.studio
        pos = ev.position()
        if getattr(st, "capture_mode", False):
            self.setCursor(Qt.CursorShape.ArrowCursor)
            return
        if self._drag is not None and st.info and not st.exporting:
            nx, ny = self._norm(pos)
            nx, ny = clamp01(nx), clamp01(ny)
            d = self._drag
            c0 = d["crop0"]
            mode = d["mode"]
            if mode == "move":
                dx = nx - d["press"][0]
                dy = ny - d["press"][1]
                new = {"x": clamp(c0["x"] + dx, 0.0, 1.0 - c0["w"]),
                       "y": clamp(c0["y"] + dy, 0.0, 1.0 - c0["h"]),
                       "w": c0["w"], "h": c0["h"]}
            else:
                if mode == "draw":
                    ax, ay = d["origin"]
                else:
                    ax = c0["x"] + c0["w"] if "w" in mode else c0["x"]
                    ay = c0["y"] + c0["h"] if "n" in mode else c0["y"]
                new = rect_from(ax, ay, nx, ny, 0.04)
            st.set_crop(new)
            return
        if not st.info:
            self.setCursor(Qt.CursorShape.ArrowCursor)
            return
        corner = self._corner_at(pos)
        if corner:
            cur = (Qt.CursorShape.SizeFDiagCursor if corner in ("nw", "se")
                   else Qt.CursorShape.SizeBDiagCursor)
        elif (not is_full_crop(st.crop)) and self.crop_px().contains(pos):
            cur = Qt.CursorShape.SizeAllCursor
        else:
            cur = Qt.CursorShape.CrossCursor
        self.setCursor(cur)

    def mouseReleaseEvent(self, ev):
        self._drag = None
        ev.accept()

    def leaveEvent(self, ev):
        if self._drag is None:
            self.unsetCursor()
        super().leaveEvent(ev)


# ==========================================================================
# 时间轴（缩略图带 + 选区 + 播放头）
# ==========================================================================
class TimelineWidget(QWidget):
    def __init__(self, studio):
        super().__init__(studio)
        self.studio = studio
        self._drag = None
        self.setFixedHeight(74)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, ev):
        st = self.studio
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = self.width(), self.height()
        rad = 12
        path = QPainterPath()
        path.addRoundedRect(QRectF(1, 1, w - 2, h - 2), rad, rad)
        p.setClipPath(path)
        p.fillPath(path, QColor("#0a0d1a"))

        if not st.info:
            p.setPen(QColor("#39415f"))
            f = QFont("Microsoft YaHei UI")
            f.setPixelSize(12)
            p.setFont(f)
            p.drawText(QRectF(0, 0, w, h), Qt.AlignmentFlag.AlignCenter, "打开视频后，这里会显示缩略图时间轴")
            p.end()
            return

        dur = max(0.001, st.duration)
        # 缩略图
        if st.thumbs:
            n = len(st.thumbs)
            tw = w / float(n)
            for i, img in enumerate(st.thumbs):
                p.drawImage(QRectF(i * tw, 0, tw + 0.6, h), img)
        # 选区外压暗
        sx = st.sel_start / dur * w
        ex = st.sel_end / dur * w
        p.fillRect(QRectF(0, 0, sx, h), QColor(5, 7, 18, 152))
        p.fillRect(QRectF(ex, 0, w - ex, h), QColor(5, 7, 18, 152))
        # 选区
        sel_rect = QRectF(sx, 0, max(2.0, ex - sx), h)
        p.fillRect(sel_rect, QColor(124, 92, 255, 44))
        pen = QPen(QColor("#7c5cff"))
        pen.setWidthF(2.0)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(QRectF(sx - 1, 2, max(4.0, ex - sx) + 2, h - 4), 8, 8)
        # 手柄
        g = QLinearGradient(0, 0, 0, h)
        g.setColorAt(0, QColor("#c4b5fd"))
        g.setColorAt(1, QColor("#7c5cff"))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(g))
        hh = 30.0
        hy = (h - hh) / 2.0
        p.drawRoundedRect(QRectF(sx - 5, hy, 10, hh), 5, 5)
        p.drawRoundedRect(QRectF(ex - 5, hy, 10, hh), 5, 5)
        # 播放头
        px = clamp(st.play_pos / dur, 0.0, 1.0) * w
        p.setPen(QPen(QColor(255, 255, 255, 235), 2))
        p.drawLine(QPointF(px, 3), QPointF(px, h - 3))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#ffffff"))
        p.drawEllipse(QPointF(px, 4), 4.2, 4.2)

        p.setClipping(False)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor("#1f2540"), 1))
        p.drawRoundedRect(QRectF(0.5, 0.5, w - 1, h - 1), rad, rad)
        p.end()

    # ---- 交互 ----
    def _t_at(self, x):
        st = self.studio
        return clamp(x / max(1.0, self.width()), 0.0, 1.0) * st.duration

    def mousePressEvent(self, ev):
        if ev.button() != Qt.MouseButton.LeftButton:
            return
        st = self.studio
        if not st.info or st.exporting:
            return
        st.setFocus()
        x = ev.position().x()
        w = max(1.0, float(self.width()))
        sx = st.sel_start / max(0.001, st.duration) * w
        ex = st.sel_end / max(0.001, st.duration) * w
        if abs(x - sx) <= 9 or abs(x - ex) <= 9:
            if abs(x - sx) <= abs(x - ex):
                self._drag = {"mode": "start"}
            else:
                self._drag = {"mode": "end"}
            self.setCursor(Qt.CursorShape.SizeHorCursor)
        elif sx < x < ex:
            self._drag = {"mode": "move", "grab": self._t_at(x) - st.sel_start}
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
        else:
            self._drag = {"mode": "scrub"}
            st.seek_to(self._t_at(x), by_user=True)
        ev.accept()

    def mouseMoveEvent(self, ev):
        st = self.studio
        if not st.info:
            return
        x = ev.position().x()
        if self._drag is not None and not st.exporting:
            t = self._t_at(x)
            mode = self._drag["mode"]
            mind = max(0.05, 1.0 / float(st.out_fps))
            if mode == "start":
                st.set_selection(start=clamp(min(t, st.sel_end - mind), 0.0, st.duration))
            elif mode == "end":
                st.set_selection(end=clamp(max(t, st.sel_start + mind), 0.0, st.duration))
            elif mode == "move":
                ln = st.sel_end - st.sel_start
                s = clamp(t - self._drag["grab"], 0.0, max(0.0, st.duration - ln))
                st.set_selection(start=s, end=s + ln)
            elif mode == "scrub":
                st.seek_to(t)
            return
        w = max(1.0, float(self.width()))
        sx = st.sel_start / max(0.001, st.duration) * w
        ex = st.sel_end / max(0.001, st.duration) * w
        if abs(x - sx) <= 9 or abs(x - ex) <= 9:
            self.setCursor(Qt.CursorShape.SizeHorCursor)
        elif sx < x < ex:
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        else:
            self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mouseReleaseEvent(self, ev):
        self._drag = None
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        ev.accept()


# ==========================================================================
# 样式表
# ==========================================================================
APP_QSS = r"""
QWidget { font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif; font-size: 13px; color: #e8ecf8;
          selection-background-color: #7c5cff; selection-color: #ffffff; }
#Root { background: qradialgradient(cx:0.08, cy:-0.05, radius:1.1, fx:0.08, fy:-0.05,
          stop:0 rgba(66, 46, 168, 0.50), stop:0.40 #0b0e20, stop:1 #070912); }
#TopBar { background: rgba(9, 11, 22, 0.72); border-bottom: 1px solid #1a2038; }
#AppName { font-size: 16px; font-weight: 700; letter-spacing: 0.5px; }
#AppSub { font-size: 12px; color: #8a93b2; }
#FileChip { color: #8a93b2; font-size: 12px; background: rgba(255,255,255,0.025);
            border: 1px solid #1c2238; border-radius: 8px; padding: 5px 10px; }
#Chip { color: #8a93b2; font-size: 12px; background: rgba(255,255,255,0.03);
        border: 1px solid #1c2238; border-radius: 12px; padding: 4px 10px; }
#Hint { color: #6f7896; font-size: 12px; }
#Tips { color: #77809e; font-size: 12px; }
#Card { background: rgba(255,255,255,0.028); border: 1px solid #1c2238; border-radius: 14px; }
#Badge { background: #2a2350; color: #b7a6ff; border-radius: 6px; font-size: 11px; font-weight: 700; }
#CardTitle { font-size: 12px; font-weight: 600; color: #cfd5ea; letter-spacing: 0.4px; }
#FieldLabel { color: #8a93b2; font-size: 12px; }
#KvKey { color: #8a93b2; font-size: 12px; }
#KvVal { color: #eef1fa; font-size: 12px; font-weight: 600; }
#CurTime { font-family: "Consolas"; font-size: 15px; font-weight: 700; color: #eef1fa; }
#TotTime { font-family: "Consolas"; font-size: 12px; color: #8a93b2; }
#ProgText { color: #8a93b2; font-size: 12px; }
#ResultMeta { color: #9aa3c2; font-size: 12px; }
#ResultPath { color: #6f7896; font-size: 12px; }
#ResultImg { background: #0b0e1c; border: 1px solid #1c2238; border-radius: 10px; }

QPushButton { background: #151a2e; border: 1px solid #2a3150; border-radius: 9px;
              padding: 7px 12px; color: #dfe4f5; }
QPushButton:hover { background: #1c2340; border-color: #3a4470; }
QPushButton:pressed { background: #131829; }
QPushButton:disabled { color: #59627e; background: #101424; border-color: #1a2036; }

QPushButton#primary { background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #7c5cff, stop:1 #22d3ee);
                      border: none; color: #070912; font-size: 14px; font-weight: 700;
                      padding: 11px 14px; border-radius: 11px; }
QPushButton#primary:hover { background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #8e72ff, stop:1 #57e2f7); }
QPushButton#primary:pressed { background: #6a4de0; }
QPushButton#primary:disabled { background: #1c2238; color: #5f6885; }

QPushButton#playBtn { min-width: 42px; max-width: 42px; min-height: 42px; max-height: 42px;
                      border-radius: 21px; border: none; padding: 0;
                      background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #7c5cff, stop:1 #22d3ee);
                      color: #070912; font-size: 15px; font-weight: 800; }
QPushButton#playBtn:hover { background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #8e72ff, stop:1 #57e2f7); }
QPushButton#playBtn:disabled { background: #232a44; color: #5b6480; }

QPushButton#chip { padding: 6px 0; font-size: 12px; border-radius: 8px; color: #8a93b2;
                   background: rgba(255,255,255,0.03); border: 1px solid #232a46; }
QPushButton#chip:hover { color: #e8ecf8; border-color: #3a4470; }
QPushButton#chip:checked { background: #2a2350; border-color: #7c5cff; color: #d8d0ff; }

QSpinBox, QDoubleSpinBox, QComboBox { background: #0f1324; border: 1px solid #2a3150;
        border-radius: 8px; padding: 6px 8px; color: #eef1fa; }
QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus { border-color: #7c5cff; }
QSpinBox:disabled, QDoubleSpinBox:disabled, QComboBox:disabled { color: #59627e; border-color: #1a2036; background: #0d1020; }
QComboBox::drop-down { border: none; width: 22px; }
QComboBox QAbstractItemView { background: #141a30; border: 1px solid #2a3150; outline: 0;
        selection-background-color: #7c5cff; selection-color: #ffffff; }

QCheckBox { color: #8a93b2; font-size: 12px; spacing: 7px; }
QCheckBox:hover { color: #e8ecf8; }
QCheckBox:disabled { color: #4c5570; }
QCheckBox::indicator { width: 15px; height: 15px; border-radius: 4px; border: 1px solid #3a4470; background: #0f1324; }
QCheckBox::indicator:hover { border-color: #7c5cff; }
QCheckBox::indicator:checked { background: #7c5cff; border: 2px solid #d4c9ff; }
QCheckBox::indicator:disabled { background: #0d1020; border-color: #222a45; }
QCheckBox::indicator:checked:disabled { background: #3a3266; border-color: #4a4580; }

QProgressBar { background: #12172b; border: none; border-radius: 3px; }
QProgressBar::chunk { border-radius: 3px; background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #7c5cff, stop:1 #22d3ee); }

QScrollArea { border: none; background: transparent; }
QScrollBar:vertical { width: 8px; background: transparent; margin: 0; }
QScrollBar::handle:vertical { background: #262d4c; border-radius: 4px; min-height: 28px; }
QScrollBar::handle:vertical:hover { background: #38416a; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QStatusBar { background: #0a0d1a; color: #aab2cf; border-top: 1px solid #1a2038; font-size: 12px; }
QToolTip { background: #171c36; color: #e8ecf8; border: 1px solid #2a3150; padding: 4px 6px; }

QPushButton#recBtn { background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #ff4d6d, stop:1 #ff9f43);
                     border: none; color: #1a0a10; font-size: 14px; font-weight: 700;
                     padding: 10px 18px; border-radius: 11px; }
QPushButton#recBtn:hover { background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #ff647f, stop:1 #ffb05e); }
QPushButton#recBtn:pressed { background: #d9485f; }
QPushButton#recBtn:disabled { background: #1c2238; color: #5f6885; }
QPushButton#recBtn[recording="true"] { background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #7c5cff, stop:1 #22d3ee);
                                       color: #070912; }
QPushButton#recBtn[recording="true"]:hover { background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #8e72ff, stop:1 #57e2f7); }
QPushButton#recBtn[recording="true"]:disabled { background: #1c2238; color: #5f6885; }
#CapInfo { color: #b9c1dc; font-size: 12px; background: rgba(255,255,255,0.03);
           border: 1px solid #1c2238; border-radius: 10px; padding: 6px 10px; }
#CapState { color: #9aa3c2; font-size: 12px; }

QDialog { background: #0b0e1f; }
QTreeWidget { background: #0f1324; alternate-background-color: #0f1324; border: 1px solid #232a46;
              border-radius: 10px; outline: 0; padding: 4px; color: #dfe4f5; }
QTreeWidget::item { padding: 7px 6px; border-radius: 6px; color: #dfe4f5; }
QTreeWidget::item:hover { background: rgba(255, 255, 255, 0.045); }
QTreeWidget::item:selected { background: #2a2350; color: #ffffff; }
QHeaderView { background: transparent; }
QHeaderView::section { background: #12172b; color: #8a93b2; border: none;
                       border-bottom: 1px solid #232a46; padding: 6px 8px; font-size: 12px; font-weight: 600; }
"""


# ==========================================================================
# 主窗口
# ==========================================================================
class Studio(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(make_app_icon())
        self.resize(1300, 890)
        self.setMinimumSize(1060, 720)
        self.setAcceptDrops(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        # ---- 状态 ----
        self.path = None
        self.info = None
        self.cap = None
        self.duration = 0.0
        self.thumbs = []
        self.sel_start = 0.0
        self.sel_end = 1.0
        self.crop = {"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0}
        self.out_w = 480
        self.out_fps = DEFAULT_FPS
        self.loop = True
        self.dither = False
        self.auto_gen = True

        self.playing = False
        self.armed = True
        self.exporting = False
        self.play_pos = 0.0
        self._last_tick = 0.0
        self._cache_f = -1
        self._cache_img = None
        self._cap_next = -1
        self._written = set()
        self.result = None
        self._movie = None
        self._movie_buf = None
        self._worker = None
        self._export_was_playing = False
        self._syncing = False

        # ---- 捕获模式状态（屏幕区域 / 窗口）----
        self.cap_cfg = None          # None 表示视频模式；否则为捕获源配置
        self.cap_recording = False
        self.cap_elapsed = 0.0
        self.cap_count = 0
        self._cap_worker = None
        self._cap_error = ""
        self._live_fail = 0
        self._cap_info_text = ""
        self.CAP_MAX_SECONDS = CAPTURE_MAX_SECONDS
        self._float_bar = None
        self._float_mode = False
        self._float_result = None
        self._hotkey_on = False
        self._hotkey_filter = None

        self.timer = QTimer(self)
        self.timer.setInterval(30)
        self.timer.timeout.connect(self._tick)

        self._live_timer = QTimer(self)
        self._live_timer.setInterval(66)
        self._live_timer.timeout.connect(self._on_live_tick)

        self._build_ui()
        self.setStyleSheet(APP_QSS)
        self._hotkey_filter = HotkeyFilter(self)
        app = QApplication.instance()
        if app is not None:
            app.installNativeEventFilter(self._hotkey_filter)
        self._refresh_controls()
        self.refresh_info()
        self._update_play_icon()

    # ------------------------------------------------------------------ UI
    def _build_ui(self):
        root = QWidget()
        root.setObjectName("Root")
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        outer.addWidget(self._build_topbar())

        body_wrap = QWidget()
        body = QHBoxLayout(body_wrap)
        body.setContentsMargins(18, 12, 12, 10)
        body.setSpacing(14)
        outer.addWidget(body_wrap, 1)

        # ================= 左列 =================
        left = QVBoxLayout()
        left.setSpacing(8)
        self.preview = PreviewWidget(self)
        left.addWidget(self.preview, 1)

        # ---- 视频模式控制区 ----
        self.video_ctl = QWidget()
        vl = QVBoxLayout(self.video_ctl)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(8)

        trans = QHBoxLayout()
        trans.setSpacing(10)
        self.play_btn = QPushButton("▶")
        self.play_btn.setObjectName("playBtn")
        self.play_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.play_btn.setToolTip("播放 / 暂停（空格）")
        self.play_btn.clicked.connect(self.toggle_play)
        self.cur_label = QLabel("00:00.00")
        self.cur_label.setObjectName("CurTime")
        self.tot_label = QLabel("/ 00:00.00")
        self.tot_label.setObjectName("TotTime")
        self.seg_label = QLabel("片段 –")
        self.seg_label.setObjectName("Chip")
        self.auto_chk = QCheckBox("播完自动生成")
        self.auto_chk.setChecked(True)
        self.auto_chk.toggled.connect(self._on_auto_toggled)
        self.reset_btn = QPushButton("重置裁剪")
        self.reset_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.reset_btn.clicked.connect(self.reset_crop)
        trans.addWidget(self.play_btn)
        trans.addWidget(self.cur_label)
        trans.addWidget(self.tot_label)
        trans.addSpacing(4)
        trans.addWidget(self.seg_label)
        trans.addStretch(1)
        trans.addWidget(self.auto_chk)
        trans.addWidget(self.reset_btn)
        vl.addLayout(trans)

        self.timeline = TimelineWidget(self)
        vl.addWidget(self.timeline)

        hint = QLabel("拖动紫色选区两端手柄改范围 · 拖选区本体平移 · 点空白处定位播放头 · 在画面上拖拽可框出裁剪区域 · 空格 播放/暂停")
        hint.setObjectName("Hint")
        hint.setWordWrap(True)
        vl.addWidget(hint)
        left.addWidget(self.video_ctl)

        # ---- 捕获模式控制区（屏幕区域 / 窗口）----
        self.cap_ctl = QWidget()
        cl = QVBoxLayout(self.cap_ctl)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(8)
        cap_row = QHBoxLayout()
        cap_row.setSpacing(10)
        self.rec_btn = QPushButton("● 开始录制")
        self.rec_btn.setObjectName("recBtn")
        self.rec_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.rec_btn.setToolTip("开始 / 停止录制并生成 GIF（空格）")
        self.rec_btn.setFixedHeight(42)
        self.rec_btn.setMinimumWidth(168)
        self.rec_btn.clicked.connect(self.toggle_record)
        self.rec_time = QLabel("00:00.00")
        self.rec_time.setObjectName("CurTime")
        self.rec_frames = QLabel("0 帧")
        self.rec_frames.setObjectName("Chip")
        self.cap_exit_btn = QPushButton("退出捕获")
        self.cap_exit_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cap_exit_btn.setToolTip("回到视频模式")
        self.cap_exit_btn.clicked.connect(self._on_exit_capture_clicked)
        cap_row.addWidget(self.rec_btn)
        cap_row.addWidget(self.rec_time)
        cap_row.addWidget(self.rec_frames)
        cap_row.addStretch(1)
        cap_row.addWidget(self.cap_exit_btn)
        cl.addLayout(cap_row)

        cap_info_row = QHBoxLayout()
        cap_info_row.setSpacing(10)
        self.cap_info = QLabel("尚未选择捕获源")
        self.cap_info.setObjectName("CapInfo")
        self.cap_info.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.cap_info.setMinimumWidth(0)
        cap_info_row.addWidget(self.cap_info, 1)
        cl.addLayout(cap_info_row)

        cap_hint = QLabel("实时预览 → 点「开始录制」 → 操作你要录的画面 → 点「停止并生成 GIF」。"
                          "只录制所选区域 / 窗口内的画面；单次最长 %d 秒，录满自动停止并生成 · 空格 开始/停止" % CAPTURE_MAX_SECONDS)
        cap_hint.setObjectName("Hint")
        cap_hint.setWordWrap(True)
        cl.addWidget(cap_hint)
        left.addWidget(self.cap_ctl)
        self.cap_ctl.setVisible(False)

        body.addLayout(left, 1)

        # ================= 右列 =================
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFixedWidth(358)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }"
                             "QScrollArea > QWidget > QWidget { background: transparent; }")
        panel = QWidget()
        pl = QVBoxLayout(panel)
        pl.setContentsMargins(2, 0, 10, 8)
        pl.setSpacing(12)
        self._build_panel(pl)
        scroll.setWidget(panel)
        self._panel_scroll = scroll
        body.addWidget(scroll)

        # 状态栏
        self.statusBar().showMessage("就绪 · 把视频拖进窗口即可开始")

        # 按钮不吃焦点（空格始终给播放/暂停用）
        for b in self.findChildren(QPushButton):
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def _build_topbar(self):
        bar = QFrame()
        bar.setObjectName("TopBar")
        bar.setFixedHeight(62)
        h = QHBoxLayout(bar)
        h.setContentsMargins(20, 0, 20, 0)
        h.setSpacing(12)

        logo = QLabel()
        logo.setPixmap(make_app_icon().pixmap(38, 38))
        logo.setFixedSize(38, 38)
        h.addWidget(logo)

        tv = QVBoxLayout()
        tv.setSpacing(0)
        name = QLabel(APP_NAME)
        name.setObjectName("AppName")
        sub = QLabel("视频片段 · 屏幕框选 · 窗口捕获 → 一键生成 GIF")
        sub.setObjectName("AppSub")
        tv.addWidget(name)
        tv.addWidget(sub)
        h.addLayout(tv)
        h.addStretch(1)

        self.file_chip = QLabel("未选择视频")
        self.file_chip.setObjectName("FileChip")
        self.file_chip.setMaximumWidth(210)
        h.addWidget(self.file_chip)

        self.open_btn = QPushButton("打开视频")
        self.open_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.open_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.open_btn.setToolTip("打开本地视频文件（也可以把视频拖进窗口）")
        self.open_btn.clicked.connect(self._on_open)
        h.addWidget(self.open_btn)

        self.region_btn = QPushButton("框选屏幕")
        self.region_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.region_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.region_btn.setToolTip("在屏幕上拖出一个矩形区域，只录制框内的画面并做成 GIF")
        self.region_btn.clicked.connect(self._on_pick_region)
        h.addWidget(self.region_btn)

        self.window_btn = QPushButton("捕获窗口")
        self.window_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.window_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.window_btn.setToolTip("选择一个已打开的窗口，直接录制该窗口的画面并做成 GIF")
        self.window_btn.clicked.connect(self._on_pick_window)
        h.addWidget(self.window_btn)
        return bar

    def _build_panel(self, pl):
        # ---------------- ① 选择片段 ----------------
        c1, l1 = make_card(1, "选择片段")
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(4)
        ls = QLabel("起点（秒）")
        ls.setObjectName("FieldLabel")
        le = QLabel("终点（秒）")
        le.setObjectName("FieldLabel")
        self.start_spin = QDoubleSpinBox()
        self.end_spin = QDoubleSpinBox()
        for sp in (self.start_spin, self.end_spin):
            sp.setDecimals(2)
            sp.setSingleStep(0.05)
            sp.setRange(0.0, 1.0)
            sp.setSuffix(" s")
            sp.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
            sp.setFixedHeight(34)
        self.start_spin.valueChanged.connect(self._on_spin_changed)
        self.end_spin.valueChanged.connect(self._on_spin_changed)
        grid.addWidget(ls, 0, 0)
        grid.addWidget(le, 0, 1)
        grid.addWidget(self.start_spin, 1, 0)
        grid.addWidget(self.end_spin, 1, 1)
        l1.addLayout(grid)

        self.dur_label = kv_label()
        self.dim_label = kv_label()
        self.frame_label = kv_label()
        l1.addWidget(kv_row("片段时长", self.dur_label))
        l1.addWidget(kv_row("输出尺寸", self.dim_label))
        l1.addWidget(kv_row("帧数", self.frame_label))
        pl.addWidget(c1)

        # ---------------- ② 输出设置 ----------------
        c2, l2 = make_card(2, "输出设置")
        fl = QLabel("宽度（像素）")
        fl.setObjectName("FieldLabel")
        l2.addWidget(fl)
        wrow = QHBoxLayout()
        wrow.setSpacing(5)
        self.width_chips = []
        for val in WIDTH_PRESETS:
            b = QPushButton(str(val))
            b.setObjectName("chip")
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setFixedHeight(30)
            b.setMinimumWidth(0)
            b.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            b.clicked.connect(lambda checked=False, v=val: self.on_width_chip(v))
            wrow.addWidget(b, 1)
            self.width_chips.append((val, b))
        self.width_spin = QSpinBox()
        self.width_spin.setRange(32, 1600)
        self.width_spin.setSingleStep(20)
        self.width_spin.setSuffix(" px")
        self.width_spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.width_spin.setFixedHeight(30)
        self.width_spin.setFixedWidth(74)
        self.width_spin.valueChanged.connect(self._on_width_spin)
        self.width_spin.setValue(480)
        wrow.addWidget(self.width_spin)
        l2.addLayout(wrow)

        row2 = QHBoxLayout()
        row2.setSpacing(10)
        ca = QVBoxLayout()
        ca.setSpacing(4)
        fa = QLabel("帧率")
        fa.setObjectName("FieldLabel")
        self.fps_combo = QComboBox()
        self.fps_combo.setFixedHeight(34)
        for v in FPS_CHOICES:
            self.fps_combo.addItem("%d fps" % v, v)
        self.fps_combo.setCurrentIndex(FPS_CHOICES.index(DEFAULT_FPS))
        self.fps_combo.currentIndexChanged.connect(self._on_fps_changed)
        ca.addWidget(fa)
        ca.addWidget(self.fps_combo)
        cb = QVBoxLayout()
        cb.setSpacing(4)
        fb = QLabel("播放")
        fb.setObjectName("FieldLabel")
        cb.addWidget(fb)
        self.loop_chk = QCheckBox("无限循环")
        self.loop_chk.setChecked(True)
        self.loop_chk.setFixedHeight(34)
        self.loop_chk.toggled.connect(self._on_loop_toggled)
        cb.addWidget(self.loop_chk)
        row2.addLayout(ca)
        row2.addLayout(cb)
        l2.addLayout(row2)

        self.dither_chk = QCheckBox("抖动（减少色带，体积更大）")
        self.dither_chk.toggled.connect(self._on_dither_toggled)
        l2.addWidget(self.dither_chk)
        pl.addWidget(c2)

        # ---------------- ③ 生成 ----------------
        c3, l3 = make_card(3, "生成 GIF")
        self.gen_auto_chk = QCheckBox("播放到片段结尾自动生成")
        self.gen_auto_chk.setChecked(True)
        self.gen_auto_chk.toggled.connect(self._on_auto_toggled)
        l3.addWidget(self.gen_auto_chk)

        self.gen_btn = QPushButton("生成 GIF")
        self.gen_btn.setObjectName("primary")
        self.gen_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.gen_btn.setFixedHeight(42)
        self.gen_btn.clicked.connect(self.on_gen_clicked)
        l3.addWidget(self.gen_btn)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(6)
        self.progress.setVisible(False)
        l3.addWidget(self.progress)
        self.prog_label = QLabel("")
        self.prog_label.setObjectName("ProgText")
        self.prog_label.setVisible(False)
        l3.addWidget(self.prog_label)

        # 结果区
        self.result_box = QWidget()
        self.result_box.setVisible(False)
        rl = QVBoxLayout(self.result_box)
        rl.setContentsMargins(0, 4, 0, 0)
        rl.setSpacing(8)
        rt = QLabel("已生成")
        rt.setObjectName("CardTitle")
        rl.addWidget(rt)
        self.result_meta = QLabel("")
        self.result_meta.setObjectName("ResultMeta")
        self.result_meta.setWordWrap(True)
        rl.addWidget(self.result_meta)

        self.result_img = QLabel()
        self.result_img.setObjectName("ResultImg")
        self.result_img.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.result_img.setFixedHeight(150)
        self.result_img.setMinimumWidth(120)
        self.result_img.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        rl.addWidget(self.result_img)

        self.result_path = QLabel("")
        self.result_path.setObjectName("ResultPath")
        self.result_path.setWordWrap(True)
        self.result_path.setTextFormat(Qt.TextFormat.PlainText)
        self.result_path.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.result_path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        rl.addWidget(self.result_path)

        rbtns = QHBoxLayout()
        rbtns.setSpacing(8)
        self.open_dir_btn = QPushButton("打开文件夹")
        self.open_dir_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.open_dir_btn.clicked.connect(self._on_open_dir)
        self.saveas_btn = QPushButton("另存为…")
        self.saveas_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.saveas_btn.clicked.connect(self._on_save_as)
        rbtns.addWidget(self.open_dir_btn, 1)
        rbtns.addWidget(self.saveas_btn, 1)
        rl.addLayout(rbtns)
        l3.addWidget(self.result_box)
        pl.addWidget(c3)

        tips = QLabel("用法①：拖入视频 → 在时间轴上框出片段 → 点 ▶ 预览；播放到片段结尾时会自动生成 GIF 并保存到视频同目录。\n"
                      "用法②：点右上角「框选屏幕」框出屏幕区域，或「捕获窗口」选一个窗口 → 开始录制 → 停止并生成 GIF（默认存到桌面）。\n"
                      "提示：宽度 ≤ 480、时长 ≤ 4 秒时生成最快、体积最小。")
        tips.setObjectName("Tips")
        tips.setWordWrap(True)
        tips.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        pl.addWidget(tips)
        pl.addStretch(1)

    # ---------------------------------------------------------------- helpers
    @property
    def capture_mode(self):
        return self.cap_cfg is not None

    def _set_rec_prop(self, recording):
        self.rec_btn.setProperty("recording", "true" if recording else "false")
        st = self.rec_btn.style()
        if st is not None:
            st.unpolish(self.rec_btn)
            st.polish(self.rec_btn)

    def _refresh_controls(self):
        """按当前模式（视频 / 捕获）以及导出、录制状态统一刷新所有控件。"""
        cap = self.capture_mode
        busy = bool(self.exporting)
        rec = bool(self.cap_recording)
        can_edit = (not busy) and (not rec)

        # 输出设置（两种模式共用）
        out_ok = can_edit and (cap or bool(self.info))
        for wd in (self.width_spin, self.fps_combo, self.loop_chk, self.dither_chk):
            wd.setEnabled(out_ok)
        for _, b in self.width_chips:
            b.setEnabled(out_ok)

        # 顶部按钮
        self.open_btn.setEnabled(can_edit)
        self.region_btn.setEnabled(can_edit)
        self.window_btn.setEnabled(can_edit)

        if cap:
            for wd in (self.play_btn, self.start_spin, self.end_spin, self.gen_auto_chk, self.auto_chk):
                wd.setEnabled(False)
            # 录制中必须保持「停止并生成」可按，只有编码/导出期间才禁用
            self.rec_btn.setEnabled(not busy)
            self.gen_btn.setEnabled(not busy)
            self.cap_exit_btn.setEnabled(not busy)
            self._set_rec_prop(False)
            if busy:
                self.gen_btn.setText("生成中…")
                self.rec_btn.setText("正在生成 GIF…")
            elif rec:
                self.gen_btn.setText("停止并生成 GIF")
                self.rec_btn.setText("■ 停止并生成 GIF")
                self._set_rec_prop(True)
            else:
                self.gen_btn.setText("开始录制")
                self.rec_btn.setText("● 开始录制")
        else:
            flag = bool(self.info) and not busy
            for wd in (self.play_btn, self.gen_btn, self.reset_btn, self.start_spin, self.end_spin):
                wd.setEnabled(flag)
            self.gen_auto_chk.setEnabled(not busy)
            self.auto_chk.setEnabled(not busy)
            self.rec_btn.setEnabled(False)
            self.cap_exit_btn.setEnabled(False)
            self._set_rec_prop(False)
            self.gen_btn.setText("生成中…" if busy else "生成 GIF")

    def _set_busy(self, busy):
        if busy:
            for wd in (self.play_btn, self.gen_btn, self.reset_btn, self.start_spin, self.end_spin,
                       self.width_spin, self.fps_combo, self.loop_chk, self.dither_chk,
                       self.rec_btn, self.region_btn, self.window_btn, self.open_btn,
                       self.cap_exit_btn):
                wd.setEnabled(False)
            for _, b in self.width_chips:
                b.setEnabled(False)
            self.gen_btn.setText("生成中…")
            if self.capture_mode:
                self.rec_btn.setText("正在生成 GIF…")
        else:
            self._refresh_controls()

    def _update_play_icon(self):
        self.play_btn.setText("‖" if self.playing else "▶")

    def _sync_chips(self):
        for val, b in self.width_chips:
            b.setChecked(val == int(self.out_w))

    # ---------------------------------------------------------------- 载入视频
    def _on_open(self):
        if self.exporting or self.cap_recording:
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "选择视频", "",
            "视频文件 (*.mp4 *.mov *.m4v *.webm *.mkv *.avi);;所有文件 (*.*)")
        if path:
            self.load_video(path)

    def load_video(self, path):
        if self.exporting:
            return
        try:
            info = GE.probe(path)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, APP_NAME, "无法打开这个视频：\n%s" % e)
            return
        if self.capture_mode:
            self._exit_capture(silent=True)
        self.close_video()
        cap = cv2.VideoCapture(path)
        if not cap.isOpened():
            QMessageBox.warning(self, APP_NAME, "无法打开这个视频（解码器不可用）")
            return
        self.cap = cap
        self.path = path
        self.info = info
        self.duration = float(info["duration"])
        self._cache_f = -1
        self._cache_img = None
        self._cap_next = -1

        # 默认选区：≤6 秒全选，否则前 4 秒
        self.sel_start = 0.0
        self.sel_end = self.duration if self.duration <= 6.0 else min(4.0, self.duration)
        self.crop = {"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0}
        self.out_w = max(32, min(480, int(info["width"])))
        self.play_pos = self.sel_start
        self.armed = True
        self.playing = False
        self.timer.stop()
        self._update_play_icon()

        self.result = None
        self.result_box.setVisible(False)
        self.progress.setVisible(False)
        self.prog_label.setVisible(False)
        self._release_movie()
        self._written = set()

        # UI 同步
        name = os.path.basename(path)
        self.setWindowTitle("%s — %s" % (APP_NAME, name))
        self.file_chip.setText(name)
        self.file_chip.setToolTip(path)
        self.tot_label.setText("/ " + fmt_time(self.duration))

        self._syncing = True
        self.start_spin.setRange(0.0, self.duration)
        self.end_spin.setRange(0.0, self.duration)
        self.start_spin.setValue(self.sel_start)
        self.end_spin.setValue(self.sel_end)
        self.width_spin.setValue(self.out_w)
        self._syncing = False
        self._sync_chips()

        self._refresh_controls()
        self.build_thumbs()
        self.refresh_info()
        self.seek_to(self.sel_start)
        self.setFocus()
        self.statusBar().showMessage("已载入 %s · %d×%d · %.2f 秒 · %d 帧 @ %.2f fps" % (
            name, info["width"], info["height"], self.duration, info["frames"], info["fps"]), 6000)

    def close_video(self):
        if self.cap is not None:
            try:
                self.cap.release()
            except Exception:
                pass
            self.cap = None
        self.info = None
        self.thumbs = []

    def build_thumbs(self):
        self.thumbs = []
        if not self.info or not self.path:
            return
        try:
            cap = cv2.VideoCapture(self.path)
            if not cap.isOpened():
                return
            n = max(5, min(16, int(self.timeline.width() / 105.0) if self.timeline.width() > 50 else 9))
            dur = self.duration
            fps = self.info["fps"]
            for i in range(n):
                t = (i + 0.5) / n * dur
                f = int(t * fps)
                cap.set(cv2.CAP_PROP_POS_FRAMES, f)
                ok, fr = cap.read()
                if not ok or fr is None:
                    continue
                self.thumbs.append(cover_qimage(fr, 168, 96))
            cap.release()
        except Exception:
            pass
        self.timeline.update()

    # ---------------------------------------------------------------- 帧读取
    def get_frame(self, f):
        """返回第 f 帧的 QImage（顺序读优化 + 缓存）。"""
        if not self.info or self.cap is None:
            return None
        f = int(clamp(f, 0, self.info["frames"] - 1))
        if f == self._cache_f and self._cache_img is not None:
            return self._cache_img
        cap = self.cap
        fr = None
        ok = False
        try:
            if f == self._cap_next:
                ok, fr = cap.read()
            if not ok or fr is None:
                cap.set(cv2.CAP_PROP_POS_FRAMES, f)
                ok, fr = cap.read()
        except Exception:
            ok, fr = False, None
        if not ok or fr is None:
            return self._cache_img
        self._cache_f = f
        self._cap_next = f + 1
        self._cache_img = bgr_to_qimage(fr)
        return self._cache_img

    def _show_frame_at(self, t):
        if not self.info:
            return
        fps = self.info["fps"]
        f = int(round(clamp(t, 0.0, max(0.0, self.duration - 0.001)) * fps))
        img = self.get_frame(f)
        if img is not None:
            self.preview.set_frame(img)
        self.cur_label.setText(fmt_time(t))

    def seek_to(self, t, by_user=False):
        if not self.info:
            return
        t = clamp(float(t), 0.0, max(0.0, self.duration - 0.001))
        self.play_pos = t
        self._show_frame_at(t)
        if by_user:
            self.armed = True
        self.timeline.update()

    # ---------------------------------------------------------------- 选区 / 裁剪
    def set_selection(self, start=None, end=None):
        if not self.info:
            return
        s = self.sel_start if start is None else float(start)
        e = self.sel_end if end is None else float(end)
        mind = max(0.05, 1.0 / float(self.out_fps))
        s = clamp(s, 0.0, self.duration)
        e = clamp(e, 0.0, self.duration)
        if e - s < mind:
            e = min(self.duration, s + mind)
            if e - s < mind:
                s = max(0.0, e - mind)
        self.sel_start, self.sel_end = s, e
        self.armed = True
        self._syncing = True
        self.start_spin.setValue(self.sel_start)
        self.end_spin.setValue(self.sel_end)
        self._syncing = False
        self.refresh_info()
        self.timeline.update()

    def _on_spin_changed(self, _v):
        if self._syncing or not self.info:
            return
        self.set_selection(start=self.start_spin.value(), end=self.end_spin.value())

    def set_crop(self, c):
        if not self.info or self.capture_mode:
            return
        self.crop = {"x": clamp01(c["x"]), "y": clamp01(c["y"]),
                     "w": clamp(c["w"], 0.04, 1.0), "h": clamp(c["h"], 0.04, 1.0)}
        # 保证不越界
        if self.crop["x"] + self.crop["w"] > 1.0:
            self.crop["x"] = 1.0 - self.crop["w"]
        if self.crop["y"] + self.crop["h"] > 1.0:
            self.crop["y"] = 1.0 - self.crop["h"]
        self.armed = True
        self.preview.update()
        self.refresh_info()

    def reset_crop(self):
        if not self.info or self.exporting or self.capture_mode:
            return
        self.set_crop({"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0})

    # ---------------------------------------------------------------- 输出设置
    def out_dims(self):
        if not self.info:
            return 0, 0, False
        cw = self.info["width"] * self.crop["w"]
        ch = self.info["height"] * self.crop["h"]
        req = int(self.out_w) or 480
        w = max(2, min(req, int(round(cw))))
        h = max(2, int(round(w * ch / max(1.0, cw))))
        return w, h, (w < req)

    def refresh_info(self):
        if self.capture_mode:
            cfg = self.cap_cfg
            sw = max(1, int(cfg["width"]))
            sh = max(1, int(cfg["height"]))
            req = int(self.out_w) or 480
            w = max(2, min(req, sw))
            h = min(4096, max(2, int(round(w * sh / float(sw)))))
            self.dim_label.setText("%d × %d%s" % (w, h, "（受源宽度限制）" if w < req else ""))
            if self.cap_recording or self.cap_elapsed > 0:
                self.dur_label.setText("%.2f s" % self.cap_elapsed)
                self.frame_label.setText("%d 帧" % self.cap_count)
            else:
                self.dur_label.setText("–")
                self.frame_label.setText("0 帧")
            self.seg_label.setText("捕获中" if self.cap_recording else "捕获模式")
            self.timeline.update()
            return
        if self.info:
            dur = max(0.0, self.sel_end - self.sel_start)
            self.dur_label.setText("%.2f s" % dur)
            w, h, clamped = self.out_dims()
            self.dim_label.setText("%d × %d%s" % (w, h, "（受裁剪宽度限制）" if clamped else ""))
            self.frame_label.setText("%d 帧" % max(1, int(round(dur * self.out_fps))))
            self.seg_label.setText("片段 %.2f – %.2f s" % (self.sel_start, self.sel_end))
        else:
            self.dur_label.setText("–")
            self.dim_label.setText("–")
            self.frame_label.setText("–")
            self.seg_label.setText("片段 –")
        self.timeline.update()

    def on_width_chip(self, val):
        if (not self.info and not self.capture_mode) or self.exporting or self.cap_recording:
            return
        self.out_w = int(val)
        self._syncing = True
        self.width_spin.setValue(self.out_w)
        self._syncing = False
        self._sync_chips()
        self.armed = True
        self.refresh_info()

    def _on_width_spin(self, v):
        if self._syncing or (not self.info and not self.capture_mode) or self.cap_recording:
            return
        self.out_w = int(v)
        self._sync_chips()
        self.armed = True
        self.refresh_info()

    def _on_fps_changed(self, _i):
        if not self.info and not self.capture_mode:
            return
        self.out_fps = int(self.fps_combo.currentData() or DEFAULT_FPS)
        if self.info and not self.capture_mode and self.sel_end - self.sel_start < 1.0 / self.out_fps:
            self.set_selection(start=self.sel_start, end=min(self.duration, self.sel_start + max(0.05, 1.0 / self.out_fps)))
        self.armed = True
        self.refresh_info()

    def _on_loop_toggled(self, v):
        self.loop = bool(v)
        self.armed = True

    def _on_dither_toggled(self, v):
        self.dither = bool(v)
        self.armed = True

    def _on_auto_toggled(self, v):
        self.auto_gen = bool(v)
        self.armed = True
        self.auto_chk.blockSignals(True)
        self.gen_auto_chk.blockSignals(True)
        self.auto_chk.setChecked(self.auto_gen)
        self.gen_auto_chk.setChecked(self.auto_gen)
        self.auto_chk.blockSignals(False)
        self.gen_auto_chk.blockSignals(False)

    # ---------------------------------------------------------------- 播放
    def toggle_play(self):
        if self.capture_mode:
            return
        if self.playing:
            self.stop_play()
        else:
            self.start_play(True)

    def start_play(self, rearm=True):
        if not self.info or self.exporting or self.capture_mode:
            return
        if rearm:
            self.armed = True
        if self.play_pos < self.sel_start - 0.02 or self.play_pos >= self.sel_end - 0.02:
            self.play_pos = self.sel_start
        self.playing = True
        self._last_tick = time.perf_counter()
        self.timer.start()
        self._update_play_icon()
        self._show_frame_at(self.play_pos)
        self.timeline.update()

    def stop_play(self):
        self.playing = False
        self.timer.stop()
        self._update_play_icon()

    def _tick(self):
        if not self.info or self.exporting:
            return
        if not self.playing:
            self.timer.stop()
            return
        now = time.perf_counter()
        dt = now - self._last_tick
        self._last_tick = now
        if dt <= 0:
            return
        if dt > 0.25:
            dt = 0.25
        pos = self.play_pos + dt
        if pos >= self.sel_end - 0.001:
            self.play_pos = self.sel_start
            self._show_frame_at(self.play_pos)
            self.timeline.update()
            self._on_reach_end()
            return
        self.play_pos = pos
        self._show_frame_at(pos)
        self.timeline.update()

    def _on_reach_end(self):
        """播放到达选区结尾：回绕；若自动生成开启且已 armed，则触发导出。"""
        if not self.info:
            return
        self.play_pos = self.sel_start
        if self.auto_gen and self.armed and not self.exporting:
            self.armed = False
            self._export_was_playing = True
            self.start_export(auto=True)
        else:
            self._show_frame_at(self.play_pos)

    # ---------------------------------------------------------------- 导出
    def on_gen_clicked(self):
        if self.capture_mode:
            # 捕获模式下右侧主按钮就是「开始录制 / 停止并生成 GIF」
            self.toggle_record()
            return
        if not self.info or self.exporting:
            return
        self.armed = False
        was_playing = self.playing
        self._export_was_playing = was_playing
        self.start_export(auto=False)

    def start_export(self, auto=False):
        if not self.info or self.exporting:
            return
        self.exporting = True
        self._export_auto = auto
        self.stop_play()
        self._set_busy(True)
        self._release_movie()  # 释放结果预览对旧 GIF 的文件占用，便于覆盖同名文件
        self.progress.setValue(0)
        self.progress.setVisible(True)
        self.prog_label.setText("准备中…")
        self.prog_label.setVisible(True)

        reuse = set(self._written)
        out_path = GE.default_out_path(self.path, self.sel_start, reuse=reuse)
        params = dict(
            path=self.path,
            start=self.sel_start,
            end=self.sel_end,
            out_w=int(self.out_w),
            out_fps=float(self.out_fps),
            crop=dict(self.crop),
            loop=bool(self.loop),
            dither=bool(self.dither),
            out_path=out_path,
            info=self.info,
        )
        worker = ExportWorker(params, self)
        worker.progress.connect(self._on_export_progress)
        worker.done.connect(self._on_export_done)
        worker.failed.connect(self._on_export_failed)
        self._worker = worker
        worker.start()

    def _on_export_progress(self, frac, text):
        self.progress.setValue(int(clamp(frac, 0.0, 1.0) * 100))
        self.prog_label.setText(text)

    def _on_export_done(self, res):
        self.exporting = False
        self._written.add(os.path.abspath(res["path"]))
        self._set_busy(False)
        self.progress.setValue(100)
        self.prog_label.setText("完成 · %s" % fmt_bytes(res["size"]))
        self.show_result(res)
        QTimer.singleShot(900, self._hide_progress)
        self.statusBar().showMessage("GIF 已生成 · %s · %d×%d · %d 帧 · 已保存到 %s" % (
            fmt_bytes(res["size"]), res["width"], res["height"], res["frames"], res["path"]), 8000)
        if self.capture_mode:
            self._export_was_playing = False
            if self._float_mode:
                self._float_result = res
            self._start_live()
            return
        if self._export_was_playing and self.info:
            self._export_was_playing = False
            self.play_pos = self.sel_start
            self.start_play(False)

    def _on_export_failed(self, msg):
        self.exporting = False
        self._set_busy(False)
        self._hide_progress()
        self.statusBar().showMessage("生成失败：%s" % msg, 8000)
        QMessageBox.warning(self, APP_NAME, "生成失败：\n%s" % msg)
        if self.capture_mode:
            self._export_was_playing = False
            self._start_live()
            return
        if self._export_was_playing and self.info:
            self._export_was_playing = False
            self.start_play(False)

    def _hide_progress(self):
        if not self.exporting:
            self.progress.setVisible(False)
            self.prog_label.setVisible(False)

    def _release_movie(self):
        """停止结果预览动画并断开 QLabel；预览用内存缓冲，不占用文件句柄。"""
        mv = self._movie
        if mv is None:
            return
        self._movie = None
        try:
            pm = mv.currentPixmap()
            mv.stop()
        except Exception:
            pm = None
        try:
            self.result_img.setMovie(None)
        except Exception:
            try:
                self.result_img.clear()
            except Exception:
                pass
        if pm is not None and not pm.isNull():
            try:
                self.result_img.setPixmap(pm)
            except Exception:
                pass
        try:
            mv.deleteLater()
        except Exception:
            pass
        self._movie_buf = None

    def show_result(self, res):
        self.result = res
        self.result_box.setVisible(True)
        path = res["path"]
        self._release_movie()
        try:
            # 把 GIF 字节读进内存再交给 QMovie（QBuffer），避免占用文件句柄
            with open(path, "rb") as fh:
                raw = fh.read()
            data = QByteArray(raw)
            buf = QBuffer()
            buf.setData(data)
            buf.open(QIODevice.OpenModeFlag.ReadOnly)
            mv = QMovie()
            mv.setFormat(QByteArray(b"gif"))
            mv.setDevice(buf)
            mv.setCacheMode(QMovie.CacheMode.CacheAll)
            w, h = int(res["width"]), int(res["height"])
            avail_w = 296
            avail_h = 150
            k = min(1.0, avail_w / float(max(1, w)), avail_h / float(max(1, h)))
            sw, sh = max(1, int(round(w * k))), max(1, int(round(h * k)))
            mv.setScaledSize(QSize(sw, sh))
            self._movie_buf = buf
            self._movie = mv
            self.result_img.setMovie(mv)
            mv.start()
        except Exception:
            pass
        self.result_meta.setText("%d × %d · %d 帧 · %s · %.1f s" % (
            res["width"], res["height"], res["frames"], fmt_bytes(res["size"]), res["elapsed"]))
        self.result_path.setText(path)
        QTimer.singleShot(80, lambda: self._panel_scroll.ensureWidgetVisible(self.result_box, 0, 14))

    def _on_open_dir(self):
        if not self.result:
            return
        try:
            os.startfile(os.path.dirname(os.path.abspath(self.result["path"])))
        except Exception as e:  # noqa: BLE001
            self.statusBar().showMessage("无法打开文件夹：%s" % e, 4000)

    def _on_save_as(self):
        if not self.result:
            return
        cur = self.result["path"]
        suggested = os.path.basename(cur)
        dst, _ = QFileDialog.getSaveFileName(self, "另存为", os.path.join(os.path.dirname(cur), suggested),
                                             "GIF 图片 (*.gif)")
        if not dst:
            return
        if not dst.lower().endswith(".gif"):
            dst += ".gif"
        try:
            if os.path.abspath(dst) != os.path.abspath(cur):
                GE.save_copy(cur, dst)
            self.statusBar().showMessage("已另存为 %s" % dst, 5000)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, APP_NAME, "保存失败：\n%s" % e)

    # ---------------------------------------------------------------- 捕获模式
    def _shrink_for_preview(self, frame, max_w=1280):
        h, w = frame.shape[:2]
        if w <= max_w:
            return frame
        nh = max(2, int(round(max_w * h / float(w))))
        return cv2.resize(frame, (max_w, nh), interpolation=cv2.INTER_AREA)

    def _on_pick_region(self):
        if self.exporting or self.cap_recording:
            return
        # 先隐藏本窗口，避免把软件自身截进选区
        self.hide()
        QApplication.processEvents()
        time.sleep(0.12)
        QApplication.processEvents()
        overlay = None
        rc = 0
        err = ""
        try:
            overlay = RegionOverlay()
            rc = overlay.exec()
        except Exception as e:  # noqa: BLE001
            err = str(e) or e.__class__.__name__
        ok_sel = bool(rc) and overlay is not None and overlay.result_rect is not None and not err
        if not ok_sel:
            # 取消或失败：恢复主窗口
            self.show()
            self.raise_()
            self.activateWindow()
            self.setFocus()
            if err:
                QMessageBox.warning(self, APP_NAME, "无法框选屏幕：\n%s" % err)
            return
        r = overlay.result_rect
        dpr = float(overlay.dpr or 1.0)
        x = int(round(r.x() * dpr))
        y = int(round(r.y() * dpr))
        w = max(8, int(round(r.width() * dpr)))
        h = max(8, int(round(r.height() * dpr)))
        # 区域捕获使用浮动控制条：主窗口隐藏，避免自身挡住要录制的区域
        self._enter_capture({
            "kind": "region", "rect": (x, y, w, h), "width": w, "height": h, "dpr": dpr,
            "title": "屏幕区域 %d×%d" % (w, h),
            "grab": lambda: CAP.grab_region(x, y, w, h),
        }, floating=True)

    def _on_pick_window(self):
        if self.exporting or self.cap_recording:
            return
        dlg = WindowPickerDialog(self)
        if not dlg.exec():
            return
        sel = dlg.selected()
        client_only = bool(dlg.client_only())
        if not sel:
            return
        hwnd = int(sel["hwnd"])
        try:
            probe = CAP.grab_window(hwnd, client_only)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, APP_NAME, "无法捕获这个窗口：\n%s" % e)
            return
        h, w = probe.shape[:2]
        self._enter_capture({
            "kind": "window", "hwnd": hwnd, "client_only": client_only,
            "title": sel["title"], "width": int(w), "height": int(h),
            "grab": lambda hwnd=hwnd, co=client_only: CAP.grab_window(hwnd, co),
        })

    def _enter_capture(self, cfg, floating=False):
        if self.exporting or self.cap_recording:
            return
        if self.playing:
            self.stop_play()
        self._stop_live()
        self._close_float_bar()
        self.cap_cfg = cfg
        self.cap_recording = False
        self.cap_elapsed = 0.0
        self.cap_count = 0
        self._cap_error = ""
        self._live_fail = 0
        self._cap_info_text = ""
        self._cap_worker = None
        self._float_result = None
        self._float_mode = bool(floating and cfg["kind"] == "region")
        self.video_ctl.setVisible(False)
        self.cap_ctl.setVisible(True)
        self.preview.clear_frame()
        self.rec_time.setText("00:00.00")
        self.rec_frames.setText("0 帧")
        if cfg["kind"] == "region":
            x, y, w, h = cfg["rect"]
            info = "屏幕区域  %d × %d  ·  起点 (%d, %d)  ·  只录制框内画面" % (w, h, x, y)
            chip = "屏幕区域 %d×%d" % (w, h)
            self.setWindowTitle("%s — 捕获屏幕区域 %d×%d" % (APP_NAME, w, h))
        else:
            t = cfg["title"]
            short = t if len(t) <= 30 else t[:29] + "…"
            info = "窗口  %s  ·  %d × %d  ·  %s" % (
                short, cfg["width"], cfg["height"], "仅内容区" if cfg["client_only"] else "整个窗口")
            chip = "窗口 " + (t if len(t) <= 12 else t[:11] + "…")
            self.setWindowTitle("%s — 捕获窗口 %s" % (APP_NAME, short))
        self.cap_info.setText(info)
        self.cap_info.setToolTip(info)
        self._cap_info_text = info
        self.file_chip.setText(chip)
        self.file_chip.setToolTip(info)
        self.refresh_info()
        self._refresh_controls()
        if self._float_mode:
            # 隐藏主窗口 + 显示浮动控制条，防止主窗口挡住被录区域
            self.hide()
            self._show_float_bar(cfg)
        self._start_live()
        self.statusBar().showMessage("捕获模式 · %s · 实时预览中，点「开始录制」或按空格开始" % (
            "屏幕区域" if cfg["kind"] == "region" else "窗口"), 6000)
        if not self._float_mode:
            self.setFocus()

    def _show_float_bar(self, cfg):
        self._close_float_bar()
        try:
            bar = CaptureFloatBar(self, cfg, float(cfg.get("dpr") or 1.0))
            self._float_bar = bar
            bar.show()
            self._register_hotkey()
        except Exception as e:  # noqa: BLE001
            # 浮动条创建失败则回退到窗口内控制条
            self._float_bar = None
            self._float_mode = False
            self.show()
            self.raise_()
            self.statusBar().showMessage("浮动控制条创建失败，已切回窗口内控制：%s" % e, 5000)

    def _close_float_bar(self):
        self._unregister_hotkey()
        bar = self._float_bar
        self._float_bar = None
        if bar is not None:
            try:
                bar.close_bar()
                bar.deleteLater()
            except Exception:
                pass

    def _register_hotkey(self):
        if self._hotkey_on:
            return
        try:
            if ctypes.windll.user32.RegisterHotKey(None, HOTKEY_F9_ID, 0, VK_F9):
                self._hotkey_on = True
        except Exception:
            pass

    def _unregister_hotkey(self):
        if not self._hotkey_on:
            return
        try:
            ctypes.windll.user32.UnregisterHotKey(None, HOTKEY_F9_ID)
        except Exception:
            pass
        self._hotkey_on = False

    def _on_hotkey_f9(self):
        if self.capture_mode and self._float_mode and not self.exporting:
            self.toggle_record()

    def _on_float_exit(self):
        if not self.capture_mode or not self._float_mode:
            return
        if self.exporting:
            return
        self._exit_capture()

    def _on_exit_capture_clicked(self):
        if self.exporting:
            return
        self._exit_capture()

    def _exit_capture(self, silent=False):
        if not self.capture_mode:
            return
        was_float = self._float_mode
        self._stop_live()
        self._close_float_bar()
        self._float_mode = False
        self._float_result = None
        w = self._cap_worker
        self._cap_worker = None
        self.cap_recording = False
        if w is not None:
            w.stop()
            try:
                w.wait(2500)
            except Exception:
                pass
        self.cap_cfg = None
        self.cap_elapsed = 0.0
        self.cap_count = 0
        self._cap_error = ""
        self._live_fail = 0
        self._cap_info_text = ""
        self.cap_ctl.setVisible(False)
        self.video_ctl.setVisible(True)
        self.rec_time.setText("00:00.00")
        self.rec_frames.setText("0 帧")
        if self.info:
            self.setWindowTitle("%s — %s" % (APP_NAME, os.path.basename(self.path)))
            self.file_chip.setText(os.path.basename(self.path))
            self.file_chip.setToolTip(self.path)
            self._show_frame_at(self.play_pos)
        else:
            self.setWindowTitle(APP_NAME)
            self.file_chip.setText("未选择视频")
            self.file_chip.setToolTip("")
            self.preview.clear_frame()
        self.refresh_info()
        self._refresh_controls()
        if was_float or not self.isVisible():
            self.show()
            self.raise_()
            self.activateWindow()
        if not silent:
            self.statusBar().showMessage("已退出捕获模式", 3000)
        self.setFocus()

    # ---- 实时预览 ----
    def _start_live(self):
        if not self.capture_mode or self.exporting or self.cap_recording:
            return
        self._live_fail = 0
        self._live_timer.setInterval(66)
        if not self._live_timer.isActive():
            self._live_timer.start()

    def _stop_live(self):
        self._live_timer.stop()

    def _on_live_tick(self):
        if not self.capture_mode or self.exporting or self.cap_recording:
            self._live_timer.stop()
            return
        try:
            fr = self.cap_cfg["grab"]()
        except Exception as e:  # noqa: BLE001
            self._live_fail += 1
            msg = str(e) or e.__class__.__name__
            self.cap_info.setText("预览中断：%s" % msg)
            self.statusBar().showMessage("预览中断：%s" % msg, 3000)
            if self._live_fail >= 3:
                # 放慢重试，窗口恢复 / 取消最小化后可自动接上
                self._live_timer.setInterval(500)
            return
        if self._live_fail:
            self._live_fail = 0
            self._live_timer.setInterval(66)
            self.cap_info.setText(self._cap_info_text or self.cap_info.text())
        self.preview.set_frame(bgr_to_qimage(self._shrink_for_preview(fr)))

    # ---- 录制 ----
    def toggle_record(self):
        if not self.capture_mode or self.exporting:
            return
        if self.cap_recording:
            self._stop_recording()
        else:
            self._start_recording()

    def _start_recording(self):
        if not self.capture_mode or self.exporting or self.cap_recording:
            return
        self._stop_live()
        self._cap_error = ""
        self.cap_elapsed = 0.0
        self.cap_count = 0
        fps = max(1, int(self.out_fps))
        max_frames = max(2, int(round(fps * float(self.CAP_MAX_SECONDS))))
        prep = capture_prep(self.out_w)
        worker = CaptureWorker(self.cap_cfg["grab"], fps, max_frames, prep, self)
        worker.frame.connect(self._on_cap_frame)
        worker.failed.connect(self._on_cap_failed)
        worker.finished.connect(self._on_cap_finished)
        self._cap_worker = worker
        self.cap_recording = True
        self.rec_time.setText("00:00.00")
        self.rec_frames.setText("0 帧")
        self.refresh_info()
        self._refresh_controls()
        worker.start()
        self.statusBar().showMessage("正在录制… 再点一次「停止并生成 GIF」（或按空格）结束", 5000)

    def _on_cap_frame(self, idx, frame, elapsed):
        if self.sender() is not self._cap_worker:
            return
        self.cap_elapsed = float(elapsed)
        self.cap_count = int(idx) + 1
        self.preview.set_frame(bgr_to_qimage(frame))
        self.rec_time.setText(fmt_time(self.cap_elapsed))
        self.rec_frames.setText("%d 帧" % self.cap_count)
        self.dur_label.setText("%.2f s" % self.cap_elapsed)
        self.frame_label.setText("%d 帧" % self.cap_count)

    def _on_cap_failed(self, msg):
        if self.sender() is not self._cap_worker:
            return
        self._cap_error = str(msg)

    def _on_cap_finished(self):
        if self.sender() is not self._cap_worker:
            return
        # 录满上限 / 捕获出错（窗口被关闭、最小化等）：线程自行结束，这里收尾编码已有帧
        self._stop_recording()

    def _stop_recording(self):
        w = self._cap_worker
        if w is None:
            return
        self._cap_worker = None
        self.cap_recording = False
        w.stop()
        if not w.wait(5000):
            try:
                w.terminate()
                w.wait(500)
            except Exception:
                pass
        frames = list(w.frames)
        times = list(w.times)
        hit_limit = bool(getattr(w, "hit_limit", False))
        err = self._cap_error or getattr(w, "error", "") or ""
        self._cap_error = ""
        self.cap_count = len(frames)
        if len(times) >= 2:
            self.cap_elapsed = max(0.0, float(times[-1] - times[0]))
        elif len(times) == 1:
            self.cap_elapsed = 1.0 / float(max(1, int(self.out_fps)))
        self.rec_time.setText(fmt_time(self.cap_elapsed))
        self.rec_frames.setText("%d 帧" % len(frames))
        self.refresh_info()
        if not frames:
            self._refresh_controls()
            self._start_live()
            if err:
                QMessageBox.warning(self, APP_NAME, "捕获失败：\n%s" % err)
            return
        # 用真实抓帧间隔编码，播放速度与原画面一致
        self._begin_encode_frames(frames, times)
        if hit_limit:
            self.statusBar().showMessage("已录满 %d 秒上限，自动停止并生成 GIF（%d 帧）" % (
                int(self.CAP_MAX_SECONDS), len(frames)), 6000)
        if err:
            QMessageBox.warning(self, APP_NAME, "捕获被中断：\n%s\n\n已录制的前 %d 帧会继续生成 GIF。" % (err, len(frames)))

    def _begin_encode_frames(self, frames, times):
        cfg = self.cap_cfg
        if cfg is None:
            return
        self.exporting = True
        self._export_was_playing = False
        self._set_busy(True)
        self._release_movie()
        self.progress.setValue(0)
        self.progress.setVisible(True)
        self.prog_label.setText("准备编码…")
        self.prog_label.setVisible(True)
        if cfg["kind"] == "region":
            label = "区域"
        else:
            label = "窗口-" + (cfg.get("title") or "")
        out_path = GE.default_capture_path(label)
        params = dict(
            out_path=out_path,
            out_w=int(self.out_w),
            out_fps=float(self.out_fps),
            loop=bool(self.loop),
            dither=bool(self.dither),
        )
        worker = FrameEncodeWorker(frames, times, params, self)
        worker.progress.connect(self._on_export_progress)
        worker.done.connect(self._on_export_done)
        worker.failed.connect(self._on_export_failed)
        self._worker = worker
        worker.start()

    # ---------------------------------------------------------------- 事件
    def dragEnterEvent(self, ev):
        if self.exporting or self.cap_recording:
            ev.ignore()
            return
        md = ev.mimeData()
        if md.hasUrls():
            for u in md.urls():
                if u.isLocalFile():
                    ext = os.path.splitext(u.toLocalFile())[1].lower()
                    if ext in (".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi", ".wmv", ".flv", ".ts", ".mpg", ".mpeg"):
                        ev.acceptProposedAction()
                        return
        ev.ignore()

    def dropEvent(self, ev):
        if self.exporting or self.cap_recording:
            ev.ignore()
            return
        md = ev.mimeData()
        if md.hasUrls():
            for u in md.urls():
                if u.isLocalFile():
                    self.load_video(u.toLocalFile())
                    ev.acceptProposedAction()
                    return
        ev.ignore()

    def keyPressEvent(self, ev: QKeyEvent):
        if ev.key() == Qt.Key.Key_Space:
            fw = QApplication.focusWidget()
            if not isinstance(fw, (QLineEdit, QAbstractSpinBox, QComboBox)):
                if self.capture_mode:
                    self.toggle_record()
                else:
                    self.toggle_play()
                ev.accept()
                return
        if ev.key() == Qt.Key.Key_Escape and self.capture_mode and not self.exporting:
            self._exit_capture()
            ev.accept()
            return
        super().keyPressEvent(ev)

    def closeEvent(self, ev):
        self.timer.stop()
        self._live_timer.stop()
        self._close_float_bar()
        w = self._cap_worker
        self._cap_worker = None
        self.cap_recording = False
        if w is not None:
            w.stop()
            try:
                w.wait(2500)
            except Exception:
                pass
        if self._movie is not None:
            try:
                self._movie.stop()
            except Exception:
                pass
        if self._worker is not None and self._worker.isRunning():
            self._worker.wait(6000)
        self.close_video()
        super().closeEvent(ev)


# ==========================================================================
# 辅助：卡片 / 键值行
# ==========================================================================
def make_card(num, title):
    f = QFrame()
    f.setObjectName("Card")
    lay = QVBoxLayout(f)
    lay.setContentsMargins(14, 12, 14, 13)
    lay.setSpacing(9)
    head = QHBoxLayout()
    head.setSpacing(8)
    badge = QLabel(str(num))
    badge.setObjectName("Badge")
    badge.setFixedSize(20, 20)
    badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
    tl = QLabel(title)
    tl.setObjectName("CardTitle")
    head.addWidget(badge)
    head.addWidget(tl)
    head.addStretch(1)
    lay.addLayout(head)
    return f, lay


def kv_label():
    lab = QLabel("–")
    lab.setObjectName("KvVal")
    lab.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    return lab


def kv_row(key, val_label):
    w = QWidget()
    h = QHBoxLayout(w)
    h.setContentsMargins(0, 0, 0, 0)
    h.setSpacing(6)
    k = QLabel(key)
    k.setObjectName("KvKey")
    h.addWidget(k)
    h.addStretch(1)
    h.addWidget(val_label)
    return w


# ==========================================================================
def main():
    # 高 DPI 适配（Qt6 默认开启）
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setWindowIcon(make_app_icon())
    f = QFont("Microsoft YaHei UI")
    f.setPixelSize(13)
    app.setFont(f)
    win = Studio()
    win.show()
    # 支持命令行传参：直接打开某个视频
    if len(sys.argv) > 1 and os.path.isfile(sys.argv[1]):
        QTimer.singleShot(120, lambda: win.load_video(sys.argv[1]))
    sys.exit(app.exec())


if __name__ == "__main__":
    main()

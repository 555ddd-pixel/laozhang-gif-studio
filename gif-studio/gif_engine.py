# -*- coding: utf-8 -*-
"""
gif_engine.py — 老张的GIF工坊核心引擎
OpenCV 解码视频帧 + 全局调色板量化（Pillow MEDIANCUT）+ GIF89a 动画编码（Pillow）
不依赖 GUI，可单独在命令行下测试。
"""
from __future__ import annotations

import os
import time
import math
import shutil
from datetime import datetime

import cv2
import numpy as np
from PIL import Image

# 允许处理较大帧
Image.MAX_IMAGE_PIXELS = None

__all__ = ["probe", "plan_frames", "export_gif", "encode_frames", "default_out_path",
           "default_capture_path", "unique_path", "save_copy", "frame_delays_ms",
           "frame_delays_from_times"]


# --------------------------------------------------------------------------
# 探测视频信息
# --------------------------------------------------------------------------
def probe(path: str) -> dict:
    """读取视频参数：fps / 帧数 / 宽高 / 时长（秒）。"""
    if not os.path.isfile(path):
        raise RuntimeError("文件不存在：%s" % path)
    cap = cv2.VideoCapture(path)
    if not cap.isOpened():
        raise RuntimeError("无法打开视频（格式不被支持或文件损坏）")
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
    try:
        n = int(round(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0))
    except Exception:
        n = 0
    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)

    # 有些容器（webm 等）帧数/尺寸不可靠 —— 逐帧回退统计
    if n <= 0 or w <= 0 or h <= 0:
        n = 0
        w2, h2 = w, h
        while True:
            ok, fr = cap.read()
            if not ok or fr is None:
                break
            n += 1
            if w2 <= 0 or h2 <= 0:
                h2, w2 = fr.shape[:2]
        w, h = w2, h2

    cap.release()
    if n <= 0 or w <= 0 or h <= 0:
        raise RuntimeError("无法读取视频信息（帧数为 0）")
    if not (1.0 <= fps <= 240.0):
        fps = 30.0
    return {
        "path": path,
        "fps": float(fps),
        "frames": int(n),
        "width": int(w),
        "height": int(h),
        "duration": float(n) / float(fps),
    }


# --------------------------------------------------------------------------
# 帧计划：把输出时间点映射到源视频帧号（非递减，允许重复）
# --------------------------------------------------------------------------
def plan_frames(src_fps: float, src_frames: int, start: float, end: float, out_fps: float):
    dur = max(0.02, float(end) - float(start))
    total = max(1, int(round(dur * float(out_fps))))
    last = max(0, int(src_frames) - 1)
    idxs = []
    for i in range(total):
        t = float(start) + i / float(out_fps)
        f = int(round(t * float(src_fps)))
        if f < 0:
            f = 0
        elif f > last:
            f = last
        idxs.append(f)
    # 保证非递减（起点浮动/取整可能造成小幅回退）
    for i in range(1, len(idxs)):
        if idxs[i] < idxs[i - 1]:
            idxs[i] = idxs[i - 1]
    return idxs, total


def frame_delays_ms(total: int, out_fps: float):
    """按 10ms 累积取整分配延时（保证总时长精确，GIF 以 1/100 秒为单位）。"""
    acc = 0
    delays = []
    for i in range(total):
        nxt = int(round((i + 1) * 100.0 / float(out_fps)))
        d = nxt - acc
        acc = nxt
        if d < 2:
            d = 2
        delays.append(d * 10)
    return delays


def frame_delays_from_times(times, out_fps: float):
    """按真实抓帧时间戳分配延时（10ms 取整、每帧至少 20ms），末帧用 1/fps 的标称延时。"""
    n = len(times)
    if n == 0:
        return []
    nominal = int(round(1000.0 / max(1.0, float(out_fps)) / 10.0)) * 10
    if nominal < 20:
        nominal = 20
    delays = []
    for i in range(n - 1):
        dt = max(0.0, float(times[i + 1]) - float(times[i]))
        d = int(round(dt * 100.0)) * 10
        if d < 20:
            d = 20
        elif d > 60000:
            d = 60000
        delays.append(d)
    delays.append(nominal)
    return delays


def _write_gif(frames, delays, loop: bool, out_path: str) -> str:
    """把已量化的 PIL 帧写成动图 GIF：先写 .part 再原子替换，被占用时自动换名。"""
    out_dir = os.path.dirname(os.path.abspath(out_path))
    if out_dir and not os.path.isdir(out_dir):
        os.makedirs(out_dir, exist_ok=True)
    total = len(frames)
    save_kw = dict(
        format="GIF",
        save_all=True,
        append_images=frames[1:],
        duration=delays if total > 1 else delays[0],
        optimize=False,
        disposal=1,
    )
    if loop:
        save_kw["loop"] = 0
    tmp_path = out_path + ".part"
    try:
        frames[0].save(tmp_path, **save_kw)
        try:
            os.replace(tmp_path, out_path)
        except PermissionError:
            # 目标文件被其他程序（例如预览器）占用：换一个不冲突的文件名
            out_path = unique_path(out_path)
            os.replace(tmp_path, out_path)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except Exception:
            pass
        raise
    return out_path


# --------------------------------------------------------------------------
# 顺序扫描：按目标帧号列表读取，回调 on_frame(slot, frame)
# --------------------------------------------------------------------------
def _scan(cap, indices, on_frame, should_stop=None):
    n = len(indices)
    if n == 0:
        return 0
    slot = 0
    cur = int(indices[0])
    cap.set(cv2.CAP_PROP_POS_FRAMES, cur)
    while slot < n:
        if should_stop is not None and should_stop():
            break
        ok, frame = cap.read()
        if not ok or frame is None:
            break
        while slot < n and int(indices[slot]) == cur:
            on_frame(slot, frame)
            slot += 1
        cur += 1
    return slot


# --------------------------------------------------------------------------
# 导出 GIF
# --------------------------------------------------------------------------
def export_gif(
    path: str,
    start: float,
    end: float,
    out_w: int,
    out_fps: float,
    crop: dict | None = None,
    loop: bool = True,
    dither: bool = False,
    out_path: str | None = None,
    info: dict | None = None,
    progress=None,
):
    """
    从视频 [start, end) 导出循环 GIF。
      crop: {'x','y','w','h'} 归一化裁剪区域（0..1），None 表示全画面
      out_w: 输出宽度（像素），不会放大超过裁剪区域宽度
      progress: progress(frac: float(0..1), text: str)
    返回 dict: path / size / width / height / frames / duration_ms / elapsed / saved_path
    """
    t0 = time.time()

    def report(frac, text):
        if progress is not None:
            try:
                progress(max(0.0, min(1.0, float(frac))), str(text))
            except Exception:
                pass

    if info is None:
        info = probe(path)
    src_fps = info["fps"]
    src_frames = info["frames"]
    W, H = info["width"], info["height"]

    start = max(0.0, float(start))
    end = min(max(0.0, float(end)), float(src_frames) / src_fps)
    if end - start < 0.02:
        raise RuntimeError("片段太短（至少 0.05 秒）")

    indices, total = plan_frames(src_fps, src_frames, start, end, out_fps)

    # ---- 裁剪与输出尺寸 ----
    if crop is None:
        crop = {"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0}
    cx = max(0.0, min(0.999, float(crop["x"])))
    cy = max(0.0, min(0.999, float(crop["y"])))
    cw = max(0.01, min(1.0 - cx, float(crop["w"])))
    ch = max(0.01, min(1.0 - cy, float(crop["h"])))
    x0 = int(round(cx * W))
    y0 = int(round(cy * H))
    cw_px = max(2, int(round(cw * W)))
    ch_px = max(2, int(round(ch * H)))
    if x0 + cw_px > W:
        x0 = max(0, W - cw_px)
    if y0 + ch_px > H:
        y0 = max(0, H - ch_px)

    req_w = int(out_w)
    out_w = int(max(8, min(req_w, cw_px)))
    out_h = int(max(2, round(out_w * ch_px / float(cw_px))))
    if out_h > 4096:
        out_h = 4096

    if out_path is None:
        out_path = default_out_path(path, start)

    cap = cv2.VideoCapture(path)
    if not cap.isOpened():
        raise RuntimeError("无法打开视频（格式不被支持或文件损坏）")

    try:
        # ---- 1) 采样帧 → 全局调色板 ----
        report(0.02, "正在分析色彩…")
        step = max(1, total // 16)
        sample_slots = list(range(0, total, step))[:16]
        if (total - 1) not in sample_slots:
            sample_slots.append(total - 1)
        sample_idx = sorted(set(indices[s] for s in sample_slots))
        sw = max(16, min(160, out_w))
        sh = max(2, int(round(sw * out_h / float(out_w))))

        sample_imgs = {}

        def cb_sample(slot, frame):
            roi = frame[y0:y0 + ch_px, x0:x0 + cw_px]
            if roi.shape[0] != ch_px or roi.shape[1] != cw_px:
                roi = cv2.resize(roi, (cw_px, ch_px), interpolation=cv2.INTER_AREA)
            small = cv2.resize(roi, (sw, sh), interpolation=cv2.INTER_AREA)
            sample_imgs[slot] = Image.fromarray(cv2.cvtColor(small, cv2.COLOR_BGR2RGB))

        _scan(cap, sample_idx, cb_sample)
        if not sample_imgs:
            raise RuntimeError("未能从视频中解出任何帧")

        keys = sorted(sample_imgs.keys())
        sheet = Image.new("RGB", (sw, sh * len(keys)), (0, 0, 0))
        for i, k in enumerate(keys):
            sheet.paste(sample_imgs[k], (0, i * sh))
        try:
            pal_img = sheet.quantize(colors=256, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
        except Exception:
            pal_img = sheet.quantize(colors=256, method=Image.Quantize.MEDIANCUT)
        report(0.14, "调色板已建立，开始逐帧编码…")

        # ---- 2) 抽帧 + 量化 ----
        frames: list = [None] * total
        dither_mode = Image.Dither.FLOYDSTEINBERG if dither else Image.Dither.NONE
        interp = cv2.INTER_AREA if out_w < cw_px else cv2.INTER_LINEAR
        state = {"done": 0}

        def cb_frame(slot, frame):
            roi = frame[y0:y0 + ch_px, x0:x0 + cw_px]
            if roi.shape[0] != ch_px or roi.shape[1] != cw_px:
                roi = cv2.resize(roi, (cw_px, ch_px), interpolation=cv2.INTER_AREA)
            if out_w != cw_px or out_h != ch_px:
                roi = cv2.resize(roi, (out_w, out_h), interpolation=interp)
            img = Image.fromarray(cv2.cvtColor(roi, cv2.COLOR_BGR2RGB))
            frames[slot] = img.quantize(palette=pal_img, dither=dither_mode)
            state["done"] += 1
            if state["done"] == 1 or state["done"] == total or state["done"] % 2 == 0:
                report(0.14 + 0.80 * state["done"] / total, "正在编码第 %d / %d 帧" % (state["done"], total))

        filled = _scan(cap, indices, cb_frame)
    finally:
        cap.release()

    # 末尾帧缺失时用最后一帧补齐
    if filled <= 0 or all(f is None for f in frames):
        raise RuntimeError("未能读取到视频帧（解码失败）")
    last_ok = None
    for f in frames:
        if f is not None:
            last_ok = f
    frames = [f if f is not None else last_ok for f in frames]

    # ---- 3) 写成 GIF ----
    report(0.95, "正在写入 GIF…")
    delays = frame_delays_ms(total, out_fps)
    out_path = _write_gif(frames, delays, bool(loop), out_path)

    size = os.path.getsize(out_path)
    report(1.0, "完成")
    return {
        "path": out_path,
        "size": size,
        "width": out_w,
        "height": out_h,
        "frames": total,
        "duration_ms": int(sum(delays)),
        "elapsed": time.time() - t0,
        "loop": bool(loop),
    }


# --------------------------------------------------------------------------
# 直接从内存帧序列编码 GIF（供屏幕区域 / 窗口捕获使用）
# --------------------------------------------------------------------------
def encode_frames(
    frames,
    out_path: str,
    out_w: int = 480,
    out_fps: float = 15.0,
    loop: bool = True,
    dither: bool = False,
    delays_ms=None,
    times=None,
    progress=None,
):
    """
    把 BGR 帧序列（numpy HxWx3，uint8）编码为 GIF。
      out_w: 输出宽度，不会放大超过帧宽度
      times: 每帧的抓取时间戳（秒）；给出时按真实间隔计算延时，播放速度与原画面一致
      delays_ms: 直接指定每帧延时（毫秒），优先级最高
    返回 dict: path / size / width / height / frames / duration_ms / elapsed / loop
    """
    t0 = time.time()

    def report(frac, text):
        if progress is not None:
            try:
                progress(max(0.0, min(1.0, float(frac))), str(text))
            except Exception:
                pass

    if not frames:
        raise RuntimeError("没有可编码的帧")
    first = frames[0]
    if first is None or getattr(first, "ndim", 0) != 3:
        raise RuntimeError("帧数据无效")
    src_h, src_w = int(first.shape[0]), int(first.shape[1])
    req_w = int(out_w)
    ow = int(max(8, min(req_w, src_w)))
    oh = int(max(2, round(ow * src_h / float(max(1, src_w)))))
    if oh > 4096:
        oh = 4096
    total = len(frames)

    # ---- 1) 采样帧 → 全局调色板 ----
    report(0.04, "正在分析色彩…")
    step = max(1, total // 16)
    slots = list(range(0, total, step))[:16]
    if slots[-1] != total - 1:
        slots.append(total - 1)
    sw = max(16, min(160, ow))
    sh = max(2, int(round(sw * oh / float(ow))))

    def _fit(fr):
        fh, fw = fr.shape[:2]
        if fw == ow and fh == oh:
            return fr
        interp = cv2.INTER_AREA if ow < fw else cv2.INTER_LINEAR
        return cv2.resize(fr, (ow, oh), interpolation=interp)

    sheet = Image.new("RGB", (sw, sh * len(slots)), (0, 0, 0))
    for i, s in enumerate(slots):
        fr = frames[s]
        if fr is None:
            continue
        fr = _fit(fr)
        small = cv2.resize(fr, (sw, sh), interpolation=cv2.INTER_AREA)
        sheet.paste(Image.fromarray(cv2.cvtColor(small, cv2.COLOR_BGR2RGB)), (0, i * sh))
    try:
        pal_img = sheet.quantize(colors=256, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
    except Exception:
        pal_img = sheet.quantize(colors=256, method=Image.Quantize.MEDIANCUT)
    report(0.14, "调色板已建立，开始逐帧编码…")

    # ---- 2) 逐帧量化 ----
    dither_mode = Image.Dither.FLOYDSTEINBERG if dither else Image.Dither.NONE
    out_frames = []
    last_ok = None
    for i, fr in enumerate(frames):
        if fr is None:
            if last_ok is None:
                continue
            img = last_ok
        else:
            fr = _fit(fr)
            img = Image.fromarray(cv2.cvtColor(fr, cv2.COLOR_BGR2RGB))
        last_ok = img
        out_frames.append(img.quantize(palette=pal_img, dither=dither_mode))
        if i == 0 or i == total - 1 or i % 3 == 0:
            report(0.14 + 0.80 * (i + 1) / total, "正在编码第 %d / %d 帧" % (i + 1, total))
    if not out_frames:
        raise RuntimeError("没有可编码的帧")

    # ---- 3) 延时与写入 ----
    n = len(out_frames)
    if delays_ms is not None and len(delays_ms) == n:
        delays = [max(10, int(d)) for d in delays_ms]
    elif times is not None and len(times) == n:
        delays = frame_delays_from_times(times, out_fps)
    else:
        delays = frame_delays_ms(n, out_fps)
    report(0.95, "正在写入 GIF…")
    out_path = _write_gif(out_frames, delays, bool(loop), out_path)
    size = os.path.getsize(out_path)
    report(1.0, "完成")
    return {
        "path": out_path,
        "size": size,
        "width": ow,
        "height": oh,
        "frames": n,
        "duration_ms": int(sum(delays)),
        "elapsed": time.time() - t0,
        "loop": bool(loop),
    }


# --------------------------------------------------------------------------
# 输出路径
# --------------------------------------------------------------------------
def unique_path(path: str) -> str:
    """若文件已存在则追加 (2) (3)…"""
    if not os.path.exists(path):
        return path
    base, ext = os.path.splitext(path)
    i = 2
    while True:
        p = "%s (%d)%s" % (base, i, ext)
        if not os.path.exists(p):
            return p
        i += 1


def default_out_path(video_path: str, start: float, directory: str | None = None, reuse=None) -> str:
    """默认输出：视频同目录下 <名称>-<起点>s.gif；目录不可写时回退到临时目录。
    reuse: 已由本会话写过的路径集合（命中则直接复用同名文件覆盖，不追加序号）。"""
    stem = os.path.splitext(os.path.basename(video_path))[0][:48].strip() or "clip"
    safe = "".join(ch for ch in stem if ch not in '\\/:*?"<>|').strip() or "clip"
    name = "%s-%.1fs.gif" % (safe, float(start))
    if directory is None:
        directory = os.path.dirname(os.path.abspath(video_path))
    candidate = os.path.join(directory, name)
    # 测试可写性
    try:
        d = directory or "."
        if not os.path.isdir(d):
            os.makedirs(d, exist_ok=True)
        test = os.path.join(d, ".gifstudio_write_test_%d" % os.getpid())
        with open(test, "wb") as fh:
            fh.write(b"")
        os.remove(test)
    except Exception:
        import tempfile
        directory = tempfile.gettempdir()
        candidate = os.path.join(directory, name)
    if reuse:
        if os.path.abspath(candidate) in reuse:
            return candidate
        # 若同名变体 (2)(3)… 中有本会话写过的文件，则复用它（覆盖），避免堆积
        base, ext = os.path.splitext(candidate)
        i = 2
        while True:
            p = "%s (%d)%s" % (base, i, ext)
            if os.path.abspath(p) in reuse:
                return p
            if not os.path.exists(p):
                break
            i += 1
    return unique_path(candidate)


def default_capture_path(label: str = "区域") -> str:
    """捕获 GIF 的默认输出：桌面（不可写时回退用户目录 / 临时目录），文件名带时间戳。"""
    safe = "".join(ch for ch in str(label or "捕获") if ch not in '\\/:*?"<>|')
    safe = safe.strip().rstrip(". ").strip()[:24] or "捕获"
    name = "老张的GIF工坊-%s-%s.gif" % (safe, datetime.now().strftime("%Y%m%d-%H%M%S"))
    home = os.path.expanduser("~")
    desk = os.path.join(home, "Desktop")
    candidates = [desk, home]
    for directory in candidates:
        if not os.path.isdir(directory):
            continue
        try:
            test = os.path.join(directory, ".gifstudio_write_test_%d" % os.getpid())
            with open(test, "wb") as fh:
                fh.write(b"")
            os.remove(test)
            return unique_path(os.path.join(directory, name))
        except Exception:
            continue
    import tempfile
    return unique_path(os.path.join(tempfile.gettempdir(), name))


def save_copy(src: str, dst: str) -> str:
    """另存为（复制文件）。"""
    d = os.path.dirname(os.path.abspath(dst))
    if d and not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)
    shutil.copyfile(src, dst)
    return dst

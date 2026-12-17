# -*- coding: utf-8 -*-
"""生成 icon.ico 并用 PyInstaller 打包成单文件 exe"""
import os
import sys
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
ICON = os.path.join(HERE, "icon.ico")


def make_icon(path, S=256):
    from PIL import Image, ImageDraw, ImageFont

    grad = Image.new("RGBA", (S, S))
    px = grad.load()
    c1, c2 = (124, 92, 255), (34, 211, 238)
    for y in range(S):
        for x in range(S):
            t = (x + y) / float(2 * S - 2)
            px[x, y] = (
                int(c1[0] + (c2[0] - c1[0]) * t),
                int(c1[1] + (c2[1] - c1[1]) * t),
                int(c1[2] + (c2[2] - c1[2]) * t),
                255,
            )
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle([8, 8, S - 9, S - 9], radius=int(S * 0.25), fill=255)
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    img.paste(grad, (0, 0), mask)

    d = ImageDraw.Draw(img)
    font = None
    windir = os.environ.get("WINDIR", r"C:\Windows")
    for fn in ("msyhbd.ttc", "msyh.ttc", "segoeuib.ttf", "arialbd.ttf"):
        try:
            font = ImageFont.truetype(os.path.join(windir, "Fonts", fn), int(S * 0.30))
            break
        except Exception:
            continue
    if font is not None:
        txt = "GIF"
        bb = d.textbbox((0, 0), txt, font=font)
        tw, th = bb[2] - bb[0], bb[3] - bb[1]
        d.text(((S - tw) / 2.0 - bb[0], (S - th) / 2.0 - bb[1] - S * 0.012), txt, font=font, fill=(7, 9, 18, 255))
    img.save(path, format="ICO", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    return path


def main():
    make_icon(ICON)
    print("icon:", ICON, os.path.getsize(ICON), "bytes")
    if "--icon-only" in sys.argv:
        return

    dist = os.path.join(HERE, "dist")
    work = os.path.join(HERE, "build")
    args = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean", "--onefile", "--windowed",
        "--name", "老张的GIF工坊",
        "--icon", ICON,
        "--distpath", dist,
        "--workpath", work,
        "--specpath", work,
        "--exclude-module", "PySide6.QtNetwork",
        "--exclude-module", "PySide6.QtQml",
        "--exclude-module", "PySide6.QtQuick",
        "--exclude-module", "PySide6.QtQuickWidgets",
        "--exclude-module", "PySide6.QtOpenGL",
        "--exclude-module", "PySide6.QtOpenGLWidgets",
        "--exclude-module", "PySide6.QtSvg",
        "--exclude-module", "PySide6.QtTest",
        "--exclude-module", "PySide6.QtSql",
        "--exclude-module", "PySide6.QtXml",
        "--exclude-module", "PySide6.QtPrintSupport",
        "--exclude-module", "PySide6.QtDBus",
        "--exclude-module", "PySide6.QtConcurrent",
        "--exclude-module", "tkinter",
        "--exclude-module", "unittest",
        "--exclude-module", "pydoc",
        "--exclude-module", "xmlrpc",
        "--exclude-module", "matplotlib",
        "--exclude-module", "scipy",
        "main.py",
    ]
    print(" ".join(args))
    r = subprocess.run(args, cwd=HERE)
    print("pyinstaller exit:", r.returncode)
    if r.returncode != 0:
        sys.exit(r.returncode)
    exe = os.path.join(dist, "老张的GIF工坊.exe")
    if os.path.exists(exe):
        print("EXE:", exe, "%.1f MB" % (os.path.getsize(exe) / 1048576.0))
    else:
        print("EXE not found!")


if __name__ == "__main__":
    main()

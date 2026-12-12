"""Draw the application icon: NOK, the O as concentric rings spreading out behind the other letters.

Writes resources/icon.png (1024 px), icon.ico, and on macOS icon.icns.
Run it again after changing the drawing; the results are committed.
"""
import math
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter, QPainterPath, QPen

RESOURCES = Path(__file__).resolve().parents[1] / "resources"
SIZE = 1024
INK = QColor("#16181d")
PAPER = QColor("#f7f3ea")
ACCENT = QColor("#e2700a")   # deep orange

TOP, BOTTOM = 372, 652      # letter height
STROKE = 60
CENTER = QPointF(512, 512)  # of the O


def draw(painter):
    painter.setRenderHint(QPainter.Antialiasing)

    # Rounded tile, with the margin macOS icons keep around their artwork.
    tile = QPainterPath()
    tile.addRoundedRect(QRectF(100, 100, 824, 824), 185, 185)
    painter.fillPath(tile, PAPER)
    painter.setClipPath(tile)

    # The O: concentric rings that keep spreading, passing behind
    # the N and the K, thinning and fading as they go. Solid colour and heavy inner strokes, so
    # the O survives at 16 and 32 pixels.
    painter.setBrush(Qt.NoBrush)
    for radius, width, alpha in ((84, 32, 255), (138, 28, 255), (196, 22, 190),
                                 (258, 17, 130), (324, 13, 80), (394, 10, 45)):
        color = QColor(ACCENT)
        color.setAlpha(alpha)
        painter.setPen(QPen(color, width))
        painter.drawEllipse(CENTER, radius, radius)

    painter.setPen(QPen(INK, STROKE, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    painter.setBrush(Qt.NoBrush)
    n = QPainterPath()
    n.moveTo(168, BOTTOM)
    n.lineTo(168, TOP)
    n.lineTo(318, BOTTOM)
    n.lineTo(318, TOP)
    painter.drawPath(n)
    k = QPainterPath()
    k.moveTo(706, TOP)
    k.lineTo(706, BOTTOM)
    k.moveTo(856, TOP)
    k.lineTo(712, 512)
    k.lineTo(856, BOTTOM)
    painter.drawPath(k)


def render(size=SIZE):
    image = QImage(size, size, QImage.Format_ARGB32)
    image.fill(Qt.transparent)
    painter = QPainter(image)
    painter.scale(size / SIZE, size / SIZE)
    draw(painter)
    painter.end()
    return image


def main():
    app = QGuiApplication(sys.argv)
    RESOURCES.mkdir(exist_ok=True)
    render().save(str(RESOURCES / "icon.png"))
    if not render(256).save(str(RESOURCES / "icon.ico")):
        print("this Qt build cannot write .ico; icon.ico not updated")
    if sys.platform == "darwin" and shutil.which("iconutil"):
        with tempfile.TemporaryDirectory() as directory:
            iconset = Path(directory) / "icon.iconset"
            iconset.mkdir()
            for points in (16, 32, 128, 256, 512):
                render(points).save(str(iconset / f"icon_{points}x{points}.png"))
                render(points * 2).save(str(iconset / f"icon_{points}x{points}@2x.png"))
            subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(RESOURCES / "icon.icns")], check=True)
    else:
        print("iconutil not available; icon.icns not updated")


if __name__ == "__main__":
    main()

"""Lay the icon out at the sizes it is used at: build/icon_preview.png."""
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter

ROOT = Path(__file__).resolve().parents[1]
app = QGuiApplication(sys.argv)
source = QImage(str(ROOT / "resources/icon.png"))
sheet = QImage(1500, 560, QImage.Format_ARGB32)
sheet.fill(QColor("#dddddd"))
painter = QPainter(sheet)
painter.drawImage(20, 24, source.scaled(512, 512, Qt.KeepAspectRatio, Qt.SmoothTransformation))
x = 560
for size in (128, 64, 32, 16):
    small = source.scaled(size, size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    zoom = 4 if size <= 32 else 1
    painter.drawImage(x, 40, small)                                  # actual size
    painter.drawImage(x, 220, small.scaled(size * zoom, size * zoom))  # magnified, unsmoothed
    x += size * zoom + 40
painter.end()
(ROOT / "build").mkdir(exist_ok=True)
sheet.save(str(ROOT / "build/icon_preview.png"))

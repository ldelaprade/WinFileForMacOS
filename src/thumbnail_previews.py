from __future__ import annotations

import hashlib
import logging
import os
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

from PySide6.QtCore import QFileInfo, QRect, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QIcon, QImage, QImageReader, QPainter, QPen, QPixmap
from PySide6.QtPdf import QPdfDocument
from PySide6.QtWidgets import QFileIconProvider

logger = logging.getLogger(__name__)


class ThumbnailPreviewProvider:
    _DISK_CACHE_VERSION = "v1"
    _PREVIEWABLE_IMAGE_EXTENSIONS = {
        ".bmp",
        ".gif",
        ".heic",
        ".jpeg",
        ".jpg",
        ".png",
        ".tif",
        ".tiff",
        ".webp",
    }
    _PREVIEWABLE_DOCUMENT_EXTENSIONS = {
        ".pdf",
    }
    _PREVIEWABLE_VIDEO_EXTENSIONS = {
        ".avi",
        ".m4v",
        ".mkv",
        ".mov",
        ".mp4",
        ".mpeg",
        ".mpg",
        ".webm",
    }

    def __init__(
        self,
        icon_provider: QFileIconProvider,
        max_cache_size: int = 500,
        quicklook_min_preview_size: int = 128,
    ) -> None:
        self.icon_provider = icon_provider
        self.native_icon_provider = QFileIconProvider()
        self.max_cache_size = max_cache_size
        self.quicklook_min_preview_size = max(64, quicklook_min_preview_size)
        self._thumbnail_icon_cache: dict[tuple[str, int, int, int, int], QIcon] = {}
        self._generic_native_icon_cache: dict[tuple[int, int], QImage] = {}
        self._disk_cache_root: Path | None = Path.home() / ".wfcache" / "thumbnails"
        try:
            self._disk_cache_root.mkdir(parents=True, exist_ok=True)
        except OSError:
            # Continue without disk cache if folder creation is unavailable.
            self._disk_cache_root = None

    def icon_for_path(
        self,
        path: str,
        icon_size: QSize,
        allow_expensive_previews: bool = True,
    ) -> QIcon:
        cache_key = self._thumbnail_cache_key(path, icon_size)
        if cache_key is not None:
            cached_icon = self._thumbnail_icon_cache.get(cache_key)
            if cached_icon is not None:
                return cached_icon

        if self._is_app_bundle(path):
            icon = self._thumbnail_fallback_icon(path, icon_size)
            if cache_key is not None:
                if len(self._thumbnail_icon_cache) > self.max_cache_size:
                    self._thumbnail_icon_cache.clear()
                self._thumbnail_icon_cache[cache_key] = icon
            return icon

        if os.path.isdir(path):
            icon = self._thumbnail_folder_icon(path, icon_size)
            if cache_key is not None:
                if len(self._thumbnail_icon_cache) > self.max_cache_size:
                    self._thumbnail_icon_cache.clear()
                self._thumbnail_icon_cache[cache_key] = icon
            return icon

        preview_image = self.preview_image_for_path(
            path,
            icon_size,
            allow_expensive_previews=allow_expensive_previews,
        )

        if preview_image is not None and not preview_image.isNull():
            icon = self.icon_from_preview_image(preview_image, icon_size)
        else:
            icon = self._thumbnail_fallback_icon(path, icon_size)

        if cache_key is not None:
            if len(self._thumbnail_icon_cache) > self.max_cache_size:
                self._thumbnail_icon_cache.clear()
            self._thumbnail_icon_cache[cache_key] = icon

        return icon

    def supports_background_preview(
        self,
        path: str,
        allow_expensive_previews: bool = True,
    ) -> bool:
        if self._is_app_bundle(path):
            return False
        if os.path.isdir(path):
            return False
        suffix = Path(path).suffix.lower()
        if suffix in self._PREVIEWABLE_IMAGE_EXTENSIONS or suffix in self._PREVIEWABLE_DOCUMENT_EXTENSIONS:
            return True
        if allow_expensive_previews and suffix in self._PREVIEWABLE_VIDEO_EXTENSIONS:
            return True
        return False

    def preview_image_for_path(
        self,
        path: str,
        icon_size: QSize,
        allow_expensive_previews: bool = True,
    ) -> QImage | None:
        suffix = Path(path).suffix.lower()
        preview = QImage()
        if suffix in self._PREVIEWABLE_IMAGE_EXTENSIONS:
            preview = self._load_cached_image_preview(path, icon_size)
            if preview.isNull():
                preview = self._load_scaled_image_preview(path, icon_size)
                if not preview.isNull():
                    self._store_cached_image_preview(path, icon_size, preview)
        elif suffix in self._PREVIEWABLE_DOCUMENT_EXTENSIONS:
            preview = self._load_cached_image_preview(path, icon_size)
            if preview.isNull():
                preview = self._pdf_preview_image(path, icon_size)
                if not preview.isNull():
                    self._store_cached_image_preview(path, icon_size, preview)
        elif allow_expensive_previews and suffix in self._PREVIEWABLE_VIDEO_EXTENSIONS:
            preview = self._quicklook_preview_image(path, icon_size)

        if preview.isNull():
            return None
        return self._trim_transparent_margins_image(preview)

    @staticmethod
    def icon_from_preview_image(preview: QImage, icon_size: QSize) -> QIcon:
        content = ThumbnailPreviewProvider._trim_transparent_margins_image(preview)
        content.setDevicePixelRatio(1.0)
        pixmap = QPixmap.fromImage(content)
        if pixmap.isNull():
            return QIcon()

        scaled = pixmap.scaled(
            icon_size,
            Qt.KeepAspectRatio,
            Qt.SmoothTransformation,
        )
        canvas = QPixmap(icon_size)
        canvas.fill(Qt.transparent)

        painter = QPainter(canvas)
        dpr = scaled.devicePixelRatio()
        x = (icon_size.width() - int(scaled.width() / dpr)) // 2
        y = (icon_size.height() - int(scaled.height() / dpr)) // 2
        painter.drawPixmap(x, y, scaled)
        painter.end()
        return QIcon(canvas)

    @staticmethod
    def _thumbnail_cache_key(path: str, icon_size: QSize) -> tuple[str, int, int, int, int] | None:
        try:
            stat = os.stat(path)
            return (
                path,
                stat.st_mtime_ns,
                stat.st_size,
                icon_size.width(),
                icon_size.height(),
            )
        except OSError:
            return None

    @staticmethod
    def _icon_from_preview_pixmap(preview: QPixmap, icon_size: QSize) -> QIcon:
        content = ThumbnailPreviewProvider._trim_transparent_margins(preview)
        scaled = content.scaled(
            icon_size,
            Qt.KeepAspectRatio,
            Qt.SmoothTransformation,
        )
        canvas = QPixmap(icon_size)
        canvas.fill(Qt.transparent)

        painter = QPainter(canvas)
        # Use logical pixel dimensions for centering — scaled.width() returns
        # physical pixels, which is 2× on Retina displays. Dividing by
        # devicePixelRatio() gives the logical (device-independent) size that
        # QPainter expects for positioning.
        dpr = scaled.devicePixelRatio()
        x = (icon_size.width() - int(scaled.width() / dpr)) // 2
        y = (icon_size.height() - int(scaled.height() / dpr)) // 2
        painter.drawPixmap(x, y, scaled)
        painter.end()
        return QIcon(canvas)

    @staticmethod
    def _trim_transparent_margins(pixmap: QPixmap) -> QPixmap:
        image = pixmap.toImage().convertToFormat(QImage.Format_ARGB32)
        trimmed = ThumbnailPreviewProvider._trim_transparent_margins_image(image)
        return QPixmap.fromImage(trimmed)

    @staticmethod
    def _trim_transparent_margins_image(image: QImage) -> QImage:
        if image.isNull() or not image.hasAlphaChannel():
            return image
        image = image.convertToFormat(QImage.Format_RGBA8888)
        width = image.width()
        height = image.height()

        min_x = width
        min_y = height
        max_x = -1
        max_y = -1

        pixels = memoryview(image.constBits())
        stride = image.bytesPerLine()
        for y in range(height):
            alpha = bytes(pixels[y * stride + 3:y * stride + width * 4:4])
            if not alpha.strip(b"\0"):
                continue
            min_x = min(min_x, len(alpha) - len(alpha.lstrip(b"\0")))
            max_x = max(max_x, len(alpha.rstrip(b"\0")) - 1)
            min_y = min(min_y, y)
            max_y = y

        if max_x < min_x or max_y < min_y:
            return image

        return image.copy(min_x, min_y, max_x - min_x + 1, max_y - min_y + 1)

    def _pdf_preview_image(self, path: str, icon_size: QSize) -> QImage:
        document = QPdfDocument()
        try:
            error = document.load(path)
            if error != QPdfDocument.Error.None_:
                logger.debug("Cannot preview PDF %s: %s", path, error)
                return QImage()
            if document.pageCount() < 1:
                logger.debug("Cannot preview PDF %s: no pages", path)
                return QImage()
            page_size = document.pagePointSize(0)
            if page_size.width() <= 0 or page_size.height() <= 0:
                logger.debug("Cannot preview PDF %s: invalid page size", path)
                return QImage()
            edge = max(icon_size.width(), icon_size.height(), self.quicklook_min_preview_size)
            scale = min(edge / page_size.width(), edge / page_size.height())
            target = QSize(
                max(1, round(page_size.width() * scale)),
                max(1, round(page_size.height() * scale)),
            )
            preview = document.render(0, target)
            if preview.isNull():
                logger.debug("Cannot render first PDF page: %s", path)
            return preview
        finally:
            document.close()

    def _quicklook_preview_image(self, path: str, icon_size: QSize) -> QImage:
        preview_size = str(
            max(icon_size.width(), icon_size.height(), self.quicklook_min_preview_size)
        )
        try:
            with tempfile.TemporaryDirectory(prefix="retrofile-preview-") as temp_dir:
                subprocess.run(
                    ["qlmanage", "-t", "-s", preview_size, "-o", temp_dir, path],
                    check=False,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )

                preview_files = sorted(
                    Path(temp_dir).glob("*.png"),
                    key=lambda candidate: candidate.stat().st_mtime_ns,
                    reverse=True,
                )

                for preview_file in preview_files:
                    preview = QImage(str(preview_file))
                    if not preview.isNull():
                        return preview
        except OSError:
            pass

        return QImage()

    def _thumbnail_fallback_icon(self, path: str, icon_size: QSize) -> QIcon:
        if not self._is_on_windows_ftp_mount(path):
            native_icon = self.native_icon_provider.icon(QFileInfo(path))
            native_pixmap = native_icon.pixmap(icon_size)
            if not native_pixmap.isNull():
                image = native_pixmap.toImage()
                if self._is_app_bundle(path) or image != self._generic_native_icon(icon_size):
                    return self.icon_from_preview_image(image, icon_size)

        suffix = Path(path).suffix.upper().lstrip(".")
        label = (suffix[:4] if suffix else "FILE")
        return self._draw_generic_file_icon(icon_size, label)

    def _generic_native_icon(self, icon_size: QSize) -> QImage:
        key = (icon_size.width(), icon_size.height())
        if key not in self._generic_native_icon_cache:
            unknown = os.path.join(
                tempfile.gettempdir(), "retrofile-unknown.unknown_retrofile_file_type"
            )
            self._generic_native_icon_cache[key] = self.native_icon_provider.icon(
                QFileInfo(unknown)
            ).pixmap(icon_size).toImage()
        return self._generic_native_icon_cache[key]

    @staticmethod
    def _is_on_windows_ftp_mount(path: str) -> bool:
        # SHGetFileInfo icon extraction on an rclone/WinFsp FTP drive can crash
        # Explorer's COM Surrogate (dllhost.exe), so skip it for those paths.
        if sys.platform != "win32":
            return False
        from .ftp_mount import is_path_on_windows_ftp_mount

        return is_path_on_windows_ftp_mount(path)

    def _thumbnail_folder_icon(self, path: str, icon_size: QSize) -> QIcon:
        return self._draw_generic_folder_icon(icon_size)

    @staticmethod
    def _is_app_bundle(path: str) -> bool:
        if sys.platform != "darwin":
            return False
        return os.path.isdir(path) and path.lower().endswith(".app")

    def _load_scaled_image_preview(self, path: str, icon_size: QSize) -> QImage:
        reader = QImageReader(path)
        reader.setAutoTransform(True)

        source_size = reader.size()
        target_edge = max(icon_size.width(), icon_size.height(), self.quicklook_min_preview_size)
        if source_size.isValid() and source_size.width() > 0 and source_size.height() > 0:
            scaled_size = QSize(source_size)
            if source_size.width() > target_edge or source_size.height() > target_edge:
                scaled_size.scale(target_edge, target_edge, Qt.KeepAspectRatio)
                reader.setScaledSize(scaled_size)

        preview = reader.read()
        if preview.isNull():
            return QImage()

        if preview.hasAlphaChannel() and (preview.width() * preview.height()) <= 1_200_000:
            return self._trim_transparent_margins_image(preview)
        return preview

    def _disk_cache_path_for_image(self, path: str, icon_size: QSize) -> Path | None:
        if self._disk_cache_root is None:
            return None
        try:
            stat = os.stat(path)
        except OSError:
            return None

        key_source = (
            f"{self._DISK_CACHE_VERSION}|{path}|{stat.st_mtime_ns}|{stat.st_size}|"
            f"{icon_size.width()}x{icon_size.height()}"
        )
        digest = hashlib.sha1(key_source.encode("utf-8")).hexdigest()
        return self._disk_cache_root / digest[:2] / f"{digest}.png"

    def _load_cached_image_preview(self, path: str, icon_size: QSize) -> QImage:
        cache_path = self._disk_cache_path_for_image(path, icon_size)
        if cache_path is None or not cache_path.is_file():
            return QImage()
        preview = QImage(str(cache_path))
        if preview.isNull():
            return QImage()
        return preview

    def _store_cached_image_preview(self, path: str, icon_size: QSize, preview: QImage) -> None:
        cache_path = self._disk_cache_path_for_image(path, icon_size)
        if cache_path is None:
            return
        temp_path: Path | None = None
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            temp_path = cache_path.parent / f"{cache_path.stem}.{uuid.uuid4().hex}.tmp"
            if preview.save(str(temp_path), "PNG"):
                os.replace(temp_path, cache_path)
        except OSError:
            if temp_path is not None and temp_path.exists():
                temp_path.unlink(missing_ok=True)
            return

    @staticmethod
    def _draw_generic_folder_icon(icon_size: QSize) -> QIcon:
        canvas = QPixmap(icon_size)
        canvas.fill(Qt.transparent)

        w = icon_size.width()
        h = icon_size.height()
        scale_x = w / 96
        scale_y = h / 96
        body_w = int(88 * scale_x)
        body_h = int(62 * scale_y)
        tab_w = int(36 * scale_x)
        tab_h = int(18 * scale_y)
        x = (w - body_w) // 2
        y = (h - body_h) // 2 + int(4 * scale_y)
        radius = max(1, int(4 * min(scale_x, scale_y)))
        offset_x = int(5 * scale_x)
        offset_y = int(2 * scale_y)
        stroke_width = max(1.0, 3 * min(w, h) / 1024)

        painter = QPainter(canvas)
        painter.setRenderHint(QPainter.Antialiasing, True)

        painter.setPen(QPen(QColor("#c29b3b"), stroke_width))
        painter.setBrush(QColor("#ffe079"))
        painter.drawRoundedRect(x, y, body_w, body_h, radius, radius)

        painter.setPen(QPen(QColor("#c29b3b"), stroke_width))
        painter.setBrush(QColor("#fff3c6"))
        painter.drawRoundedRect(
            x + offset_x,
            y - tab_h + offset_y,
            tab_w,
            tab_h,
            radius * 0.7,
            radius * 0.7,
        )

        # Front face for slight depth effect
        front_h = int(39 * scale_y)
        front_y = y + body_h - front_h
        # painter.setPen(QPen(QColor("#a3791e"), 2))
        # painter.setBrush(QColor("#f5d05d"))
        # painter.drawRoundedRect(x + 3, front_y, body_w - 6, front_h, radius, radius)

        # XP-like highlight and seam lines
        painter.setPen(QPen(QColor("#fff8dc"), stroke_width))
        painter.drawLine(
            x + int(8 * scale_x),
            y + int(8 * scale_y),
            x + body_w - int(10 * scale_x),
            y + int(8 * scale_y),
        )
        painter.setPen(QPen(QColor("#d4ad46"), stroke_width))
        painter.drawLine(
            x + int(8 * scale_x),
            front_y + int(2 * scale_y),
            x + body_w - int(9 * scale_x),
            front_y + int(2 * scale_y),
        )
        painter.drawLine(
            x + int(8 * scale_x),
            front_y + front_h // 2,
            x + body_w - int(9 * scale_x),
            front_y + front_h // 2,
        )

        painter.end()
        return QIcon(canvas)

    @staticmethod
    def _draw_generic_file_icon(icon_size: QSize, label: str) -> QIcon:
        canvas = QPixmap(icon_size)
        canvas.fill(Qt.transparent)

        w = icon_size.width()
        h = icon_size.height()
        doc_w = max(1, int(w * 0.72))
        doc_h = max(1, int(h * 0.86))
        x = (w - doc_w) // 2
        y = (h - doc_h) // 2
        fold = max(1, int(doc_w * 0.20))

        painter = QPainter(canvas)
        painter.setRenderHint(QPainter.Antialiasing, True)

        painter.setPen(QPen(QColor("#6b6b6b"), 2))
        painter.setBrush(QColor("#f8f8f8"))
        painter.drawRect(x, y, doc_w, doc_h)

        painter.fillRect(x + doc_w - fold, y + 1, fold - 1, fold - 1, QColor("#e9e9e9"))

        accent_h = max(1, int(doc_h * 0.18))
        painter.fillRect(x + 1, y + 1, doc_w - 2, accent_h, QColor("#3b78d8"))

        padding = max(1, int(doc_w * 0.06))
        text_rect = QRect(
            x + padding, y + accent_h, doc_w - padding * 2, doc_h - accent_h - padding,
        )
        font = QFont()
        font.setBold(True)
        font_size = max(1, int(doc_h * 0.30))
        font.setPixelSize(font_size)
        while font_size > 1 and QFontMetrics(font).horizontalAdvance(label) > text_rect.width():
            font_size -= 1
            font.setPixelSize(font_size)
        painter.setFont(font)
        painter.setPen(QColor("#1d1d1d"))
        painter.drawText(text_rect, Qt.AlignCenter, label)

        painter.end()
        return QIcon(canvas)

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from PySide6.QtCore import QRect, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPdfWriter, QPixmap
from PySide6.QtWidgets import QApplication, QFileIconProvider

from src.file_explorer import ExplorerWindow
from src.thumbnail_previews import ThumbnailPreviewProvider


class ThumbnailPreviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        with patch("src.thumbnail_previews.Path.home", return_value=Path(self.temporary.name)):
            self.provider = ThumbnailPreviewProvider(QFileIconProvider())
        self.provider._disk_cache_root = None
        self.size = QSize(96, 96)

    def test_pdf_first_page_is_rendered_in_background_even_in_large_folders(self):
        path = str(Path(self.temporary.name) / "document.pdf")
        writer = QPdfWriter(path)
        writer.setResolution(72)
        painter = QPainter(writer)
        painter.fillRect(QRect(0, 0, writer.width(), writer.height()), QColor("red"))
        writer.newPage()
        painter.fillRect(QRect(0, 0, writer.width(), writer.height()), QColor("blue"))
        painter.end()
        del painter, writer

        self.assertTrue(self.provider.supports_background_preview(path, False))
        preview = self.provider.preview_image_for_path(path, self.size, False)
        self.assertIsNotNone(preview)
        self.assertFalse(preview.isNull())
        self.assertLessEqual(max(preview.width(), preview.height()), 128)
        center = preview.pixelColor(preview.width() // 2, preview.height() // 2)
        self.assertGreater(center.red(), 200)
        self.assertLess(center.blue(), 50)
        Path(path).unlink()

    def test_invalid_pdf_returns_no_preview_and_closes_file(self):
        path = Path(self.temporary.name) / "broken.pdf"
        path.write_bytes(b"not a pdf")
        with self.assertLogs("src.thumbnail_previews", level="DEBUG") as logs:
            self.assertIsNone(self.provider.preview_image_for_path(str(path), self.size))
        self.assertTrue(any("Cannot preview PDF" in message for message in logs.output))
        path.unlink()

    def test_pdf_preview_cache_is_invalidated_when_file_changes(self):
        path = Path(self.temporary.name) / "document.pdf"
        path.write_bytes(b"first")
        self.provider._disk_cache_root = Path(self.temporary.name) / "cache"
        image = QImage(20, 30, QImage.Format.Format_ARGB32)
        image.fill(QColor("red"))
        with patch.object(self.provider, "_pdf_preview_image", return_value=image) as render:
            self.provider.preview_image_for_path(str(path), self.size)
            self.provider.preview_image_for_path(str(path), self.size)
            self.assertEqual(render.call_count, 1)
            path.write_bytes(b"a different file")
            self.provider.preview_image_for_path(str(path), self.size)
            self.assertEqual(render.call_count, 2)

    def test_high_dpi_icon_fills_canvas_and_trims_transparency(self):
        image = QImage(192, 192, QImage.Format.Format_ARGB32)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        painter.fillRect(QRect(48, 32, 96, 128), QColor("red"))
        painter.end()
        image.setDevicePixelRatio(2.0)
        icon = self.provider.icon_from_preview_image(image, self.size)
        rendered = icon.pixmap(self.size).toImage()
        content = self.provider._trim_transparent_margins_image(rendered)
        self.assertGreaterEqual(content.width(), 70)
        self.assertGreaterEqual(content.height(), 94)
        self.assertLessEqual(content.width(), 73)
        self.assertLessEqual(content.height(), 96)

    def test_trimming_handles_null_opaque_and_fully_transparent_images(self):
        trim = self.provider._trim_transparent_margins_image
        self.assertTrue(trim(QImage()).isNull())
        opaque = QImage(10, 12, QImage.Format.Format_RGB32)
        opaque.fill(QColor("red"))
        self.assertEqual(trim(opaque).size(), opaque.size())
        transparent = QImage(10, 12, QImage.Format.Format_RGBA8888)
        transparent.fill(Qt.GlobalColor.transparent)
        self.assertEqual(trim(transparent).size(), transparent.size())

    def test_unknown_native_icon_gets_extension_label_but_specific_icon_is_retained(self):
        generic = QPixmap(self.size)
        generic.fill(QColor("gray"))
        special = QPixmap(self.size)
        special.fill(QColor("red"))
        unknown = Path(self.temporary.name) / "signal_spam-4.2.0-tb.xpi"
        known = Path(self.temporary.name) / "editor.exe"
        unknown.touch()
        known.touch()

        def native_icon(info):
            is_known = os.path.normcase(os.path.normpath(info.filePath())) == os.path.normcase(str(known))
            return QIcon(special if is_known else generic)

        self.provider.native_icon_provider = MagicMock()
        self.provider.native_icon_provider.icon.side_effect = native_icon
        with patch.object(self.provider, "_is_on_windows_ftp_mount", return_value=False), \
                patch.object(self.provider, "_draw_generic_file_icon",
                             wraps=self.provider._draw_generic_file_icon) as draw:
            self.provider.icon_for_path(str(unknown), self.size)
            draw.assert_called_once_with(self.size, "XPI")
            draw.reset_mock()
            icon = self.provider.icon_for_path(str(known), self.size)
            draw.assert_not_called()
        self.assertEqual(icon.pixmap(self.size).toImage().pixelColor(48, 48), QColor("red"))

    def test_ftp_mount_fallback_never_queries_native_file_icon(self):
        self.provider.native_icon_provider = MagicMock()
        with patch.object(self.provider, "_is_on_windows_ftp_mount", return_value=True), \
                patch.object(self.provider, "_draw_generic_file_icon",
                             wraps=self.provider._draw_generic_file_icon) as draw:
            self.provider._thumbnail_fallback_icon("file.xpi", self.size)
        self.provider.native_icon_provider.icon.assert_not_called()
        draw.assert_called_once_with(self.size, "XPI")

    def test_invalid_preview_uses_normal_fallback_after_retry_limit(self):
        window = MagicMock()
        window._view_mode = "thumbnail"
        window.thumbnail_provider = self.provider
        window._thumbnail_ghost_paths = {"broken.pdf"}
        window._thumbnail_inflight_paths = set()
        window._thumbnail_path_to_item = {"broken.pdf": MagicMock()}
        window._thumbnail_preview_attempts = {"broken.pdf": 3}
        window._thumbnail_retry_max_attempts = 3
        window.thumbnail_view.iconSize.return_value = self.size
        icon = QIcon()
        with patch.object(self.provider, "_thumbnail_fallback_icon", return_value=icon) as fallback:
            ExplorerWindow._retry_ghost_thumbnails(window)
        fallback.assert_called_once_with("broken.pdf", self.size)
        window._thumbnail_path_to_item["broken.pdf"].setIcon.assert_called_once_with(icon)
        self.assertEqual(window._thumbnail_ghost_paths, set())


if __name__ == "__main__":
    unittest.main()

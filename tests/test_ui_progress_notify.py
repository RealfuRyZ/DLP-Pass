"""独立进度窗口与结果提示的界面测试（离屏 Qt，无需显示器）。

覆盖两个修复点：

1. ``--progress`` 独立入口的应用装配：程序 Logo 仅作为标题栏窗口图标，
    进度窗口内容区不内嵌 Logo + 主程序同款主题装配（Fusion / QSS）；
2. 批量解密完成后的结果对话框风格统一：``show_summary_dialog`` 使用
   程序 Logo 与主题配色，替代原生 Windows 消息框；标题选择逻辑与原生
   路径（``_notify_summary``）保持一致。

保持 Python 3.8 兼容（Win7 构建链同样运行本测试）。
"""

from __future__ import annotations

import os
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from dlp_pass.cli import DecryptSummary, _notify_summary, _summary_title
from dlp_pass.ui_qt import progress
from dlp_pass.ui_qt.qt_compat import QApplication, QLabel

_app = None


def setUpModule() -> None:
    global _app
    _app = QApplication.instance() or QApplication([])


def _summary(**kwargs) -> DecryptSummary:
    return DecryptSummary(**kwargs)


class SummaryTitleTest(unittest.TestCase):
    """标题选择在原生与主题化两条路径共用且行为不变。"""

    def test_titles(self) -> None:
        self.assertEqual(_summary_title(_summary(sources=1, tasks=1)), "DLP-Pass 解密完成")
        self.assertEqual(_summary_title(_summary(sources=1, failed=1)), "DLP-Pass 解密失败")
        self.assertEqual(
            _summary_title(_summary(sources=1, cancelled=True)), "DLP-Pass 已取消"
        )

    def test_native_notify_unchanged(self) -> None:
        with mock.patch("dlp_pass.cli._message_box") as box:
            _notify_summary(_summary(sources=1, failed=1))
        title = box.call_args.args[1]
        self.assertEqual(title, "DLP-Pass 解密失败")
        self.assertTrue(box.call_args.kwargs.get("error"))

    def test_busy_only_failures_use_occupied_title(self) -> None:
        """全部失败都是「文件被占用」时，结果窗口标题直接点明原因。"""
        busy = _summary(
            sources=1,
            failed=1,
            failures=[("风险评估表.xlsx", "文件正被其他程序占用（通常是在 Excel 中打开）")],
        )
        self.assertEqual(_summary_title(busy), "DLP-Pass：文件被占用")

    def test_mixed_failures_keep_generic_title(self) -> None:
        mixed = _summary(
            sources=2,
            failed=2,
            failures=[
                ("a.xlsx", "文件正被其他程序占用（通常是在 Excel 中打开）"),
                ("b.docx", "导出仍为密文"),
            ],
        )
        self.assertEqual(_summary_title(mixed), "DLP-Pass 解密失败")


class ShowSummaryDialogTest(unittest.TestCase):
    """主题化结果对话框：程序 Logo 图标与按钮配置（exec 用替身，离屏模态循环会崩溃）。"""

    def test_dialog_has_app_logo_and_ok_button(self) -> None:
        captured: dict = {}
        original = progress.QMessageBox

        class SpyBox(original):
            def exec(self):  # 不进入模态循环
                captured["box"] = self
                return 0

        with mock.patch.object(progress, "QMessageBox", SpyBox):
            progress.show_summary_dialog("DLP-Pass 解密完成", "共 2 个文件，成功 2 个")
        box = captured["box"]
        self.assertEqual(box.windowTitle(), "DLP-Pass 解密完成")
        pixmap = box.iconPixmap()
        self.assertFalse(pixmap.isNull(), "结果对话框应显示程序 Logo 而非默认占位图")
        self.assertGreater(pixmap.width(), 0)
        box.deleteLater()

    def test_fallback_when_dialog_fails(self) -> None:
        """对话框内部异常时回退原生消息框（由 cli._notify_summary_themed 捕获）。"""
        from dlp_pass.cli import _notify_summary_themed

        with mock.patch.object(
            progress, "show_summary_dialog", side_effect=RuntimeError("boom")
        ), mock.patch("dlp_pass.cli._message_box") as box:
            _notify_summary_themed(_summary(sources=1, tasks=1))
        self.assertTrue(box.called)


class ProgressWindowBootstrapTest(unittest.TestCase):
    """独立进度窗口：Logo 只用于标题栏窗口图标，内容区不内嵌 Logo。"""

    def test_run_with_progress_sets_logo_and_calls_notify(self) -> None:
        notified: list = []

        def work(reporter) -> int:
            reporter.plan(0)
            return 0

        code = progress.run_with_progress(
            work, _summary(sources=1), notify=lambda: notified.append(True)
        )
        self.assertEqual(code, 0)
        self.assertEqual(notified, [True])

    def test_title_bar_icon_only_no_embedded_logo(self) -> None:
        """run_with_progress 内部：进度窗口有标题栏 Logo 图标，内容区无内嵌 Logo。"""

        captured = {}
        original_init = progress.QProgressDialog

        class SpyDialog(original_init):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                captured["dialog"] = self

        with mock.patch.object(progress, "QProgressDialog", SpyDialog):
            progress.run_with_progress(lambda reporter: 0, _summary(sources=0))
        dialog = captured["dialog"]
        self.assertFalse(dialog.windowIcon().isNull(), "标题栏应显示程序 Logo 图标")
        labels = dialog.findChildren(QLabel)
        with_pixmap = [x for x in labels if x.pixmap() and not x.pixmap().isNull()]
        self.assertFalse(with_pixmap, "进度显示区域不应内嵌程序 Logo")
        dialog.deleteLater()


if __name__ == "__main__":
    unittest.main()

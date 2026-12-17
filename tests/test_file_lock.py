"""文件占用检测（core.file_lock）单元测试。

覆盖：
- 「文件被占用」错误文案包含常见办公软件与关闭提示；
- 不存在的文件不会被误判为占用；
- Windows 下其他进程（同进程句柄同样受共享规则约束）打开文件后
  能正确识别为占用，释放后恢复可替换状态。

保持 Python 3.8 兼容（Win7 构建链同样运行本测试）。
"""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path

from dlp_pass.core.file_lock import busy_message, is_file_in_use, is_sharing_violation


class BusyMessageTest(unittest.TestCase):
    def test_message_mentions_office_programs_and_close_hint(self):
        message = busy_message(Path("D:/资料/风险评估表.xlsx"))
        self.assertIn("文件正被其他程序占用", message)
        self.assertIn("Excel", message)
        self.assertIn("风险评估表.xlsx", message)
        self.assertIn("关闭该文件", message)

    def test_sharing_violation_detection(self):
        error = OSError(13, "拒绝访问")
        error.winerror = 32  # ERROR_SHARING_VIOLATION
        self.assertTrue(is_sharing_violation(error))
        self.assertFalse(is_sharing_violation(PermissionError(13, "拒绝访问")))
        self.assertFalse(is_sharing_violation(ValueError("x")))


class FileInUseTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="dlp-lock-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_missing_file_is_not_in_use(self):
        self.assertFalse(is_file_in_use(self.tmp / "不存在.xlsx"))

    @unittest.skipUnless(os.name == "nt", "依赖 Windows 共享锁语义")
    def test_open_handle_is_detected_and_released(self):
        path = self.tmp / "报告.xlsx"
        path.write_bytes(b"PK\x03\x04")
        self.assertFalse(is_file_in_use(path))

        with path.open("rb"):
            # Python 默认句柄不共享删除权限，等价于 Excel 等办公软件持有文件
            self.assertTrue(is_file_in_use(path))

        self.assertFalse(is_file_in_use(path))


if __name__ == "__main__":
    unittest.main()
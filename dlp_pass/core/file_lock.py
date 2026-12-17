"""Windows 文件占用检测。

背景
----
用户双击打开的 Excel / WPS / Word 文件会被办公软件长期持有句柄。
此时文本内容往往还能读取（共享读），但原地解密覆盖需要重命名替换目标
文件，Windows 会以「共享冲突」拒绝，最终只表现为笼统的「解密失败」。

本模块集中提供两件事：

- :func:`is_file_in_use`：按「重命名 / 删除目标文件所需的最小权限」
  （Windows ``DELETE`` 访问）探测文件是否被其他进程占用；
- :func:`busy_message` / :data:`BUSY_HINT`：界面、日志与命令行共用的
  可操作错误文案（提示用户关闭正在打开该文件的程序）。

非 Windows 平台没有等价的强制共享锁语义，检测直接返回「未占用」，
保证单元测试与命令行在其它平台可正常运行。
"""

from __future__ import annotations

import os
from pathlib import Path

# Windows 错误码：文件被其他进程占用 / 区域被锁定
_ERROR_SHARING_VIOLATION = 32
_ERROR_LOCK_VIOLATION = 33

# CreateFileW 参数：重命名 / 删除目标文件所需的最小访问权限为 DELETE
_DELETE = 0x00010000
_FILE_SHARE_READ = 0x00000001
_FILE_SHARE_WRITE = 0x00000002
_FILE_SHARE_DELETE = 0x00000004
_OPEN_EXISTING = 3
_FILE_FLAG_BACKUP_SEMANTICS = 0x02000000

# 统一错误文案片段：界面弹窗 / 日志 / 测试按此识别「文件被占用」
BUSY_HINT = "文件正被其他程序占用"


def busy_message(target: Path | str) -> str:
    """生成「文件被占用」的可操作错误文案（界面单元格与日志共用）。"""
    name = Path(target).name
    return (
        f"{BUSY_HINT}（通常是在 Excel / WPS / Word 等程序中打开）：{name}。"
        "请先关闭该文件，再重试解密。"
    )


def is_sharing_violation(exc: BaseException) -> bool:
    """异常是否表示「文件被其他进程占用」（Windows ``winerror`` 32 / 33）。"""
    if not isinstance(exc, OSError):
        return False
    return getattr(exc, "winerror", None) in (
        _ERROR_SHARING_VIOLATION,
        _ERROR_LOCK_VIOLATION,
    )


def is_file_in_use(target: Path | str) -> bool:
    """文件是否正被其他进程占用到无法替换。

    检测方式：以 ``DELETE`` 访问权限 + 全部共享模式打开目标文件——这正好是
    ``os.replace`` / ``move /y`` 覆盖目标时需要的能力。任何未共享删除权限的
    进程（Excel / WPS 打开文件即如此）都会让本函数返回 ``True``；
    文件不存在、权限不足（如只读属性）或探测本身失败时返回 ``False``，
    避免把非占用问题误报为占用。
    """
    path = Path(target)
    try:
        if not path.exists():
            return False
    except OSError:
        return False

    if os.name != "nt":
        # 非 Windows 平台没有等价的强制共享锁语义（DLP 场景仅存在于 Windows），
        # 不把权限等问题误报为占用，交由后续正常流程给出错误。
        return False

    import ctypes
    from ctypes import wintypes

    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        create_file = kernel32.CreateFileW
        create_file.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.LPVOID,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.HANDLE,
        ]
        create_file.restype = wintypes.HANDLE
        close_handle = kernel32.CloseHandle
        close_handle.argtypes = [wintypes.HANDLE]
        close_handle.restype = wintypes.BOOL

        handle = create_file(
            str(path),
            _DELETE,
            _FILE_SHARE_READ | _FILE_SHARE_WRITE | _FILE_SHARE_DELETE,
            None,
            _OPEN_EXISTING,
            _FILE_FLAG_BACKUP_SEMANTICS,
            None,
        )
    except Exception:
        # 探测失败不阻断解密流程：按「未占用」继续，由后续替换结果决定错误文案
        return False

    if handle == ctypes.c_void_p(-1).value:
        try:
            error = ctypes.get_last_error()
        except Exception:
            return False
        return error in (_ERROR_SHARING_VIOLATION, _ERROR_LOCK_VIOLATION)
    try:
        close_handle(handle)
    except Exception:
        pass
    return False
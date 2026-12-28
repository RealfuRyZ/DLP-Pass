"""issue #2（Agile DGS）回归测试。

反馈环境：DGS.exe 1.1.0.20170120。实测只有伪装 excel.exe 能读到明文，
winword / powerpnt / gcad 等均读回与磁盘一致的密文。覆盖三项修复：

1. Agile DGS 固定密文头（36 字节魔数）的结构性判定——任意后缀都能定案，
   不再依赖后缀签名（.dxf / .mxd 等此前无签名会弃权放行密文）；
2. ``fallback_processes`` 配置解析；
3. 跨后缀备用进程：映射队列读回密文后，追加尝试「本次运行已验证进程」
   （自动学习）与配置的全局备用进程名，读取与落盘共用备用队列。

保持 Python 3.8 兼容（Win7 构建链同样运行本测试）。
"""

from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from dlp_pass.config import AppConfig
from dlp_pass.core.decrypt_service import DecryptService
from dlp_pass.core.models import DecryptTask
from dlp_pass.core.schemes import default_registry
from dlp_pass.core.schemes.base import Decision, HeadProbe
from dlp_pass.core.schemes.structural import AgileDgsScheme
from dlp_pass.core.source_reader import SourceReadError, SourceReader

from test_decrypt_inplace import (
    CIPHERTEXT,
    MARKER,
    FakeSubprocess,
    FakeVerifier,
    FakeWriters,
)

# 反馈者提供的 shi.xlsx 密文头部（12 个不同后缀样本前 36 字节完全一致）
DGS_SAMPLE_HEAD = bytes.fromhex(
    "17da5fa01633cd9abc5b6cbf14aa1e33"
    "7666ba667e0bacc1c0c7b1a19f325d61"
    "292b3a229cd1954735d00cf083dbe070"
)
PLAIN_DOCX = b"PK\x03\x04" + b"REAL OOXML PAYLOAD"


class AgileDgsSchemeTest(unittest.TestCase):
    """DGS 固定密文头判定（实测样本魔数）。"""

    def setUp(self):
        self.registry = default_registry(markers=(MARKER,))

    def test_sample_head_is_cipher_for_any_suffix(self):
        for suffix in (".xlsx", ".docx", ".pptx", ".dwg", ".dxf", ".mxd", ".unknown"):
            verdict = self.registry.decide(suffix, DGS_SAMPLE_HEAD, 11222)
            self.assertIs(verdict.decision, Decision.CIPHER, suffix)
            self.assertEqual(verdict.scheme, "agile-dgs")

    def test_plaintext_zip_not_claimed_by_dgs_scheme(self):
        verdict = AgileDgsScheme().detect(HeadProbe(".docx", PLAIN_DOCX, 100))
        self.assertIs(verdict.decision, Decision.ABSTAIN)
        self.assertIs(self.registry.decide(".docx", PLAIN_DOCX, 100).is_cipher, False)

    def test_corrupted_magic_abstains(self):
        corrupted = bytes([DGS_SAMPLE_HEAD[0] ^ 0xFF]) + DGS_SAMPLE_HEAD[1:]
        verdict = AgileDgsScheme().detect(HeadProbe(".xlsx", corrupted, 100))
        self.assertIs(verdict.decision, Decision.ABSTAIN)

    def test_short_head_abstains(self):
        verdict = AgileDgsScheme().detect(HeadProbe(".xlsx", DGS_SAMPLE_HEAD[:16], 16))
        self.assertIs(verdict.decision, Decision.ABSTAIN)


class NewPlaintextSignatureTest(unittest.TestCase):
    """issue #2 样本涉及的无签名后缀补全（.mxd / .dxf）。"""

    def setUp(self):
        self.registry = default_registry(markers=(MARKER,))

    def test_mxd_ole_signature(self):
        ole = bytes.fromhex("d0cf11e0a1b11ae1") + b"\x00" * 64
        self.assertIs(self.registry.decide(".mxd", ole, 2048).is_cipher, False)
        self.assertIs(self.registry.decide(".mxd", DGS_SAMPLE_HEAD, 2048).is_cipher, True)

    def test_dxf_ascii_text_is_plain(self):
        ascii_dxf = b"  0\r\nSECTION\r\n  2\r\nHEADER\r\n  9\r\n$ACADVER\r\n"
        self.assertIs(self.registry.decide(".dxf", ascii_dxf, 4096).is_cipher, False)

    def test_dxf_binary_signature(self):
        binary_dxf = b"AutoCAD Binary DXF\r\n\x1a\x00" + b"\x00" * 32
        self.assertIs(self.registry.decide(".dxf", binary_dxf, 4096).is_cipher, False)

    def test_dxf_random_bytes_is_cipher(self):
        self.assertIs(self.registry.decide(".dxf", DGS_SAMPLE_HEAD, 4096).is_cipher, True)


class FallbackProcessesConfigTest(unittest.TestCase):
    """config.json ``fallback_processes`` 解析。"""

    def test_list(self):
        config = AppConfig._from_dict({"fallback_processes": ["excel", " winword ", ""]})
        self.assertEqual(config.fallback_processes, ("excel", "winword"))

    def test_comma_string(self):
        config = AppConfig._from_dict({"fallback_processes": "excel, winword"})
        self.assertEqual(config.fallback_processes, ("excel", "winword"))

    def test_default_empty(self):
        self.assertEqual(AppConfig().fallback_processes, ())
        self.assertEqual(AppConfig._from_dict({}).fallback_processes, ())

    def test_invalid_entries_ignored(self):
        config = AppConfig._from_dict({"fallback_processes": [None, 123, "excel"]})
        self.assertEqual(config.fallback_processes, ("None", "123", "excel"))


class _FakeSession:
    """read_file 返回固定字节的伪装会话替身。"""

    def __init__(self, payload):
        self._payload = payload
        self.calls = 0

    def read_file(self, path):
        self.calls += 1
        return self._payload


class SourceReaderFallbackTest(unittest.TestCase):
    """映射队列失败后按备用队列重试（issue #2 核心读取链路）。"""

    def _reader(self):
        reader = SourceReader(MARKER)
        reader._read_via_cmd = lambda p: None
        reader._read_via_python = lambda p: None
        return reader

    def _source(self, tmp):
        path = tmp / "样本.docx"
        path.write_bytes(CIPHERTEXT)
        return path

    def test_fallback_reads_plaintext_and_records_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = self._source(Path(tmp))
            sessions = {
                "winword": _FakeSession(CIPHERTEXT),
                "excel": _FakeSession(PLAIN_DOCX),
            }
            proven = []
            data = self._reader().read(
                source,
                process_queue=["winword"],
                acquire_session=lambda name: sessions.get(name),
                fallback_queue=["excel"],
                record_success=proven.append,
            )
            self.assertEqual(data, PLAIN_DOCX)
            self.assertEqual(proven, ["excel"])
            self.assertEqual(sessions["winword"].calls, 1)
            self.assertEqual(sessions["excel"].calls, 1)

    def test_fallback_deduplicates_main_queue(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = self._source(Path(tmp))
            sessions = {"excel": _FakeSession(CIPHERTEXT)}
            with self.assertRaises(SourceReadError):
                self._reader().read(
                    source,
                    process_queue=["excel"],
                    acquire_session=lambda name: sessions.get(name),
                    fallback_queue=["excel"],
                )
            self.assertEqual(sessions["excel"].calls, 1)  # 同名进程不重复尝试

    def test_main_queue_success_skips_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = self._source(Path(tmp))
            sessions = {
                "winword": _FakeSession(PLAIN_DOCX),
                "excel": _FakeSession(PLAIN_DOCX),
            }
            proven = []
            data = self._reader().read(
                source,
                process_queue=["winword"],
                acquire_session=lambda name: sessions.get(name),
                fallback_queue=["excel"],
                record_success=proven.append,
            )
            self.assertEqual(data, PLAIN_DOCX)
            self.assertEqual(proven, ["winword"])
            self.assertEqual(sessions["excel"].calls, 0)

    def test_all_cipher_error_mentions_fallback_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = self._source(Path(tmp))
            with self.assertRaises(SourceReadError) as ctx:
                self._reader().read(
                    source,
                    process_queue=["winword"],
                    acquire_session=lambda name: _FakeSession(CIPHERTEXT),
                    fallback_queue=["excel"],
                )
            message = str(ctx.exception)
            self.assertIn("与磁盘密文完全一致", message)
            self.assertIn("fallback_processes", message)


class _PerSuffixMapping:
    """按后缀返回不同进程队列的映射替身。"""

    def __init__(self, queues):
        self._queues = queues
        self.version = "test"

    def get_process_queue(self, suffix):
        return list(self._queues[suffix])


class CrossSuffixFallbackServiceTest(unittest.TestCase):
    """DecryptService 集成：自动学习 + 配置备用，读取与落盘共用备用队列。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="dlp-issue2-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        FakeSubprocess.OUTPUTS = {}
        FakeSubprocess.READ_OUTPUTS = {}
        FakeSubprocess.created = []
        FakeSubprocess.processes = []
        self._patcher = mock.patch(
            "dlp_pass.core.decrypt_service.subprocess", FakeSubprocess
        )
        self._patcher.start()
        self.addCleanup(self._patcher.stop)

    def _reader(self):
        reader = SourceReader(MARKER)
        reader._read_via_cmd = lambda p: None
        reader._read_via_python = lambda p: None
        return reader

    def _service(self, queues, fallback=()):
        return DecryptService(
            mapping=_PerSuffixMapping(queues),
            verifier=FakeVerifier(),
            writer_factory=FakeWriters(),
            source_reader=self._reader(),
            fallback_processes=fallback,
        )

    def _task(self, name, suffix):
        source = self.tmp / name
        source.write_bytes(CIPHERTEXT)
        return DecryptTask(source=source, output=self.tmp / "out" / name, suffix=suffix)

    def test_proven_process_learned_from_xlsx_reused_for_docx(self):
        FakeSubprocess.READ_OUTPUTS["excel"] = PLAIN_DOCX
        FakeSubprocess.OUTPUTS["excel"] = PLAIN_DOCX
        FakeSubprocess.READ_OUTPUTS["winword"] = CIPHERTEXT
        FakeSubprocess.READ_OUTPUTS["wps"] = CIPHERTEXT
        FakeSubprocess.OUTPUTS["winword"] = CIPHERTEXT  # 落盘即被转加密
        service = self._service({".xlsx": ["excel"], ".docx": ["winword", "wps"]})

        first = service.decrypt_file(self._task("表.xlsx", ".xlsx"))
        self.assertTrue(first.success, first.error)
        self.assertEqual(first.process_name, "excel")

        second = service.decrypt_file(self._task("文.docx", ".docx"))
        service.close()
        self.assertTrue(second.success, second.error)
        self.assertEqual(second.process_name, "excel")  # 借用已验证进程落盘
        self.assertEqual((self.tmp / "out" / "文.docx").read_bytes(), PLAIN_DOCX)

    def test_config_fallback_works_without_prior_learning(self):
        FakeSubprocess.READ_OUTPUTS["winword"] = CIPHERTEXT
        FakeSubprocess.READ_OUTPUTS["excel"] = PLAIN_DOCX
        FakeSubprocess.OUTPUTS["excel"] = PLAIN_DOCX
        service = self._service({".docx": ["winword"]}, fallback=["excel"])

        outcome = service.decrypt_file(self._task("文.docx", ".docx"))
        service.close()
        self.assertTrue(outcome.success, outcome.error)
        self.assertEqual(outcome.process_name, "excel")
        self.assertEqual((self.tmp / "out" / "文.docx").read_bytes(), PLAIN_DOCX)

    def test_no_fallback_keeps_original_failure_message(self):
        FakeSubprocess.READ_OUTPUTS["winword"] = CIPHERTEXT
        service = self._service({".docx": ["winword"]})

        outcome = service.decrypt_file(self._task("文.docx", ".docx"))
        service.close()
        self.assertFalse(outcome.success)
        self.assertIn("与磁盘密文完全一致", outcome.error)
        self.assertIn("fallback_processes", outcome.error)


if __name__ == "__main__":
    unittest.main()

"""结构性厂商方案接入模板（有固定魔数 / 偏移 / 尾部签名时用）。

与「标识串方案」（可在 config.json 加一行，零代码）相比，本模块用于
密文有稳定二进制结构、但无明文标识串的情况。新增一个厂商 = 复制一个
类并实现 ``detect``，加 ``@registry_register`` 装饰即接入，核心流程不动::

    from .base import HeadProbe, Scheme, Verdict, register
    @register
    class VendorXScheme(Scheme):
        name = "vendor-x"
        priority = 20                       # 介于标识串(10)与通用签名(30)之间

        def detect(self, probe: HeadProbe) -> Verdict:
            if probe.head[0x200:0x204] == b"\\xXX\\xXX\\xXX\\xXX":
                return self.cipher("vendor-x 偏移 0x200 魔数命中")
            return self.abstain()

艾特盾（issue #1）当前由通用 format-signature + ecb-repetition 两级即可
覆盖；若日后拿到更精确的跨文件稳定结构特征，在此补一个 VendorScheme。

保持 Python 3.8 兼容。
"""

from __future__ import annotations

from .base import HeadProbe, Scheme, Verdict, register

# Agile DGS（issue #2，DGS.exe 1.1.0.20170120）透明加密固定头：
# 12 个不同后缀的实测密文样本前 36 字节完全一致；其后为 1024 字节头区
# （36..67 与 140..171 为每文件字段，其余跨文件固定），1024 字节之后
# 是与明文等长的流式密文体。魔数命中即可定案，无需依赖后缀签名。
_DGS_MAGIC = bytes.fromhex(
    "17da5fa01633cd9abc5b6cbf14aa1e33"
    "7666ba667e0bacc1c0c7b1a19f325d61"
    "292b3a22"
)


@register
class AgileDgsScheme(Scheme):
    """Agile DGS 固定密文头识别（issue #2 反馈者提供的实测样本）。"""

    name = "agile-dgs"
    priority = 20

    def detect(self, probe: HeadProbe) -> Verdict:
        if probe.head[: len(_DGS_MAGIC)] == _DGS_MAGIC:
            return self.cipher("Agile DGS 固定密文头命中（36 字节魔数 + 1024 字节头区）")
        return self.abstain()

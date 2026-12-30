"""源文件读取。"""

from __future__ import annotations

import hashlib
from pathlib import Path

from ..ir.model import SourceFile


def read_source(path: Path, uri: str, format_name: str) -> SourceFile:
    """读取一个源文件；解码错误与读取错误由调用方转换为诊断。"""

    data = path.read_bytes()
    text = data.decode("utf-8-sig")
    return SourceFile(
        uri=uri,
        format=format_name,
        text=text,
        hash=hashlib.sha256(data).hexdigest(),
        encoding="utf-8",
    )

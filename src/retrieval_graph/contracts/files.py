"""Validate upload metadata and size without importing document parsers."""

from pathlib import PurePosixPath

from retrieval_graph.errors import AppError


def validate_file(filename: str, content: bytes, settings) -> tuple[str, str]:
    """Accept bounded supported originals using only their basename."""
    name = PurePosixPath(filename.replace("\\", "/")).name
    kind = PurePosixPath(name).suffix.lower().lstrip(".")
    if not name or len(name) > 255 or kind not in {"pdf", "md", "txt"}:
        raise AppError("INVALID_FILE", "只支持文件名不超过 255 字符的 PDF、MD、TXT。", 422)
    if not content:
        raise AppError("EMPTY_FILE", "文件为空。", 422)
    if len(content) > settings.max_file_bytes:
        raise AppError("FILE_TOO_LARGE", "文件超过大小限制。", 413)
    return name, kind

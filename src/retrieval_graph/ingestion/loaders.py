"""Bounded, text-only PDF/Markdown/TXT loading."""

import io
import re
from hashlib import sha256
from pathlib import PurePosixPath

from langchain_core.documents import Document
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from retrieval_graph.errors import AppError
from retrieval_graph.settings import Settings


def validate_file(filename: str, content: bytes, settings: Settings) -> tuple[str, str]:
    """Use the basename only; never write using the supplied filename."""
    name = PurePosixPath(filename.replace("\\", "/")).name
    kind = PurePosixPath(name).suffix.lower().lstrip(".")
    if not name or len(name) > 255 or kind not in {"pdf", "md", "txt"}:
        raise AppError(
            "INVALID_FILE", "只支持文件名不超过 255 字符的 PDF、MD、TXT。", 422
        )
    if not content:
        raise AppError("EMPTY_FILE", "文件为空。", 422)
    if len(content) > settings.max_file_bytes:
        raise AppError("FILE_TOO_LARGE", "文件超过大小限制。", 413)
    return name, kind


def load_pages(
    content: bytes, kind: str, settings: Settings
) -> list[tuple[int | None, str]]:
    """Reject encrypted/scanned PDFs and decoding errors explicitly."""
    pages: list[tuple[int | None, str]] = []
    try:
        if kind == "pdf":
            if not content.startswith(b"%PDF-"):
                raise AppError("INVALID_PDF", "PDF 文件格式无效。", 422)
            reader = PdfReader(io.BytesIO(content))
            if reader.is_encrypted:
                raise AppError("ENCRYPTED_PDF", "本批次不支持加密 PDF。", 422)
            if len(reader.pages) > settings.max_pdf_pages:
                raise AppError("TOO_MANY_PAGES", "PDF 页数超过限制。", 422)
            total = 0
            for index, page in enumerate(reader.pages, 1):
                text = page.extract_text() or ""
                total += len(text)
                if total > settings.max_document_chars:
                    raise AppError("TEXT_TOO_LARGE", "文档文本量超过限制。", 422)
                pages.append((index, text))
        else:
            text = content.decode("utf-8-sig")
            if "\x00" in text:
                raise AppError("INVALID_TEXT", "文件包含无效文本字符。", 422)
            pages = [(None, text)]
        if sum(len(text) for _, text in pages) > settings.max_document_chars:
            raise AppError("TEXT_TOO_LARGE", "文档文本量超过限制。", 422)
        normalized = [
            (page, re.sub(r"[ \t]+\n", "\n", text.replace("\r\n", "\n")).strip())
            for page, text in pages
        ]
        if not any(text for _, text in normalized):
            raise AppError(
                "NO_EXTRACTABLE_TEXT",
                "没有可提取文本；扫描 PDF 需要后续 OCR 支持。",
                422,
            )
        return normalized
    except AppError:
        raise
    except (UnicodeDecodeError, PdfReadError, ValueError, KeyError, TypeError):
        raise AppError(
            "INVALID_FILE", "文件无法解析；MD/TXT 请使用 UTF-8 编码。", 422
        ) from None


def make_chunks(
    pages: list[tuple[int | None, str]],
    document_id: str,
    user: str,
    filename: str,
    generation: str,
    settings: Settings,
) -> list[Document]:
    """Keep page boundaries and stable IDs; generation only fences vector writes."""
    if settings.chunk_strategy == "structure":
        from retrieval_graph.ingestion.structure import structure_chunks

        return structure_chunks(
            pages, document_id, user, filename, generation, settings
        )
    docs: list[Document] = []
    for page, text in pages:
        offset = 0
        while offset < len(text):
            end = min(offset + settings.chunk_size, len(text))
            byte_limit = settings.embedding_max_input_bytes
            if byte_limit and len(text[offset:end].encode("utf-8")) > byte_limit:
                shortened = (
                    text[offset:end]
                    .encode("utf-8")[:byte_limit]
                    .decode("utf-8", errors="ignore")
                )
                if not shortened:
                    raise AppError(
                        "EMBEDDING_INPUT_TOO_LONG", "向量化字节上限过小。", 422
                    )
                end = offset + len(shortened)
            piece = text[offset:end].strip()
            if piece:
                index = len(docs)
                identity = f"{document_id}:chars-v1:{settings.chunk_size}:{settings.chunk_overlap}:{index}:{page}:{sha256(piece.encode()).hexdigest()}"
                docs.append(
                    Document(
                        page_content=piece,
                        metadata={
                            "document_id": document_id,
                            "chunk_id": sha256(identity.encode()).hexdigest()[:32],
                            "user_id": user,
                            "filename": filename,
                            "generation": generation,
                            "page_number": page,
                            "chunk_index": index,
                            "chunking_strategy": "chars",
                            "chunking_version": settings.chunking_version,
                            "section_path": [],
                        },
                    )
                )
            if end == len(text):
                break
            offset = max(offset + 1, end - settings.chunk_overlap)
    return docs

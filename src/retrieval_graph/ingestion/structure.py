"""Split Markdown sections and natural text while keeping atomic blocks intact."""

import re
from hashlib import sha256
from pathlib import PurePosixPath
from typing import Iterator

from langchain_core.documents import Document

from retrieval_graph.errors import AppError
from retrieval_graph.settings import Settings

HEADING = re.compile(r"^ {0,3}(#{1,6})(?:\s+(.+?)\s*#*\s*|\s*)$")
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
TABLE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*$")


def sections(text: str, markdown: bool) -> Iterator[tuple[list[str], str, bool]]:
    """Yield ordinary text and complete fence/table blocks with their heading path."""
    if not markdown:
        yield [], text, False
        return
    lines = text.splitlines(keepends=True)
    headings: list[tuple[int, str]] = []
    ordinary: list[str] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        path = [title for _, title in headings]
        fence = FENCE.match(line.rstrip("\r\n"))
        table = (
            index + 1 < len(lines)
            and "|" in line
            and TABLE.match(lines[index + 1].strip())
        )
        heading = HEADING.match(line.rstrip("\r\n"))
        if fence or table or heading:
            if ordinary:
                yield path, "".join(ordinary), False
                ordinary = []
        if fence:
            block = [line]
            index += 1
            marker = fence.group(1)
            closed = False
            while index < len(lines):
                block.append(lines[index])
                end = FENCE.match(lines[index].rstrip("\r\n"))
                index += 1
                if (
                    end
                    and end.group(1)[0] == marker[0]
                    and len(end.group(1)) >= len(marker)
                    and not end.group(2).strip()
                ):
                    closed = True
                    break
            if not closed:
                raise AppError(
                    "UNCLOSED_CODE_BLOCK",
                    "Markdown代码围栏未闭合，请修正文档后导入。",
                    422,
                )
            yield path, "".join(block), True
            continue
        if table:
            block = [lines[index], lines[index + 1]]
            index += 2
            while index < len(lines) and "|" in lines[index] and lines[index].strip():
                block.append(lines[index])
                index += 1
            yield path, "".join(block), True
            continue
        if heading:
            level, title = len(heading.group(1)), (heading.group(2) or "").strip()
            headings = [(depth, value) for depth, value in headings if depth < level]
            if title:
                headings.append((level, title))
            ordinary.append(line)
        else:
            ordinary.append(line)
        index += 1
    if ordinary:
        yield [title for _, title in headings], "".join(ordinary), False


def pieces(text: str, size: int, overlap: int, byte_limit: int) -> Iterator[str]:
    """Prefer paragraph/sentence boundaries and always advance under byte limits."""
    offset = 0
    while offset < len(text):
        end = min(offset + size, len(text))
        if byte_limit and len(text[offset:end].encode()) > byte_limit:
            end = offset + len(
                text[offset:end].encode()[:byte_limit].decode("utf-8", errors="ignore")
            )
        if end <= offset:
            raise AppError(
                "EMBEDDING_INPUT_TOO_LONG", "字节上限无法容纳当前文本。", 422
            )
        if end < len(text):
            floor = offset + max(1, (end - offset) // 2)
            for separator in ("\n\n", "\n", "。", "！", "？", ". ", "; ", "，", " "):
                position = text.rfind(separator, floor, end)
                if position >= floor:
                    end = position + len(separator)
                    break
        piece = text[offset:end].strip()
        if piece:
            yield piece
        if end == len(text):
            return
        effective_overlap = min(overlap, max(0, (end - offset) // 3))
        offset = max(offset + 1, end - effective_overlap)


def structure_chunks(
    pages: list[tuple[int | None, str]],
    document_id: str,
    user: str,
    filename: str,
    generation: str,
    settings: Settings,
) -> list[Document]:
    """Keep page and heading provenance without claiming semantic model splitting."""
    docs: list[Document] = []
    markdown = PurePosixPath(filename).suffix.lower() == ".md"
    version = settings.chunking_version_for(
        PurePosixPath(filename).suffix.lower().lstrip(".")
    )
    for page, text in pages:
        for path, content, atomic in sections(text, markdown):
            prefix = "[章节：" + " / ".join(path) + "]\n" if path else ""
            available = settings.chunk_size - len(prefix)
            byte_limit = settings.embedding_max_input_bytes
            available_bytes = byte_limit - len(prefix.encode()) if byte_limit else 0
            if available <= 0 or (byte_limit and available_bytes <= 0):
                raise AppError(
                    "HEADING_TOO_LONG", "章节路径超过块预算，请调整标题或块大小。", 422
                )
            if atomic:
                chunk = prefix + content.strip()
                if len(chunk) > settings.chunk_size or (
                    byte_limit and len(chunk.encode()) > byte_limit
                ):
                    raise AppError(
                        "STRUCTURE_BLOCK_TOO_LARGE",
                        "代码块或表格超过单块预算，请调整预算或预处理；未截断原文。",
                        422,
                    )
                fragments = [content.strip()]
            else:
                fragments = list(
                    pieces(content, available, settings.chunk_overlap, available_bytes)
                )
            for fragment in fragments:
                body = prefix + fragment
                index = len(docs)
                identity = f"{document_id}:{version}:{index}:{page}:{path}:{sha256(body.encode()).hexdigest()}"
                docs.append(
                    Document(
                        page_content=body,
                        metadata={
                            "document_id": document_id,
                            "chunk_id": sha256(identity.encode()).hexdigest()[:32],
                            "user_id": user,
                            "filename": filename,
                            "generation": generation,
                            "page_number": page,
                            "chunk_index": index,
                            "section_path": path,
                            "chunking_strategy": "structure",
                            "chunking_version": version,
                        },
                    )
                )
    return docs

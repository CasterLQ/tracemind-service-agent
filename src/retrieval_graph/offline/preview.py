"""Parse once and preserve complete structured chunks for later construction."""

from hashlib import sha256

from retrieval_graph.ingestion.loaders import load_pages, make_chunks
from retrieval_graph.ingestion.profiles import IngestProfile
from retrieval_graph.storage.processing import fingerprint


def prepare_source(source, settings):
    """Return a complete private artifact with a bounded public preview."""
    options = IngestProfile.model_validate(source.profile).settings_for(settings)
    pages = load_pages(source.content, source.profile["source_type"], options)
    chunks = make_chunks(pages, source.source_id, "kb:" + source.knowledge_base_id, source.filename, "0" * 32, options)
    warnings = []
    empty_pages = [number for number, text in pages if not text]
    if empty_pages:
        warnings.append("存在无文本页，请核对原件。")
    if any("\ufffd" in text for _, text in pages):
        warnings.append("存在替换字符，请核对原件编码。")
    return {
        "source_id": source.source_id, "sha256": sha256(source.content).hexdigest(),
        "profile_hash": fingerprint(source.profile), "filename": source.filename,
        "pages": len(pages), "empty_pages": empty_pages,
        "characters": sum(len(text) for _, text in pages), "chunk_count": len(chunks),
        "warnings": warnings, "preview_truncated": len(chunks) > 20,
        "chunks": [{"text": doc.page_content, "page_number": doc.metadata.get("page_number"), "section_path": doc.metadata.get("section_path", []), "chunk_index": doc.metadata["chunk_index"]} for doc in chunks[:20]],
        "prepared_chunks": [{"text": doc.page_content, "metadata": doc.metadata} for doc in chunks],
    }

"""One authorization and pinned-index policy for management and query callers."""

from sqlalchemy import select

from retrieval_graph.auth_service import require_active
from retrieval_graph.errors import AppError
from retrieval_graph.storage.knowledge import LibraryRow, MemberRow
from retrieval_graph.storage.versions import VersionRow


async def access(session, user, kb, permission="read", *, lock=False):
    """Acquire account/session before library, then inspect membership."""
    await require_active(session)
    query = select(LibraryRow).where(
        LibraryRow.knowledge_base_id == kb, LibraryRow.status == "active"
    )
    library = await session.scalar(query.with_for_update().execution_options(populate_existing=True) if lock else query)
    member = None
    if library:
        membership = select(MemberRow).where(MemberRow.knowledge_base_id == kb, MemberRow.user_id == user)
        member = await session.scalar(membership.with_for_update().execution_options(populate_existing=True) if lock else membership)
    if library is None or member is None:
        raise AppError("NOT_FOUND", "知识库不存在或不可访问。", 404)
    allowed = {
        "read": {"reader", "editor", "admin"},
        "write": {"editor", "admin"},
        "admin": {"admin"},
    }
    if member.role not in allowed[permission]:
        raise AppError("FORBIDDEN", "当前知识库角色没有此操作权限。", 403)
    return library, member.role


async def library_index(session, user, kb, namespace=None):
    """Resolve a server-pinned index without following later publications."""
    library, _ = await access(session, user, kb, lock=True)
    index = namespace or library.published_index or kb
    if index != kb:
        version = await session.get(VersionRow, index)
        if version is None or version.knowledge_base_id != kb:
            raise AppError("ACTION_STALE", "知识版本不可访问，请重新发起。", 409)
    return index

"""Separate knowledge ownership from private member conversation identities."""

import re
from contextvars import ContextVar
from hashlib import sha256

index_scope: ContextVar[tuple[str, str] | None] = ContextVar("knowledge_index_scope", default=None)
knowledge_actor: ContextVar[str | None] = ContextVar("knowledge_actor", default=None)


def knowledge_owner(user: str) -> str:
    """Resolve only server-generated conversation principals to a library owner."""
    match = re.fullmatch(r"kbs:([a-f0-9]{32}):[a-f0-9]{32}", user)
    owner = "kb:" + match[1] if match else user
    binding = index_scope.get()
    return "kb:" + binding[1] if binding and owner == "kb:" + binding[0] else owner


def session_owner(library: str, user: str) -> str:
    """Keep each member's timeline private inside one explicitly authorized library."""
    return f"kbs:{library}:{sha256(user.encode()).hexdigest()[:32]}"


def restore_index(user: str, namespace: str | None) -> None:
    """Rebind after a locking read finds the actual idempotent conversation."""
    match = re.fullmatch(r"kbs:([a-f0-9]{32}):[a-f0-9]{32}",user)
    binding = index_scope.get()
    if match and binding and binding[0] == match[1]:
        index_scope.set((match[1],namespace or match[1]))

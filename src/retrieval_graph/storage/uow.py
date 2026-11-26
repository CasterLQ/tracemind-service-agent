"""Task-owned units of work shared by cooperating repositories."""

import asyncio
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from retrieval_graph.errors import AppError


@dataclass
class Transaction:
    """Never let a copied ContextVar share an AsyncSession across tasks."""

    session: Any
    task: Any
    active: bool = True
    failed: bool = False


class UnitOfWork:
    """Commit once at the outer application boundary; nested failures roll back."""

    def __init__(self, sessions):
        self.sessions = sessions
        self.current = ContextVar("tracemind_uow", default=None)

    @asynccontextmanager
    async def open(self, validate, *, timeout):
        transaction = self.current.get()
        if transaction is not None and transaction.active:
            if transaction.task is not asyncio.current_task():
                raise RuntimeError("Do not spawn repository work inside a UnitOfWork")
            if transaction.failed:
                raise AppError("STORAGE_UNAVAILABLE", "事务已回滚，请重试整个操作。")
            try:
                await validate(transaction.session)
                yield transaction.session
            except BaseException:
                transaction.failed = True
                raise
            return
        try:
            async with asyncio.timeout(timeout):
                async with self.sessions() as session, session.begin():
                    transaction = Transaction(session, asyncio.current_task())
                    token = self.current.set(transaction)
                    try:
                        await validate(session)
                        yield session
                        if transaction.failed:
                            raise AppError(
                                "STORAGE_UNAVAILABLE", "事务未完成，所有修改已回滚。"
                            )
                    finally:
                        transaction.active = False
                        self.current.reset(token)
        except IntegrityError:
            raise
        except (SQLAlchemyError, TimeoutError):
            raise AppError(
                "STORAGE_UNAVAILABLE", "元数据存储不可用或操作超时。"
            ) from None

    def assert_external_allowed(self):
        """Fail before slow external work can extend an application transaction."""
        transaction = self.current.get()
        if transaction is not None and transaction.active:
            raise RuntimeError("External work must run outside a UnitOfWork")

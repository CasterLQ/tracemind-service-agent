"""Authenticate explicit accounts and revoke sessions without signing secrets."""

import asyncio
import getpass
import hashlib
import hmac
import re
import secrets
from contextvars import ContextVar
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from retrieval_graph.errors import AppError
from retrieval_graph.storage.accounts import AccountRow, AuditRow, AuthSessionRow
from retrieval_graph.storage.models import utcnow
from retrieval_graph.storage.sql import MetadataStore

auth_context: ContextVar[tuple[str,str] | None] = ContextVar('authenticated_session',default=None)


async def require_active(session: AsyncSession) -> None:
    """Recheck the request's session inside protected write/delivery boundaries."""
    identity=auth_context.get()
    if identity is None:
        return
    user,digest=identity
    account=await session.scalar(select(AccountRow).where(AccountRow.user_id == user).with_for_update())
    row=await session.scalar(select(AuthSessionRow).where(AuthSessionRow.token_digest == digest).with_for_update())
    if account is None or not account.enabled or row is None or row.user_id != user or row.credential_version != account.credential_version or row.expires_at <= utcnow():
        raise AppError('UNAUTHENTICATED','登录已撤销或过期，请重新登录。',401)


def audit(session: AsyncSession, actor: str, action: str, resource: str, **details: object) -> None:
    """Append security metadata within the protected mutation transaction."""
    session.add(AuditRow(audit_id=uuid4().hex,actor_id=actor,action=action,resource_id=resource,details=details))


def password_hash(password: str, salt: str | None = None) -> str:
    """Derive a bounded scrypt hash using a fresh random salt."""
    salt = salt or secrets.token_hex(16)
    key=hashlib.scrypt(password.encode(),salt=bytes.fromhex(salt),n=16384,r=8,p=1,dklen=32)
    return f"scrypt-v1${salt}${key.hex()}"


def verify(password: str, encoded: str) -> bool:
    """Compare the full derived record without exposing hash details."""
    try:
        scheme,salt,_=encoded.split('$')
        return scheme == 'scrypt-v1' and hmac.compare_digest(password_hash(password,salt),encoded)
    except (ValueError,TypeError):
        return False


class AuthService:
    """Use locked credential generations for login and revocation."""

    def __init__(self, metadata: MetadataStore):
        """Share the authoritative SQL transaction boundary."""
        self.metadata=metadata

    async def provision(self, user: str, password: str | None, *, enabled: bool = True) -> None:
        """Provision locally; password reset and disable revoke every old session."""
        if not re.fullmatch(r'[a-z0-9_-]{1,128}',user):
            raise AppError('INVALID_IDENTITY','用户ID格式无效。',422)
        if password is not None and not 14 <= len(password) <= 256:
            raise AppError('WEAK_PASSWORD','密码长度须为14到256字符。',422)
        encoded=await asyncio.to_thread(password_hash,password) if password else None
        async with self.metadata.session() as session:
            row=await session.scalar(select(AccountRow).where(AccountRow.user_id == user).with_for_update())
            if row is None:
                if encoded is None:
                    raise AppError('NOT_FOUND','账号不存在。',404)
                row=AccountRow(user_id=user,password_hash=encoded,credential_version=1,enabled=enabled,failed_attempts=0)
                session.add(row)
            else:
                if encoded:
                    row.password_hash=encoded
                row.enabled=enabled
                row.credential_version+=1
                row.failed_attempts,row.locked_until=0,None
            row.updated_at=utcnow()
            await session.execute(delete(AuthSessionRow).where(AuthSessionRow.user_id == user))
            audit(session,'local_operator','account_provision',user,enabled=enabled)

    async def login(self, user: str, password: str) -> dict[str,object]:
        """Commit lockout counters before returning a generic authentication error."""
        async with self.metadata.session() as session:
            row=await session.get(AccountRow,user)
            encoded=row.password_hash if row else 'scrypt-v1$'+'00'*16+'$'+'00'*32
        valid=await asyncio.to_thread(verify,password,encoded)
        token='tm_'+secrets.token_urlsafe(32)
        now=utcnow()
        expiry=now+timedelta(hours=self.metadata.settings.auth_session_hours)
        accepted=False
        async with self.metadata.session() as session:
            row=await session.scalar(select(AccountRow).where(AccountRow.user_id == user).with_for_update())
            if row and row.enabled and (not row.locked_until or row.locked_until <= now):
                if valid and hmac.compare_digest(row.password_hash,encoded):
                    row.failed_attempts,row.locked_until=0,None
                    await session.execute(delete(AuthSessionRow).where(AuthSessionRow.user_id == user,AuthSessionRow.expires_at <= now))
                    live=(await session.scalars(select(AuthSessionRow).where(AuthSessionRow.user_id == user).order_by(AuthSessionRow.created_at))).all()
                    for old in live[:-9]:
                        await session.delete(old)
                    session.add(AuthSessionRow(token_digest=hashlib.sha256(token.encode()).hexdigest(),user_id=user,credential_version=row.credential_version,expires_at=expiry))
                    audit(session,user,'login',user)
                    accepted=True
                else:
                    row.failed_attempts+=1
                    if row.failed_attempts >= 5:
                        row.locked_until=now+timedelta(minutes=15)
                        row.failed_attempts=0
                    audit(session,user,'login_failed',user)
        if not accepted:
            raise AppError('UNAUTHENTICATED','账号、密码无效或暂时锁定。',401)
        return {'access_token':token,'token_type':'bearer','expires_at':expiry.isoformat()+'Z','user_id':user}

    async def authenticate(self, token: str) -> str:
        """Check account state, generation and expiry for every API request."""
        if not re.fullmatch(r'tm_[A-Za-z0-9_-]{43}',token):
            raise AppError('UNAUTHENTICATED','登录已失效，请重新登录。',401)
        async with self.metadata.session() as session:
            row=await session.get(AuthSessionRow,hashlib.sha256(token.encode()).hexdigest())
            account=await session.get(AccountRow,row.user_id) if row else None
            if row is None or account is None or not account.enabled or row.credential_version != account.credential_version or row.expires_at <= utcnow():
                raise AppError('UNAUTHENTICATED','登录已失效，请重新登录。',401)
            return row.user_id

    async def logout(self, user: str, token: str) -> None:
        """Revoke just this session while retaining an audit fact."""
        async with self.metadata.session() as session:
            await session.execute(delete(AuthSessionRow).where(AuthSessionRow.user_id == user,AuthSessionRow.token_digest == hashlib.sha256(token.encode()).hexdigest()))
            audit(session,user,'logout',user)


def main() -> None:
    """Read passwords from an interactive local terminal rather than argv."""
    import argparse

    from retrieval_graph.settings import Settings

    parser=argparse.ArgumentParser(description='Local account provisioning; never put passwords on the command line.')
    parser.add_argument('user_id')
    parser.add_argument('--disable',action='store_true')
    args=parser.parse_args()
    import sys
    if not args.disable and not sys.stdin.isatty():
        raise SystemExit("Use an interactive terminal; password input from pipes is disabled.")
    password=None
    if not args.disable:
        password=getpass.getpass('New password (14+ characters): ')
        if password != getpass.getpass('Confirm password: '):
            raise SystemExit('Password confirmation did not match.')
    async def run() -> None:
        metadata=MetadataStore(Settings())
        try:
            await AuthService(metadata).provision(args.user_id,password,enabled=not args.disable)
        except Exception:
            raise SystemExit('Account operation failed; check migration, input and storage. Details hidden.') from None
        finally:
            await metadata.engine.dispose()
    asyncio.run(run())
    print('Account updated; previous sessions revoked.')  # noqa: T201


if __name__ == '__main__':
    main()

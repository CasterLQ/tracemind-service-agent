"""Verify durable login, revocation and production authentication boundaries."""

import pytest
from pydantic import ValidationError

pytestmark = pytest.mark.anyio


async def test_login_logout_lockout_and_dev_token_disabled(client,runtime):
    from retrieval_graph.auth_service import AuthService

    runtime.settings.auth_mode='session'
    auth=AuthService(runtime.metadata)
    await auth.provision('alice','Synthetic-password-4-only')
    assert (await client.get('/api/knowledge-bases')).status_code == 401
    login=await client.post('/api/auth/login',json={'username':'alice','password':'Synthetic-password-4-only'})
    assert login.status_code == 200,login.text
    headers={'Authorization':'Bearer '+login.json()['access_token']}
    assert (await client.get('/api/knowledge-bases',headers=headers)).status_code == 200
    assert (await client.post('/api/auth/logout',headers=headers)).status_code == 200
    assert (await client.get('/api/knowledge-bases',headers=headers)).status_code == 401
    from hashlib import sha256

    from retrieval_graph.auth_service import auth_context
    from retrieval_graph.errors import AppError
    from retrieval_graph.knowledge_service import KnowledgeService, LibraryInput
    token=auth_context.set(('alice',sha256(login.json()['access_token'].encode()).hexdigest()))
    try:
        with pytest.raises(AppError,match='登录已撤销'):
            await KnowledgeService(runtime).create('alice',LibraryInput(name='must not be committed'))
    finally:
        auth_context.reset(token)
    for _ in range(5):
        bad=await client.post('/api/auth/login',json={'username':'alice','password':'incorrect-password'})
        assert bad.status_code == 401
    assert (await client.post('/api/auth/login',json={'username':'alice','password':'Synthetic-password-4-only'})).status_code == 401


async def test_password_rotation_revokes_existing_session(client,runtime):
    from retrieval_graph.auth_service import AuthService

    runtime.settings.auth_mode='session'
    auth=AuthService(runtime.metadata)
    await auth.provision('alice','Synthetic-password-4-only')
    result=await client.post('/api/auth/login',json={'username':'alice','password':'Synthetic-password-4-only'})
    headers={'Authorization':'Bearer '+result.json()['access_token']}
    await auth.provision('alice','Synthetic-password-new-4')
    assert (await client.get('/api/knowledge-bases',headers=headers)).status_code == 401


async def test_production_settings_require_session_auth():
    from retrieval_graph.settings import Settings

    with pytest.raises(ValidationError):
        Settings(_env_file=None,app_environment='production',auth_mode='dev')


async def test_logout_during_answer_blocks_commit(client,runtime):
    from retrieval_graph.auth_service import AuthService

    await runtime.ingest('alice','manual.md',b'# Manual\nMaintenance interval is 30 days.')
    runtime.settings.auth_mode='session'
    await AuthService(runtime.metadata).provision('alice','Synthetic-password-4-only')
    login=await client.post('/api/auth/login',json={'username':'alice','password':'Synthetic-password-4-only'})
    headers={'Authorization':'Bearer '+login.json()['access_token']}
    async def revoke():
        assert (await client.post('/api/auth/logout',headers=headers)).status_code == 200
    runtime.provider.before_answer=revoke
    result=await client.post('/api/chat',json={'message':'maintenance interval'},headers=headers)
    assert result.status_code == 401,result.text

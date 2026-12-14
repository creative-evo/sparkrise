"""Behavioral stream tests; synthetic ports, real cursor/transport implementation."""
import asyncio
import base64
import json
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
from fastapi import Request
from sparkrise.common.auth.private_events import CursorBinding, PrivateEventCursors
from sparkrise.common.contracts.envelopes import ActorContext, Realm, Scope
from sparkrise.common.contracts.errors import ForbiddenError, RateLimitedError
from sparkrise.common.contracts.observations import ObservedRun, ReadScope, ResourceScope
from sparkrise.common.contracts.run_refs import RunSnapshot
from sparkrise.common.transport.observation_stream import stream_observation
from sparkrise.common.transport.sse import MemorySseQuota


def fixture(*, watermark=2, seqs=(1, 2), terminal=True, first=1, text='ok'):
    now = datetime.now(UTC)
    binding = CursorBinding(tenant_id='t', account_id='a', conversation_id='c', turn_id='turn', run_id='r', privacy_epoch=1)
    ring = dict(schema_version='private-events-keyring.v1', purpose='private-events.v1', environment='dev', active_kid='k1', keys=[dict(
        kid='k1', status='active', key_b64=base64.urlsafe_b64encode(bytes(range(32))).decode().rstrip("="), valid_from=(now-timedelta(days=1)).isoformat(), valid_until=(now+timedelta(days=1)).isoformat())])
    cursors = PrivateEventCursors(lambda: json.dumps(ring), 'dev')
    actor = ActorContext(realm=Realm.CUSTOMER, actor_id='a', scope=Scope(tenant_id='t',workspace_id='w',library_id='l'),
                         roles=(), capabilities=(), authenticated_at=now)
    auth = NS(actor=actor, token='synthetic-session', session=NS(absolute_expires_at=(now+timedelta(hours=1)).isoformat()), error=None)
    proof = ReadScope('t','a','w','l',frozenset({'n'}),frozenset(),time.monotonic()+60)
    snap = RunSnapshot(owner_service='conversation',run_id='r',status='succeeded' if terminal else 'running',terminal=terminal,last_event_seq=watermark)
    def record(after=None):
        return ObservedRun(ResourceScope('t','w','l','n','a'),snap,
            tuple(dict(seq=str(s),event_type='message.final',data={'content_text':text}) for s in seqs if after is not None and s>after),binding,first)
    async def read(scope, identifier, after=None): return record(after)
    port = NS(read=AsyncMock(side_effect=read), root=AsyncMock(return_value={'privacy_epoch':1}))
    state = NS(ports=NS(observations={'conversation':port},observation_scope=NS(resolve=AsyncMock(return_value=proof))),
               stream_auth_loader=AsyncMock(return_value=auth),private_event_cursors=cursors,sse_quota=MemorySseQuota())
    def request(token=None):
        app=NS(state=NS(sr=state))
        r=Request({'type':'http','app':app,'method':'GET','path':'/','headers':[(b'last-event-id',(token or cursors.issue(binding,0,now+timedelta(hours=1))).encode())]})
        r.state.auth=auth
        r.is_disconnected=AsyncMock(return_value=False)
        return r
    return NS(request=request, state=state, port=port, proof=proof, auth=auth, binding=binding,cursors=cursors)


async def consume(response):
    return ''.join([chunk async for chunk in response.body_iterator])


async def test_terminal_stream_replays_tail_before_snapshot_and_releases():
    f=fixture()
    result=await consume(await stream_observation(f.request(),'conversation','r'))
    assert result.count('event: message.final')==2
    assert result.index('"seq":"2"') < result.index('event: run.snapshot')
    assert 'id: pe1.k1.' in result and f.port.root.await_count==1
    assert f.state.sse_quota.active_count==0


@pytest.mark.parametrize('token',['1','pe1.k1.broken.bad'])
async def test_invalid_private_cursor_rejected_before_quota(token):
    f=fixture()
    with pytest.raises(ForbiddenError): await stream_observation(f.request(token),'conversation','r')
    assert f.state.sse_quota.active_count==0


@pytest.mark.parametrize('watermark,seqs,first,reason',[(2,(2,),1,'GAP_DETECTED'),(2,(),3,'HISTORY_GONE'),(2,(),1,'GAP_DETECTED')])
async def test_missing_source_resets_without_body(watermark,seqs,first,reason):
    f=fixture(watermark=watermark,seqs=seqs,first=first,text='secret')
    result=await consume(await stream_observation(f.request(),'conversation','r'))
    assert reason in result and 'secret' not in result and 'id:' not in result


async def test_oversized_utf8_frame_resets_without_sending_body():
    f=fixture(watermark=1,seqs=(1,),text='密'*3000)
    result=await consume(await stream_observation(f.request(),'conversation','r'))
    assert 'GAP_DETECTED' in result and '密' not in result


@pytest.mark.parametrize('root',[None,{'privacy_epoch':2}])
async def test_delete_or_epoch_change_before_batch_sends_nothing(root):
    f=fixture()
    f.port.root.return_value=root
    assert await consume(await stream_observation(f.request(),'conversation','r'))==''
    assert f.state.sse_quota.active_count==0


async def test_disconnect_and_generator_close_release():
    f=fixture(watermark=0,seqs=(),terminal=False)
    response=await stream_observation(f.request(),'conversation','r')
    iterator=response.body_iterator
    assert 'run.snapshot' in await anext(iterator)
    await iterator.aclose()
    assert f.state.sse_quota.active_count==0


def test_quota_pending_expiry_live_limit_and_idempotent_release():
    clock=[0.0]
    quota=MemorySseQuota(now=lambda:clock[0])
    leases=[quota.acquire('customer','a') for _ in range(4)]
    leases[0].start()
    with pytest.raises(RateLimitedError):quota.acquire('customer','a')
    clock[0]=46
    late=quota.acquire('customer','a')
    assert quota.active_count==2
    leases[0].release();leases[0].release();late.release()
    assert quota.active_count==0


def test_never_started_lease_cannot_start_after_deadline():
    clock=[0.0];quota=MemorySseQuota(now=lambda:clock[0]);lease=quota.acquire('customer','a');clock[0]=46
    from sparkrise.common.contracts.errors import DependencyUnavailableError
    with pytest.raises(DependencyUnavailableError):lease.start()
    assert quota.active_count==0

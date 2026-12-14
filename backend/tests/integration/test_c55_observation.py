"""Read-only real-MySQL checks against the explicitly seeded C55 test scope."""
import os
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sparkrise.app.observation_scope import ObservationScopeProvider
from sparkrise.common.config.settings import Settings
from sparkrise.common.contracts.envelopes import ActorContext, Realm, Scope
from sparkrise.common.db import build_engine
from sparkrise.modules.account.application.queries.observation_scope import AccountObservationScope
from sparkrise.modules.asset.application.queries.observation_scope import AssetObservationScope
from sparkrise.modules.conversation.application.queries.run_observation import PrivateRunObservation

pytestmark = [pytest.mark.integration, pytest.mark.skipif(os.environ.get('C55_LIVE') != '1', reason='explicit isolated fixture required')]
P='c55-20261214-'


@pytest.mark.parametrize('actor_name,allowed', [('owner',True),('other',False)])
async def test_real_current_grants_and_owner_source(actor_name,allowed):
    settings=Settings(_env_file=Path(__file__).resolve().parents[2]/'.env.e2e')
    assert settings.db_name=='sparkrise_e2e' and settings.db_host=='127.0.0.1'
    engine=build_engine(settings)
    try:
        actor=ActorContext(realm=Realm.CUSTOMER,actor_id=P+actor_name,
            scope=Scope(tenant_id=P+'tenant',workspace_id=P+'workspace',library_id=P+'library'),authenticated_at=datetime.now(UTC))
        provider=ObservationScopeProvider(AccountObservationScope(engine),AssetObservationScope(engine))
        proof=await provider.resolve(actor)
        assert P+'node' in proof.node_ids
        source=PrivateRunObservation(engine)
        observed=await source.read(proof,P+'turn')
        assert (observed is not None)==allowed
        if observed is not None:
            assert observed.snapshot.last_event_seq=='3'
            assert observed.private_binding.account_id==P+'owner'
            replay=await source.read(proof,P+'turn',1)
            assert [e['seq'] for e in replay.events]==['2','3']
            assert replay.events[0]['data']['content_text'].startswith('C55 synthetic persisted reply')
        assert await source.read(replace(proof,node_ids=frozenset({'ungranted'})),P+'turn') is None
        assert await source.read(replace(proof,library_id='wrong-library'),P+'turn') is None
        assert await source.read(replace(proof,tenant_id='wrong-tenant'),P+'turn') is None
    finally:
        await engine.dispose()

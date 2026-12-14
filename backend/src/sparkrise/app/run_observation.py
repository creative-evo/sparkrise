"""Fixed owner dispatch. Sources, UoWs and current authorization stay in ports."""
from fastapi import APIRouter, Request, Response
from sparkrise.common.auth.observations import cursor_header, read_observation
from sparkrise.common.contracts.run_refs import RunSnapshot
from sparkrise.common.transport.observation_stream import stream_observation

router = APIRouter(prefix="/api/v1", tags=["runs"])

@router.get("/{owner}/runs/{run_id}", response_model=RunSnapshot)
async def get_run_snapshot(owner: str, run_id: str, request: Request, response: Response):
    observed, _ = await read_observation(request, owner, run_id)
    cursor_header(request, response, observed)
    return observed.snapshot

@router.get("/{owner}/runs/{run_id}/events")
async def stream_run_events(owner: str, run_id: str, request: Request):
    return await stream_observation(request, owner, run_id)

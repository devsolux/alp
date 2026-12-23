"""FastAPI routes for the morning digest."""

from __future__ import annotations

import asyncio
import re

from croniter import croniter
from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, field_validator

from alp.agents.digest_store import DigestStore
from alp.cli.digest_cmd import (
    _cancel_scheduler_tasks,
    _create_scheduler_task,
    _save_digest_schedule,
)
from alp.core.config import load_config

# Cron fields, ``@`` aliases and single spaces only. The value is written into
# config.toml as a quoted string, so quotes, backslashes and line breaks would
# let a request end the string and add tables of its own.
_CRON_CHARS = re.compile(r"[A-Za-z0-9*/,?#@ -]+")


class ScheduleUpdate(BaseModel):
    """Request body for updating the digest schedule."""

    enabled: bool
    cron: str | None = None

    @field_validator("cron")
    @classmethod
    def _valid_cron(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not _CRON_CHARS.fullmatch(value) or not croniter.is_valid(value):
            raise ValueError("cron must be a valid cron expression")
        return value


def _generate_digest_sync() -> str:
    """Generate a digest with the whole ALP lifecycle on one worker."""
    from alp.sdk import ALP

    with ALP() as alp:
        return alp.ask("Generate my morning digest", agent="morning_digest")


def create_digest_router(*, db_path: str = "") -> APIRouter:
    """Create a digest API router with the given store path."""
    router = APIRouter(prefix="/api/digest", tags=["digest"])
    store = DigestStore(db_path=db_path) if db_path else DigestStore()

    @router.get("")
    async def get_digest():
        """Return the latest digest artifact."""
        artifact = store.get_today()
        if artifact is None:
            raise HTTPException(status_code=404, detail="No digest for today")
        return {
            "text": artifact.text,
            "sections": artifact.sections,
            "sources_used": artifact.sources_used,
            "generated_at": artifact.generated_at.isoformat(),
            "model_used": artifact.model_used,
            "voice_used": artifact.voice_used,
            "audio_available": artifact.audio_path.is_file(),
        }

    @router.get("/audio")
    async def get_digest_audio():
        """Stream the digest audio file."""
        artifact = store.get_today()
        if artifact is None:
            raise HTTPException(status_code=404, detail="No digest for today")
        # A digest without audio has the path "", which is the current directory.
        if not artifact.audio_path.is_file():
            raise HTTPException(status_code=404, detail="Audio not available")
        return FileResponse(
            str(artifact.audio_path),
            media_type="audio/mpeg",
            filename="digest.mp3",
        )

    @router.post("/generate")
    async def generate_digest():
        """Force re-generation of the digest."""
        try:
            result = await asyncio.to_thread(_generate_digest_sync)
            return {"status": "ok", "text": result}
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc))

    @router.get("/history")
    async def get_digest_history():
        """Return past digests."""
        history = store.history(limit=10)
        return [
            {
                "text": a.text[:200],
                "generated_at": a.generated_at.isoformat(),
                "model_used": a.model_used,
                "voice_used": a.voice_used,
            }
            for a in history
        ]

    @router.get("/schedule")
    def get_schedule():
        """Return the current digest schedule configuration."""
        cfg = load_config()
        return {
            "enabled": cfg.digest.enabled,
            "cron": cfg.digest.schedule,
        }

    @router.post("/schedule")
    def update_schedule(body: ScheduleUpdate):
        """Update the digest schedule configuration."""
        cfg = load_config()
        cron = body.cron if body.cron is not None else cfg.digest.schedule

        try:
            _save_digest_schedule(enabled=body.enabled, cron=cron)
        except Exception as exc:
            raise HTTPException(
                status_code=500,
                detail=f"Failed to save config: {exc}",
            )

        # The next read must see the saved schedule, not the cached config.
        load_config.cache_clear()

        # Sync with the TaskScheduler
        if body.enabled:
            _create_scheduler_task(cron, cfg.digest.timezone)
        else:
            _cancel_scheduler_tasks()

        return {
            "enabled": body.enabled,
            "cron": cron,
        }

    return router

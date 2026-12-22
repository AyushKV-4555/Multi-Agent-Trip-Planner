"""Persistence for trips (versioned plans) and user profiles (long-term memory)."""

import secrets

from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db import models as m
from app.domain.common import TransportMode
from app.domain.plan import TripPlan
from app.domain.trip import DietaryPreference, Pace, TravelStyle, TripRequest

_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"  # no 0/O/1/I: read aloud over the phone


def new_trip_id() -> str:
    return "TRP-" + "".join(secrets.choice(_ALPHABET) for _ in range(6))


class TripRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def save_plan(self, thread_id: str, user_id: str | None, plan: TripPlan) -> str:
        """Store a plan version for the thread's trip (created on first plan). Returns trip id.
        A new version after approval puts the trip back to draft: it needs approving again."""
        async with self._sessions.begin() as s:
            trip = await s.scalar(select(m.TripRow).where(m.TripRow.thread_id == thread_id))
            if trip is None:
                trip = m.TripRow(id=new_trip_id(), thread_id=thread_id, user_id=user_id,
                                 status="draft", current_version=plan.version)
                s.add(trip)
                await s.flush()
            await s.execute(pg_insert(m.TripPlanRow).values(
                trip_id=trip.id, version=plan.version, plan=plan.model_dump(mode="json"),
                total_cost=plan.costs.total, is_valid=plan.is_valid,
            ).on_conflict_do_nothing(index_elements=["trip_id", "version"]))
            trip.current_version = plan.version
            if trip.status == "approved" and trip.approved_version != plan.version:
                trip.status = "draft"
            return trip.id

    async def approve(self, thread_id: str, version: int) -> m.TripRow | None:
        async with self._sessions.begin() as s:
            trip = await s.scalar(select(m.TripRow).where(m.TripRow.thread_id == thread_id))
            if trip is None:
                return None
            trip.status, trip.approved_version = "approved", version
            return trip

    async def by_thread(self, thread_id: str) -> m.TripRow | None:
        async with self._sessions() as s:
            return await s.scalar(select(m.TripRow).where(m.TripRow.thread_id == thread_id))

    async def plan(self, trip_id: str, version: int) -> TripPlan | None:
        async with self._sessions() as s:
            row = await s.scalar(select(m.TripPlanRow).where(
                m.TripPlanRow.trip_id == trip_id, m.TripPlanRow.version == version))
            return TripPlan.model_validate(row.plan) if row else None

    async def versions(self, trip_id: str) -> list[tuple[int, int, bool]]:
        async with self._sessions() as s:
            rows = await s.execute(select(m.TripPlanRow.version, m.TripPlanRow.total_cost,
                                          m.TripPlanRow.is_valid)
                                   .where(m.TripPlanRow.trip_id == trip_id)
                                   .order_by(m.TripPlanRow.version))
            return [tuple(r) for r in rows]


class UserProfile(BaseModel):
    """Only stable, low-sensitivity preferences. Never names, contacts or payment details."""

    home_city_id: str | None = None
    diet: DietaryPreference | None = None
    style: TravelStyle | None = None
    pace: Pace | None = None
    avoid_modes: list[TransportMode] = Field(default_factory=list)
    trips_approved: int = 0

    @property
    def is_empty(self) -> bool:
        return not any([self.home_city_id, self.diet, self.style, self.pace, self.avoid_modes])


class ProfileRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def get(self, user_id: str) -> UserProfile | None:
        async with self._sessions() as s:
            row = await s.get(m.UserProfileRow, user_id)
            if row is None:
                return None
            return UserProfile.model_validate({**row.preferences, "trips_approved": row.trips_approved})

    async def learn_from(self, user_id: str, request: TripRequest) -> UserProfile:
        """Called on approval: what someone books is a better signal than what they say."""
        p = request.preferences
        prefs = UserProfile(home_city_id=request.origin_city_id,
                            diet=p.diet if p.diet is not DietaryPreference.ANY else None,
                            style=p.style, pace=p.pace, avoid_modes=list(p.avoid_modes))
        data = prefs.model_dump(mode="json", exclude={"trips_approved"})
        async with self._sessions.begin() as s:
            row = await s.get(m.UserProfileRow, user_id)
            if row is None:
                row = m.UserProfileRow(user_id=user_id, preferences=data, trips_approved=1)
                s.add(row)
            else:
                row.preferences = data
                row.trips_approved += 1
            count = row.trips_approved
        return prefs.model_copy(update={"trips_approved": count})

    async def forget(self, user_id: str) -> bool:
        async with self._sessions.begin() as s:
            res = await s.execute(delete(m.UserProfileRow).where(m.UserProfileRow.user_id == user_id))
            return res.rowcount > 0

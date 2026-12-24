"""Database operations: users, preferences, conversations, bookings and cancellation."""

import secrets

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.database import Sessions
from app.models import Booking, Conversation, Trip, User, UserPreferences
from app.schemas import TripDetails
from app.services.cities import get_cities

ID_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O/1/I


def new_booking_id() -> str:
    return "TRP-" + "".join(secrets.choice(ID_ALPHABET) for _ in range(6))


async def ensure_user(session: AsyncSession, user_id: str) -> None:
    await session.execute(insert(User).values(id=user_id).on_conflict_do_nothing())


async def get_preferences(sessions: Sessions, user_id: str) -> dict:
    async with sessions() as s:
        p = await s.get(UserPreferences, user_id)
    if not p:
        return {}
    return {"home_city": p.home_city, "preferred_mode": p.preferred_mode,
            "budget_preference": p.budget_preference, "interests": p.interests or []}


async def save_conversation(sessions: Sessions, thread_id: str, user_id: str, title: str, stage: str) -> None:
    async with sessions.begin() as s:
        await ensure_user(s, user_id)
        stmt = insert(Conversation).values(id=thread_id, user_id=user_id, title=title, stage=stage)
        await s.execute(stmt.on_conflict_do_update(index_elements=[Conversation.id],
                                                   set_={"title": title, "stage": stage}))


async def create_booking(sessions: Sessions, user_id: str, thread_id: str, details: TripDetails,
                         plan: dict, total: int) -> dict:
    """Save the trip and its booking in one transaction, and remember the traveller's preferences."""
    async with sessions.begin() as s:
        await ensure_user(s, user_id)
        conversation = await s.get(Conversation, thread_id)
        trip = Trip(conversation_id=conversation.id if conversation else None, user_id=user_id,
                    origin=details.origin, destination=details.destination, start_date=details.start_date,
                    end_date=details.end_date, travellers=details.travellers, budget=details.budget, plan=plan)
        trip.booking = Booking(id=new_booking_id(), user_id=user_id, total=total)
        s.add(trip)
        prefs = {"home_city": details.origin, "preferred_mode": details.mode,
                 "budget_preference": plan.get("hotel", {}).get("tier"), "interests": details.interests}
        await s.execute(insert(UserPreferences).values(user_id=user_id, **prefs)
                        .on_conflict_do_update(index_elements=[UserPreferences.user_id], set_=prefs))
        await s.flush()
        return booking_view(trip.booking, trip)


def booking_view(b: Booking, trip: Trip) -> dict:
    cities = get_cities()
    return {
        "id": b.id, "user_id": b.user_id, "status": b.status, "total": b.total,
        "created_at": b.created_at.isoformat() if b.created_at else None,
        "origin": trip.origin, "destination": trip.destination,
        "origin_name": cities.get(trip.origin).name, "destination_name": cities.get(trip.destination).name,
        "start_date": trip.start_date.isoformat(),
        "end_date": trip.end_date.isoformat(), "travellers": trip.travellers, "plan": trip.plan,
        "conversation_id": trip.conversation_id,
    }


async def list_bookings(sessions: Sessions, user_id: str) -> list[dict]:
    async with sessions() as s:
        rows = (await s.scalars(select(Booking).where(Booking.user_id == user_id)
                                .options(selectinload(Booking.trip)).order_by(Booking.created_at.desc()))).all()
    return [booking_view(b, b.trip) for b in rows]


async def get_booking(sessions: Sessions, booking_id: str) -> dict | None:
    async with sessions() as s:
        b = await s.scalar(select(Booking).where(Booking.id == booking_id).options(selectinload(Booking.trip)))
    return booking_view(b, b.trip) if b else None


async def cancel_booking(sessions: Sessions, user_id: str, booking_id: str) -> str | None:
    """Delete the booking and its trip. Returns the conversation id, or None if not found."""
    async with sessions.begin() as s:
        b = await s.scalar(select(Booking).where(Booking.id == booking_id, Booking.user_id == user_id)
                           .options(selectinload(Booking.trip)))
        if not b:
            return None
        conversation_id = b.trip.conversation_id or ""
        await s.execute(delete(Trip).where(Trip.id == b.trip_id))  # cascades to the booking
        return conversation_id

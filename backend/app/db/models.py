"""ORM tables for the reference + synthetic travel inventory.

We store *schedules* (what runs on which weekdays) and *inventory* (seats, rooms), not
per-date rows. Date-specific price and availability come from `services.pricing`, a
deterministic demand model, the way an airline's revenue system prices a schedule.
"""

import datetime as dt

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    Boolean,
    Computed,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    Time,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


# --------------------------------------------------------------------- geography


class CityRow(Base):
    __tablename__ = "cities"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    name: Mapped[str] = mapped_column(String(80))
    state: Mapped[str] = mapped_column(String(80))
    lat: Mapped[float] = mapped_column(Float)
    lon: Mapped[float] = mapped_column(Float)
    tier: Mapped[str] = mapped_column(String(10))
    terrain: Mapped[str] = mapped_column(String(10))
    tags: Mapped[list[str]] = mapped_column(ARRAY(String))
    season: Mapped[str] = mapped_column(String(30))
    cost_index: Mapped[float] = mapped_column(Float)
    aliases: Mapped[list[str]] = mapped_column(ARRAY(String))
    airport_code: Mapped[str | None] = mapped_column(String(3))
    station_code: Mapped[str | None] = mapped_column(String(6))

    areas: Mapped[list["AreaRow"]] = relationship(back_populates="city")


class AreaRow(Base):
    __tablename__ = "areas"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    city_id: Mapped[str] = mapped_column(ForeignKey("cities.id"), index=True)
    name: Mapped[str] = mapped_column(String(80))
    lat: Mapped[float] = mapped_column(Float)
    lon: Mapped[float] = mapped_column(Float)
    tags: Mapped[list[str]] = mapped_column(ARRAY(String))

    city: Mapped[CityRow] = relationship(back_populates="areas")


class AirportRow(Base):
    __tablename__ = "airports"

    code: Mapped[str] = mapped_column(String(3), primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    city_id: Mapped[str | None] = mapped_column(ForeignKey("cities.id"))
    lat: Mapped[float] = mapped_column(Float)
    lon: Mapped[float] = mapped_column(Float)
    size: Mapped[str] = mapped_column(String(10))


class StationRow(Base):
    __tablename__ = "stations"

    code: Mapped[str] = mapped_column(String(6), primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    city_id: Mapped[str | None] = mapped_column(ForeignKey("cities.id"))
    lat: Mapped[float] = mapped_column(Float)
    lon: Mapped[float] = mapped_column(Float)


class CityGatewayRow(Base):
    """Airports/stations that serve a city, including nearby ones reached by road."""

    __tablename__ = "city_gateways"

    city_id: Mapped[str] = mapped_column(ForeignKey("cities.id"), primary_key=True)
    kind: Mapped[str] = mapped_column(String(10), primary_key=True)
    code: Mapped[str] = mapped_column(String(6), primary_key=True)
    road_km: Mapped[int] = mapped_column(Integer)
    drive_minutes: Mapped[int] = mapped_column(Integer)
    is_own: Mapped[bool] = mapped_column(Boolean)


class ClimateNormalRow(Base):
    __tablename__ = "climate_normals"

    city_id: Mapped[str] = mapped_column(ForeignKey("cities.id"), primary_key=True)
    month: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    temp_max_c: Mapped[float] = mapped_column(Float)
    temp_min_c: Mapped[float] = mapped_column(Float)
    precipitation_mm: Mapped[float] = mapped_column(Float, comment="Mean daily precipitation")
    rainy_day_fraction: Mapped[float] = mapped_column(Float, comment="Share of days >= 1 mm")
    snow_day_fraction: Mapped[float] = mapped_column(Float)


# --------------------------------------------------------------------- transport


class AirlineRow(Base):
    __tablename__ = "airlines"

    code: Mapped[str] = mapped_column(String(2), primary_key=True)
    name: Mapped[str] = mapped_column(String(60))
    full_service: Mapped[bool] = mapped_column(Boolean)
    fare_factor: Mapped[float] = mapped_column(Float)
    cabin_baggage_kg: Mapped[int] = mapped_column(SmallInteger)
    checkin_baggage_kg: Mapped[int] = mapped_column(SmallInteger)


class FlightScheduleRow(Base):
    __tablename__ = "flight_schedules"

    flight_no: Mapped[str] = mapped_column(String(8), primary_key=True)
    airline_code: Mapped[str] = mapped_column(ForeignKey("airlines.code"))
    origin: Mapped[str] = mapped_column(ForeignKey("airports.code"))
    destination: Mapped[str] = mapped_column(ForeignKey("airports.code"))
    departure_time: Mapped[dt.time] = mapped_column(Time)
    duration_minutes: Mapped[int] = mapped_column(Integer)
    distance_km: Mapped[int] = mapped_column(Integer)
    days_of_week: Mapped[list[int]] = mapped_column(ARRAY(SmallInteger), comment="0=Mon")
    operating_months: Mapped[list[int]] = mapped_column(ARRAY(SmallInteger))
    seats: Mapped[int] = mapped_column(SmallInteger)
    base_fare: Mapped[int] = mapped_column(Integer)

    __table_args__ = (Index("ix_flight_route", "origin", "destination"),)


class TrainRow(Base):
    __tablename__ = "trains"

    train_no: Mapped[str] = mapped_column(String(5), primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    train_type: Mapped[str] = mapped_column(String(15))
    origin: Mapped[str] = mapped_column(ForeignKey("stations.code"))
    destination: Mapped[str] = mapped_column(ForeignKey("stations.code"))
    departure_time: Mapped[dt.time] = mapped_column(Time)
    duration_minutes: Mapped[int] = mapped_column(Integer)
    distance_km: Mapped[int] = mapped_column(Integer)
    days_of_week: Mapped[list[int]] = mapped_column(ARRAY(SmallInteger))
    classes: Mapped[dict] = mapped_column(JSONB, comment='{"3A": {"fare": 1450, "capacity": 300}}')

    __table_args__ = (Index("ix_train_route", "origin", "destination"),)


class BusRouteRow(Base):
    __tablename__ = "bus_routes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    operator: Mapped[str] = mapped_column(String(60))
    bus_type: Mapped[str] = mapped_column(String(20))
    origin_city: Mapped[str] = mapped_column(ForeignKey("cities.id"))
    destination_city: Mapped[str] = mapped_column(ForeignKey("cities.id"))
    boarding_point: Mapped[str] = mapped_column(String(80))
    dropping_point: Mapped[str] = mapped_column(String(80))
    departure_time: Mapped[dt.time] = mapped_column(Time)
    duration_minutes: Mapped[int] = mapped_column(Integer)
    distance_km: Mapped[int] = mapped_column(Integer)
    days_of_week: Mapped[list[int]] = mapped_column(ARRAY(SmallInteger))
    operating_months: Mapped[list[int]] = mapped_column(ARRAY(SmallInteger))
    seats: Mapped[int] = mapped_column(SmallInteger)
    base_fare: Mapped[int] = mapped_column(Integer)
    rating: Mapped[float] = mapped_column(Float)

    __table_args__ = (Index("ix_bus_route", "origin_city", "destination_city"),)


# --------------------------------------------------------------------- stay


class HotelRow(Base):
    __tablename__ = "hotels"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    city_id: Mapped[str] = mapped_column(ForeignKey("cities.id"), index=True)
    area_id: Mapped[int] = mapped_column(ForeignKey("areas.id"))
    name: Mapped[str] = mapped_column(String(120))
    property_type: Mapped[str] = mapped_column(String(15))
    stars: Mapped[int] = mapped_column(SmallInteger)
    rating: Mapped[float] = mapped_column(Float)
    review_count: Mapped[int] = mapped_column(Integer)
    lat: Mapped[float] = mapped_column(Float)
    lon: Mapped[float] = mapped_column(Float)
    amenities: Mapped[list[str]] = mapped_column(ARRAY(String))
    check_in_time: Mapped[dt.time] = mapped_column(Time)
    check_out_time: Mapped[dt.time] = mapped_column(Time)
    description: Mapped[str] = mapped_column(Text)

    area: Mapped[AreaRow] = relationship()
    room_types: Mapped[list["RoomTypeRow"]] = relationship(
        back_populates="hotel", order_by="RoomTypeRow.base_price"
    )


class RoomTypeRow(Base):
    __tablename__ = "room_types"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    hotel_id: Mapped[int] = mapped_column(ForeignKey("hotels.id"), index=True)
    name: Mapped[str] = mapped_column(String(60))
    max_occupancy: Mapped[int] = mapped_column(SmallInteger)
    total_rooms: Mapped[int] = mapped_column(SmallInteger)
    base_price: Mapped[int] = mapped_column(Integer, comment="Per room per night, average season")
    breakfast_included: Mapped[bool] = mapped_column(Boolean)
    free_cancel_hours: Mapped[int] = mapped_column(SmallInteger)

    hotel: Mapped[HotelRow] = relationship(back_populates="room_types")


# --------------------------------------------------------------------- things to do


class AttractionRow(Base):
    __tablename__ = "attractions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    city_id: Mapped[str] = mapped_column(ForeignKey("cities.id"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    lat: Mapped[float] = mapped_column(Float)
    lon: Mapped[float] = mapped_column(Float)
    category: Mapped[str] = mapped_column(String(20))
    indoor: Mapped[bool] = mapped_column(Boolean)
    duration_minutes: Mapped[int] = mapped_column(SmallInteger)
    opens: Mapped[dt.time] = mapped_column(Time)
    closes: Mapped[dt.time] = mapped_column(Time)
    closed_days: Mapped[list[int]] = mapped_column(ARRAY(SmallInteger))
    months: Mapped[list[int]] = mapped_column(ARRAY(SmallInteger), comment="Empty = all year")
    fee: Mapped[int] = mapped_column(Integer)
    must_see: Mapped[bool] = mapped_column(Boolean)
    best_time: Mapped[str] = mapped_column(String(10))


# --------------------------------------------------------------------- bookkeeping


class DatasetMetaRow(Base):
    """Which seed/version produced the data, so evals can assert they ran on the same data."""

    __tablename__ = "dataset_meta"

    key: Mapped[str] = mapped_column(String(40), primary_key=True)
    value: Mapped[str] = mapped_column(Text)
    created_on: Mapped[dt.date] = mapped_column(Date)


# --------------------------------------------------------------------- knowledge base

EMBEDDING_DIM = 384  # BAAI/bge-small-en-v1.5


class KbChunkRow(Base):
    """A passage of a travel guide, searchable by meaning (pgvector) and by keywords (tsvector)."""

    __tablename__ = "kb_chunks"
    __table_args__ = (
        Index("ix_kb_chunks_embedding", "embedding", postgresql_using="hnsw",
              postgresql_with={"m": 16, "ef_construction": 64},
              postgresql_ops={"embedding": "vector_cosine_ops"}),
        Index("ix_kb_chunks_tsv", "tsv", postgresql_using="gin"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    doc_title: Mapped[str] = mapped_column(String(120))
    city_id: Mapped[str | None] = mapped_column(String(40), index=True,
                                                comment="NULL = applies India-wide or to a region")
    section: Mapped[str] = mapped_column(String(80))
    chunk_index: Mapped[int] = mapped_column(SmallInteger)
    content: Mapped[str] = mapped_column(Text)
    url: Mapped[str] = mapped_column(Text)
    revid: Mapped[int] = mapped_column(Integer)
    embedding: Mapped[list[float]] = mapped_column(Vector(EMBEDDING_DIM))
    tsv: Mapped[str] = mapped_column(
        TSVECTOR, Computed("to_tsvector('english', section || ' ' || content)", persisted=True))


class KbMetaRow(Base):
    """Which guides and which embedding model built the index (re-index if either changes)."""

    __tablename__ = "kb_meta"

    key: Mapped[str] = mapped_column(String(40), primary_key=True)
    value: Mapped[str] = mapped_column(Text)


# --------------------------------------------------------------------- trips and users


class TripRow(Base):
    """A trip being planned in one conversation thread; plans are versioned underneath."""

    __tablename__ = "trips"

    id: Mapped[str] = mapped_column(String(12), primary_key=True, comment="e.g. TRP-7K2Q9M")
    thread_id: Mapped[str] = mapped_column(String(64), unique=True)
    user_id: Mapped[str | None] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(20), comment="draft | approved | booked | cancelled")
    current_version: Mapped[int] = mapped_column(Integer)
    approved_version: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(),
                                                    onupdate=func.now())
    plans: Mapped[list["TripPlanRow"]] = relationship(back_populates="trip",
                                                      order_by="TripPlanRow.version")


class TripPlanRow(Base):
    __tablename__ = "trip_plans"
    __table_args__ = (UniqueConstraint("trip_id", "version"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    trip_id: Mapped[str] = mapped_column(ForeignKey("trips.id", ondelete="CASCADE"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    plan: Mapped[dict] = mapped_column(JSONB)
    total_cost: Mapped[int] = mapped_column(Integer)
    is_valid: Mapped[bool] = mapped_column(Boolean)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    trip: Mapped[TripRow] = relationship(back_populates="plans")


class UserProfileRow(Base):
    """Long-term memory: stable preferences learned from approved trips. Deletable on request."""

    __tablename__ = "user_profiles"

    user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    preferences: Mapped[dict] = mapped_column(JSONB)
    trips_approved: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(),
                                                    onupdate=func.now())


# --------------------------------------------------------------------- booking


class BookingRow(Base):
    """One supplier reservation (a ticket or a hotel stay) within a trip."""

    __tablename__ = "bookings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    trip_id: Mapped[str] = mapped_column(ForeignKey("trips.id", ondelete="CASCADE"), index=True)
    plan_version: Mapped[int] = mapped_column(Integer)
    component: Mapped[str] = mapped_column(String(10), comment="outbound | return | stay")
    kind: Mapped[str] = mapped_column(String(10))
    supplier_ref: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(Text)
    amount: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(12))
    pnr: Mapped[str | None] = mapped_column(String(20))
    hold_id: Mapped[str | None] = mapped_column(String(40))
    payment_id: Mapped[str | None] = mapped_column(String(24), comment="Payment that funded it")
    ticket_status: Mapped[str | None] = mapped_column(String(20))
    starts_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True))
    policy: Mapped[dict] = mapped_column(JSONB)
    refunded: Mapped[int] = mapped_column(Integer, default=0)
    idempotency_key: Mapped[str] = mapped_column(String(120), unique=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(),
                                                    onupdate=func.now())


class PaymentRow(Base):
    __tablename__ = "payments"

    id: Mapped[str] = mapped_column(String(24), primary_key=True)
    trip_id: Mapped[str] = mapped_column(ForeignKey("trips.id", ondelete="CASCADE"), index=True)
    idempotency_key: Mapped[str] = mapped_column(String(120), unique=True)
    amount: Mapped[int] = mapped_column(Integer)
    refunded: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(20), comment="captured | partially_refunded | refunded")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class BookingEventRow(Base):
    """Append-only audit trail: every saga step, compensation, refund and disruption."""

    __tablename__ = "booking_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    trip_id: Mapped[str] = mapped_column(ForeignKey("trips.id", ondelete="CASCADE"), index=True)
    at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    type: Mapped[str] = mapped_column(String(40))
    detail: Mapped[dict] = mapped_column(JSONB)

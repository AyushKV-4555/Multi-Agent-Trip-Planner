"""Load the generated dataset into Postgres (replacing whatever is there)."""

import datetime as dt

from sqlalchemy import insert, text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.data.generator.dataset import GENERATOR_VERSION, Dataset, build_dataset
from app.db import models as m

# Insert order respects foreign keys.
TABLES: list[tuple[str, type[m.Base]]] = [
    ("cities", m.CityRow),
    ("areas", m.AreaRow),
    ("airlines", m.AirlineRow),
    ("airports", m.AirportRow),
    ("stations", m.StationRow),
    ("gateways", m.CityGatewayRow),
    ("climate", m.ClimateNormalRow),
    ("flights", m.FlightScheduleRow),
    ("trains", m.TrainRow),
    ("buses", m.BusRouteRow),
    ("hotels", m.HotelRow),
    ("room_types", m.RoomTypeRow),
    ("attractions", m.AttractionRow),
]


async def seed_database(engine: AsyncEngine, seed: int) -> Dataset:
    data = build_dataset(seed)
    table_names = ", ".join(row.__tablename__ for _, row in TABLES) + ", dataset_meta"
    async with engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {table_names} RESTART IDENTITY CASCADE"))
        for attr, row in TABLES:
            rows = getattr(data, attr)
            for i in range(0, len(rows), 1000):
                await conn.execute(insert(row), rows[i:i + 1000])
        today = dt.date.today()
        await conn.execute(insert(m.DatasetMetaRow), [
            {"key": "seed", "value": str(seed), "created_on": today},
            {"key": "generator_version", "value": GENERATOR_VERSION, "created_on": today},
            {"key": "fingerprint", "value": data.fingerprint(), "created_on": today},
        ])
    return data

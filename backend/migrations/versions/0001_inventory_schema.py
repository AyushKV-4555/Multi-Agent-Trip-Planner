"""inventory schema

Revision ID: 0001
Revises: 
Create Date: 2026-12-22 21:32:55.662152
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0001'
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # pgvector is used for the destination knowledge base (RAG) in a later migration.
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.create_table('airlines',
    sa.Column('code', sa.String(length=2), nullable=False),
    sa.Column('name', sa.String(length=60), nullable=False),
    sa.Column('full_service', sa.Boolean(), nullable=False),
    sa.Column('fare_factor', sa.Float(), nullable=False),
    sa.Column('cabin_baggage_kg', sa.SmallInteger(), nullable=False),
    sa.Column('checkin_baggage_kg', sa.SmallInteger(), nullable=False),
    sa.PrimaryKeyConstraint('code')
    )
    op.create_table('cities',
    sa.Column('id', sa.String(length=40), nullable=False),
    sa.Column('name', sa.String(length=80), nullable=False),
    sa.Column('state', sa.String(length=80), nullable=False),
    sa.Column('lat', sa.Float(), nullable=False),
    sa.Column('lon', sa.Float(), nullable=False),
    sa.Column('tier', sa.String(length=10), nullable=False),
    sa.Column('terrain', sa.String(length=10), nullable=False),
    sa.Column('tags', sa.ARRAY(sa.String()), nullable=False),
    sa.Column('season', sa.String(length=30), nullable=False),
    sa.Column('cost_index', sa.Float(), nullable=False),
    sa.Column('aliases', sa.ARRAY(sa.String()), nullable=False),
    sa.Column('airport_code', sa.String(length=3), nullable=True),
    sa.Column('station_code', sa.String(length=6), nullable=True),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_table('dataset_meta',
    sa.Column('key', sa.String(length=40), nullable=False),
    sa.Column('value', sa.Text(), nullable=False),
    sa.Column('created_on', sa.Date(), nullable=False),
    sa.PrimaryKeyConstraint('key')
    )
    op.create_table('airports',
    sa.Column('code', sa.String(length=3), nullable=False),
    sa.Column('name', sa.String(length=120), nullable=False),
    sa.Column('city_id', sa.String(length=40), nullable=True),
    sa.Column('lat', sa.Float(), nullable=False),
    sa.Column('lon', sa.Float(), nullable=False),
    sa.Column('size', sa.String(length=10), nullable=False),
    sa.ForeignKeyConstraint(['city_id'], ['cities.id'], ),
    sa.PrimaryKeyConstraint('code')
    )
    op.create_table('areas',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('city_id', sa.String(length=40), nullable=False),
    sa.Column('name', sa.String(length=80), nullable=False),
    sa.Column('lat', sa.Float(), nullable=False),
    sa.Column('lon', sa.Float(), nullable=False),
    sa.Column('tags', sa.ARRAY(sa.String()), nullable=False),
    sa.ForeignKeyConstraint(['city_id'], ['cities.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_areas_city_id'), 'areas', ['city_id'], unique=False)
    op.create_table('bus_routes',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('operator', sa.String(length=60), nullable=False),
    sa.Column('bus_type', sa.String(length=20), nullable=False),
    sa.Column('origin_city', sa.String(length=40), nullable=False),
    sa.Column('destination_city', sa.String(length=40), nullable=False),
    sa.Column('boarding_point', sa.String(length=80), nullable=False),
    sa.Column('dropping_point', sa.String(length=80), nullable=False),
    sa.Column('departure_time', sa.Time(), nullable=False),
    sa.Column('duration_minutes', sa.Integer(), nullable=False),
    sa.Column('distance_km', sa.Integer(), nullable=False),
    sa.Column('days_of_week', sa.ARRAY(sa.SmallInteger()), nullable=False),
    sa.Column('operating_months', sa.ARRAY(sa.SmallInteger()), nullable=False),
    sa.Column('seats', sa.SmallInteger(), nullable=False),
    sa.Column('base_fare', sa.Integer(), nullable=False),
    sa.Column('rating', sa.Float(), nullable=False),
    sa.ForeignKeyConstraint(['destination_city'], ['cities.id'], ),
    sa.ForeignKeyConstraint(['origin_city'], ['cities.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_bus_route', 'bus_routes', ['origin_city', 'destination_city'], unique=False)
    op.create_table('city_gateways',
    sa.Column('city_id', sa.String(length=40), nullable=False),
    sa.Column('kind', sa.String(length=10), nullable=False),
    sa.Column('code', sa.String(length=6), nullable=False),
    sa.Column('road_km', sa.Integer(), nullable=False),
    sa.Column('drive_minutes', sa.Integer(), nullable=False),
    sa.Column('is_own', sa.Boolean(), nullable=False),
    sa.ForeignKeyConstraint(['city_id'], ['cities.id'], ),
    sa.PrimaryKeyConstraint('city_id', 'kind', 'code')
    )
    op.create_table('climate_normals',
    sa.Column('city_id', sa.String(length=40), nullable=False),
    sa.Column('month', sa.SmallInteger(), nullable=False),
    sa.Column('temp_max_c', sa.Float(), nullable=False),
    sa.Column('temp_min_c', sa.Float(), nullable=False),
    sa.Column('precipitation_mm', sa.Float(), nullable=False, comment='Mean daily precipitation'),
    sa.Column('rainy_day_fraction', sa.Float(), nullable=False, comment='Share of days >= 1 mm'),
    sa.Column('snow_day_fraction', sa.Float(), nullable=False),
    sa.ForeignKeyConstraint(['city_id'], ['cities.id'], ),
    sa.PrimaryKeyConstraint('city_id', 'month')
    )
    op.create_table('stations',
    sa.Column('code', sa.String(length=6), nullable=False),
    sa.Column('name', sa.String(length=120), nullable=False),
    sa.Column('city_id', sa.String(length=40), nullable=True),
    sa.Column('lat', sa.Float(), nullable=False),
    sa.Column('lon', sa.Float(), nullable=False),
    sa.ForeignKeyConstraint(['city_id'], ['cities.id'], ),
    sa.PrimaryKeyConstraint('code')
    )
    op.create_table('flight_schedules',
    sa.Column('flight_no', sa.String(length=8), nullable=False),
    sa.Column('airline_code', sa.String(length=2), nullable=False),
    sa.Column('origin', sa.String(length=3), nullable=False),
    sa.Column('destination', sa.String(length=3), nullable=False),
    sa.Column('departure_time', sa.Time(), nullable=False),
    sa.Column('duration_minutes', sa.Integer(), nullable=False),
    sa.Column('distance_km', sa.Integer(), nullable=False),
    sa.Column('days_of_week', sa.ARRAY(sa.SmallInteger()), nullable=False, comment='0=Mon'),
    sa.Column('operating_months', sa.ARRAY(sa.SmallInteger()), nullable=False),
    sa.Column('seats', sa.SmallInteger(), nullable=False),
    sa.Column('base_fare', sa.Integer(), nullable=False),
    sa.ForeignKeyConstraint(['airline_code'], ['airlines.code'], ),
    sa.ForeignKeyConstraint(['destination'], ['airports.code'], ),
    sa.ForeignKeyConstraint(['origin'], ['airports.code'], ),
    sa.PrimaryKeyConstraint('flight_no')
    )
    op.create_index('ix_flight_route', 'flight_schedules', ['origin', 'destination'], unique=False)
    op.create_table('hotels',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('city_id', sa.String(length=40), nullable=False),
    sa.Column('area_id', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(length=120), nullable=False),
    sa.Column('property_type', sa.String(length=15), nullable=False),
    sa.Column('stars', sa.SmallInteger(), nullable=False),
    sa.Column('rating', sa.Float(), nullable=False),
    sa.Column('review_count', sa.Integer(), nullable=False),
    sa.Column('lat', sa.Float(), nullable=False),
    sa.Column('lon', sa.Float(), nullable=False),
    sa.Column('amenities', sa.ARRAY(sa.String()), nullable=False),
    sa.Column('check_in_time', sa.Time(), nullable=False),
    sa.Column('check_out_time', sa.Time(), nullable=False),
    sa.Column('description', sa.Text(), nullable=False),
    sa.ForeignKeyConstraint(['area_id'], ['areas.id'], ),
    sa.ForeignKeyConstraint(['city_id'], ['cities.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_hotels_city_id'), 'hotels', ['city_id'], unique=False)
    op.create_table('trains',
    sa.Column('train_no', sa.String(length=5), nullable=False),
    sa.Column('name', sa.String(length=120), nullable=False),
    sa.Column('train_type', sa.String(length=15), nullable=False),
    sa.Column('origin', sa.String(length=6), nullable=False),
    sa.Column('destination', sa.String(length=6), nullable=False),
    sa.Column('departure_time', sa.Time(), nullable=False),
    sa.Column('duration_minutes', sa.Integer(), nullable=False),
    sa.Column('distance_km', sa.Integer(), nullable=False),
    sa.Column('days_of_week', sa.ARRAY(sa.SmallInteger()), nullable=False),
    sa.Column('classes', postgresql.JSONB(astext_type=sa.Text()), nullable=False, comment='{"3A": {"fare": 1450, "capacity": 300}}'),
    sa.ForeignKeyConstraint(['destination'], ['stations.code'], ),
    sa.ForeignKeyConstraint(['origin'], ['stations.code'], ),
    sa.PrimaryKeyConstraint('train_no')
    )
    op.create_index('ix_train_route', 'trains', ['origin', 'destination'], unique=False)
    op.create_table('room_types',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('hotel_id', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(length=60), nullable=False),
    sa.Column('max_occupancy', sa.SmallInteger(), nullable=False),
    sa.Column('total_rooms', sa.SmallInteger(), nullable=False),
    sa.Column('base_price', sa.Integer(), nullable=False, comment='Per room per night, average season'),
    sa.Column('breakfast_included', sa.Boolean(), nullable=False),
    sa.Column('free_cancel_hours', sa.SmallInteger(), nullable=False),
    sa.ForeignKeyConstraint(['hotel_id'], ['hotels.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_room_types_hotel_id'), 'room_types', ['hotel_id'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_room_types_hotel_id'), table_name='room_types')
    op.drop_table('room_types')
    op.drop_index('ix_train_route', table_name='trains')
    op.drop_table('trains')
    op.drop_index(op.f('ix_hotels_city_id'), table_name='hotels')
    op.drop_table('hotels')
    op.drop_index('ix_flight_route', table_name='flight_schedules')
    op.drop_table('flight_schedules')
    op.drop_table('stations')
    op.drop_table('climate_normals')
    op.drop_table('city_gateways')
    op.drop_index('ix_bus_route', table_name='bus_routes')
    op.drop_table('bus_routes')
    op.drop_index(op.f('ix_areas_city_id'), table_name='areas')
    op.drop_table('areas')
    op.drop_table('airports')
    op.drop_table('dataset_meta')
    op.drop_table('cities')
    op.drop_table('airlines')

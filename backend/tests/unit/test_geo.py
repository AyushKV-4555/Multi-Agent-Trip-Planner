import pytest

from app.data.generator.reference import load_reference
from app.domain.common import Coordinates
from app.domain.geo import City, CityTier, Terrain
from app.services.geo import CityResolver, drive_minutes, haversine_km, road_km


def _city(cid: str, name: str, aliases: tuple[str, ...] = (), code: str | None = None) -> City:
    return City(id=cid, name=name, state="X", location=Coordinates(lat=0, lon=0),
                tier=CityTier.SMALL, terrain=Terrain.PLAIN, tags=(), season="general",
                cost_index=1.0, aliases=aliases, airport_code=code)


@pytest.fixture(scope="module")
def resolver() -> CityResolver:
    ref = load_reference()
    return CityResolver(_city(c.id, c.name, c.aliases, c.airport.code if c.airport else None)
                        for c in ref.cities)


def test_haversine_delhi_mumbai() -> None:
    assert haversine_km(28.6139, 77.2090, 19.0760, 72.8777) == pytest.approx(1150, abs=15)


def test_hill_roads_are_longer_than_plains() -> None:
    assert road_km(100, Terrain.MOUNTAIN) > road_km(100, Terrain.PLAIN)


def test_long_trip_to_hill_town_is_mostly_highway() -> None:
    # Delhi -> Manali (~585 road km) takes ~15h, not the ~22h pure mountain speed implies.
    minutes = drive_minutes(585, Terrain.PLAIN, Terrain.MOUNTAIN)
    assert 13 * 60 <= minutes <= 16 * 60


@pytest.mark.parametrize("query, expected", [
    ("Bangalore", "bengaluru"),
    ("bombay", "mumbai"),
    ("BLR", "bengaluru"),
    ("Sri Vijaya Puram", "port_blair"),   # renamed in 2024
    ("Trivandrum", "thiruvananthapuram"),
    ("pondy", "puducherry"),
    ("banglore", "bengaluru"),            # typo
    ("jaipore", "jaipur"),                # typo
    ("  New-Delhi ", "delhi"),            # punctuation/whitespace
    ("Hydrabad", "hyderabad"),
    ("Vishakapatnam", "visakhapatnam"),
    ("Calcuta", "kolkata"),
    ("Allepey", "alleppey"),
])
def test_resolves_aliases_and_typos(resolver: CityResolver, query: str, expected: str) -> None:
    result = resolver.resolve(query)
    assert result.best is not None
    assert result.best.city.id == expected


def test_unknown_city_has_no_match(resolver: CityResolver) -> None:
    assert resolver.resolve("Atlantis").best is None
    assert resolver.resolve("").best is None


@pytest.mark.parametrize("name,city_id", [
    ("Meghalaya", "shillong"), ("Cherrapunji", "shillong"), ("Nainital", "nainital"),
    ("McLeod Ganj", "dharamshala"), ("Ajanta Ellora", "aurangabad"), ("Kodai", "kodaikanal"),
    ("Tirumala", "tirupati"), ("Konark", "puri"),
])
def test_added_destinations_resolve(resolver, name, city_id):
    assert resolver.resolve(name).best.city.id == city_id


@pytest.mark.parametrize("unsupported", [
    "Patna", "Prayagraj", "Dubai", "London", "Kasol", "Lansdowne", "Hampta", "Pushkar",
])
def test_unsupported_cities_do_not_resolve_to_a_wrong_city(
        resolver: CityResolver, unsupported: str) -> None:
    # Regression: a substring scorer mapped Patna -> Visakhapatnam, Prayagraj -> Agra.
    assert resolver.resolve(unsupported).best is None


def test_close_scores_are_flagged_ambiguous() -> None:
    r = CityResolver([_city("rampur", "Rampur"), _city("raipur", "Raipur")])
    result = r.resolve("Rapur")
    assert result.ambiguous
    assert {result.best.city.id, result.alternatives[0].city.id} == {"rampur", "raipur"}


def test_short_codes_only_match_exactly(resolver: CityResolver) -> None:
    # "DEX" must not fuzzy-match "DEL".
    assert resolver.resolve("DEX").best is None

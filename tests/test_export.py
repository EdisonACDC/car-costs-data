"""The weekly squares of the map of Car Costs, from Geofabrik's extracts, with Open Charge Map.

One job per country downloads its extract from Geofabrik and filters it with osmium; Open Charge
Map (the secret OCM_API_KEY, only the points under CC BY 4.0) is added and everything is published
as assets of the release "data" of this repository. All the data here is made up.
"""

from __future__ import annotations

import gzip
import hashlib
import importlib.util
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).parents[1]
_spec = importlib.util.spec_from_file_location("osm_export", ROOT / "tools" / "osm_export.py")
assert _spec and _spec.loader
export = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(export)

NOW = datetime(2026, 12, 7, 2, 30, tzinfo=UTC)
DEMO_KEY = "demo-ocm-key-0000-not-real"
CC_BY = "Licensed under Creative Commons Attribution 4.0 International (CC BY 4.0)"


def _line(kind: str, number: int, geometry: dict[str, Any], **tags: str) -> str:
    props = {"@type": kind, "@id": number, **tags}
    return json.dumps({"type": "Feature", "geometry": geometry, "properties": props})


def _seq(tmp_path: Path, lines: list[str], separator: str = "") -> Path:
    path = tmp_path / "stations.geojsonseq"
    path.write_text("".join(f"{separator}{line}\n" for line in lines), "utf-8")
    return path


def _part(parts: Path, country: str, features: list[dict[str, Any]]) -> None:
    data = {"country": country, "generated": NOW.isoformat(), "tiles": export.split(features)}
    parts.mkdir(parents=True, exist_ok=True)
    (parts / f"{country}.json.gz").write_bytes(gzip.compress(json.dumps(data).encode()))


def _station(number: int, lat: float, lon: float, amenity: str = "charging_station") -> dict:
    return export.feature(
        {"type": "node", "id": number, "lat": lat, "lon": lon, "tags": {"amenity": amenity}}
    )


# ------------------------------------------------------------------ one country
def test_a_country_from_osmium(tmp_path) -> None:
    square = {"type": "Polygon", "coordinates": [[[8.4, 45.3], [8.42, 45.3], [8.42, 45.32],
                                                  [8.4, 45.32], [8.4, 45.3]]]}  # fmt: skip
    lines = [
        _line(
            "node",
            1,
            {"type": "Point", "coordinates": [8.41, 45.31]},
            amenity="charging_station",
            **{"socket:type2": "2"},
            phone="+39 000",
        ),  # fmt: skip
        _line("way", 2, square, amenity="fuel", brand="Demo"),
        _line(
            "relation",
            3,
            {"type": "MultiPolygon", "coordinates": [square["coordinates"]]},
            amenity="fuel",
        ),  # fmt: skip
        _line("node", 4, {"type": "Point", "coordinates": [11.5, 48.1]}, amenity="parking"),
        _line("node", 5, {"type": "Point", "coordinates": [11.5, 48.1]}, amenity="fuel"),
    ]
    path = export.country("italy", _seq(tmp_path, lines, "\x1e"), tmp_path / "parts", NOW)
    data = json.loads(gzip.decompress(path.read_bytes()))
    assert data["country"] == "italy" and set(data["tiles"]) == {"n44_e008", "n48_e010"}
    vercelli = {f["id"]: f for f in data["tiles"]["n44_e008"]}
    assert list(vercelli) == ["node/1", "relation/3", "way/2"]
    assert vercelli["node/1"]["properties"] == {"amenity": "charging_station", "socket:type2": "2"}
    lon, lat = vercelli["way/2"]["geometry"]["coordinates"]  # the middle of the area
    assert 8.4 < lon < 8.42 and 45.3 < lat < 45.32
    assert [f["id"] for f in data["tiles"]["n48_e010"]] == ["node/5"]  # the parking left out


def test_an_unknown_country_is_refused(tmp_path) -> None:
    with pytest.raises(SystemExit):
        export.country("atlantis", _seq(tmp_path, []), tmp_path, NOW)


def test_the_countries_of_the_matrix(capsys) -> None:
    assert export.main(["countries"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert listed == sorted(export.COUNTRIES) and {"italy", "germany"} <= set(listed)
    # regions made of several countries would give the same stations twice
    assert not {"alps", "dach", "britain-and-ireland", "great-britain"} & set(listed)


# ------------------------------------------------------------------ together
def test_the_countries_put_together(tmp_path) -> None:
    parts = tmp_path / "parts"
    border = _station(10, 47.0, 9.5)  # in both extracts: once
    _part(parts, "switzerland", [border, _station(11, 47.1, 9.6, "fuel")])
    _part(parts, "austria", [border, _station(12, 47.2, 9.7)])
    for country in set(export.COUNTRIES) - {"switzerland", "austria"}:
        _part(parts, country, [])
    index = export.publish(parts, tmp_path / "site", None, NOW)
    assert index["format"] == 2 and index["failed"] == [] and list(index["tiles"]) == ["n46_e008"]
    line = index["tiles"]["n46_e008"]
    assert (line["chargers"], line["fuel"], line["ocm"]) == (2, 1, 0)
    assert line["countries"] == ["austria", "switzerland"]
    raw = (tmp_path / "site" / "n46_e008.geojson.gz").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == line["sha256"] and line["bytes"] == len(raw)
    data = json.loads(gzip.decompress(raw))
    assert [f["id"] for f in data["features"]] == ["node/10", "node/11", "node/12"]
    assert data["attribution"] == "© OpenStreetMap contributors" and "ocm" not in data
    assert index["source"].startswith("OpenStreetMap extracts of Geofabrik")
    # the same data, the same bytes: nothing new to upload
    again = export.publish(parts, tmp_path / "again", None, NOW)
    assert again["tiles"]["n46_e008"]["sha256"] == line["sha256"]


def test_a_country_that_failed_keeps_its_squares(tmp_path) -> None:
    parts = tmp_path / "parts"
    for country in export.COUNTRIES:
        _part(parts, country, [_station(1, 45.3, 8.4)] if country == "italy" else [])
    first = export.publish(parts, tmp_path / "site", None, NOW)
    (parts / "italy.json.gz").unlink()  # this week Italy's job failed
    later = export.publish(parts, tmp_path / "site2", first, NOW.replace(day=14))
    assert later["failed"] == ["italy"] and later["kept"] == ["n44_e008"]
    assert later["tiles"]["n44_e008"] == first["tiles"]["n44_e008"]  # last week's file stays
    assert not (tmp_path / "site2" / "n44_e008.geojson.gz").exists()  # not uploaded again
    assert (tmp_path / "site2" / "remove.txt").read_text("utf-8") == ""  # nor removed
    # the week after, Italy has nothing there any more: the file goes
    _part(parts, "italy", [])
    gone = export.publish(parts, tmp_path / "site3", later, NOW.replace(day=21))
    assert gone["tiles"] == {} and (tmp_path / "site3" / "remove.txt").read_text() == (
        "n44_e008.geojson.gz\n"
    )


# ------------------------------------------------------------------ Open Charge Map
REFERENCE = {
    "DataProviders": [
        {"ID": 1, "Title": "Open Charge Map Contributors", "License": CC_BY},
        {"ID": 2, "Title": "Registro Demo", "License": "© Demo, all rights reserved"},
    ],
    "StatusTypes": [{"ID": 50, "IsOperational": True}, {"ID": 100, "IsOperational": False}],
    "Operators": [{"ID": 7, "Title": "Operatore Demo"}],
    "ConnectionTypes": [{"ID": 33, "Title": "CCS (Type 2)"}],
    "Countries": [{"ID": 112, "ISOCode": "IT"}],
}


def _poi(number: int, provider: int, lat: float = 45.31, lon: float = 8.43, status: int = 50):
    return {
        "ID": number,
        "DataProviderID": provider,
        "OperatorID": 7,
        "StatusTypeID": status,
        "UsageCost": "0,59 €/kWh",
        "AddressInfo": {
            "Title": f"Colonnina Demo {number}",
            "AddressLine1": "Via Esempio 1",
            "Town": "Vercelli",
            "Latitude": lat,
            "Longitude": lon,
            "CountryID": 112,
            "ContactEmail": "demo@example.invalid",
        },  # fmt: skip
        "Connections": [
            {
                "ConnectionTypeID": 33,
                "PowerKW": 50,
                "CurrentTypeID": 30,
                "Quantity": 2,
                "Comments": "x",
            }
        ],  # fmt: skip
        "UserComments": [{"Comment": "not kept"}],
    }


@pytest.fixture
def ocm_api(monkeypatch):
    asked: list[tuple[str, str]] = []

    def get(url: str, key: str, timeout: float = 300) -> Any:
        asked.append((url, key))
        if url.endswith("referencedata/"):
            return REFERENCE
        if "countrycode=IT" in url:
            return [_poi(1, 1), _poi(2, 2), _poi(3, 1, 46.9, 7.4)]
        if "countrycode=DE" in url:
            raise export.Failed("HTTP 503")
        return []

    monkeypatch.setattr(export, "_get", get)
    monkeypatch.setattr(export.time, "sleep", lambda s: None)
    return asked


def test_open_charge_map_only_under_cc_by_4(tmp_path, ocm_api, capsys) -> None:
    path = export.ocm(tmp_path, key=DEMO_KEY)
    data = json.loads(gzip.decompress(path.read_bytes()))
    assert data["state"] == "ok" and data["failed"] == ["DE"] and "IT" in data["countries"]
    points = data["tiles"]["n44_e008"]
    assert [p["ID"] for p in points] == [1]  # 2 is not CC BY 4.0
    point = points[0]
    assert point["DataProvider"] == {"Title": "Open Charge Map Contributors", "License": CC_BY}
    assert point["OperatorInfo"] == {"Title": "Operatore Demo"}
    assert point["AddressInfo"]["Country"] == {"ISOCode": "IT"}
    assert "ContactEmail" not in point["AddressInfo"] and "UserComments" not in point
    assert point["Connections"] == [{"ConnectionType": {"Title": "CCS (Type 2)"}, "PowerKW": 50,
                                     "CurrentTypeID": 30, "Quantity": 2}]  # fmt: skip
    # the key: in the header only, never in an address nor in what is printed
    assert all(key == DEMO_KEY and DEMO_KEY not in url for url, key in ocm_api)
    assert DEMO_KEY not in capsys.readouterr().out


def test_without_the_secret_nothing_is_asked(tmp_path, ocm_api, monkeypatch) -> None:
    monkeypatch.delenv("OCM_API_KEY", raising=False)
    data = json.loads(gzip.decompress(export.ocm(tmp_path).read_bytes()))
    assert data["state"] == "no_key" and data["tiles"] == {} and ocm_api == []


def test_the_key_goes_in_a_header(monkeypatch) -> None:
    seen: list[Any] = []

    class Answer:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b"[]"

    def urlopen(request, timeout):
        seen.append(request)
        return Answer()

    monkeypatch.setattr(export.urllib.request, "urlopen", urlopen)
    assert export._get(export.OCM_API + "poi/?countrycode=IT", DEMO_KEY) == []
    assert seen[0].get_header("X-api-key") == DEMO_KEY and DEMO_KEY not in seen[0].full_url


def test_the_squares_carry_open_charge_map(tmp_path, ocm_api) -> None:
    parts = tmp_path / "parts"
    for country in export.COUNTRIES:
        _part(parts, country, [])
    export.ocm(parts, key=DEMO_KEY)
    index = export.publish(parts, tmp_path / "site", None, NOW)
    assert index["ocm"]["state"] == "ok" and index["ocm"]["license"] == "CC-BY-4.0"
    assert index["ocm"]["attribution"].startswith("© Open Charge Map contributors")
    assert index["tiles"]["n44_e008"]["ocm"] == 1
    data = json.loads(gzip.decompress((tmp_path / "site" / "n44_e008.geojson.gz").read_bytes()))
    assert data["ocm_license"] == "CC-BY-4.0" and [p["ID"] for p in data["ocm"]] == [1]

# ------------------------------------------------------------------ the squares
def test_the_squares_of_2_degrees() -> None:
    assert export.tile_name(45.33, 8.41) == "n44_e008"  # Vercelli
    assert export.tile_name(48.78, 9.18) == "n48_e008"  # Stuttgart
    assert export.tile_name(40.4, -3.7) == "n40_w004"
    assert export.tile_name(-0.5, -0.5) == "s02_w002"
    assert export.tile_box("n44_e008") == (44, 8, 46, 10)
    assert export.tile_box("n38_w010") == (38, -10, 40, -8)
    assert export.tiles_of_box(44, 8, 48, 12) == ["n44_e008", "n44_e010", "n46_e008", "n46_e010"]


def test_only_the_tags_the_app_reads() -> None:
    element = {
        "type": "way",
        "id": 7,
        "center": {"lat": 45.3, "lon": 8.4},
        "tags": {
            "amenity": "charging_station",
            "socket:type2": "2",
            "socket:type2:output": "22 kW",
            "operator": "Esempio",
            "phone": "+39 000",
            "website": "https://example.org",
            "description": "a long text",
        },
    }
    found = export.feature(element)
    assert found["id"] == "way/7" and found["geometry"]["coordinates"] == [8.4, 45.3]
    assert set(found["properties"]) == {
        "amenity",
        "socket:type2",
        "socket:type2:output",
        "operator",
    }
    assert export.feature({"type": "node", "id": 1, "tags": {"amenity": "fuel"}}) is None


def test_the_same_data_gives_the_same_file(tmp_path) -> None:
    one = export.collection("n44_e008", [], "2026-12-07T02:30:00+00:00")
    two = export.collection("n44_e008", [], "2026-12-07T02:30:00+00:00")
    assert one == two  # no time in the gzip header: nothing to publish when nothing changed


# ------------------------------------------------------------------ the workflow
def test_the_workflow() -> None:
    path = ROOT / ".github" / "workflows" / "data.yml"
    flow = yaml.safe_load(path.read_text("utf-8"))
    job = flow["jobs"]["country"]
    assert job["strategy"]["max-parallel"] == 4 and job["strategy"]["fail-fast"] is False
    assert job["timeout-minutes"] == 60
    steps = " ".join(str(s.get("run", "")) for s in job["steps"])
    assert "download.geofabrik.de/europe/" in steps and "osmium tags-filter" in steps
    publish = flow["jobs"]["publish"]
    text = path.read_text("utf-8")
    assert text.count("secrets.OCM_API_KEY") == 1  # only into the environment of one step
    ocm_step = next(s for s in publish["steps"] if s.get("name") == "Open Charge Map")
    assert ocm_step["env"]["OCM_API_KEY"] == "${{ secrets.OCM_API_KEY }}"
    release = " ".join(str(s.get("run", "")) for s in publish["steps"])
    assert "gh release upload data" in release and "gh release create data" in release

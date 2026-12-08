"""The charging and petrol stations of Europe, as small files the integration downloads instead
of asking Overpass every time a map opens.

0.5.1b6: from the country extracts of Geofabrik, filtered with osmium, no longer from Overpass
(which was down for a whole evening and cancelled the export of 0.5.1b3 after six hours). Run by
.github/workflows/data.yml, one job per country, then one that puts them together:

    python tools/osm_export.py countries
        the Geofabrik extracts, as the JSON list of the workflow's matrix
    python tools/osm_export.py country --id italy --input stations.geojsonseq --out parts
        one country: `osmium export -f geojsonseq` of the stations -> parts/italy.json.gz
    python tools/osm_export.py ocm --out parts
        Open Charge Map (key in OCM_API_KEY), only the points under CC BY 4.0 -> parts/ocm.json.gz
    python tools/osm_export.py publish --parts parts --old old/index.json --out site
        one gzipped GeoJSON per square of 2° (TILE) and index.json, for the release "data";
        site/remove.txt: the files of the release no longer wanted

A square of a country whose job failed keeps last week's file. Only the Python standard library.

© OpenStreetMap contributors, data under the Open Database License (ODbL) 1.0.
Open Charge Map: © Open Charge Map contributors and their data providers, CC BY 4.0.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

USER_AGENT = "car-costs-data/2 (+https://github.com/EdisonACDC/car-costs-data)"
TILE = 2  # degrees: one file
FORMAT = 2  # 2: files of the release "data", with Open Charge Map
ATTRIBUTION = "© OpenStreetMap contributors"
LICENSE = "ODbL-1.0"
LICENSE_URL = "https://opendatacommons.org/licenses/odbl/1-0/"
OCM_API = "https://api.openchargemap.io/v3/"
OCM_ATTRIBUTION = "© Open Charge Map contributors and their data providers"
OCM_LICENSE = "CC-BY-4.0"
OCM_LICENSE_URL = "https://creativecommons.org/licenses/by/4.0/"
OCM_MAX = 250000
OCM_TRIES = 3
# the data providers' licences kept: CC BY 4.0 only
CC_BY_4 = re.compile(r"CC[\s-]*BY[\s-]*4\.0|Creative\s+Commons\s+Attribution\s+4\.0", re.I)

# Geofabrik's extracts of Europe, one per country (regions made of several countries left
# out), with the countries Open Charge Map is asked for
COUNTRIES: dict[str, tuple[str, ...]] = {
    "albania": ("AL",),
    "andorra": ("AD",),
    "austria": ("AT",),
    "belarus": ("BY",),
    "belgium": ("BE",),
    "bosnia-herzegovina": ("BA",),
    "bulgaria": ("BG",),
    "croatia": ("HR",),
    "cyprus": ("CY",),
    "czech-republic": ("CZ",),
    "denmark": ("DK",),
    "estonia": ("EE",),
    "faroe-islands": ("FO",),
    "finland": ("FI",),
    "france": ("FR",),
    "georgia": ("GE",),
    "germany": ("DE",),
    "greece": ("GR",),
    "guernsey-jersey": ("GG", "JE"),
    "hungary": ("HU",),
    "iceland": ("IS",),
    "ireland-and-northern-ireland": ("IE",),
    "isle-of-man": ("IM",),
    "italy": ("IT", "SM", "VA"),
    "kosovo": ("XK",),
    "latvia": ("LV",),
    "liechtenstein": ("LI",),
    "lithuania": ("LT",),
    "luxembourg": ("LU",),
    "macedonia": ("MK",),
    "malta": ("MT",),
    "moldova": ("MD",),
    "monaco": ("MC",),
    "montenegro": ("ME",),
    "netherlands": ("NL",),
    "norway": ("NO",),
    "poland": ("PL",),
    "portugal": ("PT",),
    "romania": ("RO",),
    "serbia": ("RS",),
    "slovakia": ("SK",),
    "slovenia": ("SI",),
    "spain": ("ES",),
    "sweden": ("SE",),
    "switzerland": ("CH",),
    "turkey": ("TR",),
    "ukraine": ("UA",),
    "united-kingdom": ("GB",),
}

# the tags the app reads (custom_components/car_costs/sources/osm.py), nothing else
TAGS = frozenset(
    {
        "amenity",
        "name",
        "operator",
        "network",
        "brand",
        "capacity",
        "fee",
        "charge",
        "opening_hours",
        "access",
        "motorcar",
        "bicycle",
        "hgv",
        "addr:street",
        "addr:housenumber",
        "addr:city",
        "addr:place",
    }
)
PREFIXES = ("socket:", "fuel:")


# ------------------------------------------------------------------------------ squares
def tile_name(lat: float, lon: float) -> str:
    """The square of 2° a point is in: "n44_e008" covers 44–46° N, 8–10° E."""
    south = math.floor(lat / TILE + 1e-9) * TILE
    west = math.floor(lon / TILE + 1e-9) * TILE
    return (
        f"{'n' if south >= 0 else 's'}{abs(south):02d}_{'e' if west >= 0 else 'w'}{abs(west):03d}"
    )


def tile_box(name: str) -> tuple[int, int, int, int]:
    """ "n44_e008" -> (44, 8, 46, 10)."""
    lat, lon = name.split("_")
    south = int(lat[1:]) * (1 if lat[0] == "n" else -1)
    west = int(lon[1:]) * (1 if lon[0] == "e" else -1)
    return south, west, south + TILE, west + TILE


def tiles_of_box(south: int, west: int, north: int, east: int) -> list[str]:
    return [
        tile_name(lat + 0.5, lon + 0.5)
        for lat in range(south, north, TILE)
        for lon in range(west, east, TILE)
    ]


# ----------------------------------------------------------------------- OpenStreetMap
def feature(element: dict[str, Any]) -> dict[str, Any] | None:
    """An element (lat/lon or center) as a GeoJSON point with the tags the app reads."""
    centre = element.get("center") or {}
    lat = element.get("lat", centre.get("lat"))
    lon = element.get("lon", centre.get("lon"))
    tags = element.get("tags") or {}
    if lat is None or lon is None or tags.get("amenity") not in ("charging_station", "fuel"):
        return None
    kept = {k: str(v)[:120] for k, v in tags.items() if k in TAGS or k.startswith(PREFIXES)}
    return {
        "type": "Feature",
        "id": f"{element.get('type', 'node')}/{element.get('id')}",
        "geometry": {"type": "Point", "coordinates": [round(lon, 6), round(lat, 6)]},
        "properties": kept,
    }


def _points(geometry: dict[str, Any]) -> list[tuple[float, float]]:
    """Every position of a geometry, (lon, lat); of a polygon only the outer ring."""
    kind, coords = geometry.get("type"), geometry.get("coordinates")
    if not coords:
        return []
    if kind == "Point":
        return [(coords[0], coords[1])]
    if kind == "LineString":
        return [(c[0], c[1]) for c in coords]
    if kind == "Polygon":
        return [(c[0], c[1]) for c in coords[0]]
    if kind == "MultiPolygon":
        return [(c[0], c[1]) for polygon in coords for c in polygon[0]]
    return []


def element_of(line: dict[str, Any]) -> dict[str, Any] | None:
    """One feature of `osmium export -f geojsonseq -a type,id` as an element with its centre:
    a way or an area is where its positions are on average."""
    props = dict(line.get("properties") or {})
    kind = str(props.pop("@type", "node"))
    number = props.pop("@id", None)
    points = _points(line.get("geometry") or {})
    if not points or number is None or kind not in ("node", "way", "relation"):
        return None
    lon = sum(p[0] for p in points) / len(points)
    lat = sum(p[1] for p in points) / len(points)
    return {"type": kind, "id": number, "lat": lat, "lon": lon, "tags": props}


def read_geojsonseq(path: Path) -> list[dict[str, Any]]:
    """The features of osmium's export, one per line (a record separator is allowed)."""
    found = []
    with path.open(encoding="utf-8") as f:
        for raw in f:
            raw = raw.strip().lstrip("\x1e")
            if not raw:
                continue
            element = element_of(json.loads(raw))
            if element is not None and (one := feature(element)) is not None:
                found.append(one)
    return found


def split(features: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """The features by square, each once, in the order of their ids."""
    out: dict[str, dict[str, dict[str, Any]]] = {}
    for one in features:
        lon, lat = one["geometry"]["coordinates"]
        out.setdefault(tile_name(lat, lon), {})[one["id"]] = one
    return {name: sorted(items.values(), key=lambda f: f["id"]) for name, items in out.items()}


def country(country_id: str, source: Path, out: Path, now: datetime | None = None) -> Path:
    """One country's stations by square, for the job that puts the countries together."""
    if country_id not in COUNTRIES:
        raise SystemExit(f"unknown country: {country_id}")
    features = read_geojsonseq(source)
    tiles = split(features)
    data = {
        "country": country_id,
        "generated": (now or datetime.now(UTC)).isoformat(timespec="seconds"),
        "tiles": tiles,
    }
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{country_id}.json.gz"
    path.write_bytes(gzip.compress(json.dumps(data, separators=(",", ":")).encode(), mtime=0))
    chargers = sum(1 for f in features if f["properties"].get("amenity") == "charging_station")
    print(
        f"{country_id}: {chargers} charging stations, {len(features) - chargers} petrol "
        f"stations, {len(tiles)} squares"
    )
    return path


# ---------------------------------------------------------------------- Open Charge Map
class Failed(Exception):
    """A source did not give the data."""


def _get(url: str, key: str, timeout: float = 300) -> Any:
    """GET with the key in a header: never in the address, never printed."""
    request = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Accept": "application/json", "X-API-Key": key}
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
            return json.loads(response.read())
    except urllib.error.HTTPError as err:
        raise Failed(f"HTTP {err.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as err:
        raise Failed(type(err).__name__) from None
    except ValueError:
        raise Failed("not JSON") from None


def _by_id(items: Any) -> dict[Any, dict[str, Any]]:
    return {i.get("ID"): i for i in items or [] if isinstance(i, dict)}


def ocm_point(poi: dict[str, Any], ref: dict[str, Any]) -> dict[str, Any] | None:
    """A point of the compact answer with the names the integration's parse_ocm reads, and
    nothing else; None when its data provider's licence is not CC BY 4.0."""
    provider = ref["providers"].get(poi.get("DataProviderID")) or poi.get("DataProvider") or {}
    licence = str(provider.get("License") or "")
    if not CC_BY_4.search(licence):
        return None
    info = poi.get("AddressInfo") or {}
    if info.get("Latitude") is None or info.get("Longitude") is None:
        return None
    status = ref["status"].get(poi.get("StatusTypeID")) or poi.get("StatusType") or {}
    operator = ref["operators"].get(poi.get("OperatorID")) or poi.get("OperatorInfo") or {}
    iso = (ref["countries"].get(info.get("CountryID")) or info.get("Country") or {}).get("ISOCode")
    connections = []
    for c in poi.get("Connections") or []:
        kind = ref["connections"].get(c.get("ConnectionTypeID")) or c.get("ConnectionType") or {}
        connections.append(
            {
                "ConnectionType": {"Title": str(kind.get("Title") or "?")[:40]},
                "PowerKW": c.get("PowerKW"),
                "CurrentTypeID": c.get("CurrentTypeID"),
                "Quantity": c.get("Quantity"),
            }
        )
    return {
        "ID": poi.get("ID"),
        "AddressInfo": {
            "Title": str(info.get("Title") or "")[:80],
            "AddressLine1": str(info.get("AddressLine1") or "")[:80],
            "Town": str(info.get("Town") or "")[:60],
            "Latitude": round(float(info["Latitude"]), 6),
            "Longitude": round(float(info["Longitude"]), 6),
            "Country": {"ISOCode": iso},
        },
        "Connections": connections,
        "OperatorInfo": {"Title": operator.get("Title")} if operator.get("Title") else None,
        "UsageCost": str(poi.get("UsageCost") or "")[:80] or None,
        "StatusType": {"IsOperational": status.get("IsOperational")},
        "DataProvider": {"Title": str(provider.get("Title") or "")[:80], "License": licence[:120]},
    }


def ocm(out: Path, key: str | None = None, tries: int = OCM_TRIES, pause: float = 20.0) -> Path:
    """Open Charge Map for every country, by square. Without a key nothing is asked."""
    key = (key if key is not None else os.environ.get("OCM_API_KEY", "")).strip()
    result: dict[str, Any] = {"state": "no_key", "tiles": {}, "countries": [], "failed": []}
    if not key:
        print("Open Charge Map: no key (secret OCM_API_KEY): left out")
    else:
        result["state"] = "ok"
        try:
            reference = _get(OCM_API + "referencedata/", key)
        except Failed as err:
            print(f"Open Charge Map: reference data not available ({err})")
            result["state"] = "failed"
            reference = None
        if reference is not None:
            ref = {
                "providers": _by_id(reference.get("DataProviders")),
                "status": _by_id(reference.get("StatusTypes")),
                "operators": _by_id(reference.get("Operators")),
                "connections": _by_id(reference.get("ConnectionTypes")),
                "countries": _by_id(reference.get("Countries")),
            }
            tiles: dict[str, dict[Any, dict[str, Any]]] = {}
            for code in sorted({c for codes in COUNTRIES.values() for c in codes}):
                params = {"countrycode": code, "maxresults": OCM_MAX, "compact": "true"}
                query = urllib.parse.urlencode(params | {"verbose": "false", "output": "json"})
                pois = None
                for attempt in range(tries):
                    try:
                        pois = _get(f"{OCM_API}poi/?{query}", key)
                        break
                    except Failed as err:
                        print(f"Open Charge Map {code}: {err}", flush=True)
                        if attempt + 1 < tries:
                            time.sleep(pause)
                if not isinstance(pois, list):
                    result["failed"].append(code)
                    continue
                kept = [p for p in (ocm_point(poi, ref) for poi in pois) if p]
                for point in kept:
                    info = point["AddressInfo"]
                    name = tile_name(info["Latitude"], info["Longitude"])
                    tiles.setdefault(name, {})[point["ID"]] = point
                result["countries"].append(code)
                print(f"Open Charge Map {code}: {len(kept)} of {len(pois)} under CC BY 4.0")
            result["tiles"] = {
                n: sorted(p.values(), key=lambda p: p["ID"]) for n, p in tiles.items()
            }
            if result["failed"] and not result["countries"]:
                result["state"] = "failed"
    out.mkdir(parents=True, exist_ok=True)
    path = out / "ocm.json.gz"
    path.write_bytes(gzip.compress(json.dumps(result, separators=(",", ":")).encode(), mtime=0))
    return path


# ------------------------------------------------------------------------ the release
def collection(
    name: str,
    features: list[dict[str, Any]],
    generated: str,
    ocm_points: list[dict[str, Any]] | None = None,
) -> bytes:
    data: dict[str, Any] = {
        "type": "FeatureCollection",
        "tile": name,
        "generated": generated,
        "attribution": ATTRIBUTION,
        "license": LICENSE,
        "license_url": LICENSE_URL,
        "features": features,
    }
    if ocm_points:
        data["ocm"] = ocm_points
        data["ocm_attribution"] = OCM_ATTRIBUTION
        data["ocm_license"] = OCM_LICENSE
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
    return gzip.compress(raw, compresslevel=9, mtime=0)  # the same data, the same bytes


def _read(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(gzip.decompress(path.read_bytes()))
    return data


def publish(
    parts: Path, out: Path, old: dict[str, Any] | None = None, now: datetime | None = None
) -> dict[str, Any]:
    """The countries put together: the files of the squares and index.json. A square of a
    country that failed keeps last time's file; a square nobody has any more goes."""
    generated = (now or datetime.now(UTC)).isoformat(timespec="seconds")
    old_tiles: dict[str, Any] = dict((old or {}).get("tiles") or {})
    done: dict[str, dict[str, Any]] = {}
    for path in sorted(parts.glob("*.json.gz")):
        if path.name != "ocm.json.gz":
            part = _read(path)
            done[part["country"]] = part
    failed = sorted(set(COUNTRIES) - set(done))
    ocm_path = parts / "ocm.json.gz"
    ocm_data = _read(ocm_path) if ocm_path.exists() else {"state": "no_key", "tiles": {}}
    ocm_tiles: dict[str, list[dict[str, Any]]] = ocm_data.get("tiles") or {}

    merged: dict[str, dict[str, dict[str, Any]]] = {}
    countries: dict[str, set[str]] = {}
    for country_id, part in done.items():
        for name, features in part["tiles"].items():
            merged.setdefault(name, {}).update({f["id"]: f for f in features})
            countries.setdefault(name, set()).add(country_id)

    out.mkdir(parents=True, exist_ok=True)
    for stale in out.glob("*.geojson.gz"):
        stale.unlink()
    tiles: dict[str, Any] = {}
    kept: list[str] = []
    for name in sorted(set(merged) | set(old_tiles) | set(ocm_tiles)):
        before = old_tiles.get(name) or {}
        if set(before.get("countries") or ()) & set(failed):  # its country failed this time
            tiles[name] = before
            kept.append(name)
            continue
        features = sorted(merged.get(name, {}).values(), key=lambda f: f["id"])
        points = ocm_tiles.get(name) or []
        if not features and not points:
            continue
        data = collection(name, features, generated, points)
        (out / f"{name}.geojson.gz").write_bytes(data)
        chargers = sum(1 for f in features if f["properties"].get("amenity") == "charging_station")
        tiles[name] = {
            "updated": generated,
            "chargers": chargers,
            "fuel": len(features) - chargers,
            "ocm": len(points),
            "countries": sorted(countries.get(name, ())),
            "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        }
    index = {
        "format": FORMAT,
        "generated": generated,
        "attribution": ATTRIBUTION,
        "license": LICENSE,
        "license_url": LICENSE_URL,
        "source": "OpenStreetMap extracts of Geofabrik (download.geofabrik.de)",
        "ocm": {
            "state": ocm_data.get("state"),
            "attribution": OCM_ATTRIBUTION,
            "license": OCM_LICENSE,
            "license_url": OCM_LICENSE_URL,
            "failed": ocm_data.get("failed") or [],
        },
        "tile_degrees": TILE,
        "failed": failed,  # countries whose squares are last time's
        "kept": kept,
        "tiles": tiles,
    }
    (out / "index.json").write_text(json.dumps(index, indent=1) + "\n", "utf-8")
    wanted = {f"{n}.geojson.gz" for n in tiles}
    gone = sorted(f"{n}.geojson.gz" for n in old_tiles if f"{n}.geojson.gz" not in wanted)
    (out / "remove.txt").write_text("".join(f"{g}\n" for g in gone), "utf-8")
    return index


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("countries")
    one = sub.add_parser("country")
    one.add_argument("--id", required=True)
    one.add_argument("--input", type=Path, required=True)
    one.add_argument("--out", type=Path, required=True)
    charge_map = sub.add_parser("ocm")
    charge_map.add_argument("--out", type=Path, required=True)
    together = sub.add_parser("publish")
    together.add_argument("--parts", type=Path, required=True)
    together.add_argument("--old", type=Path)
    together.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)

    if args.command == "countries":
        print(json.dumps(sorted(COUNTRIES)))
    elif args.command == "country":
        country(args.id, args.input, args.out)
    elif args.command == "ocm":
        ocm(args.out)
    else:
        old = None
        if args.old and args.old.exists():
            old = json.loads(args.old.read_text("utf-8"))
            if old.get("format") != FORMAT:
                old = None
        index = publish(args.parts, args.out, old)
        tiles = index["tiles"].values()
        summary = (
            f"OSM data {index['generated']}: {len(index['tiles'])} squares, "
            f"{sum(t['chargers'] for t in tiles)} charging stations, "
            f"{sum(t['fuel'] for t in tiles)} petrol stations, "
            f"{sum(t.get('ocm', 0) for t in tiles)} Open Charge Map points "
            f"({index['ocm']['state']}); countries failed: {', '.join(index['failed']) or 'none'}"
        )
        print(summary)
        if step := os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(step, "a", encoding="utf-8") as f:
                f.write(summary + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

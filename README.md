# car-costs-data

Weekly charging and petrol station data for the map of the Home Assistant integration
[Car Costs](https://github.com/EdisonACDC/car-costs). Not an integration and not a version of it:
only data.

- **Where:** the assets of the release [`data`](https://github.com/EdisonACDC/car-costs-data/releases/tag/data):
  `index.json` (date, squares, sizes, SHA-256) and one `<square>.geojson.gz` per square of 2°
  (for example `n44_e008` = 44–46° N, 8–10° E). The integration downloads only the squares around
  its map.
- **How:** [`.github/workflows/data.yml`](.github/workflows/data.yml), every Monday and by hand:
  one job per European country downloads the extract from [Geofabrik](https://download.geofabrik.de/europe/),
  keeps `amenity=charging_station` and `amenity=fuel` with [osmium](https://osmcode.org/osmium-tool/)
  and only the tags the app reads; [Open Charge Map](https://openchargemap.org/) is added with the
  repository secret `OCM_API_KEY` (only the points under CC BY 4.0). A country that fails keeps last
  week's squares. Script: [`tools/osm_export.py`](tools/osm_export.py), standard library only.

## Licences

- © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright), data under the
  [Open Database License (ODbL) 1.0](https://opendatacommons.org/licenses/odbl/1-0/). Extracts by Geofabrik GmbH.
- Open Charge Map: © Open Charge Map contributors and their data providers, only the points under
  [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
- The code of this repository: MIT.

## ☕ Buy me a coffee

[ko-fi.com/edisonacdc](https://ko-fi.com/edisonacdc)

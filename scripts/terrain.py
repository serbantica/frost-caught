"""Real terrain under the virtual orchard (Copernicus DEM GLO-30, public).

Reads the sensor positions in spec/settings/orchard-apple.json, fills each
sensor's alt_m, slope_deg and aspect from the DEM, and draws the light relief
map shown behind the sensors on the replay page (replay/terrain.png plus its
bounds in replay/terrain.json).

The DEM tile is public, on AWS Open Data:
  https://copernicus-dem-30m.s3.amazonaws.com/Copernicus_DSM_COG_10_N45_00_E026_00_DEM/Copernicus_DSM_COG_10_N45_00_E026_00_DEM.tif
Run once after changing sensor positions:
  pip install rasterio numpy pillow
  python3 scripts/terrain.py path/to/that.tif
"""
import json
import sys
from pathlib import Path

import numpy as np
import rasterio
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
SETTING = ROOT / "spec/settings/orchard-apple.json"
OUT_PNG = ROOT / "replay/terrain.png"
OUT_JSON = ROOT / "replay/terrain.json"
FRAME_W_M, FRAME_H_M = 1000, 750      # 4:3, same as the map's 400x300 viewBox
PX_W, PX_H = 800, 600
CONTOUR_M, INDEX_M = 10, 50
ASPECTS = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
ATTRIBUTION = ("Terrain: Copernicus DEM GLO-30, © DLR e.V. 2010-2014 and © Airbus Defence and Space "
               "GmbH 2014-2018, provided under COPERNICUS by the European Union and ESA.")


def main(dem_path):
    s = json.loads(SETTING.read_text())
    dem = rasterio.open(dem_path)
    sensors = s["sensors"]
    lat_c = (max(x["lat"] for x in sensors) + min(x["lat"] for x in sensors)) / 2
    lon_c = (max(x["lon"] for x in sensors) + min(x["lon"] for x in sensors)) / 2
    m_lat = 1 / 111320
    m_lon = m_lat / np.cos(np.radians(lat_c))

    def z(lat, lon):
        return float(next(dem.sample([(lon, lat)]))[0])

    for x in sensors:
        h = 45  # metres either side, about 1.5 DEM cells
        zx = (z(x["lat"], x["lon"] + h * m_lon) - z(x["lat"], x["lon"] - h * m_lon)) / (2 * h)
        zy = (z(x["lat"] + h * m_lat, x["lon"]) - z(x["lat"] - h * m_lat, x["lon"])) / (2 * h)
        slope = float(np.degrees(np.arctan(np.hypot(zx, zy))))
        x["alt_m"] = round(z(x["lat"], x["lon"]))
        x["slope_deg"] = round(slope)
        x["aspect"] = "flat" if slope < 2 else ASPECTS[int(((np.degrees(np.arctan2(-zx, -zy)) % 360) + 22.5) // 45) % 8]
    s["site"]["terrain_source"] = "Copernicus DEM GLO-30 (alt_m, slope_deg, aspect read from it)"
    SETTING.write_text(json.dumps(s, indent=1, ensure_ascii=False) + "\n")

    west, east = lon_c - FRAME_W_M / 2 * m_lon, lon_c + FRAME_W_M / 2 * m_lon
    south, north = lat_c - FRAME_H_M / 2 * m_lat, lat_c + FRAME_H_M / 2 * m_lat
    # sample the DEM on the output grid (bilinear, from a padded window)
    win = rasterio.windows.from_bounds(west - 0.002, south - 0.002, east + 0.002, north + 0.002, dem.transform)
    a = dem.read(1, window=win).astype(np.float32)
    inv = ~dem.window_transform(win)
    lons = np.linspace(west, east, PX_W)
    lats = np.linspace(north, south, PX_H)
    LON, LAT = np.meshgrid(lons, lats)
    col, row = inv * (LON, LAT)
    col -= 0.5; row -= 0.5
    c0, r0 = np.floor(col).astype(int), np.floor(row).astype(int)
    fc, fr = col - c0, row - r0
    g = (a[r0, c0] * (1 - fc) * (1 - fr) + a[r0, c0 + 1] * fc * (1 - fr)
         + a[r0 + 1, c0] * (1 - fc) * fr + a[r0 + 1, c0 + 1] * fc * fr)

    px = FRAME_W_M / PX_W
    gy, gx = np.gradient(g, px, px)
    slope = np.arctan(np.hypot(gx, gy))
    aspect = np.arctan2(-gx, gy)
    az, alt = np.radians(315), np.radians(45)
    shade = np.clip(np.sin(alt) * np.cos(slope) + np.cos(alt) * np.sin(slope) * np.cos(az - aspect), 0, 1)

    base = np.array([243, 246, 241], dtype=np.float32)          # page's map background
    # light hypsometric tint: cool green-grey in the low ground, warm sand on the hill
    t = ((g - g.min()) / max(float(g.max() - g.min()), 1.0))[..., None]
    low, high = np.array([236, 243, 240], dtype=np.float32), np.array([246, 242, 230], dtype=np.float32)
    img = (low * (1 - t) + high * t) * (0.90 + 0.10 * shade[..., None])
    band = np.floor(g / CONTOUR_M)
    edge = (band != np.roll(band, 1, 0)) | (band != np.roll(band, 1, 1))
    idx = edge & (np.floor(g / INDEX_M) != np.roll(np.floor(g / INDEX_M), 1, 0)) | \
        edge & (np.floor(g / INDEX_M) != np.roll(np.floor(g / INDEX_M), 1, 1))
    img[edge] = img[edge] * 0.6 + np.array([190, 202, 186]) * 0.4
    img[idx] = img[idx] * 0.3 + np.array([165, 178, 160]) * 0.7
    Image.fromarray(img.clip(0, 255).astype(np.uint8)).save(OUT_PNG, optimize=True)

    OUT_JSON.write_text(json.dumps({
        "west": west, "east": east, "south": south, "north": north,
        "width_m": FRAME_W_M, "height_m": FRAME_H_M,
        "contour_m": CONTOUR_M, "index_m": INDEX_M,
        "attribution": ATTRIBUTION,
    }, indent=2) + "\n")
    print({x["id"]: (x["alt_m"], x["slope_deg"], x["aspect"]) for x in sensors})


if __name__ == "__main__":
    main(sys.argv[1])

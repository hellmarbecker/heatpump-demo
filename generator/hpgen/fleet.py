"""The heat pump fleet: static attributes per pump (the `pumps` dimension table)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

import numpy as np

# name, rated thermal kW, supports cooling, weight, heat source
# The air-to-water models (AW, HX) are drawn by weight; a ground-source (brine-to-water, BW) model
# replaces an AW model afterwards, by country share (GROUND_SHARE). New models go at the end, so the
# draws (and the model per pump) of existing fleets do not change.
MODELS = [
    ("AW-6", 6.0, False, 0.20, "air"),
    ("AW-9", 9.0, True, 0.28, "air"),
    ("AW-12", 12.0, True, 0.22, "air"),
    ("AW-16 Pro", 16.0, True, 0.10, "air"),
    ("HX-8 Hybrid", 8.0, False, 0.12, "air"),
    ("HX-12 Hybrid", 12.0, False, 0.08, "air"),
    ("BW-6", 6.0, True, 0.0, "ground"),
    ("BW-10", 10.0, True, 0.0, "ground"),
    ("BW-14", 14.0, True, 0.0, "ground"),
]
N_AIR_MODELS = 6
GROUND_MODEL = {"AW-6": "BW-6", "AW-9": "BW-10", "AW-12": "BW-14", "AW-16 Pro": "BW-14"}  # hybrids stay air
# share of ground-source pumps among the non-hybrid pumps per country (boreholes are common in the
# Nordics and the Alps, rare in the south)
GROUND_SHARE = {"SE": 0.55, "NO": 0.45, "CH": 0.40, "AT": 0.30, "DK": 0.25, "DE": 0.18,
                "NL": 0.15, "PL": 0.12, "FR": 0.08, "IT": 0.05}
FIRMWARES = [("4.2.1", 0.25), ("4.3.0", 0.45), ("5.0.2", 0.30)]

# code, annual mean °C, seasonal amplitude °C, lat range, lon range, weight
COUNTRIES = [
    ("DE", 9.5, 9.0, (47.5, 54.5), (6.0, 14.5), 0.30),
    ("NL", 10.5, 7.0, (51.0, 53.4), (3.5, 7.0), 0.10),
    ("FR", 12.0, 8.0, (43.5, 50.5), (-1.0, 7.5), 0.15),
    ("AT", 8.5, 10.0, (46.5, 48.8), (9.6, 16.8), 0.07),
    ("CH", 8.0, 9.5, (46.0, 47.7), (6.1, 10.4), 0.05),
    ("SE", 6.0, 11.0, (55.5, 63.0), (12.0, 18.5), 0.10),
    ("NO", 5.0, 11.0, (58.0, 63.5), (5.5, 11.5), 0.06),
    ("DK", 8.5, 8.0, (54.8, 57.5), (8.2, 12.5), 0.05),
    ("PL", 8.5, 10.5, (50.0, 54.5), (14.5, 23.5), 0.07),
    ("IT", 13.5, 9.0, (44.0, 46.5), (7.0, 13.5), 0.05),
]


@dataclass
class Fleet:
    n: int
    pump_id: np.ndarray
    model_idx: np.ndarray
    firmware_idx: np.ndarray
    country_idx: np.ndarray
    lat: np.ndarray
    lon: np.ndarray
    install_date: list[date]
    # simulation-only attributes
    rated_kw: np.ndarray
    cooling: np.ndarray
    ground: np.ndarray         # ground source (brine from a borehole) instead of outdoor air
    climate_mean: np.ndarray
    climate_amp: np.ndarray
    report_offset_s: np.ndarray
    degraded: np.ndarray       # slow refrigerant leak -> lower COP / p_low
    sg_participant: np.ndarray  # utility may block it at peak hours
    silent_night: np.ndarray
    dhw_affinity: np.ndarray

    def pump_rows(self) -> dict[str, list]:
        return {
            "pump_id": self.pump_id.tolist(),
            "serial": [f"HP{int(m):02d}-{int(p):07d}" for m, p in zip(self.model_idx, self.pump_id)],
            "model": [MODELS[i][0] for i in self.model_idx],
            "rated_kw": self.rated_kw.tolist(),
            "source": [MODELS[i][4] for i in self.model_idx],
            "firmware": [FIRMWARES[i][0] for i in self.firmware_idx],
            "country": [COUNTRIES[i][0] for i in self.country_idx],
            "lat": self.lat.tolist(),
            "lon": self.lon.tolist(),
            "install_date": self.install_date,
        }


def build_fleet(n: int, seed: int = 7) -> Fleet:
    rng = np.random.default_rng(seed)
    pick = lambda table, w_idx: rng.choice(len(table), size=n, p=[t[w_idx] for t in table])  # noqa: E731
    model_idx = pick(MODELS, 3)  # weight 0 for the BW models: same draws as before they existed
    firmware_idx = pick(FIRMWARES, 1)
    country_idx = pick(COUNTRIES, 5)
    lat = np.array([rng.uniform(*COUNTRIES[c][3]) for c in country_idx], dtype=np.float32)
    lon = np.array([rng.uniform(*COUNTRIES[c][4]) for c in country_idx], dtype=np.float32)
    base = date(2019, 1, 1)
    install_date = [base + timedelta(days=int(d)) for d in rng.integers(0, 365 * 7, n)]
    climate_mean = np.array([COUNTRIES[c][1] for c in country_idx], dtype=np.float32)
    # latitude within the country shifts the climate a little
    climate_mean += rng.normal(0, 1.0, n).astype(np.float32)
    names = [m[0] for m in MODELS]
    g_rng = np.random.default_rng(seed + 1)  # own stream: the draws below stay as they were
    share = np.array([GROUND_SHARE[COUNTRIES[c][0]] for c in country_idx])
    to_ground = (g_rng.random(n) < share) & np.isin(model_idx, [names.index(a) for a in GROUND_MODEL])
    model_idx = model_idx.copy()
    model_idx[to_ground] = [names.index(GROUND_MODEL[names[i]]) for i in model_idx[to_ground]]
    return Fleet(
        n=n,
        pump_id=np.arange(1, n + 1, dtype=np.uint32),
        model_idx=model_idx,
        firmware_idx=firmware_idx,
        country_idx=country_idx,
        lat=lat,
        lon=lon,
        install_date=install_date,
        rated_kw=np.array([MODELS[i][1] for i in model_idx], dtype=np.float32),
        cooling=np.array([MODELS[i][2] for i in model_idx]),
        ground=np.array([MODELS[i][4] == "ground" for i in model_idx]),
        climate_mean=climate_mean,
        climate_amp=np.array([COUNTRIES[c][2] for c in country_idx], dtype=np.float32),
        report_offset_s=rng.integers(0, 60, n).astype(np.int64),
        degraded=rng.random(n) < 0.01,
        sg_participant=rng.random(n) < 0.15,
        silent_night=rng.random(n) < 0.3,
        dhw_affinity=rng.uniform(0.5, 1.5, n).astype(np.float32),
    )

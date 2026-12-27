import glob
import json
import math
import os
import re
from io import StringIO

import folium
import networkx as nx
import numpy as np
import pandas as pd
import requests
import streamlit as st
from streamlit_folium import st_folium

st.set_page_config(
    page_title="Noida Colored-Road Traffic Router",
    page_icon="🗺️",
    layout="wide",
)

DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

OVERPASS_ENDPOINTS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
]

ROAD_CACHE_FILE = "noida_roads_cache.json"

# Typical Noida urban free-flow speeds (km/h), calibrated around dataset median (36 km/h)
HIGHWAY_FREEFLOW_KMPH = {
    "motorway": 65.0,
    "motorway_link": 40.0,
    "trunk": 50.0,
    "trunk_link": 35.0,
    "primary": 42.0,
    "primary_link": 30.0,
    "secondary": 36.0,
    "secondary_link": 26.0,
    "tertiary": 30.0,
    "tertiary_link": 24.0,
    "unclassified": 24.0,
    "residential": 22.0,
    "living_street": 16.0,
}

HIGHWAY_WEIGHT_PX = {
    "motorway": 5.5,
    "trunk": 5.0,
    "primary": 4.5,
    "secondary": 3.8,
    "tertiary": 3.2,
    "motorway_link": 3.5,
    "trunk_link": 3.2,
    "primary_link": 3.0,
    "secondary_link": 2.6,
    "tertiary_link": 2.4,
    "unclassified": 2.2,
    "residential": 2.0,
    "living_street": 1.8,
}

DRIVABLE_HIGHWAYS = set(HIGHWAY_FREEFLOW_KMPH.keys())
SENSOR_INFLUENCE_RADIUS_M = 650.0


def extract_sector_num(name: str) -> int:
    m = re.search(r"Sector[_\s]*(\d+)", str(name), re.IGNORECASE)
    return int(m.group(1)) if m else 999


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2.0 * r * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))


def congestion_color(congestion_pct: float, in_sensor_zone: bool = True) -> tuple[str, str]:
    """Returns (status_label, hex_color) using Google Maps-style road traffic colors."""
    if not in_sensor_zone:
        return "Estimated (Outer Road)", "#94a3b8"
    if pd.isna(congestion_pct):
        return "No Data", "#94a3b8"
    if congestion_pct < 10:
        return "Free Flow", "#16a34a"
    if congestion_pct < 20:
        return "Light Traffic", "#84cc16"
    if congestion_pct < 30:
        return "Moderate Congestion", "#f59e0b"
    if congestion_pct < 45:
        return "Heavy Congestion", "#ef4444"
    return "Severe Jam", "#7f1d1d"


def format_duration(seconds: float) -> str:
    if pd.isna(seconds) or seconds < 0:
        return "—"
    total_sec = int(round(seconds))
    mins, secs = divmod(total_sec, 60)
    if mins == 0:
        return f"{secs} sec"
    if mins < 60:
        return f"{mins} min {secs:02d} sec"
    hrs, rem_mins = divmod(mins, 60)
    return f"{hrs} hr {rem_mins} min"


# ---------------- DATA LOADING ----------------
def preprocess_dataframe(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df["Timestamp"] = pd.to_datetime(df["Timestamp_IST"], errors="coerce")
    df = df.dropna(
        subset=["Timestamp", "Latitude", "Longitude", "Current_Speed_KMPH", "FreeFlow_Speed_KMPH"]
    )
    df["Date"] = df["Timestamp"].dt.date
    df["Hour"] = df["Timestamp"].dt.hour
    df["DayNum"] = df["Timestamp"].dt.dayofweek
    df["DayName"] = df["Timestamp"].dt.day_name()
    df["DayType"] = np.where(df["DayNum"].isin([5, 6]), "Weekend", "Weekday")
    df["Sector_Num"] = df["Sector"].apply(extract_sector_num)

    ff = df["FreeFlow_Speed_KMPH"].replace(0, np.nan)
    df["Speed_Ratio"] = (df["Current_Speed_KMPH"] / ff).clip(lower=0.08, upper=1.0)
    df["Congestion_Pct"] = ((1.0 - df["Speed_Ratio"]).clip(lower=0.0)) * 100.0
    df["Route_Delay_Sec"] = pd.to_numeric(df["Route_Delay_Sec"], errors="coerce").fillna(0.0)
    return df


def _filter_duplicate_csvs(file_paths: list[str]) -> list[str]:
    base_names = {os.path.basename(f) for f in file_paths}
    out = []
    for f in sorted(file_paths):
        bn = os.path.basename(f)
        if re.search(r"\s*\(\d+\)\.csv$", bn):
            clean_bn = re.sub(r"\s*\(\d+\)\.csv$", ".csv", bn)
            if clean_bn in base_names:
                continue
        out.append(f)
    return out


@st.cache_data(ttl=1800, show_spinner=False)
def load_local_csvs(folder_path: str) -> pd.DataFrame:
    files = _filter_duplicate_csvs(glob.glob(os.path.join(folder_path, "Sector_*_TomTom_Data*.csv")))
    if not files:
        return pd.DataFrame()
    return preprocess_dataframe(pd.concat([pd.read_csv(f) for f in files], ignore_index=True))


@st.cache_data(ttl=1800, show_spinner="Fetching extra CSVs from GitHub...")
def load_github_repo_csvs(
    owner_repo: str, branch: str = "main", sectors: tuple[int, ...] = tuple(range(1, 31))
) -> pd.DataFrame:
    owner_repo = owner_repo.strip().strip("/")
    if owner_repo.startswith("https://github.com/"):
        owner_repo = owner_repo.replace("https://github.com/", "").strip("/")
    if "/" not in owner_repo:
        return pd.DataFrame()
    owner_repo = "/".join(owner_repo.split("/")[:2])
    dfs = []
    for s in sectors:
        url = f"https://raw.githubusercontent.com/{owner_repo}/{branch}/Sector_{s}_TomTom_Data.csv"
        try:
            r = requests.get(url, timeout=8)
            if r.status_code == 200 and "Timestamp_IST" in r.text[:300]:
                dfs.append(pd.read_csv(StringIO(r.text)))
        except Exception:
            continue
    return preprocess_dataframe(pd.concat(dfs, ignore_index=True)) if dfs else pd.DataFrame()


def load_uploaded_csvs(uploaded_files) -> pd.DataFrame:
    if not uploaded_files:
        return pd.DataFrame()
    dfs, seen = [], set()
    for uf in uploaded_files:
        clean_name = re.sub(r"\s*\(\d+\)\.csv$", ".csv", uf.name)
        if clean_name in seen:
            continue
        seen.add(clean_name)
        dfs.append(pd.read_csv(uf))
    return preprocess_dataframe(pd.concat(dfs, ignore_index=True))


# ---------------- OPENSTREETMAP ROAD NETWORK ----------------
def build_road_graph_from_osm(osm_json: dict) -> dict:
    """Converts Overpass JSON into a directed NetworkX routing graph + chunked road GeoJSON segments."""
    nodes = {}
    ways = []
    for el in osm_json.get("elements", []):
        if el.get("type") == "node":
            nodes[el["id"]] = (float(el["lat"]), float(el["lon"]))
        elif el.get("type") == "way":
            tags = el.get("tags", {})
            hw = tags.get("highway")
            if hw in DRIVABLE_HIGHWAYS and len(el.get("nodes", [])) >= 2:
                ways.append(el)

    G = nx.DiGraph()
    segments = []

    for way in ways:
        tags = way.get("tags", {})
        hw = tags.get("highway", "unclassified")
        name = tags.get("name", tags.get("ref", f"{hw.replace('_', ' ').title()} Road"))
        ff_kmph = HIGHWAY_FREEFLOW_KMPH.get(hw, 25.0)
        oneway_tag = str(tags.get("oneway", "")).lower()
        is_roundabout = tags.get("junction", "") in ("roundabout", "circular")

        if oneway_tag in ("-1", "reverse"):
            forward, backward = False, True
        elif oneway_tag in ("yes", "true", "1") or is_roundabout or hw == "motorway":
            forward, backward = True, False
        else:
            forward, backward = True, True

        nds = [nid for nid in way.get("nodes", []) if nid in nodes]
        if len(nds) < 2:
            continue

        for u, v in zip(nds[:-1], nds[1:]):
            lat1, lon1 = nodes[u]
            lat2, lon2 = nodes[v]
            dist_m = max(haversine_m(lat1, lon1, lat2, lon2), 1.0)
            G.add_node(u, lat=lat1, lon=lon1)
            G.add_node(v, lat=lat2, lon=lon2)
            edge_data = {
                "length_m": dist_m,
                "highway": hw,
                "name": name,
                "freeflow_kmph": ff_kmph,
                "mid_lat": (lat1 + lat2) * 0.5,
                "mid_lon": (lon1 + lon2) * 0.5,
            }
            if forward:
                G.add_edge(u, v, **edge_data)
            if backward:
                G.add_edge(v, u, **edge_data)

        chunk_coords = [[nodes[nds[0]][1], nodes[nds[0]][0]]]
        chunk_len = 0.0
        for u, v in zip(nds[:-1], nds[1:]):
            lat1, lon1 = nodes[u]
            lat2, lon2 = nodes[v]
            chunk_coords.append([lon2, lat2])
            chunk_len += haversine_m(lat1, lon1, lat2, lon2)
            if chunk_len >= 120.0:
                mid_idx = len(chunk_coords) // 2
                segments.append(
                    {
                        "coords": chunk_coords,
                        "mid_lat": chunk_coords[mid_idx][1],
                        "mid_lon": chunk_coords[mid_idx][0],
                        "highway": hw,
                        "name": name,
                        "freeflow_kmph": ff_kmph,
                        "weight": HIGHWAY_WEIGHT_PX.get(hw, 2.2),
                    }
                )
                chunk_coords = [[lon2, lat2]]
                chunk_len = 0.0

        if len(chunk_coords) >= 2:
            mid_idx = len(chunk_coords) // 2
            segments.append(
                {
                    "coords": chunk_coords,
                    "mid_lat": chunk_coords[mid_idx][1],
                    "mid_lon": chunk_coords[mid_idx][0],
                    "highway": hw,
                    "name": name,
                    "freeflow_kmph": ff_kmph,
                    "weight": HIGHWAY_WEIGHT_PX.get(hw, 2.2),
                }
            )

    if len(G) == 0:
        return {
            "G": G,
            "nodes": nodes,
            "routable_ids": [],
            "routable_lats": np.array([]),
            "routable_lons": np.array([]),
            "segments": [],
        }

    largest_scc = max(nx.strongly_connected_components(G), key=len)
    routable_ids = list(largest_scc)
    routable_lats = np.array([nodes[nid][0] for nid in routable_ids], dtype=float)
    routable_lons = np.array([nodes[nid][1] for nid in routable_ids], dtype=float)

    return {
        "G": G,
        "nodes": nodes,
        "routable_ids": routable_ids,
        "routable_lats": routable_lats,
        "routable_lons": routable_lons,
        "segments": segments,
    }


@st.cache_resource(show_spinner="Loading OpenStreetMap road network (cached after first fetch)...")
def load_road_network(south: float, west: float, north: float, east: float) -> tuple[dict, str]:
    if os.path.exists(ROAD_CACHE_FILE):
        try:
            with open(ROAD_CACHE_FILE, "r", encoding="utf-8") as f:
                cached = json.load(f)
            if cached.get("elements"):
                return build_road_graph_from_osm(cached), "local cache"
        except Exception:
            pass

    hw_regex = "|".join(sorted(DRIVABLE_HIGHWAYS))
    query = (
        f"[out:json][timeout:30];"
        f'(way["highway"~"^({hw_regex})$"]({south:.5f},{west:.5f},{north:.5f},{east:.5f}););'
        f"(._;>;);out body;"
    )
    headers = {"User-Agent": "NoidaTrafficRouter/2.0 (educational Streamlit project)"}
    last_err = ""

    for endpoint in OVERPASS_ENDPOINTS:
        try:
            resp = requests.post(endpoint, data={"data": query}, headers=headers, timeout=35)
            if resp.status_code == 200:
                osm_json = resp.json()
                if osm_json.get("elements"):
                    try:
                        with open(ROAD_CACHE_FILE, "w", encoding="utf-8") as f:
                            json.dump(osm_json, f)
                    except Exception:
                        pass
                    return build_road_graph_from_osm(osm_json), endpoint
            last_err = f"HTTP {resp.status_code} from {endpoint}"
        except Exception as e:
            last_err = f"{endpoint}: {e}"

    return (
        {
            "G": nx.DiGraph(),
            "nodes": {},
            "routable_ids": [],
            "routable_lats": np.array([]),
            "routable_lons": np.array([]),
            "segments": [],
        },
        f"FAILED: {last_err}",
    )


# ---------------- TRAFFIC ESTIMATION & INTERPOLATION ----------------
@st.cache_data(ttl=1800, show_spinner=False)
def build_sensor_snapshot(df: pd.DataFrame, day_choice: str, hour: int) -> pd.DataFrame:
    is_specific_day = day_choice in DAY_NAMES
    target_day_type = "Weekend" if day_choice in ("Weekend (Sat–Sun)", "Saturday", "Sunday") else "Weekday"

    loc_meta = df.groupby(["Sector_Num", "Sector", "Location_Name"], as_index=False).agg(
        Latitude=("Latitude", "first"),
        Longitude=("Longitude", "first"),
        FreeFlow_KMPH=("FreeFlow_Speed_KMPH", "median"),
    )

    hr_df = df[df["Hour"] == hour]
    if is_specific_day:
        primary_df = hr_df[hr_df["DayName"] == day_choice]
        fallback_df = hr_df[hr_df["DayType"] == target_day_type]
    else:
        primary_df = hr_df[hr_df["DayType"] == target_day_type]
        fallback_df = hr_df

    adj_df = df[df["Hour"].isin([(hour - 1) % 24, (hour + 1) % 24])]

    def grp_stats(sub: pd.DataFrame) -> pd.DataFrame:
        if sub.empty:
            return pd.DataFrame(columns=["Sector", "Location_Name", "ratio", "cong", "spd", "n"])
        return sub.groupby(["Sector", "Location_Name"], as_index=False).agg(
            ratio=("Speed_Ratio", "median"),
            cong=("Congestion_Pct", "median"),
            spd=("Current_Speed_KMPH", "median"),
            n=("Speed_Ratio", "count"),
        )

    p_stats = grp_stats(primary_df).set_index(["Sector", "Location_Name"])
    f_stats = grp_stats(fallback_df).set_index(["Sector", "Location_Name"])
    a_stats = grp_stats(adj_df).set_index(["Sector", "Location_Name"])

    ratios, congs, spds, counts = [], [], [], []
    for _, row in loc_meta.iterrows():
        key = (row["Sector"], row["Location_Name"])
        if key in p_stats.index and p_stats.loc[key, "n"] >= (2 if is_specific_day else 1):
            r, c, s, n = p_stats.loc[key, ["ratio", "cong", "spd", "n"]]
        elif key in f_stats.index:
            r, c, s, n = f_stats.loc[key, ["ratio", "cong", "spd", "n"]]
        elif key in a_stats.index:
            r, c, s, n = a_stats.loc[key, ["ratio", "cong", "spd", "n"]]
        else:
            r, c, s, n = 1.0, 0.0, row["FreeFlow_KMPH"], 0
        ratios.append(float(r))
        congs.append(float(c))
        spds.append(float(s))
        counts.append(int(n))

    loc_meta["Speed_Ratio"] = ratios
    loc_meta["Congestion_Pct"] = congs
    loc_meta["Est_Speed_KMPH"] = spds
    loc_meta["Samples"] = counts
    return loc_meta


def idw_interpolate(
    target_lats: np.ndarray,
    target_lons: np.ndarray,
    sensor_lats: np.ndarray,
    sensor_lons: np.ndarray,
    sensor_ratios: np.ndarray,
    sensor_congs: np.ndarray,
    k: int = 4,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Vectorized k-nearest Inverse Distance Weighting from TomTom sensors to road midpoints."""
    ref_lat = float(sensor_lats.mean())
    ref_lon = float(sensor_lons.mean())
    cos_lat = math.cos(math.radians(ref_lat))

    tx = (target_lons - ref_lon) * 111320.0 * cos_lat
    ty = (target_lats - ref_lat) * 111320.0
    sx = (sensor_lons - ref_lon) * 111320.0 * cos_lat
    sy = (sensor_lats - ref_lat) * 111320.0

    dx = tx[:, None] - sx[None, :]
    dy = ty[:, None] - sy[None, :]
    dists = np.sqrt(dx * dx + dy * dy)

    k_eff = min(k, len(sensor_lats))
    nn_idx = np.argpartition(dists, k_eff - 1, axis=1)[:, :k_eff]
    nn_dists = np.take_along_axis(dists, nn_idx, axis=1)
    min_dist = nn_dists.min(axis=1)

    weights = 1.0 / ((nn_dists + 25.0) ** 2)
    weights /= weights.sum(axis=1, keepdims=True)

    est_ratio = (weights * sensor_ratios[nn_idx]).sum(axis=1)
    est_cong = (weights * sensor_congs[nn_idx]).sum(axis=1)
    return est_ratio, est_cong, min_dist


def apply_traffic_to_graph_and_segments(road_net: dict, sensor_df: pd.DataFrame) -> dict:
    s_lats = sensor_df["Latitude"].to_numpy(dtype=float)
    s_lons = sensor_df["Longitude"].to_numpy(dtype=float)
    s_ratios = sensor_df["Speed_Ratio"].to_numpy(dtype=float)
    s_congs = sensor_df["Congestion_Pct"].to_numpy(dtype=float)
    global_ratio = float(np.median(s_ratios))
    global_cong = float(np.median(s_congs))

    segs = road_net["segments"]
    seg_lats = np.array([s["mid_lat"] for s in segs], dtype=float)
    seg_lons = np.array([s["mid_lon"] for s in segs], dtype=float)
    seg_ratios, seg_congs, seg_dists = idw_interpolate(
        seg_lats, seg_lons, s_lats, s_lons, s_ratios, s_congs
    )

    features = []
    for i, s in enumerate(segs):
        in_zone = bool(seg_dists[i] <= SENSOR_INFLUENCE_RADIUS_M)
        ratio = float(seg_ratios[i]) if in_zone else global_ratio
        cong = float(seg_congs[i]) if in_zone else global_cong
        ff = s["freeflow_kmph"]
        est_spd = max(ff * ratio, 3.0)
        status, hex_col = congestion_color(cong, in_sensor_zone=in_zone)
        features.append(
            {
                "type": "Feature",
                "geometry": {"type": "LineString", "coordinates": s["coords"]},
                "properties": {
                    "name": s["name"],
                    "highway": s["highway"].replace("_", " ").title(),
                    "status": status,
                    "color": hex_col,
                    "weight": s["weight"] if in_zone else max(s["weight"] * 0.65, 1.4),
                    "opacity": 0.9 if in_zone else 0.5,
                    "est_speed": round(est_spd, 1),
                    "freeflow": round(ff, 1),
                    "congestion_pct": round(cong, 1),
                },
            }
        )

    G = road_net["G"]
    edges = list(G.edges(data=True))
    if edges:
        e_lats = np.array([d["mid_lat"] for _, _, d in edges], dtype=float)
        e_lons = np.array([d["mid_lon"] for _, _, d in edges], dtype=float)
        e_ratios, e_congs, e_dists = idw_interpolate(
            e_lats, e_lons, s_lats, s_lons, s_ratios, s_congs
        )
        for i, (_, _, d) in enumerate(edges):
            in_zone = bool(e_dists[i] <= SENSOR_INFLUENCE_RADIUS_M)
            ratio = float(e_ratios[i]) if in_zone else global_ratio
            cong = float(e_congs[i]) if in_zone else global_cong
            ff_mps = max(d["freeflow_kmph"] / 3.6, 1.0)
            est_mps = max(ff_mps * ratio, 0.8)
            d["ff_time_sec"] = d["length_m"] / ff_mps
            d["est_time_sec"] = d["length_m"] / est_mps
            d["est_speed_kmph"] = est_mps * 3.6
            d["congestion_pct"] = cong
            d["in_zone"] = in_zone

    return {"type": "FeatureCollection", "features": features}


def snap_to_nearest_node(road_net: dict, lat: float, lon: float) -> int:
    lats = road_net["routable_lats"]
    lons = road_net["routable_lons"]
    cos_lat = math.cos(math.radians(lat))
    dy = (lats - lat) * 111320.0
    dx = (lons - lon) * 111320.0 * cos_lat
    return road_net["routable_ids"][int(np.argmin(dx * dx + dy * dy))]


def compute_route_summary(
    G: nx.DiGraph, nodes_dict: dict, start_node: int, end_node: int
) -> dict | None:
    if start_node == end_node:
        return None
    try:
        path = nx.shortest_path(G, start_node, end_node, weight="est_time_sec")
        ff_path = nx.shortest_path(G, start_node, end_node, weight="ff_time_sec")
    except nx.NetworkXNoPath:
        return None

    total_dist_m = 0.0
    total_est_sec = 0.0
    route_segments = []

    for u, v in zip(path[:-1], path[1:]):
        d = G[u][v]
        total_dist_m += d["length_m"]
        total_est_sec += d["est_time_sec"]
        _, hex_col = congestion_color(d["congestion_pct"], in_sensor_zone=d["in_zone"])
        route_segments.append(
            {
                "coords": [list(nodes_dict[u]), list(nodes_dict[v])],
                "color": hex_col,
                "name": d["name"],
                "congestion_pct": d["congestion_pct"],
            }
        )

    ff_best_sec = sum(G[u][v]["ff_time_sec"] for u, v in zip(ff_path[:-1], ff_path[1:]))
    avg_speed_kmph = (total_dist_m / 1000.0) / max(total_est_sec / 3600.0, 1e-6)
    delay_sec = max(total_est_sec - ff_best_sec, 0.0)

    return {
        "path": path,
        "route_segments": route_segments,
        "distance_km": total_dist_m / 1000.0,
        "est_sec": total_est_sec,
        "ff_sec": ff_best_sec,
        "delay_sec": delay_sec,
        "avg_speed_kmph": avg_speed_kmph,
        "detour_avoided": path != ff_path,
        "full_coords": [list(nodes_dict[n]) for n in path],
    }


def compute_24h_route_times(
    df: pd.DataFrame, road_net: dict, path: list[int], day_choice: str
) -> pd.DataFrame:
    if len(path) < 2:
        return pd.DataFrame()
    G = road_net["G"]
    edges = [G[u][v] for u, v in zip(path[:-1], path[1:])]
    e_lats = np.array([d["mid_lat"] for d in edges], dtype=float)
    e_lons = np.array([d["mid_lon"] for d in edges], dtype=float)
    e_lens = np.array([d["length_m"] for d in edges], dtype=float)
    e_ff_mps = np.array([max(d["freeflow_kmph"] / 3.6, 1.0) for d in edges], dtype=float)

    rows = []
    for hr in range(24):
        snap = build_sensor_snapshot(df, day_choice, hr)
        s_lats = snap["Latitude"].to_numpy(dtype=float)
        s_lons = snap["Longitude"].to_numpy(dtype=float)
        s_ratios = snap["Speed_Ratio"].to_numpy(dtype=float)
        s_congs = snap["Congestion_Pct"].to_numpy(dtype=float)
        global_ratio = float(np.median(s_ratios))
        e_ratios, _, e_dists = idw_interpolate(
            e_lats, e_lons, s_lats, s_lons, s_ratios, s_congs
        )
        eff_ratios = np.where(e_dists <= SENSOR_INFLUENCE_RADIUS_M, e_ratios, global_ratio)
        eff_mps = np.maximum(e_ff_mps * eff_ratios, 0.8)
        rows.append({"Hour": f"{hr:02d}:00", "Travel Time (min)": round(float((e_lens / eff_mps).sum() / 60.0), 2)})
    return pd.DataFrame(rows).set_index("Hour")


# ---------------- STREAMLIT UI ----------------
st.title("🗺️ Noida Colored-Road Traffic Router")
st.caption(
    "Click **Start (A)** and **End (B)** directly on the map to see traffic-aware travel time "
    "over real OpenStreetMap roads colored from your TomTom historical speeds."
)

with st.sidebar:
    st.header("1. Data Sources")
    raw_df = load_local_csvs(".")

    extra_repo = st.text_input(
        "Optional: Add Set 2 GitHub repo (public)",
        placeholder="e.g. owner/set2 or full URL",
        help="Automatically fetches Sector_1..30 CSVs from that public repo's main branch.",
    )
    if extra_repo.strip():
        extra_df = load_github_repo_csvs(extra_repo.strip())
        if not extra_df.empty:
            raw_df = pd.concat([raw_df, extra_df], ignore_index=True) if not raw_df.empty else extra_df
            st.success(f"Added {extra_df['Sector'].nunique()} sectors from `{extra_repo.strip()}`.")
        else:
            st.warning(f"No `Sector_*_TomTom_Data.csv` files found in `{extra_repo.strip()}` (main branch).")

    uploads = st.file_uploader("Or upload extra CSVs", type=["csv"], accept_multiple_files=True)
    if uploads:
        up_df = load_uploaded_csvs(uploads)
        if not up_df.empty:
            raw_df = pd.concat([raw_df, up_df], ignore_index=True) if not raw_df.empty else up_df

    if raw_df.empty:
        st.error("No `Sector_*_TomTom_Data.csv` files found. Add them to the repo folder or upload above.")
        st.stop()

    raw_df = raw_df.drop_duplicates(subset=["Timestamp_IST", "Sector", "Location_Name"])

    exclude_holiday = st.checkbox("Exclude Dec 25 (holiday dip)", value=False)
    if exclude_holiday:
        raw_df = raw_df[raw_df["Date"] != pd.to_datetime("2026-12-25").date()]

    if raw_df.empty:
        st.error("No rows remain after filtering.")
        st.stop()

    st.divider()
    st.header("2. Time & Day")
    day_choice = st.selectbox(
        "Day / Pattern",
        ["Weekday (Mon–Fri)", "Weekend (Sat–Sun)"] + DAY_NAMES,
        index=0,
    )
    hour_choice = st.slider("Departure Time (IST)", 0, 23, 18, format="%02d:00")

    st.divider()
    st.header("3. Start & End Controls")
    preset_pts = (
        raw_df.groupby("Sector", as_index=False)
        .agg(lat=("Latitude", "mean"), lon=("Longitude", "mean"), num=("Sector_Num", "first"))
        .sort_values("num")
    )
    sector_labels = preset_pts["Sector"].tolist()
    preset_map = {r["Sector"]: (float(r["lat"]), float(r["lon"])) for _, r in preset_pts.iterrows()}

    with st.expander("Or pick Start / End by Sector", expanded=False):
        sel_start = st.selectbox("Start Sector", sector_labels, index=0)
        sel_end = st.selectbox("End Sector", sector_labels, index=min(len(sector_labels) - 1, 3))
        if st.button("Route selected sectors", width="stretch"):
            st.session_state["start_pt"] = preset_map[sel_start]
            st.session_state["end_pt"] = preset_map[sel_end]
            st.rerun()

    c_sw, c_cl = st.columns(2)
    with c_sw:
        if st.button("⇄ Swap A/B", width="stretch"):
            s_pt, e_pt = st.session_state.get("start_pt"), st.session_state.get("end_pt")
            st.session_state["start_pt"], st.session_state["end_pt"] = e_pt, s_pt
            st.rerun()
    with c_cl:
        if st.button("Clear Route", width="stretch"):
            st.session_state["start_pt"] = None
            st.session_state["end_pt"] = None
            st.rerun()

    show_sensor_dots = st.checkbox("Show tiny sensor pins", value=False)

    st.divider()
    if st.button("↻ Refresh data", width="stretch"):
        load_local_csvs.clear()
        load_github_repo_csvs.clear()
        st.rerun()

    st.caption(
        f"**Loaded:** {raw_df['Sector'].nunique()} sectors · "
        f"{raw_df.groupby(['Sector', 'Location_Name']).ngroups} points · "
        f"{len(raw_df):,} rows  \n"
        f"**Span:** {raw_df['Timestamp'].min().strftime('%d %b')} → {raw_df['Timestamp'].max().strftime('%d %b %Y')}"
    )

# Load road network around loaded CSV points
south = float(raw_df["Latitude"].min() - 0.004)
west = float(raw_df["Longitude"].min() - 0.005)
north = float(raw_df["Latitude"].max() + 0.004)
east = float(raw_df["Longitude"].max() + 0.005)

road_net, road_source = load_road_network(south, west, north, east)
if not road_net["segments"]:
    st.error(
        f"Could not download OpenStreetMap road geometry right now ({road_source}). "
        "Wait a few seconds and rerun — Overpass public servers occasionally throttle bursts."
    )
    st.stop()

if "initialized_route" not in st.session_state:
    st.session_state["start_pt"] = preset_map[sector_labels[0]]
    st.session_state["end_pt"] = preset_map[sector_labels[-1]] if len(sector_labels) > 1 else None
    st.session_state["prev_lc"] = None
    st.session_state["prev_loc"] = None
    st.session_state["initialized_route"] = True

sensor_df = build_sensor_snapshot(raw_df, day_choice, hour_choice)
roads_geojson = apply_traffic_to_graph_and_segments(road_net, sensor_df)

start_pt = st.session_state.get("start_pt")
end_pt = st.session_state.get("end_pt")
route_info = None
if start_pt and end_pt:
    s_node = snap_to_nearest_node(road_net, start_pt[0], start_pt[1])
    e_node = snap_to_nearest_node(road_net, end_pt[0], end_pt[1])
    route_info = compute_route_summary(road_net["G"], road_net["nodes"], s_node, e_node)

# ---------------- TOP METRICS ----------------
st.subheader(f"{day_choice} at {hour_choice:02d}:00 IST")

if route_info:
    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("Est. Travel Time", format_duration(route_info["est_sec"]))
    m2.metric("Normal (Free-Flow)", format_duration(route_info["ff_sec"]))
    pct_slower = round((route_info["est_sec"] / max(route_info["ff_sec"], 1.0) - 1.0) * 100)
    m3.metric(
        "Traffic Delay",
        f"+{format_duration(route_info['delay_sec'])}",
        delta=f"{pct_slower}% slower",
        delta_color="inverse",
    )
    m4.metric("Distance", f"{route_info['distance_km']:.2f} km")
    m5.metric("Avg. Route Speed", f"{route_info['avg_speed_kmph']:.1f} km/h")
    if route_info["detour_avoided"]:
        st.info("Fastest path detoured off the normal free-flow road to avoid heavier congestion.")
elif start_pt and not end_pt:
    st.info("Start **(A)** is placed — now **click your destination (B)** anywhere on the map.")
else:
    st.info("Click anywhere on the map to place **Start (A)**, then click again to place **End (B)**.")

# ---------------- MAP RENDERING ----------------
center_lat = float((raw_df["Latitude"].min() + raw_df["Latitude"].max()) / 2.0)
center_lon = float((raw_df["Longitude"].min() + raw_df["Longitude"].max()) / 2.0)

m = folium.Map(location=[center_lat, center_lon], zoom_start=14, tiles="cartodb positron")

folium.GeoJson(
    roads_geojson,
    name="Traffic Roads",
    style_function=lambda feat: {
        "color": feat["properties"]["color"],
        "weight": feat["properties"]["weight"],
        "opacity": feat["properties"]["opacity"],
    },
    tooltip=folium.GeoJsonTooltip(
        fields=["name", "highway", "status", "est_speed", "freeflow", "congestion_pct"],
        aliases=["Road:", "Class:", "Traffic:", "Est. Speed (km/h):", "Free Flow (km/h):", "Congestion (%):"],
        sticky=False,
    ),
).add_to(m)

if show_sensor_dots:
    for _, r in sensor_df.iterrows():
        folium.CircleMarker(
            location=[r["Latitude"], r["Longitude"]],
            radius=3,
            color="#0f172a",
            weight=1,
            fill=True,
            fill_color="#ffffff",
            fill_opacity=0.9,
            tooltip=f"{r['Sector']} — {r['Location_Name']} ({r['Est_Speed_KMPH']:.1f} km/h)",
        ).add_to(m)

if route_info:
    folium.PolyLine(
        locations=route_info["full_coords"],
        color="#0f172a",
        weight=10,
        opacity=0.85,
    ).add_to(m)
    for seg in route_info["route_segments"]:
        folium.PolyLine(
            locations=seg["coords"],
            color=seg["color"],
            weight=6,
            opacity=1.0,
            tooltip=f"Route: {seg['name']} ({seg['congestion_pct']:.0f}% congestion)",
        ).add_to(m)

if start_pt:
    folium.Marker(
        location=[start_pt[0], start_pt[1]],
        tooltip="Start (A)",
        icon=folium.Icon(color="green", icon="play", prefix="fa"),
    ).add_to(m)
if end_pt:
    folium.Marker(
        location=[end_pt[0], end_pt[1]],
        tooltip="End (B)",
        icon=folium.Icon(color="red", icon="flag", prefix="fa"),
    ).add_to(m)

map_state = st_folium(
    m,
    height=560,
    use_container_width=True,
    returned_objects=["last_clicked", "last_object_clicked"],
    key="noida_traffic_router_map",
)

st.markdown(
    "🟢 **Free Flow** (<10%) &nbsp;&nbsp; "
    "🟡 **Light** (10–20%) &nbsp;&nbsp; "
    "🟠 **Moderate** (20–30%) &nbsp;&nbsp; "
    "🔴 **Heavy** (30–45%) &nbsp;&nbsp; "
    "🟤 **Severe** (≥45%) &nbsp;&nbsp; "
    "⚪ **Outer road** (>650m from sensors)"
)

# Handle clicks on empty map OR directly on colored road segments
if map_state:
    lc = map_state.get("last_clicked")
    loc = map_state.get("last_object_clicked")
    lc_t = (round(lc["lat"], 6), round(lc["lng"], 6)) if lc else None
    loc_t = (round(loc["lat"], 6), round(loc["lng"], 6)) if loc else None

    new_click = None
    if lc_t and lc_t != st.session_state.get("prev_lc"):
        new_click = lc_t
    elif loc_t and loc_t != st.session_state.get("prev_loc"):
        new_click = loc_t

    st.session_state["prev_lc"] = lc_t
    st.session_state["prev_loc"] = loc_t

    if new_click:
        if not st.session_state.get("start_pt") or (
            st.session_state.get("start_pt") and st.session_state.get("end_pt")
        ):
            st.session_state["start_pt"] = new_click
            st.session_state["end_pt"] = None
        else:
            st.session_state["end_pt"] = new_click
        st.rerun()

# ---------------- 24-HOUR TRAVEL TIME CHART ----------------
if route_info:
    st.markdown("#### ⏱️ Travel Time by Departure Hour (Selected A → B Route)")
    chart_df = compute_24h_route_times(raw_df, road_net, route_info["path"], day_choice)
    if not chart_df.empty:
        best_hr = chart_df["Travel Time (min)"].idxmin()
        worst_hr = chart_df["Travel Time (min)"].idxmax()
        st.line_chart(chart_df, height=260)
        st.caption(
            f"Fastest departure: **{best_hr}** ({chart_df.loc[best_hr, 'Travel Time (min)']:.1f} min) · "
            f"Slowest departure: **{worst_hr}** ({chart_df.loc[worst_hr, 'Travel Time (min)']:.1f} min) · "
            f"Road network source: `{road_source}`"
        )

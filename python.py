import os
import csv
import time
import datetime
import requests

# Loads APIKEY1 through APIKEY6 from GitHub Secrets
API_KEYS = [
    os.environ.get(f"APIKEY{i}", "").strip()
    for i in range(1, 12)
    if os.environ.get(f"APIKEY{i}", "").strip()
]

if not API_KEYS:
    raise RuntimeError("No TomTom API keys found in environment (APIKEY1..APIKEY6).")

RUN_NUMBER = int(os.environ.get("GITHUB_RUN_NUMBER", "1"))
FETCH_INCIDENTS = (RUN_NUMBER % 12 == 1)

# Each sector automatically writes to its own separate CSV: "<Sector_Name>_TomTom_Data.csv"
SECTORS = {
    "Sector_1": [
        {"name": "Location 1", "lat": 28.589215, "lon": 77.308585},
        {"name": "Location 2", "lat": 28.589666, "lon": 77.308263},
        {"name": "Location 3", "lat": 28.588845, "lon": 77.309147},
        {"name": "Location 4", "lat": 28.589819, "lon": 77.310911},
        {"name": "Location 5", "lat": 28.590958, "lon": 77.313039},
        {"name": "Location 6", "lat": 28.591651, "lon": 77.314274},
        {"name": "Location 7", "lat": 28.590854, "lon": 77.31489},
        {"name": "Location 8", "lat": 28.58927, "lon": 77.31592},
        {"name": "Location 9", "lat": 28.589524, "lon": 77.314038},
        {"name": "Location 10", "lat": 28.587472, "lon": 77.312596},
    ],
    "Sector_2": [
        {"name": "Location 1", "lat": 28.58619, "lon": 77.310855},
        {"name": "Location 2", "lat": 28.586154, "lon": 77.310999},
        {"name": "Location 3", "lat": 28.586066, "lon": 77.310812},
        {"name": "Location 4", "lat": 28.584833, "lon": 77.312085},
        {"name": "Location 5", "lat": 28.585402, "lon": 77.313074},
        {"name": "Location 6", "lat": 28.584833, "lon": 77.31357},
        {"name": "Location 7", "lat": 28.585964, "lon": 77.31551},
        {"name": "Location 8", "lat": 28.58486, "lon": 77.316311},
        {"name": "Location 9", "lat": 28.584265, "lon": 77.316801},
        {"name": "Location 10", "lat": 28.583651, "lon": 77.317366},
        {"name": "Location 11", "lat": 28.584612, "lon": 77.318637},
        {"name": "Location 12", "lat": 28.588915, "lon": 77.316044},
        {"name": "Location 13", "lat": 28.585428, "lon": 77.311683},
    ],
    "Sector_3": [
        {"name": "Location 1", "lat": 28.580957, "lon": 77.317188},
        {"name": "Location 2", "lat": 28.58225, "lon": 77.318901},
        {"name": "Location 3", "lat": 28.581371, "lon": 77.319694},
        {"name": "Location 4", "lat": 28.583028, "lon": 77.319991},
        {"name": "Location 5", "lat": 28.580851, "lon": 77.320185},
        {"name": "Location 6", "lat": 28.578497, "lon": 77.318061},
        {"name": "Location 7", "lat": 28.57768, "lon": 77.318492},
        {"name": "Location 8", "lat": 28.577484, "lon": 77.318814},
    ],
    "Sector_4": [
        {"name": "Location 1", "lat": 28.583324, "lon": 77.321759},
        {"name": "Location 2", "lat": 28.584087, "lon": 77.32223},
        {"name": "Location 3", "lat": 28.585664, "lon": 77.324409},
        {"name": "Location 4", "lat": 28.586813, "lon": 77.323081},
        {"name": "Location 5", "lat": 28.585468, "lon": 77.321301},
        {"name": "Location 6", "lat": 28.584651, "lon": 77.320183},
        {"name": "Location 7", "lat": 28.584499, "lon": 77.320638},
        {"name": "Location 8", "lat": 28.582111, "lon": 77.320806},
    ],
    "Sector_5": [
        {"name": "Location 1", "lat": 28.588859, "lon": 77.316271},
        {"name": "Location 2", "lat": 28.586152, "lon": 77.31803},
        {"name": "Location 3", "lat": 28.58975, "lon": 77.322574},
        {"name": "Location 4", "lat": 28.590852, "lon": 77.325886},
        {"name": "Location 5", "lat": 28.589614, "lon": 77.326883},
        {"name": "Location 6", "lat": 28.589008, "lon": 77.32607},
        {"name": "Location 7", "lat": 28.588143, "lon": 77.324878},
        {"name": "Location 8", "lat": 28.587925, "lon": 77.324304},
        {"name": "Location 9", "lat": 28.586405, "lon": 77.322559},
        {"name": "Location 10", "lat": 28.585315, "lon": 77.321105},
        {"name": "Location 11", "lat": 28.584612, "lon": 77.320141},
        {"name": "Location 12", "lat": 28.593557, "lon": 77.323617},
    ],
    "Sector_6": [
        {"name": "Location 1", "lat": 28.593453, "lon": 77.316995},
        {"name": "Location 2", "lat": 28.593651, "lon": 77.317337},
        {"name": "Location 3", "lat": 28.592824, "lon": 77.315937},
        {"name": "Location 4", "lat": 28.592512, "lon": 77.315417},
        {"name": "Location 5", "lat": 28.591556, "lon": 77.316147},
        {"name": "Location 6", "lat": 28.5915, "lon": 77.318498},
        {"name": "Location 7", "lat": 28.591295, "lon": 77.319698},
        {"name": "Location 8", "lat": 28.593505, "lon": 77.323344},
    ],
    "Sector_7": [
        {"name": "Location 1", "lat": 28.594624, "lon": 77.312306},
        {"name": "Location 2", "lat": 28.59527, "lon": 77.311852},
        {"name": "Location 3", "lat": 28.59605, "lon": 77.315924},
        {"name": "Location 4", "lat": 28.59546, "lon": 77.317207},
        {"name": "Location 5", "lat": 28.597242, "lon": 77.320151},
        {"name": "Location 6", "lat": 28.596727, "lon": 77.320939},
        {"name": "Location 7", "lat": 28.594641, "lon": 77.312298},
        {"name": "Location 8", "lat": 28.594604, "lon": 77.313517},
        {"name": "Location 9", "lat": 28.595892, "lon": 77.311454},
        {"name": "Location 10", "lat": 28.597165, "lon": 77.312502},
    ],
}

current_key_idx = 0


def request_with_failover(url_builder):
    """Tries the active API key and automatically fails over on 403/429 quota exhaustion."""
    global current_key_idx
    while current_key_idx < len(API_KEYS):
        key = API_KEYS[current_key_idx]
        url = url_builder(key)
        try:
            resp = requests.get(url, timeout=15)
            if resp.status_code == 200:
                return resp.json()
            elif resp.status_code in (403, 429):
                print(f"[Run {RUN_NUMBER}] APIKEY{current_key_idx + 1} quota/rate limit ({resp.status_code}). Switching to next key...")
                current_key_idx += 1
            else:
                print(f"[Run {RUN_NUMBER}] HTTP {resp.status_code} on {url.split('?')[0]}")
                return None
        except requests.RequestException as e:
            print(f"[Run {RUN_NUMBER}] Request error: {e}")
            return None
    print(f"[Run {RUN_NUMBER}] All {len(API_KEYS)} API keys exhausted!")
    return None


def get_flow(lat, lon):
    data = request_with_failover(
        lambda k: f"https://api.tomtom.com/traffic/services/4/flowSegmentData/absolute/10/json?point={lat},{lon}&unit=KMPH&key={k}"
    )
    if not data or "flowSegmentData" not in data:
        return None, None, None, None
    seg = data["flowSegmentData"]
    return (
        seg.get("currentSpeed"),
        seg.get("freeFlowSpeed"),
        seg.get("currentTravelTime"),
        seg.get("freeFlowTravelTime"),
    )


def get_routing(lat, lon):
    dest_lat = round(lat + 0.0045, 6)
    dest_lon = round(lon + 0.0045, 6)
    data = request_with_failover(
        lambda k: f"https://api.tomtom.com/routing/1/calculateRoute/{lat},{lon}:{dest_lat},{dest_lon}/json?traffic=true&key={k}"
    )
    if not data or "routes" not in data or not data["routes"]:
        return None, None
    summary = data["routes"][0].get("summary", {})
    return summary.get("travelTimeInSeconds"), summary.get("trafficDelayInSeconds")


def get_incidents(lat, lon):
    if not FETCH_INCIDENTS:
        return "SKIPPED"
    delta = 0.003
    bbox = f"{lon - delta},{lat - delta},{lon + delta},{lat + delta}"
    data = request_with_failover(
        lambda k: f"https://api.tomtom.com/traffic/services/5/incidentDetails?bbox={bbox}&fields={{incidents{{type,properties{{iconCategory,magnitudeOfDelay}}}}}}&key={k}"
    )
    if not data:
        return 0
    return len(data.get("incidents", []))


def main():
    ist_now = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=5, minutes=30)))
    timestamp = ist_now.strftime("%Y-%m-%d %H:%M:%S")
    print(f"Starting Run #{RUN_NUMBER} at {timestamp} IST | Loaded {len(API_KEYS)} keys | Incidents active: {FETCH_INCIDENTS}")

    header = [
        "Timestamp_IST",
        "Run_Number",
        "Sector",
        "Location_Name",
        "Latitude",
        "Longitude",
        "Current_Speed_KMPH",
        "FreeFlow_Speed_KMPH",
        "Flow_TravelTime_Sec",
        "Flow_FreeFlowTime_Sec",
        "Route_TravelTime_Sec",
        "Route_Delay_Sec",
        "Active_Incidents",
        "Key_Used",
    ]

    for sector_name, locations in SECTORS.items():
        if not locations:
            continue

        csv_filename = f"{sector_name}_TomTom_Data.csv"
        file_exists = os.path.isfile(csv_filename)

        with open(csv_filename, mode="a", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            if not file_exists:
                writer.writerow(header)

            for loc in locations:
                if current_key_idx >= len(API_KEYS):
                    break

                loc_name = loc["name"]
                lat = loc["lat"]
                lon = loc["lon"]

                cur_spd, ff_spd, flow_tt, flow_ff_tt = get_flow(lat, lon)
                route_tt, route_delay = get_routing(lat, lon)
                incidents = get_incidents(lat, lon)

                writer.writerow([
                    timestamp,
                    RUN_NUMBER,
                    sector_name,
                    loc_name,
                    lat,
                    lon,
                    cur_spd,
                    ff_spd,
                    flow_tt,
                    flow_ff_tt,
                    route_tt,
                    route_delay,
                    incidents,
                    f"APIKEY{current_key_idx + 1}",
                ])
                time.sleep(0.15)

    print(f"Finished Run #{RUN_NUMBER}. Active key at completion: APIKEY{min(current_key_idx + 1, len(API_KEYS))}.")


if __name__ == "__main__":
    main()

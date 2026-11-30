import json
import math
import os
import re
import time
import requests
from bs4 import BeautifulSoup

# ================= CONFIGURATION =================
NTFY_TOPIC = "ireland-house-agent-9821"
MAX_BUDGET = 300_000
DAYS_IN_OFFICE_PER_WEEK = 2
MAX_WALK_MINS = 20
MAX_TRAIN_MINS = 105  # Change to 230 to include Mayo stations

STATE_FILE = "seen_houses.json"
OUTPUT_FILE = "listings.json"

TRAIN_STATIONS = {
    "Athlone": (53.4272, -7.9372, 85, "Heuston", True),
    "Dundalk": (54.0014, -6.4128, 65, "Connolly", True),
    "Portlaoise": (53.0372, -7.3008, 60, "Heuston", False),
    "Drogheda": (53.7136, -6.3367, 45, "Connolly", False),
    "Tullamore": (53.2703, -7.4997, 65, "Heuston", False),
    "Portarlington": (53.1464, -7.1806, 50, "Heuston", False),
    "Edgeworthstown": (53.6947, -7.6144, 85, "Connolly", False),
    "Longford": (53.7244, -7.7956, 100, "Connolly", False),
    "Castlebar": (53.8481, -9.2869, 200, "Heuston", True),
    "Ballina": (54.1086, -9.1608, 220, "Heuston", False),
}

SEARCH_TARGETS = [
    ("Athlone", "https://myhome.ie"),
    ("Portlaoise", "https://myhome.ie"),
    ("Dundalk", "https://myhome.ie"),
    ("Tullamore", "https://myhome.ie"),
    ("Longford", "https://myhome.ie"),
]

ALLOWED_TYPES = {"house", "semi-detached", "detached", "terraced", "end of terrace", "bungalow", "townhouse"}
EXCLUDED_TYPES = {"apartment", "flat", "duplex", "studio"}
ALLOWED_BER = {"A1", "A2", "A3", "B1", "B2", "B3"}
GARDEN_KEYWORDS = ("rear garden", "back garden", "lawn", "south-facing garden", "west-facing garden", "enclosed garden")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
    "Accept-Language": "en-IE,en;q=0.9",
}


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = math.sin(dlat / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlon / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def nearest_station(lat: float, lon: float) -> tuple[str, int, int, str, bool]:
    best_name, best_km, train_mins, terminal, local_college = min(
        (
            (name, haversine_km(lat, lon, s_lat, s_lon), t_mins, term, college)
            for name, (s_lat, s_lon, t_mins, term, college) in TRAIN_STATIONS.items()
        ),
        key=lambda x: x,
    )
    walk_mins = round(((best_km * 1.25) / 5.0) * 60)
    return best_name, walk_mins, train_mins, terminal, local_college


def extract_json_ld_listings(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    results = []
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or "")
        except json.JSONDecodeError:
            continue

        items = data if isinstance(data, list) else [data]
        for entry in items:
            if entry.get("@type") == "ItemList":
                for elem in entry.get("itemListElement", []):
                    item = elem.get("item", elem)
                    geo = item.get("geo", {})
                    offers = item.get("offers", {})
                    price_raw = str(offers.get("price", "")).replace(",", "")
                    if not price_raw.isdigit() or not geo.get("latitude"):
                        continue
                    results.append({
                        "id": item.get("url", ""),
                        "title": item.get("name", ""),
                        "property_type": item.get("@type", "House"),
                        "ber": "",
                        "price": int(price_raw),
                        "bedrooms": int(item.get("numberOfRooms", 3)),
                        "description": item.get("description", ""),
                        "lat": float(geo["latitude"]),
                        "lon": float(geo["longitude"]),
                        "url": item.get("url", ""),
                    })
    return results


def fetch_all_sources() -> list[dict]:
    collected = []
    for town, url in SEARCH_TARGETS:
        try:
            resp = requests.get(url, headers=HEADERS, timeout=20)
            if resp.status_code == 200:
                parsed = extract_json_ld_listings(resp.text)
                print(f"[{town}] Parsed {len(parsed)} candidate listings")
                collected.extend(parsed)
            else:
                print(f"[{town}] HTTP {resp.status_code} (portal rate-limited or blocked)")
        except Exception as exc:
            print(f"[{town}] Fetch error: {exc}")
        time.sleep(2)
    return collected


def evaluate_listing(item: dict) -> dict | None:
    if item.get("price", 999_999_999) > MAX_BUDGET:
        return None
    if item.get("bedrooms", 0) not in (2, 3):
        return None

    text = f"{item.get('title', '')} {item.get('description', '')}".lower()
    prop_type = item.get("property_type", "").strip().lower()
    if prop_type in EXCLUDED_TYPES or any(ex in text for ex in EXCLUDED_TYPES):
        return None

    ber = item.get("ber", "").strip().upper()
    if not ber:
        m = re.search(r"\b(A[1-3]|B[1-3])\b", text.upper())
        ber = m.group(1) if m else ""
    if ber not in ALLOWED_BER:
        return None

    if not (item.get("has_garden", False) or any(kw in text for kw in GARDEN_KEYWORDS)):
        return None

    station, walk_mins, train_mins, terminal, local_college = nearest_station(item["lat"], item["lon"])
    if walk_mins > MAX_WALK_MINS or train_mins > MAX_TRAIN_MINS:
        return None

    beds = item["bedrooms"]
    price_per_bed = item["price"] / beds
    ber_mult = 0.94 if ber.startswith("A") else 1.0
    bed_mult = 0.93 if beds == 3 else 1.0
    college_mult = 0.95 if local_college else 1.0
    walk_pen = 1 + (walk_mins / 25.0)
    commute_pen = 1 + ((train_mins / 60.0) * 0.12 * DAYS_IN_OFFICE_PER_WEEK)

    value_score = round(price_per_bed * walk_pen * commute_pen * ber_mult * bed_mult * college_mult)
    return {
        "id": item["id"],
        "title": item["title"],
        "price": item["price"],
        "beds": beds,
        "ber": ber,
        "station": station,
        "terminal": terminal,
        "walk_mins": walk_mins,
        "train_mins": train_mins,
        "local_college": local_college,
        "value_score": value_score,
        "url": item["url"],
    }


def send_alert(match: dict, is_price_drop: bool = False) -> None:
    prefix = "PRICE DROP" if is_price_drop else "NEW MATCH"
    college_tag = " | Local Uni" if match["local_college"] else ""
    title = f"{prefix}: EUR {match['price']:,} ({match['beds']}B {match['ber']}) - {match['station']}"
    body = (
        f"{match['title']}\n"
        f"Walk: {match['walk_mins']}m | Train: {match['train_mins']}m to {match['terminal']}{college_tag}\n"
        f"Value Score: {match['value_score']}"
    )
    requests.post(
        f"https://ntfy.sh{NTFY_TOPIC}",
        data=body.encode("utf-8"),
        headers={"Title": title, "Priority": "high", "Tags": "house,train", "Click": match["url"]},
        timeout=15,
    )


def main() -> None:
    seen = json.load(open(STATE_FILE)) if os.path.exists(STATE_FILE) else {}
    raw_listings = fetch_all_sources()

    with open(OUTPUT_FILE, "w") as f:
        json.dump(raw_listings, f, indent=2)

    matches = [m for item in raw_listings if (m := evaluate_listing(item)) is not None]
    matches.sort(key=lambda x: x["value_score"])

    for m in matches:
        lid = m["id"]
        prev = seen.get(lid)
        if prev is None:
            send_alert(m, is_price_drop=False)
            seen[lid] = m["price"]
        elif m["price"] < prev:
            send_alert(m, is_price_drop=True)
            seen[lid] = m["price"]

    with open(STATE_FILE, "w") as f:
        json.dump(seen, f, indent=2)

    print(f"Cloud run complete: {len(raw_listings)} fetched, {len(matches)} matched.")


if __name__ == "__main__":
    main()
  

import json
import math
import os
import re
import time
import requests
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

NTFY_TOPIC = "ireland-house-agent-9821"
MAX_BUDGET = 300_000
DAYS_IN_OFFICE_PER_WEEK = 2
MAX_WALK_MINS = 20
MAX_TRAIN_MINS = 105

STATE_FILE = "seen_houses.json"
OUTPUT_FILE = "listings.json"
GEO_CACHE_FILE = "geo_cache.json"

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

EXCLUDED_TYPES = ("apartment", "flat", "duplex", "studio", "site")
ALLOWED_BER = {"A1", "A2", "A3", "B1", "B2", "B3"}
GARDEN_KEYWORDS = ("rear garden", "back garden", "lawn", "south-facing garden", "west-facing garden", "enclosed garden")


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


def geocode_address(address: str, cache: dict) -> tuple[float, float] | None:
    if address in cache:
        return tuple(cache[address]) if cache[address] else None
    try:
        resp = requests.get(
            "https://openstreetmap.org",
            params={"q": f"{address}, Ireland", "format": "json", "limit": 1},
            headers={"User-Agent": "IrelandHouseAgent/1.0"},
            timeout=10,
        )
        data = resp.json()
        if data:
            coords = (float(data[0]["lat"]), float(data[0]["lon"]))
            cache[address] = list(coords)
            time.sleep(1.1)
            return coords
    except Exception:
        pass
    cache[address] = None
    return None


def scrape_with_playwright() -> list[dict]:
    collected = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent="Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
        )
        page = context.new_page()

        for town, url in SEARCH_TARGETS:
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(4000)
                soup = BeautifulSoup(page.content(), "html.parser")

                links = soup.find_all("a", href=re.compile(r"/residential/brochure/"))
                seen_urls = set()
                town_count = 0

                for a in links:
                    href = a.get("href", "")
                    full_url = href if href.startswith("http") else f"https://myhome.ie{href}"
                    if full_url in seen_urls:
                        continue
                    seen_urls.add(full_url)

                    card = a.find_parent(["div", "article", "li"]) or a
                    card_text = " ".join(card.get_text(" ", strip=True).split())
                    if len(card_text) < 20:
                        continue

                    price_m = re.search(r"€\s*([\d,]+)", card_text)
                    beds_m = re.search(r"\b(\d+)\s*(?:bed|beds|bedroom)\b", card_text, re.I)
                    ber_m = re.search(r"\b(A[1-3]|B[1-3]|C[1-3]|D[1-2]|[E-G])\b", card_text)
                    title = a.get_text(" ", strip=True) or card_text[:90]

                    if not price_m or not beds_m:
                        continue

                    price = int(price_m.group(1).replace(",", ""))
                    beds = int(beds_m.group(1))
                    ber = ber_m.group(1).upper() if ber_m else ""

                    collected.append({
                        "id": full_url,
                        "title": title,
                        "price": price,
                        "bedrooms": beds,
                        "ber": ber,
                        "card_text": card_text,
                        "url": full_url,
                    })
                    town_count += 1

                print(f"[{town}] Rendered {town_count} candidate cards")
            except Exception as exc:
                print(f"[{town}] Playwright error: {exc}")

        browser.close()
    return collected


def enrich_and_evaluate(item: dict, geo_cache: dict) -> dict | None:
    if item["price"] > MAX_BUDGET or item["bedrooms"] not in (2, 3):
        return None

    card_lower = item["card_text"].lower()
    if any(ex in card_lower for ex in EXCLUDED_TYPES):
        return None

    if item["ber"] and item["ber"] not in ALLOWED_BER:
        return None

    coords = geocode_address(item["title"], geo_cache)
    if not coords:
        return None

    station, walk_mins, train_mins, terminal, local_college = nearest_station(coords[0], coords[1])
    if walk_mins > MAX_WALK_MINS or train_mins > MAX_TRAIN_MINS:
        return None

    try:
        resp = requests.get(item["url"], headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
        page_text = resp.text.lower()
        if any(ex in page_text for ex in ("apartment for sale", "duplex for sale", "flat for sale")):
            return None

        ber = item["ber"]
        if not ber:
            m = re.search(r"ber\s*[:\-]?\s*(a[1-3]|b[1-3])", page_text)
            ber = m.group(1).upper() if m else ""
        if ber not in ALLOWED_BER:
            return None

        if not any(kw in page_text for kw in GARDEN_KEYWORDS):
            return None
    except Exception:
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
    geo_cache = json.load(open(GEO_CACHE_FILE)) if os.path.exists(GEO_CACHE_FILE) else {}

    raw_cards = scrape_with_playwright()
    with open(OUTPUT_FILE, "w") as f:
        json.dump(raw_cards, f, indent=2)

    matches = []
    for item in raw_cards:
        m = enrich_and_evaluate(item, geo_cache)
        if m:
            matches.append(m)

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
    with open(GEO_CACHE_FILE, "w") as f:
        json.dump(geo_cache, f, indent=2)

    print(f"Cloud run complete: {len(raw_cards)} rendered, {len(matches)} matched.")


if __name__ == "__main__":
    main()
    

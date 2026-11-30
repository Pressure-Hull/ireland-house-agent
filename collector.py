import json, math, os, re, time, requests
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

NTFY_TOPIC = "ireland-house-agent-9821"
MAX_BUDGET = 300_000
DAYS_IN_OFFICE_PER_WEEK = 2
MAX_WALK_MINS = 22
MAX_TRAIN_MINS = 105  # Change to 230 to include Mayo

STATE_FILE, OUTPUT_FILE, GEO_CACHE_FILE = "seen_houses.json", "listings.json", "geo_cache.json"
HOST = "https://" + "www.myhome.ie"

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

COUNTIES = [
    ("Athlone", "westmeath"),
    ("Portlaoise", "laois"),
    ("Dundalk", "louth"),
    ("Tullamore", "offaly"),
    ("Longford", "longford"),
]

EXCLUDED_RE = re.compile(r"\b(apartment|flat|duplex|studio)\b", re.I)
ALLOWED_BER = {"A1", "A2", "A3", "B1", "B2", "B3"}
GARDEN_KW = ("rear garden", "back garden", "lawn", "south-facing garden", "west-facing garden", "east-facing garden", "enclosed garden", "private garden")


def haversine_km(lat1, lon1, lat2, lon2):
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin(math.radians(lat2 - lat1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def nearest_station(lat, lon):
    best_name, best_km, train_m, term, col = min(
        ((n, haversine_km(lat, lon, slat, slon), tm, trm, c) for n, (slat, slon, tm, trm, c) in TRAIN_STATIONS.items()),
        key=lambda x: x,
    )
    walk_m = round(((best_km * 1.25) / 5.0) * 60)
    return best_name, walk_m, train_m, term, col


def address_from_url(url):
    m = re.search(r"/brochure/([^/]+)/", url)
    return m.group(1).replace("-", " ").title() if m else ""


def geocode(address, town, cache):
    key = f"{address} | {town}"
    if key in cache:
        val = cache.get(key)
        return (val, val) if val else None
    nom_url = "https://" + "nominatim.openstreetmap.org/search"
    for q in (f"{address}, Ireland", f"{address}, {town}, Ireland"):
        try:
            r = requests.get(nom_url, params={"q": q, "format": "json", "limit": 1}, headers={"User-Agent": "IrelandHouseAgent/1.6"}, timeout=10).json()
            time.sleep(1.1)
            if r:
                first = next(iter(r))
                lat, lon = float(first["lat"]), float(first["lon"])
                cache[key] = [lat, lon]
                return (lat, lon)
        except Exception:
            pass
    cache[key] = None
    return None


def scrape_and_evaluate():
    geo_cache = json.load(open(GEO_CACHE_FILE)) if os.path.exists(GEO_CACHE_FILE) else {}
    collected, matches = [], []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_context(user_agent="Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36").new_page()

        for town, county in COUNTIES:
            url = "/".join([HOST, "residential", county, "property-for-sale"])
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(4000)

                # Click "Price Low to High" sort dropdown if present on page
                try:
                    sort_sel = page.locator("select").first
                    if sort_sel.count() > 0:
                        sort_sel.select_option(label=re.compile(r"Low.*High", re.I))
                        page.wait_for_timeout(3000)
                except Exception:
                    pass

                soup = BeautifulSoup(page.content(), "html.parser")
                seen_urls, town_cards = set(), []

                for a in soup.find_all("a", href=re.compile(r"/residential/brochure/")):
                    href = a.get("href", "")
                    full_url = href if href.startswith("http") else f"{HOST}{href}"
                    if full_url in seen_urls:
                        continue
                    seen_urls.add(full_url)

                    card = a.find_parent(["div", "article", "li"]) or a
                    txt = " ".join(card.get_text(" ", strip=True).split())
                    pm, bm = re.search(r"€\s*([\d,]+)", txt), re.search(r"\b(\d+)\s*(?:bed|beds|bedroom)\b", txt, re.I)
                    if not pm or not bm:
                        continue

                    title = address_from_url(full_url) or txt[:90]
                    ber_m = re.search(r"\b(A[1-3]|B[1-3]|C[1-3]|D[1-2]|[E-G])\b", txt)
                    item = {
                        "id": full_url,
                        "town": town,
                        "title": title,
                        "price": int(pm.group(1).replace(",", "")),
                        "bedrooms": int(bm.group(1)),
                        "ber": ber_m.group(1).upper() if ber_m else "",
                        "card_text": txt,
                        "url": full_url,
                    }
                    town_cards.append(item)
                    collected.append(item)

                print(f"[{town}] Rendered {len(town_cards)} cards (URL: {url})")

                for item in town_cards:
                    if item["price"] > MAX_BUDGET or item["bedrooms"] not in (2, 3):
                        print(f"  - Skip ({item['price']}/{item['bedrooms']}B): {item['title']}")
                        continue
                    if EXCLUDED_RE.search(item["title"]):
                        continue
                    if item["ber"] and item["ber"] not in ALLOWED_BER:
                        print(f"  - Skip (BER {item['ber']}): {item['title']}")
                        continue

                    coords = geocode(item["title"], town, geo_cache)
                    if not coords:
                        print(f"  - Skip (no geocode): {item['title']}")
                        continue

                    lat, lon = coords
                    station, walk_m, train_m, term, col = nearest_station(lat, lon)
                    if walk_m > MAX_WALK_MINS or train_m > MAX_TRAIN_MINS:
                        print(f"  - Skip ({walk_m}m to {station}): {item['title']}")
                        continue

                    page.goto(item["url"], wait_until="domcontentloaded", timeout=25000)
                    page.wait_for_timeout(2500)
                    btxt = " ".join(BeautifulSoup(page.content(), "html.parser").get_text(" ", strip=True).split()).lower()

                    if EXCLUDED_RE.search(btxt[:600]):
                        continue
                    bm_ber = re.search(r"ber\s*(?:rating)?\s*[:\-]?\s*(a[1-3]|b[1-3])", btxt)
                    ber = item["ber"] or (bm_ber.group(1).upper() if bm_ber else "")
                    if ber not in ALLOWED_BER:
                        print(f"  - Skip (BER '{ber}'): {item['title']}")
                        continue
                    if not any(kw in btxt for kw in GARDEN_KW):
                        print(f"  - Skip (no garden): {item['title']}")
                        continue

                    score = round((item["price"] / item["bedrooms"]) * (1 + walk_m / 25.0) * (1 + (train_m / 60.0) * 0.12 * DAYS_IN_OFFICE_PER_WEEK) * (0.94 if ber.startswith("A") else 1.0) * (0.93 if item["bedrooms"] == 3 else 1.0) * (0.95 if col else 1.0))
                    print(f"  + MATCH: EUR {item['price']:,} | {item['bedrooms']}B {ber} | {walk_m}m to {station} | {item['title']}")
                    matches.append({"id": item["id"], "title": item["title"], "price": item["price"], "beds": item["bedrooms"], "ber": ber, "station": station, "terminal": term, "walk_mins": walk_m, "train_mins": train_m, "local_college": col, "value_score": score, "url": item["url"]})
            except Exception as exc:
                print(f"[{town}] Error: {exc}")

        browser.close()
    json.dump(geo_cache, open(GEO_CACHE_FILE, "w"), indent=2)
    return collected, matches


def send_alert(m, drop=False):
    tag = "PRICE DROP" if drop else "NEW MATCH"
    uni = " | Local Uni" if m["local_college"] else ""
    ntfy_url = "https://" + f"ntfy.sh/{NTFY_TOPIC}"
    requests.post(ntfy_url, data=f"{m['title']}\nWalk: {m['walk_mins']}m | Train: {m['train_mins']}m to {m['terminal']}{uni}\nScore: {m['value_score']}".encode(), headers={"Title": f"{tag}: EUR {m['price']:,} ({m['beds']}B {m['ber']}) - {m['station']}", "Priority": "high", "Tags": "house,train", "Click": m["url"]}, timeout=15)


def main():
    seen = json.load(open(STATE_FILE)) if os.path.exists(STATE_FILE) else {}
    raw, matches = scrape_and_evaluate()
    json.dump(raw, open(OUTPUT_FILE, "w"), indent=2)
    for m in sorted(matches, key=lambda x: x["value_score"]):
        prev = seen.get(m["id"])
        if prev is None or m["price"] < prev:
            send_alert(m, drop=prev is not None)
            seen[m["id"]] = m["price"]
    json.dump(seen, open(STATE_FILE, "w"), indent=2)
    print(f"Cloud run complete: {len(raw)} rendered, {len(matches)} matched.")


if __name__ == "__main__":
    main()
    

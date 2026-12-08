import json, math, os, re, time, requests
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

NTFY_TOPIC = os.environ["NTFY_TOPIC"].strip()
MAX_BUDGET, DAYS_IN_OFFICE, MAX_WALK, MAX_TRAIN = 360_000, 2, 18, 75
STATE_FILE, OUTPUT_FILE = "seen_houses.json", "listings.json"

SLASH = chr(47)
HTTPS = "https:" + SLASH + SLASH
NTFY_URL = HTTPS + SLASH.join(["ntfy.sh", NTFY_TOPIC])
DAFT_BASE = HTTPS + "www.daft.ie"

# (lat, lon, train_mins_to_dublin, dublin_terminal, has_third_level_college)
STATIONS = {
    "Kildare Town": (53.1586, -6.9114, 38, "Heuston", False),
    "Newbridge": (53.1869, -6.7989, 35, "Heuston / Pearse", False),
    "Portarlington": (53.1464, -7.1806, 48, "Heuston / Pearse", False),
    "Portlaoise": (53.0372, -7.3008, 55, "Heuston", False),
    "Drogheda": (53.7136, -6.3367, 45, "Connolly / Pearse", False),
    "Laytown": (53.6794, -6.2425, 38, "Connolly / Pearse", False),
    "Dundalk": (54.0014, -6.4128, 65, "Connolly / Pearse", True),
    "Athlone": (53.4272, -7.9372, 85, "Heuston", True),
}

TOWN_SLUGS = [
    ("Kildare Town", "kildare-kildare"),
    ("Newbridge", "newbridge-kildare"),
    ("Portarlington", "portarlington-laois"),
    ("Portlaoise", "portlaoise-laois"),
    ("Drogheda", "drogheda-louth"),
    ("Laytown", "laytown-meath"),
    ("Dundalk", "dundalk-louth"),
]

EXCL_RE = re.compile(r"\b(apartment|flat|duplex|studio|site)\b", re.I)
BER_OK = {"A1", "A2", "A3", "B1", "B2", "B3", "B", "C1"}


def dist_km(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (
        math.sin(math.radians(lat2 - lat1) / 2) ** 2
        + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    )
    return 12742.0 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def nearest_st(lat, lon):
    best = min(
        ((k, dist_km(lat, lon, v[0], v[1]), v[2], v[3], v[4]) for k, v in STATIONS.items()),
        key=lambda x: x[1],
    )
    n, km, tm, trm, col = best
    walk_mins = round(((km * 1.25) / 5.0) * 60)
    return n, walk_mins, tm, trm, col


def run():
    raw, matches, under = [], [], []
    seen_in_run = set()

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
            locale="en-IE",
            viewport={"width": 1280, "height": 800},
        )
        page = context.new_page()

        for town, slug in TOWN_SLUGS:
            url = (
                DAFT_BASE
                + SLASH
                + SLASH.join(["property-for-sale", slug, "houses"])
                + f"?salePrice_from=240000&salePrice_to={MAX_BUDGET}&numBeds_from=3&numBeds_to=4&sort=publishDateDesc"
            )
            try:
                resp = page.goto(url, wait_until="domcontentloaded", timeout=35000)
                status = resp.status if resp else 0
                page.wait_for_timeout(2000)
                html = page.content()

                soup = BeautifulSoup(html, "html.parser")
                tag = soup.find("script", id="__NEXT_DATA__")
                if not tag:
                    print(f"[{town}] HTTP {status} - No __NEXT_DATA__ found")
                    continue

                data = json.loads(tag.string)
                listings = data.get("props", {}).get("pageProps", {}).get("listings", [])
                print(f"[{town}] HTTP {status} - Found {len(listings)} listings")

                for item in listings:
                    r = item.get("listing", {})
                    lid = str(r.get("id") or "")
                    if not lid or lid in seen_in_run:
                        continue
                    seen_in_run.add(lid)

                    title = r.get("title") or ""
                    seo = r.get("seoFriendlyPath") or ""
                    f_url = (DAFT_BASE + seo) if seo else url
                    price_str = str(r.get("price") or "0")
                    price = int(re.sub(r"[^\d]", "", price_str) or 0)
                    bm = re.search(r"(\d+)", str(r.get("numBedrooms") or "0"))
                    beds = int(bm.group(1)) if bm else 0
                    ber = str((r.get("ber") or {}).get("rating") or "").strip().upper()
                    ptype = str(r.get("propertyType") or "")
                    coords = (r.get("point") or {}).get("coordinates") or list((0, 0))
                    lon = float(coords[0]) if len(coords) >= 2 else 0.0
                    lat = float(coords[1]) if len(coords) >= 2 else 0.0

                    if not price or not title:
                        continue

                    it = {
                        "id": lid,
                        "town": town,
                        "title": title,
                        "price": price,
                        "beds": beds,
                        "ber": ber,
                        "type": ptype,
                        "lat": lat,
                        "lon": lon,
                        "url": f_url,
                    }
                    raw.append(it)

                    if price > MAX_BUDGET or beds not in (3, 4) or EXCL_RE.search(f"{ptype} {title}"):
                        continue
                    under.append(it)

                    if ber not in BER_OK or not lat or not lon:
                        continue
                    st, wm, tm, trm, col = nearest_st(lat, lon)
                    if wm > MAX_WALK or tm > MAX_TRAIN:
                        continue

                    ber_mult = 0.92 if ber.startswith("A") else (0.96 if ber.startswith("B") else 1.0)
                    bed_mult = 0.88 if beds == 4 else 1.0
                    score = round(
                        (price / beds)
                        * (1 + wm / 25.0)
                        * (1 + (tm / 60.0) * 0.12 * DAYS_IN_OFFICE)
                        * ber_mult
                        * bed_mult
                    )
                    matches.append(
                        {
                            **it,
                            "station": st,
                            "terminal": trm,
                            "walk": wm,
                            "train": tm,
                            "college": col,
                            "score": score,
                        }
                    )
                time.sleep(1.5)
            except Exception as e:
                print(f"[{town}] Err: {e}")

        browser.close()

    return raw, matches, under


def main():
    seen = json.load(open(STATE_FILE)) if os.path.exists(STATE_FILE) else {}
    raw, matches, under = run()
    json.dump(raw, open(OUTPUT_FILE, "w"), indent=2)

    for m in sorted(matches, key=lambda x: x["score"]):
        prev = seen.get(m["id"])
        if prev is None or m["price"] < prev:
            tag = "PRICE DROP" if prev else "NEW MATCH"
            requests.post(
                NTFY_URL,
                data=f"{m['title']}\nWalk: {m['walk']}m | Train: {m['train']}m to {m['terminal']}\nScore: {m['score']}".encode(),
                headers={
                    "Title": f"{tag}: EUR {m['price']:,} ({m['beds']}B {m['ber']}) - {m['station']}",
                    "Priority": "high",
                    "Click": m["url"],
                },
                timeout=15,
            )
            seen[m["id"]] = m["price"]

    json.dump(seen, open(STATE_FILE, "w"), indent=2)

    if len(raw) == 0:
        requests.post(
            NTFY_URL,
            data=b"Warning: Scanned 0 listings - check GitHub Actions log.",
            headers={"Title": "House Agent Warning: 0 Scanned"},
            timeout=15,
        )
    else:
        lines = [
            f"Scanned {len(raw)} | 3-4B <=360k: {len(under)} | Station-Walk A/B/C1 matches: {len(matches)}"
        ]
        for u in sorted(under, key=lambda x: x["price"])[:3]:
            lines.append(f"- EUR {u['price']:,} ({u['beds']}B {u['ber'] or '?'}) {u['title']}")
        requests.post(
            NTFY_URL,
            data="\n".join(lines).encode(),
            headers={"Title": f"House Report: {len(matches)} matches ({len(under)} <= 360k)"},
            timeout=15,
        )
        print("\n".join(lines))


if __name__ == "__main__":
    main()
    

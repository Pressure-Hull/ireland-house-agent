import json, math, os, re, requests

# Reads from GitHub Secret NTFY_TOPIC if set, otherwise falls back to your current topic
NTFY_TOPIC = os.environ.get("NTFY_TOPIC") or "ireland-house-agent-9821"
MAX_BUDGET, DAYS_IN_OFFICE, MAX_WALK, MAX_TRAIN = 360_000, 2, 18, 75
STATE_FILE, OUTPUT_FILE = "seen_houses.json", "listings.json"

SLASH = chr(47)
HTTPS = "https:" + SLASH + SLASH
NTFY_URL = HTTPS + SLASH.join(["ntfy.sh", NTFY_TOPIC])
API_URL = HTTPS + SLASH.join(["api.myhome.ie", "v5", "search"])
SITE_URL = HTTPS + "www.myhome.ie"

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

REGIONS = [
    ("Kildare", "kildare", 4169),
    ("Portlaoise & Portarlington", "laois", 4173),
    ("Portarlington (Offaly side)", "offaly", 4180),
    ("Drogheda & Dundalk", "louth", 4176),
    ("Meath (Laytown/Drogheda South)", "meath", 4178),
]

EXCL_RE = re.compile(r"\b(apartment|flat|duplex|studio|site)\b", re.I)
BER_OK = {"A1", "A2", "A3", "B1", "B2", "B3", "B", "C1"}
GARDEN_KW = (
    "rear garden",
    "back garden",
    "lawn",
    "south-facing garden",
    "west-facing garden",
    "east-facing garden",
    "enclosed garden",
    "private garden",
    "garden",
)
HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36",
    "Accept": "application/json",
}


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
    for town, slug, region_id in REGIONS:
        payload = {
            "ApiKey": "42975852-2413-4855-9713-351335133513",
            "CorrelationId": "house-agent-scan",
            "RequestTypeId": 2,
            "RequestVerb": "POST",
            "Endpoint": API_URL,
            "Page": 1,
            "PageSize": 50,
            "SortBy": 2,
            "SortDirection": 1,
            "SearchRequest": {
                "ChannelIds":,
                "PropertyClassIds":,
                "RegionIds": [region_id],
                "MaxPrice": MAX_BUDGET,
                "MinBeds": 3,
                "MaxBeds": 4,
            },
        }
        try:
            resp = requests.post(API_URL, json=payload, headers=HEADERS, timeout=20)
            if resp.status_code != 200:
                print(f"[{town}] API HTTP {resp.status_code}: {resp.text[:120]}")
                continue
            data = resp.json()
            results = data.get("SearchResults") or data.get("Results") or []
            print(f"[{town}] API returned {len(results)} listings")
            for r in results:
                pid = r.get("PropertyId") or r.get("Id")
                title = r.get("DisplayAddress") or r.get("Address") or ""
                b_url = r.get("BrochureUrl") or ""
                f_url = (
                    b_url
                    if b_url.startswith("http")
                    else (SITE_URL + (b_url if b_url.startswith(SLASH) else SLASH + b_url))
                )
                price = int(
                    re.sub(r"[^\d]", "", str(r.get("PriceAsString") or r.get("Price") or "0"))
                    or 0
                )
                bm = re.search(r"(\d+)", str(r.get("BedsString") or r.get("Beds") or "0"))
                beds = int(bm.group(1)) if bm else 0
                ber = str(r.get("BerRating") or "").strip().upper()
                ptype = str(r.get("PropertyType") or "")
                lat = float(r.get("Latitude") or 0)
                lon = float(r.get("Longitude") or 0)
                desc = str(r.get("GroupDescription") or r.get("Description") or "")

                if not price or not title:
                    continue
                it = {
                    "id": str(pid or f_url),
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

                full_txt = f"{title} {desc}".lower()
                if not any(kw in full_txt for kw in GARDEN_KW):
                    try:
                        b_html = requests.get(
                            f_url, headers={"User-Agent": "Mozilla/5.0"}, timeout=15
                        ).text.lower()
                        if not any(kw in b_html for kw in GARDEN_KW):
                            continue
                    except Exception:
                        continue

                # Lower score = better value (rewards 4 beds, BER A/B, and shorter walk/train)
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
        except Exception as e:
            print(f"[{town}] Err: {e}")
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

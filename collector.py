import json, math, os, re, requests

NTFY_TOPIC = "ireland-house-agent-9821"
MAX_BUDGET, DAYS_IN_OFFICE, MAX_WALK, MAX_TRAIN = 300_000, 2, 22, 105
STATE_FILE, OUTPUT_FILE = "seen_houses.json", "listings.json"

SLASH = chr(47)
HTTPS = "https:" + SLASH + SLASH
NTFY_URL = HTTPS + SLASH.join(["ntfy.sh", NTFY_TOPIC])
API_URL = HTTPS + SLASH.join(["api.myhome.ie", "search"])
SITE_URL = HTTPS + "www.myhome.ie"

STATIONS = {
    "Athlone": (53.4272, -7.9372, 85, "Heuston", True),
    "Dundalk": (54.0014, -6.4128, 65, "Connolly", True),
    "Portlaoise": (53.0372, -7.3008, 60, "Heuston", False),
    "Drogheda": (53.7136, -6.3367, 45, "Connolly", False),
    "Laytown": (53.6794, -6.2425, 38, "Connolly", False),
    "Tullamore": (53.2703, -7.4997, 65, "Heuston", False),
    "Portarlington": (53.1464, -7.1806, 50, "Heuston", False),
    "Edgeworthstown": (53.6947, -7.6144, 85, "Connolly", False),
    "Longford": (53.7244, -7.7956, 100, "Connolly", False),
    "Castlebar": (53.8481, -9.2869, 200, "Heuston", True),
    "Ballina": (54.1086, -9.1608, 220, "Heuston", False),
}

# County IDs on MyHome.ie (Westmeath, Laois, Louth, Meath, Offaly, Longford)
REGIONS = [
    ("Athlone", "westmeath", 4189),
    ("Portlaoise", "laois", 4173),
    ("Dundalk", "louth", 4176),
    ("Meath", "meath", 4178),
    ("Tullamore", "offaly", 4180),
    ("Longford", "longford", 4175),
]

EXCL_RE = re.compile(r"\b(apartment|flat|duplex|studio|site)\b", re.I)
BER_OK = {"A1", "A2", "A3", "B1", "B2", "B3"}
GARDEN_KW = ("rear garden", "back garden", "lawn", "south-facing garden", "west-facing garden", "east-facing garden", "enclosed garden", "private garden")
HEADERS = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36", "Accept": "application/json"}

def dist_km(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin(math.radians(lat2 - lat1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 12742.0 * math.atan2(math.sqrt(a), math.sqrt(1 - a))

def nearest_st(lat, lon):
    n, km, tm, trm, col = min(((k, dist_km(lat, lon, v, v), v, v, v) for k, v in STATIONS.items()), key=lambda x: x)
    return n, round(((km * 1.25) / 5.0) * 60), tm, trm, col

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
            "PageSize": 40,
            "SortBy": 2,
            "SortDirection": 1,
            "SearchRequest": {
                "ChannelIds":,
                "PropertyClassIds":,
                "RegionIds": [region_id],
                "MaxPrice": MAX_BUDGET,
                "MinBeds": 2,
                "MaxBeds": 3,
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
                f_url = b_url if b_url.startswith("http") else (SITE_URL + (b_url if b_url.startswith(SLASH) else SLASH + b_url))
                price = int(re.sub(r"[^\d]", "", str(r.get("PriceAsString") or r.get("Price") or "0")) or 0)
                bm = re.search(r"(\d+)", str(r.get("BedsString") or r.get("Beds") or "0"))
                beds = int(bm.group(1)) if bm else 0
                ber = str(r.get("BerRating") or "").strip().upper()
                ptype = str(r.get("PropertyType") or "")
                lat = float(r.get("Latitude") or 0)
                lon = float(r.get("Longitude") or 0)
                desc = str(r.get("GroupDescription") or r.get("Description") or "")

                if not price or not title:
                    continue
                it = {"id": str(pid or f_url), "town": town, "title": title, "price": price, "beds": beds, "ber": ber, "type": ptype, "lat": lat, "lon": lon, "url": f_url}
                raw.append(it)

                if price > MAX_BUDGET or beds not in (2, 3) or EXCL_RE.search(f"{ptype} {title}"):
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
                        b_html = requests.get(f_url, headers={"User-Agent": "Mozilla/5.0"}, timeout=15).text.lower()
                        if not any(kw in b_html for kw in GARDEN_KW):
                            continue
                    except Exception:
                        continue

                score = round((price / beds) * (1 + wm / 25.0) * (1 + (tm / 60.0) * 0.12 * DAYS_IN_OFFICE) * (0.94 if ber.startswith("A") else 1.0) * (0.93 if beds == 3 else 1.0) * (0.95 if col else 1.0))
                matches.append({**it, "station": st, "terminal": trm, "walk": wm, "train": tm, "college": col, "score": score})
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
            requests.post(NTFY_URL, data=f"{m['title']}\nWalk: {m['walk']}m | Train: {m['train']}m to {m['terminal']}\nScore: {m['score']}".encode(), headers={"Title": f"{tag}: EUR {m['price']:,} ({m['beds']}B {m['ber']}) - {m['station']}", "Priority": "high", "Click": m["url"]}, timeout=15)
            seen[m["id"]] = m["price"]
    json.dump(seen, open(STATE_FILE, "w"), indent=2)
    lines = [f"Scanned {len(raw)} | <=300k: {len(under)} | Strict A/B matches: {len(matches)}"]
    for u in sorted(under, key=lambda x: x["price"])[:3]:
        lines.append(f"- EUR {u['price']:,} ({u['beds']}B {u['ber'] or '?'}) {u['title']}")
    requests.post(NTFY_URL, data="\n".join(lines).encode(), headers={"Title": f"House Report: {len(matches)} matches ({len(under)} <= 300k)"}, timeout=15)
    print("\n".join(lines))

if __name__ == "__main__":
    main()
    

import json, math, os, re, time, requests
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

NTFY_TOPIC = "ireland-house-agent-9821"
MAX_BUDGET, DAYS_IN_OFFICE, MAX_WALK, MAX_TRAIN = 300_000, 2, 22, 105
STATE_FILE, OUTPUT_FILE, GEO_FILE = "seen_houses.json", "listings.json", "geo_cache.json"
HTTPS = "https:" + "//"
NTFY_URL = HTTPS + "ntfy.sh/" + NTFY_TOPIC
HOST = HTTPS + "www.myhome.ie"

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

COUNTIES = [
    ("Athlone", "westmeath"),
    ("Portlaoise", "laois"),
    ("Dundalk", "louth"),
    ("Meath", "meath"),
    ("Tullamore", "offaly"),
    ("Longford", "longford"),
]

EXCL_RE = re.compile(r"\b(apartment|flat|duplex|studio)\b", re.I)
BER_OK = {"A1", "A2", "A3", "B1", "B2", "B3"}
GARDEN_KW = ("rear garden", "back garden", "lawn", "south-facing garden", "west-facing garden", "east-facing garden", "enclosed garden", "private garden")

def dist_km(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin(math.radians(lat2 - lat1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 12742.0 * math.atan2(math.sqrt(a), math.sqrt(1 - a))

def nearest_st(lat, lon):
    n, km, tm, trm, col = min(((k, dist_km(lat, lon, v, v), v, v, v) for k, v in STATIONS.items()), key=lambda x: x)
    return n, round(((km * 1.25) / 5.0) * 60), tm, trm, col

def geocode(addr, town, cache):
    key = f"{addr}|{town}"
    if key in cache:
        return tuple(cache[key]) if cache[key] else None
    nom = HTTPS + "nominatim.openstreetmap.org/search"
    for q in (f"{addr}, Ireland", f"{addr}, {town}, Ireland"):
        try:
            r = requests.get(nom, params={"q": q, "format": "json", "limit": 1}, headers={"User-Agent": "HouseAgent/2.3"}, timeout=10).json()
            time.sleep(1.1)
            if r:
                cache[key] = [float(r["lat"]), float(r["lon"])]
                return tuple(cache[key])
        except Exception:
            pass
    cache[key] = None
    return None

def run():
    geo = json.load(open(GEO_FILE)) if os.path.exists(GEO_FILE) else {}
    raw, matches, under = [], [], []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_context(user_agent="Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36").new_page()
        for town, county in COUNTIES:
            url = f"{HOST}/residential/{county}/property-for-sale?maxprice=300000&minbeds=2&maxbeds=3"
            try:
                page.goto(url, wait_until="networkidle", timeout=35000)
                for btn_txt in ("Accept All", "Agree", "Accept"):
                    try:
                        btn = page.get_by_role("button", name=re.compile(btn_txt, re.I)).first
                        if btn.is_visible(timeout=1000):
                            btn.click()
                            page.wait_for_timeout(1500)
                            break
                    except Exception:
                        pass
                page.mouse.wheel(0, 1500)
                page.wait_for_timeout(2000)
                soup = BeautifulSoup(page.content(), "html.parser")
                seen_u, cards = set(), []
                for a in soup.find_all("a", href=re.compile(r"/residential/.+/\d{5,}")):
                    href = a.get("href", "")
                    f_url = href if href.startswith("http") else f"{HOST}{href}"
                    if f_url in seen_u:
                        continue
                    seen_u.add(f_url)
                    box = a
                    for _ in range(4):
                        if box.parent and ("€" not in box.get_text()):
                            box = box.parent
                    txt = " ".join(box.get_text(" ", strip=True).split())
                    pm, bm = re.search(r"€\s*([\d,]+)", txt), re.search(r"\b(\d+)\s*(?:bed|beds|bedroom)\b", txt, re.I)
                    if not pm or not bm:
                        continue
                    slug = re.search(r"/([^/]+)/\d{5,}", f_url)
                    title = slug.group(1).replace("-", " ").title() if slug else txt[:80]
                    ber_m = re.search(r"\b(A[1-3]|B[1-3]|C[1-3]|D[1-2]|[E-G])\b", txt)
                    item = {"id": f_url, "town": town, "title": title, "price": int(pm.group(1).replace(",", "")), "beds": int(bm.group(1)), "ber": ber_m.group(1).upper() if ber_m else "", "url": f_url}
                    cards.append(item)
                    raw.append(item)
                print(f"[{town}] Rendered {len(cards)} cards (total links: {len(soup.find_all('a'))})")
                for it in cards:
                    if it["price"] > MAX_BUDGET or it["beds"] not in (2, 3) or EXCL_RE.search(it["title"]):
                        continue
                    under.append(it)
                    if it["ber"] and it["ber"] not in BER_OK:
                        continue
                    coords = geocode(it["title"], town, geo)
                    if not coords:
                        continue
                    st, wm, tm, trm, col = nearest_st(coords, coords)
                    if wm > MAX_WALK or tm > MAX_TRAIN:
                        continue
                    page.goto(it["url"], wait_until="domcontentloaded", timeout=25000)
                    page.wait_for_timeout(2000)
                    btxt = " ".join(BeautifulSoup(page.content(), "html.parser").get_text(" ", strip=True).split()).lower()
                    if EXCL_RE.search(btxt[:600]):
                        continue
                    bm_b = re.search(r"ber\s*(?:rating)?\s*[:\-]?\s*(a[1-3]|b[1-3])", btxt)
                    ber = it["ber"] or (bm_b.group(1).upper() if bm_b else "")
                    if ber not in BER_OK or not any(kw in btxt for kw in GARDEN_KW):
                        continue
                    score = round((it["price"] / it["beds"]) * (1 + wm / 25.0) * (1 + (tm / 60.0) * 0.12 * DAYS_IN_OFFICE) * (0.94 if ber.startswith("A") else 1.0) * (0.93 if it["beds"] == 3 else 1.0) * (0.95 if col else 1.0))
                    matches.append({**it, "ber": ber, "station": st, "terminal": trm, "walk": wm, "train": tm, "college": col, "score": score})
            except Exception as e:
                print(f"[{town}] Err: {e}")
        browser.close()
    json.dump(geo, open(GEO_FILE, "w"), indent=2)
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
    print(lines)

if __name__ == "__main__":
    main()
    

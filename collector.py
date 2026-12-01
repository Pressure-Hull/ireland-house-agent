import json, math, os, re, requests
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

# ================= USER SETTINGS =================
NTFY_TOPIC = "ireland-house-agent-9821"
MAX_BUDGET = 300_000
DAYS_IN_OFFICE = 2
MAX_WALK_MINS = 22
INCLUDE_MAYO = False  # Set True if you want Castlebar & Ballina included

STATE_FILE, OUTPUT_FILE = "seen_houses.json", "listings.json"
HTTPS = "https:" + "//"
NTFY_URL = HTTPS + "ntfy.sh/" + NTFY_TOPIC
MAX_TRAIN_MINS = 230 if INCLUDE_MAYO else 105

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

AREAS = [
    ("Athlone", "athlone-westmeath"),
    ("Portlaoise", "portlaoise-laois"),
    ("Dundalk", "dundalk-louth"),
    ("Drogheda", "drogheda-louth"),
    ("Laytown", "laytown-meath"),
    ("Tullamore", "tullamore-offaly"),
    ("Longford", "longford-town-longford"),
]
if INCLUDE_MAYO:
    AREAS += [("Castlebar", "castlebar-mayo"), ("Ballina", "ballina-mayo")]

EXCL_RE = re.compile(r"\b(apartment|flat|duplex|studio|site)\b", re.I)
BER_OK = {"A1", "A2", "A3", "B1", "B2", "B3"}
GARDEN_KW = ("rear garden", "back garden", "lawn", "south-facing garden", "west-facing garden", "east-facing garden", "enclosed garden", "private garden")


def dist_km(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin(math.radians(lat2 - lat1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 12742.0 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def nearest_st(lat, lon):
    n, km, tm, trm, col = min(
        ((k, dist_km(lat, lon, v, v), v, v, v) for k, v in STATIONS.items()),
        key=lambda x: x,
    )
    return n, round(((km * 1.25) / 5.0) * 60), tm, trm, col


def extract_listings_from_next_data(obj, found):
    if isinstance(obj, dict):
        if "price" in obj and ("point" in obj or "latitude" in obj) and ("seoFriendlyPath" in obj or "title" in obj):
            found.append(obj)
        for v in obj.values():
            extract_listings_from_next_data(v, found)
    elif isinstance(obj, list):
        for v in obj:
            extract_listings_from_next_data(v, found)


def dismiss_cookies(page):
    for label in ("Accept All", "Agree", "Accept"):
        try:
            btn = page.get_by_role("button", name=re.compile(label, re.I)).first
            if btn.is_visible(timeout=1000):
                btn.click()
                page.wait_for_timeout(1000)
                return
        except Exception:
            pass


def run():
    raw, matches, under = [], [], []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent="Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
            locale="en-IE",
        )
        page = context.new_page()

        for town, slug in AREAS:
            url = f"{HTTPS}www.daft.ie/property-for-sale/{slug}?salePrice_to={MAX_BUDGET}&numBeds_from=2&numBeds_to=3"
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(3000)
                dismiss_cookies(page)
                soup = BeautifulSoup(page.content(), "html.parser")
                script = soup.find("script", id="__NEXT_DATA__")

                candidates = []
                if script and script.string:
                    extract_listings_from_next_data(json.loads(script.string), candidates)

                seen_u, town_cnt = set(), 0
                for d in candidates:
                    path = str(d.get("seoFriendlyPath", ""))
                    f_url = f"{HTTPS}www.daft.ie{path}" if path.startswith("/") else path
                    if not f_url or f_url in seen_u:
                        continue
                    seen_u.add(f_url)

                    p_str = re.sub(r"[^\d]", "", str(d.get("price", "")))
                    b_str = re.sub(r"[^\d]", "", str(d.get("numBedrooms", d.get("bedrooms", ""))))
                    if not p_str or not b_str:
                        continue

                    price, beds = int(p_str), int(b_str)
                    pt = d.get("point") or {}
                    coords = pt.get("coordinates") if isinstance(pt, dict) else []
                    try:
                        lon, lat = (float(coords), float(coords)) if isinstance(coords, list) and len(coords) == 2 else (float(d.get("longitude", 0)), float(d.get("latitude", 0)))
                    except Exception:
                        lon, lat = 0.0, 0.0

                    ber_obj = d.get("ber")
                    ber = (ber_obj.get("rating", "") if isinstance(ber_obj, dict) else str(ber_obj or "")).strip().upper()
                    ptype = str(d.get("propertyType", ""))
                    title = str(d.get("title", ""))
                    desc = str(d.get("description", ""))

                    it = {"id": f_url, "town": town, "title": title, "price": price, "beds": beds, "ber": ber, "type": ptype, "lat": lat, "lon": lon, "url": f_url}
                    raw.append(it)
                    town_cnt += 1

                    if price > MAX_BUDGET or beds not in (2, 3) or EXCL_RE.search(f"{ptype} {title}"):
                        continue
                    under.append(it)

                    if ber not in BER_OK or not lat or not lon:
                        continue

                    st, wm, tm, trm, col = nearest_st(lat, lon)
                    if wm > MAX_WALK_MINS or tm > MAX_TRAIN_MINS:
                        continue

                    full_text = f"{title} {desc}".lower()
                    if not any(kw in full_text for kw in GARDEN_KW):
                        try:
                            page.goto(f_url, wait_until="domcontentloaded", timeout=20000)
                            page.wait_for_timeout(1500)
                            if not any(kw in page.content().lower() for kw in GARDEN_KW):
                                continue
                        except Exception:
                            continue

                    score = round((price / beds) * (1 + wm / 25.0) * (1 + (tm / 60.0) * 0.12 * DAYS_IN_OFFICE) * (0.94 if ber.startswith("A") else 1.0) * (0.93 if beds == 3 else 1.0) * (0.95 if col else 1.0))
                    matches.append({**it, "station": st, "terminal": trm, "walk": wm, "train": tm, "college": col, "score": score})

                print(f"[{town}] Extracted {town_cnt} listings | Page: {page.title()[:45]}")
            except Exception as exc:
                print(f"[{town}] Error: {exc}")

        browser.close()
    return raw, matches, under


def send_ntfy(title, body, priority="default", click_url=None):
    headers = {"Title": title, "Priority": priority}
    if click_url:
        headers["Click"] = click_url
    try:
        requests.post(NTFY_URL, data=body.encode("utf-8"), headers=headers, timeout=15)
    except Exception as exc:
        print(f"ntfy error: {exc}")


def main():
    seen = json.load(open(STATE_FILE)) if os.path.exists(STATE_FILE) else {}
    raw, matches, under = run()

    with open(OUTPUT_FILE, "w") as f:
        json.dump(raw, f, indent=2)

    for m in sorted(matches, key=lambda x: x["score"]):
        prev = seen.get(m["id"])
        if prev is None or m["price"] < prev:
            tag = "PRICE DROP" if prev else "NEW MATCH"
            uni = " | Local Uni" if m["college"] else ""
            send_ntfy(
                title=f"{tag}: EUR {m['price']:,} ({m['beds']}B {m['ber']}) - {m['station']}",
                body=f"{m['title']}\nWalk: {m['walk']}m | Train: {m['train']}m to {m['terminal']}{uni}\nValue Score: {m['score']}",
                priority="high",
                click_url=m["url"],
            )
            seen[m["id"]] = m["price"]

    with open(STATE_FILE, "w") as f:
        json.dump(seen, f, indent=2)

    lines = [f"Scanned {len(raw)} | <=300k houses: {len(under)} | Strict A/B matches: {len(matches)}"]
    for u in sorted(under, key=lambda x: x["price"])[:3]:
        lines.append(f"- EUR {u['price']:,} ({u['beds']}B {u['ber'] or '?'}) {u['title']}")
    send_ntfy(
        title=f"House Report: {len(matches)} matches ({len(under)} <= 300k)",
        body="\n".join(lines),
        priority="default",
    )
    print("\n".join(lines))


if __name__ == "__main__":
    main()
            

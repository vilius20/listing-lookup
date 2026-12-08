"""Find garages for sale around Klaipėda/Kretinga with room for 2+ cars and post new ones to Discord.

Usage:
    python watch.py            # post new matches to $DISCORD_WEBHOOK_URL, remember them in seen.json
    python watch.py --dry-run  # only print what would be posted
    python watch.py --sites alio,skelbiu --seen seen-local.json  # some sites, own memory file
"""
import argparse
import json
import os
import re
import sys
import tempfile
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import requests
from bs4 import BeautifulSoup

MAX_PRICE = 25_000
MIN_PRICE = 1_000  # cheaper "garages" in these categories are monthly rents or wanted-ads
TWO_SPOT_AREA = 30  # m²; a single garage is usually 18-24 m²
# Matched against text with diacritics removed and lowercased (see fold()).
TWO_SPOT_RE = re.compile(
    r"dvigub|dviviet|\bsujungt\w* garaz|abieju garaz"  # "sujungtas su sandeliuku" (storeroom) must not match
    r"|\b(dviem|dviej)\w* (lengv\w* )?(automobil|masin|viet)"
    r"|\b([2-9](-\w+| iems?| ju)?|du|dvi|trys|keturi\w*) (sujungt\w* )?(garaz|viet|automobil|masin)"
    r"|parduodami (\w+ )?garaz"  # plural "for sale"; aruodas drops the "2" from its slugs
)
SKIP_RE = re.compile(r"\b(perku|perkam\w*|pirkciau|pirksiu|ieskau|ieskom\w*)\b")  # "wanted" ads, not sales
# Parking spaces and underground car parks: no closed box to store a car or work on one.
PARKING_RE = re.compile(r"parking|parkavim|stovejimo (viet|aikst)|pozemin")
# Shown in the alert because one car will be repaired there. Only the title and type are seen, not the full ad.
FEATURES = {"duobė": re.compile(r"duob"), "elektra": re.compile(r"elektr|380 ?v|trifaz")}
AREA_RE = re.compile(r"(klaiped|kreting|gargzd)")
# Ad pages, read only for list-page matches: (facts block, description block).
# aruodas is absent on purpose: it refuses its ad pages to scripts (403).
DETAIL_SELECTORS = {
    "skelbiu": (".details-grid", ".description"),
    "domoplius": (".property-specifications", "p.whitespace-pre-line"),
    "alio": (".av2-facts", "#av2-desc"),
}
# "Telpa automob.: 2" (skelbiu), "Automobilių skaičius viduje 1" (domoplius), "Automobilių vietų skaičius 1" (alio)
CARS_RE = re.compile(r"(?:telpa automob\w*|automobiliu (?:vietu )?skaicius(?: viduje)?)\W*(\d+)")
# skelbiu has no region pages; alio pads thin region pages with ads from other towns.
AREA_FILTERED_SITES = {"skelbiu", "alio"}

SOURCES = {
    "aruodas": [
        "https://www.aruodas.lt/garazai/klaipedoje/?FOrder=AddDate",  # newest first, after promoted ads
        "https://www.aruodas.lt/garazai/klaipedoje/puslapis/2/?FOrder=AddDate",
        "https://www.aruodas.lt/garazai/klaipedos-rajone/?FOrder=AddDate",
        "https://www.aruodas.lt/garazai/kretingoje/?FOrder=AddDate",
    ],
    "alio": [
        "https://www.alio.lt/nekilnojamas-turtas/garazai/parduoda/klaipedoje.html",
        "https://www.alio.lt/nekilnojamas-turtas/garazai/parduoda/klaipedos-r-sav.html",
        "https://www.alio.lt/nekilnojamas-turtas/garazai/parduoda/kretingoje.html",
        "https://www.alio.lt/nekilnojamas-turtas/garazai/parduoda/kretingos-r-sav.html",
    ],
    "domoplius": [
        "https://domoplius.lt/skelbimai/garazai/klaipeda?sale_type=sale",
        "https://domoplius.lt/skelbimai/garazai/gargzdai?sale_type=sale",
        "https://domoplius.lt/skelbimai/garazai/kretinga?sale_type=sale",
    ],
    # Whole of Lithuania, newest first; filtered by location below.
    "skelbiu": [
        "https://www.skelbiu.lt/skelbimai/nekilnojamasis-turtas/garazai-vietos/",
        "https://www.skelbiu.lt/skelbimai/nekilnojamasis-turtas/garazai-vietos/2",
        "https://www.skelbiu.lt/skelbimai/nekilnojamasis-turtas/garazai-vietos/3",
    ],
}
DELAY = 10  # seconds between requests to one site: the Crawl-delay in their robots.txt
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36",
    "Accept-Language": "lt,en;q=0.8",
}
SEEN_FILE = Path(__file__).with_name("seen.json")
SEEN_DAYS = 120


@dataclass
class Listing:
    site: str
    id: str
    url: str
    title: str
    price: int | None
    area: float | None
    location: str = ""
    kind: str = ""  # the site's garage type and features, e.g. "Mūrinis Duobė" or "Požeminis"
    details: str = ""  # facts and description from the ad page, if it was read

    @property
    def key(self):
        return f"{self.site}:{self.id}"


def fold(text):
    """Lowercase and strip diacritics, so 'Dvigubas garažas' and 'dvigubas garazas' match alike."""
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c)).lower()


def parse_price(text):
    m = re.search(r"(\d[\d\s]*)\s*€", text or "")
    return int(re.sub(r"\s", "", m.group(1))) if m else None


def parse_area(text):
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*m²", text or "")
    return float(m.group(1).replace(",", ".")) if m else None


def area_from_price(price, per_m2_text):
    """Some cards show only price and €/m²; area = price / (€/m²)."""
    m = re.search(r"(\d[\d\s]*(?:[.,]\d+)?)\s*€/m²", per_m2_text or "")
    if not price or not m:
        return None
    per_m2 = float(re.sub(r"\s", "", m.group(1)).replace(",", "."))
    return price / per_m2 if per_m2 else None


def m2(area):
    """Area for display; the exact value is kept for the 30 m² cutoff."""
    return f"{round(area, 2):g} m²"


def text(el):
    return el.get_text(" ", strip=True) if el else ""


def slug_title(url):
    """The URL slug holds the seller's headline, e.g. .../garazai-klaipedoje-...-du-garazai-13-84828/."""
    slug = url.split("?")[0].rstrip("/").rsplit("/", 1)[-1]
    return re.sub(r"(-\d+)+(\.html)?$", "", slug).replace("-", " ")


def parse_aruodas(html):
    out = []
    for row in BeautifulSoup(html, "html.parser").select("div.object-row[data-uid]"):
        a = row.select_one(".list-adress-v2 a")
        if not a:
            continue
        url = a["href"].split("?")[0]
        params = {d["data-param-label"]: text(d) for d in row.select("[data-param-label]")}
        out.append(Listing("aruodas", row["data-uid"], url, slug_title(url),
                           parse_price(text(row.select_one(".list-item-price-v2"))),
                           parse_area(params.get("Plotas")), text(a),
                           f"{params.get('Tipas', '')} {params.get('Ypatybės', '')}".strip()))
    return out


def parse_alio(html):
    out = []
    for a in BeautifulSoup(html, "html.parser").select("a.result[data-ad-id]"):
        price = parse_price(text(a.select_one(".main_price")))
        compact = text(a.select_one(".compact_line"))  # "17.74 m² · Daugiaaukštis"
        area = parse_area(compact) or area_from_price(price, text(a.select_one(".price_sub")))
        out.append(Listing("alio", a["data-ad-id"], a["href"], text(a.select_one(".a-d_name_val")),
                           price, area, text(a.select_one(".ah-location")), compact))
    return out


def parse_domoplius(html):
    out = []
    for card in BeautifulSoup(html, "html.parser").select("article[data-testid=listing-card]"):
        a = card.select_one("a[data-testid=listing-link]")
        m = a and re.search(r"-(\d+)\.html", a["href"])
        if not m:
            continue
        strings = list(card.stripped_strings)
        price = None
        for node in card.strings:
            value = node.strip()
            if value == "€":
                value = text(node.parent)
                if value == "€":
                    value = text(node.parent.parent)
            if re.fullmatch(r"[\d\s]+€", value):
                price = parse_price(value)
                break
        area = next((parse_area(s) for s in strings if "m²" in s and "€" not in s), None)
        url = "https://domoplius.lt" + a["href"]
        # The card has no labelled type field; its texts include it ("Požeminis") next to price and area.
        out.append(Listing("domoplius", m.group(1), url, slug_title(url), price, area, kind=" ".join(strings)))
    return out


def parse_skelbiu(html):
    out = []
    for a in BeautifulSoup(html, "html.parser").select("a.standard-list-item[data-item-id]"):
        info = a.select_one(".collapsed-info")
        if not info or not a.get("href"):
            continue
        price_text = text(info.select_one(".price-item"))
        price = parse_price(price_text.split("(")[0])
        out.append(Listing("skelbiu", a["data-item-id"], "https://www.skelbiu.lt" + a["href"],
                           text(info.select_one(".title")), price, area_from_price(price, price_text),
                           text(info.select_one(".second-line"))))
    return out


PARSERS = {"aruodas": parse_aruodas, "alio": parse_alio, "domoplius": parse_domoplius, "skelbiu": parse_skelbiu}


def match(listing):
    """Return why the listing fits (shown in the message), or None if it doesn't."""
    if listing.price is None or not MIN_PRICE <= listing.price <= MAX_PRICE:
        return None
    title = fold(listing.title)
    if SKIP_RE.search(title):
        return None
    if "nuom" in title and "parduod" not in title:  # rent-only ad; "nuomojamas/parduodamas" stays
        return None
    if PARKING_RE.search(title + " " + fold(listing.kind)):
        return None
    if listing.site in AREA_FILTERED_SITES and not AREA_RE.match(fold(listing.location)):
        return None
    if TWO_SPOT_RE.search(title):
        return "2+ spots mentioned in the ad"
    if listing.area and listing.area >= TWO_SPOT_AREA:
        return f"{m2(listing.area)}, probably fits 2 cars, check"
    return None


def features(listing):
    """'duobė ✅ · elektra ❔': ✅ = the ad mentions it, ❔ = not mentioned where we could read."""
    found = fold(f"{listing.title} {listing.kind} {listing.details}")
    return " · ".join(f"{name} {'✅' if rx.search(found) else '❔'}" for name, rx in FEATURES.items())


def parse_details(site, html):
    """Ad page -> (number of cars the seller states, or None; facts + description text)."""
    facts_selector, desc_selector = DETAIL_SELECTORS[site]
    page = BeautifulSoup(html, "html.parser")
    facts, desc = text(page.select_one(facts_selector)), text(page.select_one(desc_selector))
    if not facts and not desc:
        raise ValueError("no facts or description found, the ad page layout may have changed")
    m = CARS_RE.search(fold(facts))
    return (int(m.group(1)) if m else None), f"{facts} {desc}"


def recheck(reason, cars, details):
    """A list-page match, rechecked against its ad page. None = the seller says only 1 car fits."""
    if cars and cars >= 2:
        return f"seller says it fits {cars} cars"
    two_spots = TWO_SPOT_RE.search(fold(details))
    if cars == 1 and not two_spots:
        return None
    if two_spots and "probably" in reason:
        return "2+ spots mentioned in the ad"
    return reason


def fetch_site(site, urls):
    listings, errors = [], []
    for i, url in enumerate(urls):
        if i:
            time.sleep(DELAY)
        try:
            r = requests.get(url, headers=HEADERS, timeout=30)
            r.raise_for_status()
            page = PARSERS[site](r.text)
            listings += page
            if page and all(l.price is None for l in page):
                errors.append(f"{site}: {url}: no price parsed on any listing, the page layout may have changed")
        except Exception as e:  # one broken site must not stop the others
            errors.append(f"{site}: {url}: {e}")
    if not listings and not errors:
        errors.append(f"{site}: no listings parsed on any page, the site layout may have changed")
    return listings, errors


def eur(amount):
    return f"{amount:,} €".replace(",", " ")


def notify(webhook, listing, reason, old_price=None):
    price = f"~~{eur(old_price)}~~ → {eur(listing.price)}" if old_price else eur(listing.price)
    fields = [{"name": "Kaina", "value": price, "inline": True}]
    if listing.area:
        fields.append({"name": "Plotas", "value": m2(listing.area), "inline": True})
    if listing.location:
        fields.append({"name": "Vieta", "value": listing.location[:1024], "inline": True})
    fields.append({"name": "Darbui", "value": features(listing) + "\n❔ = antraštėje nenurodyta, klauskite pardavėjo"})
    fields.append({"name": "Kodėl", "value": reason})
    title = ("📉 Kaina sumažėjo: " if old_price else "") + (listing.title or listing.url)
    payload = {"embeds": [{"title": title[:256], "url": listing.url,
                           "fields": fields, "footer": {"text": listing.site}}]}
    try:
        for _ in range(3):
            r = requests.post(webhook, json=payload, timeout=20, allow_redirects=False)
            if r.status_code != 429:
                r.raise_for_status()
                if not 200 <= r.status_code < 300:
                    raise RuntimeError(f"Discord webhook failed: {r.status_code}")
                return
            time.sleep(float(r.json().get("retry_after", 2)))
        r.raise_for_status()
    except requests.RequestException as e:  # its text holds the webhook URL, and logs may be public
        status = e.response.status_code if e.response is not None else type(e).__name__
        raise RuntimeError(f"Discord webhook failed: {status}") from None


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="only print what would be posted")
    # GitHub's servers are blocked by some sites, so those run on a home PC with their own --seen file.
    parser.add_argument("--sites", default=",".join(SOURCES), help="comma-separated, default: all")
    parser.add_argument("--seen", type=Path, default=SEEN_FILE, help="file remembering sent listings")
    args = parser.parse_args()
    dry_run, seen_file, sites = args.dry_run, args.seen, args.sites.split(",")
    if unknown := set(sites) - set(SOURCES):
        parser.error(f"unknown site(s): {', '.join(sorted(unknown))}; choose from {', '.join(SOURCES)}")
    webhook = os.environ.get("DISCORD_WEBHOOK_URL")
    if not dry_run and not webhook:
        sys.exit("DISCORD_WEBHOOK_URL is not set")
    try:
        seen = json.loads(seen_file.read_text(encoding="utf-8")) if seen_file.exists() else {}
        if not isinstance(seen, dict):
            raise ValueError("expected an object mapping listing IDs to entries")
        for entry in seen.values():
            day = entry.get("date") if isinstance(entry, dict) else None
            if (not isinstance(day, str) or date.fromisoformat(day).isoformat() != day
                    or not isinstance(entry.get("price"), (int, type(None)))):
                raise ValueError('expected {"date": "YYYY-MM-DD", "price": euros or null, ...} per listing')
    except ValueError as e:
        sys.exit(f"Invalid seen.json: {e}")

    with ThreadPoolExecutor(len(sites)) as pool:
        results = list(pool.map(lambda site: fetch_site(site, SOURCES[site]), sites))
    errors = [e for _, errs in results for e in errs]

    new, drops, keys, today = [], {}, set(seen), date.today().isoformat()
    for listings, _ in results:
        for listing in listings:
            entry = seen.get(listing.key)
            if entry:  # still online: keep it from expiring and being sent again
                entry["date"] = today
                # Below MIN_PRICE it is likely a parsing slip or a switch to rent, not a real drop.
                if entry.get("skipped"):  # never sent, so no price-drop alerts either
                    pass
                elif entry["price"] and listing.price and MIN_PRICE <= listing.price < entry["price"]:
                    drops[listing.key] = (listing, entry["price"])
                elif entry["price"] and listing.price and listing.price > entry["price"]:
                    entry["price"] = listing.price  # a later drop is measured from the raised price
            reason = listing.key not in keys and match(listing)
            if reason:
                new.append((listing, reason))
                keys.add(listing.key)
    new.sort(key=lambda pair: pair[0].price)

    checked = []
    for listing, reason in new:
        if listing.site in DETAIL_SELECTORS:
            time.sleep(DELAY)
            try:
                r = requests.get(listing.url, headers=HEADERS, timeout=30)
                r.raise_for_status()
                cars, listing.details = parse_details(listing.site, r.text)
                reason = recheck(reason, cars, listing.details)
            except Exception as e:  # still send it on the list-page evidence
                errors.append(f"{listing.site}: {listing.url}: {e}")
        if reason:
            checked.append((listing, reason))
            continue
        print(f"  SKIP {listing.price} € | {listing.site} | {listing.title} | seller says it fits 1 car\n    {listing.url}")
        if not dry_run:  # remember it, so its ad page isn't read again every run
            seen[listing.key] = {"date": today, "price": listing.price, "skipped": "fits 1 car"}
    new = checked

    print(f"{sum(len(l) for l, _ in results)} listings checked, {len(new)} new matches, {len(drops)} price drops")
    try:
        for listing, reason in new:
            print(f"  {listing.price} € | {m2(listing.area) if listing.area else '? m²'} | {listing.site} | {listing.title} | {reason} | {features(listing)}\n    {listing.url}")
            if not dry_run:
                notify(webhook, listing, reason)
                seen[listing.key] = {"date": today, "price": listing.price}
                time.sleep(1)
        for listing, old_price in drops.values():
            reason = f"Kaina sumažėjo {eur(old_price - listing.price)} ({(old_price - listing.price) / old_price:.0%})"
            print(f"  DROP {old_price} € -> {listing.price} € | {listing.site} | {listing.title}\n    {listing.url}")
            if not dry_run:
                notify(webhook, listing, reason, old_price)
                seen[listing.key]["price"] = listing.price
                time.sleep(1)
    finally:
        if not dry_run:  # save even if Discord failed midway, so sent listings aren't sent twice
            cutoff = (date.today() - timedelta(days=SEEN_DAYS)).isoformat()
            seen = {k: e for k, e in seen.items() if e["date"] >= cutoff}
            fd, filename = tempfile.mkstemp(dir=seen_file.parent)
            os.close(fd)
            pending = Path(filename)
            try:
                pending.write_text(json.dumps(seen, indent=1, sort_keys=True) + "\n")
                pending.replace(seen_file)
            finally:
                pending.unlink(missing_ok=True)

    for e in errors:
        print("ERROR", e, file=sys.stderr)
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()

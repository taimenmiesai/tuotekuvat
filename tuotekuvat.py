#!/usr/bin/env python3
"""Tuotekuvien hakupalvelu - prototyyppi.

Lukee tuotelistan (CSV: ean, nimi, valmistaja, mallinumero, toimittaja), hakee kuvia
lähteistä järjestyksessä, muuntaa ne JPG:ksi ja tallentaa nimillä
<ean>_1.jpg, <ean>_2.jpg ... tuotemerkkikohtaisiin kansioihin
(valmistaja-sarake, tyhjä -> Muut). Valinnaisesti lataa kuvat Google Driveen.

Käyttö:
    pip install requests pillow imagehash
    python tuotekuvat.py tuotteet.csv --out kuvat --max 5
    # Kuvahaku (valinnainen):   export BRAVE_API_KEY=...
    # Drive-lataus (valinnainen): pip install google-api-python-client google-auth
    #   python tuotekuvat.py tuotteet.csv --drive-folder <kansion-id> --credentials palvelutili.json
"""
import argparse
import csv
import io
import os
import re
import sys
from dataclasses import dataclass

import requests
from PIL import Image

try:
    import imagehash  # duplikaattien tunnistus, valinnainen
except ImportError:
    imagehash = None

MIN_SIZE = 500          # px, lyhyempi sivu
JPG_QUALITY = 90
TIMEOUT = 15
HEADERS = {"User-Agent": "tuotekuvat-prototyyppi/0.1"}


@dataclass
class Candidate:
    url: str
    source: str
    license: str        # sallittu | ehdollinen | tarkistettava
    score: float = 0.0


# ---------- EAN ----------

def clean_ean(raw: str) -> str:
    return re.sub(r"\D", "", raw or "")


def ean_is_valid(ean: str) -> bool:
    """GTIN-8/12/13/14 tarkistusnumero."""
    if len(ean) not in (8, 12, 13, 14):
        return False
    digits = [int(d) for d in ean]
    check = digits.pop()
    total = sum(d * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(digits)))
    return (10 - total % 10) % 10 == check


# ---------- Lähteet ----------

# Toimittajien kuvapankit: toimittajan nimi -> URL-pohja, jossa {ean} korvataan.
# Täytä niille toimittajille, joilla kuvapankki on. Muut tuotteet ohittavat tämän lähteen.
SUPPLIER_BANKS: dict[str, list[str]] = {
    # "Esimerkkitoimittaja Oy": ["https://kuvat.esimerkki.fi/{ean}.jpg",
    #                            "https://kuvat.esimerkki.fi/{ean}_2.jpg"],
}


def source_supplier_bank(p: dict) -> list[Candidate]:
    templates = SUPPLIER_BANKS.get(p.get("toimittaja", ""), [])
    return [Candidate(t.format(ean=p["ean"]), f"Kuvapankki: {p['toimittaja']}", "sallittu", 100)
            for t in templates if p["ean"]]


def source_open_food_facts(p: dict) -> list[Candidate]:
    ean = p["ean"]
    if not ean:
        return []
    r = requests.get(f"https://world.openfoodfacts.org/api/v2/product/{ean}.json",
                     headers=HEADERS, timeout=TIMEOUT)
    if r.status_code != 200 or r.json().get("status") != 1:
        return []
    prod = r.json()["product"]
    urls = [prod.get(k) for k in ("image_front_url", "image_url", "image_packaging_url")]
    return [Candidate(u, "Open Food Facts", "ehdollinen", 80) for u in dict.fromkeys(urls) if u]


def source_brave_images(p: dict) -> list[Candidate]:
    key = os.environ.get("BRAVE_API_KEY")
    if not key:
        return []
    terms = [p.get("valmistaja"), p.get("nimi"), p.get("mallinumero")]
    query = " ".join(t for t in terms if t) or p["ean"]
    r = requests.get("https://api.search.brave.com/res/v1/images/search",
                     params={"q": query, "count": 20, "safesearch": "strict"},
                     headers={**HEADERS, "X-Subscription-Token": key}, timeout=TIMEOUT)
    r.raise_for_status()
    out = []
    must = [t.lower() for t in (p.get("mallinumero"), p.get("nimi")) if t]
    for res in r.json().get("results", []):
        url = (res.get("properties") or {}).get("url")
        title = (res.get("title") or "").lower()
        if not url:
            continue
        score = 40
        if any(m in title for m in must):
            score += 20     # tuotenimi/mallinumero mainitaan
        if p["ean"] and p["ean"] in (res.get("url") or "") + title:
            score += 20     # EAN-osuma
        out.append(Candidate(url, f"Brave: {res.get('url', '')}", "tarkistettava", score))
    return out


SOURCES = [source_supplier_bank, source_open_food_facts, source_brave_images]


# ---------- Kuvankäsittely ----------

def to_jpg(data: bytes) -> tuple[bytes, Image.Image] | None:
    """Palauttaa JPG-tavut tai None, jos kuva on rikki tai liian pieni."""
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except Exception:
        return None
    if min(img.size) < MIN_SIZE:
        return None
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGBA")
        bg = Image.new("RGB", img.size, (255, 255, 255))   # läpinäkyvä -> valkoinen
        bg.paste(img, mask=img.split()[-1])
        img = bg
    else:
        img = img.convert("RGB")
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=JPG_QUALITY, optimize=True)
    return buf.getvalue(), img


def white_background_bonus(img: Image.Image) -> float:
    w, h = img.size
    corners = [img.getpixel(xy) for xy in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1))]
    return 10.0 if all(min(c) > 240 for c in corners) else 0.0


# ---------- Pääkulku ----------

def process_product(p: dict, max_images: int, fetch=None) -> list[dict]:
    fetch = fetch or (lambda u: requests.get(u, headers=HEADERS, timeout=TIMEOUT).content)
    candidates: list[Candidate] = []
    for src in SOURCES:
        try:
            candidates += src(p)
        except Exception as e:
            print(f"  ! {src.__name__}: {e}", file=sys.stderr)
        if len(candidates) >= max_images * 2:
            break

    accepted, hashes = [], []
    for c in candidates:
        try:
            jpg = to_jpg(fetch(c.url))
        except Exception:
            jpg = None
        if not jpg:
            continue
        data, img = jpg
        if imagehash:
            h = imagehash.phash(img)
            if any(h - o <= 5 for o in hashes):
                continue
            hashes.append(h)
        accepted.append({"data": data, "url": c.url, "source": c.source, "license": c.license,
                         "score": c.score + white_background_bonus(img) + min(img.size) / 200})
    accepted.sort(key=lambda a: a["score"], reverse=True)
    stem = p["ean"] or re.sub(r"[^\w-]", "_", p.get("mallinumero") or "tuntematon")
    for i, a in enumerate(accepted[:max_images], 1):
        a["filename"] = f"{stem}_{i}.jpg"
    return accepted[:max_images]


def drive_service(credentials_path: str):
    from google.oauth2 import service_account
    from googleapiclient.discovery import build
    creds = service_account.Credentials.from_service_account_file(
        credentials_path, scopes=["https://www.googleapis.com/auth/drive.file"])
    return build("drive", "v3", credentials=creds)


def brand_folder_name(p: dict) -> str:
    """Tuotemerkkikansion nimi valmistaja-sarakkeesta, tyhjälle 'Muut'."""
    name = re.sub(r'[\\/:*?"<>|]', "_", p.get("valmistaja") or "").strip()
    return name or "Muut"


def drive_subfolder(svc, parent_id: str, name: str, cache: dict) -> str:
    """Hakee tai luo alikansion (esim. tuotemerkki) Driven pääkansion alle."""
    if name in cache:
        return cache[name]
    safe = name.replace("'", "\\'")
    q = (f"name = '{safe}' and '{parent_id}' in parents and trashed = false "
         "and mimeType = 'application/vnd.google-apps.folder'")
    found = svc.files().list(q=q, fields="files(id)").execute().get("files", [])
    fid = found[0]["id"] if found else svc.files().create(
        body={"name": name, "parents": [parent_id],
              "mimeType": "application/vnd.google-apps.folder"}, fields="id").execute()["id"]
    cache[name] = fid
    return fid


def upload_to_drive(svc, folder_id: str, img: dict):
    from googleapiclient.http import MediaIoBaseUpload
    media = MediaIoBaseUpload(io.BytesIO(img["data"]), mimetype="image/jpeg")
    q = f"name = '{img['filename']}' and '{folder_id}' in parents and trashed = false"
    existing = svc.files().list(q=q, fields="files(id)").execute().get("files", [])
    desc = f"Lähde: {img['url']} | Lisenssi: {img['license']}"
    if existing:   # päivitä versio, älä luo kaksoiskappaletta
        svc.files().update(fileId=existing[0]["id"], media_body=media,
                           body={"description": desc}).execute()
    else:
        svc.files().create(body={"name": img["filename"], "parents": [folder_id],
                                 "description": desc}, media_body=media).execute()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("csv")
    ap.add_argument("--out", default="kuvat")
    ap.add_argument("--max", type=int, default=5)
    ap.add_argument("--drive-folder")
    ap.add_argument("--credentials")
    a = ap.parse_args()

    os.makedirs(a.out, exist_ok=True)
    svc = drive_service(a.credentials) if a.drive_folder else None
    report, folders = [], {}
    with open(a.csv, newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            p = {k: (row.get(k) or "").strip() for k in ("ean", "nimi", "valmistaja", "mallinumero", "toimittaja")}
            p["ean"] = clean_ean(p["ean"])
            if p["ean"] and not ean_is_valid(p["ean"]):
                report.append({**p, "kuvia": 0, "tila": "virheellinen EAN", "lahteet": "", "lisenssit": ""})
                continue
            print(f"{p['ean'] or p['mallinumero']}: {p['nimi']}")
            imgs = process_product(p, a.max)
            brand = brand_folder_name(p)            # kansiot tuotemerkeittäin
            os.makedirs(os.path.join(a.out, brand), exist_ok=True)
            for img in imgs:
                with open(os.path.join(a.out, brand, img["filename"]), "wb") as o:
                    o.write(img["data"])
                if svc:
                    upload_to_drive(svc, drive_subfolder(svc, a.drive_folder, brand, folders), img)
                print(f"  + {brand}/{img['filename']}  ({img['license']}, {img['source']})")
            report.append({**p, "kuvia": len(imgs), "tila": "ok" if imgs else "ei kuvaa",
                           "lahteet": " | ".join(i["url"] for i in imgs),
                           "lisenssit": " | ".join(i["license"] for i in imgs)})

    with open(os.path.join(a.out, "raportti.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(report[0].keys()) if report else ["ean"])
        w.writeheader()
        w.writerows(report)
    print(f"Valmis: {sum(r['kuvia'] for r in report)} kuvaa, raportti {a.out}/raportti.csv")


if __name__ == "__main__":
    main()

"""Baut das Schweizer Artikel-Paket aus dem Parquet-Export von Open Food Facts.

Aufruf:
    python -m paket.bauen --quelle food.parquet --ausgabe public
    python -m paket.bauen --quelle https://…/food.parquet --ausgabe public --limit 2000   (Probe)

Ergebnis im Ausgabe-Ordner:
    ch-<Zeit>.sqlite.xz   SQLite-Datei, xz-gepackt: eine Zeile je Strichcode
    stand.json     Stand, Anzahl, Grösse, Prüfsumme – die App fragt zuerst diese kleine Datei

Daten: © Open Food Facts contributors, Open Database License (ODbL) 1.0.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import lzma
import os
import sqlite3
import time

import duckdb

FORMAT = 1
LAND = "en:switzerland"

# Feingruppen, wie die App sie kennt (pnns_groups_2 der Open-Food-Facts-API). Im Export stehen sie als
# Kennung («en:one-dish-meals»); aus der Kennung allein lässt sich der Bindestrich im Namen nicht zurückgewinnen.
FEINGRUPPEN = [
    "Artificially sweetened beverages", "Biscuits and cakes", "Bread", "Breakfast cereals", "Cheese",
    "Chocolate products", "Dressings and sauces", "Fish and seafood", "Fruit juices", "Fruit nectars", "Fruits",
    "Legumes", "One-dish meals", "Plant-based milk substitutes", "Salty and fatty products", "Soups",
    "Sweetened beverages", "Vegetables", "Waters and flavored waters",
]
FEINGRUPPE_NACH_KENNUNG = {"en:" + n.lower().replace(" ", "-"): n for n in FEINGRUPPEN}

NAEHRWERTE = {
    "kcal": "energy-kcal", "fat": "fat", "sat": "saturated-fat", "carb": "carbohydrates", "sug": "sugars",
    "fib": "fiber", "prot": "proteins", "salt": "salt", "fv": "fruits-vegetables-nuts-estimate-from-ingredients",
}


def text_in(spalte: str, sprache: str) -> str:
    """Erster nicht leerer Text einer Sprache aus einer Liste von (lang, text)."""
    return (f"nullif(trim(list_filter({spalte}, lambda x: x.lang = '{sprache}' AND x.\"text\" IS NOT NULL "
            f"AND trim(x.\"text\") <> '')[1].\"text\"), '')")


def abfrage(quelle: str, limit: int | None) -> str:
    naehr = ",\n  ".join(
        f"list_filter(nutriments, lambda x: x.name = '{name}')[1].\"100g\" AS {kurz}" for kurz, name in NAEHRWERTE.items()
    )
    return f"""
SELECT
  code,
  lang,
  -- Gleiche Reihenfolge wie die Abfrage in der App: Hauptsprache, Deutsch, Englisch, dann die Sachbezeichnung.
  coalesce({text_in('product_name', 'main')}, {text_in('product_name', 'de')}, {text_in('product_name', 'en')},
           {text_in('generic_name', 'main')}, {text_in('generic_name', 'de')}) AS name,
  nullif(trim(brands), '') AS brand,
  nullif(trim(quantity), '') AS qty,
  try_cast(product_quantity AS DOUBLE) AS grams,
  coalesce(nullif(trim(categories), ''),
           array_to_string(list_transform(categories_tags, lambda x: replace(regexp_replace(x, '^[a-z]+:', ''), '-', ' ')), ', ')) AS cats,
  coalesce({text_in('ingredients_text', 'de')}, {text_in('ingredients_text', 'main')}) AS ingr,
  {naehr},
  list_transform(list_filter(images, lambda x: x.key LIKE 'front%' AND x.rev IS NOT NULL), lambda x: x.key || '.' || x.rev) AS bilder,
  food_groups_tags AS gruppen,
  nullif(lower(nutriscore_grade), '') AS ns,
  nova_group AS nova,
  array_to_string(additives_tags, ',') AS addi,
  array_to_string(ingredients_analysis_tags, ',') AS ana,
  nutrient_levels_tags AS stufen,
  array_to_string(labels_tags, ',') AS lab,
  array_to_string(allergens_tags, ',') AS alg
FROM read_parquet('{quelle}')
WHERE list_contains(countries_tags, '{LAND}') AND obsolete IS NOT TRUE
{f'LIMIT {limit}' if limit else ''}
"""


def kennzahl(code: str) -> int | None:
    """Strichcode als Zahl – so fallen führende Nullen und damit die verschiedenen Schreibweisen zusammen."""
    if not code or not code.isdigit() or not 8 <= len(code) <= 14:
        return None
    zahl = int(code)
    if zahl == 0:
        return None
    # Laden-eigene Codes (Ware nach Gewicht, Offenverkauf) sind nicht weltweit eindeutig – die App fragt sie nie ab.
    dreizehn = code.zfill(13) if len(code) in (12, 13) else None
    if dreizehn and (dreizehn.startswith("2") or dreizehn.startswith("02") or dreizehn.startswith("04")):
        return None
    if len(code) == 8 and code.startswith("2"):
        return None
    return zahl


def bild(bilder: list[str] | None, sprache: str | None) -> str | None:
    """Bevorzugt das Frontbild in der Sprache des Artikels, dann Deutsch, Französisch, Italienisch, Englisch."""
    if not bilder:
        return None
    nach_schluessel = {b.rsplit(".", 1)[0]: b for b in bilder}
    for s in [sprache, "de", "fr", "it", "en"]:
        if s and f"front_{s}" in nach_schluessel:
            return nach_schluessel[f"front_{s}"]
    return sorted(bilder)[0]


def gruppen(tags: list[str] | None) -> tuple[str | None, str | None]:
    """(Grobgruppe, Feingruppe) im Wortlaut der API: «Fish Meat Eggs», «One-dish meals»."""
    if not tags:
        return None, None

    def name(tag: str) -> str:
        return FEINGRUPPE_NACH_KENNUNG.get(tag) or tag.split(":", 1)[-1].replace("-", " ").capitalize()

    fein = next((FEINGRUPPE_NACH_KENNUNG[t] for t in reversed(tags) if t in FEINGRUPPE_NACH_KENNUNG), None)
    if fein is None and len(tags) > 1:
        fein = name(tags[1])
    return name(tags[0]), fein


def stufen(tags: list[str] | None) -> str | None:
    """«en:fat-in-high-quantity» → «fat:high» (in der API ein Wörterbuch nutrient_levels)."""
    teile = []
    for tag in tags or []:
        kern = tag.split(":", 1)[-1]
        for stufe in ("high", "moderate", "low"):
            marke = f"-in-{stufe}-quantity"
            if kern.endswith(marke):
                teile.append(f"{kern[: -len(marke)]}:{stufe}")
    return ",".join(teile) or None


def zahl(wert) -> float | None:
    if wert is None:
        return None
    wert = float(wert)
    if wert != wert or wert < 0 or wert > 100000:   # NaN und Unsinn
        return None
    return round(wert, 2)


SPALTEN = ("code INTEGER PRIMARY KEY, name TEXT, brand TEXT, qty TEXT, grams REAL, cats TEXT, ingr TEXT, "
           "kcal REAL, fat REAL, sat REAL, carb REAL, sug REAL, fib REAL, prot REAL, salt REAL, fv REAL, "
           "img TEXT, pn1 TEXT, pn2 TEXT, ns TEXT, nova INTEGER, addi TEXT, ana TEXT, lvl TEXT, lab TEXT, alg TEXT")
ANZAHL_SPALTEN = SPALTEN.count(",") + 1


def lesen(quelle: str, limit: int | None = None) -> tuple[dict[int, tuple], int]:
    """Liest die Schweizer Artikel aus dem Export: Strichcode als Zahl → Zeile fürs Paket."""
    con = duckdb.connect()
    if quelle.startswith("http"):
        con.execute("INSTALL httpfs; LOAD httpfs;")
    cur = con.execute(abfrage(quelle, limit))
    spalten = [d[0] for d in cur.description]
    gelesen = 0
    zeilen: dict[int, tuple] = {}
    while True:
        block = cur.fetchmany(5000)
        if not block:
            break
        for roh in block:
            gelesen += 1
            r = dict(zip(spalten, roh))
            code = kennzahl(r["code"])
            if code is None or not r["name"]:
                continue
            pn1, pn2 = gruppen(r["gruppen"])
            nova = r["nova"] if r["nova"] in (1, 2, 3, 4) else None
            neu = (
                code, r["name"][:200], (r["brand"] or None) and r["brand"][:120], (r["qty"] or None) and r["qty"][:60],
                zahl(r["grams"]), (r["cats"] or None) and r["cats"][:400], (r["ingr"] or None) and r["ingr"][:4000],
                *(zahl(r[k]) for k in NAEHRWERTE),
                bild(r["bilder"], r["lang"]), pn1, pn2, r["ns"] if r["ns"] in ("a", "b", "c", "d", "e", "not-applicable") else None,
                nova, r["addi"] or None, r["ana"] or None, stufen(r["stufen"]), r["lab"] or None, r["alg"] or None,
            )
            alt = zeilen.get(code)
            # Zwei Schreibweisen desselben Codes: der vollständigere Eintrag gewinnt.
            if alt is None or sum(x is not None for x in neu) > sum(x is not None for x in alt):
                zeilen[code] = neu
    return zeilen, gelesen


def schreiben(zeilen: dict[int, tuple], ausgabe: str, gelesen: int = 0, jetzt: int | None = None) -> dict:
    """Schreibt die Paket-Datei und stand.json in den Ausgabe-Ordner."""
    os.makedirs(ausgabe, exist_ok=True)
    sqlite_pfad = os.path.join(ausgabe, "ch.sqlite")
    if os.path.exists(sqlite_pfad):
        os.remove(sqlite_pfad)
    db = sqlite3.connect(sqlite_pfad)
    db.execute("PRAGMA page_size = 4096")
    db.execute("CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT) WITHOUT ROWID")
    db.execute(f"CREATE TABLE p ({SPALTEN})")
    db.executemany("INSERT INTO p VALUES (" + ",".join("?" * ANZAHL_SPALTEN) + ")", [zeilen[c] for c in sorted(zeilen)])
    jetzt = jetzt or int(time.time())
    stand = time.strftime("%Y-%m-%d", time.gmtime(jetzt))
    meta = {
        "format": str(FORMAT), "stand": stand, "erstellt": str(jetzt), "artikel": str(len(zeilen)), "land": LAND,
        "quelle": "Open Food Facts (https://world.openfoodfacts.org)",
        "lizenz": "Open Database License (ODbL) 1.0 – © Open Food Facts contributors",
    }
    db.executemany("INSERT INTO meta VALUES (?, ?)", list(meta.items()))
    db.commit()
    db.execute("VACUUM")
    db.close()

    with open(sqlite_pfad, "rb") as f:
        roh = f.read()
    gepackt = lzma.compress(roh, format=lzma.FORMAT_XZ, preset=6)
    # Jeder Lauf bekommt einen eigenen Dateinamen: So zeigt stand.json nie auf eine halb ersetzte Datei.
    datei = f"ch-{jetzt}.sqlite.xz"
    with open(os.path.join(ausgabe, datei), "wb") as f:
        f.write(gepackt)
    os.remove(sqlite_pfad)

    info = {
        "format": FORMAT, "stand": stand, "erstellt": jetzt, "artikel": len(zeilen), "gelesen": gelesen,
        "datei": datei, "bytes": len(gepackt), "bytes_entpackt": len(roh),
        "sha256": hashlib.sha256(gepackt).hexdigest(),
        "quelle": meta["quelle"], "lizenz": meta["lizenz"],
    }
    with open(os.path.join(ausgabe, "stand.json"), "w", encoding="utf-8") as f:
        json.dump(info, f, ensure_ascii=False, indent=2)
        f.write("\n")
    return info


def bauen(quelle: str, ausgabe: str, limit: int | None = None) -> dict:
    zeilen, gelesen = lesen(quelle, limit)
    return schreiben(zeilen, ausgabe, gelesen)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--quelle", required=True, help="Pfad oder Adresse der Parquet-Datei von Open Food Facts")
    p.add_argument("--ausgabe", default="public")
    p.add_argument("--limit", type=int, default=None, help="nur so viele Zeilen lesen (Probe)")
    a = p.parse_args()
    ergebnis = bauen(a.quelle, a.ausgabe, a.limit)
    print(json.dumps(ergebnis, ensure_ascii=False, indent=2))
    # Schutz vor einem kaputten Export: Ein fast leeres Paket soll das gute der Vorwoche nicht ersetzen.
    if a.limit is None and ergebnis["artikel"] < 50000:
        raise SystemExit(f"Nur {ergebnis['artikel']} Artikel – das Paket wird nicht veröffentlicht.")

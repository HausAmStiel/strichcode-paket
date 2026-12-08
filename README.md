# Schweizer Artikel-Paket

Ein wöchentlicher Lauf zieht aus dem öffentlichen Export von [Open Food Facts](https://world.openfoodfacts.org) alle Artikel,
die in der Schweiz verkauft werden, und legt sie als kleine SQLite-Datei ab. Eine App kann das Paket laden und Strichcodes
danach ohne Netz nachschlagen.

## Was entsteht

Der Lauf (`.github/workflows/paket.yml`, jeden Montag früh) veröffentlicht zwei Dateien im Release **paket**:

| Datei | Inhalt |
|---|---|
| `stand.json` | Stand, Anzahl Artikel, Grösse, SHA-256-Prüfsumme und der Name der aktuellen Paket-Datei |
| `ch-….sqlite.xz` | SQLite-Datei, xz-gepackt |

Feste Adresse des Standes: `https://github.com/HausAmStiel/strichcode-paket/releases/download/paket/stand.json`

## Aufbau der SQLite-Datei (Format 1)

Tabelle `p`, eine Zeile je Strichcode. Der Strichcode ist als Zahl abgelegt (`code`), damit die Schreibweisen mit und ohne
führende Nullen zusammenfallen.

| Spalte | Inhalt |
|---|---|
| `name`, `brand`, `qty`, `grams` | Name, Marke, Packungsgrösse als Text, Nettomenge als Zahl |
| `cats`, `ingr` | Kategorien, Zutaten (Deutsch, sonst Hauptsprache des Eintrags) |
| `kcal`, `fat`, `sat`, `carb`, `sug`, `fib`, `prot`, `salt`, `fv` | Nährwerte je 100 g bzw. 100 ml |
| `img` | Frontbild als `Schlüssel.Revision` (die Bilder selbst sind nicht im Paket) |
| `pn1`, `pn2` | Lebensmittelgruppe grob und fein |
| `ns`, `nova` | Nutri-Score, NOVA-Gruppe |
| `addi`, `ana`, `lvl`, `lab`, `alg` | Zusatzstoffe, Zutaten-Analyse, Nährstoff-Stufen, Labels, Allergene (Kennungen, mit Komma getrennt) |

Tabelle `meta` nennt Format, Stand, Anzahl, Quelle und Lizenz.

Nicht im Paket: Artikel ohne Namen, als veraltet markierte Artikel und Laden-eigene Codes (Ware nach Gewicht).

## Von Hand bauen

```
pip install -r requirements.txt
python -m paket.bauen --quelle food.parquet --ausgabe public
```

`food.parquet` ist der Export von <https://huggingface.co/datasets/openfoodfacts/product-database> (rund 8 GB).

## Lizenz der Daten

Die Daten stammen von Open Food Facts: © Open Food Facts contributors. Das Paket ist ein Auszug dieser Datenbank und steht wie
sie unter der [Open Database License (ODbL) 1.0](https://opendatacommons.org/licenses/odbl/1-0/); die einzelnen Inhalte stehen
unter der [Database Contents License](https://opendatacommons.org/licenses/dbcl/1-0/). Wer das Paket weitergibt oder verändert,
muss Open Food Facts nennen und das Ergebnis unter derselben Lizenz anbieten.

Das Paket enthält ausschliesslich Daten von Open Food Facts – nichts wird beigemischt.

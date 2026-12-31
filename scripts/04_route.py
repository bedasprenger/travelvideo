#!/usr/bin/env python3
"""
04_route.py - Ermittelt die Reiseroute aus den Aufnahmen: Tag, Ortszeit und Ort.

Liest die Originale (Videos und JPG) im Quellordner und schreibt daneben Route.json (für die
nächsten Programme) und Route.xlsx (zum Ansehen). Die Aufnahmen werden nur gelesen.

  1. Aufnahmezeit und, falls vorhanden, GPS kommen aus den Dateien selbst. GPS wird lokal mit
     der Ortsliste orte.csv.gz in den nächsten Ort umgewandelt; Koordinaten werden nie gesendet.
  2. Eine einzige Gemini-Anfrage bestimmt daraus, aus den Motiven von 02_select.py und aus
     kleinen Standbildern die Stationen, deren Sicherheit und die Zeitzone.

Aufruf:
  python 04_route.py "E:\\Videoquelle"
  python 04_route.py "E:\\Videoquelle" --hinweis "Rundreise Portugal ab Lissabon"

Die Route wird gespeichert. Ein neuer Lauf kostet nur etwas, wenn sich die Aufnahmen,
die Motive oder der Hinweis geändert haben.

Voraussetzungen wie bei 02_select.py. Diese Datei muss im selben Ordner liegen.
"""

from __future__ import annotations

import argparse
import base64
import csv
import gzip
import hashlib
import importlib.util
import json
import math
import os
import re
import struct
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path


def lade_select():
    """Lädt 02_select.py (der Name beginnt mit einer Ziffer, "import" geht daher nicht)."""
    datei = Path(__file__).resolve().with_name("02_select.py")
    if not datei.exists():
        sys.exit(f"FEHLER: {datei.name} fehlt. Es muss im selben Ordner liegen: {datei.parent}")
    spec = importlib.util.spec_from_file_location("select02", datei)
    modul = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modul)
    return modul


s2 = lade_select()
Abbruch, ClipFehler = s2.Abbruch, s2.ClipFehler

SPEICHERDATEI = "Route.json"
TABELLE = "Route.xlsx"
ORTSLISTE = "orte.csv.gz"  # GeoNames (geonames.org), Lizenz CC BY 4.0
FOTOS = {".jpg", ".jpeg"}

MAX_BILDER = 120     # Standbilder pro Anfrage, über die ganze Reise verteilt
SZENENPAUSE = 600    # nach so vielen Sekunden ohne Aufnahme beginnt eine neue Gruppe
TOKEN_PRO_BILD = 300  # Auflösung "low", nur für die Kostenschätzung
WOCHENTAGE = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]
SICHERHEIT = ["sicher", "wahrscheinlich", "unsicher"]

AUFTRAG = """Du rekonstruierst die Route einer Reise aus ihren Aufnahmen. Unten steht die zeitlich
geordnete Liste: Nummer | Zeit in UTC | nächster Ort laut GPS (falls vorhanden) | Motiv.
Danach folgen Standbilder, jeweils mit der Nummer der Aufnahme.

Teile die Liste in Stationen auf. Eine Station ist ein Besuchsort (Sehenswürdigkeit, Quartier,
Markt, Hafen, Flughafen) oder ein Weg dazwischen (Fahrt, Flug, Tag auf See).
- von_nr, bis_nr: erste und letzte Aufnahme. Die Stationen sind lückenlos und zeitlich geordnet.
- utc_abstand: Abstand der damaligen Ortszeit zu UTC in Stunden, mit Sommerzeit, z. B. 2 oder 5.5
- land, stadt: auf Deutsch; leer auf See
- ort: möglichst genauer Name auf Deutsch, z. B. "Himmelstempel"; auf Fahrten eine kurze Angabe
- sicherheit: "sicher" nur, wenn GPS, ein lesbares Schild oder ein eindeutiges Bauwerk den Ort
  belegt. "wahrscheinlich", wenn er aus Reihenfolge, Entfernung und Zeit folgt. Sonst "unsicher".
- beleg: woran du den Ort erkennst, höchstens 12 deutsche Wörter

GPS geht vor. Die Motive stammen aus einer automatischen Beschreibung und können falsche Orte
nennen; prüfe sie an den Bildern und daran, ob Reihenfolge und Fahrzeiten möglich sind. Erfinde
keinen genauen Namen: Lieber "japanischer Garten" und "unsicher" als ein geratener Name.
"""

SCHEMA = {
    "type": "object",
    "properties": {"stationen": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "von_nr": {"type": "integer"},
            "bis_nr": {"type": "integer"},
            "utc_abstand": {"type": "number"},
            "land": {"type": "string"},
            "stadt": {"type": "string"},
            "ort": {"type": "string"},
            "sicherheit": {"type": "string", "enum": SICHERHEIT},
            "beleg": {"type": "string"},
        },
        "required": ["von_nr", "bis_nr", "utc_abstand", "land", "stadt", "ort",
                     "sicherheit", "beleg"]}}},
    "required": ["stationen"],
}


# --------------------------------------------------------------------------
# Zeit und GPS aus den Dateien
# --------------------------------------------------------------------------

def lies_exif(datei: Path) -> dict:
    """Liest die Felder {(Verzeichnis, Nummer): Wert} aus einem JPG; leer, wenn keine da sind."""
    with datei.open("rb") as f:
        kopf = f.read(256 * 1024)
    if kopf[:2] != b"\xff\xd8":
        return {}
    pos = 2
    while pos + 4 <= len(kopf) and kopf[pos] == 0xFF and kopf[pos + 1] != 0xDA:
        laenge = struct.unpack(">H", kopf[pos + 2:pos + 4])[0]
        if kopf[pos + 1] == 0xE1 and kopf[pos + 4:pos + 10] == b"Exif\0\0":
            break
        pos += 2 + laenge
    else:
        return {}
    tiff = kopf[pos + 10:pos + 2 + laenge]
    felder = {}
    try:
        e = {b"II": "<", b"MM": ">"}[tiff[:2]]

        def lies_verzeichnis(name: str, start: int) -> None:
            for i in range(struct.unpack_from(e + "H", tiff, start)[0]):
                nummer, typ, anzahl = struct.unpack_from(e + "HHI", tiff, start + 2 + 12 * i)
                groesse = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8}.get(typ)
                if not groesse or anzahl > 1000:
                    continue
                ort = start + 10 + 12 * i
                if groesse * anzahl > 4:
                    ort = struct.unpack_from(e + "I", tiff, ort)[0]
                if typ == 2:
                    wert = tiff[ort:ort + anzahl].split(b"\0")[0].decode("latin-1").strip()
                elif typ == 5:
                    zahlen = struct.unpack_from(f"{e}{2 * anzahl}I", tiff, ort)
                    wert = [z / n if n else 0.0 for z, n in zip(zahlen[::2], zahlen[1::2])]
                else:
                    werte = struct.unpack_from(f"{e}{anzahl}{ {1: 'B', 3: 'H', 4: 'I'}[typ] }",
                                               tiff, ort)
                    wert = werte[0] if anzahl == 1 else list(werte)
                felder[name, nummer] = wert

        lies_verzeichnis("bild", struct.unpack_from(e + "I", tiff, 4)[0])
        for name, zeiger in (("exif", 0x8769), ("gps", 0x8825)):
            if ("bild", zeiger) in felder:
                lies_verzeichnis(name, felder["bild", zeiger])
    except (KeyError, IndexError, struct.error, TypeError):
        pass  # beschädigte Angaben: behalten, was bis dahin lesbar war
    return felder


def gueltiges_gps(breite: float, laenge: float) -> tuple[float, float] | None:
    """Kameras ohne Empfang schreiben 0/0; das ist kein Ort."""
    if abs(breite) > 90 or abs(laenge) > 180 or (abs(breite) < 0.001 and abs(laenge) < 0.001):
        return None
    return breite, laenge


def lies_foto(datei: Path) -> tuple[datetime | None, tuple | None]:
    felder = lies_exif(datei)
    zeitpunkt = gps = None
    versatz = felder.get(("exif", 0x9011))  # OffsetTimeOriginal, z. B. "+08:00"
    if versatz:  # ohne Zeitzone ist die Aufnahmezeit nicht eindeutig; dann gilt das Dateidatum
        try:
            zeitpunkt = datetime.strptime(f"{felder['exif', 0x9003]} {versatz}",
                                          "%Y:%m:%d %H:%M:%S %z").astimezone(timezone.utc)
        except (KeyError, ValueError):
            pass
    try:
        breite, laenge = (sum(w / t for w, t in zip(felder["gps", nr], (1, 60, 3600)))
                          for nr in (2, 4))
        gps = gueltiges_gps(-breite if felder["gps", 1] == "S" else breite,
                            -laenge if felder["gps", 3] == "W" else laenge)
    except (KeyError, TypeError):
        pass
    return zeitpunkt, gps


def lies_video(ffprobe: str, datei: Path) -> tuple[datetime | None, tuple | None, float]:
    ausgabe = json.loads(s2.starte([ffprobe, "-v", "error", "-show_entries",
                                    "format=duration:format_tags", "-of", "json", str(datei)]))
    angaben = ausgabe.get("format", {})
    felder = {k.lower(): v for k, v in angaben.get("tags", {}).items()}
    zeitpunkt = gps = None
    try:
        zeitpunkt = datetime.fromisoformat(felder["creation_time"].replace("Z", "+00:00"))
        if zeitpunkt.year < 2000:  # nicht gestellte Uhr (1904 oder 1970)
            zeitpunkt = None
    except (KeyError, ValueError):
        pass
    for name, wert in felder.items():
        treffer = re.match(r"([+-]\d+(?:\.\d+)?)([+-]\d+(?:\.\d+)?)", wert)
        if "location" in name and treffer:
            gps = gueltiges_gps(float(treffer[1]), float(treffer[2]))
            break
    return zeitpunkt, gps, float(angaben.get("duration", 0))


class Ortsliste:
    """Nächster Ort zu einer Koordinate, ganz ohne Internet."""

    def __init__(self):
        datei = Path(__file__).resolve().with_name(ORTSLISTE)
        if not datei.exists():
            raise Abbruch(f"{ORTSLISTE} fehlt. Die Datei muss im selben Ordner liegen: {datei.parent}")
        with gzip.open(datei, "rt", encoding="utf-8", newline="") as f:
            self.orte = [(float(b), float(l), name, land) for b, l, name, land in csv.reader(f)]
        self.bekannt = {}

    def suche(self, gps: tuple[float, float]) -> str:
        breite, laenge = schluessel = (round(gps[0], 2), round(gps[1], 2))
        if schluessel not in self.bekannt:
            stauchung = math.cos(math.radians(breite))

            def abstand(ort) -> float:  # in Kilometern, genau genug für den nächsten Ort
                dl = (ort[1] - laenge + 180) % 360 - 180
                return 111.2 * math.hypot(ort[0] - breite, dl * stauchung)

            ort = min(self.orte, key=abstand)
            km = abstand(ort)
            self.bekannt[schluessel] = f"{ort[2]} ({ort[3]})" + (f", {km:.0f} km" if km >= 10 else "")
        return self.bekannt[schluessel]


def lies_aufnahmen(basis: Path, ffprobe: str) -> list[dict]:
    """Alle Originale im Quellordner, zeitlich geordnet, mit Zeit, GPS-Ort und Motiv."""
    dateien = [p for p in basis.iterdir() if p.is_file() and ".tmp." not in p.name
               and p.suffix.lower() in s2.ENDUNGEN | FOTOS]
    if not dateien:
        raise Abbruch(f"Keine Videos oder JPG-Fotos in: {basis}")

    motive = {}
    for kennung, b in sorted(s2.lade_speicher(basis / s2.SPEICHERDATEI)["bewertungen"].items()):
        stamm = re.sub(r"_part[12]$", "", Path(kennung.split("|")[0]).stem, flags=re.I).lower()
        text = " ".join(str(b.get("motiv", "")).split())
        if text and text not in motive.setdefault(stamm, []):
            motive[stamm].append(text)

    def lies(datei: Path) -> dict:
        dauer, foto = 0.0, datei.suffix.lower() in FOTOS
        try:
            if foto:
                zeitpunkt, gps = lies_foto(datei)
            else:
                zeitpunkt, gps, dauer = lies_video(ffprobe, datei)
        except (ClipFehler, ValueError) as e:
            print(f"Hinweis: {datei.name} ist nicht lesbar und wird übersprungen ({e}).")
            return {}
        if zeitpunkt is None:
            zeitpunkt = datetime.fromtimestamp(datei.stat().st_mtime, timezone.utc)
        return {"datei": datei, "utc": zeitpunkt, "gps": gps, "dauer": dauer,
                "motiv": "" if foto else " / ".join(motive.get(datei.stem.lower(), []))}

    with ThreadPoolExecutor(8) as pool:
        aufnahmen = [a for a in pool.map(lies, dateien) if a]
    if not aufnahmen:
        raise Abbruch("Keine einzige Aufnahme ist lesbar.")
    liste = Ortsliste() if any(a["gps"] for a in aufnahmen) else None
    for a in aufnahmen:
        a["gps_ort"] = liste.suche(a["gps"]) if a["gps"] else ""
    return sorted(aufnahmen, key=lambda a: (a["utc"], a["datei"].name.lower()))


# --------------------------------------------------------------------------
# Stationen bestimmen
# --------------------------------------------------------------------------

def waehle_bilder(aufnahmen: list[dict], hoechstens: int) -> list[int]:
    """Nummern (ab 0) der Aufnahmen, die Gemini als Bild sieht: aus jeder Gruppe mindestens eine."""
    gruppen, davor = [], None
    for nr, a in enumerate(aufnahmen):
        if davor is None or (a["utc"] - davor).total_seconds() > SZENENPAUSE:
            gruppen.append([])
        gruppen[-1].append(nr)
        davor = a["utc"]
    if len(gruppen) > hoechstens:  # sehr lange Reise: gleichmäßig verteilen
        gruppen = [gruppen[i * len(gruppen) // hoechstens] for i in range(hoechstens)]
    anzahl = [1] * len(gruppen)
    for _ in range(min(hoechstens, sum(map(len, gruppen))) - len(gruppen)):
        # Das nächste Bild bekommt die Gruppe mit den meisten Aufnahmen pro Bild
        i = max((i for i, g in enumerate(gruppen) if anzahl[i] < len(g)),
                key=lambda i: len(gruppen[i]) / anzahl[i])
        anzahl[i] += 1
    return [g[(2 * k + 1) * len(g) // (2 * n)] for g, n in zip(gruppen, anzahl) for k in range(n)]


def standbild(ffmpeg: str, aufnahme: dict, ziel: Path) -> bytes | None:
    """Kleines JPG aus der Mitte der Aufnahme, ohne Metadaten (also auch ohne GPS)."""
    # Bei Fotos darf kein -ss stehen: ffmpeg liefert sonst gar kein Bild
    mitte = ["-ss", f"{aufnahme['dauer'] / 2:.3f}"] if aufnahme["dauer"] else []
    try:
        s2.starte([ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                   *mitte, "-i", str(aufnahme["datei"]),
                   "-map", "0:v:0", "-frames:v", "1", "-map_metadata", "-1",
                   "-vf", "scale='min(960,iw)':'min(960,ih)'"
                          ":force_original_aspect_ratio=decrease:force_divisible_by=2",
                   "-q:v", "5", str(ziel)])
        return ziel.read_bytes()
    except (ClipFehler, OSError):
        return None  # ein fehlendes Bild ist kein Grund, die Route nicht zu bestimmen
    finally:
        ziel.unlink(missing_ok=True)


def pruefe_stationen(daten: dict, anzahl: int) -> list[dict]:
    """Prüft Geminis Antwort. Lücken werden zu Stationen ohne Ort, statt verloren zu gehen."""
    stationen, naechste = [], 1

    def luecke(bis: int, abstand: float) -> None:
        if naechste <= bis:
            stationen.append({"von_nr": naechste, "bis_nr": bis, "utc_abstand": abstand,
                              "land": "", "stadt": "", "ort": "unbekannt",
                              "sicherheit": "unsicher", "beleg": "von Gemini ausgelassen"})

    try:
        for roh in sorted(daten["stationen"], key=lambda s: int(s["von_nr"])):
            s = {feld: roh[feld] for feld in SCHEMA["properties"]["stationen"]["items"]["required"]}
            s["von_nr"] = max(naechste, int(s["von_nr"]))
            s["bis_nr"] = min(anzahl, int(s["bis_nr"]))
            s["utc_abstand"] = float(s["utc_abstand"])
            if not -12 <= s["utc_abstand"] <= 14 or s["sicherheit"] not in SICHERHEIT:
                raise ValueError
            for feld in ("land", "stadt", "ort", "beleg"):
                s[feld] = " ".join(str(s[feld]).split())
            if s["von_nr"] > s["bis_nr"]:
                continue  # ganz von einer früheren Station überdeckt
            luecke(s["von_nr"] - 1, s["utc_abstand"])
            stationen.append(s)
            naechste = s["bis_nr"] + 1
        if not stationen:
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise ClipFehler("Gemini hat keine gültige Route geliefert") from None
    luecke(anzahl, stationen[-1]["utc_abstand"])
    return stationen


def frage_route(gemini, ffmpeg: str, aufnahmen: list[dict], text: str) -> list[dict]:
    nummern = waehle_bilder(aufnahmen, MAX_BILDER)
    inhalt = [{"type": "text", "text": text}]
    with tempfile.TemporaryDirectory(prefix="travelvideo_") as tmp, ThreadPoolExecutor(4) as pool:
        bilder = pool.map(lambda nr: standbild(ffmpeg, aufnahmen[nr], Path(tmp) / f"{nr}.jpg"),
                          nummern)
        for nr, bild in zip(nummern, bilder):
            if bild:
                inhalt += [{"type": "text", "text": f"Aufnahme {nr + 1}:"},
                           {"type": "image", "mime_type": "image/jpeg", "resolution": "low",
                            "data": base64.b64encode(bild).decode()}]
    return pruefe_stationen(gemini.frage(inhalt, SCHEMA, "medium"), len(aufnahmen))


# --------------------------------------------------------------------------
# Ergebnis
# --------------------------------------------------------------------------

def ergaenze_zeiten(stationen: list[dict], aufnahmen: list[dict]) -> list[dict]:
    """Rechnet in Ortszeit um und trennt Stationen, die über Mitternacht gehen, nach Tagen."""
    fertig = []
    for s in stationen:
        zone = timezone(timedelta(hours=s["utc_abstand"]))
        tage = {}
        for a in aufnahmen[s["von_nr"] - 1:s["bis_nr"]]:
            a["ortszeit"] = a["utc"].astimezone(zone)
            tage.setdefault(a["ortszeit"].date(), []).append(a)
        for tag, teil in tage.items():
            fertig.append({
                "tag": tag.isoformat(),
                "von": teil[0]["ortszeit"].isoformat(timespec="seconds"),
                "bis": teil[-1]["ortszeit"].isoformat(timespec="seconds"),
                **{k: s[k] for k in ("utc_abstand", "land", "stadt", "ort", "sicherheit", "beleg")},
                "gps_orte": sorted({a["gps_ort"] for a in teil if a["gps_ort"]}),
                "dateien": [a["datei"].name for a in teil]})
    return fertig


def zeige_route(route: list[dict]) -> None:
    davor = None
    for s in route:
        tag = datetime.fromisoformat(s["tag"]).date()
        if tag != davor:
            while davor and (tag - davor).days > 1:
                davor += timedelta(days=1)
                print(f"\n{WOCHENTAGE[davor.weekday()]} {davor:%d.%m.%Y}: keine Aufnahmen")
            print(f"\n{WOCHENTAGE[tag.weekday()]} {tag:%d.%m.%Y}")
            davor = tag
        frage = "" if s["sicherheit"] == "sicher" else f" ({s['sicherheit']})"
        ort = ", ".join(t for t in (s["stadt"], s["ort"]) if t)
        print(f"  {s['von'][11:16]} bis {s['bis'][11:16]}  {ort}{frage}")


def schreibe_tabelle(datei: Path, route: list[dict]) -> None:
    zeilen = [["Tag", "Von", "Bis", "Land", "Stadt", "Ort", "Sicherheit", "Beleg", "GPS",
               "Zeitzone", "Aufnahmen", "Erste Datei"]]
    for s in route:
        tag = datetime.fromisoformat(s["tag"])
        zeilen.append([f"{WOCHENTAGE[tag.weekday()]} {tag:%d.%m.%Y}", s["von"][11:16], s["bis"][11:16],
                       s["land"], s["stadt"], s["ort"], s["sicherheit"], s["beleg"],
                       "; ".join(s["gps_orte"]), f"UTC{s['von'][19:]}", len(s["dateien"]),
                       s["dateien"][0]])
    s2.schreibe_xlsx(datei, zeilen, [15, 7, 7, 14, 20, 45, 15, 60, 30, 11, 11, 24])


def verarbeite(basis: Path, args, ffmpeg: str, ffprobe: str) -> int:
    print("Lese Aufnahmezeiten und GPS ...", flush=True)
    aufnahmen = lies_aufnahmen(basis, ffprobe)
    mit_gps = sum(bool(a["gps"]) for a in aufnahmen)
    print(f"{len(aufnahmen)} Aufnahmen, davon mit GPS: {mit_gps}")
    if not any(a["motiv"] for a in aufnahmen):
        print("Hinweis: Es gibt noch keine Motive von 02_select. Die Orte werden damit genauer.")

    text = AUFTRAG
    if args.hinweis:
        text += f"\nHinweis des Reisenden: {' '.join(args.hinweis.split())}\n"
    text += "\n" + "\n".join(f"{nr} | {a['utc']:%d.%m.%Y %H:%M} | {a['gps_ort']} | {a['motiv']}"
                             for nr, a in enumerate(aufnahmen, 1))
    namen = "\n".join(a["datei"].name for a in aufnahmen)
    pruefsumme = hashlib.sha256(f"{args.modell}\n{text}\n{namen}".encode()).hexdigest()

    speicherdatei = basis / SPEICHERDATEI
    try:
        route = json.loads(speicherdatei.read_text(encoding="utf-8"))
        aktuell = route["pruefsumme"] == pruefsumme and not args.neu
    except (OSError, ValueError, KeyError, TypeError):
        aktuell = False

    gemini = None
    if aktuell:
        print("Die Route ist schon bestimmt, es wird nichts gesendet.")
    else:
        schluessel = os.environ.get(s2.SCHLUESSEL_NAME, "").strip()
        if not schluessel:
            raise Abbruch(f"Die Umgebungsvariable {s2.SCHLUESSEL_NAME} ist nicht gesetzt.\n"
                          "Falls du sie gerade erst angelegt hast: Terminal schließen und "
                          "neu öffnen.")
        bilder = min(MAX_BILDER, len(aufnahmen))
        print(f"Modell: {args.modell}. Geschätzte Kosten: "
              f"{s2.kostentext(args.modell, len(text) / 3 + bilder * TOKEN_PRO_BILD, 12_000)}")
        if not args.ja:
            print(f"Aufnahmezeiten, Motive und höchstens {bilder} kleine Standbilder werden an Google "
                  "gesendet,\nbei Aufnahmen mit GPS auch der Name des nächsten Ortes, aber keine "
                  "Koordinaten.")
            if input("Starten? [J/n]: ").strip().lower() not in ("", "j", "ja"):
                print("Nichts gesendet.")
                return 0
        print("Bestimme die Route ...", flush=True)
        gemini = s2.Gemini(schluessel, args.modell)
        try:
            stationen = frage_route(gemini, ffmpeg, aufnahmen, text)
        except Exception as e:
            raise Abbruch(f"Die Route konnte nicht bestimmt werden: {s2.deute_fehler(e)}") from None
        route = {"pruefsumme": pruefsumme, "modell": args.modell,
                 "stationen": ergaenze_zeiten(stationen, aufnahmen)}
        s2.speichere(speicherdatei, route)

    try:
        schreibe_tabelle(basis / TABELLE, route["stationen"])
    except PermissionError:
        print(f"Hinweis: {TABELLE} ist noch geöffnet und wurde nicht aktualisiert.")
    zeige_route(route["stationen"])
    offen = sum(s["sicherheit"] != "sicher" for s in route["stationen"])
    print(f"\n{len(route['stationen'])} Stationen, davon nicht sicher: {offen}")
    if gemini:
        print(f"Kosten dieses Laufs: {gemini.kosten()}")
    if offen:
        print('Stimmt etwas nicht? Neu starten mit --hinweis "...", z. B. dem richtigen Ort.')
    print(f"Übersicht: {basis / TABELLE}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Ermittelt die Reiseroute aus den Aufnahmen im Quellordner.")
    parser.add_argument("quellordner", nargs="?", help='z. B. "E:\\Videoquelle"')
    parser.add_argument("--hinweis", default="",
                        help="was du über die Reise weißt, z. B. Orte oder Korrekturen")
    parser.add_argument("--modell", default=s2.STANDARDMODELL,
                        help=f"Standard: {s2.STANDARDMODELL}, günstiger: gemini-3.5-flash-lite")
    parser.add_argument("--neu", action="store_true",
                        help="gespeicherte Route ignorieren (kostet erneut)")
    parser.add_argument("--ja", action="store_true", help="ohne Rückfrage starten")
    args = parser.parse_args()

    ffmpeg, ffprobe = s2.finde_programm("ffmpeg"), s2.finde_programm("ffprobe")
    if not ffmpeg or not ffprobe:
        raise Abbruch("ffmpeg oder ffprobe nicht gefunden.\n"
                      "So installierst du beide: Terminal öffnen und eingeben:\n"
                      "    winget install Gyan.FFmpeg\n"
                      "Danach dieses Programm in einem neuen Fenster starten.")

    eingabe = args.quellordner
    if not eingabe:
        if s2.STANDARDORDNER.is_dir():
            eingabe = (input(f"Quellordner [Enter = {s2.STANDARDORDNER}]: ").strip()
                       or str(s2.STANDARDORDNER))
        else:
            eingabe = input("Quellordner mit den Rohdaten: ")
    # Windows übergibt bei "E:\Ordner\" ein überzähliges Anführungszeichen
    eingabe = eingabe.strip().strip('"').strip()
    if not eingabe or not Path(eingabe).is_dir():
        raise Abbruch(f"Ordner nicht gefunden: {eingabe or '(keine Eingabe)'}")
    return verarbeite(Path(eingabe).resolve(), args, ffmpeg, ffprobe)


if __name__ == "__main__":
    for ausgabe in (sys.stdout, sys.stderr):
        ausgabe.reconfigure(errors="replace")  # Sonderzeichen in Namen: kein Absturz
    try:
        code = main()
    except (Abbruch, OSError) as e:
        print(f"\nFEHLER: {e}")
        code = 2
    except (KeyboardInterrupt, EOFError):
        print("\nAbgebrochen.")
        code = 130
    sys.exit(code)

#!/usr/bin/env python3
"""
06_titel.py - Baut eine durchsichtige Titelspur in Filmlänge: Haupttitel, Orte, Datum, Schluss.

Liest "Titelspur/Titel.txt" im Quellordner und schreibt daneben "Titelspur.mov" (PNG mit
Alphakanal). Die Datei ist bildgenau so lang wie alle Clips aus "Szenen_Zuschnitt" zusammen
und gehört in PowerDirector bei 0:00 auf eine eigene Videospur über dem Film.

Ein Ort steht in Titel.txt mit dem Zeitraum, in dem er zu sehen ist. Das Programm blendet ihn
darin wenige Sekunden ein, und zwar dort, wo der Kommentar schweigt (Kommentar_Zeiten.xlsx).

Fehlt Titel.txt, entsteht sie als Vorschlag aus Route.json von 04_route.py (nur sichere Orte).

Aufruf:
  python 06_titel.py "E:\\Videoquelle"

Voraussetzungen: ffmpeg/ffprobe und "pip install pillow". 05_kommentar.py, stimmprobe.py,
02_select.py und EBGaramond-SemiBold.ttf müssen im selben Ordner liegen.
"""

from __future__ import annotations

import argparse
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path
from xml.etree import ElementTree

from PIL import Image, ImageDraw, ImageFilter, ImageFont


def lade_kommentar():
    """05_kommentar.py liefert Zeitformat, Clipsuche und ffmpeg; der Name beginnt mit einer Ziffer."""
    pfad = Path(__file__).resolve().parent / "05_kommentar.py"
    spec = importlib.util.spec_from_file_location("kommentar", pfad)
    modul = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(pfad.parent))
    spec.loader.exec_module(modul)
    return modul


k5 = lade_kommentar()
s2 = k5.s2
Abbruch = s2.Abbruch

ORDNER = "Titelspur"
TEXTDATEI = "Titel.txt"
AUSGABE = "Titelspur.mov"
SCHRIFT = Path(__file__).resolve().parent / "EBGaramond-SemiBold.ttf"
RATE = "30000/1001"
DAUER = 5.0         # so lange steht ein Ort höchstens
MIN_DAUER = 2.5     # kürzer wird kein Ort gezeigt
ABSTAND = 0.3       # Ruhe vor und nach einem gesprochenen Satz
BLENDE = 0.5        # Ein- und Ausblenden eines Ortes, bei Titeln doppelt so lang
WEISS = (255, 253, 247)
ROT = (201, 58, 42)
MONATE = ("Januar Februar März April Mai Juni Juli August September Oktober November "
          "Dezember").split()
KOPF = """# Titelspur zum Film. Text ändern, speichern, 06_titel neu starten.
# Orte:  von | bis | Datum | Ort        Zeitraum, in dem der Ort im Film zu sehen ist.
#        Ohne Ort erscheint nur das Datum. Das Programm wählt darin einen Moment ohne Kommentar.
# Titel: von | bis | Titel | grosse Zeile | kleine Zeile        steht in der Bildmitte.
# Bildhöhe: 1080 oder 2160 (für einen Film in 4K; die Datei wird etwa viermal so gross)
Bildhöhe = 1080
"""


# --------------------------------------------------------------------------
# Eingaben
# --------------------------------------------------------------------------

def lies_clips(ffprobe: str, ordner: Path) -> list[dict]:
    """Alle Clips in Filmreihenfolge mit Beginn und Ende in Bildern."""
    dateien = sorted(d for d in ordner.glob("*") if d.suffix.lower() in s2.ENDUNGEN) \
        if ordner.is_dir() else []
    if not dateien:
        raise Abbruch(f"Keine Clips in {ordner}. Zuerst 03_trim laufen lassen.")

    def lies(datei: Path) -> tuple[str, int, float]:
        strom = json.loads(s2.starte([
            ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries",
            "stream=r_frame_rate,nb_frames,duration", "-of", "json",
            str(datei)]))["streams"][0]
        bilder, rate = int(strom["nb_frames"]), strom["r_frame_rate"]
        dauer = float(strom.get("duration") or s2.lies_dauer(ffprobe, datei))
        if abs(bruch(rate) * dauer - bilder) > 1.5:
            rate = ""  # variable Bildrate (Smartphone): Bilder zählen hilft hier nicht
        return rate, bilder, dauer

    with ThreadPoolExecutor(8) as pool:
        werte = list(pool.map(lies, dateien))
    raten = {r for r, _, _ in werte}
    clips, stelle, sekunden = [], 0, 0.0
    if len(raten) == 1 and "" not in raten:
        for datei, (rate, bilder, _) in zip(dateien, werte):
            clips.append({"datei": datei, "rate": rate, "von": stelle, "bis": stelle + bilder})
            stelle += bilder
        return clips
    # Verschiedene oder variable Bildraten: Die Titelspur läuft mit fester Rate, gezählt wird
    # nach der Zeit. So summieren sich die Rundungen nicht auf.
    print("Hinweis: Die Clips haben verschiedene oder variable Bildraten. Die Titelspur "
          "richtet sich nach der Laufzeit.")
    for datei, (_, _, dauer) in zip(dateien, werte):
        sekunden += dauer
        bis = round(sekunden * bruch(RATE))
        clips.append({"datei": datei, "rate": RATE, "von": stelle, "bis": bis})
        stelle = bis
    return clips


def bruch(rate: str) -> float:
    zaehler, nenner = map(int, rate.split("/"))
    return zaehler / nenner if nenner else 0.0


def lies_datum(text: str) -> str:
    if not text:
        return ""
    t, m, j = map(int, text.split("."))
    return schreibe_datum(date(j, m, t))


def schreibe_datum(d: date) -> str:
    return f"{d.day}. {MONATE[d.month - 1]} {d.year}"


def lies_titel(datei: Path) -> tuple[int, list[dict]]:
    hoehe, eintraege = 1080, []
    for nr, zeile in enumerate(datei.read_text("utf-8-sig").splitlines(), 1):
        if not zeile.strip() or zeile.lstrip().startswith("#"):
            continue
        try:
            if treffer := re.fullmatch(r"\s*Bildhöhe\s*=\s*(\d+)\s*", zeile):
                hoehe = int(treffer[1])
                if hoehe not in (1080, 2160):
                    raise ValueError
                continue
            von, bis, art, *rest = [t.strip() for t in zeile.split("|")]
            e = {"von": k5.lies_zeit(von), "bis": k5.lies_zeit(bis)}
            if e["bis"] <= e["von"]:
                raise ValueError
            if art == "Titel":
                e.update(gross=rest[0], klein=rest[1] if len(rest) > 1 else "")
            else:
                e.update(datum=lies_datum(art), ort=rest[0] if rest else "")
        except (ValueError, IndexError):
            raise Abbruch(f"{datei.name}, Zeile {nr} ist unverständlich: {zeile.strip()[:80]}\n"
                          "Beispiele: 1:19.2 | 1:44.2 | 5.10.2019 | Tiananmen-Platz, Peking\n"
                          "           0:00.5 | 0:07.3 | Titel | Von Peking nach Singapur | "
                          "Oktober 2019") from None
        eintraege.append(e)
    if not eintraege:
        raise Abbruch(f"In {datei} steht kein Titel.")
    return hoehe, sorted(eintraege, key=lambda e: e["von"])


def lies_sprechzeiten(datei: Path) -> list[tuple[float, float]]:
    """Beginn und Ende aller gesprochenen Sätze, aus der Tabelle von 05_kommentar.py."""
    if not datei.exists():
        print(f"Hinweis: {datei.name} fehlt, die Orte weichen dem Kommentar nicht aus.")
        return []
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    with zipfile.ZipFile(datei) as z:
        texte = []
        if "xl/sharedStrings.xml" in z.namelist():  # so speichert LibreOffice
            texte = ["".join(t.text or "" for t in si.iter(f"{ns}t"))
                     for si in ElementTree.fromstring(z.read("xl/sharedStrings.xml"))]
        blatt = ElementTree.fromstring(z.read("xl/worksheets/sheet1.xml"))
    saetze = []
    for zeile in list(blatt.iter(f"{ns}row"))[1:]:
        werte = []
        for zelle in list(zeile)[:2]:
            wert = "".join(t.text or "" for t in zelle.iter() if t.tag in (f"{ns}t", f"{ns}v"))
            werte.append(texte[int(wert)] if zelle.get("t") == "s" else wert)
        try:
            beginn = k5.lies_zeit(werte[0])
            saetze.append((beginn, beginn + float(werte[1])))
        except (ValueError, IndexError):
            raise Abbruch(f"{datei.name} ist nicht lesbar. 05_kommentar neu starten, "
                          "dann wird sie neu geschrieben.") from None
    return saetze


def finde_abschnitte(route: Path, clips: list[dict]) -> list[list]:
    """Ordnet die Clips den Stationen der Route zu: [Station, erstes Bild, letztes Bild]."""
    stationen = json.loads(route.read_text("utf-8"))["stationen"]
    zu_station = {Path(name).stem: s for s in stationen for name in s["dateien"]}

    abschnitte = []
    for c in clips:
        stamm = re.sub(r"(_part\d+)?(_(Foto|Selfie))?$", "", c["datei"].stem, count=1)  # von 01 und 09
        s = zu_station.get(stamm) or next(
            (s for name, s in zu_station.items() if stamm.endswith("_" + name)), None)
        if not s:
            continue
        if abschnitte and abschnitte[-1][0] is s and abschnitte[-1][2] == c["von"]:
            abschnitte[-1][2] = c["bis"]
        else:
            abschnitte.append([s, c["von"], c["bis"]])
    if not abschnitte:
        raise Abbruch(f"{route.name} passt nicht zu den Clips. 04_route neu laufen lassen.")
    return abschnitte


def ortsname(s: dict) -> str:
    """Ort und Stadt; bei wahrscheinlichen Stationen nur die Stadt, bei unsicheren nichts."""
    if s["sicherheit"] == "sicher":
        return ", ".join(dict.fromkeys(t for t in (s["ort"], s["stadt"]) if t))
    return s["stadt"] if s["sicherheit"] == "wahrscheinlich" else ""


def entwurf(route: Path, clips: list[dict], bildrate: float, titel: str = "",
            untertitel: str = "") -> str:
    """Schlägt Titel.txt aus der Route vor: ein Eintrag pro Station, unsichere nur mit Datum."""
    if not route.exists():
        raise Abbruch(f"Weder {TEXTDATEI} noch {route.name} gefunden. Zuerst 04_route laufen lassen.")
    abschnitte = finde_abschnitte(route, clips)

    def zeit(bild: int) -> str:
        return k5.zeige_zeit(bild / bildrate)

    ende = clips[-1]["bis"]
    staedte = [s["stadt"] or s["land"] or s["ort"] for s, _, _ in abschnitte]
    tage = [datetime.fromisoformat(s["von"]).date() for s, _, _ in abschnitte]
    gross = staedte[0] if staedte[0] == staedte[-1] else f"{staedte[0]} – {staedte[-1]}"
    titel = " ".join(titel.replace("|", " ").split()) or gross
    untertitel = (" ".join(untertitel.replace("|", " ").split())
                  or f"{MONATE[tage[0].month - 1]} {tage[0].year}")
    zeilen = [f"0:00.5 | {k5.zeige_zeit(min(7.0, ende / bildrate / 3))} | Titel | {titel} | "
              f"{untertitel}"]
    letzter = letzter_ort = None
    for (s, von, bis), tag in zip(abschnitte, tage):
        ort = ortsname(s).replace("|", " ")
        if tag == letzter and ort in ("", letzter_ort):
            continue
        letzter, letzter_ort = tag, ort
        zeilen.append(f"{zeit(von)} | {zeit(bis)} | {tag.day}.{tag.month}.{tag.year} | {ort}")
    zeilen.append(f"{zeit(max(0, ende - round(6 * bildrate)))} | {zeit(ende)} | Titel | Ende | "
                  f"{schreibe_datum(tage[0])} – {schreibe_datum(tage[-1])}")
    return KOPF + "\n".join(zeilen) + "\n"


# --------------------------------------------------------------------------
# Zeitplan
# --------------------------------------------------------------------------

def plane(eintraege: list[dict], saetze: list[tuple[float, float]],
          laenge: float) -> tuple[list[dict], list[dict]]:
    """Setzt jedem Eintrag "start" und "ende"; liefert gezeigte und ausgelassene Einträge."""
    titel = [e for e in eintraege if "gross" in e]
    if titel and max(e["von"] for e in eintraege) >= laenge:
        raise Abbruch("Ein Eintrag beginnt erst nach dem Filmende. Passt Titel.txt zu diesen Clips?")
    for e in titel:
        e.update(start=e["von"], ende=min(e["bis"], laenge))
    belegt = [(a - ABSTAND, b + ABSTAND) for a, b in saetze] + [(e["start"], e["ende"]) for e in titel]
    gezeigt, ausgelassen = list(titel), []
    for e in eintraege:
        if "gross" in e:
            continue
        # Freie Lücken im Zeitraum; die erste, die lang genug ist, sonst die längste
        luecken, frei = [], e["von"] + ABSTAND
        ende = min(e["bis"], laenge)
        for a, b in sorted(belegt):
            if b <= frei:
                continue
            if a >= ende:
                break
            luecken.append((frei, a))
            frei = b
        luecken.append((frei, ende))
        beste = next((l for l in luecken if l[1] - l[0] >= DAUER - 1), None) \
            or max(luecken, key=lambda l: l[1] - l[0])
        if beste[1] - beste[0] < MIN_DAUER - 0.01:
            ausgelassen.append(e)
            continue
        e.update(start=beste[0], ende=min(beste[1], beste[0] + DAUER))
        belegt.append((e["start"], e["ende"]))
        gezeigt.append(e)
    gezeigt.sort(key=lambda e: e["start"])
    for a, b in zip(gezeigt, gezeigt[1:]):
        if b["start"] < a["ende"] - 1e-6:
            raise Abbruch(f"Zwei Titel überschneiden sich bei {k5.zeige_zeit(b['start'])}.")
    return gezeigt, ausgelassen


# --------------------------------------------------------------------------
# Bilder
# --------------------------------------------------------------------------

def zeichne(e: dict, hoehe: int) -> Image.Image:
    """Ein vollständiger Titel auf durchsichtigem Grund."""
    breite, m = hoehe * 16 // 9, hoehe / 1080
    text = Image.new("RGBA", (breite, hoehe), WEISS + (0,))
    d = ImageDraw.Draw(text)

    def schrift(inhalt: str, groesse: float, platz: float) -> ImageFont.FreeTypeFont:
        f = ImageFont.truetype(str(SCHRIFT), round(groesse * m))
        zu_breit = d.textlength(inhalt, font=f) / (platz * breite)
        return f if zu_breit <= 1 else ImageFont.truetype(str(SCHRIFT), int(groesse * m / zu_breit))

    def strich(y: float, laenge: float, dicke: float) -> None:
        d.rectangle([breite / 2 - laenge * m / 2, y * m, breite / 2 + laenge * m / 2,
                     (y + dicke) * m - 1], fill=ROT + (255,))

    farbe = WEISS + (255,)
    if "gross" in e:
        d.text((breite / 2, 560 * m), e["gross"], farbe, schrift(e["gross"], 124, 0.86), "ms")
        if e["klein"]:
            strich(604, 170, 6)
            d.text((breite / 2, 682 * m), e["klein"], farbe, schrift(e["klein"], 50, 0.8), "ms")
    else:
        if e["ort"]:
            strich(942, 56, 4)
            # Bis 66 % der Breite, damit rechts das Datum Platz hat
            d.text((breite / 2, 1008 * m), e["ort"], farbe, schrift(e["ort"], 54, 0.66), "ms")
        if e["datum"]:
            d.text((breite - 58 * m, 1008 * m), e["datum"], farbe, schrift(e["datum"], 29, 0.2), "rs")

    # Enger und weiter Schatten: lesbar auch vor hellem Himmel, ohne Balken im Bild
    maske = text.getchannel("A")
    bild = Image.new("RGBA", text.size, (0, 0, 0, 0))
    for radius, staerke in ((45, 2.6), (16, 1.7), (4, 1.1)):
        weich = maske.filter(ImageFilter.GaussianBlur(radius * m))
        schatten = Image.new("RGBA", text.size, (0, 0, 0, 0))
        schatten.putalpha(weich.point(lambda w, s=staerke: min(200, round(w * s))))
        bild = Image.alpha_composite(bild, schatten)
    return Image.alpha_composite(bild, text)


def als_png(bild: Image.Image, stufe: int = 6) -> bytes:
    puffer = io.BytesIO()
    bild.save(puffer, "PNG", compress_level=stufe)
    return puffer.getvalue()


def bilder_von(e: dict, hoehe: int, bilder: int, pool: ThreadPoolExecutor) -> list[bytes]:
    """Alle Bilder eines Titels; das stehende Bild wird nur einmal gepackt."""
    voll = zeichne(e, hoehe)
    blende = min(round(BLENDE * (2 if "gross" in e else 1) * 30), bilder // 3)

    def stufe(i: int) -> bytes:
        x = i / (blende + 1)
        deckung = x * x * (3 - 2 * x)  # sanfter Beginn und sanftes Ende
        bild = voll.copy()
        bild.putalpha(voll.getchannel("A").point(lambda w: round(w * deckung)))
        return als_png(bild)

    rampe = list(pool.map(stufe, range(1, blende + 1)))
    return rampe + [als_png(voll)] * (bilder - 2 * blende) + rampe[::-1]


def markiere_alpha(datei: Path) -> None:
    """
    Trägt im MOV die Farbtiefe 32 ein. ffmpeg schreibt beim Kopieren von PNG-Bildern 24, und
    Schnittprogramme schließen aus diesem Wert, dass es keinen Alphakanal gibt.
    """
    with open(datei, "r+b") as f:
        while kopf := f.read(8):
            groesse, art = int.from_bytes(kopf[:4], "big"), kopf[4:]
            anfang, laenge = f.tell(), groesse - 8
            if groesse == 1:
                laenge = int.from_bytes(f.read(8), "big") - 16
                anfang += 8
            if art == b"moov":
                inhalt = f.read(laenge)
                eintrag = inhalt.index(b"png ", inhalt.index(b"stsd"))
                f.seek(anfang + eintrag - 4 + 82)  # Feld "depth" der Bildbeschreibung
                f.write((32).to_bytes(2, "big"))
                return
            f.seek(anfang + laenge)
    raise Abbruch("Die Titelspur ist unvollständig, bitte neu starten.")


def schreibe_spur(ffmpeg: str, plan: list[dict], hoehe: int, gesamt: int, rate: str,
                  bildrate: float, ziel: Path) -> None:
    leer = als_png(Image.new("RGBA", (hoehe * 16 // 9, hoehe), (0, 0, 0, 0)), 9)
    vorlaeufig = ziel.with_name(ziel.stem + "_neu.mov")
    with ThreadPoolExecutor(min(8, os.cpu_count() or 4)) as pool, subprocess.Popen(
            [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "image2pipe", "-framerate",
             rate, "-c:v", "png", "-i", "pipe:0", "-c", "copy", "-video_track_timescale",
             rate.split("/")[0], str(vorlaeufig)], stdin=subprocess.PIPE) as p:
        try:
            stelle = 0
            for nr, e in enumerate(plan, 1):
                start = round(e["start"] * bildrate)
                bilder = min(round(e["ende"] * bildrate), gesamt) - start
                for _ in range(start - stelle):
                    p.stdin.write(leer)
                for bild in bilder_von(e, hoehe, bilder, pool):
                    p.stdin.write(bild)
                stelle = start + bilder
                name = e.get("gross") or e["ort"] or "(nur Datum)"
                print(f"[{nr}/{len(plan)}] {k5.zeige_zeit(e['start'])}  {name}", flush=True)
            for _ in range(gesamt - stelle):
                p.stdin.write(leer)
            p.stdin.close()
        except OSError:
            pass  # ffmpeg ist ausgestiegen und hat den Grund schon gemeldet
        if p.wait():
            raise Abbruch("ffmpeg konnte die Titelspur nicht schreiben. Ist die Festplatte voll?")
    markiere_alpha(vorlaeufig)
    try:
        vorlaeufig.replace(ziel)
    except PermissionError:
        raise Abbruch(f"{ziel.name} ist gerade geöffnet. PowerDirector schließen und neu "
                      "starten.") from None


def verarbeite(basis: Path, args, ffmpeg: str, ffprobe: str) -> int:
    clips = lies_clips(ffprobe, basis / k5.EINGANG)
    rate, gesamt = clips[0]["rate"], clips[-1]["bis"]
    bildrate = bruch(rate)
    print(f"Film:  {len(clips)} Clips, {k5.zeige_zeit(gesamt / bildrate)} min, {gesamt} Bilder")

    ordner = basis / ORDNER
    datei = Path(args.text) if args.text else ordner / TEXTDATEI
    ordner.mkdir(exist_ok=True)
    if args.text and not datei.is_file():
        raise Abbruch(f"Textdatei nicht gefunden: {datei}")
    if not datei.exists():
        datei.write_text(entwurf(basis / "Route.json", clips, bildrate), "utf-8-sig")
        print(f"{TEXTDATEI} aus der Route vorgeschlagen. Der Text lässt sich dort ändern.")
    print(f"Text:  {datei}")
    hoehe, eintraege = lies_titel(datei)
    plan, ausgelassen = plane(eintraege, lies_sprechzeiten(basis / k5.TABELLE), gesamt / bildrate)
    schreibe_spur(ffmpeg, plan, hoehe, gesamt, rate, bildrate, ordner / AUSGABE)

    print(f"\nFertig: {ordner / AUSGABE}")
    for e in ausgelassen:
        print(f"  {k5.zeige_zeit(e['von'])}  weggelassen, neben Kommentar und Titeln ist kein Platz: "
              f"{e['ort'] or e['datum']}")
    print("In PowerDirector die Datei bei 0:00 auf eine eigene Videospur über dem Film legen.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Baut die durchsichtige Titelspur zum Film.")
    parser.add_argument("quellordner", nargs="?", help='z. B. "E:\\Videoquelle"')
    parser.add_argument("--text", help=f"andere Textdatei (Standard: {ORDNER}\\{TEXTDATEI})")
    parser.add_argument("--ja", action="store_true", help="ohne Rückfrage starten")
    args = parser.parse_args()

    ffmpeg, ffprobe = s2.finde_programm("ffmpeg"), s2.finde_programm("ffprobe")
    if os.name == "nt" and not (ffmpeg and ffprobe):
        print("ffmpeg ist auf diesem PC nicht zu finden. Das Programm kann es selbst holen\n"
              "(68 MB von pypi.org und npmjs.org) und legt es nur in seinen eigenen Ordner.")
        if args.ja or input("Holen? [J/n]: ").strip().lower() in ("", "j", "ja"):
            ffmpeg, ffprobe = k5.hole_ffmpeg(Path(__file__).resolve().parent)
    if not ffmpeg or not ffprobe:
        raise Abbruch("ffmpeg oder ffprobe nicht gefunden. Im Terminal eingeben:\n"
                      "    winget install Gyan.FFmpeg")
    eingabe = args.quellordner
    if not eingabe:
        standard = str(s2.STANDARDORDNER) if s2.STANDARDORDNER.is_dir() else ""
        eingabe = input(f"Quellordner [Enter = {standard}]: " if standard
                        else "Quellordner mit den Rohdaten: ").strip() or standard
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
    except (Abbruch, s2.ClipFehler, OSError) as e:
        print(f"\nFEHLER: {e}")
        code = 2
    except (KeyboardInterrupt, EOFError):
        print("\nAbgebrochen.")
        code = 130
    sys.exit(code)

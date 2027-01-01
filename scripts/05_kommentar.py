#!/usr/bin/env python3
"""
05_kommentar.py - Spricht den Kommentartext und baut daraus eine Tonspur in Filmlänge.

Liest die Textdatei "Kommentar.txt" (je Zeile: Beginn | spätestens fertig | Text), lässt jeden
Satz mit Gemini sprechen und schreibt "Kommentar.wav". Die Datei ist genau so lang wie alle Clips
aus "Szenen_Zuschnitt" zusammen und gehört in PowerDirector bei 0:00 auf eine eigene Tonspur.
Gesprochene Sätze werden gespeichert: Nach einer Änderung am Text kostet nur der neue Satz.

Aufruf:
  python 05_kommentar.py "E:\\Videoquelle"
  python 05_kommentar.py "E:\\Videoquelle" --text "E:\\Kommentar.txt" --ja

Voraussetzungen: ffmpeg/ffprobe, "pip install google-genai" und der API-Schlüssel in der
Umgebungsvariable GEMINI_API_KEY_TRAVELVIDEO. 02_select.py und stimmprobe.py müssen im selben
Ordner liegen.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import os
import re
import subprocess
import sys
import tarfile
import urllib.request
import wave
import zipfile
from array import array
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import stimmprobe

s2 = stimmprobe.s2
Abbruch = s2.Abbruch

EINGANG = "Szenen_Zuschnitt"
TEXTDATEI = "Kommentar.txt"
AUSGABE = "Kommentar.wav"
TABELLE = "Kommentar_Zeiten.xlsx"
TEILE = "Kommentar_Teile"  # die einzeln gesprochenen Sätze
RATE = 24000               # Abtastrate der Sprachausgabe
MAX_TEMPO = 1.2            # so viel schneller darf ein zu langer Satz höchstens werden
PAUSE = 0.3                # mindestens so viele Sekunden zwischen zwei Sätzen
LAUTSTAERKE = -20.0        # mittlerer Pegel jedes Satzes in dB, damit alle gleich laut sind
GLEICHZEITIG = 3
# Nur falls ffmpeg auf dem PC fehlt: Adresse und SHA-256 der Windows-Fassungen
FFMPEG_QUELLEN = {
    "ffmpeg.exe": ("https://files.pythonhosted.org/packages/d9/07/73b19acba7237928a8199c5526d9370b842bf51"
                   "db457c4cbe835d7d2b9cd/imageio_ffmpeg-0.8.2-py3-none-win_amd64.whl",
                   "c5d528e1daa9c17c71d7a600c31e1a0983ca739a20dd014159b2b7431b0b1ea7"),
    "ffprobe.exe": ("https://registry.npmjs.org/@ffprobe-installer/win32-x64/-/win32-x64-5.1.0.tgz",
                    "97992b5e3b651c7df625831fd369eecc5ec0e9532ac98921138b1c4fbc8de96e")}
STILE = {"zh": stimmprobe.STIL_ZH, "de": stimmprobe.STIL}
STIMME_DE = "Charon"
USD_PRO_SEKUNDE = 25 * 18 / 1e6  # 25 Token pro Sekunde Ton, Preis ab 2027


def hole_ffmpeg(ziel: Path) -> list[str]:
    """Lädt ffmpeg.exe und ffprobe.exe in festen, geprüften Fassungen."""
    pfade = []
    for name, (url, summe) in FFMPEG_QUELLEN.items():
        print(f"Lade {name} ...", flush=True)
        try:
            with urllib.request.urlopen(url, timeout=60) as antwort:
                daten = antwort.read()
        except OSError as e:
            raise Abbruch(f"{name} konnte nicht geladen werden: {e}") from None
        if hashlib.sha256(daten).hexdigest() != summe:
            raise Abbruch(f"{name}: Die Prüfsumme stimmt nicht, die Datei wird nicht benutzt.")
        if url.endswith(".whl"):
            with zipfile.ZipFile(io.BytesIO(daten)) as z:
                exe = z.read(next(n for n in z.namelist() if n.endswith(".exe")))
        else:
            with tarfile.open(fileobj=io.BytesIO(daten)) as z:
                exe = z.extractfile("package/ffprobe.exe").read()
        vorlaeufig = ziel / f"{name}.tmp"
        vorlaeufig.write_bytes(exe)
        vorlaeufig.replace(ziel / name)
        pfade.append(str(ziel / name))
    return pfade


def lies_zeit(text: str) -> float:
    treffer = re.fullmatch(r"(?:(\d+):)?(\d+):(\d+(?:[.,]\d+)?)", text.strip())
    if not treffer:
        raise ValueError(text)
    return int(treffer[1] or 0) * 3600 + int(treffer[2]) * 60 + float(treffer[3].replace(",", "."))


def zeige_zeit(sekunden: float) -> str:
    zehntel = round(sekunden * 10)
    return f"{zehntel // 600}:{zehntel % 600 / 10:04.1f}"


def lies_text(datei: Path) -> list[dict]:
    """Liest die Textdatei; auch Dateien, die der Windows-Editor in ANSI gespeichert hat."""
    roh = datei.read_bytes()
    try:
        inhalt = roh.decode("utf-16" if roh[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig")
    except UnicodeDecodeError:
        inhalt = roh.decode("cp1252", "replace")
    saetze = []
    for nr, zeile in enumerate(inhalt.splitlines(), 1):
        if not zeile.strip() or zeile.lstrip().startswith("#"):
            continue
        teile = [t.strip() for t in zeile.split("|", 2)]
        try:
            beginn, ende = lies_zeit(teile[0]), lies_zeit(teile[1])
            if not teile[2] or ende <= beginn:
                raise ValueError
        except (ValueError, IndexError):
            raise Abbruch(f"{datei.name}, Zeile {nr} ist unverständlich: {zeile.strip()[:80]}\n"
                          "Erwartet wird: Beginn | spätestens fertig | Text, "
                          "z. B. 1:20.0 | 1:34.0 | Text") from None
        saetze.append({"beginn": beginn, "ende": ende, "text": teile[2]})
    if not saetze:
        raise Abbruch(f"In {datei} steht kein Text.")
    return sorted(saetze, key=lambda s: s["beginn"])


def finde_text(basis: Path) -> Path:
    """Die neueste Kommentar*.txt aus Quellordner, Programmordner und Downloads."""
    hier = Path(__file__).resolve().parent
    orte = {basis, hier, *([hier.parent, hier.parent.parent] if hier.name == "programm" else []),
            Path.home() / "Downloads"}
    funde = [d for ort in orte if ort.is_dir() for d in ort.glob("Kommentar*.txt")]
    if not funde:
        raise Abbruch(f"{TEXTDATEI} nicht gefunden. Lege die Datei in den Ordner {basis}")
    return max(funde, key=lambda d: d.stat().st_mtime)


def bildlaenge(ffprobe: str, datei: Path) -> float:
    """Dauer der Bildspur. Der Ton eines Clips kann etwas kürzer oder länger sein."""
    daten = json.loads(s2.starte([ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries",
                                  "stream=duration", "-of", "json", str(datei)]))
    try:
        return float(daten["streams"][0]["duration"])
    except (KeyError, IndexError, ValueError):
        return s2.lies_dauer(ffprobe, datei)


def filmlaenge(ffprobe: str, ordner: Path) -> tuple[int, float]:
    clips = sorted(d for d in ordner.glob("*") if d.suffix.lower() in s2.ENDUNGEN) \
        if ordner.is_dir() else []
    if not clips:
        raise Abbruch(f"Keine Clips in {ordner}. Zuerst 03_trim laufen lassen.")
    with ThreadPoolExecutor(8) as pool:
        return len(clips), sum(pool.map(lambda d: bildlaenge(ffprobe, d), clips))


# --------------------------------------------------------------------------
# Ton
# --------------------------------------------------------------------------

def ffmpeg_ton(ffmpeg: str, daten: bytes, *filter: str) -> array:
    """Schickt Ton durch ffmpeg und liefert Abtastwerte (24 kHz, mono)."""
    r = subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-i", "pipe:0", *filter,
                        "-f", "s16le", "-ac", "1", "-ar", str(RATE), "pipe:1"],
                       input=daten, capture_output=True)
    if r.returncode or not r.stdout:
        raise s2.ClipFehler(f"Ton nicht lesbar: {r.stderr.decode('utf-8', 'replace')[-200:]}")
    return array("h", r.stdout)


def als_wav(ton: array) -> bytes:
    puffer = io.BytesIO()
    with wave.open(puffer, "wb") as w:
        w.setparams((1, 2, RATE, 0, "NONE", ""))
        w.writeframes(ton.tobytes())
    return puffer.getvalue()


def bereite_auf(ton: array) -> array:
    """Schneidet Stille am Anfang und Ende weg und bringt jeden Satz auf dieselbe Lautstärke."""
    block = RATE // 100
    spitzen = [max(max(b), -min(b)) for i in range(0, len(ton), block) if (b := ton[i:i + block])]
    grenze = max(spitzen, default=0) * 0.02
    laut = [i for i, s in enumerate(spitzen) if s > grenze]
    if not laut:
        raise s2.ClipFehler("die Aufnahme ist stumm")
    gesprochen = [w for i in laut for w in ton[i * block:(i + 1) * block]]
    pegel = math.sqrt(sum(w * w for w in gesprochen) / len(gesprochen))
    faktor = min(32768 * 10 ** (LAUTSTAERKE / 20) / pegel, 32768 * 0.85 / max(spitzen))
    ton = ton[max(0, laut[0] - 5) * block:(laut[-1] + 15) * block]
    return array("h", (int(w * faktor) for w in ton))


def ist_plausibel(text: str, sekunden: float) -> bool:
    """Bricht die Stimme ab oder redet sie weiter, passt die Dauer nicht zum Text."""
    return len(text) / 28 <= sekunden <= len(text) / 6 + 2


def teil_name(text: str, stimme: str, stil: str) -> str:
    schluessel = json.dumps([stimmprobe.MODELL, stimme, stil, text])
    return hashlib.sha256(schluessel.encode()).hexdigest()[:16] + ".wav"


def sprich_satz(client, ffmpeg: str, satz: dict, stimme: str, stil: str) -> None:
    """Holt einen Satz von Gemini, bei unglaubwürdiger Länge ein zweites Mal."""
    beste = None
    for _ in range(2):
        ton = ffmpeg_ton(ffmpeg, stimmprobe.sprich(client, satz["text"], stimme, stil))
        s2.melde_kosten(len(ton) / RATE * USD_PRO_SEKUNDE)
        dauer = len(bereite_auf(ton)) / RATE
        abweichung = abs(math.log(max(dauer, 0.1) * 13.5 / len(satz["text"])))
        if beste is None or abweichung < beste[0]:
            beste = abweichung, ton
        if ist_plausibel(satz["text"], dauer):
            break
    vorlaeufig = satz["datei"].with_suffix(".tmp")
    vorlaeufig.write_bytes(als_wav(beste[1]))
    vorlaeufig.replace(satz["datei"])


def sprich_alle(client, ffmpeg: str, offen: list[dict], stimme: str, stil: str) -> int:
    """Spricht alle fehlenden Sätze; liefert die Zahl der Fehler."""
    def einer(satz):
        try:
            sprich_satz(client, ffmpeg, satz, stimme, stil)
        except OSError:
            raise
        except Exception as e:
            return s2.deute_fehler(e)

    fehler = 0
    pool = ThreadPoolExecutor(GLEICHZEITIG)
    try:
        for nr, (satz, e) in enumerate(zip(offen, pool.map(einer, offen)), 1):
            if isinstance(e, Abbruch):
                raise e
            fehler += e is not None
            print(f"[{nr}/{len(offen)}] {zeige_zeit(satz['beginn'])}  "
                  + (f"FEHLER - {e}" if e else satz["text"][:60]), flush=True)
    finally:
        pool.shutdown(cancel_futures=True)
    return fehler


def baue_spur(ffmpeg: str, saetze: list[dict], laenge: float, ziel: Path) -> None:
    """Legt alle Sätze an ihre Stelle; dazwischen ist Stille."""
    spur = array("h", bytes(2 * round(laenge * RATE)))
    frei_ab = 0.0
    for satz in saetze:
        with wave.open(str(satz["datei"]), "rb") as w:
            ton = bereite_auf(array("h", w.readframes(w.getnframes())))
        hinweise = []
        dauer = len(ton) / RATE
        if not ist_plausibel(satz["text"], dauer):
            hinweise.append("bitte anhören, Länge ungewöhnlich")
        tempo = min(MAX_TEMPO, max(1.0, dauer / (satz["ende"] - satz["beginn"])))
        if tempo > 1.0:
            ton = ffmpeg_ton(ffmpeg, als_wav(ton), "-af", f"atempo={tempo:.4f}")
            dauer = len(ton) / RATE
        start = min(max(satz["beginn"], frei_ab), laenge - dauer)
        if start < frei_ab - PAUSE or start < 0:
            raise Abbruch(f"Der Satz bei {zeige_zeit(satz['beginn'])} hat keinen Platz mehr vor dem "
                          "Filmende. Bitte kürzen.")
        if start - satz["beginn"] > 0.05:
            hinweise.append(f"beginnt {s2.komma(start - satz['beginn'])} s später als geplant")
        if start + dauer > satz["ende"] + 0.1:
            hinweise.append(f"{s2.komma(start + dauer - satz['ende'])} s zu lang, Text kürzen")
        satz.update(start=start, dauer=dauer, tempo=tempo, hinweis="; ".join(hinweise))
        stelle = round(start * RATE)
        ton = ton[:len(spur) - stelle]
        spur[stelle:stelle + len(ton)] = ton
        frei_ab = start + dauer + PAUSE

    vorlaeufig = ziel.with_name(ziel.stem + "_neu.wav")
    werte = round(laenge * 48000)
    r = subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", "pipe:0", "-af",
                        f"aresample=48000,apad,atrim=end_sample={werte}", "-ac", "2",
                        "-c:a", "pcm_s16le", str(vorlaeufig)], input=als_wav(spur), capture_output=True)
    if r.returncode:
        raise Abbruch("Tonspur nicht geschrieben: " + r.stderr.decode("utf-8", "replace")[-300:])
    try:
        vorlaeufig.replace(ziel)
    except PermissionError:
        raise Abbruch(f"{ziel.name} ist gerade geöffnet. PowerDirector schließen und neu starten; "
                      "die gesprochenen Sätze sind gespeichert.") from None


def verarbeite(basis: Path, args, ffmpeg: str, ffprobe: str) -> int:
    datei = Path(args.text) if args.text else finde_text(basis)
    if not datei.is_file():
        raise Abbruch(f"Textdatei nicht gefunden: {datei}")
    saetze = lies_text(datei)
    anzahl, laenge = filmlaenge(ffprobe, basis / EINGANG)
    print(f"Text:  {datei} ({len(saetze)} Sätze)")
    print(f"Film:  {anzahl} Clips, {zeige_zeit(laenge)} min")
    if saetze[-1]["beginn"] >= laenge:
        raise Abbruch(f"Der letzte Satz beginnt bei {zeige_zeit(saetze[-1]['beginn'])}, also nach dem "
                      "Filmende. Passt der Text zu diesen Clips?")

    schluessel = os.environ.get(s2.SCHLUESSEL_NAME, "").strip()
    if not schluessel:
        raise Abbruch(f"Die Umgebungsvariable {s2.SCHLUESSEL_NAME} ist nicht gesetzt.\n"
                      "Falls du sie gerade erst angelegt hast: Fenster schließen und neu starten.")
    client = stimmprobe.neuer_client(schluessel)
    teile = basis / TEILE
    stil = STILE[args.sprache]
    # Der Merker sorgt dafür, dass bei jedem Lauf dieselbe Stimme spricht
    merker = teile / ("stimme.txt" if args.sprache == "zh" else f"stimme_{args.sprache}.txt")
    stimme = args.stimme or (merker.read_text("utf-8").strip() if merker.exists() else "")
    if not stimme and args.sprache == "de":
        stimme = STIMME_DE
    if not stimme:
        stimme = stimmprobe.schweizer_stimme(client)
        if not stimme:
            raise Abbruch("Die Schweizer Stimme ist im Katalog nicht zu finden. Später noch einmal "
                          "versuchen oder mit --stimme eine andere nennen, z. B. Charon.")
    print(f"Stimme: {stimme}")
    teile.mkdir(exist_ok=True)
    merker.write_text(stimme, "utf-8")

    for satz in saetze:
        satz["datei"] = teile / teil_name(satz["text"], stimme, stil)
    offen = [s for s in saetze if args.neu or not s["datei"].exists()]
    if offen:
        kosten = sum(len(s["text"]) for s in offen) / 13.5 * USD_PRO_SEKUNDE
        print(f"Zu sprechen: {len(offen)} Sätze, geschätzt {s2.komma(max(kosten, 0.01), 2)} USD")
        if not args.ja and input("Starten? [J/n]: ").strip().lower() not in ("", "j", "ja"):
            print("Nichts geändert.")
            return 0
        if fehler := sprich_alle(client, ffmpeg, offen, stimme, stil):
            raise Abbruch(f"{fehler} Sätze fehlen noch. Einfach neu starten: Die fertigen Sätze sind "
                          "gespeichert, nur die fehlenden werden nachgeholt.")
    else:
        print("Alle Sätze sind schon gesprochen, es kostet nichts.")

    baue_spur(ffmpeg, saetze, laenge, basis / AUSGABE)
    try:
        s2.schreibe_xlsx(basis / TABELLE, [["Beginn", "Dauer (s)", "Tempo", "Hinweis", "Text"]] + [
            [zeige_zeit(s["start"]), round(s["dauer"], 1), round(s["tempo"], 2), s["hinweis"], s["text"]]
            for s in saetze], [10, 10, 8, 45, 110])
    except PermissionError:
        print(f"Hinweis: {TABELLE} ist gerade geöffnet und bleibt unverändert.")
    print(f"\nFertig: {basis / AUSGABE}, {zeige_zeit(laenge)} min, genau so lang wie der Film.")
    auffaellig = [s for s in saetze if s["hinweis"]]
    for s in auffaellig:
        print(f"  {zeige_zeit(s['start'])}  {s['hinweis']}: {s['text'][:50]}")
    if not auffaellig:
        print("Alle Sätze passen in ihre Zeitfenster.")
    print("In PowerDirector die Datei bei 0:00 auf eine eigene Tonspur legen.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Baut die gesprochene Kommentarspur zum Film.")
    parser.add_argument("quellordner", nargs="?", help='z. B. "E:\\Videoquelle"')
    parser.add_argument("--text", help=f"Textdatei (Standard: die neueste {TEXTDATEI} im "
                                       "Quellordner, neben dem Programm oder in Downloads)")
    parser.add_argument("--stimme", help="Name oder Kennung einer anderen Gemini-Stimme")
    parser.add_argument("--sprache", choices=STILE, default="zh",
                        help="zh = Zürichdeutsch (Standard), de = Hochdeutsch")
    parser.add_argument("--neu", action="store_true", help="alles neu sprechen (kostet erneut)")
    parser.add_argument("--ja", action="store_true", help="ohne Rückfrage starten")
    args = parser.parse_args()

    ffmpeg, ffprobe = s2.finde_programm("ffmpeg"), s2.finde_programm("ffprobe")
    if os.name == "nt" and not (ffmpeg and ffprobe):
        print("ffmpeg ist auf diesem PC nicht zu finden. Das Programm kann es selbst holen\n"
              "(68 MB von pypi.org und npmjs.org) und legt es nur in seinen eigenen Ordner.")
        if args.ja or input("Holen? [J/n]: ").strip().lower() in ("", "j", "ja"):
            ffmpeg, ffprobe = hole_ffmpeg(Path(__file__).resolve().parent)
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

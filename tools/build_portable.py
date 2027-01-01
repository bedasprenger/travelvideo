#!/usr/bin/env python3
"""
Baut download/<programm>_portabel.zip: ein Skript mit einem portablen Python.

Statt einer selbst gebauten, unsignierten exe enthält das Paket das unveränderte,
von der Python Software Foundation signierte python.exe. Virenscanner kennen es,
eine mit PyInstaller gebaute exe wird dagegen gern als verdächtig gemeldet.

  python tools/build_portable.py 01_split
  python tools/build_portable.py 02_select
  python tools/build_portable.py 03_trim
  python tools/build_portable.py 04_route
  python tools/build_portable.py stimmprobe
  python tools/build_portable.py 05_kommentar
  python tools/build_portable.py 06_titel
  python tools/build_portable.py reisefilm
"""
import argparse
import hashlib
import io
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

VERSION = "3.12.10"
URL = f"https://api.nuget.org/v3-flatcontainer/python/{VERSION}/python.{VERSION}.nupkg"
SHA256 = "0eb85c2dfccccf1b17352de4c397f69194035b7d37149eacc16f1147d93de3b8"

WURZEL = Path(__file__).resolve().parents[1]
DATEIEN = ("python.exe", "python312.dll", "vcruntime140.dll", "vcruntime140_1.dll", "LICENSE.txt")
UNNOETIG = {"site-packages", "test", "idlelib", "tkinter", "turtledemo", "ensurepip", "lib2to3", "venv"}

START = r"""@echo off
chcp 65001 >nul
"%~dp0programm\python.exe" -X utf8 "%~dp0programm\@NAME@.py" %*
set CODE=%ERRORLEVEL%
echo.
pause
exit /b %CODE%
"""

# pythonw.exe öffnet kein schwarzes Fenster; die Oberfläche erscheint in Edge
START_FENSTER = r"""@echo off
if not exist "%~dp0programm\pythonw.exe" (
  echo Bitte zuerst die ganze ZIP-Datei entpacken: Rechtsklick, "Alle extrahieren".
  pause
  exit /b 1
)
start "" "%~dp0programm\pythonw.exe" -X utf8 "%~dp0programm\@NAME@.py"
"""

LIESMICH = """@TITEL@

1. Diese ZIP-Datei ganz entpacken (Rechtsklick, "Alle extrahieren").
2. "@NAME@ starten.cmd" doppelklicken.

Einmalig noetig ist ffmpeg. Im Terminal eingeben: winget install Gyan.FFmpeg
"""

TITEL = {"01_split": "01_split: Clips verlustfrei teilen",
         "02_select": "02_select: Die besten Clips mit Gemini auswaehlen",
         "03_trim": "03_trim: Ausgewaehlte Clips auf die beste Stelle zuschneiden",
         "04_route": "04_route: Reiseroute aus den Aufnahmen ermitteln",
         "05_kommentar": "05_kommentar: Kommentar sprechen und als Tonspur speichern",
         "06_titel": "06_titel: Durchsichtige Titelspur fuer den Film bauen",
         "reisefilm": "Reisefilm: Das Gesamtprogramm mit Fenster",
         "stimmprobe": "stimmprobe: Hoermuster fuer den Kommentar erzeugen"}
SCHLUESSEL = ("Der Gemini-Schluessel muss in der Umgebungsvariable "
              "GEMINI_API_KEY_TRAVELVIDEO stehen.\n")
ZUSATZ = {"02_select": SCHLUESSEL,
          "03_trim": SCHLUESSEL + "Vorher muss 02_select ganz durchgelaufen sein.\n",
          "04_route": SCHLUESSEL + "Am besten erst nach 02_select starten, dann sind die Orte "
                      "genauer.\nOrtsliste: GeoNames (geonames.org), CC BY 4.0.\n",
          "05_kommentar": SCHLUESSEL + "Den Text (Kommentar.txt) sucht das Programm im Quellordner, "
                          "neben dem Programm\nund in Downloads; die neueste Datei gilt.\n"
                          "Ergebnis: Kommentar.wav im Quellordner, genau so lang wie der Film.\n"
                          "Fehlt ffmpeg, bietet das Programm an, es selbst zu holen.\n",
          "06_titel": "Texte und Zeiten stehen in Titelspur\\Titel.txt im Quellordner.\n"
                      "Ergebnis: Titelspur.mov daneben, genau so lang wie der Film.\n"
                      "Fehlt ffmpeg, bietet das Programm an, es selbst zu holen.\n"
                      "Schrift: EB Garamond, SIL Open Font License (programm\\EBGaramond-OFL.txt).\n",
          "reisefilm": SCHLUESSEL + "Fehlt ffmpeg, holt das Programm es selbst (68 MB).\n\n"
                       "Ordner waehlen, Angaben machen, \"Film erstellen\". Alles zu einem Film liegt\n"
                       "danach in einem eigenen Unterordner. Das Fenster darf waehrend der Arbeit\n"
                       "zugehen; ein neuer Doppelklick holt es zurueck.\n"
                       "Ortsliste: GeoNames (geonames.org), CC BY 4.0.\n"
                       "Schrift: EB Garamond, SIL Open Font License (programm\\EBGaramond-OFL.txt).\n",
          "stimmprobe": SCHLUESSEL + "Die Hoermuster liegen danach im Ordner Stimmproben.\n"}
# Benutzte Dateien aus scripts/, die ins Paket gehören
WEITERE = {"03_trim": ["02_select.py"], "04_route": ["02_select.py", "orte.csv.gz"],
           "stimmprobe": ["02_select.py"], "05_kommentar": ["02_select.py", "stimmprobe.py"],
           "06_titel": ["05_kommentar.py", "stimmprobe.py", "02_select.py", "EBGaramond-SemiBold.ttf",
                        "EBGaramond-OFL.txt"],
           "reisefilm": ["oberflaeche.html", "01_split.py", "02_select.py", "03_trim.py", "04_route.py",
                         "05_kommentar.py", "06_titel.py", "07_texte.py", "08_selfies.py", "09_fotos.py",
                         "stimmprobe.py", "orte.csv.gz", "EBGaramond-SemiBold.ttf", "EBGaramond-OFL.txt"]}
PAKETLISTE = {"03_trim": "02_select", "04_route": "02_select",
              "stimmprobe": "02_select", "05_kommentar": "02_select"}  # gleiche Pakete, also dieselbe Liste


def lade_pakete(liste: Path, ziel: str) -> None:
    """Lädt die Windows-Pakete von PyPI. Versionen und Prüfsummen stehen in der Liste."""
    subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--target", ziel,
                    "--platform", "win_amd64", "--python-version", "3.12", "--implementation", "cp",
                    "--only-binary=:all:", "--no-deps", "--no-compile", "--require-hashes",
                    "-r", str(liste)], check=True)


def hauptteil() -> None:
    parser = argparse.ArgumentParser(description="Baut ein portables Windows-Paket.")
    parser.add_argument("name", choices=TITEL)
    name = parser.parse_args().name
    liste = WURZEL / "tools" / f"{PAKETLISTE.get(name, name)}_pakete.txt"
    zip_datei = WURZEL / "download" / f"{name}_portabel.zip"

    with urllib.request.urlopen(URL) as antwort:
        paket = antwort.read()
    if hashlib.sha256(paket).hexdigest() != SHA256:
        raise SystemExit("FEHLER: Prüfsumme des Python-Pakets stimmt nicht")
    quelle = zipfile.ZipFile(io.BytesIO(paket))

    bibliothek = io.BytesIO()
    with zipfile.ZipFile(bibliothek, "w", zipfile.ZIP_DEFLATED) as z:
        for datei in quelle.namelist():
            teile = datei.split("/")
            if datei.startswith("tools/Lib/") and datei.endswith(".py") and teile[2] not in UNNOETIG:
                z.writestr(datei.removeprefix("tools/Lib/"), quelle.read(datei))

    def text(vorlage: str) -> bytes:
        fertig = vorlage.replace("@NAME@", name).replace("@TITEL@", TITEL[name])
        return fertig.replace("\n", "\r\n").encode("ascii")

    zip_datei.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(zip_datei, "w", zipfile.ZIP_DEFLATED) as z:
        def lege_ab(ziel: str, inhalt: bytes) -> None:
            z.writestr(f"{name}/{ziel}", inhalt)

        lege_ab(f"{name} starten.cmd", text(START_FENSTER if name == "reisefilm" else START))
        lege_ab("LIESMICH.txt", text(LIESMICH + ZUSATZ.get(name, "")))
        for skript in (f"{name}.py", *WEITERE.get(name, [])):
            lege_ab(f"programm/{skript}", (WURZEL / "scripts" / skript).read_bytes())
        for datei in (*DATEIEN, *(["pythonw.exe"] if name == "reisefilm" else [])):
            lege_ab(f"programm/{datei}", quelle.read(f"tools/{datei}"))
        lege_ab("programm/python312.zip", bibliothek.getvalue())
        # Nur die mitgelieferte Bibliothek benutzen, kein anderes Python auf dem PC
        lege_ab("programm/python312._pth",
                b"python312.zip\r\n.\r\n" + (b"pakete\r\n" if liste.exists() else b""))
        if liste.exists():
            for datei in quelle.namelist():  # z. B. Netzwerk und Verschlüsselung, signiert
                if datei.startswith("tools/DLLs/") and datei.endswith((".pyd", ".dll")):
                    lege_ab(f"programm/{Path(datei).name}", quelle.read(datei))
            with tempfile.TemporaryDirectory() as tmp:
                lade_pakete(liste, tmp)
                for datei in sorted(Path(tmp).rglob("*")):
                    pfad = datei.relative_to(tmp)
                    if datei.is_file() and pfad.parts[0] != "bin" and "tests" not in pfad.parts:
                        lege_ab(f"programm/pakete/{pfad.as_posix()}", datei.read_bytes())
    print(f"{zip_datei} ({zip_datei.stat().st_size / 1e6:.1f} MB)")


if __name__ == "__main__":
    hauptteil()

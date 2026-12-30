#!/usr/bin/env python3
"""
Baut download/01_split_portabel.zip: 01_split.py mit einem portablen Python.

Statt einer selbst gebauten, unsignierten exe enthält das Paket das unveränderte,
von der Python Software Foundation signierte python.exe. Virenscanner kennen es,
eine mit PyInstaller gebaute exe wird dagegen gern als verdächtig gemeldet.

  python tools/build_portable.py
"""
import hashlib
import io
import urllib.request
import zipfile
from pathlib import Path

VERSION = "3.12.10"
URL = f"https://api.nuget.org/v3-flatcontainer/python/{VERSION}/python.{VERSION}.nupkg"
SHA256 = "0eb85c2dfccccf1b17352de4c397f69194035b7d37149eacc16f1147d93de3b8"

WURZEL = Path(__file__).resolve().parents[1]
ZIEL = WURZEL / "download" / "01_split_portabel.zip"
ORDNER = "01_split"
DATEIEN = ("python.exe", "python312.dll", "vcruntime140.dll", "vcruntime140_1.dll", "LICENSE.txt")
UNNOETIG = {"site-packages", "test", "idlelib", "tkinter", "turtledemo", "ensurepip", "lib2to3", "venv"}

START = r"""@echo off
chcp 65001 >nul
"%~dp0programm\python.exe" -X utf8 "%~dp0programm\01_split.py" %*
set CODE=%ERRORLEVEL%
echo.
pause
exit /b %CODE%
"""

LIESMICH = """01_split: Clips verlustfrei teilen

1. Diese ZIP-Datei ganz entpacken (Rechtsklick, "Alle extrahieren").
2. "01_split starten.cmd" doppelklicken.

Einmalig noetig ist ffmpeg. Im Terminal eingeben: winget install Gyan.FFmpeg
"""


def hauptteil() -> None:
    with urllib.request.urlopen(URL) as antwort:
        paket = antwort.read()
    if hashlib.sha256(paket).hexdigest() != SHA256:
        raise SystemExit("FEHLER: Prüfsumme des Python-Pakets stimmt nicht")
    quelle = zipfile.ZipFile(io.BytesIO(paket))

    bibliothek = io.BytesIO()
    with zipfile.ZipFile(bibliothek, "w", zipfile.ZIP_DEFLATED) as z:
        for name in quelle.namelist():
            teile = name.split("/")
            if name.startswith("tools/Lib/") and name.endswith(".py") and teile[2] not in UNNOETIG:
                z.writestr(name.removeprefix("tools/Lib/"), quelle.read(name))

    ZIEL.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(ZIEL, "w", zipfile.ZIP_DEFLATED) as z:
        def lege_ab(name: str, inhalt: bytes) -> None:
            z.writestr(f"{ORDNER}/{name}", inhalt)

        lege_ab("01_split starten.cmd", START.replace("\n", "\r\n").encode("ascii"))
        lege_ab("LIESMICH.txt", LIESMICH.replace("\n", "\r\n").encode("ascii"))
        lege_ab("programm/01_split.py", (WURZEL / "scripts" / "01_split.py").read_bytes())
        for datei in DATEIEN:
            lege_ab(f"programm/{datei}", quelle.read(f"tools/{datei}"))
        lege_ab("programm/python312.zip", bibliothek.getvalue())
        # Nur die mitgelieferte Bibliothek benutzen, kein anderes Python auf dem PC
        lege_ab("programm/python312._pth", b"python312.zip\r\n.\r\n")
    print(f"{ZIEL} ({ZIEL.stat().st_size / 1e6:.1f} MB)")


if __name__ == "__main__":
    hauptteil()

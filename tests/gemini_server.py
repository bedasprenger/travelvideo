"""Nachgebauter Gemini-Server für die Tests. Nichts davon geht ins Internet."""
import itertools
import json
import os
import threading
import xml.etree.ElementTree as ET
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Server(BaseHTTPRequestHandler):
    dateien, anfragen, geloescht, fehlercode = {}, [], [], None
    zaehler = itertools.count()
    stimmen = []  # Einträge des Stimmenkatalogs
    modelle = ["gemini-3.8-flash-tts"]  # Sprachmodelle; wie bei Google nur unter v1beta
    modelle_gesperrt = False  # mit fehlercode: auch Abfragen ohne Kosten scheitern
    antwort = None  # Funktion des Tests: Inhalt der Anfrage -> Antwort als dict
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def antworte(self, daten, code=200, **kopf):
        text = json.dumps(daten).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(text)))
        for k, v in kopf.items():
            self.send_header(k.replace("_", "-"), v)
        self.end_headers()
        self.wfile.write(text)

    def koerper(self):
        if "chunked" in self.headers.get("Transfer-Encoding", ""):
            teile = b""
            while n := int(self.rfile.readline(), 16):
                teile += self.rfile.read(n)
                self.rfile.readline()
            self.rfile.readline()
            return teile
        return self.rfile.read(int(self.headers.get("Content-Length", 0)))

    def datei(self, name, state):
        return {"name": name, "uri": f"https://x/{name}", "mimeType": "video/mp4", "state": state}

    def fehlt(self):
        self.antworte({"error": {"code": 404, "message": "Model not found.", "status": "X"}}, 404)

    def do_GET(self):
        if Server.fehlercode and Server.modelle_gesperrt:
            self.antworte({"error": {"code": Server.fehlercode, "message": "API key not valid.",
                                     "status": "X"}}, Server.fehlercode)
            return
        if "/voices" in self.path and "/v1beta/" not in self.path:
            self.fehlt()
            return
        if self.path.split("?")[0].endswith("/models"):
            self.antworte({"models": [{"name": f"models/{m}"} for m in
                                      ["gemini-helium", *Server.modelle]]})
            return
        if "/voices" in self.path:
            self.antworte({"voices": Server.stimmen})
            return
        self.antworte(self.datei("files/" + self.path.split("files/")[1].split("?")[0], "ACTIVE"))

    def do_DELETE(self):
        Server.geloescht.append(self.path)
        self.antworte({})

    def do_POST(self):
        inhalt = self.koerper()
        if Server.fehlercode:
            self.antworte({"error": {"code": Server.fehlercode, "message": "API key not valid.",
                                     "status": "X"}}, Server.fehlercode)
        elif self.path.startswith("/hoch/"):
            name = "files/" + self.path.split("/")[2]
            Server.dateien[name] = inhalt
            self.antworte({"file": self.datei(name, "PROCESSING")}, X_Goog_Upload_Status="final")
        elif "/upload/" in self.path:
            nr = f"d{next(Server.zaehler)}"
            self.antworte({}, X_Goog_Upload_URL=f"http://{self.headers['Host']}/hoch/{nr}",
                          X_Goog_Upload_Status="active")
        else:
            assert "interactions" in self.path, self.path
            anfrage = json.loads(inhalt)
            if "tts" in anfrage["model"] and ("/v1beta/" not in self.path
                                              or anfrage["model"] not in Server.modelle):
                self.fehlt()
                return
            Server.anfragen.append(anfrage)
            a = type(self).antwort(anfrage["input"][0]["content"])  # so verpackt das SDK die Eingabe
            inhalt = ({"type": "audio", "mime_type": "audio/wav", "data": a} if isinstance(a, str)
                      else {"type": "text", "text": json.dumps(a)})
            self.antworte({"id": "", "object": "interaction", "status": "completed",
                           "model": anfrage["model"],
                           "usage": {"total_input_tokens": 1000000, "total_output_tokens": 0},
                           "steps": [{"type": "model_output", "content": [inhalt]}]})


def starte_server(antwort):
    """Startet den Server und liefert die Umgebung, mit der ein Programm ihn benutzt."""
    Server.antwort = staticmethod(antwort)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Server)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return {**os.environ, "GEMINI_API_KEY_TRAVELVIDEO": "test", "PYTHONUTF8": "1",
            "GOOGLE_GEMINI_BASE_URL": f"http://127.0.0.1:{server.server_port}",
            "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}


def lies_xlsx(datei):
    """Liest die Tabelle eines Programms als Liste von Zeilen."""
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    blatt = ET.fromstring(zipfile.ZipFile(datei).read("xl/worksheets/sheet1.xml"))
    assert not list(blatt.iter(ns + "f")), "Formel in der Tabelle"
    return [[float(c.find(ns + "v").text) if c.find(ns + "v") is not None
             else c.find(f"{ns}is/{ns}t").text or "" for c in zeile] for zeile in blatt.iter(ns + "row")]

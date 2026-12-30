"""Acceso a football-data.org. Lo comparten la web (app.py) y el bot (bot.py)."""
import os
import threading
import time
import requests
from datetime import datetime
from dotenv import load_dotenv

from modelo import goles_90

load_dotenv()

FOOTBALL_DATA_KEY = os.getenv("FOOTBALL_API_KEY")

FD_HEADERS = {"X-Auth-Token": FOOTBALL_DATA_KEY}
FD_BASE = "https://api.football-data.org/v4"

LIGAS = {
    "PL":  "Premier League",
    "PD":  "La Liga",
    "BL1": "Bundesliga",
    "SA":  "Serie A",
    "FL1": "Ligue 1",
    "CL":  "Champions League",
    "BSA": "Brasileirão",
}

_cache = {}


def get_matches(codigo):
    key = f"{codigo}_{datetime.now().strftime('%Y%m%d%H')}"
    if key in _cache:
        return _cache[key]
    url = f"{FD_BASE}/competitions/{codigo}/matches?status=FINISHED"
    r = requests.get(url, headers=FD_HEADERS)
    if r.status_code != 200:
        return []
    matches = r.json()["matches"]
    _cache[key] = matches
    return matches


def get_equipos(codigo):
    url = f"{FD_BASE}/competitions/{codigo}/teams"
    r = requests.get(url, headers=FD_HEADERS)
    if r.status_code == 200:
        return [t["name"] for t in r.json()["teams"]]
    return []


def get_proximos(codigo):
    url = f"{FD_BASE}/competitions/{codigo}/matches?status=SCHEDULED"
    r = requests.get(url, headers=FD_HEADERS)
    if r.status_code == 200:
        matches = r.json()["matches"][:10]
        return [{"home": m["homeTeam"]["name"], "away": m["awayTeam"]["name"], "date": m["utcDate"][:10]} for m in matches]
    return []


def build_team_matches(matches):
    teams = {}
    for m in matches:
        hg, ag = goles_90(m)
        if hg is None or ag is None:
            continue
        home = m["homeTeam"]["name"]
        away = m["awayTeam"]["name"]
        date = m["utcDate"][:10]
        ht_h = m["score"].get("halfTime", {}).get("home")
        ht_a = m["score"].get("halfTime", {}).get("away")
        teams.setdefault(home, []).append({
            "rival": away, "gf": hg, "gc": ag, "date": date,
            "local": True, "ht_gf": ht_h, "ht_gc": ht_a
        })
        teams.setdefault(away, []).append({
            "rival": home, "gf": ag, "gc": hg, "date": date,
            "local": False, "ht_gf": ht_a, "ht_gc": ht_h
        })
    for t in teams:
        teams[t].sort(key=lambda x: x["date"])
    return teams


_cache_completa = {}
TTL_COMPLETA = 3600
MAX_DESCARGA = 40  # segundos para el conjunto de las ligas
_descargando = {c: threading.Lock() for c in LIGAS}  # que dos usuarios no pidan la misma liga a la vez


def _get_temporada(codigo):
    """Todos los partidos de la temporada, jugados y pendientes. None si la API falla."""
    guardado = _cache_completa.get(codigo)
    if guardado and time.monotonic() - guardado[0] < TTL_COMPLETA:
        return guardado[1]
    try:
        r = requests.get(f"{FD_BASE}/competitions/{codigo}/matches", headers=FD_HEADERS, timeout=20)
        if r.status_code != 200:
            return None
        matches = r.json()["matches"]
    except (requests.RequestException, ValueError, KeyError):
        return None
    _cache_completa[codigo] = (time.monotonic(), matches)
    return matches


def get_todas_las_ligas(codigos=tuple(LIGAS)):
    """
    ({codigo: partidos}, [codigos que fallaron]). Una consulta por liga y hora.
    La liga que no llega en MAX_DESCARGA cuenta como fallida: el timeout de requests no cubre
    todos los casos, y una descarga colgada no debe parar a las demas.
    """
    resultado = {}

    def descargar(codigo):
        with _descargando[codigo]:
            resultado[codigo] = _get_temporada(codigo)

    hilos = [threading.Thread(target=descargar, args=(c,), daemon=True) for c in codigos]
    for h in hilos:
        h.start()
    fin = time.monotonic() + MAX_DESCARGA
    for h in hilos:
        h.join(max(0, fin - time.monotonic()))
    recibidas = dict(resultado)
    ligas = {c: recibidas[c] for c in codigos if recibidas.get(c) is not None}
    return ligas, [c for c in codigos if c not in ligas]


def get_partidos(ids):
    """Partidos concretos por id, de cualquier temporada. None si la API falla."""
    partidos = []
    for i in range(0, len(ids), 50):
        try:
            r = requests.get(f"{FD_BASE}/matches", params={"ids": ",".join(map(str, ids[i:i + 50]))},
                             headers=FD_HEADERS, timeout=20)
            if r.status_code != 200:
                return None
            partidos += r.json()["matches"]
        except (requests.RequestException, ValueError, KeyError):
            return None
    return partidos


def get_partidos_entre(desde, hasta):
    """Partidos de todas las LIGAS entre dos fechas UTC (AAAA-MM-DD). None si la API falla."""
    try:
        r = requests.get(f"{FD_BASE}/matches", headers=FD_HEADERS, timeout=20,
                         params={"competitions": ",".join(LIGAS), "dateFrom": desde, "dateTo": hasta})
        return r.json()["matches"] if r.status_code == 200 else None
    except (requests.RequestException, ValueError, KeyError):
        return None

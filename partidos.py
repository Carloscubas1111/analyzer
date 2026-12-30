"""Interpreta el mensaje del usuario y localiza equipos, liga y partido."""
import difflib
import os
import re
import unicodedata
from datetime import datetime, timedelta, timezone

import datos


class ErrorConsulta(Exception):
    """Problema que se le explica al usuario tal cual."""


FORMATO = ("Escríbelo así: Arsenal vs Chelsea\n"
           "Con cuotas: Arsenal vs Chelsea 1=2.10 X=3.40 2=3.60 over=1.85 under=1.95 si=1.75 no=2.05")

CLAVES_CUOTA = {
    "1": "1", "local": "1", "x": "X", "empate": "X", "2": "2", "visitante": "2",
    "over": "over", "o": "over", "mas": "over", "under": "under", "u": "under", "menos": "under",
    "si": "si", "btts": "si", "no": "no",
}

# Apodos -> nombre oficial en football-data
ALIAS = {
    "man city": "Manchester City FC", "man united": "Manchester United FC", "man utd": "Manchester United FC",
    "spurs": "Tottenham Hotspur FC", "wolves": "Wolverhampton Wanderers FC",
    "barcelona": "FC Barcelona", "barca": "FC Barcelona", "atleti": "Club Atlético de Madrid",
    "atletico madrid": "Club Atlético de Madrid", "psg": "Paris Saint-Germain FC",
    "inter milan": "FC Internazionale Milano", "ac milan": "AC Milan", "juve": "Juventus FC",
    "bayern": "FC Bayern München", "bayern munich": "FC Bayern München",
}

GENERICAS = {"fc", "cf", "ac", "afc", "sc", "ec", "cr", "ca", "rc", "rcd", "sv", "ssc", "ss", "as", "us",
             "de", "do", "da", "del", "la", "the", "club", "1"}


def normalizar(texto):
    t = unicodedata.normalize("NFKD", texto.lower().replace("ø", "o").replace("ß", "ss"))
    t = "".join(c for c in t if not unicodedata.combining(c))
    return " ".join(re.sub(r"[^a-z0-9]+", " ", t).split())


def interpretar(texto):
    """'A vs B 1=2.1 over=1.8' -> (A, B, {'1': 2.1, 'over': 1.8})"""
    cuotas = {}

    def tomar(m):
        clave = CLAVES_CUOTA.get(normalizar(m.group(1)))
        if clave is None:
            raise ErrorConsulta(f"No reconozco la cuota «{m.group(1)}».\n\n{FORMATO}")
        valor = float(m.group(2).replace(",", "."))
        if not 1 < valor <= 1000:
            raise ErrorConsulta(f"La cuota {m.group(1)}={m.group(2)} no es válida: usa cuotas decimales mayores que 1.")
        if clave in cuotas:
            raise ErrorConsulta(f"Has puesto dos veces la cuota de «{m.group(1)}».")
        cuotas[clave] = valor
        return " "

    resto = re.sub(r"(\w+)\s*[=:]\s*(\d+(?:[.,]\d+)?)(?![\w.,]*\d)", tomar, texto)
    resto = " ".join(resto.split()).strip(" ,;|")
    if "=" in resto or re.search(r"\d[.,]\d", resto):
        raise ErrorConsulta(f"No entiendo las cuotas.\n\n{FORMATO}")
    partes = re.split(r"\s+(?:vs?\.?|contra|-|–)\s+", resto, flags=re.IGNORECASE)
    if len(partes) != 2 or not all(normalizar(p) for p in partes):
        raise ErrorConsulta(f"No he entendido el partido.\n\n{FORMATO}")
    return partes[0].strip(), partes[1].strip(), cuotas


def directorio(ligas):
    """{nombre oficial: {'claves': nombres normalizados, 'ligas': codigos}}"""
    equipos = {}
    for codigo, matches in ligas.items():
        for m in matches:
            for lado in ("homeTeam", "awayTeam"):
                t = m[lado]
                if not t.get("name"):
                    continue  # eliminatorias por definir
                e = equipos.setdefault(t["name"], {"claves": set(), "ligas": set()})
                e["ligas"].add(codigo)
                e["claves"].update(normalizar(t[k]) for k in ("name", "shortName", "tla") if t.get(k))
    return equipos


def buscar_equipo(texto, equipos):
    """Lista de nombres oficiales que encajan. Mas de uno = ambiguo."""
    q = normalizar(texto)
    if ALIAS.get(q) in equipos:
        return [ALIAS[q]]
    exactos = [n for n, e in equipos.items() if q in e["claves"]]
    if exactos:
        return sorted(exactos)
    palabras = [p for p in q.split() if p not in GENERICAS] or q.split()
    return sorted(
        n for n, e in equipos.items()
        if all(any(t.startswith(p) for c in e["claves"] for t in c.split()) for p in palabras)
    )


def _sugerencias(texto, equipos):
    claves = {c: n for n, e in equipos.items() for c in e["claves"] if len(c) > 3}
    cerca = difflib.get_close_matches(normalizar(texto), claves, n=5, cutoff=0.6)
    return list(dict.fromkeys(claves[c] for c in cerca))


def _candidatos(texto, equipos, avisos):
    c = buscar_equipo(texto, equipos)
    if c:
        return c
    msg = f"No encuentro el equipo «{texto}» en las ligas disponibles."
    sug = _sugerencias(texto, equipos)
    if sug:
        msg += "\n¿Quizá: " + ", ".join(sug) + "?"
    raise ErrorConsulta("\n".join([msg] + avisos))


def resolver(texto1, texto2, ligas, fallidas=()):
    """
    Devuelve {'local', 'visitante', 'liga', 'proximo', 'avisos'}.
    Nunca adivina: si caben varias parejas de equipos, lanza ErrorConsulta con las opciones.
    """
    avisos = []
    if fallidas:
        avisos.append("Ahora mismo no pude consultar: " + ", ".join(datos.LIGAS[c] for c in fallidas) + ".")
    equipos = directorio(ligas)
    c1 = _candidatos(texto1, equipos, avisos)
    c2 = _candidatos(texto2, equipos, avisos)
    if c1 == c2 and len(c1) == 1:
        raise ErrorConsulta(f"Los dos nombres corresponden al mismo equipo: {c1[0]}.")

    # El rival ayuda a decidir: solo valen parejas que comparten liga
    parejas = [(a, b) for a in c1 for b in c2 if a != b and equipos[a]["ligas"] & equipos[b]["ligas"]]
    if len(parejas) != 1:
        lineas = []
        for texto, c in ((texto1, c1), (texto2, c2)):
            if len(c) > 1:
                lineas.append(f"«{texto}» es ambiguo. Puede ser: " + ", ".join(c[:8]) + ("…" if len(c) > 8 else ""))
        if lineas:
            raise ErrorConsulta("\n".join(lineas + ["Escribe el nombre más completo."] + avisos))
        raise ErrorConsulta("\n".join(
            [f"{c1[0]} y {c2[0]} no comparten ninguna liga disponible, así que no puedo compararlos con el modelo."]
            + avisos))

    local, visitante = parejas[0]
    comunes = equipos[local]["ligas"] & equipos[visitante]["ligas"]
    futuros = sorted(
        ((m["utcDate"], c, m) for c in comunes for m in ligas[c]
         if m["status"] in ("SCHEDULED", "TIMED", "IN_PLAY", "PAUSED")
         and {m["homeTeam"].get("name"), m["awayTeam"].get("name")} == {local, visitante}),
        key=lambda x: x[0])
    directos = [f for f in futuros if f[2]["homeTeam"]["name"] == local]
    proximo = directos[0] if directos else None

    if proximo:
        liga = proximo[1]
    elif futuros:
        liga = futuros[0][1]
    else:
        liga = min(comunes, key=lambda c: c == "CL")  # la liga nacional tiene mas partidos

    if futuros and futuros[0] is not proximo:
        avisos.append(f"El próximo partido entre ambos es con {visitante} de local ({fecha_local(futuros[0][0])}). "
                      f"He analizado lo que escribiste: {local} en casa.")
    elif not futuros:
        avisos.append("No hay un partido pendiente entre ellos en el calendario: el análisis es hipotético.")
    if proximo and proximo[2]["status"] in ("IN_PLAY", "PAUSED"):
        avisos.append("El partido ya ha empezado: el modelo no tiene en cuenta el marcador en juego.")

    return {"local": local, "visitante": visitante, "liga": liga,
            "proximo": proximo[2] if proximo else None, "avisos": avisos}


def a_hora_local(utc):
    # Render funciona en hora UTC: alli se usa la de Centroamerica (UTC-6, sin horario de verano)
    zona = timezone(timedelta(hours=-6)) if os.getenv("RENDER") else None
    return datetime.fromisoformat(utc.replace("Z", "+00:00")).astimezone(zona)


def fecha_local(utc):
    return a_hora_local(utc).strftime("%d/%m/%Y %H:%M")

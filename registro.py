"""
Registro de picks en SQLite (picks.db) o en Turso si esta configurado: guarda, rellena
resultados y resume el historial. Tambien recuerda los analisis para el boton del bot.
"""
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import datos
import turso
from modelo import VERSION, goles_90
from picks import valor_esperado

RUTA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "picks.db")
DURACION = timedelta(minutes=110)  # antes de esto no se pregunta por el resultado

MAX_MENSAJES = 200  # analisis cuyo boton sigue funcionando

ESQUEMA_MENSAJES = """
CREATE TABLE IF NOT EXISTS mensajes (
    mensaje_id INTEGER PRIMARY KEY,
    completo TEXT NOT NULL,
    resumen TEXT NOT NULL
)"""

ESQUEMA = """
CREATE TABLE IF NOT EXISTS picks (
    id INTEGER PRIMARY KEY,
    partido_id INTEGER NOT NULL,
    liga TEXT NOT NULL,
    local TEXT NOT NULL,
    visitante TEXT NOT NULL,
    fecha_partido TEXT NOT NULL,
    mercado TEXT NOT NULL,
    clave TEXT NOT NULL,
    pick TEXT NOT NULL,
    probabilidad REAL NOT NULL,
    cuota REAL,
    valor_esperado REAL,
    fuente TEXT NOT NULL,
    modelo TEXT NOT NULL,
    guardado_en TEXT NOT NULL,
    goles_local INTEGER,
    goles_visitante INTEGER,
    resultado TEXT CHECK (resultado IN ('ganado', 'perdido', 'anulado')),
    UNIQUE (partido_id, mercado)
)"""


_turso_listo = set()  # bases de Turso cuyas tablas ya se crearon en este proceso


def _abrir():
    return _abrir_turso() if turso.activo() else _abrir_archivo()


@contextmanager
def _abrir_turso():
    con = turso.Conexion()
    url = os.environ["TURSO_DATABASE_URL"]
    if url not in _turso_listo:
        con.execute(ESQUEMA)
        con.execute(ESQUEMA_MENSAJES)
        _turso_listo.add(url)
    yield con


@contextmanager
def _abrir_archivo():
    con = sqlite3.connect(RUTA, timeout=10)
    con.row_factory = sqlite3.Row
    try:
        with con:  # confirma, o deshace si hay error
            con.execute(ESQUEMA)
            con.execute(ESQUEMA_MENSAJES)
            yield con
    finally:
        con.close()


def _ahora():
    return datetime.now(timezone.utc)


def _iso(d):
    return d.strftime("%Y-%m-%dT%H:%M:%SZ")


def guardar(a):
    """
    Guarda los picks de un analisis. Devuelve False si no hay partido pendiente al que
    asociarlos. Repetir la consulta antes del partido actualiza la fila; si esta vez no
    hay cuota y el pick es el mismo, conserva la anterior.
    """
    m = a["proximo"]
    ahora = _iso(_ahora())
    if not m or m["status"] not in ("SCHEDULED", "TIMED") or m["utcDate"] <= ahora:
        return False
    with _abrir() as con:
        for k in a["picks"]:
            cuota = k["cuota"]
            if cuota is None:
                previo = con.execute("SELECT clave, cuota FROM picks WHERE partido_id = ? AND mercado = ?",
                                     (m["id"], k["mercado"])).fetchone()
                if previo and previo["clave"] == k["clave"]:
                    cuota = previo["cuota"]
            ev = valor_esperado(k["probabilidad"], cuota) if cuota else None
            con.execute(
                """INSERT INTO picks (partido_id, liga, local, visitante, fecha_partido, mercado, clave, pick,
                                      probabilidad, cuota, valor_esperado, fuente, modelo, guardado_en)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT (partido_id, mercado) DO UPDATE SET
                       fecha_partido = excluded.fecha_partido, clave = excluded.clave, pick = excluded.pick,
                       probabilidad = excluded.probabilidad, cuota = excluded.cuota,
                       valor_esperado = excluded.valor_esperado, fuente = excluded.fuente,
                       modelo = excluded.modelo, guardado_en = excluded.guardado_en
                   WHERE resultado IS NULL""",
                (m["id"], a["liga"], a["local"], a["visitante"], m["utcDate"], k["mercado"], k["clave"], k["pick"],
                 k["probabilidad"], cuota, ev, a["fuente"], VERSION, ahora))
    return True


def acierta(clave, gl, gv):
    return {"1": gl > gv, "X": gl == gv, "2": gl < gv,
            "si": gl > 0 and gv > 0, "no": gl == 0 or gv == 0,
            "over": gl + gv > 2.5, "under": gl + gv < 2.5}[clave]


def actualizar_resultados(consultar=datos.get_partidos):
    """Rellena los picks de partidos ya jugados. Devuelve cuantos resolvio, o None si la API falla."""
    limite = _iso(_ahora() - DURACION)
    with _abrir() as con:
        ids = [f[0] for f in con.execute(
            "SELECT DISTINCT partido_id FROM picks WHERE resultado IS NULL AND fecha_partido <= ?", (limite,))]
    if not ids:
        return 0
    partidos = consultar(ids)
    if partidos is None:
        return None
    resueltos = 0
    with _abrir() as con:
        for m in partidos:
            if m["status"] in ("CANCELLED", "AWARDED"):
                resueltos += con.execute("UPDATE picks SET resultado = 'anulado' WHERE partido_id = ? "
                                         "AND resultado IS NULL", (m["id"],)).rowcount
                continue
            if m["status"] != "FINISHED":  # aplazado o en juego: se guarda la fecha nueva y sigue pendiente
                con.execute("UPDATE picks SET fecha_partido = ? WHERE partido_id = ? AND resultado IS NULL",
                            (m["utcDate"], m["id"]))
                continue
            gl, gv = goles_90(m)
            if gl is None or gv is None:
                continue
            for f in con.execute("SELECT id, clave FROM picks WHERE partido_id = ? AND resultado IS NULL",
                                 (m["id"],)).fetchall():
                con.execute("UPDATE picks SET goles_local = ?, goles_visitante = ?, resultado = ? WHERE id = ?",
                            (gl, gv, "ganado" if acierta(f["clave"], gl, gv) else "perdido", f["id"]))
                resueltos += 1
    return resueltos


def _resumir(filas):
    """Aciertos frente a lo previsto y rendimiento apostando 1 unidad a cada pick con cuota."""
    ganados = sum(f["resultado"] == "ganado" for f in filas)
    con_cuota = [f for f in filas if f["cuota"]]
    beneficio = sum(f["cuota"] - 1 if f["resultado"] == "ganado" else -1 for f in con_cuota)
    return {"n": len(filas), "ganados": ganados,
            "acierto": 100 * ganados / len(filas) if filas else None,
            "previsto": sum(f["probabilidad"] for f in filas) / len(filas) if filas else None,
            "con_cuota": len(con_cuota), "beneficio": beneficio,
            "roi": 100 * beneficio / len(con_cuota) if con_cuota else None}


def historial(ultimos=6):
    with _abrir() as con:
        filas = [dict(f) for f in con.execute("SELECT * FROM picks ORDER BY fecha_partido DESC, id")]
    cerrados = [f for f in filas if f["resultado"] in ("ganado", "perdido")]
    return {
        "pendientes": sum(f["resultado"] is None for f in filas),
        "anulados": sum(f["resultado"] == "anulado" for f in filas),
        "total": _resumir(cerrados),
        "mercados": {m: _resumir([f for f in cerrados if f["mercado"] == m])
                     for m in dict.fromkeys(f["mercado"] for f in cerrados)},
        "con_valor": _resumir([f for f in cerrados if f["cuota"] and f["valor_esperado"] > 0]),
        "ultimos": cerrados[:ultimos],
    }


def recordar_mensaje(mensaje_id, completo, resumen):
    with _abrir() as con:
        con.execute("INSERT OR REPLACE INTO mensajes (mensaje_id, completo, resumen) VALUES (?, ?, ?)",
                    (mensaje_id, completo, resumen))
        con.execute("DELETE FROM mensajes WHERE mensaje_id NOT IN "
                    "(SELECT mensaje_id FROM mensajes ORDER BY mensaje_id DESC LIMIT ?)", (MAX_MENSAJES,))


def mensaje_recordado(mensaje_id):
    """{'completo': html, 'resumen': html} o None."""
    with _abrir() as con:
        f = con.execute("SELECT completo, resumen FROM mensajes WHERE mensaje_id = ?", (mensaje_id,)).fetchone()
    return dict(f) if f else None

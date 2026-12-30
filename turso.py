"""
Conexion minima a Turso (SQLite en la nube) por HTTP, con la misma forma que sqlite3.
Se usa si TURSO_DATABASE_URL y TURSO_AUTH_TOKEN estan definidas. Cada sentencia se confirma sola.
"""
import os
import re
import sqlite3

import requests


def activo():
    return bool(os.getenv("TURSO_DATABASE_URL") and os.getenv("TURSO_AUTH_TOKEN"))


class Fila(dict):
    """Se lee por nombre o por posicion, como sqlite3.Row."""

    def __getitem__(self, k):
        return list(self.values())[k] if isinstance(k, int) else super().__getitem__(k)


class Resultado(list):
    rowcount = 0

    def fetchall(self):
        return self

    def fetchone(self):
        return self[0] if self else None


def _a_turso(v):
    if v is None:
        return {"type": "null"}
    if isinstance(v, int):
        return {"type": "integer", "value": str(v)}
    if isinstance(v, float):
        return {"type": "float", "value": v}
    return {"type": "text", "value": v}


def _de_turso(c):
    if c["type"] == "null":
        return None
    return {"integer": int, "float": float}.get(c["type"], str)(c["value"])


class Conexion:
    def __init__(self):
        self._url = re.sub(r"^\w+://", "https://", os.environ["TURSO_DATABASE_URL"].strip()).rstrip("/") + "/v2/pipeline"
        self._cabeceras = {"Authorization": f"Bearer {os.environ['TURSO_AUTH_TOKEN'].strip()}"}

    def execute(self, sql, params=()):
        cuerpo = {"requests": [
            {"type": "execute", "stmt": {"sql": sql, "args": [_a_turso(p) for p in params]}}, {"type": "close"}]}
        # sqlite3.Error para que quien llama trate igual los dos casos
        try:
            r = requests.post(self._url, json=cuerpo, headers=self._cabeceras, timeout=15)
            if r.status_code != 200:
                raise sqlite3.OperationalError(f"Turso respondió {r.status_code}")
            res = r.json()["results"][0]
        except (requests.RequestException, ValueError, KeyError, IndexError) as e:
            raise sqlite3.OperationalError(f"Turso no disponible: {type(e).__name__}") from None
        if res["type"] != "ok":
            raise sqlite3.OperationalError(f"Turso: {res.get('error', {}).get('message')}")
        res = res["response"]["result"]
        nombres = [c["name"] for c in res["cols"]]
        salida = Resultado(Fila(zip(nombres, map(_de_turso, f))) for f in res["rows"])
        salida.rowcount = res["affected_row_count"]
        return salida

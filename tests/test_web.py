"""Tests de la web, sin red ni IA."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as web
import explicacion
from test_bot import liga

EQUIPOS = [("FK Bodø/Glimt", "Bodø/Glimt", "BOD"), ("Arsenal FC", "Arsenal", "ARS"), ("Chelsea FC", "Chelsea", "CHE")]


@pytest.fixture
def cliente(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(web, "get_matches", lambda codigo: liga(EQUIPOS, vueltas=1))
    return web.app.test_client()


def test_analizar(cliente, monkeypatch):
    # Con Groq caido la web responde igual
    monkeypatch.setattr(explicacion, "Groq", None)
    r = cliente.post("/analizar", json={"equipo1": "FK Bodø/Glimt", "equipo2": "Arsenal FC", "liga": "CL"})
    j = r.get_json()
    assert r.status_code == 200 and os.path.exists(j["archivo"])
    assert {"analisis", "stats1", "stats2", "poisson", "pick_poisson", "archivo"} == set(j)
    p, texto = j["poisson"], j["analisis"]
    assert f"espera {p['lambda_local']} goles de FK Bodø/Glimt" in texto
    assert all(f"**{i}. " in texto for i in (1, 2, 3)) and "Pocos datos de Arsenal FC" in texto


def test_equipo_desconocido(cliente):
    r = cliente.post("/analizar", json={"equipo1": "Nadie", "equipo2": "Arsenal FC", "liga": "CL"})
    assert "error" in r.get_json()


def test_index(cliente):
    assert cliente.get("/").status_code == 200

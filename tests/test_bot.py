"""Tests sin red: python -m pytest tests"""
import json as _json
from datetime import datetime, timezone
import os
import sqlite3
import threading
import sys

import pytest
import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import bot
import datos
import modelo
import partidos
import registro
import turso
from explicacion import explicar, frases
from partidos import ErrorConsulta, buscar_equipo, directorio, interpretar, resolver
from picks import analizar, elegir_picks

PL = [("Arsenal FC", "Arsenal", "ARS"), ("Chelsea FC", "Chelsea", "CHE"),
      ("Manchester City FC", "Man City", "MCI"), ("Manchester United FC", "Man United", "MUN")]
FL1 = [("Paris Saint-Germain FC", "PSG", "PSG"), ("Paris FC", "Paris FC", "PAR"), ("Olympique Lyonnais", "Lyon", "LYO")]
PD = [("Club Atlético de Madrid", "Atleti", "ATM"), ("Sevilla FC", "Sevilla", "SEV")]
BSA = [("CA Mineiro", "Atlético Mineiro", "CAM"), ("EC Bahia", "Bahia", "BAH")]


def turso_simulado(monkeypatch):
    """Turso de mentira: el formato de su API HTTP sobre un SQLite en memoria."""
    con = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)

    def valor(a):
        return {"null": lambda _: None, "integer": int, "float": float, "text": str}[a["type"]](a.get("value"))

    def celda(v):
        if v is None:
            return {"type": "null"}
        if isinstance(v, int):
            return {"type": "integer", "value": str(v)}
        return {"type": "float" if isinstance(v, float) else "text", "value": v}

    def post(url, json, headers, timeout):
        assert url == "https://base-yo.turso.io/v2/pipeline" and headers == {"Authorization": "Bearer clave"}
        stmt = json["requests"][0]["stmt"]
        r = requests.Response()
        r.status_code = 200
        try:
            c = con.execute(stmt["sql"], [valor(a) for a in stmt["args"]])
            filas = c.fetchall()
            res = {"type": "ok", "response": {"type": "execute", "result": {
                "cols": [{"name": d[0]} for d in c.description or []], "rows": [[celda(v) for v in f] for f in filas],
                "affected_row_count": max(c.rowcount, 0)}}}
        except sqlite3.Error as e:
            res = {"type": "error", "error": {"message": str(e)}}
        r._content = _json.dumps({"results": [res, {"type": "ok"}]}).encode()
        return r

    monkeypatch.setattr(turso.requests, "post", post)
    monkeypatch.setattr(registro, "_turso_listo", set())
    monkeypatch.setenv("TURSO_DATABASE_URL", "libsql://base-yo.turso.io")
    monkeypatch.setenv("TURSO_AUTH_TOKEN", "clave")


@pytest.fixture(autouse=True, params=["archivo", "turso"])
def base_temporal(request, tmp_path, monkeypatch):
    """Ningun test toca el historial real. Todo se prueba con los dos tipos de base."""
    monkeypatch.setattr(registro, "RUTA", str(tmp_path / "picks.db"))
    monkeypatch.delenv("TURSO_DATABASE_URL", raising=False)
    monkeypatch.delenv("TURSO_AUTH_TOKEN", raising=False)
    if request.param == "turso":
        turso_simulado(monkeypatch)


def eq(t):
    return dict(zip(("name", "shortName", "tla"), t))


def partido(l, v, gl=None, gv=None, fecha="2026-10-01T15:00:00Z", estado=None):
    return {"id": 1, "homeTeam": eq(l), "awayTeam": eq(v), "utcDate": fecha,
            "status": estado or ("FINISHED" if gl is not None else "TIMED"),
            "score": {"fullTime": {"home": gl, "away": gv}, "halfTime": {"home": 0, "away": 0}}}


def liga(equipos, vueltas=2):
    out = []
    for d in range(vueltas):
        for i, a in enumerate(equipos):
            for j, b in enumerate(equipos):
                if i != j:
                    out.append(partido(a, b, max(0, 3 - i), j % 2, f"2026-1{d}-{i * 4 + j + 1:02}T15:00:00Z"))
    return out


@pytest.fixture
def ligas():
    return {"PL": liga(PL) + [partido(PL[0], PL[1], fecha="2099-01-05T20:00:00Z")],
            "FL1": liga(FL1), "PD": liga(PD), "BSA": liga(BSA),
            "CL": [partido(PL[0], PD[0], 1, 1), partido((None, None, None), PL[0])]}


# --- interpretar ---
def test_partido_simple():
    assert interpretar("Arsenal vs Chelsea") == ("Arsenal", "Chelsea", {})


@pytest.mark.parametrize("texto", ["arsenal VS. chelsea 1=2.10 X=3,40 over: 1.85 sí=1.7",
                                   "arsenal v chelsea 1 = 2.1, x = 3.4, over = 1.85, btts = 1.7"])
def test_cuotas(texto):
    assert interpretar(texto) == ("arsenal", "chelsea", {"1": 2.1, "X": 3.4, "over": 1.85, "si": 1.7})


@pytest.mark.parametrize("texto", ["hola", "Arsenal", "Arsenal vs", "a vs b vs c", "Arsenal vs Chelsea 2.10 3.40",
                                   "Arsenal vs Chelsea 1=0.9", "Arsenal vs Chelsea 1=1", "Arsenal vs Chelsea foo=2",
                                   "Arsenal vs Chelsea 1=2 1=3", "Arsenal vs Chelsea 1=abc",
                                   "Arsenal vs Chelsea 1=2.1.5"])
def test_entradas_invalidas(texto):
    with pytest.raises(ErrorConsulta):
        interpretar(texto)


def test_equipo_con_numero():
    assert interpretar("Schalke 04 vs 1. FC Köln 1=2.0")[:2] == ("Schalke 04", "1. FC Köln")


# --- equipos ---
def test_busqueda(ligas):
    d = directorio(ligas)
    assert buscar_equipo("man city", d) == ["Manchester City FC"]
    assert buscar_equipo("ATLETI", d) == ["Club Atlético de Madrid"]
    assert len(buscar_equipo("manchester", d)) == 2
    assert len(buscar_equipo("paris", d)) == 2
    assert buscar_equipo("boca", d) == []


def test_ambiguo_lo_dice(ligas):
    with pytest.raises(ErrorConsulta, match="ambiguo.*Manchester City FC, Manchester United FC"):
        resolver("Manchester", "Chelsea", ligas)


def test_rival_desambigua(ligas):
    assert resolver("atletico", "sevilla", ligas)["local"] == "Club Atlético de Madrid"


def test_errores_de_equipos(ligas):
    with pytest.raises(ErrorConsulta, match="(?s)No encuentro.*Arsenal FC"):
        resolver("Arsenel", "Chelsea", ligas)
    with pytest.raises(ErrorConsulta, match="no comparten"):
        resolver("Chelsea", "Bahia", ligas)
    with pytest.raises(ErrorConsulta, match="mismo equipo"):
        resolver("Arsenal", "ARS", ligas)


def test_local_visitante(ligas):
    p = resolver("Arsenal", "Chelsea", ligas)
    assert p["proximo"] and p["liga"] == "PL" and p["avisos"] == []
    p = resolver("Chelsea", "Arsenal", ligas)
    assert p["proximo"] is None and "Arsenal FC de local" in p["avisos"][0]
    assert "hipotético" in resolver("Man City", "Arsenal", ligas)["avisos"][0]


def test_faltan_datos(ligas):
    p = resolver("Arsenal", "Atleti", ligas)
    with pytest.raises(ErrorConsulta, match="Faltan datos"):
        analizar(p, ligas["CL"], {})


# --- picks ---
POISSON = {"p_gana_local": 50.0, "p_empate": 28.0, "p_gana_visita": 22.0,
           "p_btts_si": 45.0, "p_btts_no": 55.0, "p_over25": 60.0, "p_under25": 40.0}


def test_un_pick_por_mercado():
    picks, otras = elegir_picks(POISSON, {}, "A", "B")
    assert [p["clave"] for p in picks] == ["over", "no", "1"] and otras == []
    assert all(p["ev"] is None for p in picks)


def test_valor_esperado_y_orden():
    picks, otras = elegir_picks(POISSON, {"1": 2.2, "over": 1.5, "2": 5.0}, "A", "B")
    assert [p["clave"] for p in picks] == ["1", "over", "no"]
    assert picks[0]["ev"] == pytest.approx(0.10) and picks[1]["ev"] == pytest.approx(-0.10)
    assert otras[0]["clave"] == "2" and otras[0]["ev"] == pytest.approx(0.10)


# --- explicaciones ---
def test_groq_solo_elige_frases_verificadas(ligas):
    a = analizar(resolver("Arsenal", "Chelsea", ligas), ligas["PL"], {})
    c = a["picks"][0]["clave"]
    validas = frases(c, a)

    def falla(_):
        raise TimeoutError

    r = explicar(a, lambda d: {c: ["forma_visitante", "forma_visitante", "inventada", 7]})[c]
    assert validas["forma_visitante"] in r and r.count(validas["forma_visitante"]) == 1
    assert not any(f in r for i, f in validas.items() if i != "forma_visitante")
    # Texto libre, tipos raros o caida: siempre salen frases del codigo
    normal = explicar(a, falla)
    for raro in ({c: "Haaland mete 99 goles."}, {c: ["Haaland"]}, {c: None}, {}, ["x"], None):
        assert explicar(a, lambda d: raro) == normal


def test_forma_reciente_bien_contada(ligas):
    a = analizar(resolver("Man United", "Arsenal", ligas), ligas["PL"], {})
    u = a["hechos"]["local"]["ultimos_partidos"]
    v = sum(x["resultado"] == "V" for x in u)
    assert f"últimos {len(u)}: {v}V" in frases("1", a)["forma_local"]


# --- bot ---
def pedir(texto):
    return bot.responder(texto, 1)[0]


class TgFalso:
    def __init__(self):
        self.enviados, self.editados, self.llamadas = [], [], []

    def llamar(self, metodo, **k):
        self.llamadas.append((metodo, k))

    def enviar(self, chat, html, boton=None):
        self.enviados.append(html)
        self.boton = boton
        return {"message_id": 500}

    def editar(self, chat, mensaje, html, boton):
        self.editados.append((mensaje, html, boton))


def msg(uid, texto="/start", tipo="private"):
    return {"update_id": 1, "message": {"from": {"id": uid}, "chat": {"id": uid, "type": tipo}, "text": texto}}


def test_solo_responde_al_usuario():
    tg = TgFalso()
    for u in (msg(2), msg(1, tipo="group"), {"update_id": 1}, {"update_id": 1, "message": {"chat": {"id": 1}}}):
        bot.atender(tg, u, {1})
    assert tg.enviados == []
    bot.atender(tg, msg(1), {1})
    assert len(tg.enviados) == 1


def test_respuesta_completa(ligas, monkeypatch):
    monkeypatch.setattr(datos, "get_todas_las_ligas", lambda: (ligas, ["SA"]))
    monkeypatch.setattr(bot, "explicar", lambda a: explicar(a, lambda h: {}))
    r = pedir("Arsenal vs Chelsea 1=2.10 over=1.5")
    assert all(x in r for x in ("Arsenal FC vs Chelsea FC", "valor esperado", "BTTS", "fuente: goles", "Serie A", "Picks guardados"))
    assert "casi siempre" in pedir("Arsenal vs Chelsea 1=50")
    assert "casi siempre" not in pedir("Arsenal vs Chelsea 1=1.01")
    assert "&lt;b&gt;" in pedir("<b>x vs Chelsea")
    assert "No guardado" in pedir("Chelsea vs Arsenal")
    monkeypatch.setattr(datos, "get_todas_las_ligas", lambda: ({}, list(datos.LIGAS)))
    assert "no responde" in pedir("Arsenal vs Chelsea")


def test_error_interno_no_tumba_el_bot(monkeypatch):
    tg = TgFalso()
    monkeypatch.setattr(bot, "responder", lambda t, u: 1 / 0)
    bot.atender(tg, msg(1, "a vs b"), {1})
    assert "error interno" in tg.enviados[0]


def test_el_token_no_se_filtra(monkeypatch):
    tg = bot.Telegram("SECRETO")

    def post(url, **k):
        raise bot.requests.ConnectionError(url)

    monkeypatch.setattr(tg._sesion, "post", post)
    with pytest.raises(bot.ErrorTelegram) as e:
        tg.llamar("getMe")
    assert "SECRETO" not in str(e.value) and e.value.__suppress_context__


# --- modelo ---
def _stats(**k):
    return {"partidos_local": 9, "partidos_visita": 9, "avg_gf_local": 1.5, "avg_gf_visita": 1.2,
            "rating_ataque": 1.0, "rating_defensa": 1.0, **k}


LIGA = {"avg_local": 1.5, "avg_visita": 1.2, "gpg": 1.35}


def test_penales_y_prorroga_no_cuentan():
    m = {"score": {"fullTime": {"home": 5, "away": 4}, "regularTime": {"home": 1, "away": 1}}}
    assert modelo.goles_90(m) == (1, 1)
    assert modelo.goles_90({"score": {"fullTime": {"home": 2, "away": 0}}}) == (2, 0)


def test_equipos_medios_dan_la_media_de_la_liga():
    p = modelo.calcular_poisson(_stats(), _stats(), LIGA)
    assert (p["lambda_local"], p["lambda_visita"]) == (1.5, 1.2)


def test_no_se_pierde_probabilidad_con_muchos_goles(monkeypatch):
    monkeypatch.setattr(modelo, "PESO_TOTAL", 1.0)
    p = modelo.calcular_poisson(_stats(rating_ataque=2.0, rating_defensa=2.0),
                                _stats(rating_ataque=2.0, rating_defensa=2.0), LIGA)
    assert p["p_gana_local"] + p["p_empate"] + p["p_gana_visita"] == pytest.approx(100, abs=0.2)
    assert p["p_over25"] > 99


# --- registro ---
def _analisis(ligas, cuotas=None, **cambios):
    a = analizar(resolver("Arsenal", "Chelsea", ligas), ligas["PL"], cuotas or {})
    a["proximo"] = {**a["proximo"], "id": 77, **cambios}
    return a


def _filas():
    with registro._abrir() as con:
        return [dict(f) for f in con.execute("SELECT * FROM picks_usuario ORDER BY id")]


def _jugado(gl, gv, estado="FINISHED"):
    return lambda ids: [{"id": i, "status": estado, "utcDate": "2026-01-01T00:00:00Z",
                         "score": {"fullTime": {"home": gl, "away": gv}}} for i in ids]


def _empezar():
    with registro._abrir() as con:
        con.execute("UPDATE picks_usuario SET fecha_partido = '2026-01-01T00:00:00Z'")


def test_guardar_no_duplica_y_conserva_la_cuota(ligas):
    assert registro.guardar(_analisis(ligas, {"1": 2.0}), 1)
    assert registro.guardar(_analisis(ligas), 1)
    f = _filas()
    assert len(f) == 3 and all(x["modelo"] == modelo.VERSION and x["fuente"] == "goles" for x in f)
    uno = next(x for x in f if x["clave"] == "1")
    assert uno["cuota"] == 2.0 and uno["valor_esperado"] == pytest.approx(uno["probabilidad"] / 50 - 1)
    registro.guardar(_analisis(ligas, {"1": 1.5}), 1)
    assert next(x for x in _filas() if x["clave"] == "1")["cuota"] == 1.5


def test_no_guarda_partidos_empezados_ni_hipoteticos(ligas):
    assert not registro.guardar(_analisis(ligas, status="IN_PLAY"), 1)
    assert not registro.guardar(_analisis(ligas, utcDate="2026-01-01T00:00:00Z"), 1)
    assert not registro.guardar({**_analisis(ligas), "proximo": None}, 1)
    assert _filas() == []


@pytest.mark.parametrize("gl,gv,ganan", [(1, 0, {"1", "no", "under"}), (1, 1, {"X", "si", "under"}),
                                         (1, 2, {"2", "si", "over"}), (0, 3, {"2", "no", "over"})])
def test_acierta(gl, gv, ganan):
    assert {c for c in ("1", "X", "2", "si", "no", "over", "under") if registro.acierta(c, gl, gv)} == ganan


def test_resultados_e_historial(ligas):
    registro.guardar(_analisis(ligas, {"1": 2.0, "over": 1.5, "under": 1.5}), 1)
    assert registro.actualizar_resultados(_jugado(9, 9)) == 0  # aun no se ha jugado
    _empezar()
    assert registro.actualizar_resultados(lambda ids: None) is None
    assert registro.actualizar_resultados(_jugado(None, None, "POSTPONED")) == 0
    assert registro.historial(1)["pendientes"] == 3
    assert registro.actualizar_resultados(_jugado(3, 0)) == 3
    assert registro.actualizar_resultados(_jugado(0, 3)) == 0  # ya cerrado: no cambia
    t = registro.historial(1)["total"]
    esperado = sum((x["cuota"] - 1) if x["resultado"] == "ganado" else -1 for x in _filas() if x["cuota"])
    assert t["n"] == 3 and t["con_cuota"] == 2 and t["beneficio"] == pytest.approx(esperado)
    # una consulta tardia no reescribe un pick cerrado
    antes = _filas()
    registro.guardar(_analisis(ligas, {"1": 9.0}), 1)
    assert _filas() == antes
    r = bot.formatear_historial(registro.historial(1), True)
    assert "Arsenal FC 3-0 Chelsea FC" in r and "sobre todo suerte" in r


def test_anulado_no_cuenta(ligas):
    registro.guardar(_analisis(ligas, {"1": 2.0}), 1)
    _empezar()
    assert registro.actualizar_resultados(_jugado(None, None, "CANCELLED")) == 3
    h = registro.historial(1)
    assert h["anulados"] == 3 and h["total"]["n"] == 0
    assert "Aún no hay" in pedir("/historial@mibot")


def test_fallo_al_guardar_no_impide_responder(ligas, monkeypatch, tmp_path):
    def caido(*a, **k):
        raise requests.ConnectionError("https://base-yo.turso.io clave")

    monkeypatch.setattr(turso.requests, "post", caido)
    monkeypatch.setattr(registro, "RUTA", str(tmp_path / "no" / "existe.db"))
    assert "No pude guardar" in bot._guardar(_analisis(ligas), 1)


def test_dixon_coles(monkeypatch):
    puro = modelo.calcular_poisson(_stats(), _stats(), LIGA)
    monkeypatch.setattr(modelo, "RHO", -0.1)
    dc = modelo.calcular_poisson(_stats(), _stats(), LIGA)
    assert dc["p_empate"] > puro["p_empate"] and dc["p_btts_si"] > puro["p_btts_si"]
    assert dc["p_over25"] == puro["p_over25"]  # solo reparte entre marcadores de hasta 2 goles
    assert dc["p_gana_local"] + dc["p_empate"] + dc["p_gana_visita"] == pytest.approx(100, abs=0.2)


# --- boton de resumir ---
def _pulsar(uid, accion, mensaje=500):
    return {"update_id": 2, "callback_query": {"id": "q", "from": {"id": uid}, "data": accion, "message": {
        "message_id": mensaje, "chat": {"id": uid, "type": "private"}}}}


def test_resumen_primero_y_ver_completo(ligas, monkeypatch):
    monkeypatch.setattr(datos, "get_todas_las_ligas", lambda: (ligas, []))
    monkeypatch.setattr(bot, "explicar", lambda a: explicar(a, lambda h: {}))
    tg = TgFalso()
    bot.atender(tg, msg(1, "Arsenal vs Chelsea 1=2.10"), {1})
    corto = tg.enviados[0]
    assert tg.boton == bot.BOTON_COMPLETO
    bot.atender(tg, _pulsar(2, "resumen"), {1})  # otro usuario
    bot.atender(tg, _pulsar(1, "resumen", 999), {1})  # mensaje de antes de reiniciar
    bot.atender(tg, _pulsar(1, "otra"), {1})
    assert tg.editados == []
    bot.atender(tg, _pulsar(1, "completo"), {1})
    bot.atender(tg, _pulsar(1, "resumen"), {1})
    (_, completo, b1), (_, vuelta, b2) = tg.editados
    assert len(corto) < len(completo) / 2 and vuelta == corto
    assert (b1, b2) == (bot.BOTON_RESUMIR, bot.BOTON_COMPLETO)
    assert "Picks guardados" in corto and "Picks guardados" in completo
    assert all(f"<b>{i}. " in corto for i in (1, 2, 3)) and "valor" in corto
    bot.atender(tg, msg(1, "/ayuda"), {1})
    assert tg.boton is None


def test_solo_recuerda_los_ultimos_mensajes(monkeypatch):
    monkeypatch.setattr(registro, "MAX_MENSAJES", 2)
    for i in (1, 2, 3):
        registro.recordar_mensaje(i, f"completo {i}", f"corto {i}")
    assert registro.mensaje_recordado(1) is None
    assert registro.mensaje_recordado(3) == {"completo": "completo 3", "resumen": "corto 3"}


def test_hora_en_render(monkeypatch):
    monkeypatch.setenv("RENDER", "true")
    assert partidos.fecha_local("2026-12-30T02:30:00Z") == "29/12/2026 20:30"


# --- /hoy ---
def _de_hoy(id_, cuando, liga_="PL", estado="TIMED", g=(None, None), l=PL[0], v=PL[1]):
    return {"id": id_, "utcDate": cuando, "status": estado, "competition": {"code": liga_}, "homeTeam": eq(l),
            "awayTeam": eq(v), "score": {"fullTime": {"home": g[0], "away": g[1]}}}


@pytest.fixture
def dia(monkeypatch):
    """29/12 a las 20:00 en Centroamerica, que en UTC ya es dia 30."""
    monkeypatch.setenv("RENDER", "true")

    def con(matches):
        monkeypatch.setattr(datos, "get_partidos_entre", lambda a, b: matches)
        return bot.partidos_de_hoy(datetime(2026, 12, 30, 2, 0, tzinfo=timezone.utc))
    return con


def test_hoy_usa_el_dia_local(dia):
    html, botones = dia([
        _de_hoy(1, "2026-12-29T15:00:00Z", estado="FINISHED", g=(2, 1)), _de_hoy(2, "2026-12-30T03:30:00Z"),
        _de_hoy(3, "2026-12-30T19:30:00Z", l=PL[2]), _de_hoy(4, "2026-12-30T03:00:00Z", "ELC", l=PL[3]),
        _de_hoy(5, "2026-12-30T03:00:00Z", "CL", l=(None, None, None))])
    assert "Partidos de hoy" in html and "martes 29/12" in html
    assert "Arsenal 2-1 Chelsea (final)" in html and "21:30 Arsenal vs Chelsea" in html
    assert "Man City" not in html and "Man United" not in html  # mañana y otra liga
    assert "Por definir" in html
    assert [f[0]["callback_data"] for f in botones["inline_keyboard"]] == ["p:PL:2"]


def test_hoy_sin_partidos(dia):
    html, botones = dia([_de_hoy(3, "2026-12-31T19:30:00Z"), _de_hoy(6, "2027-01-02T19:30:00Z", l=PL[2])])
    assert "Hoy no hay partidos" in html and "jueves 31/12" in html and len(botones["inline_keyboard"]) == 1
    assert dia([])[1] is None and "próximos 7 días" in dia([])[0]
    assert "no responde" in dia(None)[0]


def test_hoy_limita_los_botones(dia):
    html, botones = dia([_de_hoy(i, "2026-12-30T03:30:00Z") for i in range(70)])
    assert len(botones["inline_keyboard"]) == bot.MAX_BOTONES and "Solo caben" in html and len(html) < 4096


def test_tocar_un_partido_lo_analiza(ligas, monkeypatch):
    ligas["PL"][-1]["id"] = 900
    monkeypatch.setattr(datos, "get_todas_las_ligas", lambda: (ligas, []))
    monkeypatch.setattr(datos, "get_partidos_entre", lambda a, b: [])
    monkeypatch.setattr(bot, "explicar", lambda a: explicar(a, lambda h: {}))
    tg = TgFalso()
    bot.atender(tg, _pulsar(2, "p:900"), {1})  # otro usuario
    assert tg.enviados == []
    bot.atender(tg, _pulsar(1, "p:900"), {1})
    assert "Arsenal FC vs Chelsea FC" in tg.enviados[0] and "Picks guardados" in tg.enviados[0]
    assert tg.boton == bot.BOTON_COMPLETO
    bot.atender(tg, _pulsar(1, "p:12345"), {1})
    assert "No pude cargar" in tg.enviados[1]
    bot.atender(tg, msg(1, "/partidoshoy"), {1})
    assert "próximos 7 días" in tg.enviados[2]


# --- amigos ---
def test_cada_usuario_tiene_su_historial(ligas, monkeypatch):
    monkeypatch.setattr(datos, "get_todas_las_ligas", lambda: (ligas, []))
    monkeypatch.setattr(datos, "get_partidos", lambda ids: [])
    monkeypatch.setattr(bot, "explicar", lambda a: explicar(a, lambda h: {}))
    tg = TgFalso()
    bot.atender(tg, msg(1, "Arsenal vs Chelsea 1=2.10"), {1, 2})
    bot.atender(tg, msg(2, "/historial"), {1, 2})
    assert "Pendientes: 0" in tg.enviados[-1]
    bot.atender(tg, msg(2, "Arsenal vs Chelsea 1=3"), {1, 2})
    bot.atender(tg, msg(3, "Arsenal vs Chelsea 1=4"), {1, 2})  # no autorizado
    assert len(tg.enviados) == 3
    assert {(f["usuario"], f["cuota"]) for f in _filas() if f["clave"] == "1"} == {(1, 2.10), (2, 3.0)}
    assert [registro.historial(u)["pendientes"] for u in (1, 2, 3)] == [3, 3, 0]


def test_el_resultado_llega_a_todos(ligas):
    registro.guardar(_analisis(ligas), 1)
    registro.guardar(_analisis(ligas), 2)
    _empezar()
    assert registro.actualizar_resultados(_jugado(3, 0)) == 6
    assert registro.historial(1)["total"] == registro.historial(2)["total"]
    assert registro.historial(1)["total"]["n"] == 3


def test_los_picks_antiguos_pasan_al_dueno(ligas, monkeypatch):
    monkeypatch.setenv("TELEGRAM_USER_ID", "1")
    registro.guardar(_analisis(ligas, {"1": 2.0}), 1)
    antes = _filas()
    with registro._abrir() as con:  # deja la base como estaba antes de haber varios usuarios
        con.execute(registro.ESQUEMA.replace("picks_usuario", "picks").replace("    usuario INTEGER NOT NULL,\n", "")
                    .replace("UNIQUE (usuario, ", "UNIQUE ("))
        con.execute(f"INSERT INTO picks ({registro.COLUMNAS}) SELECT {registro.COLUMNAS} FROM picks_usuario")
        con.execute("DROP TABLE picks_usuario")
    for _ in range(2):  # el segundo arranque no duplica
        registro._turso_listo.clear()
        assert _filas() == antes
    registro.guardar(_analisis(ligas, {"1": 5.0}), 1)
    registro._turso_listo.clear()
    assert next(f for f in _filas() if f["clave"] == "1")["cuota"] == 5.0  # lo antiguo no pisa lo nuevo
    assert registro.historial(2)["pendientes"] == 0


def test_lista_de_amigos(monkeypatch):
    for valor, ids in (("", {1}), ("2, 3,", {1, 2, 3}), ("@ana,2;x", {1, 2}), ("1", {1})):
        monkeypatch.setenv("TELEGRAM_AMIGOS", valor)
        assert bot.permitidos("1") == ids
    monkeypatch.delenv("TELEGRAM_AMIGOS")
    assert bot.permitidos("1") == {1}


# --- descargas ---
def test_una_liga_colgada_no_para_a_las_demas(monkeypatch):
    fin = threading.Event()
    monkeypatch.setattr(datos, "MAX_DESCARGA", 0.3)
    monkeypatch.setattr(datos, "_descargando", {c: threading.Lock() for c in datos.LIGAS})
    monkeypatch.setattr(datos, "_get_temporada", lambda c: fin.wait(10) and None if c == "SA" else [c])
    try:
        ligas, fallidas = datos.get_todas_las_ligas()
        assert fallidas == ["SA"] and list(ligas) == [c for c in datos.LIGAS if c != "SA"]
        assert datos.get_todas_las_ligas(["PL"]) == ({"PL": ["PL"]}, [])
    finally:
        fin.set()


def test_el_boton_solo_descarga_su_liga(ligas, monkeypatch):
    ligas["PL"][-1]["id"] = 900
    pedidas = []

    def descargar(codigos=tuple(datos.LIGAS)):
        pedidas.append(list(codigos))
        return {c: ligas[c] for c in codigos if c in ligas}, []

    monkeypatch.setattr(datos, "get_todas_las_ligas", descargar)
    monkeypatch.setattr(bot, "explicar", lambda a: explicar(a, lambda h: {}))
    tg = TgFalso()
    bot.atender(tg, _pulsar(1, "p:PL:900"), {1})
    assert "Arsenal FC vs Chelsea FC" in tg.enviados[0] and pedidas == [["PL"], ["PL"]]
    bot.atender(tg, _pulsar(1, "p:XX:900"), {1})  # liga inventada: no es un partido
    assert len(tg.enviados) == 1

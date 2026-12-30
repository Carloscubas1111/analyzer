"""El bot dentro de la web, sin red."""
import os
import sys

import pytest
from flask import Flask

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import bot
import webhook

VARIABLES = {"RENDER": "true", "RENDER_EXTERNAL_URL": "https://x.onrender.com", "TELEGRAM_BOT_TOKEN": "tok",
             "TELEGRAM_USER_ID": "1", "TURSO_DATABASE_URL": "libsql://a.turso.io", "TURSO_AUTH_TOKEN": "c"}


class RelojParado:
    """Timer que nunca salta."""
    def __init__(self, *a):
        pass

    def start(self):
        pass

    cancel = start


class HiloInmediato:
    def __init__(self, target, args, daemon):
        self.start = lambda: target(*args)


@pytest.fixture
def web(monkeypatch):
    for k, v in VARIABLES.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("IS_PULL_REQUEST", raising=False)
    monkeypatch.delenv("TELEGRAM_AMIGOS", raising=False)
    llamadas, atendidos = [], []
    monkeypatch.setattr(webhook.threading, "Thread", HiloInmediato)
    monkeypatch.setattr(webhook.threading, "Timer", RelojParado)
    monkeypatch.setattr(webhook, "_esperando", {})
    monkeypatch.setattr(webhook, "_turnos", webhook.defaultdict(webhook.threading.Lock))
    monkeypatch.setattr(webhook.time, "sleep", lambda s: None)
    monkeypatch.setattr(webhook, "_vistos", webhook.deque(maxlen=200))
    monkeypatch.setattr(bot.Telegram, "llamar", lambda self, m, **k: llamadas.append((m, k)))
    monkeypatch.setattr(bot, "atender", lambda tg, u, usuario: atendidos.append((u["update_id"], usuario)))
    monkeypatch.setattr(bot, "revisar_resultados", lambda: None)
    app = Flask("prueba")
    return app, llamadas, atendidos


def enviar(app, cuerpo, clave=webhook.secreto("tok")):
    return app.test_client().post("/telegram", json=cuerpo,
                                  headers={"X-Telegram-Bot-Api-Secret-Token": clave}).status_code


def test_se_activa_y_atiende(web, monkeypatch):
    app, llamadas, atendidos = web
    monkeypatch.setenv("TELEGRAM_AMIGOS", "2")
    assert webhook.registrar(app)
    assert llamadas == []  # nada de hilos ni red antes de que Render copie el proceso
    app.test_client().get("/")
    app.test_client().get("/")
    assert [m for m, _ in llamadas] == ["setWebhook", "setMyCommands"]
    assert llamadas[0][0] == "setWebhook" and llamadas[0][1]["url"] == "https://x.onrender.com/telegram"
    assert enviar(app, {"update_id": 5}) == 200
    assert enviar(app, {"update_id": 5}) == 200  # repetido por Telegram
    assert atendidos == [(5, {1, 2})]


def test_rechaza_a_quien_no_es_telegram(web):
    app, _, atendidos = web
    webhook.registrar(app)
    assert enviar(app, {"update_id": 6}, "falsa") == 403
    assert enviar(app, {"update_id": 6}, "") == 403
    assert enviar(app, ["raro"]) == 400
    assert atendidos == []


@pytest.mark.parametrize("falta", list(VARIABLES))
def test_sin_configurar_no_hace_nada(web, monkeypatch, falta):
    app, llamadas, _ = web
    monkeypatch.delenv(falta)
    assert not webhook.registrar(app)
    assert llamadas == [] and enviar(app, {"update_id": 7}) == 404


def test_un_error_no_tumba_la_web(web, monkeypatch):
    app, _, _ = web
    webhook.registrar(app)
    monkeypatch.setattr(bot, "atender", lambda *a: 1 / 0)
    assert enviar(app, {"update_id": 8}) == 200


def test_un_atasco_avisa_y_reinicia(web, monkeypatch, capfd):
    _, llamadas, _ = web
    salidas = []
    monkeypatch.setattr(webhook.os, "_exit", salidas.append)
    webhook._esperando.update({10: 1, 11: 2, 12: 2, 13: None})
    webhook._desatascar("tok")
    assert salidas == [1]
    assert sorted(k["chat_id"] for _, k in llamadas) == [1, 2]  # una vez a cada uno
    assert "test_un_atasco_avisa_y_reinicia" in capfd.readouterr().err  # dice donde estaba
    llamadas.clear()
    monkeypatch.setattr(bot.Telegram, "llamar", lambda *a, **k: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        webhook._desatascar("tok")
    assert salidas == [1, 1]  # aunque falle el aviso, reinicia


def test_solo_se_avisa_a_autorizados_y_no_queda_nadie_en_espera(web, monkeypatch):
    app, _, _ = web
    webhook.registrar(app)
    vistos = []
    monkeypatch.setattr(bot, "atender", lambda *a: vistos.append(dict(webhook._esperando)) or 1 / 0)
    enviar(app, {"update_id": 20, "message": {"from": {"id": 1}}})
    enviar(app, {"update_id": 21, "callback_query": {"from": {"id": 99}}})
    assert vistos == [{20: 1}, {21: None}] and webhook._esperando == {}


def test_un_usuario_atascado_no_bloquea_a_otro(web, monkeypatch):
    app, _, atendidos = web
    monkeypatch.setenv("TELEGRAM_AMIGOS", "2")
    webhook.registrar(app)
    webhook._turnos[1].acquire()  # el usuario 1 tiene un mensaje a medias
    assert enviar(app, {"update_id": 30, "message": {"from": {"id": 2}}}) == 200
    assert [u for u, _ in atendidos] == [30]

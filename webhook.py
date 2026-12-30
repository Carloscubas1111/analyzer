"""
Bot dentro de la web (Render): Telegram llama a /telegram con cada mensaje.
Se activa solo en Render y si estan TELEGRAM_BOT_TOKEN, TELEGRAM_USER_ID y las claves de Turso.
TELEGRAM_AMIGOS es opcional: IDs de otras personas que pueden usarlo.
"""
import faulthandler
import hashlib
import hmac
import logging
import os
import threading
import time
from collections import defaultdict, deque

from flask import request

import bot
import turso

log = logging.getLogger("webhook")
_turnos = defaultdict(threading.Lock)  # cada usuario, un mensaje cada vez; no espera a los demas
_candado = threading.Lock()  # para _turnos y _vistos
_revisando = threading.Lock()
_vistos = deque(maxlen=200)  # Telegram repite un mensaje si tardamos en contestar
_proxima_revision = 0.0
_esperando = {}  # update_id -> chat de los mensajes autorizados aun sin terminar
LIMITE = 100     # segundos; las consultas ya tienen sus propios limites, mas cortos


def secreto(token):
    """Lo envia Telegram en cada llamada; sale del token para no pedir otra variable."""
    return hmac.new(token.encode(), b"webhook", hashlib.sha256).hexdigest()


def _chat(update, usuarios):
    q = update.get("callback_query") or update.get("message") or {}
    uid = (q.get("from") or {}).get("id")
    return uid if uid in usuarios else None  # en privado, el chat es el propio usuario


def _desatascar(token):
    """Un mensaje atascado bloquea a todos: deja en los registros donde esta y reinicia el proceso."""
    ultimo_recurso = threading.Timer(20, os._exit, (1,))  # por si avisar tambien se atasca
    ultimo_recurso.daemon = True
    ultimo_recurso.start()
    try:
        log.error("Mensaje atascado mas de %d s. Reinicio el bot. Estaba en:", LIMITE)
        faulthandler.dump_traceback(all_threads=True)
        tg = bot.Telegram(token)
        for chat in {c for c in list(_esperando.values()) if c}:
            try:
                tg.llamar("sendMessage", espera=5, chat_id=chat,
                          text="⚠️ Me he quedado atascado y me estoy reiniciando. Repite tu mensaje en un minuto.")
            except bot.ErrorTelegram as e:
                log.error("No pude avisar: %s", e)
    finally:
        os._exit(1)  # gunicorn arranca otro proceso


def procesar(tg, update, usuarios, token):
    uid = update.get("update_id")
    chat = _chat(update, usuarios)
    with _candado:
        if uid in _vistos:
            return
        _vistos.append(uid)
        turno = _turnos[chat]
    _esperando[uid] = chat
    try:
        with turno:
            vigilante = threading.Timer(LIMITE, _desatascar, (token,))
            vigilante.daemon = True
            vigilante.start()
            inicio = time.monotonic()
            try:
                _atender(tg, update, usuarios)
            finally:
                vigilante.cancel()
                log.info("Mensaje %s terminado en %.1f s", uid, time.monotonic() - inicio)
    finally:
        _esperando.pop(uid, None)
    _revisar()


def _atender(tg, update, usuarios):
    try:
        bot.atender(tg, update, usuarios)
    except bot.ErrorTelegram as e:
        log.error("No pude responder: %s", e)
    except Exception:
        log.exception("Error al atender un mensaje")


def _revisar():
    """Resultados pendientes, como mucho una vez cada CADA_CUANTO y sin hacer esperar a nadie."""
    global _proxima_revision
    if time.monotonic() >= _proxima_revision and _revisando.acquire(blocking=False):
        try:
            _proxima_revision = time.monotonic() + bot.CADA_CUANTO
            bot.revisar_resultados()
        finally:
            _revisando.release()


def _avisar_a_telegram(tg, url, token):
    for espera in (0, 10, 60):
        time.sleep(espera)
        try:
            tg.llamar("setWebhook", url=url, secret_token=secreto(token), max_connections=1,
                      allowed_updates=["message", "callback_query"])
            tg.llamar("setMyCommands", commands=bot.COMANDOS)
            log.info("Bot conectado a la web")
            return
        except bot.ErrorTelegram as e:
            log.warning("No pude activar el bot: %s", e)


def registrar(app):
    """Devuelve True si el bot queda activo en esta web."""
    token = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    usuario = (os.getenv("TELEGRAM_USER_ID") or "").strip()
    base = os.getenv("RENDER_EXTERNAL_URL")
    if not (os.getenv("RENDER") and base) or os.getenv("IS_PULL_REQUEST") == "true":
        return False
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    # Sin Turso el historial se borraria en cada reinicio de Render
    if not (token and usuario.isdigit() and turso.activo()):
        log.warning("Bot desactivado: faltan TELEGRAM_BOT_TOKEN, TELEGRAM_USER_ID, TURSO_DATABASE_URL "
                    "o TURSO_AUTH_TOKEN")
        return False
    tg = bot.Telegram(token)
    usuarios = bot.permitidos(usuario)
    log.info("Usuarios permitidos: %d", len(usuarios))

    @app.route("/telegram", methods=["POST"])
    def telegram():
        recibido = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
        if not hmac.compare_digest(recibido.encode(), secreto(token).encode()):
            return "", 403
        update = request.get_json(silent=True)
        if not isinstance(update, dict):
            return "", 400
        # Se contesta ya a Telegram y se analiza aparte
        threading.Thread(target=procesar, args=(tg, update, usuarios, token), daemon=True).start()
        return "", 200

    avisado = threading.Lock()

    # Render carga la app y despues copia el proceso (gunicorn --preload). Un hilo abierto durante la
    # copia puede dejar bloqueos sin fin en el proceso nuevo, asi que se espera a la primera peticion
    # (Render hace una al arrancar).
    @app.before_request
    def avisar_una_vez():
        if avisado.acquire(blocking=False):
            threading.Thread(target=_avisar_a_telegram, args=(tg, base.rstrip("/") + "/telegram", token),
                             daemon=True).start()

    return True

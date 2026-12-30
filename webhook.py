"""
Bot dentro de la web (Render): Telegram llama a /telegram con cada mensaje.
Se activa solo en Render y si estan TELEGRAM_BOT_TOKEN, TELEGRAM_USER_ID y las claves de Turso.
TELEGRAM_AMIGOS es opcional: IDs de otras personas que pueden usarlo.
"""
import hashlib
import hmac
import logging
import os
import threading
import time
from collections import deque

from flask import request

import bot
import turso

log = logging.getLogger("webhook")
_turno = threading.Lock()   # un mensaje cada vez
_vistos = deque(maxlen=200)  # Telegram repite un mensaje si tardamos en contestar
_proxima_revision = 0.0


def secreto(token):
    """Lo envia Telegram en cada llamada; sale del token para no pedir otra variable."""
    return hmac.new(token.encode(), b"webhook", hashlib.sha256).hexdigest()


def procesar(tg, update, usuarios):
    global _proxima_revision
    with _turno:
        if update.get("update_id") in _vistos:
            return
        _vistos.append(update.get("update_id"))
        try:
            bot.atender(tg, update, usuarios)
        except bot.ErrorTelegram as e:
            log.error("No pude responder: %s", e)
        except Exception:
            log.exception("Error al atender un mensaje")
        if time.monotonic() >= _proxima_revision:
            _proxima_revision = time.monotonic() + bot.CADA_CUANTO
            bot.revisar_resultados()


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
        threading.Thread(target=procesar, args=(tg, update, usuarios), daemon=True).start()
        return "", 200

    threading.Thread(target=_avisar_a_telegram, args=(tg, base.rstrip("/") + "/telegram", token), daemon=True).start()
    return True

"""Bot de Telegram. Arrancar con: venv\\Scripts\\python.exe bot.py"""
import logging
import os
import sys
import time
from html import escape

import requests
from dotenv import load_dotenv

import datos
from explicacion import explicar
from partidos import FORMATO, ErrorConsulta, fecha_local, interpretar, resolver
from picks import analizar

load_dotenv()
log = logging.getLogger("bot")

EV_SOSPECHOSO = 0.20

AYUDA = ("Envíame un partido y te doy un pick de 1X2, uno de ambos anotan (BTTS) y uno de Over/Under 2.5.\n\n"
         f"{FORMATO}\n\n"
         "El primer equipo es el local. Puedes dar solo algunas cuotas.\n"
         "Ligas: " + ", ".join(datos.LIGAS.values()) + ".")


class ErrorTelegram(Exception):
    pass


class Telegram:
    def __init__(self, token):
        self._base = f"https://api.telegram.org/bot{token}/"
        self._sesion = requests.Session()

    def llamar(self, metodo, espera=20, **params):
        # La URL lleva el token: nunca se deja salir la excepcion original de requests
        try:
            r = self._sesion.post(self._base + metodo, json=params, timeout=espera)
            cuerpo = r.json()
        except (requests.RequestException, ValueError) as e:
            raise ErrorTelegram(f"{metodo}: {type(e).__name__}") from None
        if not cuerpo.get("ok"):
            raise ErrorTelegram(f"{metodo}: {cuerpo.get('error_code')} {cuerpo.get('description')}")
        return cuerpo["result"]

    def enviar(self, chat, html):
        self.llamar("sendMessage", chat_id=chat, text=html, parse_mode="HTML",
                    link_preview_options={"is_disabled": True})


def _linea_equipo(h, donde):
    return (f"<b>{escape(h['equipo'])}</b> ({h['partidos']} partidos)\n"
            f"  Goles: {h['goles_a_favor_por_partido']} a favor / {h['goles_en_contra_por_partido']} en contra\n"
            f"  {donde}: {h['balance_en_esa_condicion']}, {h['goles_a_favor_en_esa_condicion']} / {h['goles_en_contra_en_esa_condicion']}\n"
            f"  Últimos {len(h['ultimos_partidos'])}: " +
            escape(", ".join(f"{u['resultado']} {u['marcador']}" for u in h["ultimos_partidos"])))


def formatear(a, textos):
    p = a["poisson"]
    cuando = fecha_local(a["proximo"]["utcDate"]) if a["proximo"] else "sin fecha"
    partes = [f"⚽ <b>{escape(a['local'])} vs {escape(a['visitante'])}</b>\n{datos.LIGAS[a['liga']]} · {cuando}"]
    if a["avisos"]:
        partes.append("\n".join("⚠️ " + escape(x) for x in a["avisos"]))
    for i, k in enumerate(a["picks"], 1):
        t = f"<b>{i}. {escape(k['pick'])}</b> ({k['mercado']})\nProbabilidad: {k['probabilidad']}%"
        if k["cuota"]:
            t += f"\nCuota {k['cuota']:.2f} → valor esperado {k['ev'] * 100:+.1f}%" + (
                " ✅" if k["ev"] > 0 else " ❌ sin valor")
        partes.append(t + "\n" + escape(textos[k["clave"]]))
    if any(k["ev"] and k["ev"] > EV_SOSPECHOSO for k in a["picks"] + a["otras"]):
        partes.append("⚠️ Un valor esperado superior al 20% casi siempre indica que el modelo se equivoca, "
                      "no que la casa regale dinero.")
    if a["otras"]:
        partes.append("<b>Otras cuotas que diste</b>\n" + "\n".join(
            f"{escape(o['pick'])}: {o['probabilidad']}% a {o['cuota']:.2f} → {o['ev'] * 100:+.1f}%" for o in a["otras"]))
    partes.append("📊 <b>Datos usados</b> (fuente: goles reales, football-data.org)\n"
                  + _linea_equipo(a["hechos"]["local"], "En casa") + "\n"
                  + _linea_equipo(a["hechos"]["visitante"], "Fuera") + "\n"
                  + f"Goles esperados por el modelo: {p['lambda_local']} - {p['lambda_visita']}")
    return "\n\n".join(partes)


def responder(texto):
    """Texto del usuario -> respuesta en HTML."""
    if texto.startswith("/"):
        return escape(AYUDA)
    try:
        e1, e2, cuotas = interpretar(texto)
        ligas, fallidas = datos.get_todas_las_ligas()
        if not ligas:
            raise ErrorConsulta("football-data.org no responde o se alcanzó su límite por minuto. "
                                "Prueba de nuevo en un minuto.")
        partido = resolver(e1, e2, ligas, fallidas)
        a = analizar(partido, ligas[partido["liga"]], cuotas)
    except ErrorConsulta as e:
        return escape(str(e))
    return formatear(a, explicar(a))


def atender(tg, update, usuario):
    m = update.get("message") or {}
    if (m.get("from") or {}).get("id") != usuario or (m.get("chat") or {}).get("type") != "private":
        log.warning("Mensaje ignorado: no viene del usuario autorizado")
        return
    chat = m["chat"]["id"]
    texto = (m.get("text") or "").strip()
    if not texto:
        tg.enviar(chat, escape("Solo entiendo texto.\n\n" + FORMATO))
        return
    try:
        tg.llamar("sendChatAction", chat_id=chat, action="typing")
    except ErrorTelegram:
        pass  # es solo cosmetico
    try:
        respuesta = responder(texto)
    except Exception:
        log.exception("Error al analizar")
        respuesta = "Ha fallado el análisis por un error interno. El detalle está en la consola del bot."
    tg.enviar(chat, respuesta)


def configuracion():
    token = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    usuario = (os.getenv("TELEGRAM_USER_ID") or "").strip()
    if not token:
        sys.exit("Falta TELEGRAM_BOT_TOKEN en .env")
    if not usuario.isdigit():
        sys.exit("TELEGRAM_USER_ID en .env debe ser tu número de usuario, no tu @nombre")
    return token, int(usuario)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    token, usuario = configuracion()
    tg = Telegram(token)
    try:
        log.info("Conectado como @%s. Ctrl+C para parar.", tg.llamar("getMe")["username"])
    except ErrorTelegram as e:
        sys.exit(f"No pude conectar con Telegram: {e}")
    offset = 0
    while True:
        try:
            updates = tg.llamar("getUpdates", espera=65, offset=offset, timeout=50, allowed_updates=["message"])
        except ErrorTelegram as e:
            log.warning("%s. Reintento en 5 s", e)
            time.sleep(5)
            continue
        for u in updates:
            offset = u["update_id"] + 1
            try:
                atender(tg, u, usuario)
            except ErrorTelegram as e:
                log.error("No pude responder: %s", e)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("Bot detenido.")

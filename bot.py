"""
Bot de Telegram. En Render lo pone en marcha la web (webhook.py).
Para probarlo en local: venv\\Scripts\\python.exe bot.py
"""
import logging
import os
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone
from html import escape

import requests
from dotenv import load_dotenv

import datos
import registro
from explicacion import explicar, porque_corto
from partidos import FORMATO, ErrorConsulta, a_hora_local, fecha_local, interpretar, resolver
from picks import analizar

load_dotenv()
log = logging.getLogger("bot")

EV_SOSPECHOSO = 0.20
CADA_CUANTO = 3600       # segundos entre revisiones de resultados
MUESTRA_MINIMA = 100     # picks cerrados para sacar conclusiones

SIN_DATOS = "football-data.org no responde o se alcanzó su límite por minuto. Prueba de nuevo en un minuto."
MAX_BOTONES = 60         # Telegram admite 100 por mensaje
PENDIENTE = ("SCHEDULED", "TIMED")
ESTADOS = {"IN_PLAY": "en juego", "PAUSED": "descanso", "FINISHED": "final", "POSTPONED": "aplazado",
           "CANCELLED": "cancelado", "SUSPENDED": "suspendido", "AWARDED": "decidido sin jugar"}
DIAS = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")

COMANDOS = [
    {"command": "hoy", "description": "Partidos de hoy, para analizar con un toque"},
    {"command": "historial", "description": "Cómo van los picks guardados"},
    {"command": "ayuda", "description": "Cómo pedir un partido y poner cuotas"},
]

AYUDA = ("Envíame un partido y te doy un pick de 1X2, uno de ambos anotan (BTTS) y uno de Over/Under 2.5.\n\n"
         f"{FORMATO}\n\n"
         "El primer equipo es el local. Puedes dar solo algunas cuotas.\n"
         "/hoy muestra los partidos de hoy, con un botón para analizar cada uno.\n"
         "/historial muestra cómo van los picks guardados.\n"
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

    def enviar(self, chat, html, boton=None):
        extra = {"reply_markup": boton} if boton else {}
        return self.llamar("sendMessage", chat_id=chat, text=html, parse_mode="HTML",
                           link_preview_options={"is_disabled": True}, **extra)

    def editar(self, chat, mensaje, html, boton):
        self.llamar("editMessageText", chat_id=chat, message_id=mensaje, text=html, parse_mode="HTML",
                    link_preview_options={"is_disabled": True}, reply_markup=boton)


def _boton(texto, accion):
    return {"inline_keyboard": [[{"text": texto, "callback_data": accion}]]}


BOTON_RESUMIR = _boton("📝 Resumir", "resumen")
BOTON_COMPLETO = _boton("📖 Ver completo", "completo")


def _linea_equipo(h, donde):
    return (f"<b>{escape(h['equipo'])}</b> ({h['partidos']} partidos)\n"
            f"  Goles: {h['goles_a_favor_por_partido']} a favor / {h['goles_en_contra_por_partido']} en contra\n"
            f"  {donde}: {h['balance_en_esa_condicion']}, {h['goles_a_favor_en_esa_condicion']} / {h['goles_en_contra_en_esa_condicion']}\n"
            f"  Últimos {len(h['ultimos_partidos'])}: " +
            escape(", ".join(f"{u['resultado']} {u['marcador']}" for u in h["ultimos_partidos"])))


def formatear(a, textos, nota):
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
    partes.append(nota)
    return "\n\n".join(partes)


def formatear_corto(a, nota):
    partes = [f"⚽ <b>{escape(a['local'])} vs {escape(a['visitante'])}</b>"]
    if a["avisos"]:
        partes.append("\n".join("⚠️ " + escape(x) for x in a["avisos"]))
    for i, k in enumerate(a["picks"], 1):
        t = f"<b>{i}. {escape(k['pick'])}</b> · {k['probabilidad']}%"
        if k["cuota"]:
            t += f" · valor {k['ev'] * 100:+.1f}% " + ("✅" if k["ev"] > 0 else "❌")
        partes.append(t + "\n" + escape(porque_corto(k["clave"], a)))
    if any(k["ev"] and k["ev"] > EV_SOSPECHOSO for k in a["picks"]):
        partes.append("⚠️ Un valor de más del 20% suele ser error del modelo.")
    partes.append(nota)
    return "\n\n".join(partes)


def _linea_resumen(nombre, r):
    t = f"<b>{escape(nombre)}</b>: {r['ganados']}/{r['n']} acertados ({r['acierto']:.0f}%, previsto {r['previsto']:.0f}%)"
    if r["con_cuota"]:
        t += f"\n  Con cuota: {r['con_cuota']} picks, {r['beneficio']:+.2f} unidades ({r['roi']:+.1f}%)"
    return t


def formatear_historial(h, actualizado):
    partes = ["📒 <b>Historial de picks</b>"]
    if not actualizado:
        partes.append("⚠️ No pude consultar los últimos resultados; puede faltar alguno.")
    if h["total"]["n"]:
        lineas = [_linea_resumen("Total", h["total"])] + [_linea_resumen(m, r) for m, r in h["mercados"].items()]
        if h["con_valor"]["n"]:
            lineas.append(_linea_resumen("Solo valor esperado positivo", h["con_valor"]))
        partes.append("\n".join(lineas))
        partes.append("<b>Últimos</b>\n" + "\n".join(
            f"{'✅' if f['resultado'] == 'ganado' else '❌'} {escape(f['local'])} {f['goles_local']}-"
            f"{f['goles_visitante']} {escape(f['visitante'])}: {escape(f['pick'])} ({f['probabilidad']}%)"
            for f in h["ultimos"]))
        if h["total"]["n"] < MUESTRA_MINIMA:
            partes.append(f"⚠️ Con menos de {MUESTRA_MINIMA} picks cerrados, estos números son sobre todo suerte.")
    else:
        partes.append("Aún no hay picks con resultado.")
    partes.append(f"Pendientes: {h['pendientes']}" + (f" · Anulados: {h['anulados']}" if h["anulados"] else ""))
    return "\n\n".join(partes)


def _guardar(a, usuario):
    try:
        if registro.guardar(a, usuario):
            return "💾 Picks guardados. /historial"
        return "No guardado: no hay un partido pendiente con ese local y visitante."
    except sqlite3.Error:
        log.exception("No pude guardar los picks")
        return "⚠️ No pude guardar los picks en el registro."


def _cargar(liga):
    """Solo esa liga si se sabe cual es; si no, todas."""
    return datos.get_todas_las_ligas([liga]) if liga else datos.get_todas_las_ligas()


def responder(texto, usuario, liga=None):
    """Texto del usuario -> (respuesta en HTML, version corta o None si no es un analisis)."""
    if texto.split()[0].split("@")[0].lower() == "/historial":
        actualizado = registro.actualizar_resultados() is not None
        return formatear_historial(registro.historial(usuario), actualizado), None
    if texto.startswith("/"):
        return escape(AYUDA), None
    try:
        e1, e2, cuotas = interpretar(texto)
        ligas, fallidas = _cargar(liga)
        if not ligas:
            raise ErrorConsulta(SIN_DATOS)
        partido = resolver(e1, e2, ligas, fallidas)
        a = analizar(partido, ligas[partido["liga"]], cuotas)
    except ErrorConsulta as e:
        return escape(str(e)), None
    nota = _guardar(a, usuario)
    return formatear(a, explicar(a), nota), formatear_corto(a, nota)


def _corto(equipo):
    return equipo.get("shortName") or equipo.get("name") or "Por definir"


def partidos_de_hoy(ahora=None):
    """(HTML, botones). Si hoy no hay partidos, los del siguiente dia que tenga."""
    ahora = ahora or datetime.now(timezone.utc)
    # En UTC-6 el dia local acaba a las 06:00 UTC del siguiente: se pide de sobra y se filtra
    todos = datos.get_partidos_entre((ahora - timedelta(days=1)).strftime("%Y-%m-%d"),
                                     (ahora + timedelta(days=7)).strftime("%Y-%m-%d"))
    if todos is None:
        return escape(SIN_DATOS), None
    hoy = a_hora_local(ahora.isoformat()).date()
    por_dia = {}
    for m in todos:
        if m["competition"]["code"] in datos.LIGAS:
            por_dia.setdefault(a_hora_local(m["utcDate"]).date(), []).append(m)
    dia = min((d for d in por_dia if d >= hoy), default=None)
    if dia is None:
        return "No hay partidos de tus ligas en los próximos 7 días.", None
    fecha = f"{DIAS[dia.weekday()]} {dia:%d/%m}"
    partes = [f"📅 <b>Partidos de hoy</b>, {fecha}" if dia == hoy
              else f"Hoy no hay partidos de tus ligas.\n📅 <b>Los próximos</b>: {fecha}"]
    filas = []
    for codigo, liga in datos.LIGAS.items():
        lineas = []
        for m in sorted((m for m in por_dia[dia] if m["competition"]["code"] == codigo), key=lambda m: m["utcDate"]):
            hora = a_hora_local(m["utcDate"]).strftime("%H:%M")
            local, visitante = _corto(m["homeTeam"]), _corto(m["awayTeam"])
            if m["status"] in PENDIENTE:
                lineas.append(f"{hora} {local} vs {visitante}")
                if m["homeTeam"].get("name") and m["awayTeam"].get("name"):
                    filas.append([{"text": f"{hora} {local} vs {visitante}", "callback_data": f"p:{codigo}:{m['id']}"}])
            else:
                g = m["score"]["fullTime"]
                marcador = f"{g['home']}-{g['away']}" if g["home"] is not None else "vs"
                lineas.append(f"{local} {marcador} {visitante} ({ESTADOS.get(m['status'], m['status'].lower())})")
        if lineas:
            partes.append(f"<b>{escape(liga)}</b>\n" + escape("\n".join(lineas)))
    if filas:
        partes.append("Toca un partido para analizarlo." if len(filas) <= MAX_BOTONES else
                      f"Toca un partido para analizarlo. Solo caben {MAX_BOTONES} botones: el resto, escríbemelo.")
    return "\n\n".join(partes), {"inline_keyboard": filas[:MAX_BOTONES]} if filas else None


def _texto_del_partido(partido_id, liga=None):
    """'Local vs Visitante' con los nombres oficiales, o None si no aparece."""
    ligas, _ = _cargar(liga)
    for matches in ligas.values():
        for m in matches:
            if m["id"] == partido_id:
                return f"{m['homeTeam']['name']} vs {m['awayTeam']['name']}"
    return None


def _autorizado(de, m, permitidos):
    """ID del usuario si esta permitido y escribe en privado; si no, None."""
    uid = (de or {}).get("id")
    return uid if uid in permitidos and (m.get("chat") or {}).get("type") == "private" else None


def _pulsar_boton(tg, q, permitidos):
    m = q.get("message") or {}
    usuario = _autorizado(q.get("from"), m, permitidos)
    if usuario is None:
        log.warning("Botón ignorado: no viene de un usuario autorizado")
        return
    accion = q.get("data") or ""
    tipo, _, partido = accion.partition(":")
    liga, _, partido = partido.rpartition(":")  # los botones antiguos no llevan la liga
    if tipo == "p" and partido.isdigit() and (not liga or liga in datos.LIGAS):
        try:
            tg.llamar("answerCallbackQuery", callback_query_id=q["id"], text="Analizando…")
        except ErrorTelegram:
            pass
        _contestar(tg, m["chat"]["id"], lambda: _responder_partido(int(partido), usuario, liga))
        return
    try:
        versiones = registro.mensaje_recordado(m["message_id"])
    except sqlite3.Error:
        log.exception("No pude leer el análisis guardado")
        versiones = None
    if not versiones or accion not in versiones:
        tg.llamar("answerCallbackQuery", callback_query_id=q["id"], show_alert=True,
                  text="Ya no tengo ese análisis. Vuelve a escribirme el partido.")
        return
    try:
        tg.llamar("answerCallbackQuery", callback_query_id=q["id"])
    except ErrorTelegram:
        pass  # la pulsacion caduco, pero el mensaje aun se puede editar
    tg.editar(m["chat"]["id"], m["message_id"], versiones[accion],
              BOTON_COMPLETO if accion == "resumen" else BOTON_RESUMIR)


def _responder_partido(partido_id, usuario, liga=None):
    texto = _texto_del_partido(partido_id, liga)
    return responder(texto, usuario, liga) if texto else (escape("No pude cargar ese partido. " + SIN_DATOS), None)


def _contestar(tg, chat, calcular):
    """Ejecuta calcular() -> (html, corta) y envia el resultado, con su boton si es un analisis."""
    try:
        tg.llamar("sendChatAction", chat_id=chat, action="typing")
    except ErrorTelegram:
        pass  # es solo cosmetico
    try:
        respuesta, corta = calcular()
    except Exception:
        log.exception("Error al analizar")
        respuesta = "Ha fallado el análisis por un error interno. El detalle está en los registros del bot."
        corta = None
    if corta is None:
        tg.enviar(chat, respuesta)
        return
    enviado = tg.enviar(chat, corta, BOTON_COMPLETO)
    try:
        registro.recordar_mensaje(enviado["message_id"], respuesta, corta)
    except sqlite3.Error:
        log.exception("No pude guardar el análisis: su botón no funcionará")


def atender(tg, update, permitidos):
    """permitidos: IDs de Telegram a los que se contesta."""
    if "callback_query" in update:
        _pulsar_boton(tg, update["callback_query"], permitidos)
        return
    m = update.get("message") or {}
    usuario = _autorizado(m.get("from"), m, permitidos)
    if usuario is None:
        log.warning("Mensaje ignorado: no viene de un usuario autorizado")
        return
    chat = m["chat"]["id"]
    texto = (m.get("text") or "").strip()
    if not texto:
        tg.enviar(chat, escape("Solo entiendo texto.\n\n" + FORMATO))
        return
    if texto.split()[0].split("@")[0].lower() in ("/hoy", "/partidos", "/partidoshoy"):
        tg.enviar(chat, *partidos_de_hoy())
        return
    _contestar(tg, chat, lambda: responder(texto, usuario))


def permitidos(dueno):
    """El dueño y los amigos de TELEGRAM_AMIGOS (IDs separados por comas)."""
    ids = {int(dueno)}
    for x in (os.getenv("TELEGRAM_AMIGOS") or "").replace(";", ",").split(","):
        x = x.strip()
        if x.isascii() and x.isdigit():
            ids.add(int(x))
        elif x:
            log.warning("TELEGRAM_AMIGOS tiene un valor que no es un número de usuario: se ignora")
    return ids


def configuracion():
    token = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    usuario = (os.getenv("TELEGRAM_USER_ID") or "").strip()
    if not token:
        sys.exit("Falta TELEGRAM_BOT_TOKEN en .env")
    if not usuario.isdigit():
        sys.exit("TELEGRAM_USER_ID en .env debe ser tu número de usuario, no tu @nombre")
    return token, permitidos(usuario)


def revisar_resultados():
    try:
        n = registro.actualizar_resultados()
    except Exception:
        log.exception("Error al revisar resultados")
        return
    if n:
        log.info("Resultados: %d picks cerrados", n)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    token, usuarios = configuracion()
    tg = Telegram(token)
    try:
        log.info("Conectado como @%s. Ctrl+C para parar.", tg.llamar("getMe")["username"])
    except ErrorTelegram as e:
        sys.exit(f"No pude conectar con Telegram: {e}")
    if tg.llamar("getWebhookInfo")["url"]:
        sys.exit("El bot ya está funcionando en Render: no hace falta abrirlo aquí.")
    try:
        tg.llamar("setMyCommands", commands=COMANDOS)
    except ErrorTelegram as e:
        log.warning("No pude registrar el menú de comandos: %s", e)
    offset = 0
    proxima_revision = 0.0
    while True:
        if time.monotonic() >= proxima_revision:
            revisar_resultados()
            proxima_revision = time.monotonic() + CADA_CUANTO
        try:
            updates = tg.llamar("getUpdates", espera=65, offset=offset, timeout=50, allowed_updates=["message", "callback_query"])
        except ErrorTelegram as e:
            log.warning("%s. Reintento en 5 s", e)
            time.sleep(5)
            continue
        for u in updates:
            offset = u["update_id"] + 1
            try:
                atender(tg, u, usuarios)
            except ErrorTelegram as e:
                log.error("No pude responder: %s", e)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("Bot detenido.")

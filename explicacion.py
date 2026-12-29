"""
Explicacion de cada pick. El codigo escribe frases con datos reales y Groq solo elige
cuales explican mejor cada pick. Groq nunca aporta texto, asi que no puede inventar nada.
"""
import json
import logging
import os

from dotenv import load_dotenv
from groq import Groq

load_dotenv()
log = logging.getLogger(__name__)

MODELO = "openai/gpt-oss-120b"
MAX_FRASES = 3

PROMPT = """Un modelo de Poisson ya eligió estos picks de fútbol. Para cada uno, elige las 2 o 3 frases
que mejor lo explican, por orden de importancia. Cubre goles, forma reciente y local/visitante cuando puedas,
e incluye una frase que vaya en contra del pick si la hay.
Responde solo un objeto JSON: cada clave de "picks" con una lista de identificadores de sus frases.

"""


def _ultimos(h):
    u = h["ultimos_partidos"]
    v, e, d = (sum(1 for x in u if x["resultado"] == r) for r in "VED")
    gf, gc = (sum(int(x["marcador"].split("-")[i]) for x in u) for i in (0, 1))
    return f"{h['equipo']} en sus últimos {len(u)}: {v}V {e}E {d}D, con {gf} goles a favor y {gc} en contra."


def frases(clave, a):
    """{identificador: frase verificada} para un pick. El orden es el de preferencia sin IA."""
    l, v = a["hechos"]["local"], a["hechos"]["visitante"]
    campo = {
        f"campo_{lado}": f"{h['equipo']} {h['juega']}: {h['balance_en_esa_condicion']}, "
                         f"{h['goles_a_favor_en_esa_condicion']} goles a favor y "
                         f"{h['goles_en_contra_en_esa_condicion']} en contra por partido."
        for lado, h in (("local", l), ("visitante", v))}
    forma = {"forma_local": _ultimos(l), "forma_visitante": _ultimos(v)}
    goles = {
        f"goles_{lado}": f"{h['equipo']} promedia {h['goles_a_favor_por_partido']} goles a favor y "
                         f"{h['goles_en_contra_por_partido']} en contra en la temporada."
        for lado, h in (("local", l), ("visitante", v))}
    if clave in ("1", "X", "2"):
        return {**campo, **forma, **goles}
    campo_dato, que = (("partidos_ambos_anotan", "Ambos anotaron") if clave in ("si", "no")
                       else ("partidos_mas_de_2.5", "Hubo más de 2.5 goles"))
    frecuencia = {"frecuencia": f"{que} en {l[campo_dato]} de {l['partidos']} partidos de {l['equipo']} "
                                f"y en {v[campo_dato]} de {v['partidos']} de {v['equipo']}."}
    return {**frecuencia, **campo, **forma, **goles}


def _preguntar_groq(datos):
    cliente = Groq(api_key=os.getenv("GROQ_API_KEY"), timeout=25, max_retries=1)
    r = cliente.chat.completions.create(
        model=MODELO,
        messages=[{"role": "user", "content": PROMPT + json.dumps(datos, ensure_ascii=False)}],
        max_tokens=2000,
        temperature=0.2,
        reasoning_effort="low",
        response_format={"type": "json_object"},
    )
    return json.loads(r.choices[0].message.content)


def explicar(a, preguntar=_preguntar_groq):
    """{clave: texto}. Si Groq falla o responde algo raro, usa las primeras frases."""
    p = a["poisson"]
    opciones = {k["clave"]: frases(k["clave"], a) for k in a["picks"]}
    try:
        elegidas = preguntar({"picks": {
            k["clave"]: {"pick": k["pick"], "probabilidad_%": k["probabilidad"], "frases": opciones[k["clave"]]}
            for k in a["picks"]}})
        if not isinstance(elegidas, dict):
            elegidas = {}
    except Exception as e:
        log.warning("Groq no disponible (%s): elijo las frases sin IA", type(e).__name__)
        elegidas = {}
    salida = {}
    for clave, disponibles in opciones.items():
        ids = elegidas.get(clave)
        ids = [i for i in ids if isinstance(i, str) and i in disponibles] if isinstance(ids, list) else []
        ids = list(dict.fromkeys(ids))[:MAX_FRASES] or list(disponibles)[:MAX_FRASES]
        inicio = (f"El modelo espera {p['lambda_local']} goles de {a['local']} y {p['lambda_visita']} de "
                  f"{a['visitante']}.")
        salida[clave] = " ".join([inicio] + [disponibles[i] for i in ids])
    return salida


def porque_corto(clave, a):
    """El motivo de un pick en una linea, sin IA."""
    l, v, p = a["hechos"]["local"], a["hechos"]["visitante"], a["poisson"]
    if clave in ("1", "X", "2"):
        return f"Local en casa: {l['balance_en_esa_condicion']}. Visitante fuera: {v['balance_en_esa_condicion']}."
    if clave in ("si", "no"):
        return (f"Goles esperados: {p['lambda_local']} - {p['lambda_visita']}. Ambos anotaron en "
                f"{l['partidos_ambos_anotan']}/{l['partidos']} y {v['partidos_ambos_anotan']}/{v['partidos']} partidos.")
    return (f"Se esperan {p['goles_esperados_total']} goles. Hubo más de 2.5 en "
            f"{l['partidos_mas_de_2.5']}/{l['partidos']} y {v['partidos_mas_de_2.5']}/{v['partidos']} partidos.")

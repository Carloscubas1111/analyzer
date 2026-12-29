"""Texto del analisis de la web. Todo sale de los datos: Groq solo elige frases (ver explicacion.py)."""
from explicacion import explicar
from modelo import resumen_forma
from picks import POCOS_PARTIDOS, elegir_picks


def _estado(s):
    m = s["momento"]
    texto = f"**{s['equipo']}**: nivel {s['nivel'].lower()}, momento {m['estado'].lower()}. {m['nota']}."
    if s["calendario"] < 0.85:
        texto += " Viene de rivales flojos: sus números pueden estar inflados."
    elif s["calendario"] > 1.15:
        texto += " Viene de rivales duros: puede ser mejor de lo que dicen sus números."
    return texto


def _riesgos(s1, s2, picks):
    r = [f"Pocos datos de {s['equipo']} ({s['partidos']} partidos): probabilidades poco fiables."
         for s in (s1, s2) if s["partidos"] < POCOS_PARTIDOS]
    claves = {k["clave"] for k in picks}
    if {"over", "si"} <= claves or {"under", "no"} <= claves:
        r.append("El pick de goles y el de ambos anotan suelen acertar o fallar juntos: no cuentan como dos apuestas "
                 "independientes.")
    r.append("El modelo no conoce lesiones, sanciones, alineaciones ni rotaciones.")
    return r


def redactar_informe(local, visitante, s1, s2, poisson, explicar=explicar):
    p = poisson
    picks, _ = elegir_picks(p, {}, local, visitante)
    textos = explicar({"local": local, "visitante": visitante, "poisson": p, "picks": picks,
                       "hechos": {"local": resumen_forma(s1, True), "visitante": resumen_forma(s2, False)}})
    secciones = [
        "## 📊 Lectura del Modelo\n"
        f"El modelo espera {p['lambda_local']} goles de {local} y {p['lambda_visita']} de {visitante} "
        f"({p['goles_esperados_total']} en total).\n"
        f"Gana {local}: {p['p_gana_local']}% · Empate: {p['p_empate']}% · Gana {visitante}: {p['p_gana_visita']}%",
        f"## 🔥 Estado de los Equipos\n{_estado(s1)}\n{_estado(s2)}",
        "## 🎯 Picks\n" + "\n\n".join(
            f"**{i}. {k['pick']}** ({k['mercado']}) — {k['probabilidad']}%\n{textos[k['clave']]}"
            for i, k in enumerate(picks, 1)),
        "## 🎲 Marcadores Más Probables\n" + " · ".join(f"{m} ({pct}%)" for m, pct in p["top_marcadores"][:3]),
        "## ⚠️ Factores de Riesgo\n" + "\n".join("- " + r for r in _riesgos(s1, s2, picks)),
    ]
    return "\n\n".join(secciones)

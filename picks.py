"""Elige los picks a partir del Poisson y reune los datos reales que los respaldan."""
from modelo import (calc_strength_table, calcular_poisson, resumen_forma, get_liga_promedios, get_stats)
from datos import LIGAS, build_team_matches
from partidos import ErrorConsulta

MIN_PARTIDOS = 3       # por debajo no se calcula
POCOS_PARTIDOS = 8     # por debajo se avisa

# mercado -> [(clave de cuota, clave de probabilidad en calcular_poisson)]
MERCADOS = {
    "1X2": [("1", "p_gana_local"), ("X", "p_empate"), ("2", "p_gana_visita")],
    "BTTS": [("si", "p_btts_si"), ("no", "p_btts_no")],
    "Over/Under 2.5": [("over", "p_over25"), ("under", "p_under25")],
}


def nombre_opcion(clave, local, visitante):
    return {"1": f"Gana {local}", "X": "Empate", "2": f"Gana {visitante}",
            "si": "Ambos anotan: Sí", "no": "Ambos anotan: No",
            "over": "Más de 2.5 goles", "under": "Menos de 2.5 goles"}[clave]


def valor_esperado(prob_pct, cuota):
    return prob_pct / 100 * cuota - 1


def elegir_picks(poisson, cuotas, local, visitante):
    """
    Un pick por mercado (el resultado mas probable), para que no se contradigan.
    Con cuota se ordenan por valor esperado; sin cuota, por probabilidad.
    Devuelve (picks, otras), donde 'otras' son las cuotas dadas que no son pick.
    """
    picks, otras = [], []
    for mercado, opciones in MERCADOS.items():
        elegida = max(opciones, key=lambda o: poisson[o[1]])
        for clave, campo in opciones:
            cuota = cuotas.get(clave)
            fila = {"mercado": mercado, "clave": clave, "pick": nombre_opcion(clave, local, visitante),
                    "probabilidad": poisson[campo], "cuota": cuota,
                    "ev": valor_esperado(poisson[campo], cuota) if cuota else None}
            if clave == elegida[0]:
                picks.append(fila)
            elif cuota:
                otras.append(fila)
    picks.sort(key=lambda p: (p["ev"] is None, -(p["ev"] if p["ev"] is not None else p["probabilidad"])))
    return picks, otras


def analizar(partido, matches, cuotas):
    """partido: salida de partidos.resolver. matches: todos los de esa liga."""
    local, visitante = partido["local"], partido["visitante"]
    terminados = [m for m in matches if m["status"] == "FINISHED"]
    team_map = build_team_matches(terminados)
    for equipo in (local, visitante):
        n = len(team_map.get(equipo, []))
        if n < MIN_PARTIDOS:
            raise ErrorConsulta(f"Faltan datos: {equipo} solo tiene {n} partidos terminados en "
                                f"{LIGAS[partido['liga']]} esta temporada (mínimo {MIN_PARTIDOS}).")

    liga_avg = get_liga_promedios(terminados)
    strength = calc_strength_table(team_map, liga_avg)
    s1 = get_stats(local, team_map, strength)
    s2 = get_stats(visitante, team_map, strength)
    poisson = calcular_poisson(s1, s2, liga_avg)
    if not poisson:
        raise ErrorConsulta("Faltan datos de la liga para calcular el modelo.")

    avisos = list(partido["avisos"])
    for s in (s1, s2):
        if s["partidos"] < POCOS_PARTIDOS:
            avisos.append(f"Pocos datos de {s['equipo']}: {s['partidos']} partidos. Probabilidades poco fiables.")
    if not s1["partidos_local"]:
        avisos.append(f"{local} aún no ha jugado en casa en esta competición.")
    if not s2["partidos_visita"]:
        avisos.append(f"{visitante} aún no ha jugado fuera en esta competición.")

    picks, otras = elegir_picks(poisson, cuotas, local, visitante)
    return {**partido, "avisos": avisos, "fuente": "goles", "poisson": poisson, "picks": picks, "otras": otras,
            "hechos": {"local": resumen_forma(s1, en_casa=True),
                       "visitante": resumen_forma(s2, en_casa=False)}}

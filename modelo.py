"""Ratings, estadisticas y modelo de Poisson. Sin red ni IA: solo calculos."""
import math

VERSION = "poisson-2"  # se guarda con cada pick: cambiarla al modificar el modelo

DECAY = 0.90
VENTANA_RECIENTE = 6
# Los cuatro valores siguientes se calibraron con las temporadas 2023 y 2024 de las
# cinco grandes ligas y se validaron con 2025 y 2026 (partidos no usados al calibrar).
PESO_RECIENTE = 0.10     # peso de los ultimos partidos frente a la temporada
PARTIDOS_LASTRE = 8.0   # regresion a la media: con n partidos el rating pesa n/(n+lastre)
PESO_CAMPO = 0.10       # cuanto cuenta el rendimiento propio en casa/fuera
PESO_TOTAL = 0.40        # cuanto se aleja el total de goles de la media de la liga
# Correccion de Dixon-Coles para 0-0, 1-0, 0-1 y 1-1. Apagada (0 = Poisson puro): el valor
# optimo en 2023-2024 (-0.14) no mejoro 1X2 ni BTTS en conjunto en 2025-2026.
# Al activarla, cambiar VERSION.
RHO = 0.0
MAX_GOLES = 16          # tamano de la matriz de marcadores


def goles_90(m):
    """
    Marcador a los 90 minutos. En football-data 'fullTime' incluye la prorroga y los
    penales de la tanda; 'regularTime' solo viene en esos partidos.
    """
    s = m["score"]
    marcador = s.get("regularTime") or s["fullTime"]
    return marcador["home"], marcador["away"]


def get_liga_promedios(matches):
    total = 0
    gl = 0
    gv = 0
    for m in matches:
        hg, ag = goles_90(m)
        if hg is None or ag is None:
            continue
        total += 1
        gl += hg
        gv += ag
    if total == 0:
        return {"avg_local": 1.50, "avg_visita": 1.20, "gpg": 1.35, "partidos": 0}
    avg_local = gl / total
    avg_visita = gv / total
    return {
        "avg_local": round(avg_local, 3),
        "avg_visita": round(avg_visita, 3),
        "gpg": round((avg_local + avg_visita) / 2, 3),
        "partidos": total
    }


def _crudo(ms, strength, gpg, usar_decay):
    """
    Goles a favor y en contra ajustados por la calidad del rival.
    Devuelve valores en goles por partido (misma escala que gpg).
    """
    if not ms:
        return gpg, gpg
    n = len(ms)
    gf = 0.0
    gc = 0.0
    peso = 0.0
    for i, m in enumerate(ms):
        w = (DECAY ** (n - 1 - i)) if usar_decay else 1.0
        opp = strength.get(m["rival"], {"ataque": 1.0, "defensa": 1.0})
        # dividir por el rating del rival: meterle a una defensa floja vale menos
        gf += (m["gf"] / max(opp["defensa"], 0.5)) * w
        gc += (m["gc"] / max(opp["ataque"], 0.5)) * w
        peso += w
    if peso == 0:
        return gpg, gpg
    return gf / peso, gc / peso


def _normalizar(valores, objetivo=1.0):
    """Escala un dict para que su media sea exactamente 'objetivo'."""
    if not valores:
        return {}
    media = sum(valores.values()) / len(valores)
    if media <= 0:
        return {k: objetivo for k in valores}
    factor = objetivo / media
    return {k: v * factor for k, v in valores.items()}


def calc_strength_table(team_map, liga_avg, iteraciones=5):
    """
    Ratings de ataque/defensa normalizados a media 1.0 de la liga.
    Aplica regresion a la media: con pocos partidos el rating tiende a 1.0.
    """
    gpg = liga_avg["gpg"]
    strength = {t: {"ataque": 1.0, "defensa": 1.0} for t in team_map}

    for _ in range(iteraciones):
        at_temp, df_temp, at_rec, df_rec = {}, {}, {}, {}

        for team, ms in team_map.items():
            a_s, d_s = _crudo(ms, strength, gpg, usar_decay=False)
            a_r, d_r = _crudo(ms[-VENTANA_RECIENTE:], strength, gpg, usar_decay=True)
            at_temp[team] = a_s
            df_temp[team] = d_s
            at_rec[team] = a_r
            df_rec[team] = d_r

        at_temp = _normalizar(at_temp)
        df_temp = _normalizar(df_temp)
        at_rec = _normalizar(at_rec)
        df_rec = _normalizar(df_rec)

        mezcla_at, mezcla_df = {}, {}
        for team, ms in team_map.items():
            n = len(ms)
            # peso de la evidencia: mas partidos = el rating se aleja mas de 1.0
            shrink = n / (n + PARTIDOS_LASTRE)

            a = (1 - PESO_RECIENTE) * at_temp[team] + PESO_RECIENTE * at_rec[team]
            d = (1 - PESO_RECIENTE) * df_temp[team] + PESO_RECIENTE * df_rec[team]

            # regresion a la media
            mezcla_at[team] = 1.0 + shrink * (a - 1.0)
            mezcla_df[team] = 1.0 + shrink * (d - 1.0)

        mezcla_at = _normalizar(mezcla_at)
        mezcla_df = _normalizar(mezcla_df)

        nuevo = {}
        for team in team_map:
            nuevo[team] = {
                "ataque": round(max(0.45, min(mezcla_at[team], 2.0)), 3),
                "defensa": round(max(0.45, min(mezcla_df[team], 2.0)), 3),
                "ataque_temporada": round(at_temp[team], 3),
                "defensa_temporada": round(df_temp[team], 3),
                "ataque_reciente": round(at_rec[team], 3),
                "defensa_reciente": round(df_rec[team], 3),
                "partidos": len(team_map[team])
            }
        strength = nuevo

    return strength

def clasificar_momento(s):
    if s.get("partidos", 0) < 4:
        return {"estado": "Muestra corta", "delta": 0.0,
                "nota": "Pocos partidos, el rating es poco fiable"}
    nivel_temp = s["ataque_temporada"] - s["defensa_temporada"]
    nivel_rec = s["ataque_reciente"] - s["defensa_reciente"]
    delta = round(nivel_rec - nivel_temp, 2)
    if delta <= -0.45:
        return {"estado": "En crisis", "delta": delta, "nota": "Rinde muy por debajo de su nivel de temporada"}
    if delta <= -0.18:
        return {"estado": "A la baja", "delta": delta, "nota": "Viene cayendo respecto a su nivel habitual"}
    if delta >= 0.45:
        return {"estado": "En racha", "delta": delta, "nota": "Rinde muy por encima de su nivel de temporada"}
    if delta >= 0.18:
        return {"estado": "En alza", "delta": delta, "nota": "Mejorando respecto a su nivel habitual"}
    return {"estado": "Estable", "delta": delta, "nota": "Rinde en línea con su nivel de temporada"}


def etiqueta_nivel(s):
    nivel = s["ataque"] - s["defensa"]
    if nivel >= 0.55:
        return "Élite"
    if nivel >= 0.22:
        return "Fuerte"
    if nivel >= -0.05:
        return "Medio-alto"
    if nivel >= -0.30:
        return "Medio-bajo"
    return "Débil"


def calidad_calendario(ms, strength):
    if not ms:
        return 1.0
    n = len(ms)
    total = 0.0
    peso = 0.0
    for i, m in enumerate(ms):
        w = DECAY ** (n - 1 - i)
        opp = strength.get(m["rival"], {"ataque": 1.0, "defensa": 1.0})
        total += (opp["ataque"] / max(opp["defensa"], 0.4)) * w
        peso += w
    return round(total / peso, 2) if peso > 0 else 1.0


def get_stats(team_name, team_map, strength):
    ms = team_map.get(team_name)
    if not ms:
        return None
    total = len(ms)

    ht = [m for m in ms if m["ht_gf"] is not None]
    ht_total = len(ht)
    ht_over05 = sum(1 for m in ht if (m["ht_gf"] or 0) + (m["ht_gc"] or 0) > 0.5)
    ht_gana = sum(1 for m in ht if (m["ht_gf"] or 0) > (m["ht_gc"] or 0))
    ht_gf = sum((m["ht_gf"] or 0) for m in ht)

    locales = [m for m in ms if m["local"]]
    visitas = [m for m in ms if not m["local"]]
    s = strength.get(team_name, {"ataque": 1.0, "defensa": 1.0})

    return {
        "equipo": team_name,
        "partidos": total,
        "victorias": sum(1 for m in ms if m["gf"] > m["gc"]),
        "empates": sum(1 for m in ms if m["gf"] == m["gc"]),
        "derrotas": sum(1 for m in ms if m["gf"] < m["gc"]),
        "avg_gf": round(sum(m["gf"] for m in ms) / total, 2),
        "avg_gc": round(sum(m["gc"] for m in ms) / total, 2),
        "btts": sum(1 for m in ms if m["gf"] > 0 and m["gc"] > 0),
        "btts_no": sum(1 for m in ms if m["gf"] == 0 or m["gc"] == 0),
        "over15": sum(1 for m in ms if m["gf"] + m["gc"] > 1.5),
        "over25": sum(1 for m in ms if m["gf"] + m["gc"] > 2.5),
        "over35": sum(1 for m in ms if m["gf"] + m["gc"] > 3.5),
        "under25": sum(1 for m in ms if m["gf"] + m["gc"] < 2.5),
        "partidos_local": len(locales),
        "partidos_visita": len(visitas),
        "gana_local": sum(1 for m in locales if m["gf"] > m["gc"]),
        "empata_local": sum(1 for m in locales if m["gf"] == m["gc"]),
        "pierde_local": sum(1 for m in locales if m["gf"] < m["gc"]),
        "gana_visita": sum(1 for m in visitas if m["gf"] > m["gc"]),
        "empata_visita": sum(1 for m in visitas if m["gf"] == m["gc"]),
        "pierde_visita": sum(1 for m in visitas if m["gf"] < m["gc"]),
        "avg_gf_local": round(sum(m["gf"] for m in locales) / len(locales), 2) if locales else 0,
        "avg_gc_local": round(sum(m["gc"] for m in locales) / len(locales), 2) if locales else 0,
        "avg_gf_visita": round(sum(m["gf"] for m in visitas) / len(visitas), 2) if visitas else 0,
        "avg_gc_visita": round(sum(m["gc"] for m in visitas) / len(visitas), 2) if visitas else 0,
        "btts_local_pct": round(sum(1 for m in locales if m["gf"] > 0 and m["gc"] > 0) / len(locales) * 100, 1) if locales else 0,
        "btts_visita_pct": round(sum(1 for m in visitas if m["gf"] > 0 and m["gc"] > 0) / len(visitas) * 100, 1) if visitas else 0,
        "over25_local_pct": round(sum(1 for m in locales if m["gf"] + m["gc"] > 2.5) / len(locales) * 100, 1) if locales else 0,
        "over25_visita_pct": round(sum(1 for m in visitas if m["gf"] + m["gc"] > 2.5) / len(visitas) * 100, 1) if visitas else 0,
        "ht_over05_pct": round(ht_over05 / ht_total * 100, 1) if ht_total else 0,
        "ht_gana_pct": round(ht_gana / ht_total * 100, 1) if ht_total else 0,
        "ht_avg_gf": round(ht_gf / ht_total, 2) if ht_total else 0,
        "rating_ataque": s["ataque"],
        "rating_defensa": s["defensa"],
        "rating_ataque_temporada": s.get("ataque_temporada", s["ataque"]),
        "rating_defensa_temporada": s.get("defensa_temporada", s["defensa"]),
        "rating_ataque_reciente": s.get("ataque_reciente", s["ataque"]),
        "rating_defensa_reciente": s.get("defensa_reciente", s["defensa"]),
        "nivel": etiqueta_nivel(s),
        "momento": clasificar_momento(s),
        "calendario": calidad_calendario(ms, strength),
        "ultimos5": ms[-5:],
        "todos": ms
    }


def poisson_pmf(k, lam):
    if lam <= 0:
        return 1.0 if k == 0 else 0.0
    return (lam ** k) * math.exp(-lam) / math.factorial(k)


def calcular_poisson(s1, s2, liga_avg):
    base_local = liga_avg["avg_local"]
    base_visita = liga_avg["avg_visita"]
    if base_local <= 0 or base_visita <= 0:
        return None

    # Se compara con la media de su misma condicion: base_local y base_visita ya
    # incluyen la ventaja de campo y no hay que contarla otra vez.
    mod_local = 1.0
    mod_visita = 1.0
    if s1["partidos_local"] >= 3:
        mod_local = 1 + PESO_CAMPO * ((s1["avg_gf_local"] / base_local) - 1)
    if s2["partidos_visita"] >= 3:
        mod_visita = 1 + PESO_CAMPO * ((s2["avg_gf_visita"] / base_visita) - 1)
    mod_local = max(0.7, min(mod_local, 1.5))
    mod_visita = max(0.7, min(mod_visita, 1.5))

    lambda_local = s1["rating_ataque"] * s2["rating_defensa"] * base_local * mod_local
    lambda_visita = s2["rating_ataque"] * s1["rating_defensa"] * base_visita * mod_visita

    # El total de goles de un partido es mucho menos predecible que quien es mejor:
    # se acerca a la media de la liga conservando la proporcion entre ambos equipos.
    media = base_local + base_visita
    total = lambda_local + lambda_visita
    factor = (media + PESO_TOTAL * (total - media)) / total
    lambda_local *= factor
    lambda_visita *= factor

    lambda_local = max(0.25, min(lambda_local, 5.0))
    lambda_visita = max(0.25, min(lambda_visita, 5.0))

    N = MAX_GOLES
    matriz = [[poisson_pmf(i, lambda_local) * poisson_pmf(j, lambda_visita) for j in range(N)] for i in range(N)]
    matriz[0][0] *= 1 - lambda_local * lambda_visita * RHO
    matriz[0][1] *= 1 + lambda_local * RHO
    matriz[1][0] *= 1 + lambda_visita * RHO
    matriz[1][1] *= 1 - RHO
    total = sum(map(sum, matriz))
    matriz = [[p / total for p in fila] for fila in matriz]

    p_local = sum(matriz[i][j] for i in range(N) for j in range(N) if i > j)
    p_empate = sum(matriz[i][i] for i in range(N))
    p_visita = sum(matriz[i][j] for i in range(N) for j in range(N) if i < j)
    p_over05 = 1 - matriz[0][0]
    p_over15 = sum(matriz[i][j] for i in range(N) for j in range(N) if i + j > 1.5)
    p_over25 = sum(matriz[i][j] for i in range(N) for j in range(N) if i + j > 2.5)
    p_over35 = sum(matriz[i][j] for i in range(N) for j in range(N) if i + j > 3.5)
    p_btts = sum(matriz[i][j] for i in range(1, N) for j in range(1, N))

    marcadores = sorted(
        [(f"{i}-{j}", round(matriz[i][j] * 100, 2)) for i in range(N) for j in range(N)],
        key=lambda x: x[1], reverse=True
    )[:5]

    return {
        "lambda_local": round(lambda_local, 2),
        "lambda_visita": round(lambda_visita, 2),
        "goles_esperados_total": round(lambda_local + lambda_visita, 2),
        "p_gana_local": round(p_local * 100, 1),
        "p_empate": round(p_empate * 100, 1),
        "p_gana_visita": round(p_visita * 100, 1),
        "p_1x": round((p_local + p_empate) * 100, 1),
        "p_x2": round((p_empate + p_visita) * 100, 1),
        "p_12": round((p_local + p_visita) * 100, 1),
        "p_over05": round(p_over05 * 100, 1),
        "p_over15": round(p_over15 * 100, 1),
        "p_over25": round(p_over25 * 100, 1),
        "p_over35": round(p_over35 * 100, 1),
        "p_under15": round((1 - p_over15) * 100, 1),
        "p_under25": round((1 - p_over25) * 100, 1),
        "p_under35": round((1 - p_over35) * 100, 1),
        "p_btts_si": round(p_btts * 100, 1),
        "p_btts_no": round((1 - p_btts) * 100, 1),
        "top_marcadores": marcadores,
        "liga_avg_local": base_local,
        "liga_avg_visita": base_visita
    }


def mejor_pick_poisson(p, equipo1, equipo2):
    """
    Elige el mercado con mayor probabilidad según el modelo de Poisson puro,
    sin pasar por la IA. Evita picks casi-seguros (>85%, mal pagados) y
    picks de monedita (<50%).
    """
    candidatos = [
        (f"Gana {equipo1}", p["p_gana_local"]),
        ("Empate", p["p_empate"]),
        (f"Gana {equipo2}", p["p_gana_visita"]),
        (f"{equipo1} no pierde (1X)", p["p_1x"]),
        (f"{equipo2} no pierde (X2)", p["p_x2"]),
        ("No hay empate (12)", p["p_12"]),
        ("Over 1.5 goles", p["p_over15"]),
        ("Under 1.5 goles", p["p_under15"]),
        ("Over 2.5 goles", p["p_over25"]),
        ("Under 2.5 goles", p["p_under25"]),
        ("Over 3.5 goles", p["p_over35"]),
        ("Under 3.5 goles", p["p_under35"]),
        ("Ambos anotan (BTTS Sí)", p["p_btts_si"]),
        ("Ambos NO anotan (BTTS No)", p["p_btts_no"]),
    ]

    # Solo se descarta lo que sea moneda al aire (<50%); aunque sea mala paga
    # (>85%), si es el mercado más probable según Poisson, se muestra igual.
    validos = [c for c in candidatos if c[1] >= 50]
    if not validos:
        # Si nada llega a 50%, usa el de mayor probabilidad de todas formas
        validos = candidatos

    mejor = max(validos, key=lambda x: x[1])
    return {"pick": mejor[0], "probabilidad": mejor[1]}


def resumen_forma(s, en_casa):
    """Datos reales de un equipo (salida de get_stats) para justificar un pick."""
    lado = "local" if en_casa else "visita"
    return {
        "equipo": s["equipo"],
        "partidos": s["partidos"],
        "goles_a_favor_por_partido": s["avg_gf"],
        "goles_en_contra_por_partido": s["avg_gc"],
        "juega": "en casa" if en_casa else "fuera",
        "balance_en_esa_condicion": f"{s['gana_' + lado]}V {s['empata_' + lado]}E {s['pierde_' + lado]}D",
        "goles_a_favor_en_esa_condicion": s["avg_gf_" + lado],
        "goles_en_contra_en_esa_condicion": s["avg_gc_" + lado],
        "partidos_ambos_anotan": s["btts"],
        "partidos_mas_de_2.5": s["over25"],
        "momento": s["momento"]["estado"],
        "ultimos_partidos": [
            {"rival": m["rival"], "marcador": f"{m['gf']}-{m['gc']}", "campo": "casa" if m["local"] else "fuera",
             "resultado": "V" if m["gf"] > m["gc"] else "E" if m["gf"] == m["gc"] else "D"}
            for m in s["ultimos5"]],
    }

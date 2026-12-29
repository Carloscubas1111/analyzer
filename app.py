import os
import re
from flask import Flask, render_template, request, jsonify
from groq import Groq
from dotenv import load_dotenv
from datetime import datetime

from datos import LIGAS, get_matches, get_equipos, get_proximos, build_team_matches
from modelo import (
    VENTANA_RECIENTE, get_liga_promedios, calc_strength_table, get_stats,
    etiqueta_nivel, calcular_poisson, mejor_pick_poisson
)

load_dotenv()

GROQ_API_KEY = os.getenv("GROQ_API_KEY")

app = Flask(__name__)
client = Groq(api_key=GROQ_API_KEY)


@app.route("/")
def index():
    return render_template("index.html", ligas=LIGAS)


@app.route("/equipos/<codigo>")
def equipos(codigo):
    return jsonify(get_equipos(codigo))


@app.route("/proximos/<codigo>")
def proximos(codigo):
    return jsonify(get_proximos(codigo))


@app.route("/analizar", methods=["POST"])
def analizar():
    data = request.json
    equipo1 = data["equipo1"]
    equipo2 = data["equipo2"]
    codigo = data["liga"]

    matches = get_matches(codigo)
    if not matches:
        return jsonify({"error": "No se pudieron cargar los partidos de la liga"})

    liga_avg = get_liga_promedios(matches)
    team_map = build_team_matches(matches)
    strength = calc_strength_table(team_map, liga_avg)

    s1 = get_stats(equipo1, team_map, strength)
    s2 = get_stats(equipo2, team_map, strength)
    if not s1 or not s2:
        return jsonify({"error": "No se encontraron datos de uno o ambos equipos"})

    poisson = calcular_poisson(s1, s2, liga_avg)
    if not poisson:
        return jsonify({"error": "No se pudo calcular el modelo estadístico"})

    pick_poisson = mejor_pick_poisson(poisson, equipo1, equipo2)

    def rivales_recientes(s):
        out = []
        for m in s["ultimos5"]:
            rs = strength.get(m["rival"], {"ataque": 1.0, "defensa": 1.0})
            out.append(f"{m['rival']} [{etiqueta_nivel(rs)}] {m['gf']}-{m['gc']} ({'Casa' if m['local'] else 'Fuera'})")
        return out

    prompt = f"""
Eres un sharp bettor profesional. INTERPRETAS probabilidades ya calculadas matemáticamente.
No calcules nada tú mismo. No inventes datos. No uses conocimiento previo sobre la reputación
histórica de los equipos: lo único válido es lo que dicen los números de abajo.

SOBRE LOS RATINGS:
Están normalizados a la media de la liga (1.00 = media exacta) y ajustados por la calidad REAL ACTUAL
de los rivales enfrentados. Se basan sobre todo en la temporada; los últimos {VENTANA_RECIENTE} partidos pesan poco.
Ataque > 1.00 = mete más que la media. Defensa > 1.00 = recibe más que la media (peor defensa).
El campo "Momento" compara la forma reciente contra el nivel de temporada del propio equipo.
Un club de nombre grande en estado "En crisis" NO es fuerte ahora: trátalo por sus números actuales.

=== MODELO DE POISSON (verdad matemática del partido) ===
Media de la liga: {poisson['liga_avg_local']} goles del local / {poisson['liga_avg_visita']} del visitante, en {liga_avg['partidos']} partidos

GOLES ESPERADOS:
- {s1['equipo']} (local): {poisson['lambda_local']}
- {s2['equipo']} (visitante): {poisson['lambda_visita']}
- Total: {poisson['goles_esperados_total']}

RESULTADO:
- Gana {s1['equipo']}: {poisson['p_gana_local']}%
- Empate: {poisson['p_empate']}%
- Gana {s2['equipo']}: {poisson['p_gana_visita']}%
- 1X ({s1['equipo']} no pierde): {poisson['p_1x']}%
- X2 ({s2['equipo']} no pierde): {poisson['p_x2']}%
- 12 (no hay empate): {poisson['p_12']}%

GOLES:
- Over 0.5: {poisson['p_over05']}%
- Over 1.5: {poisson['p_over15']}% | Under 1.5: {poisson['p_under15']}%
- Over 2.5: {poisson['p_over25']}% | Under 2.5: {poisson['p_under25']}%
- Over 3.5: {poisson['p_over35']}% | Under 3.5: {poisson['p_under35']}%

AMBOS ANOTAN:
- BTTS Sí: {poisson['p_btts_si']}% | BTTS No: {poisson['p_btts_no']}%

MARCADORES MÁS PROBABLES:
{chr(10).join([f"- {m[0]}: {m[1]}%" for m in poisson['top_marcadores']])}

=== {s1['equipo']} — LOCAL ===
Nivel actual: {s1['nivel']} | Momento: {s1['momento']['estado']} ({s1['momento']['nota']})
Rating ataque: {s1['rating_ataque']} (temporada {s1['rating_ataque_temporada']} → reciente {s1['rating_ataque_reciente']})
Rating defensa: {s1['rating_defensa']} (temporada {s1['rating_defensa_temporada']} → reciente {s1['rating_defensa_reciente']})
Dureza del calendario reciente: {s1['calendario']} (1.00 = media de la liga)
Como local: {s1['gana_local']}V {s1['empata_local']}E {s1['pierde_local']}D en {s1['partidos_local']} partidos
Goles en casa: {s1['avg_gf_local']} a favor / {s1['avg_gc_local']} en contra
Goles totales temporada: {s1['avg_gf']} a favor / {s1['avg_gc']} en contra
Primer tiempo: con goles {s1['ht_over05_pct']}% | ganando al descanso {s1['ht_gana_pct']}%
Últimos 5 (con el nivel real de cada rival):
{chr(10).join(['- ' + x for x in rivales_recientes(s1)])}

=== {s2['equipo']} — VISITANTE ===
Nivel actual: {s2['nivel']} | Momento: {s2['momento']['estado']} ({s2['momento']['nota']})
Rating ataque: {s2['rating_ataque']} (temporada {s2['rating_ataque_temporada']} → reciente {s2['rating_ataque_reciente']})
Rating defensa: {s2['rating_defensa']} (temporada {s2['rating_defensa_temporada']} → reciente {s2['rating_defensa_reciente']})
Dureza del calendario reciente: {s2['calendario']} (1.00 = media de la liga)
Como visitante: {s2['gana_visita']}V {s2['empata_visita']}E {s2['pierde_visita']}D en {s2['partidos_visita']} partidos
Goles fuera: {s2['avg_gf_visita']} a favor / {s2['avg_gc_visita']} en contra
Goles totales temporada: {s2['avg_gf']} a favor / {s2['avg_gc']} en contra
Primer tiempo: con goles {s2['ht_over05_pct']}% | ganando al descanso {s2['ht_gana_pct']}%
Últimos 5 (con el nivel real de cada rival):
{chr(10).join(['- ' + x for x in rivales_recientes(s2)])}

REGLAS PARA LOS PICKS:
REGLAS PARA LOS PICKS:
1. NUNCA incluyas picks por encima del 85%. Son casi certezas, las casas los pagan a cuota ridicula
   y no aportan valor. Over 0.5 goles queda PROHIBIDO salvo que baje de 85%.
2. NUNCA des dos picks que se contradicen entre si. Prohibido en el mismo analisis:
   - 1X junto con X2 (uno dice que el local no pierde, el otro que el visitante no pierde)
   - 1X junto con "gana el visitante", ni X2 junto con "gana el local"
   - 12 junto con cualquier doble oportunidad que incluya el empate
   - Over y Under de la misma linea
   - BTTS Si junto con BTTS No
   Si dos picks se pisan, deja solo el que tenga mayor probabilidad.
3. Prefiere picks INDEPENDIENTES entre si. Over 1.5, Over 2.5 y BTTS Si suelen caer juntos:
   si incluyes mas de uno de ese grupo, advierte que estan correlacionados y no son apuestas separadas.
4. Confianza Alta solo entre 65% y 85%. Media entre 55% y 64%. Baja entre 50% y 54%.
5. Nunca recomiendes un pick por debajo del 50%.
6. Da ENTRE 2 Y 5 PICKS. Si solo hay 2 o 3 que cumplan todas las reglas, da 2 o 3 y ya.
   Es mejor dar 2 picks solidos que rellenar hasta 5 con basura. No inventes picks para llenar el formato.
7. Cada pick cita el porcentaje exacto de Poisson que lo respalda.
8. Si un equipo esta "En crisis" o "A la baja", dilo y considera que es mas debil de lo que sugiere su nombre.
9. Si un equipo enfrento un calendario muy blando (calendario < 0.85), advierte que sus numeros estan inflados.
10. Menciona primer tiempo solo si algun equipo supera 60% en ht_over05_pct o ht_gana_pct.
11. Ordena los picks de mayor a menor probabilidad.
12. Si los goles esperados de Poisson contradicen los promedios de temporada de algun equipo, dilo en Factores de Riesgo.

Responde en español con este formato EXACTO:

## 📊 Lectura del Modelo
[Qué dicen los goles esperados y las probabilidades principales. Máximo 4 líneas.]

## 🔥 Estado Real de los Equipos
[Usa el campo Momento y la dureza de calendario. Señala si algún equipo está sobrevalorado o infravalorado por su nombre. Máximo 4 líneas.]

## ⚽ Análisis de Goles
[Compara Over/Under citando porcentajes. Di cuál es el escenario más probable.]

## 🔄 Forma y Contexto
[Contrasta la forma reciente con el modelo. ¿Se confirman o se contradicen?]

## 🎯 Picks Recomendados
[Entre 2 y 5 picks. Solo los que cumplan TODAS las reglas. No rellenes para llegar a 5.]

Pick 1 — [Mercado]: [Pick exacto] | Probabilidad: [X%] | Confianza: [Alto/Medio/Bajo] | Razón: [1 línea]
Pick 2 — [Mercado]: [Pick exacto] | Probabilidad: [X%] | Confianza: [Alto/Medio/Bajo] | Razón: [1 línea]
[Agrega Pick 3, 4 y 5 SOLO si hay material real que cumpla las reglas]

Si dos o más picks están correlacionados (caen juntos), añade esta línea al final:
⚠️ Nota: los picks [X] y [Y] están correlacionados, no cuentan como apuestas independientes.
## 🎲 Marcador Más Probable
[Top 3 de marcadores con sus porcentajes]

## ⚠️ Factores de Riesgo
[Qué podría invalidar el modelo. Máximo 2 líneas.]

## 📝 Conclusión
[2 líneas con el pick más sólido y su respaldo matemático.]
"""

    response = client.chat.completions.create(
        model="openai/gpt-oss-120b",
        messages=[{"role": "user", "content": prompt}],
        max_tokens=2500,
        temperature=0.3
    )

    analisis = response.choices[0].message.content

    os.makedirs("analisis", exist_ok=True)
    fecha = datetime.now().strftime("%Y%m%d_%H%M%S")
    # Fuera los caracteres que no valen en un nombre de archivo (FK Bodø/Glimt)
    base = re.sub(r'[\\/:*?"<>|\s]+', "_", f"{equipo1}_vs_{equipo2}")
    nombre = f"analisis/{base}_{fecha}.txt"
    with open(nombre, "w", encoding="utf-8") as f:
        f.write(analisis)

    return jsonify({
        "analisis": analisis,
        "stats1": s1,
        "stats2": s2,
        "poisson": poisson,
        "pick_poisson": pick_poisson,
        "archivo": nombre
    })


if __name__ == "__main__":
    # Solo este PC. Para abrirla desde otro dispositivo de tu red: WEB_HOST=0.0.0.0 en .env.
    # Sin debug: el depurador de Flask permite ejecutar codigo a quien llegue a la pagina.
    app.run(host=os.getenv("WEB_HOST", "127.0.0.1"))
import os
import re
from flask import Flask, render_template, request, jsonify
from dotenv import load_dotenv
from datetime import datetime

import webhook
from datos import LIGAS, get_matches, get_equipos, get_proximos, build_team_matches
from informe import redactar_informe
from modelo import get_liga_promedios, calc_strength_table, get_stats, calcular_poisson, mejor_pick_poisson

load_dotenv()

app = Flask(__name__)
webhook.registrar(app)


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

    analisis = redactar_informe(equipo1, equipo2, s1, s2, poisson)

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
    # En Render (que define RENDER y PORT) tiene que escuchar hacia fuera para funcionar.
    host = os.getenv("WEB_HOST") or ("0.0.0.0" if os.getenv("RENDER") else "127.0.0.1")
    app.run(host=host, port=int(os.getenv("PORT", "5000")))
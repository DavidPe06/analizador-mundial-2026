"""
=============================================================
  ANALIZADOR DE PARTIDOS - MUNDIAL 2026
  GitHub Dataset + ESPN API (cuotas + stats en vivo)
  Matriz de Poisson · Tiros · Corners · Faltas · Tarjetas
=============================================================
"""

import requests
import pandas as pd
import json, sys, os, math, time
from datetime import datetime, timedelta
from colorama import Fore, Style, init
from tabulate import tabulate

init(autoreset=True)

# ────────────────────────────────────────────────────────────
#  CONFIG
# ────────────────────────────────────────────────────────────
GITHUB_RESULTS_URL = "https://raw.githubusercontent.com/martj42/international_results/master/results.csv"
GITHUB_SCORERS_URL = "https://raw.githubusercontent.com/martj42/international_results/master/goalscorers.csv"
ESPN_BASE          = "https://site.api.espn.com/apis/site/v2/sports/soccer/fifa.world"
ESPN_STANDINGS     = "https://site.api.espn.com/apis/v2/sports/soccer/fifa.world/standings"
CACHE_DIR          = ".cache"
HEADERS            = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}

# Stats que scrapeamos de ESPN por partido
STAT_KEYS = [
    "SHOTS", "ON GOAL", "Corner Kicks", "Fouls",
    "Yellow Cards", "Red Cards", "Possession",
    "Passes", "Accurate Passes",
]

os.makedirs(CACHE_DIR, exist_ok=True)

# Saldo del usuario para calcular stakes en Lempiras (configurable en menú)
SALDO_USUARIO = None

# ────────────────────────────────────────────────────────────
#  CONTEXTO DE CLASIFICACIÓN (lo que el Poisson NO puede ver)
# ────────────────────────────────────────────────────────────
# Un equipo ya clasificado puede rotar, jugar relajado, sin presión.
# Un equipo que se juega la vida sale a todo. Esto distorsiona la data
# histórica (que viene de equipos jugando a tope) y el modelo no lo capta.
# Se configura manualmente por partido en el menú (opción C).
#
# Estados posibles por equipo:
#   "clasificado"   → ya está en octavos; puede rotar/relajarse
#   "primero"       → clasificado Y asegurado como 1º; máxima relajación posible
#   "juega_vida"    → necesita resultado sí o sí; máxima motivación
#   "eliminado"     → sin nada en juego; puede relajarse o jugar por orgullo
#   "normal"        → se juega posición/clasificación de forma estándar (default)
CONTEXTO_PARTIDO = {}   # {"equipo_lower": "estado"}



# ────────────────────────────────────────────────────────────
#  UTILIDADES
# ────────────────────────────────────────────────────────────
def american_to_decimal(am):
    try:
        am = float(am)
        return round(1 + am/100, 3) if am > 0 else round(1 + 100/abs(am), 3)
    except:
        return None

def _safe(val):
    try:
        v = float(val)
        return None if (v != v) else v   # NaN check
    except:
        return None

def poisson_prob(lam, k):
    return (lam**k * math.exp(-lam)) / math.factorial(k)


# ────────────────────────────────────────────────────────────
#  DATASET HISTÓRICO (GitHub)
# ────────────────────────────────────────────────────────────
def cargar_dataset():
    cache = f"{CACHE_DIR}/results.csv"
    cache_g = f"{CACHE_DIR}/goalscorers.csv"

    def fresco(p):
        return os.path.exists(p) and (datetime.now().timestamp() - os.path.getmtime(p)) < 86400

    print(f"{Fore.CYAN}📦 Dataset histórico...", end=" ")
    if fresco(cache):
        print(f"{Fore.GREEN}(caché)")
        df = pd.read_csv(cache, parse_dates=["date"])
    else:
        print(f"{Fore.YELLOW}(descargando...)")
        r = requests.get(GITHUB_RESULTS_URL, headers=HEADERS, timeout=30)
        r.raise_for_status()
        with open(cache, "w", encoding="utf-8") as f: f.write(r.text)
        df = pd.read_csv(cache, parse_dates=["date"])
        print(f"  {Fore.GREEN}✓ {len(df):,} partidos")

    if fresco(cache_g):
        goles = pd.read_csv(cache_g)
    else:
        try:
            r2 = requests.get(GITHUB_SCORERS_URL, headers=HEADERS, timeout=30)
            r2.raise_for_status()
            with open(cache_g, "w", encoding="utf-8") as f: f.write(r2.text)
            goles = pd.read_csv(cache_g)
        except:
            goles = pd.DataFrame()
    return df, goles


# ────────────────────────────────────────────────────────────
#  ESPN — PARTIDOS & CUOTAS
# ────────────────────────────────────────────────────────────
def obtener_partidos_hoy():
    hoy = datetime.now().strftime("%Y%m%d")
    try:
        r = requests.get(f"{ESPN_BASE}/scoreboard?dates={hoy}", headers=HEADERS, timeout=10)
        return r.json().get("events", [])
    except:
        return []

def obtener_detalle(event_id):
    try:
        r = requests.get(f"{ESPN_BASE}/summary?event={event_id}", headers=HEADERS, timeout=15)
        return r.json() if r.status_code == 200 else {}
    except:
        return {}

def obtener_cuotas_espn(event_id):
    data   = obtener_detalle(event_id)
    odds_l = data.get("odds", [])
    if not odds_l:
        return {}, None
    odds = odds_l[0]
    prov = odds.get("provider", {}).get("name", "ESPN")

    mercados = {}
    hml = odds.get("homeTeamOdds", {}).get("moneyLine")
    aml = odds.get("awayTeamOdds", {}).get("moneyLine")
    dml = odds.get("drawOdds", {}).get("moneyLine")
    oml = odds.get("overOdds")
    uml = odds.get("underOdds")
    ou  = odds.get("overUnder", 2.5)

    if hml and aml and dml:
        h, x, a = american_to_decimal(hml), american_to_decimal(dml), american_to_decimal(aml)
        if h and x and a:
            mercados["1X2"] = {"1": h, "X": x, "2": a}
    if oml and uml:
        ov, un = american_to_decimal(oml), american_to_decimal(uml)
        if ov and un:
            mercados[f"Over/Under {ou}"] = {"Over": ov, "Under": un}
    return mercados, prov

def buscar_evento_espn(e1, e2, dias=14):
    for d in range(dias):
        fecha = (datetime.today() + timedelta(days=d)).strftime("%Y%m%d")
        try:
            r = requests.get(f"{ESPN_BASE}/scoreboard?dates={fecha}", headers=HEADERS, timeout=10)
            for e in r.json().get("events", []):
                name = e.get("name", "").lower()
                if (e1.lower()[:4] in name or e1.lower() in name) and \
                   (e2.lower()[:4] in name or e2.lower() in name):
                    return e["id"], e["name"]
        except:
            pass
    return None, None


# ────────────────────────────────────────────────────────────
#  ESPN — STATS EN VIVO (tiros, corners, faltas, tarjetas)
# ────────────────────────────────────────────────────────────
def extraer_stats_partido(event_id):
    """Stats de un partido ya jugado desde ESPN boxscore."""
    data  = obtener_detalle(event_id)
    teams = data.get("boxscore", {}).get("teams", [])
    result = {}
    for t in teams:
        name = t["team"]["displayName"]
        raw  = {s["label"]: s["displayValue"] for s in t.get("statistics", [])}
        parsed = {}
        for k in STAT_KEYS:
            v = _safe(raw.get(k))
            if v is not None:
                parsed[k] = v
        if parsed:
            result[name] = parsed
    return result

def obtener_stats_mundiales_todos():
    """
    Descarga stats de TODOS los partidos del Mundial ya jugados.
    Devuelve dict equipo → promedios de stats.
    Usa caché de 6 horas.
    """
    cache_path = f"{CACHE_DIR}/wc_stats.json"
    if os.path.exists(cache_path):
        edad = datetime.now().timestamp() - os.path.getmtime(cache_path)
        if edad < 21600:   # 6 horas
            with open(cache_path) as f:
                return json.load(f)

    print(f"  {Fore.YELLOW}📡 Scrapeando stats del Mundial desde ESPN...", end=" ", flush=True)

    # Buscar partidos jugados (últimos 10 días)
    partidos_ids = []
    for d in range(10):
        fecha = (datetime.today() - timedelta(days=d)).strftime("%Y%m%d")
        try:
            r = requests.get(f"{ESPN_BASE}/scoreboard?dates={fecha}", headers=HEADERS, timeout=10)
            for e in r.json().get("events", []):
                est = e.get("status", {}).get("type", {}).get("description", "")
                if est in ("Final", "Full Time", "FT"):
                    partidos_ids.append(e["id"])
        except:
            pass

    acumulado = {}   # equipo → {stat: [valores]}
    for eid in partidos_ids:
        stats = extraer_stats_partido(eid)
        for equipo, vals in stats.items():
            if equipo not in acumulado:
                acumulado[equipo] = {k: [] for k in STAT_KEYS}
            for k, v in vals.items():
                if k in acumulado[equipo]:
                    acumulado[equipo][k].append(v)

    # Promedios
    promedios = {}
    for equipo, data in acumulado.items():
        promedios[equipo] = {
            k: round(sum(v)/len(v), 2) if v else 0
            for k, v in data.items()
        }
        promedios[equipo]["partidos_wc"] = max(
            len(data[k]) for k in STAT_KEYS if data[k]
        ) if any(data[k] for k in STAT_KEYS) else 0

    with open(cache_path, "w") as f:
        json.dump(promedios, f, indent=2)

    print(f"{Fore.GREEN}✓ ({len(promedios)} equipos)")
    return promedios


def get_stats_equipo(nombre, stats_wc, fallback_gf=None, fallback_gc=None):
    """Busca stats del equipo; si no hay WC data usa fallback del dataset histórico."""
    for key in stats_wc:
        if key.lower() == nombre.lower() or nombre.lower() in key.lower() or key.lower() in nombre.lower():
            return stats_wc[key]
    return {}


# ────────────────────────────────────────────────────────────
#  PARTIDOS DE HOY / MAÑANA / FECHA ESPECÍFICA
# ────────────────────────────────────────────────────────────
def obtener_partidos_fecha(fecha_str):
    """Devuelve eventos del Mundial para una fecha YYYYMMDD."""
    try:
        r = requests.get(f"{ESPN_BASE}/scoreboard?dates={fecha_str}", headers=HEADERS, timeout=10)
        return r.json().get("events", [])
    except:
        return []


def mostrar_partidos_fecha(fecha_label, eventos, mostrar_cuotas_auto=True):
    """Muestra tabla de partidos + cuotas ESPN automáticas si están disponibles."""
    if not eventos:
        print(f"  {Fore.YELLOW}No hay partidos para {fecha_label}.")
        return

    sep(f"PARTIDOS — {fecha_label.upper()}")

    for e in eventos:
        comp   = e.get("competitions", [{}])[0]
        teams  = comp.get("competitors", [])
        home   = next((t for t in teams if t.get("homeAway") == "home"), {})
        away   = next((t for t in teams if t.get("homeAway") == "away"), {})
        estado = e.get("status", {}).get("type", {}).get("description", "?")
        hora_utc = e.get("date", "")[:16].replace("T", " ")
        # Convertir a hora Honduras (UTC-6)
        try:
            hora_dt = datetime.strptime(hora_utc, "%Y-%m-%d %H:%M")
            hora_hn = hora_dt - timedelta(hours=6)
            hora_str = hora_hn.strftime("%H:%M HN")
        except:
            hora_str = hora_utc + " UTC"

        h_name = home.get("team", {}).get("displayName", "?")
        a_name = away.get("team", {}).get("displayName", "?")
        sh = home.get("score", "")
        sa = away.get("score", "")
        score = f"{sh}-{sa}" if estado in ("Final", "In Progress", "Full Time", "FT") else "vs"

        print(f"\n  {Fore.CYAN}{h_name}{Style.RESET_ALL} {score} {Fore.CYAN}{a_name}{Style.RESET_ALL}  [{hora_str}]  {estado}")

        # Cuotas automáticas ESPN
        if mostrar_cuotas_auto and estado == "Scheduled":
            merc, prov = obtener_cuotas_espn(e["id"])
            if merc:
                c1x2 = merc.get("1X2", {})
                cou  = next((v for k, v in merc.items() if "Under" in str(v)), {})
                if c1x2:
                    print(f"    {Fore.YELLOW}1:{c1x2.get('1','?')}  X:{c1x2.get('X','?')}  2:{c1x2.get('2','?')}{Style.RESET_ALL}", end="")
                for k, v in merc.items():
                    if "Over" in k or "Under" in k:
                        print(f"  |  {k}: Over {v.get('Over','?')} Under {v.get('Under','?')}", end="")
                print(f"  ({prov})")
            else:
                print(f"    {Fore.YELLOW}Sin cuotas disponibles aún{Style.RESET_ALL}")


# ────────────────────────────────────────────────────────────
#  REMATADORES A PUERTA — ESTADÍSTICAS DE JUGADORES
# ────────────────────────────────────────────────────────────
def _extraer_shooters_partido(event_id):
    """Extrae tiros y tiros a puerta por jugador de un partido ESPN."""
    data = obtener_detalle(event_id)
    shooters = {}
    for team_leaders in data.get("leaders", []):
        team = team_leaders.get("team", {}).get("displayName", "?")
        for cat in team_leaders.get("leaders", []):
            if cat.get("name") == "totalShots":
                for entry in cat.get("leaders", []):
                    ath  = entry.get("athlete", {})
                    name = ath.get("displayName", "?")
                    sl   = entry.get("statistics", [])
                    shots = next((s["value"] for s in sl if s.get("name") == "totalShots"), 0)
                    sot   = next((s["value"] for s in sl if s.get("name") == "shotsOnTarget"), 0)
                    shooters[name] = {"team": team, "shots": shots, "sot": sot}
    return shooters


def obtener_rematadores_mundial():
    """
    Acumula tiros y tiros a puerta por jugador de todos los partidos del Mundial.
    Caché de 6 horas.
    """
    cache_path = f"{CACHE_DIR}/wc_shooters.json"
    if os.path.exists(cache_path):
        if (datetime.now().timestamp() - os.path.getmtime(cache_path)) < 21600:
            with open(cache_path) as f:
                return json.load(f)

    print(f"  {Fore.YELLOW}📡 Scrapeando rematadores del Mundial...", end=" ", flush=True)

    # Obtener todos los partidos jugados
    partidos_ids = []
    for d in range(12):
        fecha = (datetime.today() - timedelta(days=d)).strftime("%Y%m%d")
        try:
            r = requests.get(f"{ESPN_BASE}/scoreboard?dates={fecha}", headers=HEADERS, timeout=10)
            for ev in r.json().get("events", []):
                est = ev.get("status", {}).get("type", {}).get("description", "")
                if est in ("Final", "Full Time", "FT"):
                    partidos_ids.append(ev["id"])
        except:
            pass

    # Acumular
    all_shooters = {}
    for eid in partidos_ids:
        for name, d in _extraer_shooters_partido(eid).items():
            if name not in all_shooters:
                all_shooters[name] = {"team": d["team"], "shots": 0, "sot": 0, "partidos": 0}
            all_shooters[name]["shots"]    += d["shots"]
            all_shooters[name]["sot"]      += d["sot"]
            all_shooters[name]["partidos"] += 1

    with open(cache_path, "w") as f:
        json.dump(all_shooters, f, indent=2)

    print(f"{Fore.GREEN}✓ ({len(all_shooters)} jugadores)")
    return all_shooters


def get_rematadores_equipo(nombre_equipo, todos_shooters, top_n=5):
    """Filtra los mejores rematadores de un equipo específico."""
    equipo_lower = nombre_equipo.lower()
    jugadores = {
        name: d for name, d in todos_shooters.items()
        if equipo_lower in d.get("team", "").lower() or
           d.get("team", "").lower() in equipo_lower
    }
    return sorted(jugadores.items(), key=lambda x: x[1]["sot"], reverse=True)[:top_n]


def mostrar_rematadores_equipo(nombre, jugadores):
    if not jugadores:
        print(f"  {Fore.YELLOW}Sin datos de rematadores para {nombre}{Style.RESET_ALL}")
        return
    print(f"\n  {Fore.CYAN}{nombre}{Style.RESET_ALL}")
    print(f"  {'Jugador':28} {'Tiros':>6} {'A Puerta':>9} {'PJ':>3} {'SOT/PJ':>7}")
    print(f"  {'─'*55}")
    for jname, d in jugadores:
        sot_pp = d["sot"] / d["partidos"] if d["partidos"] else 0
        bar = "█" * int(d["sot"]) + "░" * max(0, 5 - int(d["sot"]))
        print(f"  {jname:28} {d['shots']:6.0f} {d['sot']:9.0f} {d['partidos']:3} {sot_pp:7.1f}  {Fore.GREEN}{bar}{Style.RESET_ALL}")



def obtener_tabla_grupos():
    try:
        r = requests.get(ESPN_STANDINGS, headers=HEADERS, timeout=10)
        data = r.json()
        grupos = {}
        for group in data.get("children", []):
            nombre  = group.get("name", "?")
            entries = group.get("standings", {}).get("entries", [])
            equipos = []
            for entry in entries:
                team  = entry.get("team", {}).get("displayName", "?")
                stats = {s["abbreviation"]: s["displayValue"] for s in entry.get("stats", [])}
                equipos.append({
                    "Equipo": team,
                    "PJ": stats.get("GP","0"), "G": stats.get("W","0"),
                    "E":  stats.get("T","0"),  "P": stats.get("L","0"),
                    "GF": stats.get("GF","0"), "GC":stats.get("GA","0"),
                    "DG": stats.get("GD","0"), "Pts":stats.get("PTS","0"),
                })
            grupos[nombre] = equipos
        return grupos
    except:
        return {}


# ────────────────────────────────────────────────────────────
#  ANÁLISIS HISTÓRICO (GitHub dataset)
# ────────────────────────────────────────────────────────────
def normalizar(nombre, df):
    nombres = pd.concat([df["home_team"], df["away_team"]]).unique()
    m = [n for n in nombres if n.lower() == nombre.lower()]
    if m: return m[0]
    m2 = [n for n in nombres if nombre.lower() in n.lower()]
    return m2[0] if m2 else nombre

def analisis_h2h(df, equipo1, equipo2, n=20):
    hoy = pd.Timestamp.today().normalize()
    e1, e2 = normalizar(equipo1, df), normalizar(equipo2, df)
    mask = (
        ((df["home_team"]==e1)&(df["away_team"]==e2)) |
        ((df["home_team"]==e2)&(df["away_team"]==e1))
    )
    h2h = df[mask & df["home_score"].notna() & df["away_score"].notna() & (df["date"]<hoy)
             ].sort_values("date", ascending=False).head(n)
    if h2h.empty: return None, None

    filas, goles_e1, goles_e2 = [], [], []
    vic_e1 = vic_e2 = emp = 0
    for _, row in h2h.iterrows():
        hs = _safe(row["home_score"]) or 0
        as_ = _safe(row["away_score"]) or 0
        g1, g2 = (hs, as_) if row["home_team"]==e1 else (as_, hs)
        if g1>g2:   vic_e1 += 1; res = f"{Fore.GREEN}V{Style.RESET_ALL}"
        elif g1<g2: vic_e2 += 1; res = f"{Fore.RED}D{Style.RESET_ALL}"
        else:        emp    += 1; res = f"{Fore.YELLOW}E{Style.RESET_ALL}"
        goles_e1.append(g1); goles_e2.append(g2)
        filas.append({"Fecha": str(row["date"])[:10], "Local": row["home_team"],
                      "Result": f"{int(hs)}-{int(as_)}", "Visitante": row["away_team"],
                      "Torneo": row["tournament"][:30], "R": res})

    total = len(h2h)
    btts   = sum(1 for a,b in zip(goles_e1,goles_e2) if a>0 and b>0)
    over25 = sum(1 for a,b in zip(goles_e1,goles_e2) if a+b>2)
    over35 = sum(1 for a,b in zip(goles_e1,goles_e2) if a+b>3)
    resumen = {
        "e1": e1, "e2": e2, "total": total,
        "vic_e1": vic_e1, "vic_e2": vic_e2, "empates": emp,
        "pct_e1": vic_e1/total*100, "pct_e2": vic_e2/total*100, "pct_e": emp/total*100,
        "btts_pct": btts/total*100, "over25_pct": over25/total*100, "over35_pct": over35/total*100,
        "avg_goles": (sum(goles_e1)+sum(goles_e2))/total,
        "avg_goles_e1": sum(goles_e1)/total, "avg_goles_e2": sum(goles_e2)/total,
    }
    return filas, resumen

def forma_reciente(df, equipo, n=10):
    hoy = pd.Timestamp.today().normalize()
    e   = normalizar(equipo, df)
    mask = (df["home_team"]==e)|(df["away_team"]==e)
    pts  = df[mask & df["home_score"].notna() & df["away_score"].notna() & (df["date"]<hoy)
              ].sort_values("date", ascending=False).head(n)
    filas, gf_l, gc_l = [], [], []
    for _, row in pts.iterrows():
        es_local = row["home_team"]==e
        hs  = _safe(row["home_score"]) or 0
        as_ = _safe(row["away_score"]) or 0
        gf, gc = (hs, as_) if es_local else (as_, hs)
        rival  = row["away_team"] if es_local else row["home_team"]
        sede   = "L" if es_local else "V"
        if gf>gc:   res, col = "V", Fore.GREEN
        elif gf<gc: res, col = "D", Fore.RED
        else:        res, col = "E", Fore.YELLOW
        gf_l.append(gf); gc_l.append(gc)
        filas.append({"Fecha": str(row["date"])[:10], "Sede": sede, "Rival": rival[:20],
                      "GF": int(gf), "GC": int(gc),
                      "R": f"{col}{res}{Style.RESET_ALL}", "Torneo": row["tournament"][:25]})
    total = len(filas)
    if total==0: return [], {}
    vic = sum(1 for r in filas if Fore.GREEN in r["R"])
    der = sum(1 for r in filas if Fore.RED   in r["R"])
    stats = {
        "equipo": e, "total": total,
        "victorias": vic, "empates": total-vic-der, "derrotas": der,
        "avg_gf": sum(gf_l)/total, "avg_gc": sum(gc_l)/total,
        "btts_pct":  sum(1 for a,b in zip(gf_l,gc_l) if a>0 and b>0)/total*100,
        "over25_pct":sum(1 for a,b in zip(gf_l,gc_l) if a+b>2)/total*100,
        "clean_sheets": sum(1 for b in gc_l if b==0),
        "racha": _racha(filas),
    }
    return filas, stats

def _racha(filas):
    seq = []
    for r in filas:
        if Fore.GREEN in r["R"]: seq.append("V")
        elif Fore.RED in r["R"]: seq.append("D")
        else: seq.append("E")
    if not seq: return ""
    act, cnt = seq[0], 1
    for s in seq[1:]:
        if s==act: cnt+=1
        else: break
    return f"{cnt} {'victorias' if act=='V' else 'derrotas' if act=='D' else 'empates'} seguidas"

def analisis_mundial(df, equipo, n=20):
    hoy = pd.Timestamp.today().normalize()
    e   = normalizar(equipo, df)
    wc  = df[((df["home_team"]==e)|(df["away_team"]==e)) &
             (df["tournament"]=="FIFA World Cup") &
             df["home_score"].notna() & df["away_score"].notna() & (df["date"]<hoy)
             ].sort_values("date", ascending=False).head(n)
    if wc.empty: return {}, []
    filas, gft, gct, vic, emp, der = [], 0, 0, 0, 0, 0
    for _, row in wc.iterrows():
        es_l = row["home_team"]==e
        hs  = _safe(row["home_score"]) or 0
        as_ = _safe(row["away_score"]) or 0
        gf, gc = (hs, as_) if es_l else (as_, hs)
        rival  = row["away_team"] if es_l else row["home_team"]
        gft += gf; gct += gc
        if gf>gc:   vic+=1; res=f"{Fore.GREEN}V{Style.RESET_ALL}"
        elif gf<gc: der+=1; res=f"{Fore.RED}D{Style.RESET_ALL}"
        else:        emp+=1; res=f"{Fore.YELLOW}E{Style.RESET_ALL}"
        filas.append({"Año": str(row["date"])[:4], "Rival": rival[:20],
                      "GF": int(gf), "GC": int(gc), "R": res})
    t = len(wc)
    return {"partidos": t, "victorias": vic, "empates": emp, "derrotas": der,
            "goles_favor": int(gft), "goles_contra": int(gct),
            "avg_gf": round(gft/t,2), "pct_victoria": round(vic/t*100,1)}, filas


# ────────────────────────────────────────────────────────────
#  MATRIZ DE POISSON (marcadores exactos)
# ────────────────────────────────────────────────────────────
def calcular_lambda(equipo, rival, stats_e, stats_r, h2h_avg_gf, h2h_avg_gc, forma_gf, forma_gc):
    """
    Estimación xG usando 3 fuentes: H2H histórico, forma reciente, stats mundialistas.
    """
    # Fuente 1: H2H avg goals scored/conceded
    src_h2h = h2h_avg_gf * 0.5 + h2h_avg_gc * 0.5  # promedio entre sus goles y los que meten vs el rival

    # Fuente 2: forma reciente (GF del equipo)
    src_forma = forma_gf

    # Fuente 3: stats mundialistas (shots on goal como proxy de peligrosidad)
    shots_on  = stats_e.get("ON GOAL", 0)
    rival_on  = stats_r.get("ON GOAL", 0)
    # xG aproximado: shots on goal * 0.33 (conversion media)
    src_wc    = shots_on * 0.33 if shots_on else src_forma

    # Pesos: 40% H2H, 35% forma reciente, 25% stats WC
    lam = h2h_avg_gf*0.40 + forma_gf*0.35 + src_wc*0.25
    return max(0.3, round(lam, 3))   # mínimo 0.3 para evitar lambdas irrisorias


def matriz_poisson(lam1, lam2, equipo1, equipo2, max_g=5):
    """Genera matriz de probabilidades y lista de marcadores más probables."""
    marcadores = []
    for g1 in range(max_g+1):
        for g2 in range(max_g+1):
            p = poisson_prob(lam1, g1) * poisson_prob(lam2, g2) * 100
            resultado = "1" if g1>g2 else ("2" if g2>g1 else "X")
            marcadores.append({"goles_e1": g1, "goles_e2": g2, "prob": p, "resultado": resultado})
    marcadores.sort(key=lambda x: x["prob"], reverse=True)

    # Probabilidades por resultado
    prob_e1  = sum(m["prob"] for m in marcadores if m["resultado"]=="1")
    prob_e2  = sum(m["prob"] for m in marcadores if m["resultado"]=="2")
    prob_emp = sum(m["prob"] for m in marcadores if m["resultado"]=="X")

    return marcadores, {"e1": prob_e1, "e2": prob_e2, "emp": prob_emp,
                        "lam1": lam1, "lam2": lam2}


# ────────────────────────────────────────────────────────────
#  MODELOS DE MERCADOS ESPECIALES
# ────────────────────────────────────────────────────────────
# Promedios globales del Mundial 2026 como línea base
WC_AVG = {
    "corners_partido":  9.16,
    "fouls_partido":   21.04,
    "amarillas_partido": 2.12,
    "tiros_equipo":    12.40,
    "a_puerta_equipo":  4.08,
}

def poisson_acum(lam, k):
    """P(X <= k) con distribución Poisson."""
    return sum((lam**i * math.exp(-lam)) / math.factorial(i) for i in range(k + 1))

def prob_over_linea(lam, linea):
    """P(X > linea) — linea puede ser X.5."""
    return max(0, min(1, 1 - poisson_acum(lam, int(linea))))

def prob_under_linea(lam, linea):
    return 1 - prob_over_linea(lam, linea)


def modelar_mercados_especiales(st_e1, st_e2, lam_goles1, lam_goles2, n_h2h=10):
    """
    Genera probabilidades propias para:
      - Corners O/U (total y por equipo)
      - Tarjetas O/U
      - Tiros totales O/U
      - Tiros a puerta O/U
      - Hándicap asiático -0.5 / -1.5
      - BTTS (ambos marcan)
      - Resultado en descanso (HT 1X2)
    Devuelve dict mercado → {seleccion: prob}
    """
    # ── Corners ─────────────────────────────────────────────
    c1 = st_e1.get("Corner Kicks", WC_AVG["corners_partido"] / 2)
    c2 = st_e2.get("Corner Kicks", WC_AVG["corners_partido"] / 2)
    # Ajuste con media del torneo si solo 1 partido (alta varianza)
    p1_wc = st_e1.get("partidos_wc", 1)
    p2_wc = st_e2.get("partidos_wc", 1)
    if p1_wc < 2: c1 = c1 * 0.6 + (WC_AVG["corners_partido"] / 2) * 0.4
    if p2_wc < 2: c2 = c2 * 0.6 + (WC_AVG["corners_partido"] / 2) * 0.4
    lam_corn_total = c1 + c2

    corners = {}
    for linea in [7.5, 8.5, 9.5, 10.5, 11.5]:
        po = round(prob_over_linea(lam_corn_total, linea) * 100, 1)
        pu = round(100 - po, 1)
        corners[f"O/U {linea}"] = {"Over": po / 100, "Under": pu / 100}

    # Corners por equipo
    corners_e1 = {}
    for linea in [3.5, 4.5, 5.5, 6.5]:
        po = round(prob_over_linea(c1, linea) * 100, 1)
        corners_e1[f"O/U {linea}"] = {"Over": po / 100, "Under": (100 - po) / 100}

    corners_e2 = {}
    for linea in [3.5, 4.5, 5.5, 6.5]:
        po = round(prob_over_linea(c2, linea) * 100, 1)
        corners_e2[f"O/U {linea}"] = {"Over": po / 100, "Under": (100 - po) / 100}

    # ── Tarjetas ─────────────────────────────────────────────
    y1 = st_e1.get("Yellow Cards", WC_AVG["amarillas_partido"] / 2)
    y2 = st_e2.get("Yellow Cards", WC_AVG["amarillas_partido"] / 2)
    r1 = st_e1.get("Red Cards", 0)
    r2 = st_e2.get("Red Cards", 0)
    # Tarjeta roja = 2 puntos, amarilla = 1 (para línea de tarjetas ponderadas)
    lam_cards = y1 + y2 + (r1 + r2) * 2
    # Si poca muestra, anclar al promedio del torneo
    if p1_wc < 2 and p2_wc < 2:
        lam_cards = lam_cards * 0.5 + WC_AVG["amarillas_partido"] * 0.5

    tarjetas = {}
    for linea in [1.5, 2.5, 3.5, 4.5, 5.5]:
        po = round(prob_over_linea(lam_cards, linea) * 100, 1)
        tarjetas[f"O/U {linea}"] = {"Over": po / 100, "Under": (100 - po) / 100}

    # ── Tiros totales ─────────────────────────────────────────
    s1 = st_e1.get("SHOTS", WC_AVG["tiros_equipo"])
    s2 = st_e2.get("SHOTS", WC_AVG["tiros_equipo"])
    if p1_wc < 2: s1 = s1 * 0.6 + WC_AVG["tiros_equipo"] * 0.4
    if p2_wc < 2: s2 = s2 * 0.6 + WC_AVG["tiros_equipo"] * 0.4
    lam_tiros = s1 + s2

    tiros = {}
    for linea in [18.5, 21.5, 24.5, 27.5]:
        po = round(prob_over_linea(lam_tiros, linea) * 100, 1)
        tiros[f"O/U {linea}"] = {"Over": po / 100, "Under": (100 - po) / 100}

    # ── Tiros a puerta ────────────────────────────────────────
    og1 = st_e1.get("ON GOAL", WC_AVG["a_puerta_equipo"])
    og2 = st_e2.get("ON GOAL", WC_AVG["a_puerta_equipo"])
    if p1_wc < 2: og1 = og1 * 0.6 + WC_AVG["a_puerta_equipo"] * 0.4
    if p2_wc < 2: og2 = og2 * 0.6 + WC_AVG["a_puerta_equipo"] * 0.4
    lam_og = og1 + og2

    a_puerta = {}
    for linea in [5.5, 7.5, 9.5, 11.5]:
        po = round(prob_over_linea(lam_og, linea) * 100, 1)
        a_puerta[f"O/U {linea}"] = {"Over": po / 100, "Under": (100 - po) / 100}

    # ── Hándicap asiático ─────────────────────────────────────
    handicap = {}
    for linea in [-1.5, -0.5, 0.5, 1.5]:
        # P(equipo1 gana por más de |linea| goles)
        prob_e1_cover = 0.0
        for g1 in range(9):
            for g2 in range(9):
                p = poisson_prob(lam_goles1, g1) * poisson_prob(lam_goles2, g2)
                if linea < 0:  # equipo1 da ventaja
                    if g1 - g2 > abs(linea): prob_e1_cover += p
                else:           # equipo1 recibe ventaja
                    if g1 + linea - g2 > 0: prob_e1_cover += p
        cubierto = round(prob_e1_cover * 100, 1)
        lbl = f"-{abs(linea):.1f}" if linea < 0 else f"+{linea:.1f}"
        handicap[f"Hándicap {lbl}"] = {"Cubre": cubierto / 100, "No cubre": (100 - cubierto) / 100}

    # ── BTTS (desde Poisson de goles) ────────────────────────
    prob_e1_anota = 1 - poisson_prob(lam_goles1, 0)
    prob_e2_anota = 1 - poisson_prob(lam_goles2, 0)
    prob_btts_si  = round(prob_e1_anota * prob_e2_anota * 100, 1)
    btts_poisson  = {"Si": prob_btts_si / 100, "No": (100 - prob_btts_si) / 100}

    # ── HT Result (descanso) ─────────────────────────────────
    # Aproximación: goles al descanso ~ 40% del total esperado
    lam1_ht = lam_goles1 * 0.45
    lam2_ht = lam_goles2 * 0.45
    ht_e1 = sum(
        poisson_prob(lam1_ht, g1) * sum(poisson_prob(lam2_ht, g2) for g2 in range(g1))
        for g1 in range(7)
    ) * 100
    ht_e2 = sum(
        poisson_prob(lam2_ht, g2) * sum(poisson_prob(lam1_ht, g1) for g1 in range(g2))
        for g2 in range(7)
    ) * 100
    ht_emp = max(0, 100 - ht_e1 - ht_e2)
    ht_result = {"1": round(ht_e1, 1) / 100, "X": round(ht_emp, 1) / 100, "2": round(ht_e2, 1) / 100}

    return {
        "corners_total":   corners,
        "corners_e1":      corners_e1,
        "corners_e2":      corners_e2,
        "tarjetas":        tarjetas,
        "tiros_totales":   tiros,
        "tiros_a_puerta":  a_puerta,
        "handicap":        handicap,
        "btts_poisson":    btts_poisson,
        "ht_result":       ht_result,
        "_lam": {
            "corn_total": round(lam_corn_total, 2),
            "corn_e1": round(c1, 2), "corn_e2": round(c2, 2),
            "cards":  round(lam_cards, 2),
            "tiros":  round(lam_tiros, 2),
            "og":     round(lam_og, 2),
        }
    }


def derivar_mercados_hondubet(lam1, lam2, probs_poisson, merc_especiales,
                               e1_nombre, e2_nombre, max_g=8):
    """
    Calcula las probabilidades del MODELO para los mercados que ofrece
    Hondubet (más allá de 1X2 / Over-Under). NO usa cuotas: solo estima
    la probabilidad real de cada selección a partir del Poisson de goles.

    Se usa para dos cosas:
      1) Encontrar la apuesta ESCALERA (cuota ~1.30-1.35 = prob ~74-77%).
      2) Detectar mercados alternativos con señal fuerte del modelo.

    Devuelve lista de dicts:
      {mercado, seleccion, prob, cuota_justa, lam_info}
    """
    # Matriz conjunta de marcadores P(g1, g2)
    P = {}
    for g1 in range(max_g + 1):
        for g2 in range(max_g + 1):
            P[(g1, g2)] = poisson_prob(lam1, g1) * poisson_prob(lam2, g2)

    def prob_donde(cond):
        """Suma de probabilidad sobre todos los marcadores que cumplen cond(g1,g2)."""
        return sum(p for (g1, g2), p in P.items() if cond(g1, g2))

    out = []
    def add(mercado, seleccion, prob):
        prob = max(0.001, min(0.999, prob))
        out.append({
            "mercado": mercado,
            "seleccion": seleccion,
            "prob": prob,
            "cuota_justa": 1.0 / prob,
        })

    # ── 1X2 (referencia) ─────────────────────────────────────
    p1 = (probs_poisson or {}).get("e1", prob_donde(lambda a, b: a > b) * 100) / 100
    p2 = (probs_poisson or {}).get("e2", prob_donde(lambda a, b: b > a) * 100) / 100
    px = (probs_poisson or {}).get("emp", prob_donde(lambda a, b: a == b) * 100) / 100

    # ── Doble oportunidad ────────────────────────────────────
    add("Doble oportunidad", f"{e1_nombre} o empate (1X)", p1 + px)
    add("Doble oportunidad", f"{e1_nombre} o {e2_nombre} (12)", p1 + p2)
    add("Doble oportunidad", f"empate o {e2_nombre} (X2)", px + p2)

    # ── Empate no apuesta (Draw No Bet) ──────────────────────
    if (p1 + p2) > 0:
        add("Empate no apuesta", f"{e1_nombre} (DNB)", p1 / (p1 + p2))
        add("Empate no apuesta", f"{e2_nombre} (DNB)", p2 / (p1 + p2))

    # ── Equipo gana a cero (gana + portería a cero) ──────────
    # e1 gana a cero: e2 marca 0 y e1 marca >= 1  →  g2==0 y g1>g2
    add("Gana a cero", f"{e1_nombre} gana sin recibir", prob_donde(lambda a, b: b == 0 and a >= 1))
    add("Gana a cero", f"{e2_nombre} gana sin recibir", prob_donde(lambda a, b: a == 0 and b >= 1))

    # ── Portería a cero (clean sheet) por equipo ─────────────
    add("Portería a cero", f"{e1_nombre} no recibe gol", prob_donde(lambda a, b: b == 0))
    add("Portería a cero", f"{e2_nombre} no recibe gol", prob_donde(lambda a, b: a == 0))

    # ── Multigoles (rangos de goles totales) ─────────────────
    add("Multigoles", "1-2 goles", prob_donde(lambda a, b: 1 <= a + b <= 2))
    add("Multigoles", "2-3 goles", prob_donde(lambda a, b: 2 <= a + b <= 3))
    add("Multigoles", "1-3 goles", prob_donde(lambda a, b: 1 <= a + b <= 3))
    add("Multigoles", "2-4 goles", prob_donde(lambda a, b: 2 <= a + b <= 4))
    add("Multigoles", "1-4 goles", prob_donde(lambda a, b: 1 <= a + b <= 4))
    add("Multigoles", "3-4 goles", prob_donde(lambda a, b: 3 <= a + b <= 4))

    # ── Par / Impar (total de goles) ─────────────────────────
    add("Par/Impar", "Par",   prob_donde(lambda a, b: (a + b) % 2 == 0))
    add("Par/Impar", "Impar", prob_donde(lambda a, b: (a + b) % 2 == 1))

    # ── Qué equipo marca ─────────────────────────────────────
    add("Qué equipo marca", "Ambos marcan", prob_donde(lambda a, b: a >= 1 and b >= 1))
    add("Qué equipo marca", "Solo " + e1_nombre, prob_donde(lambda a, b: a >= 1 and b == 0))
    add("Qué equipo marca", "Solo " + e2_nombre, prob_donde(lambda a, b: b >= 1 and a == 0))
    add("Qué equipo marca", "Ninguno marca",   prob_donde(lambda a, b: a == 0 and b == 0))

    # ── Total de goles por equipo (Over/Under individual) ────
    for linea in [0.5, 1.5, 2.5]:
        add(f"{e1_nombre} total goles", f"Más de {linea}", prob_donde(lambda a, b, L=linea: a > L))
        add(f"{e1_nombre} total goles", f"Menos de {linea}", prob_donde(lambda a, b, L=linea: a < L))
        add(f"{e2_nombre} total goles", f"Más de {linea}", prob_donde(lambda a, b, L=linea: b > L))
        add(f"{e2_nombre} total goles", f"Menos de {linea}", prob_donde(lambda a, b, L=linea: b < L))

    # ── Resultado + ambos marcan combos frecuentes ───────────
    add("Resultado/BTTS", f"{e1_nombre} gana y ambos marcan",
        prob_donde(lambda a, b: a > b and b >= 1))
    add("Resultado/BTTS", f"{e1_nombre} gana y no ambos",
        prob_donde(lambda a, b: a > b and b == 0))

    # ── Margen de victoria ───────────────────────────────────
    add("Margen victoria", f"{e1_nombre} por 1", prob_donde(lambda a, b: a - b == 1))
    add("Margen victoria", f"{e1_nombre} por 2+", prob_donde(lambda a, b: a - b >= 2))
    add("Margen victoria", f"{e2_nombre} por 1", prob_donde(lambda a, b: b - a == 1))
    add("Margen victoria", f"{e2_nombre} por 2+", prob_donde(lambda a, b: b - a >= 2))

    # ── Over/Under líneas extra (0.5, 1.5, 3.5, 4.5) ─────────
    lam_total = lam1 + lam2
    for linea in [1.5, 3.5, 4.5]:
        po = prob_over_linea(lam_total, linea)
        add("Total de goles", f"Más de {linea}", po)
        add("Total de goles", f"Menos de {linea}", 1 - po)

    # ── Ambos marcan en ambas mitades (aprox) ────────────────
    # P(cada equipo marca >=1) en cada mitad ~ usando mitad de lambda.
    pm1 = (1 - poisson_prob(lam1 * 0.5, 0))
    pm2 = (1 - poisson_prob(lam2 * 0.5, 0))
    # ambos marcan en una mitad ~ pm1*pm2 ; en ambas ~ (pm1*pm2)^2 aprox indep.
    add("Ambos marcan ambas mitades", "Sí", (pm1 * pm2) ** 2)

    # ── 1ª mitad: 1X2, Over/Under, BTTS ──────────────────────
    ht = merc_especiales.get("ht_result", {})
    if ht:
        add("1ª mitad 1X2", f"{e1_nombre} (HT)", ht.get("1", 0))
        add("1ª mitad 1X2", "Empate (HT)", ht.get("X", 0))
        add("1ª mitad 1X2", f"{e2_nombre} (HT)", ht.get("2", 0))
    lam1_ht, lam2_ht = lam1 * 0.45, lam2 * 0.45
    po_ht05 = prob_over_linea(lam1_ht + lam2_ht, 0.5)
    add("1ª mitad total", "Más de 0.5 (HT)", po_ht05)
    add("1ª mitad total", "Menos de 0.5 (HT)", 1 - po_ht05)
    po_ht15 = prob_over_linea(lam1_ht + lam2_ht, 1.5)
    add("1ª mitad total", "Más de 1.5 (HT)", po_ht15)
    add("1ª mitad total", "Menos de 1.5 (HT)", 1 - po_ht15)

    return out


def filtrar_escalera(mercados_derivados, cuota_min=1.28, cuota_max=1.40,
                      prob_min=0.70):
    """
    Selecciona la mejor apuesta para RETO ESCALERA: alta probabilidad,
    cuota justa en el rango ~1.30-1.35. Prioriza la MÁS SEGURA (mayor prob)
    cuya cuota justa caiga en el rango objetivo.

    Excluye selecciones triviales o demasiado dependientes de varianza
    (tiros/corners/tarjetas no entran aquí; son alta varianza).
    """
    MERCADOS_EXCLUIDOS_ESCALERA = {
        "Par/Impar",  # 50/50, nunca seguro
    }
    candidatos = []
    for m in mercados_derivados:
        if m["mercado"] in MERCADOS_EXCLUIDOS_ESCALERA:
            continue
        cj = m["cuota_justa"]
        # La cuota a la que paga Hondubet será ALGO menor que la justa (margen).
        # Buscamos prob alta y cuota justa dentro o por encima del rango.
        if m["prob"] >= prob_min and cuota_min <= cj <= cuota_max:
            candidatos.append(m)

    if not candidatos:
        # Si nada cae justo en el rango, tomar la más cercana por encima de prob_min
        cercanos = [m for m in mercados_derivados
                    if m["mercado"] not in MERCADOS_EXCLUIDOS_ESCALERA
                    and m["prob"] >= prob_min]
        if not cercanos:
            return None
        # La de cuota justa más cercana al centro del rango (1.32)
        objetivo = 1.32
        cercanos.sort(key=lambda m: abs(m["cuota_justa"] - objetivo))
        return cercanos[0]

    # Entre los que caen en rango, la MÁS SEGURA (mayor probabilidad)
    candidatos.sort(key=lambda m: m["prob"], reverse=True)
    return candidatos[0]


def detectar_mercados_senal(mercados_derivados, umbral_prob=0.72,
                             excluir_mercados=None):
    """
    Devuelve los mercados Hondubet derivados donde el modelo tiene SEÑAL
    FUERTE (probabilidad >= umbral). Estos se integran en la recomendación
    como alternativas a considerar, solo si superan el umbral.

    Evita duplicar lo que ya cubren los mercados principales (1X2, O/U 2.5).
    """
    excluir = excluir_mercados or set()
    señales = []
    vistos = set()
    for m in mercados_derivados:
        if m["mercado"] in excluir:
            continue
        if m["prob"] < umbral_prob:
            continue
        # Evitar repetir el mismo mercado varias veces (quedarse con la mejor)
        if m["mercado"] in vistos:
            continue
        vistos.add(m["mercado"])
        señales.append(m)
    # Ordenar por probabilidad (señal más fuerte primero)
    señales.sort(key=lambda m: m["prob"], reverse=True)
    return señales


def mostrar_escalera_y_senales(mercados_derivados, e1_nombre, e2_nombre):
    """Sección de salida: apuesta escalera + mercados alternativos con señal."""
    escalera = filtrar_escalera(mercados_derivados)
    señales = detectar_mercados_senal(
        mercados_derivados, umbral_prob=0.72,
        excluir_mercados={"Total de goles", "Doble oportunidad"}
    )

    sep("RETO ESCALERA + MERCADOS CON SEÑAL", "🪜")

    # ── Escalera ─────────────────────────────────────────────
    if escalera:
        cj = escalera["cuota_justa"]
        prob = escalera["prob"] * 100
        print(f"  {Fore.GREEN}{Style.BRIGHT}🪜 APUESTA ESCALERA (cuota objetivo ~1.30-1.35){Style.RESET_ALL}")
        print(f"  ┌──────────────────────────────────────────────────")
        print(f"  │  {Style.BRIGHT}{escalera['mercado']} → {escalera['seleccion']}{Style.RESET_ALL}")
        print(f"  │  Prob. modelo: {Fore.GREEN}{prob:.1f}%{Style.RESET_ALL}   "
              f"Cuota justa: {cj:.2f}")
        print(f"  └──────────────────────────────────────────────────")
        if cj < 1.30:
            print(f"  {Style.DIM}  → Muy seguro. Si Hondubet la paga ≥1.30, sirve para escalera.{Style.RESET_ALL}")
        elif cj > 1.36:
            print(f"  {Fore.YELLOW}  → Algo más arriesgada (cuota justa {cj:.2f}). "
                  f"Verifica que Hondubet la pague ≥{cj:.2f} o pásala.{Style.RESET_ALL}")
        else:
            print(f"  {Style.DIM}  → Cae justo en rango de escalera. Ideal si Hondubet "
                  f"la paga cerca de {cj:.2f}.{Style.RESET_ALL}")
    else:
        print(f"  {Style.DIM}No hay una apuesta lo bastante segura para escalera en este "
              f"partido (ninguna selección supera ~70% de probabilidad).{Style.RESET_ALL}")

    # ── Mercados con señal fuerte ────────────────────────────
    if señales:
        print(f"\n  {Fore.CYAN}{Style.BRIGHT}📡 OTROS MERCADOS CON SEÑAL FUERTE DEL MODELO{Style.RESET_ALL}")
        print(f"  {Style.DIM}(probabilidad ≥72% — considéralos si Hondubet ofrece cuota con valor){Style.RESET_ALL}\n")
        filas = []
        for m in señales[:6]:
            filas.append([
                m["mercado"],
                m["seleccion"][:34],
                f"{m['prob']*100:.0f}%",
                f"{m['cuota_justa']:.2f}",
            ])
        print(tabulate(filas,
            headers=[f"{Style.BRIGHT}Mercado", "Selección", "Prob", "C.Justa"+Style.RESET_ALL],
            tablefmt="rounded_outline"))
        print(f"\n  {Style.DIM}Solo tienen valor si la cuota de Hondubet supera la C.Justa.{Style.RESET_ALL}")
    else:
        print(f"\n  {Style.DIM}Sin mercados alternativos con señal fuerte (≥72%) en este partido.{Style.RESET_ALL}")


def recomendar_corners(merc_especiales, e1_nombre, e2_nombre, cuotas_corners=None):
    """
    Genera una recomendación de corners basada en el modelo.
    Busca la línea con SEÑAL más fuerte (probabilidad más alejada del 50%,
    donde el modelo tiene convicción real) entre corners totales y por equipo.
    Si se pasan cuotas reales (cuotas_corners), calcula EV.

    Devuelve lista de recomendaciones ordenadas por fuerza de señal.
    """
    candidatos = []
    lam = merc_especiales.get("_lam", {})

    fuentes = [
        ("corners_total", f"Corners totales", lam.get("corn_total", "?")),
        ("corners_e1",    f"Corners {e1_nombre}", lam.get("corn_e1", "?")),
        ("corners_e2",    f"Corners {e2_nombre}", lam.get("corn_e2", "?")),
    ]

    for key, nombre, lam_val in fuentes:
        datos = merc_especiales.get(key, {})
        for linea_lbl, probs in datos.items():
            if not isinstance(probs, dict):
                continue
            p_over = probs.get("Over", 0)
            p_under = probs.get("Under", 0)
            # Señal = qué tan lejos del 50% (convicción del modelo)
            señal_over = (p_over - 0.5) * 100
            # El lado fuerte es el que tiene mayor probabilidad
            if p_over >= p_under:
                lado, prob, cuota_j = "Over", p_over, (1/p_over if p_over > 0 else 99)
            else:
                lado, prob, cuota_j = "Under", p_under, (1/p_under if p_under > 0 else 99)
            fuerza = abs(prob - 0.5) * 100   # 0 = nada, 25 = muy fuerte
            candidatos.append({
                "mercado": f"{nombre} {linea_lbl}",
                "lado": lado,
                "prob": prob,
                "cuota_justa": round(cuota_j, 2),
                "fuerza": fuerza,
                "lam": lam_val,
                "key": key,
            })

    # Ordenar por fuerza de señal descendente
    candidatos.sort(key=lambda x: x["fuerza"], reverse=True)
    return candidatos


def mostrar_recomendacion_corners(merc_especiales, e1_nombre, e2_nombre, saldo=None):
    """Muestra las mejores recomendaciones de corners del modelo."""
    candidatos = recomendar_corners(merc_especiales, e1_nombre, e2_nombre)
    if not candidatos:
        return

    sep("RECOMENDACIÓN DE CORNERS", "🚩")
    lam = merc_especiales.get("_lam", {})
    print(f"  {Style.DIM}Córners esperados → {e1_nombre}: {lam.get('corn_e1','?')}  "
          f"{e2_nombre}: {lam.get('corn_e2','?')}  Total: {lam.get('corn_total','?')}{Style.RESET_ALL}\n")

    # Filtrar: solo señales con convicción (fuerza >= 8, o sea prob >= 58% o <= 42%)
    fuertes = [c for c in candidatos if c["fuerza"] >= 8][:3]

    if not fuertes:
        print(f"  {Fore.YELLOW}Sin señales fuertes de corners — todas las líneas cerca del 50/50.{Style.RESET_ALL}")
        print(f"  {Style.DIM}El modelo no tiene convicción clara aquí. Mejor evitar este mercado.{Style.RESET_ALL}")
        # Aun así mostrar la línea total más cercana al equilibrio como referencia
        tot = [c for c in candidatos if c["key"] == "corners_total"]
        if tot:
            c = min(tot, key=lambda x: x["fuerza"])
            print(f"\n  {Style.DIM}Referencia: {c['mercado']} está {c['prob']*100:.0f}% {c['lado']} "
                  f"(cuota justa {c['cuota_justa']}).{Style.RESET_ALL}")
        return

    print(f"  {Fore.GREEN}Líneas con señal del modelo (mayor convicción primero):{Style.RESET_ALL}\n")
    for i, c in enumerate(fuertes):
        # Color e icono según fuerza
        if c["fuerza"] >= 18:
            icon, col = "🟢", Fore.GREEN + Style.BRIGHT
            etiq = "señal fuerte"
        elif c["fuerza"] >= 12:
            icon, col = "🟡", Fore.GREEN
            etiq = "señal media"
        else:
            icon, col = "🟠", Fore.YELLOW
            etiq = "señal leve"
        barra = barra_pct(c["prob"]*100, 18, col)
        print(f"  {icon} {col}{c['mercado']} → {c['lado']}{Style.RESET_ALL}")
        print(f"     {barra} {c['prob']*100:.0f}%   cuota justa: {Fore.YELLOW}{c['cuota_justa']}{Style.RESET_ALL}   {Style.DIM}({etiq}){Style.RESET_ALL}")
        print(f"     {Style.DIM}→ Solo tiene valor si Hondubet paga MÁS de {c['cuota_justa']}{Style.RESET_ALL}")
        print()

    # Aviso honesto sobre corners
    print(f"  {Style.DIM}⚠ Los corners son de ALTA varianza: dependen mucho del estilo de juego")
    print(f"    del día (un equipo que centra vs uno que juega corto). Con 1-2 partidos")
    print(f"    de muestra, trátalos como señal direccional, no como certeza.{Style.RESET_ALL}")


def recomendar_lineas_optimas(mercados_especiales, cuotas_manuales=None):
    """
    Dadas las probabilidades del modelo, recomienda la línea más favorable
    para cada mercado especial. Si el usuario pasó cuotas manuales, calcula EV+.
    Si no, muestra la cuota justa de cada línea.
    """
    recomendaciones = []
    grupos = [
        ("CORNERS TOTAL",      "corners_total",   "Corners totales"),
        ("CORNERS LOCAL",      "corners_e1",      "Corners equipo 1"),
        ("CORNERS VISITANTE",  "corners_e2",      "Corners equipo 2"),
        ("TARJETAS",           "tarjetas",        "Tarjetas"),
        ("TIROS TOTALES",      "tiros_totales",   "Tiros totales"),
        ("TIROS A PUERTA",     "tiros_a_puerta",  "Tiros a puerta"),
        ("HT RESULTADO",       "ht_result",       "Resultado descanso"),
    ]

    for label, key, nombre in grupos:
        datos = mercados_especiales.get(key, {})
        if not datos:
            continue

        # HT result es un dict plano {sel: prob_float}, los demás son {linea: {Over: float}}
        if key == "ht_result":
            # datos = {"1": 0.34, "X": 0.34, "2": 0.32}
            for sel, prob in datos.items():
                if not isinstance(prob, (int, float)):
                    continue
                cuota_j = round(1 / prob, 2) if prob > 0 else 99
                recomendaciones.append({
                    "Mercado":       f"HT {sel}",
                    "Over %":        f"{prob*100:.1f}%",
                    "Under %":       "—",
                    "C.Justa Over":  f"{cuota_j:.2f}",
                    "C.Justa Under": "—",
                    "_grupo":        label,
                })
            continue

        # Línea más cercana al 50% para Over
        mejor_over = None
        mejor_dist = 999
        for linea_key, probs in datos.items():
            if not isinstance(probs, dict):
                continue
            if "Over" in probs:
                dist = abs(probs["Over"] * 100 - 50)
                if dist < mejor_dist:
                    mejor_dist = dist
                    mejor_over = (linea_key, probs)

        if mejor_over:
            linea_lbl, probs = mejor_over
            p_over  = probs["Over"]
            p_under = probs["Under"]
            cuota_j_over  = round(1 / p_over, 2)  if p_over  > 0 else 99
            cuota_j_under = round(1 / p_under, 2) if p_under > 0 else 99
            recomendaciones.append({
                "Mercado":       f"{nombre} {linea_lbl}",
                "Over %":        f"{p_over*100:.1f}%",
                "Under %":       f"{p_under*100:.1f}%",
                "C.Justa Over":  f"{cuota_j_over:.2f}",
                "C.Justa Under": f"{cuota_j_under:.2f}",
                "_grupo":        label,
            })

    # Hándicap asiático
    handicap = mercados_especiales.get("handicap", {})
    for lbl, probs in handicap.items():
        p_cubre = probs.get("Cubre", 0)
        cuota_j = round(1 / p_cubre, 3) if p_cubre > 0 else 99
        recomendaciones.append({
            "Mercado":       lbl,
            "Over %":        f"{p_cubre*100:.1f}%",
            "Under %":       f"{(1-p_cubre)*100:.1f}%",
            "C.Justa Over":  f"{cuota_j:.2f}",
            "C.Justa Under": f"{round(1/(1-p_cubre),3):.2f}" if p_cubre < 1 else "99",
            "_grupo":        "HÁNDICAP",
        })

    return recomendaciones


# ────────────────────────────────────────────────────────────
#  EV+ Y KELLY
# ────────────────────────────────────────────────────────────
def prob_sin_margen(cuota, cuotas_dict):
    total = sum(1/c for c in cuotas_dict.values() if c>1)
    return (1/cuota)/total if cuota>1 else 0

def calcular_ev(p_mod, cuota):
    return (p_mod*(cuota-1)) - (1-p_mod)

def kelly(p_mod, cuota, f=0.25):
    b = cuota-1
    k = (b*p_mod-(1-p_mod))/b if b>0 else 0
    return max(0, k*f)

def ajuste_por_contexto(seleccion, mercado, equipo1, equipo2):
    """
    Ajusta la confianza según el contexto de clasificación de cada equipo.
    Devuelve (delta_score, lista_de_avisos).

    Lógica:
      - Equipo clasificado/primero → su solidez defensiva y motivación bajan.
        Apostar A FAVOR de ese equipo (ML, hándicap, clean sheet) pierde confianza.
        El Over y BTTS GANAN confianza (partido más abierto, posible rotación).
      - Equipo que se juega la vida → sale a todo. Apostar a su favor o al Over
        gana algo de confianza; el Under pierde.
      - Equipo eliminado → impredecible; baja confianza general (ruido).
    """
    e1 = equipo1.lower()
    e2 = equipo2.lower()
    ctx1 = CONTEXTO_PARTIDO.get(e1, "normal")
    ctx2 = CONTEXTO_PARTIDO.get(e2, "normal")
    if ctx1 == "normal" and ctx2 == "normal":
        return 0.0, []

    delta = 0.0
    avisos = []
    relajados = ("clasificado", "primero", "eliminado")

    # Apuesta a favor del LOCAL (1, hándicap local, etc.)
    if seleccion == "1":
        if ctx1 in ("clasificado", "primero"):
            delta -= 18
            avisos.append(f"{equipo1} ya clasificado → puede rotar/relajarse; ML a su favor pierde confianza")
        elif ctx1 == "eliminado":
            delta -= 12
            avisos.append(f"{equipo1} eliminado → motivación incierta")
        elif ctx1 == "juega_vida":
            delta += 10
            avisos.append(f"{equipo1} se juega la vida → máxima motivación a su favor")
        if ctx2 == "juega_vida":
            delta -= 10
            avisos.append(f"{equipo2} (rival) se juega la vida → saldrá a todo")

    elif seleccion == "2":
        if ctx2 in ("clasificado", "primero"):
            delta -= 18
            avisos.append(f"{equipo2} ya clasificado → puede rotar/relajarse; ML a su favor pierde confianza")
        elif ctx2 == "eliminado":
            delta -= 12
            avisos.append(f"{equipo2} eliminado → motivación incierta")
        elif ctx2 == "juega_vida":
            delta += 10
            avisos.append(f"{equipo2} se juega la vida → máxima motivación a su favor")
        if ctx1 == "juega_vida":
            delta -= 10
            avisos.append(f"{equipo1} (rival) se juega la vida → saldrá a todo")

    # Over: un equipo relajado + uno desesperado tiende a abrir el partido
    elif seleccion == "Over":
        if any(c in relajados for c in (ctx1, ctx2)):
            delta += 14
            quien = equipo1 if ctx1 in relajados else equipo2
            avisos.append(f"{quien} sin presión → partido más abierto favorece el Over")
        if "juega_vida" in (ctx1, ctx2):
            delta += 8
            avisos.append("Un equipo jugándose la vida empuja → más probable Over")

    elif seleccion == "Under":
        if any(c in relajados for c in (ctx1, ctx2)):
            delta -= 16
            avisos.append("Equipo relajado/rotado → el Under pierde respaldo (defensa menos sólida)")
        if "juega_vida" in (ctx1, ctx2):
            delta -= 8
            avisos.append("Equipo jugándose la vida ataca → Under más arriesgado")

    elif seleccion == "Si":  # BTTS Sí
        if any(c in relajados for c in (ctx1, ctx2)):
            delta += 12
            avisos.append("Equipo relajado concede más fácil → BTTS Sí gana respaldo")

    return delta, avisos


def calcular_confianza_contextual(seleccion, mercado, probs_poisson, stats_f1, stats_f2,
                                   stats_wc1, stats_wc2, resumen_h2h,
                                   equipo1=None, equipo2=None):
    """
    Score 0-100 que mide qué tan respaldada está una selección por el CONTEXTO real.
    No solo el EV matemático — también la forma, stats WC y H2H.

    Penaliza selecciones donde los indicadores van en contra:
      - equipo con mucho peor forma reciente
      - rival con mayor dominio en tiros/posesión en este Mundial
      - H2H muy escaso (< 3 partidos) y Poisson dice lo contrario
      - probabilidad del modelo < 25% (underdog extremo)
    """
    score = 50.0  # base neutral

    if not (stats_f1 and stats_f2 and probs_poisson): return score

    # ── Mapear seleccion a equipo (1=local, 2=visitante, X=empate, Si/No/Over/Under) ──
    es_local     = (seleccion == "1")
    es_visitante = (seleccion == "2")
    es_empate    = (seleccion == "X")
    es_over      = (seleccion == "Over")
    es_btts_si   = (seleccion == "Si")

    # Estadísticas de forma reciente
    vic1 = stats_f1.get("victorias", 0); tot1 = max(stats_f1.get("total", 1), 1)
    vic2 = stats_f2.get("victorias", 0); tot2 = max(stats_f2.get("total", 1), 1)
    pct_vic1 = vic1 / tot1 * 100
    pct_vic2 = vic2 / tot2 * 100
    avg_gf1  = stats_f1.get("avg_gf", 1.0)
    avg_gf2  = stats_f2.get("avg_gf", 1.0)
    avg_gc1  = stats_f1.get("avg_gc", 1.0)
    avg_gc2  = stats_f2.get("avg_gc", 1.0)

    # Stats WC (tiros a puerta como proxy de peligrosidad)
    shots_wc1 = stats_wc1.get("ON GOAL", 3.0) if stats_wc1 else 3.0
    shots_wc2 = stats_wc2.get("ON GOAL", 3.0) if stats_wc2 else 3.0
    poss_wc1  = stats_wc1.get("Possession", 50.0) if stats_wc1 else 50.0
    poss_wc2  = stats_wc2.get("Possession", 50.0) if stats_wc2 else 50.0

    # Probabilidad del modelo para esta selección
    prob_mod = probs_poisson.get("e1" if es_local else ("e2" if es_visitante else "emp"), 33) / 100

    # ── REGLAS DE CONFIANZA ──────────────────────────────────

    if es_local:
        # Forma reciente favorece local
        if pct_vic1 > pct_vic2 + 20: score += 15
        elif pct_vic1 < pct_vic2 - 20: score -= 20

        # Stats WC: tiros a puerta
        if shots_wc1 > shots_wc2 * 1.5: score += 12   # dominio claro
        elif shots_wc1 < shots_wc2 * 0.7: score -= 15

        # Posesión WC
        if poss_wc1 > 58: score += 8
        elif poss_wc1 < 40: score -= 10

        # Goles a favor
        if avg_gf1 > avg_gf2 + 1.0: score += 10
        elif avg_gf1 < avg_gf2 - 1.0: score -= 12

        # Penalizar si prob modelo < 30%
        if prob_mod < 0.25: score -= 25
        elif prob_mod < 0.35: score -= 10
        elif prob_mod > 0.55: score += 15

    elif es_visitante:
        # Invertido: favorecer si el visitante es objetivamente mejor
        if pct_vic2 > pct_vic1 + 20: score += 15
        elif pct_vic2 < pct_vic1 - 20: score -= 20

        if shots_wc2 > shots_wc1 * 1.5: score += 12
        elif shots_wc2 < shots_wc1 * 0.7: score -= 15

        if poss_wc2 > 58: score += 8
        elif poss_wc2 < 40: score -= 10

        if avg_gf2 > avg_gf1 + 1.0: score += 10
        elif avg_gf2 < avg_gf1 - 1.0: score -= 12

        # Si visitante tiene peor forma pero cuota alta con prob modelo >= 30% → moderado
        if prob_mod >= 0.30 and prob_mod < 0.40: score += 10   # apuesta de valor en underdog creíble
        if prob_mod < 0.25: score -= 25
        elif prob_mod < 0.30: score -= 12
        elif prob_mod > 0.45: score += 15

    elif es_empate:
        # Empate más probable si equipos parejos
        dif_forma  = abs(pct_vic1 - pct_vic2)
        dif_shots  = abs(shots_wc1 - shots_wc2)
        if dif_forma < 15 and dif_shots < 2: score += 15   # equipos muy parejos
        elif dif_forma > 35: score -= 20                    # uno claramente superior

        if prob_mod < 0.18: score -= 20
        elif prob_mod > 0.30: score += 10

    elif es_over:
        # Over favorecido si ambos equipos atacan mucho
        avg_goles_total = avg_gf1 + avg_gf2
        if avg_goles_total > 3.5: score += 18
        elif avg_goles_total < 2.0: score -= 15
        btts_pct = resumen_h2h.get("btts_pct", 50) if resumen_h2h else 50
        if btts_pct > 60: score += 10
        elif btts_pct < 35: score -= 12

    elif es_btts_si:
        avg_goles_total = avg_gf1 + avg_gf2
        if avg_goles_total > 3.5 and avg_gc1 > 0.8 and avg_gc2 > 0.8: score += 15
        elif avg_gc1 < 0.5 or avg_gc2 < 0.5: score -= 15  # una defensa muy sólida

    # H2H escaso: reducir confianza si < 5 partidos
    n_h2h = resumen_h2h.get("total", 0) if resumen_h2h else 0
    if n_h2h < 3:
        score *= 0.85   # -15% si casi sin historial
    elif n_h2h < 5:
        score *= 0.92

    # ── AJUSTE POR CONTEXTO DE CLASIFICACIÓN ─────────────────
    # (lo que el Poisson no ve: rotación, motivación, presión)
    if equipo1 and equipo2:
        delta_ctx, _ = ajuste_por_contexto(seleccion, mercado, equipo1, equipo2)
        score += delta_ctx

    return round(min(100, max(0, score)), 1)


def etiqueta_confianza(score):
    if score >= 75: return f"{Fore.GREEN}🟢 Alta{Style.RESET_ALL}"
    if score >= 55: return f"{Fore.YELLOW}🟡 Media{Style.RESET_ALL}"
    if score >= 35: return f"{Fore.YELLOW}🟠 Baja{Style.RESET_ALL}"
    return f"{Fore.RED}🔴 Muy baja{Style.RESET_ALL}"


def analizar_mercados(mercados_cuotas, resumen_h2h, stats_e1, stats_e2,
                      probs_poisson=None, stats_wc1=None, stats_wc2=None,
                      equipo1=None, equipo2=None):
    if not resumen_h2h: return []

    pe1 = resumen_h2h["pct_e1"]
    pe2 = resumen_h2h["pct_e2"]
    pe  = resumen_h2h["pct_e"]
    btts   = resumen_h2h["btts_pct"]
    over25 = resumen_h2h["over25_pct"]
    over35 = resumen_h2h["over35_pct"]

    # Ajuste forma reciente 70/30 (solo si H2H tiene suficientes partidos)
    n_h2h = resumen_h2h.get("total", 0)
    peso_h2h  = 0.7 if n_h2h >= 5 else (0.4 if n_h2h >= 3 else 0.15)
    peso_forma = 1 - peso_h2h

    if stats_e1 and stats_e2:
        t1 = max(stats_e1.get("total",1),1)
        t2 = max(stats_e2.get("total",1),1)
        f1 = stats_e1.get("victorias",0)/t1*100
        f2 = stats_e2.get("victorias",0)/t2*100
        a1 = pe1*peso_h2h + f1*peso_forma
        a2 = pe2*peso_h2h + f2*peso_forma
        ae = pe*peso_h2h  + 30*peso_forma
        tot = a1+a2+ae
        if tot>0: pe1,pe2,pe = a1/tot*100, a2/tot*100, ae/tot*100

    # Poisson reemplaza 1X2 cuando está disponible (más precisa)
    if probs_poisson:
        pe1 = probs_poisson["e1"]
        pe2 = probs_poisson["e2"]
        pe  = probs_poisson["emp"]

    # ── FIX CRÍTICO: Over/Under y BTTS desde Poisson de goles ──
    # Antes se usaba el H2H histórico (over25_pct), que con 0-1 partidos
    # daba 0% o 100% — produciendo EV falsos de +135%. Ahora se derivan
    # de los lambdas de goles si el Poisson está disponible.
    lg1 = probs_poisson.get("lam1") if probs_poisson else None
    lg2 = probs_poisson.get("lam2") if probs_poisson else None
    if lg1 is not None and lg2 is not None:
        lam_total = lg1 + lg2
        over25_p = prob_over_linea(lam_total, 2.5) * 100
        over35_p = prob_over_linea(lam_total, 3.5) * 100
        # BTTS desde Poisson: P(e1>=1) * P(e2>=1)
        btts_p = (1 - math.exp(-lg1)) * (1 - math.exp(-lg2)) * 100
    else:
        # Fallback: usar H2H solo si hay muestra mínima, si no, neutro 50%
        over25_p = over25 if n_h2h >= 4 else 50.0
        over35_p = over35 if n_h2h >= 4 else 35.0
        btts_p   = btts   if n_h2h >= 4 else 50.0

    probs = {
        "1X2":                   {"1": pe1/100, "X": pe/100,  "2": pe2/100},
        "BTTS":                  {"Si": btts_p/100, "No": (100-btts_p)/100},
        "Over/Under 2.5":        {"Over": over25_p/100, "Under": (100-over25_p)/100},
        "Over/Under 3.5":        {"Over": over35_p/100, "Under": (100-over35_p)/100},
        "Over/Under 2.5 goals":  {"Over": over25_p/100, "Under": (100-over25_p)/100},
    }

    resultados = []
    for mercado, cuotas in mercados_cuotas.items():
        pm = probs.get(mercado, probs.get("Over/Under 2.5", {}))
        for sel, cuota in cuotas.items():
            pm_sel = pm.get(sel)
            if pm_sel is None: continue

            ev = calcular_ev(pm_sel, cuota)
            k  = kelly(pm_sel, cuota)

            # Score de confianza contextual
            conf = calcular_confianza_contextual(
                sel, mercado, probs_poisson or {"e1": pe1, "e2": pe2, "emp": pe},
                stats_e1, stats_e2, stats_wc1, stats_wc2, resumen_h2h,
                equipo1, equipo2
            )

            # Una apuesta tiene valor REAL solo si EV>0 Y confianza >= 40
            tiene_valor_real = ev > 0 and conf >= 40

            resultados.append({
                "Mercado":       mercado,
                "Selección":     sel,
                "Cuota":         f"{cuota:.2f}",
                "Prob. Casa":    f"{prob_sin_margen(cuota,cuotas)*100:.1f}%",
                "Prob. Modelo":  f"{pm_sel*100:.1f}%",
                "EV%":           f"{ev*100:+.1f}%",
                "Confianza":     f"{conf:.0f}/100",
                "Kelly 25%":     f"{k*100:.1f}%" if tiene_valor_real else "—",
                "Valor":         f"{Fore.GREEN}✅ SÍ{Style.RESET_ALL}" if tiene_valor_real
                                 else (f"{Fore.YELLOW}⚠ EV+/ctx−{Style.RESET_ALL}" if ev>0
                                       else f"{Fore.RED}❌ No{Style.RESET_ALL}"),
                "_ev":           ev,
                "_conf":         conf,
                "_valor":        tiene_valor_real,
                "_ev_sin_conf":  ev > 0,
                "_kelly":        k if tiene_valor_real else 0.0,
            })

    # Ordenar: primero valor real (EV+ y confianza), luego por EV desc
    resultados.sort(key=lambda x: (x["_valor"], x["_ev"]), reverse=True)
    return resultados


# ────────────────────────────────────────────────────────────
#  DISPLAY
# ────────────────────────────────────────────────────────────
def banner():
    B = Fore.CYAN + Style.BRIGHT
    G = Fore.GREEN
    Y = Fore.YELLOW
    D = Style.DIM
    print(f"""
{B}╔══════════════════════════════════════════════════════════════╗
║                                                              ║
║     ██╗    ██╗ ██████╗    {Y}██████╗  ██████╗ {B}      ⚽           ║
║     ██║    ██║██╔════╝    {Y}╚════██╗██╔════╝ {B}                   ║
║     ██║ █╗ ██║██║          {Y}█████╔╝███████╗ {B}                   ║
║     ██║███╗██║██║         {Y}██╔═══╝ ██╔═══██╗{B}                   ║
║     ╚███╔███╔╝╚██████╗    {Y}███████╗╚██████╔╝{B}                   ║
║      ╚══╝╚══╝  ╚═════╝    {Y}╚══════╝ ╚═════╝ {B}                   ║
║                                                              ║
║          {G}A N A L I Z A D O R   M U N D I A L   2 0 2 6{B}        ║
║                                                              ║
║   {D}GitHub · ESPN · Poisson · EV+ · Kelly · Tiros · Corners{Style.RESET_ALL}{B}    ║
╚══════════════════════════════════════════════════════════════╝{Style.RESET_ALL}
""")

def sep(titulo="", icono="▸"):
    """Separador de sección con título centrado y estilo de barra."""
    w = 64
    if titulo:
        texto = f" {icono} {titulo} "
        p = (w - len(texto)) // 2
        izq = "═" * p
        der = "═" * (w - len(texto) - p)
        print(f"\n{Fore.CYAN}{Style.BRIGHT}{izq}{Fore.WHITE}{texto}{Fore.CYAN}{der}{Style.RESET_ALL}")
    else:
        print(f"\n{Fore.CYAN}{Style.DIM}{'─'*w}{Style.RESET_ALL}")


def barra_pct(pct, ancho=20, color=Fore.GREEN):
    """Devuelve una barra de progreso tipo ███████░░░ para un porcentaje 0-100."""
    pct = max(0, min(100, pct))
    llenos = int(round(pct / 100 * ancho))
    return f"{color}{'█'*llenos}{Style.DIM}{'░'*(ancho-llenos)}{Style.RESET_ALL}"


def color_ev(ev_pct):
    """Color según el valor de EV."""
    if ev_pct >= 10:  return Fore.GREEN + Style.BRIGHT
    if ev_pct > 0:    return Fore.GREEN
    if ev_pct > -5:   return Fore.YELLOW
    return Fore.RED

def mostrar_partidos_hoy(eventos):
    if not eventos:
        print(f"  {Fore.YELLOW}No hay partidos hoy.")
        return
    sep("PARTIDOS DE HOY — MUNDIAL 2026")
    tabla = []
    for i, e in enumerate(eventos):
        comp  = e.get("competitions",[{}])[0]
        teams = comp.get("competitors",[])
        home  = next((t for t in teams if t.get("homeAway")=="home"),{})
        away  = next((t for t in teams if t.get("homeAway")=="away"),{})
        est   = e.get("status",{}).get("type",{}).get("description","?")
        hora  = e.get("date","")[:16].replace("T"," ")+" UTC"
        sh, sa = home.get("score","-"), away.get("score","-")
        score = f"{sh}-{sa}" if est not in ["Scheduled"] else "vs"
        tabla.append([str(i+1), home.get("team",{}).get("displayName","?"),
                      score, away.get("team",{}).get("displayName","?"), est, hora])
    print(tabulate(tabla, headers=["#","Local","Score","Visitante","Estado","Hora UTC"],
                   tablefmt="rounded_outline"))

def mostrar_cuotas(mercados, prov):
    sep(f"CUOTAS AUTOMÁTICAS — {prov}")
    for m, cuotas in mercados.items():
        linea = f"  {Fore.CYAN}{m:28}{Style.RESET_ALL}"
        for sel, c in cuotas.items():
            linea += f"  {sel}: {Fore.YELLOW}{c:.3f}{Style.RESET_ALL}"
        print(linea)

def mostrar_h2h(filas, resumen):
    if not filas or not resumen:
        print(f"  {Fore.YELLOW}Sin historial H2H.")
        return
    e1, e2 = resumen["e1"], resumen["e2"]
    sep(f"H2H: {e1} vs {e2}")
    print(f"  {resumen['total']} partidos | Promedio goles: {resumen['avg_goles']:.2f}")
    print(f"\n  {Fore.GREEN}{e1}: {resumen['vic_e1']}V ({resumen['pct_e1']:.1f}%){Style.RESET_ALL}  "
          f"{Fore.YELLOW}Empates: {resumen['empates']} ({resumen['pct_e']:.1f}%){Style.RESET_ALL}  "
          f"{Fore.RED}{e2}: {resumen['vic_e2']}V ({resumen['pct_e2']:.1f}%){Style.RESET_ALL}")
    print(f"  BTTS: {resumen['btts_pct']:.1f}%  Over 2.5: {resumen['over25_pct']:.1f}%  "
          f"Over 3.5: {resumen['over35_pct']:.1f}%")
    print(f"  Prom GF  {e1}: {resumen['avg_goles_e1']:.2f}  |  {e2}: {resumen['avg_goles_e2']:.2f}")
    print()
    for f in filas[:10]:
        print(f"  {f['Fecha']}  {f['Local'][:15]:15}  {f['Result']}  "
              f"{f['Visitante'][:15]:15}  {f['Torneo'][:26]}  {f['R']}")

def mostrar_forma(filas, stats):
    if not filas: return
    sep(f"FORMA RECIENTE — {stats['equipo']}")
    print(f"  {stats['total']} partidos | Racha: {stats['racha']}")
    print(f"  V:{stats['victorias']} E:{stats['empates']} D:{stats['derrotas']}  "
          f"Prom GF:{stats['avg_gf']:.2f}  GC:{stats['avg_gc']:.2f}  "
          f"BTTS:{stats['btts_pct']:.1f}%  O2.5:{stats['over25_pct']:.1f}%  "
          f"CS:{stats['clean_sheets']}")
    print()
    for f in filas[:8]:
        print(f"  {f['Fecha']} [{f['Sede']}] vs {f['Rival']:20} {f['GF']}-{f['GC']} "
              f"{f['R']}  {f['Torneo']}")

def mostrar_stats_wc(nombre, stats_wc_equipo):
    """Muestra las stats promedio del Mundial: tiros, corners, faltas, tarjetas."""
    if not stats_wc_equipo:
        return
    n_partidos = stats_wc_equipo.get("partidos_wc", "?")
    shots  = stats_wc_equipo.get("SHOTS", 0)
    on_g   = stats_wc_equipo.get("ON GOAL", 0)
    corn   = stats_wc_equipo.get("Corner Kicks", 0)
    fouls  = stats_wc_equipo.get("Fouls", 0)
    yel    = stats_wc_equipo.get("Yellow Cards", 0)
    red    = stats_wc_equipo.get("Red Cards", 0)
    poss   = stats_wc_equipo.get("Possession", 0)
    print(f"\n  {Fore.CYAN}{nombre}{Style.RESET_ALL} (prom. {n_partidos} partido(s) en este Mundial):")
    print(f"    Tiros: {shots:.1f}  A puerta: {on_g:.1f}  Corners: {corn:.1f}  "
          f"Faltas: {fouls:.1f}  Amarillas: {yel:.1f}  Rojas: {red:.1f}  Posesión: {poss:.1f}%")

def mostrar_poisson(marcadores, lam1, lam2, e1, e2, probs_resultado):
    sep("MARCADORES MÁS PROBABLES (Modelo Poisson)", "🎯")
    total_g = lam1 + lam2
    print(f"  xG esperado → {Fore.GREEN}{e1}: {lam1:.2f}{Style.RESET_ALL}  |  "
          f"{Fore.RED}{e2}: {lam2:.2f}{Style.RESET_ALL}  |  "
          f"Total: {Fore.CYAN}{total_g:.2f} goles{Style.RESET_ALL}")

    # Barras de probabilidad por resultado
    p1, px, p2 = probs_resultado['e1'], probs_resultado['emp'], probs_resultado['e2']
    print(f"\n  {Fore.GREEN}{e1[:18]:18}{Style.RESET_ALL} {barra_pct(p1, 22, Fore.GREEN)} {p1:5.1f}%")
    print(f"  {Fore.YELLOW}{'Empate':18}{Style.RESET_ALL} {barra_pct(px, 22, Fore.YELLOW)} {px:5.1f}%")
    print(f"  {Fore.RED}{e2[:18]:18}{Style.RESET_ALL} {barra_pct(p2, 22, Fore.RED)} {p2:5.1f}%")

    # Derivados útiles del Poisson
    over25 = prob_over_linea(total_g, 2.5) * 100
    btts   = (1 - math.exp(-lam1)) * (1 - math.exp(-lam2)) * 100
    print(f"\n  {Style.DIM}Derivados:{Style.RESET_ALL}  "
          f"Over 2.5: {Fore.CYAN}{over25:.0f}%{Style.RESET_ALL}  ·  "
          f"Under 2.5: {Fore.CYAN}{100-over25:.0f}%{Style.RESET_ALL}  ·  "
          f"Ambos marcan: {Fore.CYAN}{btts:.0f}%{Style.RESET_ALL}")

    print(f"\n  {Style.BRIGHT}{'#':3} {'Marcador':9} {'Prob':16} {'Resultado':16} {'C.Justa':8}{Style.RESET_ALL}")
    print(f"  {Style.DIM}{'─'*56}{Style.RESET_ALL}")
    for i, m in enumerate(marcadores[:10]):
        score = f"{m['goles_e1']}-{m['goles_e2']}"
        res   = f"{e1[:14]} gana" if m['resultado']=='1' else (f"{e2[:14]} gana" if m['resultado']=='2' else "Empate")
        cuota_justa = round(100/m['prob'], 2) if m['prob']>0 else 999
        col = Fore.GREEN if m['resultado']=='1' else (Fore.RED if m['resultado']=='2' else Fore.YELLOW)
        minibar = barra_pct(m['prob']*5, 10, col)   # escala x5 para visibilidad
        print(f"  {i+1:2}. {col}{score:9}{Style.RESET_ALL} {minibar} {m['prob']:5.2f}% {res:16} {cuota_justa:.2f}")

def mostrar_mercados_especiales(merc_esp, e1_nombre, e2_nombre):
    """Muestra tabla de cuotas justas para corners, tarjetas, tiros, hándicap, HT."""
    if not merc_esp:
        return
    lam = merc_esp.get("_lam", {})
    sep("MERCADOS ESPECIALES — CUOTAS JUSTAS DEL MODELO")

    # Lambdas del modelo
    print(f"  Lambdas estimados:")
    print(f"  Corners → {e1_nombre}: {lam.get('corn_e1','?')}  {e2_nombre}: {lam.get('corn_e2','?')}  Total: {lam.get('corn_total','?')}")
    print(f"  Tiros totales: {lam.get('tiros','?')}  A puerta: {lam.get('og','?')}  Tarjetas: {lam.get('cards','?')}\n")

    recs = recomendar_lineas_optimas(merc_esp)

    # Agrupar por categoría
    grupos_orden = ["CORNERS TOTAL","CORNERS LOCAL","CORNERS VISITANTE",
                    "TARJETAS","TIROS TOTALES","TIROS A PUERTA","HÁNDICAP","HT RESULTADO"]

    for grupo in grupos_orden:
        filas_grupo = [r for r in recs if r["_grupo"] == grupo]
        if not filas_grupo:
            continue

        label_map = {
            "CORNERS TOTAL":      f"Corners totales (partido completo)",
            "CORNERS LOCAL":      f"Corners {e1_nombre}",
            "CORNERS VISITANTE":  f"Corners {e2_nombre}",
            "TARJETAS":           "Tarjetas (amarillas + 2×rojas)",
            "TIROS TOTALES":      "Tiros totales",
            "TIROS A PUERTA":     "Tiros a puerta",
            "HÁNDICAP":           f"Hándicap asiático ({e1_nombre})",
            "HT RESULTADO":       "Resultado al descanso",
        }
        print(f"  {Fore.CYAN}▸ {label_map.get(grupo, grupo)}{Style.RESET_ALL}")

        tabla = []
        for r in filas_grupo:
            mercado = r["Mercado"]
            # Limpiar el nombre para display compacto
            if "O/U" in mercado or "Hándicap" in mercado or "HT" in mercado:
                mercado = mercado.replace("Corners totales ", "").replace("Corners equipo 1 ", "").replace("Corners equipo 2 ", "").replace("Tarjetas ", "").replace("Tiros totales ", "").replace("Tiros a puerta ", "")
            tabla.append([mercado, r["Over %"], r["Under %"], r["C.Justa Over"], r["C.Justa Under"]])

        hdr = ["Línea", "Prob Over/1", "Prob Under/2", "C.Justa Over", "C.Justa Under"]
        if grupo == "HT RESULTADO":
            hdr = ["Resultado", "Prob", "—", "Cuota Justa", "—"]
        if grupo == "HÁNDICAP":
            hdr = ["Línea", "Prob Cubre", "Prob No Cubre", "C.Justa Cubre", "C.Justa No Cubre"]

        print(tabulate(tabla, headers=hdr, tablefmt="simple"))
        print()

    # BTTS desde Poisson
    btts = merc_esp.get("btts_poisson", {})
    if btts:
        p_si  = btts.get("Si", 0)
        p_no  = btts.get("No", 0)
        print(f"  {Fore.CYAN}▸ Ambos marcan (BTTS — Poisson){Style.RESET_ALL}")
        print(f"  Sí: {p_si*100:.1f}%  →  cuota justa {1/p_si:.2f}")
        print(f"  No: {p_no*100:.1f}%  →  cuota justa {1/p_no:.2f}")
        print()


def mostrar_mercados(resultados_ev, saldo=None, equipo1=None, equipo2=None):
    if not resultados_ev: return
    sep("ANÁLISIS EV+ POR MERCADO", "💰")
    tabla = []
    for r in resultados_ev:
        # Colorear la celda de EV según su valor
        ev_num = r["_ev"] * 100
        ev_cell = f"{color_ev(ev_num)}{r['EV%']}{Style.RESET_ALL}"
        tabla.append([
            r["Mercado"], r["Selección"], r["Cuota"],
            r["Prob. Casa"], r["Prob. Modelo"],
            ev_cell, r["Confianza"], r["Kelly 25%"], r["Valor"],
        ])
    print(tabulate(tabla,
        headers=[f"{Style.BRIGHT}Mercado","Selección","Cuota","Prob.Casa","Prob.Mod","EV%","Confianza","Kelly","Valor"+Style.RESET_ALL],
        tablefmt="rounded_outline"))

    reales  = [r for r in resultados_ev if r["_valor"]]
    solo_ev = [r for r in resultados_ev if r["_ev_sin_conf"] and not r["_valor"]]
    n_reales = len(reales)

    color = Fore.GREEN if n_reales > 0 else Fore.YELLOW
    print(f"\n  {color}● {n_reales} apuesta(s) con EV+ Y contexto favorable{Style.RESET_ALL}", end="")
    if solo_ev:
        print(f"   {Fore.YELLOW}● {len(solo_ev)} con EV+ pero contexto débil{Style.RESET_ALL}")
    else:
        print()

    # ── RECOMENDACIÓN PRINCIPAL ──────────────────────────────
    sep("RECOMENDACIÓN", "★")
    if reales:
        mejor = reales[0]
        ev_num = mejor["_ev"] * 100
        kelly_str = mejor['Kelly 25%']
        print(f"\n  {Fore.GREEN}{Style.BRIGHT}★  {mejor['Mercado']} → {mejor['Selección']}{Style.RESET_ALL}")
        print(f"  {Style.DIM}┌{'─'*50}{Style.RESET_ALL}")
        print(f"  {Style.DIM}│{Style.RESET_ALL}  Cuota: {Fore.YELLOW}{mejor['Cuota']}{Style.RESET_ALL}"
              f"   EV: {color_ev(ev_num)}{mejor['EV%']}{Style.RESET_ALL}"
              f"   Confianza: {mejor['Confianza']}")
        print(f"  {Style.DIM}│{Style.RESET_ALL}  Stake sugerido (¼ Kelly): {Fore.CYAN}{kelly_str} del saldo{Style.RESET_ALL}", end="")
        # Calcular monto si hay saldo
        if saldo:
            try:
                kpct = float(kelly_str.replace('%','')) / 100
                monto = saldo * kpct
                print(f"  →  {Fore.GREEN}L {monto:.0f}{Style.RESET_ALL}")
            except:
                print()
        else:
            print()
        print(f"  {Style.DIM}└{'─'*50}{Style.RESET_ALL}")

        if len(reales) > 1:
            print(f"\n  {Fore.CYAN}Otras con valor real:{Style.RESET_ALL}")
            for r in reales[1:]:
                print(f"    {Fore.GREEN}·{Style.RESET_ALL} {r['Mercado']} → {r['Selección']}  "
                      f"{Style.DIM}Cuota:{r['Cuota']} EV:{r['EV%']} Conf:{r['Confianza']}{Style.RESET_ALL}")

        # Recordatorio de gestión de banca
        print(f"\n  {Style.DIM}⚠ Recordatorio: ¼ Kelly ya está aplicado. No subas el stake")
        print(f"    por 'corazonada'. El valor solo se materializa con volumen.{Style.RESET_ALL}")
    elif solo_ev:
        print(f"\n  {Fore.YELLOW}⚠  No hay valor confirmado por contexto.{Style.RESET_ALL}")
        print(f"  {Style.DIM}EV+ matemático pero el contexto no lo respalda:{Style.RESET_ALL}")
        for r in solo_ev:
            print(f"    {Fore.YELLOW}·{Style.RESET_ALL} {r['Mercado']} → {r['Selección']}  "
                  f"{Style.DIM}EV:{r['EV%']} Conf:{r['Confianza']}{Style.RESET_ALL}")
        print(f"\n  {Fore.CYAN}→ Lo más rentable suele ser pasar este partido.{Style.RESET_ALL}")
    else:
        print(f"\n  {Fore.RED}✗  Sin valor en ningún mercado.{Style.RESET_ALL}")
        print(f"  {Fore.CYAN}→ Pasar es una decisión ganadora. No fuerces acción.{Style.RESET_ALL}")

    # ── AVISOS DE CONTEXTO DE CLASIFICACIÓN ──────────────────
    if equipo1 and equipo2:
        e1 = equipo1.lower(); e2 = equipo2.lower()
        if e1 in CONTEXTO_PARTIDO or e2 in CONTEXTO_PARTIDO:
            sep("CONTEXTO DE CLASIFICACIÓN (ajustado)", "🧠")
            ctx1 = CONTEXTO_PARTIDO.get(e1, "normal")
            ctx2 = CONTEXTO_PARTIDO.get(e2, "normal")
            print(f"  {equipo1}: {Fore.YELLOW}{ctx1}{Style.RESET_ALL}   |   {equipo2}: {Fore.YELLOW}{ctx2}{Style.RESET_ALL}")
            # Recolectar avisos únicos de la mejor selección y del Over/Under
            todos_avisos = []
            for sel in ["1", "2", "Over", "Under", "Si"]:
                _, avisos = ajuste_por_contexto(sel, "", equipo1, equipo2)
                for a in avisos:
                    if a not in todos_avisos:
                        todos_avisos.append(a)
            if todos_avisos:
                print(f"\n  {Style.DIM}Efectos aplicados a la confianza:{Style.RESET_ALL}")
                for a in todos_avisos:
                    print(f"    {Fore.CYAN}▸{Style.RESET_ALL} {a}")
            print(f"\n  {Style.DIM}Esto es lo que el Poisson NO ve. La confianza de arriba ya")
            print(f"  incluye estos ajustes.{Style.RESET_ALL}")

def mostrar_tabla_grupos(grupos):
    if not grupos: return
    sep("TABLA DE GRUPOS — MUNDIAL 2026")
    for nombre, equipos in list(grupos.items()):
        print(f"\n  {Fore.CYAN}{nombre}{Style.RESET_ALL}")
        print(tabulate(equipos, headers="keys", tablefmt="simple"))


# ────────────────────────────────────────────────────────────
#  FLUJO PRINCIPAL DE ANÁLISIS
# ────────────────────────────────────────────────────────────
def analizar_partido(equipo1, equipo2, df, mercados_manuales=None, modo_silencioso=False):
    # En modo silencioso (resumen de jornada) suprimimos los prints de progreso
    import io, contextlib
    _buf = io.StringIO()
    _ctx = contextlib.redirect_stdout(_buf) if modo_silencioso else contextlib.nullcontext()

    with _ctx:
        return _analizar_partido_impl(equipo1, equipo2, df, mercados_manuales)


def _analizar_partido_impl(equipo1, equipo2, df, mercados_manuales=None):
    print(f"\n{Fore.CYAN}🔍 Analizando: {equipo1} vs {equipo2}{Style.RESET_ALL}\n")

    # 1. Cuotas ESPN automáticas
    mercados_finales, proveedor = {}, None
    print(f"  {Fore.YELLOW}🌐 Buscando cuotas ESPN...", end=" ", flush=True)
    event_id, event_name = buscar_evento_espn(equipo1, equipo2)
    if event_id:
        mercados_espn, proveedor = obtener_cuotas_espn(event_id)
        if mercados_espn:
            mercados_finales = mercados_espn
            print(f"{Fore.GREEN}✓ ({proveedor}){Style.RESET_ALL}")
        else:
            print(f"{Fore.YELLOW}Sin cuotas disponibles aún{Style.RESET_ALL}")
    else:
        print(f"{Fore.YELLOW}Partido no encontrado en ESPN{Style.RESET_ALL}")

    if mercados_manuales:
        mercados_finales.update(mercados_manuales)

    # 2. Stats del Mundial (ESPN scraping) + rematadores
    stats_wc    = obtener_stats_mundiales_todos()
    todos_shoot = obtener_rematadores_mundial()
    st_e1  = get_stats_equipo(equipo1, stats_wc)
    st_e2  = get_stats_equipo(equipo2, stats_wc)
    rem_e1 = get_rematadores_equipo(equipo1, todos_shoot)
    rem_e2 = get_rematadores_equipo(equipo2, todos_shoot)

    # 3. Análisis histórico
    filas_h2h, res_h2h = analisis_h2h(df, equipo1, equipo2, n=20)
    filas_f1,  stats_f1 = forma_reciente(df, equipo1, n=10)
    filas_f2,  stats_f2 = forma_reciente(df, equipo2, n=10)
    stats_wc1, _ = analisis_mundial(df, equipo1, n=15)
    stats_wc2, _ = analisis_mundial(df, equipo2, n=15)

    # 4. Matriz de Poisson
    marcadores = []
    probs_poisson = None
    lam1 = lam2 = 1.5
    if res_h2h and stats_f1 and stats_f2:
        lam1 = calcular_lambda(equipo1, equipo2, st_e1, st_e2,
                               res_h2h["avg_goles_e1"], res_h2h["avg_goles_e2"],
                               stats_f1["avg_gf"], stats_f2["avg_gc"])
        lam2 = calcular_lambda(equipo2, equipo1, st_e2, st_e1,
                               res_h2h["avg_goles_e2"], res_h2h["avg_goles_e1"],
                               stats_f2["avg_gf"], stats_f1["avg_gc"])
        marcadores, probs_poisson = matriz_poisson(lam1, lam2, equipo1, equipo2)

    # 4b. Mercados especiales (corners, tarjetas, tiros, hándicap, HT)
    merc_especiales = modelar_mercados_especiales(st_e1, st_e2, lam1, lam2,
                                                   n_h2h=res_h2h.get("total", 0) if res_h2h else 0)

    # 5. EV+ con confianza contextual
    resultados_ev = []
    if mercados_finales and res_h2h:
        resultados_ev = analizar_mercados(
            mercados_finales, res_h2h, stats_f1, stats_f2,
            probs_poisson, st_e1, st_e2,
            equipo1, equipo2
        )

    # ── OUTPUT ────────────────────────────────────────────────
    if mercados_finales:
        prov_label = proveedor or "ESPN"
        if mercados_manuales: prov_label += " + Hondubet"
        mostrar_cuotas(mercados_finales, prov_label)

    mostrar_h2h(filas_h2h, res_h2h)
    mostrar_forma(filas_f1, stats_f1)
    mostrar_forma(filas_f2, stats_f2)

    # Stats mundiales
    e1_nombre = stats_f1.get("equipo", equipo1)
    e2_nombre = stats_f2.get("equipo", equipo2)
    sep("STATS EN ESTE MUNDIAL (ESPN)")
    mostrar_stats_wc(e1_nombre, st_e1)
    mostrar_stats_wc(e2_nombre, st_e2)

    # Rematadores a puerta
    sep("REMATADORES A PUERTA — MUNDIAL 2026")
    mostrar_rematadores_equipo(e1_nombre, rem_e1)
    mostrar_rematadores_equipo(e2_nombre, rem_e2)

    # Historial mundiales
    if stats_wc1 or stats_wc2:
        sep("HISTORIAL MUNDIALES (GitHub)")
        if stats_wc1:
            print(f"  {e1_nombre}: {stats_wc1['partidos']}PJ "
                  f"{stats_wc1['victorias']}V {stats_wc1['empates']}E {stats_wc1['derrotas']}D | "
                  f"{stats_wc1['goles_favor']} GF | {stats_wc1['pct_victoria']}% victorias")
        if stats_wc2:
            print(f"  {e2_nombre}: {stats_wc2['partidos']}PJ "
                  f"{stats_wc2['victorias']}V {stats_wc2['empates']}E {stats_wc2['derrotas']}D | "
                  f"{stats_wc2['goles_favor']} GF | {stats_wc2['pct_victoria']}% victorias")

    if marcadores:
        mostrar_poisson(marcadores, lam1, lam2, e1_nombre, e2_nombre, probs_poisson)

    mostrar_mercados_especiales(merc_especiales, e1_nombre, e2_nombre)

    # Recomendación dedicada de corners
    mostrar_recomendacion_corners(merc_especiales, e1_nombre, e2_nombre, SALDO_USUARIO)

    # Mercados Hondubet derivados: escalera + señales fuertes
    mercados_hb = derivar_mercados_hondubet(
        lam1, lam2, probs_poisson, merc_especiales, e1_nombre, e2_nombre
    )
    mostrar_escalera_y_senales(mercados_hb, e1_nombre, e2_nombre)

    if mercados_finales:
        mostrar_mercados(resultados_ev, SALDO_USUARIO, equipo1, equipo2)

    # Adjuntar la escalera al primer resultado para que la jornada la recoja
    escalera = filtrar_escalera(mercados_hb)
    if resultados_ev and escalera:
        resultados_ev[0]["_escalera"] = escalera

    return resultados_ev


# ────────────────────────────────────────────────────────────
#  MENÚ
# ────────────────────────────────────────────────────────────
def pedir_cuotas_manual(e1, e2):
    mercados = {}
    print(f"\n  {Fore.YELLOW}Cuotas de Hondubet (Enter para omitir){Style.RESET_ALL}")

    for label, key, sels in [
        ("1X2", "1X2", [(f"{e1} (1)","1"), ("Empate (X)","X"), (f"{e2} (2)","2")]),
        ("BTTS", "BTTS", [("BTTS Sí","Si"), ("BTTS No","No")]),
        ("Over/Under 2.5", "Over/Under 2.5", [("Over 2.5","Over"), ("Under 2.5","Under")]),
        ("Over/Under 3.5", "Over/Under 3.5", [("Over 3.5","Over"), ("Under 3.5","Under")]),
    ]:
        print(f"\n  --- {label} ---")
        cuotas = {}
        for prompt, sel in sels:
            v = input(f"  {prompt}: ").strip()
            try: cuotas[sel] = float(v)
            except: pass
        if len(cuotas) == len(sels):
            mercados[key] = cuotas
    return mercados or None


def stake_lempiras(kelly_frac, banca, tope_pct=0.05):
    """
    Calcula el stake en Lempiras para una banca dada, aplicando ¼ Kelly
    pero con un TOPE DE SEGURIDAD (default 5% de la banca).

    El Kelly puro a veces sugiere 15-18% en una sola apuesta, que es
    demasiado riesgo en un evento. Este tope protege la banca.

    Devuelve (monto, fue_topeado).
    """
    if kelly_frac <= 0 or banca <= 0:
        return 0.0, False
    frac_aplicada = min(kelly_frac, tope_pct)
    fue_topeado = kelly_frac > tope_pct
    return banca * frac_aplicada, fue_topeado


def resumen_jornada(df):
    """
    Analiza todos los partidos programados (hoy o mañana) y muestra
    una vista consolidada con las 2 mejores apuestas por partido.
    """
    print()
    cual = input(f"  {Fore.CYAN}¿Jornada de HOY (h) o MAÑANA (m)? {Style.RESET_ALL}").strip().lower()
    if cual == "m":
        fecha = (datetime.today() + timedelta(days=1)).strftime("%Y%m%d")
        fecha_label = (datetime.today() + timedelta(days=1)).strftime("%d/%m/%Y (Mañana)")
    else:
        fecha = datetime.now().strftime("%Y%m%d")
        fecha_label = datetime.now().strftime("%d/%m/%Y (Hoy)")

    modo = input(f"  {Fore.CYAN}¿Resumen rápido (r) o análisis DETALLADO de cada partido (d)? {Style.RESET_ALL}").strip().lower()
    detallado = (modo == "d")

    eventos = obtener_partidos_fecha(fecha)
    if not eventos:
        print(f"  {Fore.YELLOW}No hay partidos para esa fecha.{Style.RESET_ALL}")
        return

    sep(f"RESUMEN DE JORNADA — {fecha_label.upper()}", "📋")
    n_modo = "DETALLADO" if detallado else "rápido"
    print(f"  {Style.DIM}Analizando {len(eventos)} partido(s) en modo {n_modo}... "
          f"esto puede tardar un momento.{Style.RESET_ALL}\n")

    consolidado = []
    for e in eventos:
        comp  = e.get("competitions", [{}])[0]
        teams = comp.get("competitors", [])
        home  = next((t for t in teams if t.get("homeAway") == "home"), {})
        away  = next((t for t in teams if t.get("homeAway") == "away"), {})
        h_name = home.get("team", {}).get("displayName", "?")
        a_name = away.get("team", {}).get("displayName", "?")
        if home.get("team", {}).get("displayName") is None:
            continue

        if detallado:
            # Análisis completo visible de cada partido
            sep(f"{h_name} vs {a_name}", "⚽")
            try:
                resultados = analizar_partido(h_name, a_name, df, modo_silencioso=False)
            except Exception as ex:
                print(f"    {Fore.RED}No se pudo analizar ({ex}){Style.RESET_ALL}")
                continue
        else:
            print(f"  {Fore.CYAN}⚙ {h_name} vs {a_name}...{Style.RESET_ALL}", flush=True)
            try:
                resultados = analizar_partido(h_name, a_name, df, modo_silencioso=True)
            except Exception as ex:
                print(f"    {Fore.RED}No se pudo analizar ({ex}){Style.RESET_ALL}")
                continue

        if not resultados:
            continue
        # Las 2 mejores con EV+ (prioriza valor real, luego EV)
        mejores = [r for r in resultados if r["_ev_sin_conf"]][:2]
        # Escalera del partido (adjuntada al primer resultado)
        escalera = None
        for r in resultados:
            if r.get("_escalera"):
                escalera = r["_escalera"]
                break
        consolidado.append((h_name, a_name, mejores, escalera))

    # ── Tabla consolidada ──
    sep("MEJORES 2 APUESTAS POR PARTIDO", "🏆")
    if not consolidado:
        print(f"  {Fore.YELLOW}No se encontraron apuestas con valor en la jornada.{Style.RESET_ALL}")
        return

    filas = []
    for h, a, mejores, _esc in consolidado:
        partido = f"{h[:12]} v {a[:12]}"
        if not mejores:
            filas.append([partido, f"{Style.DIM}— sin valor —{Style.RESET_ALL}", "", "", "", "", ""])
            continue
        for i, r in enumerate(mejores):
            ev_num = r["_ev"] * 100
            valor_icon = "✅" if r["_valor"] else "⚠"
            kelly_frac = r.get("_kelly", 0.0)
            # Stake para las dos bancas, con tope de seguridad del 5%
            monto_1000, top1 = stake_lempiras(kelly_frac, 1000)
            monto_2500, top2 = stake_lempiras(kelly_frac, 2500)
            # Solo mostrar monto si la apuesta tiene valor real (✅)
            if r["_valor"] and kelly_frac > 0:
                s1000 = f"L{monto_1000:.0f}{'*' if top1 else ''}"
                s2500 = f"L{monto_2500:.0f}{'*' if top2 else ''}"
            else:
                s1000 = f"{Style.DIM}—{Style.RESET_ALL}"
                s2500 = f"{Style.DIM}—{Style.RESET_ALL}"
            filas.append([
                partido if i == 0 else "",
                f"{r['Mercado']} → {r['Selección']}",
                r["Cuota"],
                f"{color_ev(ev_num)}{r['EV%']}{Style.RESET_ALL}",
                f"{valor_icon} {r['Confianza']}",
                s1000,
                s2500,
            ])
    print(tabulate(filas,
        headers=[f"{Style.BRIGHT}Partido","Apuesta","Cuota","EV%","Conf",
                 "Bank 1000","Bank 2500"+Style.RESET_ALL],
        tablefmt="rounded_outline"))

    print(f"\n  {Style.DIM}✅ = valor real (EV+ y contexto)   ⚠ = EV+ pero contexto débil{Style.RESET_ALL}")
    print(f"  {Style.DIM}Stake = ¼ Kelly con tope de seguridad 5%.  (*) = Kelly pedía más, topado al 5%.{Style.RESET_ALL}")
    print(f"  {Fore.YELLOW}Prioriza las ✅. Las ⚠ son más arriesgadas — stake mínimo o pasar.{Style.RESET_ALL}")
    # Totales de exposición por banca (solo apuestas con valor real)
    total_1000 = sum(stake_lempiras(r.get("_kelly",0), 1000)[0]
                     for _,_,ms,_ in consolidado for r in ms if r["_valor"])
    total_2500 = sum(stake_lempiras(r.get("_kelly",0), 2500)[0]
                     for _,_,ms,_ in consolidado for r in ms if r["_valor"])
    if total_1000 > 0 or total_2500 > 0:
        print(f"\n  {Fore.CYAN}Exposición total de la jornada (si juegas TODAS las ✅):{Style.RESET_ALL}")
        print(f"    Banca L1000 → L{total_1000:.0f} ({total_1000/1000*100:.0f}% de la banca)")
        print(f"    Banca L2500 → L{total_2500:.0f} ({total_2500/2500*100:.0f}% de la banca)")
        if total_1000/1000 > 0.20:
            print(f"  {Fore.YELLOW}⚠ Estás exponiendo más del 20% de la banca en un día. "
                  f"Considera jugar solo las 2-3 mejores, no todas.{Style.RESET_ALL}")

    # ── Tabla de ESCALERA por partido ──
    escaleras = [(h, a, esc) for h, a, _m, esc in consolidado if esc]
    if escaleras:
        sep("RETO ESCALERA — APUESTA MÁS SEGURA POR PARTIDO", "🪜")
        print(f"  {Style.DIM}La selección de mayor probabilidad de cada partido, "
              f"para armar tu escalera (cuota objetivo ~1.30-1.35).{Style.RESET_ALL}\n")
        filas_esc = []
        for h, a, esc in escaleras:
            partido = f"{h[:12]} v {a[:12]}"
            cj = esc["cuota_justa"]
            prob = esc["prob"] * 100
            # Marcar cuáles caen bien en rango de escalera
            if cj <= 1.36:
                nota = f"{Fore.GREEN}✓ ideal{Style.RESET_ALL}"
            elif cj <= 1.50:
                nota = f"{Fore.YELLOW}~ aceptable{Style.RESET_ALL}"
            else:
                nota = f"{Style.DIM}menos segura{Style.RESET_ALL}"
            filas_esc.append([
                partido,
                f"{esc['mercado']} → {esc['seleccion']}"[:42],
                f"{prob:.0f}%",
                f"{cj:.2f}",
                nota,
            ])
        print(tabulate(filas_esc,
            headers=[f"{Style.BRIGHT}Partido","Escalera (más segura)","Prob","C.Justa","Nota"+Style.RESET_ALL],
            tablefmt="rounded_outline"))
        print(f"\n  {Fore.YELLOW}⚠ Escalera = encadenar varias cuotas bajas. Recuerda: cada eslabón "
              f"multiplica el riesgo.{Style.RESET_ALL}")
        print(f"  {Style.DIM}Si fallas un solo partido, pierdes toda la escalera. "
              f"3-4 eslabones máximo es lo sensato.{Style.RESET_ALL}")


def menu_interactivo(df, goles):
    global SALDO_USUARIO, CONTEXTO_PARTIDO
    banner()
    while True:
        sep("MENÚ PRINCIPAL")
        saldo_label = f"  {Fore.GREEN}[Saldo: L {SALDO_USUARIO:.0f}]{Style.RESET_ALL}" if SALDO_USUARIO else f"  {Style.DIM}[Saldo no configurado]{Style.RESET_ALL}"
        opciones = [
            ("1", "Partidos de HOY"),
            ("2", "Partidos de MAÑANA"),
            ("3", "Analizar partido  [cuotas ESPN automáticas + Poisson]"),
            ("4", "Analizar partido  [ESPN + cuotas Hondubet manual]"),
            ("5", "Tabla de grupos"),
            ("6", "Forma reciente de un equipo"),
            ("7", "Stats del Mundial por equipo"),
            ("8", "Top rematadores a puerta — Mundial 2026"),
            ("9", "Analizar JORNADA completa  [todos los partidos + stake L1000/L2500]"),
            ("C", "Configurar CONTEXTO de un partido  [clasificado/se juega la vida]"),
            ("S", f"Configurar saldo (gestión de banca){saldo_label}"),
            ("0", "Salir"),
        ]
        for num, desc in opciones:
            print(f"  {Fore.CYAN}{num}{Style.RESET_ALL}. {desc}")
        print()
        op = input(f"{Fore.YELLOW}  Opción: {Style.RESET_ALL}").strip()

        if op == "1":
            hoy = datetime.now().strftime("%Y%m%d")
            hoy_label = datetime.now().strftime("%d/%m/%Y (Hoy)")
            eventos = obtener_partidos_fecha(hoy)
            mostrar_partidos_fecha(hoy_label, eventos)

        elif op == "2":
            man = (datetime.today() + timedelta(days=1)).strftime("%Y%m%d")
            man_label = (datetime.today() + timedelta(days=1)).strftime("%d/%m/%Y (Mañana)")
            eventos = obtener_partidos_fecha(man)
            mostrar_partidos_fecha(man_label, eventos)

        elif op == "3":
            print()
            e1 = input(f"  {Fore.CYAN}Equipo local (inglés): {Style.RESET_ALL}").strip()
            e2 = input(f"  {Fore.CYAN}Equipo visitante (inglés): {Style.RESET_ALL}").strip()
            analizar_partido(e1, e2, df)

        elif op == "4":
            print()
            e1 = input(f"  {Fore.CYAN}Equipo local (inglés): {Style.RESET_ALL}").strip()
            e2 = input(f"  {Fore.CYAN}Equipo visitante (inglés): {Style.RESET_ALL}").strip()
            manuales = pedir_cuotas_manual(e1, e2)
            analizar_partido(e1, e2, df, manuales)

        elif op == "5":
            mostrar_tabla_grupos(obtener_tabla_grupos())

        elif op == "6":
            print()
            eq = input(f"  {Fore.CYAN}Equipo (inglés): {Style.RESET_ALL}").strip()
            n  = input("  ¿Cuántos partidos? (default 10): ").strip()
            n  = int(n) if n.isdigit() else 10
            filas, stats = forma_reciente(df, eq, n)
            mostrar_forma(filas, stats)

        elif op == "7":
            stats_wc = obtener_stats_mundiales_todos()
            sep("STATS MUNDIALES — TODOS LOS EQUIPOS")
            tabla = []
            for eq, s in sorted(stats_wc.items()):
                tabla.append([eq, s.get("partidos_wc","?"),
                               f"{s.get('SHOTS',0):.1f}", f"{s.get('ON GOAL',0):.1f}",
                               f"{s.get('Corner Kicks',0):.1f}", f"{s.get('Fouls',0):.1f}",
                               f"{s.get('Yellow Cards',0):.1f}", f"{s.get('Possession',0):.1f}%"])
            print(tabulate(tabla,
                headers=["Equipo","PJ","Tiros","A puerta","Corners","Faltas","Amarillas","Posesión"],
                tablefmt="rounded_outline"))

        elif op == "8":
            todos_shoot = obtener_rematadores_mundial()
            sep("TOP REMATADORES A PUERTA — MUNDIAL 2026")
            print()
            # Ordenar por tiros a puerta
            top_sot = sorted(todos_shoot.items(), key=lambda x: x[1]["sot"], reverse=True)[:30]
            tabla = []
            for jname, d in top_sot:
                sot_pp = d["sot"] / d["partidos"] if d["partidos"] else 0
                tabla.append([jname, d["team"], d["partidos"],
                               f"{d['shots']:.0f}", f"{d['sot']:.0f}", f"{sot_pp:.1f}"])
            print(tabulate(tabla,
                headers=["Jugador","Equipo","PJ","Tiros","A Puerta","SOT/PJ"],
                tablefmt="rounded_outline"))

            # Filtrar por equipo
            print()
            eq = input(f"  {Fore.CYAN}Ver rematadores de un equipo específico (Enter para omitir): {Style.RESET_ALL}").strip()
            if eq:
                rems = get_rematadores_equipo(eq, todos_shoot, top_n=10)
                sep(f"REMATADORES — {eq.upper()}")
                mostrar_rematadores_equipo(eq, rems)

        elif op == "9":
            resumen_jornada(df)

        elif op.upper() == "C":
            print()
            print(f"  {Fore.CYAN}Configurar contexto de clasificación de un equipo{Style.RESET_ALL}")
            print(f"  {Style.DIM}Esto ajusta la confianza de las recomendaciones según lo que")
            print(f"  el modelo no puede ver: si un equipo ya clasificó (puede rotar) o se")
            print(f"  juega la vida (sale a todo).{Style.RESET_ALL}\n")
            eq = input(f"  {Fore.CYAN}Equipo (inglés, igual que lo escribes al analizar): {Style.RESET_ALL}").strip()
            if eq:
                print(f"\n  Estados disponibles:")
                print(f"    {Fore.GREEN}1{Style.RESET_ALL}. clasificado   {Style.DIM}(ya en octavos, puede rotar/relajarse){Style.RESET_ALL}")
                print(f"    {Fore.GREEN}2{Style.RESET_ALL}. primero       {Style.DIM}(clasificado y asegurado 1º, máxima relajación){Style.RESET_ALL}")
                print(f"    {Fore.GREEN}3{Style.RESET_ALL}. juega_vida    {Style.DIM}(necesita resultado sí o sí, máxima motivación){Style.RESET_ALL}")
                print(f"    {Fore.GREEN}4{Style.RESET_ALL}. eliminado     {Style.DIM}(sin nada en juego){Style.RESET_ALL}")
                print(f"    {Fore.GREEN}5{Style.RESET_ALL}. normal        {Style.DIM}(se juega posición normal — quita el contexto){Style.RESET_ALL}")
                est_op = input(f"\n  {Fore.CYAN}Estado (1-5): {Style.RESET_ALL}").strip()
                mapa = {"1": "clasificado", "2": "primero", "3": "juega_vida", "4": "eliminado", "5": "normal"}
                estado = mapa.get(est_op)
                if estado:
                    if estado == "normal":
                        CONTEXTO_PARTIDO.pop(eq.lower(), None)
                        print(f"  {Fore.GREEN}✓ Contexto de {eq} restablecido a normal.{Style.RESET_ALL}")
                    else:
                        CONTEXTO_PARTIDO[eq.lower()] = estado
                        print(f"  {Fore.GREEN}✓ {eq} → {estado}{Style.RESET_ALL}")
                        print(f"  {Style.DIM}Se aplicará al analizar cualquier partido que incluya a {eq}.{Style.RESET_ALL}")
                else:
                    print(f"  {Fore.RED}Opción no válida.{Style.RESET_ALL}")
            # Mostrar contexto actual
            if CONTEXTO_PARTIDO:
                print(f"\n  {Fore.CYAN}Contextos configurados:{Style.RESET_ALL}")
                for e, s in CONTEXTO_PARTIDO.items():
                    print(f"    · {e} → {s}")

        elif op.upper() == "S":
            print()
            v = input(f"  {Fore.CYAN}Saldo actual en Lempiras (L): {Style.RESET_ALL}").strip()
            try:
                SALDO_USUARIO = float(v.replace(",", "").replace("L", "").strip())
                print(f"  {Fore.GREEN}✓ Saldo configurado: L {SALDO_USUARIO:.0f}{Style.RESET_ALL}")
                print(f"  {Style.DIM}Ahora las recomendaciones mostrarán el monto en L (¼ Kelly).{Style.RESET_ALL}")
                # Aviso de límite de banca saludable
                print(f"  {Fore.YELLOW}Tip: regla saludable → nunca más del 3-5% del saldo por apuesta.{Style.RESET_ALL}")
            except:
                print(f"  {Fore.RED}Valor no válido.{Style.RESET_ALL}")

        elif op == "0":
            print(f"\n{Fore.CYAN}¡Hasta la próxima! Apuesta con cabeza. ⚽{Style.RESET_ALL}\n")
            break
        else:
            print(f"  {Fore.RED}Opción no válida.{Style.RESET_ALL}")


# ────────────────────────────────────────────────────────────
#  ENTRY POINT
# ────────────────────────────────────────────────────────────
if __name__ == "__main__":
    df, goles = cargar_dataset()
    menu_interactivo(df, goles)

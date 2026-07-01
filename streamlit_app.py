"""
=============================================================
  ANALIZADOR MUNDIAL 2026 — Interfaz Web (Streamlit)
  Envoltura sobre analizador.py (motor intacto)
=============================================================
Esta app NO reescribe la lógica: importa analizador.py como
motor y captura su salida para mostrarla en el navegador.
"""

import io
import re
import contextlib
from datetime import datetime, timedelta

import streamlit as st

import analizador as az

# ────────────────────────────────────────────────────────────
#  UTILIDADES
# ────────────────────────────────────────────────────────────
_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def strip_ansi(texto: str) -> str:
    """Quita los códigos de color de colorama para mostrar texto limpio."""
    return _ANSI.sub("", texto)


def capturar(fn, *args, **kwargs) -> str:
    """Ejecuta una función del motor y devuelve su salida (stdout) sin colores."""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        try:
            fn(*args, **kwargs)
        except Exception as e:  # noqa: BLE001
            print(f"\n[ERROR] {type(e).__name__}: {e}")
    return strip_ansi(buf.getvalue())


def capturar_con_retorno(fn, *args, **kwargs):
    """Como capturar(), pero también devuelve el valor de retorno de la función."""
    buf = io.StringIO()
    ret = None
    with contextlib.redirect_stdout(buf):
        try:
            ret = fn(*args, **kwargs)
        except Exception as e:  # noqa: BLE001
            print(f"\n[ERROR] {type(e).__name__}: {e}")
    return strip_ansi(buf.getvalue()), ret


@st.cache_data(show_spinner="📦 Cargando dataset histórico (49k+ partidos)...", ttl=3600)
def cargar_dataset_cached():
    salida = io.StringIO()
    with contextlib.redirect_stdout(salida):
        df, goles = az.cargar_dataset()
    return df, goles


def mostrar_salida(texto: str):
    """Muestra la salida del motor en un bloque monoespaciado legible."""
    if texto.strip():
        st.code(texto, language=None)
    else:
        st.info("El motor no devolvió salida para esta acción.")


# ────────────────────────────────────────────────────────────
#  RÉPLICAS WEB DE FLUJOS QUE USABAN input()
# ────────────────────────────────────────────────────────────
def _analizar_jornada_web(df, fecha, fecha_label, detallado):
    """Versión de resumen_jornada() sin input(): recibe fecha y modo directo."""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        eventos = az.obtener_partidos_fecha(fecha)
        if not eventos:
            print("  No hay partidos para esa fecha.")
        else:
            az.sep(f"RESUMEN DE JORNADA — {fecha_label.upper()}", "📋")
            print(f"  Analizando {len(eventos)} partido(s)...\n")
            consolidado = []
            for e in eventos:
                comp = e.get("competitions", [{}])[0]
                teams = comp.get("competitors", [])
                home = next((t for t in teams if t.get("homeAway") == "home"), {})
                away = next((t for t in teams if t.get("homeAway") == "away"), {})
                h_name = home.get("team", {}).get("displayName", "?")
                a_name = away.get("team", {}).get("displayName", "?")
                if home.get("team", {}).get("displayName") is None:
                    continue
                if detallado:
                    az.sep(f"{h_name} vs {a_name}", "⚽")
                try:
                    resultados = az.analizar_partido(
                        h_name, a_name, df, modo_silencioso=(not detallado)
                    )
                except Exception as ex:  # noqa: BLE001
                    print(f"    No se pudo analizar ({ex})")
                    continue
                if not resultados:
                    continue
                mejores = [r for r in resultados if r["_ev_sin_conf"]][:2]
                escalera = None
                for r in resultados:
                    if r.get("_escalera"):
                        escalera = r["_escalera"]
                        break
                consolidado.append((h_name, a_name, mejores, escalera))

            az.sep("MEJORES 2 APUESTAS POR PARTIDO", "🏆")
            if not consolidado:
                print("  No se encontraron apuestas con valor en la jornada.")
            else:
                filas = []
                for h, a, mejores, _esc in consolidado:
                    partido = f"{h[:12]} v {a[:12]}"
                    if not mejores:
                        filas.append([partido, "— sin valor —", "", "", "", "", ""])
                        continue
                    for i, r in enumerate(mejores):
                        ev_num = r["_ev"] * 100
                        valor_icon = "OK" if r["_valor"] else "!"
                        kelly_frac = r.get("_kelly", 0.0)
                        m1000, t1 = az.stake_lempiras(kelly_frac, 1000)
                        m2500, t2 = az.stake_lempiras(kelly_frac, 2500)
                        if r["_valor"] and kelly_frac > 0:
                            s1000 = f"L{m1000:.0f}{'*' if t1 else ''}"
                            s2500 = f"L{m2500:.0f}{'*' if t2 else ''}"
                        else:
                            s1000 = s2500 = "—"
                        filas.append([
                            partido if i == 0 else "",
                            f"{r['Mercado']} -> {r['Selección']}",
                            r["Cuota"], f"{r['EV%']}",
                            f"{valor_icon} {r['Confianza']}", s1000, s2500,
                        ])
                print(az.tabulate(
                    filas,
                    headers=["Partido", "Apuesta", "Cuota", "EV%", "Conf", "Bank 1000", "Bank 2500"],
                    tablefmt="rounded_outline",
                ))
                print("\n  OK = valor real (EV+ y contexto)   ! = EV+ pero contexto débil")
                print("  Stake = 1/4 Kelly con tope de seguridad 5%.  (*) = topado al 5%.")

                escaleras = [(h, a, esc) for h, a, _m, esc in consolidado if esc]
                if escaleras:
                    az.sep("RETO ESCALERA — MÁS SEGURA POR PARTIDO", "🪜")
                    filas_esc = []
                    for h, a, esc in escaleras:
                        partido = f"{h[:12]} v {a[:12]}"
                        cj = esc["cuota_justa"]
                        prob = esc["prob"] * 100
                        nota = "ideal" if cj <= 1.36 else ("aceptable" if cj <= 1.50 else "menos segura")
                        filas_esc.append([
                            partido, f"{esc['mercado']} -> {esc['seleccion']}"[:42],
                            f"{prob:.0f}%", f"{cj:.2f}", nota,
                        ])
                    print(az.tabulate(
                        filas_esc,
                        headers=["Partido", "Escalera (más segura)", "Prob", "C.Justa", "Nota"],
                        tablefmt="rounded_outline",
                    ))
                    print("\n  Escalera = encadenar cuotas bajas. Cada eslabón multiplica el riesgo.")
                    print("  Si fallas un solo partido, pierdes toda la escalera. 3-4 eslabones máx.")
    return strip_ansi(buf.getvalue())


def _mostrar_top_rematadores():
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        todos = az.obtener_rematadores_mundial()
        az.sep("TOP REMATADORES A PUERTA — MUNDIAL 2026")
        top = sorted(todos.items(), key=lambda x: x[1]["sot"], reverse=True)[:30]
        tabla = []
        for jname, d in top:
            sot_pp = d["sot"] / d["partidos"] if d["partidos"] else 0
            tabla.append([jname, d["team"], d["partidos"],
                          f"{d['shots']:.0f}", f"{d['sot']:.0f}", f"{sot_pp:.1f}"])
        print(az.tabulate(
            tabla,
            headers=["Jugador", "Equipo", "PJ", "Tiros", "A Puerta", "SOT/PJ"],
            tablefmt="rounded_outline",
        ))
    return strip_ansi(buf.getvalue())


def _mostrar_stats_todos():
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        stats_wc = az.obtener_stats_mundiales_todos()
        az.sep("STATS MUNDIALES — TODOS LOS EQUIPOS")
        tabla = []
        for eq, s in sorted(stats_wc.items()):
            tabla.append([eq, s.get("partidos_wc", "?"),
                          f"{s.get('SHOTS', 0):.1f}", f"{s.get('ON GOAL', 0):.1f}",
                          f"{s.get('Corner Kicks', 0):.1f}", f"{s.get('Fouls', 0):.1f}",
                          f"{s.get('Yellow Cards', 0):.1f}", f"{s.get('Possession', 0):.1f}%"])
        print(az.tabulate(
            tabla,
            headers=["Equipo", "PJ", "Tiros", "A puerta", "Corners", "Faltas", "Amarillas", "Posesión"],
            tablefmt="rounded_outline",
        ))
    return strip_ansi(buf.getvalue())


# ────────────────────────────────────────────────────────────
#  CONFIG DE PÁGINA
# ────────────────────────────────────────────────────────────
st.set_page_config(
    page_title="Analizador Mundial 2026",
    page_icon="⚽",
    layout="wide",
    initial_sidebar_state="expanded",
)

st.title("⚽ Analizador de Partidos — Mundial 2026")
st.caption(
    "Matriz de Poisson · EV+ / Kelly · Corners · Tarjetas · Tiros · "
    "Mercados Hondubet · Reto Escalera — datos GitHub + ESPN API"
)

# Cargar dataset una sola vez
try:
    df, goles = cargar_dataset_cached()
    st.sidebar.success(f"Dataset: {len(df):,} partidos")
except Exception as e:  # noqa: BLE001
    st.error(f"No se pudo cargar el dataset histórico: {e}")
    st.stop()


# ────────────────────────────────────────────────────────────
#  SIDEBAR: BANCA + CONTEXTO
# ────────────────────────────────────────────────────────────
st.sidebar.header("⚙️ Configuración")

saldo = st.sidebar.number_input(
    "Saldo / banca (Lempiras)",
    min_value=0.0,
    value=float(az.SALDO_USUARIO or 0.0),
    step=100.0,
    help="Se usa para calcular el stake en L con ¼ Kelly (tope de seguridad 3-5%).",
)
az.SALDO_USUARIO = saldo if saldo > 0 else None
if saldo > 0:
    st.sidebar.caption("Regla saludable: nunca más del 3-5% del saldo por apuesta.")

# Contexto de clasificación (lo que el Poisson no ve)
with st.sidebar.expander("🎯 Contexto de clasificación"):
    st.caption(
        "Ajusta la confianza según lo que el modelo no puede ver "
        "(equipo que rota vs. equipo que se juega la vida)."
    )
    eq_ctx = st.text_input("Equipo (inglés)", key="ctx_eq")
    estado = st.selectbox(
        "Estado",
        ["normal", "clasificado", "primero", "juega_vida", "eliminado"],
        key="ctx_estado",
    )
    if st.button("Aplicar contexto", key="ctx_btn"):
        if eq_ctx.strip():
            if estado == "normal":
                az.CONTEXTO_PARTIDO.pop(eq_ctx.lower(), None)
            else:
                az.CONTEXTO_PARTIDO[eq_ctx.lower()] = estado
            st.success(f"{eq_ctx} → {estado}")
    if az.CONTEXTO_PARTIDO:
        st.write("**Contextos activos:**")
        for e, s in az.CONTEXTO_PARTIDO.items():
            st.write(f"· {e} → {s}")

st.sidebar.divider()
st.sidebar.caption("Apuesta con cabeza. El modelo informa, no garantiza. ⚽")


# ────────────────────────────────────────────────────────────
#  PESTAÑAS PRINCIPALES
# ────────────────────────────────────────────────────────────
tab_analisis, tab_jornada, tab_partidos, tab_equipos, tab_grupos = st.tabs(
    ["🔍 Analizar partido", "📋 Jornada", "📅 Partidos", "👥 Equipos", "🏆 Grupos"]
)

# ── TAB 1: Analizar partido ─────────────────────────────────
with tab_analisis:
    st.subheader("Analizar un partido")
    c1, c2 = st.columns(2)
    e1 = c1.text_input("Equipo local (inglés)", key="a_e1", placeholder="ej. Brazil")
    e2 = c2.text_input("Equipo visitante (inglés)", key="a_e2", placeholder="ej. Croatia")

    usar_manual = st.checkbox(
        "Ingresar cuotas de Hondubet manualmente", key="a_manual"
    )
    mercados_manuales = None
    if usar_manual:
        st.caption("Deja en 0 lo que no quieras usar.")
        mm = {}
        with st.expander("Cuotas Hondubet", expanded=True):
            cc = st.columns(3)
            o1 = cc[0].number_input(f"{e1 or 'Local'} (1)", min_value=0.0, step=0.01, key="m1")
            ox = cc[1].number_input("Empate (X)", min_value=0.0, step=0.01, key="mx")
            o2 = cc[2].number_input(f"{e2 or 'Visita'} (2)", min_value=0.0, step=0.01, key="m2")
            if o1 and ox and o2:
                mm["1X2"] = {"1": o1, "X": ox, "2": o2}

            cb = st.columns(2)
            bs = cb[0].number_input("BTTS Sí", min_value=0.0, step=0.01, key="mbs")
            bn = cb[1].number_input("BTTS No", min_value=0.0, step=0.01, key="mbn")
            if bs and bn:
                mm["BTTS"] = {"Si": bs, "No": bn}

            co = st.columns(2)
            ov25 = co[0].number_input("Over 2.5", min_value=0.0, step=0.01, key="mo25")
            un25 = co[1].number_input("Under 2.5", min_value=0.0, step=0.01, key="mu25")
            if ov25 and un25:
                mm["Over/Under 2.5"] = {"Over": ov25, "Under": un25}

            co2 = st.columns(2)
            ov35 = co2[0].number_input("Over 3.5", min_value=0.0, step=0.01, key="mo35")
            un35 = co2[1].number_input("Under 3.5", min_value=0.0, step=0.01, key="mu35")
            if ov35 and un35:
                mm["Over/Under 3.5"] = {"Over": ov35, "Under": un35}
        mercados_manuales = mm or None

    if st.button("🔍 Analizar", type="primary", key="a_btn"):
        if not e1.strip() or not e2.strip():
            st.warning("Ingresa ambos equipos.")
        else:
            with st.spinner(f"Analizando {e1} vs {e2}... (ESPN + Poisson + mercados)"):
                salida, _ = capturar_con_retorno(
                    az.analizar_partido, e1.strip(), e2.strip(), df, mercados_manuales
                )
            mostrar_salida(salida)

# ── TAB 2: Jornada completa ─────────────────────────────────
with tab_jornada:
    st.subheader("Resumen de jornada")
    st.caption("Analiza todos los partidos programados y muestra las 2 mejores apuestas por partido + escalera.")

    cj = st.columns(2)
    dia = cj[0].radio("Día", ["Hoy", "Mañana"], horizontal=True, key="j_dia")
    detallado = cj[1].toggle("Análisis detallado (más lento)", key="j_det")

    if st.button("📋 Analizar jornada", type="primary", key="j_btn"):
        if dia == "Mañana":
            fecha = (datetime.today() + timedelta(days=1)).strftime("%Y%m%d")
            fecha_label = (datetime.today() + timedelta(days=1)).strftime("%d/%m/%Y (Mañana)")
        else:
            fecha = datetime.now().strftime("%Y%m%d")
            fecha_label = datetime.now().strftime("%d/%m/%Y (Hoy)")

        with st.spinner("Analizando jornada... esto puede tardar varios minutos."):
            # Replicamos resumen_jornada() sin los input()
            salida = _analizar_jornada_web(df, fecha, fecha_label, detallado)
        mostrar_salida(salida)

# ── TAB 3: Partidos por fecha ───────────────────────────────
with tab_partidos:
    st.subheader("Partidos programados")
    cp = st.columns(2)
    if cp[0].button("📅 Partidos de HOY", key="p_hoy"):
        hoy = datetime.now().strftime("%Y%m%d")
        label = datetime.now().strftime("%d/%m/%Y (Hoy)")
        with st.spinner("Buscando partidos..."):
            eventos = az.obtener_partidos_fecha(hoy)
            salida = capturar(az.mostrar_partidos_fecha, label, eventos)
        mostrar_salida(salida)
    if cp[1].button("📅 Partidos de MAÑANA", key="p_man"):
        man = (datetime.today() + timedelta(days=1)).strftime("%Y%m%d")
        label = (datetime.today() + timedelta(days=1)).strftime("%d/%m/%Y (Mañana)")
        with st.spinner("Buscando partidos..."):
            eventos = az.obtener_partidos_fecha(man)
            salida = capturar(az.mostrar_partidos_fecha, label, eventos)
        mostrar_salida(salida)

# ── TAB 4: Equipos ──────────────────────────────────────────
with tab_equipos:
    st.subheader("Análisis por equipo")

    with st.expander("📈 Forma reciente", expanded=True):
        eqf = st.text_input("Equipo (inglés)", key="f_eq")
        nf = st.number_input("Últimos N partidos", min_value=1, max_value=50, value=10, key="f_n")
        if st.button("Ver forma", key="f_btn"):
            if eqf.strip():
                with st.spinner("Calculando..."):
                    filas, stats = az.forma_reciente(df, eqf.strip(), int(nf))
                    salida = capturar(az.mostrar_forma, filas, stats)
                mostrar_salida(salida)

    with st.expander("🎯 Top rematadores a puerta — Mundial 2026"):
        if st.button("Ver top rematadores", key="r_btn"):
            with st.spinner("Descargando stats de rematadores..."):
                salida = _mostrar_top_rematadores()
            mostrar_salida(salida)

    with st.expander("📊 Stats del Mundial por equipo"):
        if st.button("Ver stats de todos los equipos", key="s_btn"):
            with st.spinner("Descargando stats del Mundial..."):
                salida = _mostrar_stats_todos()
            mostrar_salida(salida)

# ── TAB 5: Grupos ───────────────────────────────────────────
with tab_grupos:
    st.subheader("Tabla de grupos")
    if st.button("🏆 Ver tabla de grupos", key="g_btn"):
        with st.spinner("Descargando tabla..."):
            salida = capturar(lambda: az.mostrar_tabla_grupos(az.obtener_tabla_grupos()))
        mostrar_salida(salida)

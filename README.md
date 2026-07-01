# Analizador de Partidos — Mundial 2026 ⚽

App web (Streamlit) que envuelve el motor `analizador.py`:
matriz de Poisson, EV+ / Kelly, corners, tarjetas, tiros,
mercados Hondubet derivados y reto escalera. Datos desde el
dataset histórico de martj42 (GitHub) + ESPN API en vivo.

## Ejecutar localmente
```bash
pip install -r requirements.txt
streamlit run streamlit_app.py
```

## Desplegar en Streamlit Cloud
1. Sube este repo a GitHub.
2. En share.streamlit.io → "Deploy a public app from GitHub".
3. Main file path: `streamlit_app.py`.

> El modelo informa, no garantiza. Apuesta con cabeza:
> nunca más del 3-5% de la banca por apuesta.

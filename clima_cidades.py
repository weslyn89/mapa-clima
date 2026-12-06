"""
Clima Mundial 2 — país > estado > cidade.

Como funciona:
  1. No mapa-múndi, clique num país  -> aparece o clima da capital + os estados dele.
  2. Clique num estado               -> aparecem as maiores cidades (com nomes no mapa).
  3. Clique numa cidade (ou escolha na lista) -> clima daquela cidade.
Nomes que não cabem são abreviados no mapa (o nome completo aparece ao passar o mouse).

Fontes online (gratuitas, sem chave de API):
  - Open-Meteo      -> clima atual e previsão
  - REST Countries  -> capital, bandeira e nome do país em português
  - world.geo.json  -> contornos dos países
  - geoBoundaries   -> contornos dos estados/províncias de cada país
  - Natural Earth   -> lista de cidades (nome, população, capital)
  - OpenStreetMap   -> mapa de fundo

Como rodar:
    pip install -r requirements.txt
    python -m streamlit run clima_cidades.py
"""
import unicodedata
from datetime import datetime
from html import escape

import folium
import requests
import streamlit as st
from shapely.geometry import Point, shape
from shapely.prepared import prep
from streamlit_folium import st_folium

st.set_page_config(page_title="Clima Mundial", page_icon="🌍", layout="wide")

PAISES_URL = (
    "https://raw.githubusercontent.com/johan/world.geo.json/master/countries.geo.json"
)
CIDADES_URL = (
    "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/v5.1.2/"
    "geojson/ne_10m_populated_places_simple.geojson"
)
ESTADOS_API = "https://www.geoboundaries.org/api/current/gbOpen/{iso3}/ADM1/"

# Códigos de tempo da Open-Meteo (WMO) -> (emoji, descrição)
WMO = {
    0: ("☀️", "Céu limpo"),
    1: ("🌤️", "Predominantemente limpo"),
    2: ("⛅", "Parcialmente nublado"),
    3: ("☁️", "Nublado"),
    45: ("🌫️", "Nevoeiro"),
    48: ("🌫️", "Nevoeiro com geada"),
    51: ("🌦️", "Garoa fraca"),
    53: ("🌦️", "Garoa moderada"),
    55: ("🌦️", "Garoa forte"),
    56: ("🌧️", "Garoa congelante fraca"),
    57: ("🌧️", "Garoa congelante forte"),
    61: ("🌧️", "Chuva fraca"),
    63: ("🌧️", "Chuva moderada"),
    65: ("🌧️", "Chuva forte"),
    66: ("🌧️", "Chuva congelante fraca"),
    67: ("🌧️", "Chuva congelante forte"),
    71: ("🌨️", "Neve fraca"),
    73: ("🌨️", "Neve moderada"),
    75: ("❄️", "Neve forte"),
    77: ("❄️", "Grãos de neve"),
    80: ("🌦️", "Pancadas de chuva fracas"),
    81: ("🌧️", "Pancadas de chuva moderadas"),
    82: ("⛈️", "Pancadas de chuva fortes"),
    85: ("🌨️", "Pancadas de neve fracas"),
    86: ("❄️", "Pancadas de neve fortes"),
    95: ("⛈️", "Trovoada"),
    96: ("⛈️", "Trovoada com granizo fraco"),
    99: ("⛈️", "Trovoada com granizo forte"),
}

# Prefixos comuns que viram abreviação: "Santa Cruz" -> "Sta. Cruz"
PREFIXOS = {
    "santa": "Sta.", "santo": "Sto.", "são": "S.", "sao": "S.", "san": "S.",
    "saint": "St.", "sainte": "Ste.", "fort": "Ft.", "mount": "Mt.",
    "nova": "N.", "novo": "N.", "new": "N.", "north": "N.", "south": "S.",
    "east": "E.", "west": "W.",
}
ARTIGOS = {"de", "da", "do", "das", "dos", "del", "la", "le", "of", "the"}


# ---------- Texto ----------

def descricao_tempo(codigo):
    return WMO.get(codigo, ("🌡️", "Condição desconhecida"))


def normalizar(texto):
    """Minúsculas e sem acento, para comparar nomes."""
    sem = unicodedata.normalize("NFD", texto or "")
    return "".join(c for c in sem if unicodedata.category(c) != "Mn").lower().strip()


def abreviar(nome, limite=12):
    """Encurta um nome para caber em `limite` caracteres, em etapas:
    prefixo (Santa -> Sta.), tirar 'de/da/do', iniciais do meio, iniciais, corte."""
    if len(nome) <= limite:
        return nome
    palavras = nome.replace("-", " ").split()

    if len(palavras) > 1 and palavras[0].lower() in PREFIXOS:
        palavras[0] = PREFIXOS[palavras[0].lower()]
    if len(" ".join(palavras)) <= limite:
        return " ".join(palavras)

    # Tira "de/da/do" só se sobrarem 3+ palavras (evita "Rio de Janeiro" -> "Rio Janeiro")
    sem_artigos = [p for p in palavras if p.lower() not in ARTIGOS] or palavras
    if len(sem_artigos) >= 3:
        palavras = sem_artigos
        if len(" ".join(palavras)) <= limite:
            return " ".join(palavras)
    palavras = sem_artigos

    if len(palavras) > 2:  # palavras do meio viram inicial
        meio = [p if p.endswith(".") else p[0].upper() + "." for p in palavras[1:-1]]
        palavras = [palavras[0]] + meio + [palavras[-1]]
        if len(" ".join(palavras)) <= limite:
            return " ".join(palavras)

    if len(palavras) > 1:  # todas menos a última viram inicial
        ini = [p if p.endswith(".") else p[0].upper() + "." for p in palavras[:-1]]
        palavras = ini + [palavras[-1]]
        if len(" ".join(palavras)) <= limite:
            return " ".join(palavras)

    texto = " ".join(palavras)
    return texto[: max(limite - 1, 1)].rstrip() + "…"


def sigla_estado(propriedades, limite):
    """Rótulo do estado: sigla ISO (BR-BA -> BA) ou nome abreviado."""
    iso = propriedades.get("shapeISO") or ""
    if "-" in iso and len(iso.split("-")[-1]) <= 3:
        return iso.split("-")[-1]
    return abreviar(propriedades["shapeName"], limite)


# ---------- Geometria ----------

def coletar_pontos(geometria):
    pontos = []

    def percorrer(coords):
        if coords and isinstance(coords[0], (int, float)):
            pontos.append(coords)
        else:
            for c in coords:
                percorrer(c)

    percorrer(geometria["coordinates"])
    return pontos


def centro_geometria(geometria):
    pts = coletar_pontos(geometria)
    lons = [p[0] for p in pts]
    lats = [p[1] for p in pts]
    return (min(lats) + max(lats)) / 2, (min(lons) + max(lons)) / 2


def limites(geometria):
    """Caixa [[sul, oeste], [norte, leste]] para enquadrar o mapa."""

    def caixa(pts):
        lons = [p[0] for p in pts]
        lats = [p[1] for p in pts]
        return min(lats), min(lons), max(lats), max(lons)

    sul, oeste, norte, leste = caixa(coletar_pontos(geometria))
    # Países que cruzam a linha de data (EUA, Rússia...): usa só a maior parte
    if leste - oeste > 180 and geometria["type"] == "MultiPolygon":
        maior = max(
            geometria["coordinates"],
            key=lambda poly: len(coletar_pontos({"coordinates": poly})),
        )
        sul, oeste, norte, leste = caixa(coletar_pontos({"coordinates": maior}))
    return [[sul, oeste], [norte, leste]]


# ---------- Dados online (com cache) ----------

@st.cache_data(ttl=86400, show_spinner="Carregando mapa...")
def carregar_paises():
    r = requests.get(PAISES_URL, timeout=30)
    r.raise_for_status()
    return r.json()


@st.cache_data(ttl=86400, show_spinner="Carregando cidades...")
def carregar_cidades():
    r = requests.get(CIDADES_URL, timeout=90)
    r.raise_for_status()
    cidades = []
    for f in r.json()["features"]:
        p = f["properties"]
        lon, lat = f["geometry"]["coordinates"][:2]
        cidades.append(
            {
                "nome": p.get("name") or p.get("nameascii") or "?",
                "lat": lat,
                "lon": lon,
                "pop": p.get("pop_max") or 0,
                "pais": p.get("adm0_a3"),
                "estado": p.get("adm1name") or "",
                "capital": "capital" in (p.get("featurecla") or "").lower(),
            }
        )
    return cidades


@st.cache_data(ttl=86400, show_spinner="Carregando estados...")
def _baixar_estados(iso3):
    meta = requests.get(ESTADOS_API.format(iso3=iso3), timeout=30)
    meta.raise_for_status()
    meta = meta.json()
    if isinstance(meta, list):
        meta = meta[0]
    r = requests.get(meta["simplifiedGeometryGeoJSON"], timeout=90)
    r.raise_for_status()
    estados = []
    for f in r.json().get("features", []):
        p = f.get("properties", {})
        if f.get("geometry") and p.get("shapeName"):
            p["_id"] = p.get("shapeID") or p["shapeName"]
            estados.append(f)
    return estados


def estados_do_pais(iso3):
    """Estados/províncias do país; lista vazia se não houver ou se a fonte falhar."""
    if not iso3 or len(iso3) != 3 or not iso3.isalpha():
        return []
    try:
        return _baixar_estados(iso3)
    except Exception:
        return []


def achar_estado(iso3, id_estado):
    return next(
        (e for e in estados_do_pais(iso3) if e["properties"]["_id"] == id_estado), None
    )


@st.cache_data(ttl=86400)
def _rest_pais(iso3):
    r = requests.get(
        f"https://restcountries.com/v3.1/alpha/{iso3}",
        params={"fields": "name,translations,capital,capitalInfo,flags,cca3"},
        timeout=15,
    )
    r.raise_for_status()
    dados = r.json()
    return dados[0] if isinstance(dados, list) else dados


def info_pais(iso3, nome_en):
    """Nome em português, capital, coordenadas da capital e bandeira."""
    resultado = {"nome": nome_en, "capital": None, "latlng": None, "bandeira": None}
    try:
        d = _rest_pais(iso3)
        resultado["nome"] = d.get("translations", {}).get("por", {}).get("common") or nome_en
        resultado["capital"] = (d.get("capital") or [None])[0]
        resultado["latlng"] = d.get("capitalInfo", {}).get("latlng") or None
        resultado["bandeira"] = d.get("flags", {}).get("png")
    except Exception:
        pass
    return resultado


def _poligono(estado):
    poly = shape(estado["geometry"])
    return poly if poly.is_valid else poly.buffer(0)


@st.cache_data(ttl=86400, show_spinner="Procurando cidades...")
def cidades_no_estado(iso3, id_estado):
    """Cidades dentro do estado (ou com o nome do estado), da maior para a menor."""
    estado = achar_estado(iso3, id_estado)
    if not estado:
        return []
    poly = _poligono(estado)
    zona = prep(poly.buffer(0.05))  # margem pequena: o contorno é simplificado
    minx, miny, maxx, maxy = poly.buffer(0.05).bounds
    nome = normalizar(estado["properties"]["shapeName"])
    achadas = []
    for c in carregar_cidades():
        dentro = (
            minx <= c["lon"] <= maxx
            and miny <= c["lat"] <= maxy
            and zona.contains(Point(c["lon"], c["lat"]))
        )
        if dentro or (c["pais"] == iso3 and normalizar(c["estado"]) == nome):
            achadas.append(c)
    return sorted(achadas, key=lambda c: -c["pop"])


def cidades_do_pais(iso3, quantidade):
    lista = [c for c in carregar_cidades() if c["pais"] == iso3]
    return sorted(lista, key=lambda c: -c["pop"])[:quantidade]


@st.cache_data(ttl=86400)
def ponto_estado(iso3, id_estado):
    """Onde medir o clima do estado: capital do estado ou ponto central."""
    caps = [c for c in cidades_no_estado(iso3, id_estado) if c["capital"]]
    if caps:
        c = max(caps, key=lambda x: x["pop"])
        return c["lat"], c["lon"], c["nome"]
    p = _poligono(achar_estado(iso3, id_estado)).representative_point()
    return p.y, p.x, None


@st.cache_data(ttl=86400)
def rotulos_estados(iso3):
    """Ponto central de cada estado, para colocar o nome no mapa."""
    saida = []
    for e in estados_do_pais(iso3):
        p = _poligono(e).representative_point()
        saida.append((e["properties"], p.y, p.x))
    return saida


@st.cache_data(ttl=600)
def buscar_clima(lat, lon):
    """Clima atual + previsão de 5 dias (atualiza a cada 10 min)."""
    r = requests.get(
        "https://api.open-meteo.com/v1/forecast",
        params={
            "latitude": lat,
            "longitude": lon,
            "current": "temperature_2m,apparent_temperature,relative_humidity_2m,"
            "precipitation,weather_code,wind_speed_10m",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,"
            "precipitation_probability_max",
            "timezone": "auto",
            "forecast_days": 5,
        },
        timeout=15,
    )
    r.raise_for_status()
    return r.json()


# ---------- Mapas ----------

TEXTO_SOMBREADO = (
    "text-shadow:-1px -1px 0 #fff,1px -1px 0 #fff,-1px 1px 0 #fff,1px 1px 0 #fff;"
)


def mapa_base(limites_mapa=None):
    mapa = folium.Map(
        location=[20, 0],
        zoom_start=2,
        min_zoom=2,
        max_bounds=True,
        tiles="OpenStreetMap",  # gratuito, sem chave de API
    )
    if limites_mapa:
        mapa.fit_bounds(limites_mapa, padding=(20, 20))
    return mapa


def mapa_mundo(paises):
    mapa = mapa_base()
    folium.GeoJson(
        paises,
        style_function=lambda f: {
            "fillColor": "#3b8ea5",
            "color": "#ffffff",
            "weight": 1,
            "fillOpacity": 0.25,
        },
        highlight_function=lambda f: {"fillOpacity": 0.7, "weight": 2},
        tooltip=folium.GeoJsonTooltip(fields=["name"], aliases=["País:"]),
    ).add_to(mapa)
    return mapa


def mapa_estados(iso3, estados, limite_nome, limites_mapa):
    mapa = mapa_base(limites_mapa)
    folium.GeoJson(
        {"type": "FeatureCollection", "features": estados},
        style_function=lambda f: {
            "fillColor": "#3b8ea5",
            "color": "#ffffff",
            "weight": 1.5,
            "fillOpacity": 0.3,
        },
        highlight_function=lambda f: {"fillOpacity": 0.65, "weight": 2.5},
        tooltip=folium.GeoJsonTooltip(fields=["shapeName"], aliases=["Estado:"]),
    ).add_to(mapa)
    # Nome (ou sigla) de cada estado, sem interceptar o clique
    for props, lat, lon in rotulos_estados(iso3):
        texto = escape(sigla_estado(props, limite_nome))
        html = (
            "<div style='position:absolute;transform:translate(-50%,-50%);"
            "white-space:nowrap;pointer-events:none;"
            f"font:600 11px sans-serif;color:#1b1b1b;{TEXTO_SOMBREADO}'>{texto}</div>"
        )
        folium.Marker(
            [lat, lon],
            icon=folium.DivIcon(html=html, icon_size=(0, 0), class_name="empty"),
            interactive=False,
        ).add_to(mapa)
    return mapa


def mapa_cidades(estado, cidades, limite_nome, limites_mapa):
    mapa = mapa_base(limites_mapa)
    if estado:
        folium.GeoJson(
            estado,
            style_function=lambda f: {
                "fillColor": "#3b8ea5",
                "color": "#e4572e",
                "weight": 2.5,
                "fillOpacity": 0.12,
            },
        ).add_to(mapa)
    for c in cidades:
        texto = escape(abreviar(c["nome"], limite_nome))
        html = (
            "<div style='position:absolute;transform:translate(-50%,calc(-100% + 7px));"
            "text-align:center;white-space:nowrap;cursor:pointer'>"
            f"<div style='font:600 11px sans-serif;color:#1b1b1b;{TEXTO_SOMBREADO}'>"
            f"{texto}</div>"
            "<div style='width:10px;height:10px;margin:2px auto 0;border-radius:50%;"
            "background:#e4572e;border:2px solid #fff;"
            "box-shadow:0 0 3px rgba(0,0,0,.6)'></div></div>"
        )
        folium.Marker(
            [c["lat"], c["lon"]],
            icon=folium.DivIcon(html=html, icon_size=(0, 0), class_name="empty"),
            tooltip=c["nome"],  # nome completo ao passar o mouse
        ).add_to(mapa)
    return mapa


def camada_cidade(cidade):
    """Círculo laranja em volta da cidade selecionada."""
    grupo = folium.FeatureGroup(name="cidade")
    if cidade:
        folium.CircleMarker(
            [cidade["lat"], cidade["lon"]],
            radius=16,
            color="#e4572e",
            weight=3,
            fill=False,
        ).add_to(grupo)
    return grupo


# ---------- Painel do clima ----------

def painel_clima(titulo, legenda, lat, lon, bandeira=None):
    cab = st.columns([1, 5])
    if bandeira:
        cab[0].image(bandeira, width=70)
    cab[1].subheader(titulo)
    cab[1].caption(legenda)

    try:
        clima = buscar_clima(lat, lon)
    except Exception as erro:
        st.error(f"Não consegui buscar o clima agora: {erro}")
        return

    atual = clima["current"]
    emoji, texto = descricao_tempo(atual["weather_code"])
    st.markdown(f"## {emoji} {atual['temperature_2m']:.0f} °C")
    st.write(texto)

    c1, c2, c3 = st.columns(3)
    c1.metric("Sensação", f"{atual['apparent_temperature']:.0f} °C")
    c2.metric("Umidade", f"{atual['relative_humidity_2m']}%")
    c3.metric("Vento", f"{atual['wind_speed_10m']:.0f} km/h")

    st.markdown("**Próximos dias**")
    diario = clima["daily"]
    colunas = st.columns(len(diario["time"]))
    for col, dia, cod, tmax, tmin, chuva in zip(
        colunas,
        diario["time"],
        diario["weather_code"],
        diario["temperature_2m_max"],
        diario["temperature_2m_min"],
        diario["precipitation_probability_max"],
    ):
        em, _ = descricao_tempo(cod)
        data = datetime.strptime(dia, "%Y-%m-%d").strftime("%d/%m")
        col.markdown(
            f"**{data}**  \n{em}  \n{tmax:.0f}° / {tmin:.0f}°  \n💧 {chuva or 0}%"
        )
    st.caption("Fonte: Open-Meteo · atualizado a cada 10 minutos")


# ---------- Estado da navegação ----------

ss = st.session_state
for chave, padrao in {
    "nivel": "mundo",  # mundo > pais > estado
    "pais": None,  # código ISO3
    "estado": None,  # id do estado
    "cidade": None,  # nome da cidade selecionada
    "ponto": None,  # (lat, lon) do último clique no mapa
    "nav": 0,  # muda a cada troca de nível (reinicia o mapa)
}.items():
    ss.setdefault(chave, padrao)


def ir(nivel, pais=None, estado=None, ponto=None):
    ss.nivel, ss.pais, ss.estado, ss.cidade, ss.ponto = nivel, pais, estado, None, ponto
    ss.nav += 1
    st.rerun()


def escolher_cidade(nome):
    ss.cidade = nome
    st.rerun()


def seletor(rotulo, opcoes, atual, chave):
    """Lista de escolha (útil para países/estados/cidades pequenos ou no celular)."""
    lista = [""] + list(opcoes)
    indice = lista.index(atual) if atual in lista else 0
    return st.selectbox(
        rotulo,
        lista,
        index=indice,
        format_func=lambda x: x or "— escolher —",
        key=f"sel_{chave}_{ss.nav}_{atual}",
    )


# ---------- Interface ----------

st.title("🌍 Clima Mundial")

with st.sidebar:
    st.header("Opções")
    limite_nome = st.slider("Tamanho máx. dos nomes no mapa", 6, 20, 12)
    qtd_cidades = st.slider("Cidades mostradas por estado", 5, 40, 15)
    st.caption(
        "Nomes maiores que o limite são abreviados no mapa "
        "(ex.: Santa Cruz Cabrália → Sta. C. Cabrália). "
        "O nome completo aparece ao passar o mouse."
    )
    st.caption(
        "Dados: Open-Meteo · REST Countries · geoBoundaries · Natural Earth · "
        "© colaboradores do OpenStreetMap"
    )

try:
    paises = carregar_paises()
except Exception as erro:
    st.error(f"Não consegui carregar o mapa (verifique sua internet): {erro}")
    st.stop()

# Dados do nível atual
feature_pais = (
    next((f for f in paises["features"] if f.get("id") == ss.pais), None)
    if ss.pais is not None
    else None
)
if ss.pais is not None and feature_pais is None:
    ir("mundo")  # país inválido: volta ao início

info = None
estados = []
estado = None
if feature_pais:
    nome_en = feature_pais["properties"].get("name", "País")
    info = info_pais(ss.pais, nome_en)
    estados = estados_do_pais(ss.pais)
    if ss.estado:
        estado = next((e for e in estados if e["properties"]["_id"] == ss.estado), None)
        if estado is None:
            ir("pais", ss.pais)

cidades = []
if ss.nivel == "estado" and estado:
    cidades = cidades_no_estado(ss.pais, ss.estado)[:qtd_cidades]
elif ss.nivel == "pais" and not estados:
    cidades = cidades_do_pais(ss.pais, qtd_cidades)
cidade = next((c for c in cidades if c["nome"] == ss.cidade), None)

# Trilha de navegação: Mundo › País › Estado
trilha = st.columns([1, 1.4, 1.4, 2])
if trilha[0].button("🌍 Mundo", disabled=ss.nivel == "mundo", use_container_width=True):
    ir("mundo")
if info and trilha[1].button(
    abreviar(info["nome"], 16), disabled=ss.nivel == "pais", use_container_width=True
):
    ir("pais", ss.pais)
if estado:
    nome_estado = estado["properties"]["shapeName"]
    trilha[2].button(abreviar(nome_estado, 16), disabled=True, use_container_width=True)

if ss.nivel == "mundo":
    st.caption("Clique em um país no mapa (ou escolha na lista ao lado).")
elif ss.nivel == "pais":
    st.caption("Clique em um estado (ou escolha na lista) para ver as cidades.")
else:
    st.caption("Clique em uma cidade no mapa (ou escolha na lista) para ver o clima.")

# Mapa do nível atual
if ss.nivel == "mundo":
    mapa = mapa_mundo(paises)
elif ss.nivel == "pais":
    caixa = limites(feature_pais["geometry"])
    if estados:
        mapa = mapa_estados(ss.pais, estados, limite_nome, caixa)
    else:
        mapa = mapa_cidades(None, cidades, limite_nome, caixa)
else:
    mapa = mapa_cidades(estado, cidades, limite_nome, limites(estado["geometry"]))

col_mapa, col_info = st.columns([3, 2], gap="large")

with col_mapa:
    resultado = st_folium(
        mapa,
        feature_group_to_add=camada_cidade(cidade),
        key=f"mapa_{ss.nav}",
        height=560,
        use_container_width=True,
        returned_objects=[
            "last_active_drawing",
            "last_clicked",
            "last_object_clicked_tooltip",
        ],
    )

# Cliques no mapa
r = resultado or {}
clicado = r.get("last_active_drawing")
dica = r.get("last_object_clicked_tooltip")
pt = r.get("last_clicked")
pt = (pt["lat"], pt["lng"]) if pt else None

if ss.nivel == "mundo":
    if clicado and clicado.get("id") is not None:
        ir("pais", clicado["id"], ponto=pt)
elif ss.nivel == "pais" and estados:
    id_clicado = (clicado or {}).get("properties", {}).get("_id")
    if id_clicado:
        ir("estado", ss.pais, id_clicado, pt)
else:  # mapa com cidades
    if dica and dica != ss.cidade and any(c["nome"] == dica for c in cidades):
        escolher_cidade(dica)

# Painel do clima
with col_info:
    if ss.nivel == "mundo":
        nomes = {f["properties"]["name"]: f["id"] for f in paises["features"] if f.get("id")}
        escolha = seletor("País", sorted(nomes), None, "pais")
        if escolha:
            ir("pais", nomes[escolha])
        st.info("👈 Nenhum país selecionado ainda.")

    elif cidade:
        pais_estado = info["nome"]
        if estado:
            pais_estado = f"{estado['properties']['shapeName']}, {info['nome']}"
        painel_clima(cidade["nome"], f"Cidade · {pais_estado}", cidade["lat"], cidade["lon"])
        voltar = "← Voltar ao estado" if estado else "← Voltar ao país"
        if st.button(voltar):
            ss.cidade = None
            st.rerun()
        escolha = seletor("Outra cidade", [c["nome"] for c in cidades], cidade["nome"], "cid")
        if escolha and escolha != cidade["nome"]:
            escolher_cidade(escolha)

    elif ss.nivel == "estado":
        lat, lon, capital = ponto_estado(ss.pais, ss.estado)
        legenda = f"Clima em {capital}" if capital else "Clima no centro do estado"
        painel_clima(estado["properties"]["shapeName"], legenda, lat, lon, info["bandeira"])
        if not cidades:
            st.warning("Não encontrei cidades na lista para este estado.")
        escolha = seletor("Cidade", [c["nome"] for c in cidades], None, "cid")
        if escolha:
            escolher_cidade(escolha)

    else:  # país
        if info["latlng"]:
            lat, lon = info["latlng"]
            legenda = f"Clima em {info['capital']} (capital)" if info["capital"] else "Clima na capital"
        elif ss.ponto:
            (lat, lon), legenda = ss.ponto, "Clima no ponto onde você clicou"
        else:
            lat, lon = centro_geometria(feature_pais["geometry"])
            legenda = "Clima no centro do país"
        painel_clima(info["nome"], legenda, lat, lon, info["bandeira"])

        if estados:
            nomes = {e["properties"]["shapeName"]: e["properties"]["_id"] for e in estados}
            escolha = seletor("Estado", sorted(nomes), None, "est")
            if escolha:
                ir("estado", ss.pais, nomes[escolha])
        else:
            st.caption("Não achei a divisão em estados deste país; mostrando as maiores cidades.")
            escolha = seletor("Cidade", [c["nome"] for c in cidades], None, "cid")
            if escolha:
                escolher_cidade(escolha)

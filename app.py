import io
import re
import uuid
import json
import math
import struct
import wave
import time
import base64
import hashlib
import threading
import unicodedata
from urllib.parse import quote
from datetime import datetime, date, timezone, timedelta
import numpy as np
import pandas as pd
import requests
import cv2
import pytesseract
from pyzbar.pyzbar import decode as decode_qr
from PIL import Image, ImageOps
import streamlit as st
import streamlit.components.v1 as components

# ==============================================================================
# CONFIGURACIÓN DE PÁGINA, HORA COLOMBIA E IDENTIDAD VISUAL SERGEM
# ==============================================================================
st.set_page_config(
    page_title="SERGEM | Control de Parqueaderos Envigado",
    page_icon="sergem.ico",
    layout="wide",
    initial_sidebar_state="expanded"
)

TZ_COLOMBIA = timezone(timedelta(hours=-5))

def ahora_colombia():
    return datetime.now(TZ_COLOMBIA)

def hoy_colombia():
    return ahora_colombia().date()

# Sesión HTTP thread-safe (una conexión reutilizable por hilo para evitar colisiones)
_HTTP_LOCAL = threading.local()

def get_http_session():
    sess = getattr(_HTTP_LOCAL, "session", None)
    if sess is None:
        sess = requests.Session()
        _HTTP_LOCAL.session = sess
    return sess

class _HttpProxy:
    def get(self, *args, **kwargs):
        return get_http_session().get(*args, **kwargs)
    def post(self, *args, **kwargs):
        return get_http_session().post(*args, **kwargs)

HTTP = _HttpProxy()

st.markdown("""
    <style>
    #MainMenu {visibility: hidden;}
    footer {visibility: hidden;}
    header [data-testid="stToolbar"] {visibility: hidden;}
    .stAppDeployButton {display: none;}

    div[data-testid="stMetric"] {
        background-color: #FFFFFF;
        border: 1px solid #E6E9EF;
        border-left: 4px solid #E30613;
        padding: 14px 16px;
        border-radius: 10px;
        box-shadow: 0 2px 6px rgba(27, 54, 93, 0.06);
    }
    div[data-testid="stMetricLabel"] {
        font-size: 0.85rem;
        font-weight: 600;
        color: #5A6A85;
    }
    div[data-testid="stMetricValue"] {
        color: #1B365D;
        font-weight: 700;
    }

    .stButton>button {
        border-radius: 8px;
        font-weight: 600;
    }

    .whatsapp-btn {
        display: inline-block;
        background-color: #25D366;
        color: white !important;
        padding: 10px 18px;
        border-radius: 8px;
        text-decoration: none;
        font-weight: 600;
        margin-top: 8px;
    }
    .whatsapp-btn:hover {
        background-color: #1ebe5d;
        color: white !important;
    }

    .corp-banner {
        background: linear-gradient(90deg, #1B365D 0%, #2B4C7E 100%);
        color: white;
        padding: 16px 22px;
        border-radius: 10px;
        border-bottom: 4px solid #E30613;
        margin-bottom: 18px;
    }
    .corp-banner h3 {
        margin: 0;
        color: white !important;
        font-size: 1.35rem;
    }
    .corp-banner p {
        margin: 4px 0 0 0;
        color: #D9E1F2;
        font-size: 0.9rem;
    }
    </style>
""", unsafe_allow_html=True)

APPS_SCRIPT_URL = st.secrets["APPS_SCRIPT_URL"].strip()
TELEGRAM_BOT_TOKEN = str(st.secrets.get("TELEGRAM_BOT_TOKEN", "")).strip()
TELEGRAM_CHAT_ID = str(st.secrets.get("TELEGRAM_CHAT_ID", "")).strip()

# ==============================================================================
# NOTIFICACIONES: TELEGRAM (CELULAR) + SONIDO / TOAST / ESCRITORIO (PC)
# ==============================================================================
def _post_bg(url, json_payload, timeout=12):
    try:
        HTTP.post(url, json=json_payload, timeout=timeout)
    except Exception:
        pass

def enviar_alerta_telegram(mensaje_html, async_bg=False):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        return False
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": mensaje_html,
        "parse_mode": "HTML",
        "disable_web_page_preview": True
    }
    if async_bg:
        threading.Thread(target=_post_bg, args=(url, payload, 12), daemon=True).start()
        return True
    try:
        r = HTTP.post(url, json=payload, timeout=10)
        return r.ok
    except Exception:
        return False

def generar_sonido_alerta_b64():
    sr = 16000
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        frames = bytearray()
        for freq, dur in [(1046.5, 0.14), (1318.5, 0.24)]:
            n = int(sr * dur)
            for i in range(n):
                env = min(1.0, i / 400.0) * max(0.0, 1.0 - (i / float(n)) ** 1.6)
                val = int(14000 * env * math.sin(2.0 * math.pi * freq * i / sr))
                frames.extend(struct.pack("<h", val))
        wf.writeframes(bytes(frames))
    return base64.b64encode(buf.getvalue()).decode("ascii")

AUDIO_ALERTA_B64 = generar_sonido_alerta_b64()

def disparar_alerta_escritorio_js(eventos_lista, nonce_id):
    if not eventos_lista:
        return
    primer = eventos_lista[-1]
    titulo = f"SERGEM Parqueaderos · {primer['titulo']}"
    cuerpo = (
        f"({len(eventos_lista)} recibos nuevos) {primer['detalle']}"
        if len(eventos_lista) > 1
        else primer["detalle"]
    )
    titulo_js = json.dumps(titulo[:90])
    cuerpo_js = json.dumps(cuerpo[:220])
    n_cnt = len(eventos_lista)

    html_alert = f"""
    <audio id="sergem_beep_{nonce_id}" autoplay>
        <source src="data:audio/wav;base64,{AUDIO_ALERTA_B64}" type="audio/wav">
    </audio>
    <script>
    (function() {{
        const titulo = {titulo_js};
        const cuerpo = {cuerpo_js};

        try {{
            const a = document.getElementById("sergem_beep_{nonce_id}");
            if (a) {{ a.volume = 0.85; a.play().catch(function(){{}}); }}
        }} catch(e) {{}}
        try {{
            const AC = window.AudioContext || window.webkitAudioContext;
            if (AC) {{
                const ctx = new AC();
                const now = ctx.currentTime;
                [1046.5, 1318.5].forEach(function(freq, idx) {{
                    const osc = ctx.createOscillator();
                    const g = ctx.createGain();
                    osc.type = "sine";
                    osc.frequency.setValueAtTime(freq, now + idx * 0.14);
                    g.gain.setValueAtTime(0.18, now + idx * 0.14);
                    g.gain.exponentialRampToValueAtTime(0.001, now + idx * 0.14 + 0.24);
                    osc.connect(g); g.connect(ctx.destination);
                    osc.start(now + idx * 0.14);
                    osc.stop(now + idx * 0.14 + 0.25);
                }});
            }}
        }} catch(e) {{}}

        function lanzarNotif(win) {{
            try {{
                if (win && ("Notification" in win) && win.Notification.permission === "granted") {{
                    new win.Notification(titulo, {{ body: cuerpo, tag: "sergem_park_{nonce_id}" }});
                    return true;
                }}
            }} catch(e) {{}}
            return false;
        }}
        if (!lanzarNotif(window.parent)) {{ lanzarNotif(window); }}

        try {{
            const docP = window.parent.document;
            const origTitle = docP.title.replace(/^🔔\\s*\\(\\d+\\)\\s*/, "");
            docP.title = "🔔 ({n_cnt}) " + origTitle;
            setTimeout(function() {{ docP.title = origTitle; }}, 12000);
        }} catch(e) {{}}
    }})();
    </script>
    """
    components.html(html_alert, height=0, width=0)

# ==============================================================================
# CONEXIÓN CON GOOGLE APPS SCRIPT (CARGAR_TODO EN 1 SOLA LLAMADA HTTP)
# ==============================================================================
def _lista_a_df(filas):
    if not filas:
        return pd.DataFrame()
    headers = [str(h).strip() for h in filas[0]]
    data_rows = filas[1:]
    if not data_rows:
        return pd.DataFrame(columns=headers)
    max_cols = max(len(headers), max((len(r) for r in data_rows), default=len(headers)))
    if len(headers) < max_cols:
        headers = headers + [f"COL_{i+1}" for i in range(len(headers), max_cols)]
    norm_rows = [
        list(r) + [""] * (max_cols - len(r)) if len(r) < max_cols else list(r[:max_cols])
        for r in data_rows
    ]
    return pd.DataFrame(norm_rows, columns=headers)

_HOJAS_SISTEMA = (
    "USUARIOS",
    "REGISTRO_RECIBOS",
    "CONSIGNACIONES",
    "SALDOS_ANTERIORES",
    "TRAZABILIDAD",
    "CAJA_MOVIMIENTOS",
)

def _leer_json_apps_script_get(params, timeout=30, reintentos=2):
    """Petición GET con reintentos automáticos y backoff ante cortes temporales o cuotas de Google."""
    ultimo_err = None
    for intento in range(reintentos + 1):
        try:
            resp = HTTP.get(APPS_SCRIPT_URL, params=params, timeout=timeout)
            resp.raise_for_status()
            data_json = resp.json()
            if not isinstance(data_json, dict):
                raise ValueError("Respuesta inesperada de Apps Script (no es JSON).")
            if not data_json.get("ok"):
                raise RuntimeError(str(data_json.get("error", "Error reportado por Apps Script")))
            return data_json
        except Exception as e:
            ultimo_err = e
            if intento < reintentos:
                time.sleep(0.6 * (intento + 1))
    raise ultimo_err

@st.cache_data(ttl=120, show_spinner=False)
def _cargar_todo_remoto():
    """Descarga todas las hojas en 1 sola petición HTTP (cacheadas 120s si no hubo errores parciales)."""
    data_json = _leer_json_apps_script_get({"accion": "cargar_todo"}, timeout=35, reintentos=2)
    paquete = data_json.get("data", {})
    errores_hojas = data_json.get("errores_hojas", {}) or {}
    datos = {h: _lista_a_df(paquete.get(h, [])) for h in _HOJAS_SISTEMA}
    return datos, errores_hojas, bool(data_json.get("trazabilidad_recortada", False))

def cargar_todo(mostrar_avisos=True):
    """Carga todas las hojas con reintentos, recuperación hoja por hoja y respaldo de sesión.

    Evita que un timeout o error temporal de Google Apps Script tumbe la app con RuntimeError redactado.
    """
    prev = st.session_state.get("ultimo_todo_ok")
    avisos = []
    try:
        datos, errores_hojas, _ = _cargar_todo_remoto()
        datos = {k: v for k, v in datos.items()}
        if errores_hojas:
            _cargar_todo_remoto.clear()
            for h_err, msg_err in errores_hojas.items():
                try:
                    datos[h_err] = cargar_hoja_sin_cache(h_err, mostrar_error=False, reintentos=1)
                except Exception:
                    if prev and h_err in prev:
                        datos[h_err] = prev[h_err]
                        avisos.append(f"`{h_err}` usa copia previa ({msg_err})")
                    else:
                        datos[h_err] = pd.DataFrame()
                        avisos.append(f"Error en `{h_err}` ({msg_err})")
        st.session_state["ultimo_todo_ok"] = datos
        if mostrar_avisos and avisos:
            st.warning("⚠️ Conexión parcial con Google Sheets: " + " | ".join(avisos))
        return datos
    except Exception as e_batch:
        # Nivel 2: intentar recuperar hoja por hoja (si falló solo el lote)
        datos_fb = {}
        fallos = []
        for h in _HOJAS_SISTEMA:
            try:
                datos_fb[h] = cargar_hoja_sin_cache(h, mostrar_error=False, reintentos=1)
            except Exception as e_h:
                if prev and h in prev:
                    datos_fb[h] = prev[h]
                else:
                    datos_fb[h] = pd.DataFrame()
                fallos.append(f"{h}: {e_h}")

        if not fallos:
            st.session_state["ultimo_todo_ok"] = datos_fb
            return datos_fb

        if prev:
            if mostrar_avisos:
                st.warning(
                    "⚠️ Google Sheets devolvió un error temporal (`"
                    + str(e_batch)[:180]
                    + "`). Mostrando la última información cargada; pulsa **🔄 Sincronizar Ahora** en unos segundos."
                )
            return prev

        if mostrar_avisos:
            st.error(
                "⚠️ No se pudo conectar con Google Sheets en este momento.\n\n"
                f"**Detalle:** `{str(e_batch)[:260]}`\n\n"
                "Verifica que la implementación de Apps Script esté publicada (URL `/exec` vigente) "
                "y pulsa **🔄 Sincronizar Ahora** para reintentar."
            )
        return datos_fb

@st.cache_data(ttl=120, show_spinner=False)
def cargar_hoja(nombre_hoja):
    return cargar_hoja_sin_cache(nombre_hoja, mostrar_error=False, reintentos=2)

def cargar_hoja_sin_cache(nombre_hoja, mostrar_error=True, reintentos=1):
    try:
        data_json = _leer_json_apps_script_get({"hoja": nombre_hoja}, timeout=30, reintentos=reintentos)
        return _lista_a_df(data_json.get("data", []))
    except Exception as e:
        if mostrar_error:
            st.error(f"Error leyendo `{nombre_hoja}`: {e}")
            return pd.DataFrame()
        raise

@st.cache_data(ttl=45, show_spinner=False)
def consultar_buzon_drive():
    """Consulta Buzon_Transferencias devolviendo (archivos, error_msg) sin ocultar fallos."""
    try:
        resp = HTTP.get(APPS_SCRIPT_URL, params={"accion": "listar_buzon"}, timeout=30)
        resp.raise_for_status()
        data_json = resp.json()
        if not data_json.get("ok"):
            return [], str(data_json.get("error", "Error leyendo Buzon_Transferencias"))
        return list(data_json.get("archivos", [])), ""
    except Exception as e:
        return [], str(e)

def listar_buzon_drive():
    archivos, _ = consultar_buzon_drive()
    return archivos

@st.cache_data(ttl=300, show_spinner=False)
def obtener_archivo_privado(file_id):
    resp = HTTP.get(APPS_SCRIPT_URL, params={"accion": "ver_archivo", "id": str(file_id)}, timeout=45)
    resp.raise_for_status()
    return resp.json()

def subir_soporte_drive(file_bytes, filename, tipo="recibo", mime_type="image/jpeg"):
    payload = {
        "accion": "subir_soporte",
        "tipo": tipo,
        "nombre_archivo": filename,
        "mime_type": mime_type,
        "archivo_base64": base64.b64encode(file_bytes).decode("utf-8")
    }
    resp = HTTP.post(APPS_SCRIPT_URL, json=payload, timeout=45)
    resp.raise_for_status()
    res = resp.json()
    if not res.get("ok"):
        raise RuntimeError(res.get("error", "Error subiendo archivo"))
    return res.get("id", "")

def mover_archivo_de_buzon(file_id, nuevo_nombre):
    payload = {
        "accion": "mover_de_buzon",
        "file_id": str(file_id),
        "nuevo_nombre": nuevo_nombre
    }
    resp = HTTP.post(APPS_SCRIPT_URL, json=payload, timeout=30)
    resp.raise_for_status()
    res = resp.json()
    if not res.get("ok"):
        raise RuntimeError(res.get("error", "Error moviendo archivo del buzón"))
    return res.get("id", file_id)

def agregar_fila_sheet(hoja, fila):
    payload = {"accion": "agregar_fila", "hoja": hoja, "fila": fila}
    resp = HTTP.post(APPS_SCRIPT_URL, json=payload, timeout=30)
    resp.raise_for_status()
    res = resp.json()
    if not res.get("ok"):
        raise RuntimeError(res.get("error", "Error guardando en Google Sheets"))

def actualizar_estado_recibo(id_registro, nuevo_estado, nota="", usuario="", placa_recibo=""):
    payload = {
        "accion": "actualizar_estado",
        "id_registro": str(id_registro).strip(),
        "nuevo_estado": nuevo_estado,
        "nota": str(nota).strip(),
        "usuario": str(usuario).strip(),
        "placa_recibo": str(placa_recibo).upper().strip(),
    }
    resp = HTTP.post(APPS_SCRIPT_URL, json=payload, timeout=30)
    resp.raise_for_status()
    return resp.json()

def marcar_recibo_pagado(id_registro, id_pago_archivo):
    payload = {
        "accion": "marcar_pagado",
        "id_registro": str(id_registro),
        "id_pago_archivo": str(id_pago_archivo)
    }
    resp = HTTP.post(APPS_SCRIPT_URL, json=payload, timeout=30)
    resp.raise_for_status()
    return resp.json().get("ok", False)

def conciliar_anticipos_backend(usuario, rol, placa="", id_registro="", id_pago="", usuario_titular="", async_bg=False):
    payload = {
        "accion": "conciliar_anticipos",
        "usuario": str(usuario),
        "rol": str(rol),
        "placa": str(placa).upper().strip(),
        "id_registro": str(id_registro).strip(),
        "id_pago": str(id_pago).strip(),
        "usuario_titular": str(usuario_titular).upper().strip(),
    }
    if async_bg:
        threading.Thread(target=_post_bg, args=(APPS_SCRIPT_URL, payload, 25), daemon=True).start()
        return {"ok": True}
    resp = HTTP.post(APPS_SCRIPT_URL, json=payload, timeout=30)
    resp.raise_for_status()
    return resp.json()

def registrar_reintegro_backend(payload_reintegro):
    """Registra un REINTEGRO en negativo en CONSIGNACIONES y descuenta anticipos abiertos."""
    payload = {"accion": "registrar_reintegro"}
    payload.update(payload_reintegro)
    resp = HTTP.post(APPS_SCRIPT_URL, json=payload, timeout=30)
    resp.raise_for_status()
    return resp.json()

def registrar_movimiento_caja_backend(payload_caja):
    """Registra un ingreso o ajuste en la hoja CAJA_MOVIMIENTOS."""
    payload = {"accion": "registrar_movimiento_caja"}
    payload.update(payload_caja)
    resp = HTTP.post(APPS_SCRIPT_URL, json=payload, timeout=30)
    resp.raise_for_status()
    return resp.json()

def registrar_log(usuario, rol, evento, detalle, async_bg=True):
    payload = {
        "accion": "registrar_log",
        "fecha_hora": ahora_colombia().strftime("%Y-%m-%d %H:%M:%S"),
        "usuario": str(usuario),
        "rol": str(rol),
        "evento": evento,
        "detalle": detalle
    }
    if async_bg:
        threading.Thread(target=_post_bg, args=(APPS_SCRIPT_URL, payload, 15), daemon=True).start()
        return
    try:
        HTTP.post(APPS_SCRIPT_URL, json=payload, timeout=15)
    except Exception:
        pass

def limpiar_cache_datos(limpiar_archivos_drive=False):
    """Limpia solo el caché de hojas/buzón sin borrar OCR, PDF ni vistas previas ya descargadas."""
    _cargar_todo_remoto.clear()
    cargar_hoja.clear()
    consultar_buzon_drive.clear()
    if limpiar_archivos_drive:
        obtener_archivo_privado.clear()

def sincronizar_datos():
    limpiar_cache_datos(limpiar_archivos_drive=False)
    st.rerun()

def obtener_quincena(fecha_dt):
    q = "1Q" if fecha_dt.day <= 15 else "2Q"
    return f"{fecha_dt.strftime('%Y-%m')}-{q}"

def generar_link_whatsapp(celular, mensaje):
    solo_digitos = re.sub(r"\D", "", str(celular or ""))
    if not solo_digitos:
        return None
    if len(solo_digitos) == 10:
        solo_digitos = "57" + solo_digitos
    return f"https://wa.me/{solo_digitos}?text={quote(mensaje)}"

def a_numero(val):
    if pd.isna(val) or str(val).strip() == "":
        return 0
    s = str(val).strip()
    # Soporta "-17000", "-$17,000", "$-17,000", "- $ 17.000,00" y "($17,000)"
    neg = bool(
        re.match(r"^\s*-", s)
        or re.search(r"-\s*\$?\s*\d", s)
        or re.search(r"\$\s*-", s)
        or (s.startswith("(") and s.endswith(")"))
    )
    limpio = re.sub(r"[\.,]\d{2}\)?$", "", s)
    dig = re.sub(r"\D", "", limpio)
    num = int(dig) if dig.isdigit() else 0
    return -num if (neg and num > 0) else num

def es_movimiento_reintegro(row):
    """Identifica filas de REINTEGRO (devolución de dinero del mensajero a SERGEM)."""
    tipo = str(row.get("TIPO_MOVIMIENTO", "")).upper().strip()
    rel = str(row.get("ID_REGISTRO_RELACIONADO", "")).upper()
    obs = str(row.get("OBSERVACIONES", "")).upper().strip()
    val = a_numero(row.get("VALOR_CONSIGNADO", 0))
    return tipo == "REINTEGRO" or ("REINTEGRO" in rel) or obs.startswith("[REINTEGRO]") or (val < 0)

def extraer_saldo_disponible_consig(rel_raw, val_consig, obs_raw="", tipo_raw=""):
    """Devuelve el saldo disponible de una consignación (excluye filas REINTEGRO)."""
    val_num = a_numero(val_consig)
    if (
        str(tipo_raw or "").upper().strip() == "REINTEGRO"
        or "REINTEGRO" in str(rel_raw or "").upper()
        or str(obs_raw or "").upper().strip().startswith("[REINTEGRO]")
        or val_num < 0
    ):
        return 0
    s = str(rel_raw or "").strip()
    if s.upper() == "ANTICIPO_GENERAL":
        return val_num
    m = re.search(r"Saldo\s+(?:a\s+favor|anticipo)\s*:\s*\$?\s*([\d\.,]+)", s, re.IGNORECASE)
    if m:
        return a_numero(m.group(1))
    return 0

def normalizar_texto(val):
    """Normaliza nombres/textos: mayúsculas, sin tildes y sin espacios dobles."""
    s = str(val or "").strip().upper()
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"\s+", " ", s).strip()

def es_usuario_valido(row):
    """Descarta filas plantilla (ej. 'colocar cédula' o nombre vacío) en USUARIOS."""
    usr = normalizar_texto(row.get("USUARIO", ""))
    nom = normalizar_texto(row.get("NOMBRE_COMPLETO", ""))
    if not usr or not nom:
        return False
    if usr.startswith("COLOCAR") or "CEDULA" in usr or nom.startswith("COLOCAR"):
        return False
    return True

def filtrar_mensajeros_validos(df_users, solo_activos=False):
    """Devuelve filas de USUARIOS con ROL=MENSAJERO válidas (opcionalmente solo ACTIVO)."""
    if df_users is None or df_users.empty or "ROL" not in df_users.columns:
        return pd.DataFrame()
    df_m = df_users[df_users["ROL"].astype(str).str.upper().str.strip() == "MENSAJERO"].copy()
    if df_m.empty:
        return df_m
    df_m = df_m[df_m.apply(es_usuario_valido, axis=1)].copy()
    if solo_activos and "ESTADO" in df_m.columns:
        df_m = df_m[df_m["ESTADO"].astype(str).str.upper().str.strip() == "ACTIVO"].copy()
    return df_m.reset_index(drop=True)

_PALABRAS_RUIDO_CUENTA = {
    "NEQUI", "DAVIPLATA", "BANCOLOMBIA", "AHORROS", "AHORRO", "CORRIENTE",
    "CUENTA", "CTA", "LLAVE", "BREB", "BRE", "NU", "NUBANK", "LULO",
    "DALE", "MOVII", "BANCO", "NO", "NRO", "NUM", "NUMERO", "CEL", "CELULAR"
}

def encontrar_columna_cuenta(df_users):
    """Localiza de forma flexible la columna 'CUENTA AHORROS/ NEQUI/ LLAVE' en USUARIOS."""
    if df_users is None or df_users.empty:
        return None
    for col in df_users.columns:
        c_norm = normalizar_texto(col)
        if any(k in c_norm for k in ["CUENTA", "NEQUI", "LLAVE", "AHORRO"]):
            return col
    return None

def extraer_tokens_cuenta(raw_val):
    """Extrae tokens comparables (exactos, sin ceros iniciales si >=7 dígitos, +57 y @llave)."""
    tokens = set()
    if raw_val is None or pd.isna(raw_val):
        return tokens
    s = str(raw_val).strip()
    if not s or s.upper() in {"N/A", "NA", "NONE", "SIN CUENTA"}:
        return tokens

    partes = re.split(r"[/,;|\n]+", s)
    for parte in partes:
        p = parte.strip()
        if not p:
            continue
        # 1. Llave con @ (ej. @usuario)
        for m_arr in re.finditer(r"@[A-Za-z0-9._-]{3,30}", p):
            tokens.add(m_arr.group(0).upper())
        # 2. Sub-cadenas numéricas (incluye Bancolombia 002-432639-21, Nequi 301 799 8214, etc.)
        for m_num in re.finditer(r"\d[\d\s\-]{5,22}\d", p):
            dig = re.sub(r"\D", "", m_num.group(0))
            if len(dig) >= 7:
                tokens.add(dig)
                sin_ceros = dig.lstrip("0")
                if len(sin_ceros) >= 7:
                    tokens.add(sin_ceros)
                if len(dig) == 12 and dig.startswith("57") and dig[2] == "3":
                    tokens.add(dig[2:])
        # 3. Llave alfanumérica compacta (sin prefijos genéricos)
        p_up = normalizar_texto(p)
        p_clean = re.sub(r"[^A-Z0-9@._-]", "", p_up.replace(" ", ""))
        if (
            len(p_clean) >= 6
            and p_clean not in _PALABRAS_RUIDO_CUENTA
            and re.search(r"[A-Z]", p_clean)
            and re.search(r"\d", p_clean)
        ):
            tokens.add(p_clean)
    return tokens

def extraer_tokens_celular(raw_val):
    """Extrae los últimos 10 dígitos de un celular colombiano."""
    tokens = set()
    if raw_val is None or pd.isna(raw_val):
        return tokens
    dig = re.sub(r"\D", "", str(raw_val))
    if len(dig) >= 10:
        ult10 = dig[-10:]
        if ult10.startswith("3"):
            tokens.add(ult10)
    return tokens

def construir_indice_cuentas(df_users):
    """Indexa cuentas/Nequi/llaves (col I), celulares (col H) y cuentas ADMIN para detección automática."""
    col_cta = encontrar_columna_cuenta(df_users)
    cuentas_por_token = {}
    celulares_por_token = {}
    cuentas_admin = set()
    nombres_admin = []

    if df_users is None or df_users.empty:
        return {
            "col_cuenta": col_cta,
            "cuentas_por_token": cuentas_por_token,
            "celulares_por_token": celulares_por_token,
            "cuentas_admin": cuentas_admin,
            "nombres_admin": nombres_admin,
        }

    for _, r in df_users.iterrows():
        rol = str(r.get("ROL", "")).upper().strip()
        usr = str(r.get("USUARIO", "")).upper().strip()
        nom = str(r.get("NOMBRE_COMPLETO", "")).strip()
        est = str(r.get("ESTADO", "")).upper().strip()
        pla = str(r.get("PLACA_ASIGNADA", "")).upper().strip()
        cta_raw = str(r.get(col_cta, "")).strip() if col_cta else ""
        cel_raw = str(r.get("CELULAR", "")).strip() if "CELULAR" in df_users.columns else ""

        toks_cta = extraer_tokens_cuenta(cta_raw)
        toks_cel = extraer_tokens_celular(cel_raw)

        if rol in {"ADMIN", "GERENCIA"}:
            cuentas_admin.update(toks_cta)
            cuentas_admin.update(toks_cel)
            nom_n = normalizar_texto(re.sub(r"\(.*?\)", "", nom))
            if nom_n and nom_n != "GERENCIA GENERAL":
                nombres_admin.append(nom_n)
            continue

        if rol != "MENSAJERO" or not es_usuario_valido(r):
            continue

        entry = {
            "USUARIO": usr,
            "NOMBRE_COMPLETO": nom,
            "PLACA_ASIGNADA": pla,
            "ESTADO": est,
            "CUENTA_RAW": cta_raw,
            "CELULAR_RAW": cel_raw,
        }
        for t in toks_cta:
            cuentas_por_token.setdefault(t, []).append(entry)
        for t in toks_cel:
            celulares_por_token.setdefault(t, []).append(entry)

    return {
        "col_cuenta": col_cta,
        "cuentas_por_token": cuentas_por_token,
        "celulares_por_token": celulares_por_token,
        "cuentas_admin": cuentas_admin,
        "nombres_admin": nombres_admin,
    }

def detectar_mensajero_comprobante(datos_tr, df_users, usuarios_disponibles):
    """Detecta el mensajero usando primero CUENTA AHORROS/ NEQUI/ LLAVE y luego CELULAR."""
    idx_cta = construir_indice_cuentas(df_users)
    set_disp = {str(u).upper().strip() for u in usuarios_disponibles if str(u).strip()}

    prio = list(datos_tr.get("cuentas_prioritarias", []))
    todas = list(datos_tr.get("cuentas_todas", []))
    if datos_tr.get("celular_detectado"):
        c_det = re.sub(r"\D", "", str(datos_tr["celular_detectado"]))
        if c_det and c_det not in todas:
            todas.append(c_det)

    def _expandir(tok):
        out = []
        t = str(tok or "").strip().upper()
        if not t:
            return out
        out.append(t)
        if t.startswith("@"):
            return out
        dig = re.sub(r"\D", "", t)
        if len(dig) >= 7:
            if dig not in out:
                out.append(dig)
            sc = dig.lstrip("0")
            if len(sc) >= 7 and sc not in out:
                out.append(sc)
            if len(dig) == 12 and dig.startswith("57") and dig[2] == "3":
                if dig[2:] not in out:
                    out.append(dig[2:])
        return out

    # Verificar si coincide con cuenta de ADMIN (posible REINTEGRO recibido por Julieth)
    dest_norm = normalizar_texto(datos_tr.get("destinatario_texto", ""))
    sugerir_reintegro = False
    motivo_reintegro = ""
    for lista_t in (prio, todas):
        for tk in lista_t:
            for exp in _expandir(tk):
                if exp in idx_cta["cuentas_admin"]:
                    sugerir_reintegro = True
                    motivo_reintegro = f"Cuenta/Nequi destino ({exp}) registrada en un usuario ADMIN"
                    break
            if sugerir_reintegro:
                break
        if sugerir_reintegro:
            break

    if not sugerir_reintegro and dest_norm:
        if "JULIETH" in dest_norm:
            sugerir_reintegro = True
            motivo_reintegro = f"Destinatario detectado: {datos_tr.get('destinatario_texto', '').strip()}"
        else:
            for n_adm in idx_cta["nombres_admin"]:
                partes_a = n_adm.split()
                if len(partes_a) >= 2 and n_adm in dest_norm:
                    sugerir_reintegro = True
                    motivo_reintegro = f"Destinatario detectado: {datos_tr.get('destinatario_texto', '').strip()}"
                    break

    # Buscar coincidencia en orden estricto:
    # 1) Cuenta prioritaria -> CUENTA AHORROS/ NEQUI/ LLAVE
    # 2) Cualquier token -> CUENTA AHORROS/ NEQUI/ LLAVE
    # 3) Cuenta prioritaria -> CELULAR
    # 4) Cualquier token -> CELULAR
    busquedas = [
        (prio, idx_cta["cuentas_por_token"], "CUENTA AHORROS/ NEQUI/ LLAVE"),
        (todas, idx_cta["cuentas_por_token"], "CUENTA AHORROS/ NEQUI/ LLAVE"),
        (prio, idx_cta["celulares_por_token"], "CELULAR"),
        (todas, idx_cta["celulares_por_token"], "CELULAR"),
    ]
    inactivo_encontrado = None
    for lista_toks, mapa, etiqueta in busquedas:
        vistos = {}
        tok_por_usr = {}
        for tk in lista_toks:
            for exp in _expandir(tk):
                for entry in mapa.get(exp, []):
                    u = entry["USUARIO"]
                    vistos[u] = entry
                    tok_por_usr.setdefault(u, exp)
        if not vistos:
            continue

        activos_match = [e for u, e in vistos.items() if u in set_disp]
        if len(activos_match) == 1:
            e = activos_match[0]
            return {
                "usr_match": e["USUARIO"],
                "metodo": etiqueta,
                "token_match": tok_por_usr[e["USUARIO"]],
                "alerta": "",
                "detalle_alerta": "",
                "sugerir_reintegro": sugerir_reintegro,
                "motivo_reintegro": motivo_reintegro,
            }
        if len(activos_match) > 1:
            nombres_amb = ", ".join(f"{e['NOMBRE_COMPLETO']} ({e['USUARIO']})" for e in activos_match)
            return {
                "usr_match": None,
                "metodo": etiqueta,
                "token_match": "",
                "alerta": "ambiguo",
                "detalle_alerta": f"El dato detectado coincide con varios mensajeros: {nombres_amb}. Selecciónalo manualmente.",
                "sugerir_reintegro": sugerir_reintegro,
                "motivo_reintegro": motivo_reintegro,
            }
        if inactivo_encontrado is None:
            e_in = next(iter(vistos.values()))
            inactivo_encontrado = (e_in, etiqueta, tok_por_usr[e_in["USUARIO"]])

    if inactivo_encontrado is not None:
        e_in, etq_in, tk_in = inactivo_encontrado
        return {
            "usr_match": None,
            "metodo": etq_in,
            "token_match": tk_in,
            "alerta": "inactivo",
            "detalle_alerta": f"El {etq_in.lower()} ({tk_in}) pertenece a {e_in['NOMBRE_COMPLETO']} ({e_in['USUARIO']} · INACTIVO).",
            "sugerir_reintegro": sugerir_reintegro,
            "motivo_reintegro": motivo_reintegro,
        }

    return {
        "usr_match": None,
        "metodo": "",
        "token_match": "",
        "alerta": "",
        "detalle_alerta": "",
        "sugerir_reintegro": sugerir_reintegro,
        "motivo_reintegro": motivo_reintegro,
    }

def construir_indice_usuarios(df_users):
    """Construye mapas únicos para atribuir movimientos sin duplicar placas compartidas."""
    mens_todos = filtrar_mensajeros_validos(df_users, solo_activos=False)
    mapa_por_usuario = {}
    mapa_por_nombre = {}
    nombres_ambiguos = set()
    mapa_nombre_placa = {}
    usuarios_por_placa = {}

    if mens_todos.empty:
        return {
            "mens_todos": mens_todos,
            "mens_activos": pd.DataFrame(),
            "mapa_por_usuario": mapa_por_usuario,
            "mapa_por_nombre": mapa_por_nombre,
            "nombres_ambiguos": nombres_ambiguos,
            "mapa_nombre_placa": mapa_nombre_placa,
            "usuarios_por_placa": usuarios_por_placa,
            "placas_compartidas": set(),
            "mapa_placa_principal": {},
        }

    for _, r in mens_todos.iterrows():
        usr = str(r.get("USUARIO", "")).strip().upper()
        nom = normalizar_texto(r.get("NOMBRE_COMPLETO", ""))
        pla = str(r.get("PLACA_ASIGNADA", "")).strip().upper()
        est = str(r.get("ESTADO", "")).strip().upper()
        info = {
            "USUARIO": usr,
            "NOMBRE_COMPLETO": str(r.get("NOMBRE_COMPLETO", "")).strip(),
            "PLACA_ASIGNADA": pla,
            "TIPO_VEHICULO": str(r.get("TIPO_VEHICULO", "")).strip(),
            "ESTADO": est,
            "CELULAR": str(r.get("CELULAR", "")).strip(),
        }
        mapa_por_usuario[usr] = info
        if nom:
            if nom in mapa_por_nombre and mapa_por_nombre[nom] != usr:
                nombres_ambiguos.add(nom)
            else:
                mapa_por_nombre[nom] = usr
            if pla:
                mapa_nombre_placa[(nom, pla)] = usr
        if pla and pla != "N/A":
            usuarios_por_placa.setdefault(pla, []).append(info)

    placas_compartidas = {p for p, lst in usuarios_por_placa.items() if len(lst) > 1}

    # Titular principal determinístico por placa (solo para filas históricas sin USUARIO ni MENSAJERO, ej. SALDOS_ANTERIORES)
    mapa_placa_principal = {}
    for pla, lst in usuarios_por_placa.items():
        if len(lst) == 1:
            mapa_placa_principal[pla] = lst[0]["USUARIO"]
        else:
            # Prioridad: 1) titular histórico con USUARIO == PLACA, 2) primer ACTIVO, 3) primero en lista
            hist = [x for x in lst if x["USUARIO"] == pla]
            activos = [x for x in lst if x["ESTADO"] == "ACTIVO"]
            mapa_placa_principal[pla] = (hist[0] if hist else (activos[0] if activos else lst[0]))["USUARIO"]

    mens_activos = filtrar_mensajeros_validos(df_users, solo_activos=True)
    return {
        "mens_todos": mens_todos,
        "mens_activos": mens_activos,
        "mapa_por_usuario": mapa_por_usuario,
        "mapa_por_nombre": mapa_por_nombre,
        "nombres_ambiguos": nombres_ambiguos,
        "mapa_nombre_placa": mapa_nombre_placa,
        "usuarios_por_placa": usuarios_por_placa,
        "placas_compartidas": placas_compartidas,
        "mapa_placa_principal": mapa_placa_principal,
    }

def etiqueta_mensajero_select(row, placas_compartidas):
    """Etiqueta legible para selectores; añade USUARIO cuando la placa está compartida."""
    nom = str(row.get("NOMBRE_COMPLETO", "")).strip()
    pla = str(row.get("PLACA_ASIGNADA", "")).strip().upper()
    usr = str(row.get("USUARIO", "")).strip().upper()
    if pla in placas_compartidas:
        return f"{nom} ({pla} · Usu: {usr})"
    return f"{nom} ({pla})"

def resolver_owner_movimiento(row, idx_users, col_usr="USUARIO", col_nom="MENSAJERO", col_pla="PLACA", permitir_principal_compartida=False):
    """Asigna cada movimiento a un único USUARIO; si USUARIO y MENSAJERO discrepan, prioriza MENSAJERO."""
    u_raw = str(row.get(col_usr, "")).strip().upper() if (col_usr and col_usr in row) else ""
    nom_raw = normalizar_texto(row.get(col_nom, "")) if (col_nom and col_nom in row) else ""
    pla_raw = str(row.get(col_pla, "")).strip().upper() if (col_pla and col_pla in row) else ""

    owner_nom = ""
    if nom_raw:
        if nom_raw not in idx_users["nombres_ambiguos"] and nom_raw in idx_users["mapa_por_nombre"]:
            owner_nom = idx_users["mapa_por_nombre"][nom_raw]
        elif (nom_raw, pla_raw) in idx_users["mapa_nombre_placa"] and nom_raw not in idx_users["nombres_ambiguos"]:
            owner_nom = idx_users["mapa_nombre_placa"][(nom_raw, pla_raw)]

    if u_raw and u_raw in idx_users["mapa_por_usuario"]:
        if owner_nom and owner_nom != u_raw:
            return owner_nom
        return u_raw

    if owner_nom:
        return owner_nom

    if u_raw:
        # Si ya trae un USUARIO explícito aunque haya sido borrado de USUARIOS, respetarlo
        return u_raw

    if pla_raw:
        if pla_raw not in idx_users["placas_compartidas"]:
            return idx_users["mapa_placa_principal"].get(pla_raw, "")
        if permitir_principal_compartida:
            return idx_users["mapa_placa_principal"].get(pla_raw, "")

    return ""

def obtener_saldos_disponibles_df(df_con, placa="", usuario_titular="", idx_users=None):
    """Filtra consignaciones con saldo disponible; si la placa está compartida, filtra estrictamente por usuario."""
    if df_con.empty or "ID_REGISTRO_RELACIONADO" not in df_con.columns:
        return pd.DataFrame()
    df_tmp = df_con.copy()
    if placa:
        df_tmp = df_tmp[df_tmp["PLACA"].astype(str).str.upper().str.strip() == str(placa).upper().strip()]
    if df_tmp.empty:
        return pd.DataFrame()

    usr_obj = str(usuario_titular or "").strip().upper()
    if usr_obj and idx_users is not None:
        owners = [
            resolver_owner_movimiento(
                r, idx_users, col_usr="USUARIO", col_nom="MENSAJERO", col_pla="PLACA",
                permitir_principal_compartida=False
            )
            for _, r in df_tmp.iterrows()
        ]
        df_tmp["_OWNER"] = owners
        df_tmp = df_tmp[df_tmp["_OWNER"] == usr_obj].copy()
        if df_tmp.empty:
            return pd.DataFrame()

    df_tmp["SALDO_DISPONIBLE"] = [
        extraer_saldo_disponible_consig(
            r.get("ID_REGISTRO_RELACIONADO", ""),
            r.get("VALOR_CONSIGNADO", 0),
            r.get("OBSERVACIONES", ""),
            r.get("TIPO_MOVIMIENTO", "")
        )
        for _, r in df_tmp.iterrows()
    ]
    return df_tmp[df_tmp["SALDO_DISPONIBLE"] > 0].copy()

def estilo_semaforo(val):
    v = str(val).upper()
    if v in ["APROBADO", "PAGADO", "A PAZ Y SALVO", "SALDO A FAVOR"]:
        return "background-color: #E2EFDA; color: #1E4620; font-weight: 600;"
    if v in ["REVISION MANUAL", "PENDIENTE"]:
        return "background-color: #FFF2CC; color: #7F6000; font-weight: 600;"
    if "RECHAZADO" in v or "CONTRA" in v:
        return "background-color: #FCE4D6; color: #9C0006; font-weight: 600;"
    return ""

# ==============================================================================
# GENERADOR DE INFORME GERENCIAL EN EXCEL (.XLSX) CON FORMATO CORPORATIVO
# ==============================================================================
def generar_informe_gerencial_excel(quincena_sel, df_liq, df_rec_q, df_log, resumen_caja=None, df_caja=None):
    output = io.BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        total_consig = int(df_liq["CONSIGNADO"].sum()) if not df_liq.empty else 0
        total_reint = int(df_liq["REINTEGROS"].sum()) if (not df_liq.empty and "REINTEGROS" in df_liq.columns) else 0
        total_gasto = int(df_liq["PARQUEADERO"].sum()) if not df_liq.empty else 0
        pend_leg = int(df_liq["PEND_LEGALIZAR"].sum()) if not df_liq.empty else 0
        saldo_fav_ant = int(df_liq["SALDO_FAV_ANT"].sum()) if not df_liq.empty else 0
        cartera_fav = int(df_liq[df_liq["SALDO_FINAL"] > 0]["SALDO_FINAL"].sum()) if not df_liq.empty else 0
        reembolso_m = int(abs(df_liq[df_liq["SALDO_FINAL"] < 0]["SALDO_FINAL"].sum())) if not df_liq.empty else 0
        saldo_neto = cartera_fav - reembolso_m

        tot_rec = len(df_rec_q) if not df_rec_q.empty else 0
        aprob = len(df_rec_q[df_rec_q["ESTADO_AUDITORIA"].astype(str).str.upper() == "APROBADO"]) if not df_rec_q.empty else 0
        tasa_aprob = (aprob / tot_rec) if tot_rec > 0 else 1.0
        dups_bloq = len(df_log[df_log["ACCION"].astype(str).str.contains("DUPLICADO", case=False, na=False)]) if (not df_log.empty and "ACCION" in df_log.columns) else 0

        resumen_rows = [
            ["INFORME GERENCIAL - CONTROL DE PARQUEADEROS ENVIGADO", ""],
            ["Quincena Analizada", quincena_sel],
            ["Fecha de Generación (COL)", ahora_colombia().strftime("%Y-%m-%d %H:%M:%S")],
            ["", ""],
            ["1. EJECUCIÓN DE LA QUINCENA", "VALOR ($ COP)"],
            ["Total Consignado en Quincena", total_consig],
            ["Total Reintegros (Devuelto a SERGEM)", total_reint],
            ["Total Gastado (Recibos Aprobados)", total_gasto],
            ["Total Pendiente por Legalizar", pend_leg],
            ["", ""],
            ["2. DESGLOSE DE SALDOS Y CIERRE", "VALOR ($ COP)"],
            ["Saldos a Favor Anteriores (Arrastre)", saldo_fav_ant],
            ["Saldo a Favor SERGEM (Neto Positivos)", cartera_fav],
            ["Reembolso a Mensajeros (Saldo en Contra)", reembolso_m],
            ["Saldo Neto Consolidado", saldo_neto],
            ["", ""],
            ["3. CONTROL OPERATIVO Y ANTIFRAUDE", "VALOR"],
            ["Total Recibos Registrados en Quincena", tot_rec],
            ["Recibos Aprobados", aprob],
            ["Tasa de Aprobación Automática", tasa_aprob],
            ["Intentos de Duplicados Bloqueados (Histórico)", dups_bloq],
        ]
        pd.DataFrame(resumen_rows).to_excel(writer, sheet_name="Resumen_Ejecutivo", index=False, header=False)

        if not df_liq.empty:
            cols_fl = [c for c in ["CONSIGNADO", "REINTEGROS", "PARQUEADERO", "PEND_LEGALIZAR", "SALDO_FINAL"] if c in df_liq.columns]
            res_flota = df_liq.groupby("FLOTA")[cols_fl].sum().reset_index()
            res_flota.to_excel(writer, sheet_name="Resumen_Ejecutivo", startrow=23, index=False)

        df_liq_exp = df_liq.copy()
        if not df_liq_exp.empty:
            df_liq_exp["%_LEGALIZADO"] = df_liq_exp["%_LEGALIZADO"] / 100.0
        df_liq_exp.to_excel(writer, sheet_name="Liquidacion_Quincenal", index=False)

        if not df_rec_q.empty:
            rec_ap = df_rec_q[df_rec_q["ESTADO_AUDITORIA"].astype(str).str.upper() == "APROBADO"].copy()
            if not rec_ap.empty:
                rec_ap["VAL_NUM"] = rec_ap["VALOR"].apply(a_numero)
                col_pivot = "PLACA_ASIGNADA"
                if "USUARIO" in rec_ap.columns and "MENSAJERO" in rec_ap.columns:
                    pl_usrs = rec_ap.groupby(rec_ap["PLACA_ASIGNADA"].astype(str).str.upper().str.strip())["USUARIO"].apply(lambda s: s.astype(str).str.upper().str.strip().nunique())
                    comp_mat = set(pl_usrs[pl_usrs > 1].index)
                    if comp_mat:
                        rec_ap["_COL_MATRIZ"] = [
                            f"{str(r['PLACA_ASIGNADA']).upper().strip()} · {str(r['MENSAJERO']).strip()}"
                            if str(r["PLACA_ASIGNADA"]).upper().strip() in comp_mat
                            else str(r["PLACA_ASIGNADA"]).upper().strip()
                            for _, r in rec_ap.iterrows()
                        ]
                        col_pivot = "_COL_MATRIZ"
                matriz = pd.pivot_table(
                    rec_ap,
                    values="VAL_NUM",
                    index="FECHA_RECIBO",
                    columns=col_pivot,
                    aggfunc="sum",
                    fill_value=0,
                    margins=True,
                    margins_name="TOTAL"
                )
                matriz.to_excel(writer, sheet_name="Matriz_Diaria")
            else:
                pd.DataFrame({"Info": ["Sin recibos aprobados en esta quincena"]}).to_excel(writer, sheet_name="Matriz_Diaria", index=False)
        else:
            pd.DataFrame({"Info": ["Sin recibos en esta quincena"]}).to_excel(writer, sheet_name="Matriz_Diaria", index=False)

        cols_det = [c for c in ["ID_REGISTRO", "FECHA_RECIBO", "MENSAJERO", "PLACA_ASIGNADA", "PLACA_RECIBO", "N_FACTURA", "VALOR", "ESTADO_AUDITORIA", "ESTADO_PAGO"] if c in df_rec_q.columns]
        if not df_rec_q.empty and cols_det:
            df_det = df_rec_q[cols_det].copy()
            if "VALOR" in df_det.columns:
                df_det["VALOR"] = df_det["VALOR"].apply(a_numero)
            df_det.to_excel(writer, sheet_name="Detalle_Recibos", index=False)
        else:
            pd.DataFrame({"Info": ["Sin recibos registrados en esta quincena"]}).to_excel(writer, sheet_name="Detalle_Recibos", index=False)

        if resumen_caja is not None:
            caja_rows = [
                ["RESUMEN DE CAJA / FONDO DE PARQUEADEROS (GLOBAL)", ""],
                ["Quincena Analizada", quincena_sel],
                ["Inicio de Control de Caja", resumen_caja.get("q_inicio") or "Sin registros"],
                ["", ""],
                ["CONCEPTO", "VALOR ($ COP)"],
                ["Arrastre Saldo Caja Anterior", int(resumen_caja.get("arrastre_ant", 0))],
                ["Ingresos a Caja en Quincena", int(resumen_caja.get("ingresos_q", 0))],
                ["Total Disponible en Caja", int(resumen_caja.get("disponible_total", 0))],
                ["Consignado a Mensajeros (Bruto)", int(resumen_caja.get("consignado_q", 0))],
                ["Reintegros Devueltos a Caja (+)", int(resumen_caja.get("reintegros_q", 0))],
                ["Salidas Netas de Caja", int(resumen_caja.get("salidas_netas_q", 0))],
                ["Saldo Restante en Caja (Acumulado)", int(resumen_caja.get("saldo_actual", 0))],
            ]
            pd.DataFrame(caja_rows).to_excel(writer, sheet_name="Control_Caja", index=False, header=False)
            if df_caja is not None and not df_caja.empty:
                df_c_exp = df_caja.copy()
                if "MONTO" in df_c_exp.columns:
                    df_c_exp["MONTO"] = df_c_exp["MONTO"].apply(a_numero)
                df_c_exp.to_excel(writer, sheet_name="Control_Caja", startrow=14, index=False)

        from openpyxl.styles import Font, PatternFill, Alignment
        wb = writer.book
        fill_azul = PatternFill(start_color="1B365D", end_color="1B365D", fill_type="solid")
        font_blanco = Font(bold=True, color="FFFFFF")

        ws_res = wb["Resumen_Ejecutivo"]
        ws_res.column_dimensions["A"].width = 45
        ws_res.column_dimensions["B"].width = 22
        ws_res.column_dimensions["C"].width = 18
        ws_res.column_dimensions["D"].width = 18
        ws_res.column_dimensions["E"].width = 18
        ws_res.column_dimensions["F"].width = 18

        for r in [1, 5, 11, 17]:
            for c in [1, 2]:
                cell = ws_res.cell(row=r, column=c)
                cell.fill = fill_azul
                cell.font = font_blanco
        for r in [6, 7, 8, 9, 12, 13, 14, 15]:
            ws_res.cell(row=r, column=2).number_format = "$#,##0"
        ws_res.cell(row=20, column=2).number_format = "0.0%"
        fl_cols = ws_res.max_column if ws_res.max_row >= 24 else 5
        for c in range(1, fl_cols + 1):
            cell = ws_res.cell(row=24, column=c)
            cell.fill = fill_azul
            cell.font = font_blanco
        for r in range(25, ws_res.max_row + 1):
            for c in range(2, fl_cols + 1):
                ws_res.cell(row=r, column=c).number_format = "$#,##0"

        ws_liq = wb["Liquidacion_Quincenal"]
        headers_liq = [str(ws_liq.cell(row=1, column=c).value or "").strip() for c in range(1, ws_liq.max_column + 1)]
        cols_mon_xls = {"CONSIGNADO", "REINTEGROS", "PARQUEADERO", "PEND_LEGALIZAR", "SALDO_FAV_ANT", "DISPONIBLE", "SALDO_NEG_ANT", "SALDO_FINAL"}
        for c in range(1, ws_liq.max_column + 1):
            cell = ws_liq.cell(row=1, column=c)
            cell.fill = fill_azul
            cell.font = font_blanco
            cell.alignment = Alignment(horizontal="center")
        for r in range(2, ws_liq.max_row + 1):
            for idx_h, h_name in enumerate(headers_liq, start=1):
                if h_name in cols_mon_xls:
                    ws_liq.cell(row=r, column=idx_h).number_format = "$#,##0"
                elif h_name == "%_LEGALIZADO":
                    ws_liq.cell(row=r, column=idx_h).number_format = "0.0%"

        for nombre_hoja in ["Matriz_Diaria", "Detalle_Recibos"]:
            ws = wb[nombre_hoja]
            for c in range(1, ws.max_column + 1):
                cell = ws.cell(row=1, column=c)
                cell.fill = fill_azul
                cell.font = font_blanco
            if nombre_hoja == "Matriz_Diaria":
                for r in range(2, ws.max_row + 1):
                    for c in range(2, ws.max_column + 1):
                        ws.cell(row=r, column=c).number_format = "$#,##0"
            elif "VALOR" in cols_det:
                col_val = cols_det.index("VALOR") + 1
                for r in range(2, ws.max_row + 1):
                    ws.cell(row=r, column=col_val).number_format = "$#,##0"

        if "Control_Caja" in wb.sheetnames:
            ws_cj = wb["Control_Caja"]
            ws_cj.column_dimensions["A"].width = 40
            ws_cj.column_dimensions["B"].width = 20
            ws_cj.column_dimensions["C"].width = 16
            ws_cj.column_dimensions["D"].width = 18
            ws_cj.column_dimensions["E"].width = 34
            ws_cj.column_dimensions["F"].width = 24
            ws_cj.column_dimensions["G"].width = 20
            ws_cj.column_dimensions["H"].width = 36
            for r in [1, 5]:
                for c in [1, 2]:
                    cell = ws_cj.cell(row=r, column=c)
                    cell.fill = fill_azul
                    cell.font = font_blanco
            for r in range(6, 13):
                ws_cj.cell(row=r, column=2).number_format = "$#,##0"
            if ws_cj.max_row >= 15:
                headers_cj = [str(ws_cj.cell(row=15, column=c).value or "").strip() for c in range(1, ws_cj.max_column + 1)]
                for c in range(1, ws_cj.max_column + 1):
                    cell = ws_cj.cell(row=15, column=c)
                    cell.fill = fill_azul
                    cell.font = font_blanco
                if "MONTO" in headers_cj:
                    col_m = headers_cj.index("MONTO") + 1
                    for r in range(16, ws_cj.max_row + 1):
                        ws_cj.cell(row=r, column=col_m).number_format = "$#,##0"

    return output.getvalue()

# ==============================================================================
# VISOR PRIVADO EN VENTANA EMERGENTE (CERO ACCESO A DRIVE)
# ==============================================================================
@st.dialog("Vista Previa del Soporte", width="large")
def mostrar_soporte_privado(file_id, titulo="Soporte"):
    st.caption(titulo)
    if not file_id or str(file_id).strip() == "":
        st.warning("Este registro no tiene un archivo adjunto.")
        return
    with st.spinner("Cargando soporte de forma segura..."):
        res = obtener_archivo_privado(file_id)
    if not res.get("ok"):
        st.error(f"No se pudo cargar el archivo: {res.get('error')}")
        return
    raw_bytes = base64.b64decode(res["base64"])
    mime = res.get("mime_type", "image/jpeg")
    nombre = res.get("nombre", "soporte")

    if "pdf" in mime.lower() or str(nombre).lower().endswith(".pdf"):
        preview_png = renderizar_pdf_preview(raw_bytes)
        if preview_png:
            st.image(preview_png, caption=f"Vista previa PDF: {nombre}", use_container_width=True)
        else:
            st.info("Este soporte es un documento PDF (instala `pypdfium2` en requirements.txt para previsualizarlo aquí sin descargar).")
        st.download_button("⬇️ Descargar PDF", raw_bytes, file_name=nombre, mime="application/pdf", type="primary")
    else:
        st.image(raw_bytes, use_container_width=True)
        st.download_button("⬇️ Descargar Imagen", raw_bytes, file_name=nombre, mime=mime)

# ==============================================================================
# MOTORES OCR GRATUITOS (CON CACHÉ PARA EVITAR REPROCESAR LA MISMA FOTO)
# ==============================================================================
MESES_ES = {
    "ENERO": "01", "FEBRERO": "02", "MARZO": "03", "ABRIL": "04",
    "MAYO": "05", "JUNIO": "06", "JULIO": "07", "AGOSTO": "08",
    "SEPTIEMBRE": "09", "OCTUBRE": "10", "NOVIEMBRE": "11", "DICIEMBRE": "12",
    "ENE": "01", "FEB": "02", "MAR": "03", "ABR": "04",
    "MAY": "05", "JUN": "06", "JUL": "07", "AGO": "08",
    "SEP": "09", "OCT": "10", "NOV": "11", "DIC": "12"
}

def rango_fechas_permitidas():
    """Rango válido para st.date_input (evita que un año OCR erróneo como 2626 bloquee el calendario)."""
    hoy = hoy_colombia()
    return date(2024, 1, 1), date(max(hoy.year, 2026) + 1, 12, 31)

def sanear_fecha_ocr(fecha_raw, fallback_date=None):
    """Valida una fecha extraída por OCR/QR.

    Devuelve (fecha_date, es_dudosa, fecha_cruda):
    - Si es una fecha real dentro de [2024-01-01, hoy + 1 día], la conserva.
    - Si está fuera de rango (ej. 2626-12-19 por un cero tachado o 2027-09-01 de resolución DIAN)
      o es inválida, devuelve hoy (o fallback) y marca es_dudosa=True para alertar al usuario.
    """
    hoy = hoy_colombia()
    min_f, max_f = rango_fechas_permitidas()
    max_ocr = hoy + timedelta(days=1)

    fb = fallback_date if isinstance(fallback_date, date) else hoy
    if fb < min_f:
        fb = min_f
    elif fb > max_f:
        fb = max_f

    if fecha_raw is None or str(fecha_raw).strip() == "":
        return fb, False, ""

    if isinstance(fecha_raw, datetime):
        d_cand = fecha_raw.date()
        cruda = d_cand.strftime("%Y-%m-%d")
    elif isinstance(fecha_raw, date):
        d_cand = fecha_raw
        cruda = d_cand.strftime("%Y-%m-%d")
    else:
        cruda = str(fecha_raw).strip()
        try:
            d_cand = datetime.strptime(cruda[:10], "%Y-%m-%d").date()
        except Exception:
            return fb, True, cruda

    if min_f <= d_cand <= max_ocr:
        return d_cand, False, ""
    return fb, True, cruda

def extraer_fecha_recibo_texto(texto, fallback_date=None):
    """Escanea TODAS las fechas del texto OCR, omite rangos DESDE/HASTA y descarta años erróneos (ej. 2626)."""
    hoy = hoy_colombia()
    min_f, _ = rango_fechas_permitidas()
    max_ocr = hoy + timedelta(days=1)
    fb = fallback_date if isinstance(fallback_date, date) else hoy

    if not texto or not texto.strip():
        return fb.strftime("%Y-%m-%d"), False, ""

    t_up = texto.upper()
    meses_pat = "|".join(sorted(MESES_ES.keys(), key=len, reverse=True))
    etiquetas_prio = ("GENERACI", "EXPEDICI", "EMISI", "IMPRESI", "VENTA", "PAGO", "FECHA", "FECFAC")

    patrones = [
        (re.compile(rf"(?<!\d)(\d{{4}})[\-\/\s]+({meses_pat})\.?[\-\/\s]+(\d{{1,2}})(?!\d)"), "ymd_m"),
        (re.compile(rf"(?<!\d)(\d{{1,2}})[\-\/\s]+({meses_pat})\.?[\-\/\s]+(\d{{4}})(?!\d)"), "dmy_m"),
        (re.compile(r"(?<!\d)(\d{4})[\-\/](\d{2})[\-\/](\d{2})(?!\d)"), "ymd_n"),
        (re.compile(r"(?<!\d)(\d{2})[\-\/](\d{2})[\-\/](\d{4})(?!\d)"), "dmy_n"),
    ]

    validos = []     # lista de (fecha_str, es_etiquetada)
    invalidos = []   # fechas fuera de rango (ej. 2626-12-19) para informar al usuario

    for pat, tipo in patrones:
        for m in pat.finditer(t_up):
            ctx_prev = t_up[max(0, m.start() - 18):m.start()]
            # Omitir vigencia de resolución DIAN (ej. 'DESDE 2025-SEP-01 HASTA 2027-SEP-01')
            if any(k in ctx_prev for k in ("DESDE", "HASTA", "VENCE")):
                continue

            try:
                if tipo == "ymd_m":
                    y, mo, d = int(m.group(1)), int(MESES_ES[m.group(2)]), int(m.group(3))
                elif tipo == "dmy_m":
                    d, mo, y = int(m.group(1)), int(MESES_ES[m.group(2)]), int(m.group(3))
                elif tipo == "ymd_n":
                    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
                else:
                    d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
                cand_d = date(y, mo, d)
            except Exception:
                continue

            cand_str = cand_d.strftime("%Y-%m-%d")
            # Revisar el inicio de la línea para priorizar fechas de emisión/generación/impresión/pago
            ini_linea = t_up.rfind("\n", 0, m.start()) + 1
            linea_prev = t_up[ini_linea:m.start()]
            es_etq = any(ep in linea_prev for ep in etiquetas_prio)

            if min_f <= cand_d <= max_ocr:
                validos.append((cand_str, es_etq))
            else:
                invalidos.append(cand_str)

    if validos:
        conteos = {}
        prio_map = {}
        orden = []
        for fs, es_etq in validos:
            if fs not in conteos:
                orden.append(fs)
            conteos[fs] = conteos.get(fs, 0) + 1
            prio_map[fs] = prio_map.get(fs, False) or es_etq
        mejor = max(orden, key=lambda fs: (1 if prio_map[fs] else 0, conteos[fs]))
        return mejor, False, ""

    if invalidos:
        return fb.strftime("%Y-%m-%d"), True, invalidos[0]
    return fb.strftime("%Y-%m-%d"), False, ""

def limpiar_valor_cop(texto_num):
    sin_dec = re.sub(r"[\.,]\d{2}$", "", str(texto_num).strip())
    solo_digitos = re.sub(r"\D", "", sin_dec)
    return int(solo_digitos) if solo_digitos.isdigit() else 0

def normalizar_num_factura(val):
    """Normaliza el número de factura (ej. 'VIK-55499' -> 'VIK55499') para evitar duplicados."""
    return re.sub(r"[\s\-_]+", "", str(val or "").strip().upper())

def extraer_placa_de_texto(texto):
    # 1. Etiqueta explícita 'PLACA' con formato colombiano (3 letras + 2 dígitos + 1 alfanumérico)
    m_placa_estricta = re.search(
        r"\bPlaca\s*[:;\.\-\s]*([A-Z]{3}\s?\d{2}[A-Z0-9])\b",
        texto,
        re.IGNORECASE
    )
    if m_placa_estricta:
        return re.sub(r"\s+", "", m_placa_estricta.group(1)).upper()
    # 2. Etiqueta 'Placa / Prepago' (tolerante a OCR en tirillas térmicas)
    m_ctx = re.search(
        r"(?:Placa|Prepago|repago)\s*[:;\.\-]+\s*([A-Z0-9]{3}\s?[A-Z0-9]{3})\b",
        texto,
        re.IGNORECASE
    )
    if m_ctx:
        cand = re.sub(r"\s+", "", m_ctx.group(1)).upper()
        if cand not in {"PLACA", "PREPAG"}:
            return cand
    # 3. Patrón general de placa colombiana (AAA123 o AAA12B)
    m_gen = re.search(r"\b([A-Z]{3}\s?\d{3}|[A-Z]{3}\s?\d{2}[A-Z])\b", texto.upper())
    if m_gen:
        return re.sub(r"\s+", "", m_gen.group(1))
    return ""

@st.cache_data(ttl=600, show_spinner=False)
def renderizar_pdf_preview(pdf_bytes, scale=1.5):
    """Renderiza la primera página de un PDF a PNG usando pypdfium2 si está instalado."""
    try:
        import pypdfium2 as pdfium
        pdf = pdfium.PdfDocument(pdf_bytes)
        if len(pdf) == 0:
            return None
        bitmap = pdf[0].render(scale=scale)
        pil_img = bitmap.to_pil()
        buf = io.BytesIO()
        pil_img.save(buf, format="PNG")
        return buf.getvalue()
    except Exception:
        return None

def _parsear_texto_factura_pdf(texto, resultado):
    """Extrae campos clave desde el texto de una Factura Electrónica PDF colombiana."""
    if not texto or not texto.strip():
        return resultado

    # 1. CUFE y URL DIAN (documentkey)
    m_cufe = re.search(r"CUFE\s*[:\-]?\s*([a-fA-F0-9\s]{64,110})", texto, re.IGNORECASE)
    if m_cufe:
        cand = re.sub(r"\s+", "", m_cufe.group(1))
        m_hex = re.match(r"([a-fA-F0-9]{64,96})", cand)
        if m_hex:
            resultado["cufe"] = m_hex.group(1).lower()

    if not resultado["cufe"]:
        m_dk = re.search(r"documentkey\s*=\s*([a-fA-F0-9\s]{64,110})", texto, re.IGNORECASE)
        if m_dk:
            cand = re.sub(r"\s+", "", m_dk.group(1))
            m_hex = re.match(r"([a-fA-F0-9]{64,96})", cand)
            if m_hex:
                resultado["cufe"] = m_hex.group(1).lower()

    # 2. Número de factura (ignora rangos de resolución tipo 'DEL VIK-1 AL VIK-500000')
    if not resultado["n_factura"]:
        patrones_fac = [
            r"Factura\s+Electr[óo]nica\s+de\s+Venta\s*(?:No\.?|N°|#)?\s*[:\-]?\s*([A-Z]{2,5}[-\s]?\d{3,10})\b",
            r"Factura\s+(?:de\s+Venta|No\.?|N°|#)\s*[:\-]?\s*([A-Z]{2,5}[-\s]?\d{3,10})\b",
            r"\b(VI[DKV][-\s]?\d{4,10})\b",
        ]
        for pat in patrones_fac:
            m_fac = re.search(pat, texto, re.IGNORECASE)
            if m_fac:
                resultado["n_factura"] = normalizar_num_factura(m_fac.group(1))
                break

    # 3. Placa del vehículo
    if not resultado["placa_recibo"]:
        resultado["placa_recibo"] = extraer_placa_de_texto(texto)

    # 4. Fecha de venta / expedición (evita fechas DESDE/HASTA de la resolución DIAN)
    patrones_fecha = [
        r"(?:Venta|Expedici[óo]n|Fecha\s+de\s+(?:emisi[óo]n|expedici[óo]n|factura)|FecFac)\s*[:\-]\s*(\d{4}-\d{2}-\d{2})",
        r"(?:Venta|Expedici[óo]n|Fecha\s+de\s+(?:emisi[óo]n|expedici[óo]n|factura))\s*[:\-]\s*(\d{2})[/\-](\d{2})[/\-](\d{4})",
    ]
    fecha_encontrada = ""
    for pat in patrones_fecha:
        m_f = re.search(pat, texto, re.IGNORECASE)
        if m_f:
            if len(m_f.groups()) == 1:
                fecha_encontrada = m_f.group(1)
            else:
                fecha_encontrada = f"{m_f.group(3)}-{m_f.group(2)}-{m_f.group(1)}"
            break

    # Fallback para pypdf en modo plano donde 'Venta:' y las fechas se apilan en bloques separados
    if not fecha_encontrada:
        m_bloque_f = re.search(
            r"Venta\s*:[\s\S]{0,160}?(\d{4}-\d{2}-\d{2})",
            texto,
            re.IGNORECASE
        )
        if m_bloque_f:
            fecha_encontrada = m_bloque_f.group(1)

    if not fecha_encontrada:
        # Cualquier fecha YYYY-MM-DD que no esté precedida por DESDE:/HASTA:
        for m_all in re.finditer(r"(\d{4}-\d{2}-\d{2})", texto):
            ctx_prev = texto[max(0, m_all.start() - 12):m_all.start()].upper()
            if "DESDE" not in ctx_prev and "HASTA" not in ctx_prev:
                fecha_encontrada = m_all.group(1)
                break

    if fecha_encontrada:
        fec_ok, fec_dud, fec_raw = sanear_fecha_ocr(fecha_encontrada)
        resultado["fecha_recibo"] = fec_ok.strftime("%Y-%m-%d")
        resultado["fecha_dudosa"] = fec_dud
        resultado["fecha_ocr_cruda"] = fec_raw

    # 5. Valor total a pagar
    if resultado["valor"] == 0:
        # Modo horizontal (pypdf layout / pdfplumber): 'Total:  21.000,00'
        m_tot_linea = re.search(
            r"(?<!Sub)(?<!Items\s)\bTotal\s*(?:a\s+pagar|factura|general)?\s*[:]\s*\$?\s*([\d\.]+,\d{2}|[\d,]+\.\d{2}|\d[\d\.,]*)",
            texto,
            re.IGNORECASE
        )
        if m_tot_linea:
            val_cand = limpiar_valor_cop(m_tot_linea.group(1))
            if val_cand >= 100:
                resultado["valor"] = val_cand

    if resultado["valor"] == 0:
        # Fallback para pypdf en modo plano donde Subtotal / IVA / Total están antes de sus montos
        m_bloque_t = re.search(
            r"Subtotal\s*[\r\n]+[\s\S]{0,120}?Total\s*:[\s\S]{0,80}?([\d\.]+,\d{2})\s*[\r\n]+\s*([\d\.]+,\d{2})\s*[\r\n]+\s*([\d\.]+,\d{2})",
            texto,
            re.IGNORECASE
        )
        if m_bloque_t:
            v_sub = limpiar_valor_cop(m_bloque_t.group(1))
            v_iva = limpiar_valor_cop(m_bloque_t.group(2))
            v_tot = limpiar_valor_cop(m_bloque_t.group(3))
            if v_tot >= max(v_sub, v_iva) and v_tot >= 100:
                resultado["valor"] = v_tot

    if resultado["valor"] == 0:
        m_tot_gen = re.search(
            r"\b(?:TOTAL\s+A\s+PAGAR|TOTAL\s+FACTURA|VALOR\s+TOTAL)\s*[:\s]*\$?\s*([\d\.,]+)",
            texto,
            re.IGNORECASE
        )
        if m_tot_gen:
            resultado["valor"] = limpiar_valor_cop(m_tot_gen.group(1))

    return resultado

@st.cache_data(ttl=600, show_spinner=False)
def analizar_recibo_pdf(pdf_bytes):
    """Lee Facturas Electrónicas en PDF (texto nativo, QR incrustado y fallback OCR)."""
    resultado = {
        "n_factura": "",
        "fecha_recibo": hoy_colombia().strftime("%Y-%m-%d"),
        "valor": 0,
        "cufe": "",
        "placa_recibo": "",
        "qr_detectado": False,
        "fecha_dudosa": False,
        "fecha_ocr_cruda": "",
        "calidad_ok": False,
        "es_pdf": True,
        "fuente_lectura": "PDF",
        "dependencia_faltante": False,
    }

    textos_extraidos = []
    algun_lector_ok = False

    # 1. Intentar con pypdf (prioriza extraction_mode="layout" para conservar columnas)
    try:
        import pypdf
        algun_lector_ok = True
        reader = pypdf.PdfReader(io.BytesIO(pdf_bytes))
        for page in reader.pages[:2]:
            try:
                t_lay = page.extract_text(extraction_mode="layout") or ""
                if t_lay.strip():
                    textos_extraidos.append(t_lay)
            except TypeError:
                pass
            t_pln = page.extract_text() or ""
            if t_pln.strip():
                textos_extraidos.append(t_pln)
    except ImportError:
        pass
    except Exception:
        pass

    # 2. Intentar con pdfplumber si no hubo texto o pypdf no está instalado
    if not textos_extraidos:
        try:
            import pdfplumber
            algun_lector_ok = True
            with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
                for page in pdf.pages[:2]:
                    t_pl = page.extract_text() or ""
                    if t_pl.strip():
                        textos_extraidos.append(t_pl)
        except ImportError:
            pass
        except Exception:
            pass

    for txt in textos_extraidos:
        resultado = _parsear_texto_factura_pdf(txt, resultado)
        if resultado["n_factura"] and resultado["valor"] > 0 and resultado["placa_recibo"] and resultado["cufe"]:
            break

    # 3. Renderizar página 1 si pypdfium2 está disponible: decodifica QR y hace OCR si PDF es escaneado
    if (not resultado["cufe"]) or (not resultado["n_factura"]) or (resultado["valor"] == 0) or (not resultado["placa_recibo"]):
        preview_png = renderizar_pdf_preview(pdf_bytes, scale=2.0)
        if preview_png:
            algun_lector_ok = True
            datos_img = analizar_recibo(preview_png)
            if datos_img.get("qr_detectado"):
                resultado["qr_detectado"] = True
            if not resultado["n_factura"] and datos_img.get("n_factura"):
                resultado["n_factura"] = normalizar_num_factura(datos_img["n_factura"])
            if not resultado["cufe"] and datos_img.get("cufe"):
                resultado["cufe"] = datos_img["cufe"]
            if resultado["valor"] == 0 and datos_img.get("valor", 0) > 0:
                resultado["valor"] = datos_img["valor"]
            if not resultado["placa_recibo"] and datos_img.get("placa_recibo"):
                resultado["placa_recibo"] = datos_img["placa_recibo"]
            if datos_img.get("fecha_recibo") and not textos_extraidos:
                resultado["fecha_recibo"] = datos_img["fecha_recibo"]
                resultado["fecha_dudosa"] = bool(datos_img.get("fecha_dudosa", False))
                resultado["fecha_ocr_cruda"] = str(datos_img.get("fecha_ocr_cruda", ""))

    resultado["dependencia_faltante"] = (not algun_lector_ok)

    if resultado["cufe"] and resultado["valor"] > 0 and resultado["n_factura"]:
        resultado["fuente_lectura"] = "PDF + CUFE DIAN"
        resultado["calidad_ok"] = True
    elif resultado["qr_detectado"] and resultado["valor"] > 0:
        resultado["fuente_lectura"] = "PDF + QR DIAN"
        resultado["calidad_ok"] = True
    elif resultado["valor"] >= 1000 and (resultado["placa_recibo"] or resultado["n_factura"]):
        resultado["fuente_lectura"] = "PDF (texto/OCR)"
        resultado["calidad_ok"] = True

    return resultado

def preparar_imagen_para_ocr(image_bytes, max_lado=1600):
    """Corrige rotación EXIF del celular y reduce fotos gigantes para acelerar OCR y QR."""
    pil_img = Image.open(io.BytesIO(image_bytes))
    try:
        pil_img = ImageOps.exif_transpose(pil_img)
    except Exception:
        pass
    pil_img = pil_img.convert("RGB")
    w, h = pil_img.size
    if max(w, h) > max_lado:
        escala = max_lado / float(max(w, h))
        pil_img = pil_img.resize((max(1, int(w * escala)), max(1, int(h * escala))), Image.LANCZOS)
    img_bgr = cv2.cvtColor(np.array(pil_img), cv2.COLOR_RGB2BGR)
    gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)
    return img_bgr, gray

def optimizar_imagen_subida(image_bytes, ext="jpg", mime_type="image/jpeg", max_lado=1800, max_bytes=1_200_000):
    """Endereza fotos con rotación EXIF y comprime capturas muy pesadas (>1.2 MB) para subida rápida."""
    if str(ext).lower() == "pdf":
        return image_bytes, ext, mime_type
    try:
        pil_raw = Image.open(io.BytesIO(image_bytes))
        orient = 1
        try:
            exif = pil_raw.getexif()
            if exif:
                orient = exif.get(274, 1)
        except Exception:
            orient = 1
        w, h = pil_raw.size
        necesita_ajuste = (orient != 1) or (max(w, h) > max_lado) or (len(image_bytes) > max_bytes)
        if not necesita_ajuste:
            return image_bytes, ext, mime_type
        pil_img = ImageOps.exif_transpose(pil_raw).convert("RGB")
        w2, h2 = pil_img.size
        if max(w2, h2) > max_lado:
            escala = max_lado / float(max(w2, h2))
            pil_img = pil_img.resize((max(1, int(w2 * escala)), max(1, int(h2 * escala))), Image.LANCZOS)
        buf = io.BytesIO()
        pil_img.save(buf, format="JPEG", quality=84, optimize=True)
        out_bytes = buf.getvalue()
        if orient != 1 or max(w, h) > max_lado or len(out_bytes) < len(image_bytes):
            return out_bytes, "jpg", "image/jpeg"
        return image_bytes, ext, mime_type
    except Exception:
        return image_bytes, ext, mime_type

def _extraer_num_factura_ocr(texto):
    """Detecta prefijos de factura de parqueaderos (VIA, VIK, VID, VIV, FV, FE, FAC) ignorando rangos."""
    if not texto or not texto.strip():
        return ""
    patrones_fac = [
        r"Factura\s+Electr[óo]nica\s+de\s+Venta\s*(?:No\.?|N°|#)?\s*[:\-\n\r\s]{0,12}([A-Z]{2,5}[-\s]?\d{3,10})\b",
        r"Factura\s+(?:de\s+Venta|No\.?|N°|#)\s*[:\-\s]*([A-Z]{2,5}[-\s]?\d{3,10})\b",
        r"\b(VI[ADKV][-\s]?\d{3,10})\b",
        r"\b((?:FV|FE|FAC)[-\s]?\d{3,10})\b",
    ]
    for pat in patrones_fac:
        for m in re.finditer(pat, texto, re.IGNORECASE):
            ctx_prev = texto[max(0, m.start() - 10):m.start()].upper()
            if "DEL " in ctx_prev or " AL " in ctx_prev:
                continue
            cand = normalizar_num_factura(m.group(1))
            if len(cand) >= 4:
                return cand
    return ""

def _extraer_valor_total_ocr(texto):
    """Extrae el valor total de tirillas térmicas tolerando pequeños errores de OCR."""
    if not texto or not texto.strip():
        return 0
    patrones = [
        r"(?:TOTAL\s+A\s+PAGAR|TOTAL\s+FACTURA|VALOR\s+TOTAL|V\.\s*TOTAL)\s*[:\.\-=;\s]*\$?\s*([\d\.,]+)",
        r"(?<!SUB)(?<!SUB\s)\bT[O0]TA[L1]\s*[:\.\-=;\s]*\$?\s*([\d\.,]+)",
    ]
    for pat in patrones:
        for m in re.finditer(pat, texto, re.IGNORECASE):
            val = limpiar_valor_cop(m.group(1))
            if 500 <= val <= 2_000_000:
                return val
    # Respaldo para tirillas tipo Viva cuando la línea inferior TOTAL está descolorida
    m_rec = re.search(r"Valor\s+Recibido\s*[:\.\s]*\$?\s*([\d\.,]+)", texto, re.IGNORECASE)
    m_cam = re.search(r"Valor\s+Cambio\s*[:\.\s]*\$?\s*([\d\.,]+)", texto, re.IGNORECASE)
    if m_rec:
        v_rec = limpiar_valor_cop(m_rec.group(1))
        v_cam = limpiar_valor_cop(m_cam.group(1)) if m_cam else 0
        if 500 <= v_rec <= 2_000_000 and v_cam == 0:
            return v_rec
    return 0

def _decodificar_qr_multi(gray):
    """Intenta leer QR en múltiples variantes de contraste y en recorte inferior ampliado."""
    h, w = gray.shape
    clahe = cv2.createCLAHE(clipLimit=2.5, tileGridSize=(8, 8))
    gray_clahe = clahe.apply(gray)
    variantes = [
        gray,
        cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[1],
        cv2.adaptiveThreshold(gray_clahe, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 11),
    ]
    # Recorte inferior (donde la mayoría de tirillas térmicas DIAN imprimen el QR)
    zona_inf = gray[int(h * 0.55):, :]
    if zona_inf.size > 0 and min(zona_inf.shape[:2]) > 60:
        zona_zoom = cv2.resize(zona_inf, None, fx=1.7, fy=1.7, interpolation=cv2.INTER_CUBIC) if max(zona_inf.shape[:2]) < 1400 else zona_inf
        variantes.append(zona_zoom)
        variantes.append(cv2.threshold(clahe.apply(zona_zoom), 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[1])

    primer_qr = ""
    for var in variantes:
        try:
            qrs = decode_qr(var)
        except Exception:
            qrs = []
        if not qrs:
            continue
        for q in sorted(qrs, key=lambda item: len(item.data), reverse=True):
            txt = q.data.decode("utf-8", errors="ignore")
            if not primer_qr:
                primer_qr = txt
            if re.search(r"(NUMFAC|VALTOLFAC|CUFE|DOCUMENTKEY|DIAN\.GOV\.CO|NITFAC)", txt.upper()):
                return txt
    return primer_qr

@st.cache_data(ttl=600, show_spinner=False)
def analizar_recibo(image_bytes):
    _, gray = preparar_imagen_para_ocr(image_bytes, max_lado=1600)

    resultado = {
        "n_factura": "",
        "fecha_recibo": hoy_colombia().strftime("%Y-%m-%d"),
        "valor": 0,
        "cufe": "",
        "placa_recibo": "",
        "qr_detectado": False,
        "es_transferencia_detectada": False,
        "fecha_dudosa": False,
        "fecha_ocr_cruda": "",
        "foto_borrosa_aviso": False,
        "nitidez": 0.0,
        "calidad_ok": False
    }

    qr_texto = _decodificar_qr_multi(gray)
    texto = pytesseract.image_to_string(gray, lang="spa+eng", config="--psm 4")
    txt_up = texto.upper()
    qr_up = qr_texto.upper()
    es_qr_dian = bool(
        qr_texto and re.search(r"(NUMFAC|VALTOLFAC|CUFE|DOCUMENTKEY|DIAN\.GOV\.CO|NITFAC)", qr_up)
    )
    parece_transferencia = bool(
        any(k in txt_up for k in [
            "ENVIO REALIZADO", "ENVÍO REALIZADO", "ENVIO A BANCO", "ENVÍO A BANCO",
            "ESCANEA ESTE QR CON NEQUI", "COMPROBANTE DE PAGO", "TRANSFERENCIA EXITOSA",
            "TRANSFERISTE", "LLAVE BRE-B"
        ])
        or ("NEQUI" in qr_up)
    )
    if parece_transferencia and not es_qr_dian:
        resultado["es_transferencia_detectada"] = True

    if es_qr_dian:
        resultado["qr_detectado"] = True
        m_fac = re.search(r"NumFac[:=]\s*([A-Z0-9\-]+)", qr_texto, re.IGNORECASE)
        m_fec = re.search(r"FecFac[:=]\s*(\d{4}-\d{2}-\d{2})", qr_texto, re.IGNORECASE)
        m_val = re.search(r"ValTolFac[:=]\s*([\d\.]+)", qr_texto, re.IGNORECASE)
        m_cufe = re.search(r"(?:CUFE|documentkey)[:=]\s*([a-fA-F0-9]{40,})", qr_texto, re.IGNORECASE)

        if m_fac: resultado["n_factura"] = normalizar_num_factura(m_fac.group(1).strip())
        if m_fec:
            fec_qr, dud_qr, raw_qr = sanear_fecha_ocr(m_fec.group(1).strip())
            resultado["fecha_recibo"] = fec_qr.strftime("%Y-%m-%d")
            resultado["fecha_dudosa"] = dud_qr
            resultado["fecha_ocr_cruda"] = raw_qr
        if m_val: resultado["valor"] = int(float(m_val.group(1)))
        if m_cufe: resultado["cufe"] = m_cufe.group(1).strip()

    resultado["placa_recibo"] = extraer_placa_de_texto(texto)
    if not resultado["n_factura"]:
        resultado["n_factura"] = _extraer_num_factura_ocr(texto)
    if not resultado["qr_detectado"]:
        fec_ocr_s, dud_ocr, raw_ocr = extraer_fecha_recibo_texto(texto)
        resultado["fecha_recibo"] = fec_ocr_s
        resultado["fecha_dudosa"] = dud_ocr
        resultado["fecha_ocr_cruda"] = raw_ocr
    if resultado["valor"] == 0:
        resultado["valor"] = _extraer_valor_total_ocr(texto)

    # Segunda pasada con contraste CLAHE + enfoque suave solo si falta algún dato clave
    if resultado["valor"] == 0 or not resultado["n_factura"] or not resultado["placa_recibo"]:
        clahe = cv2.createCLAHE(clipLimit=2.2, tileGridSize=(8, 8))
        gray_enh = clahe.apply(gray)
        gray_sharp = cv2.addWeighted(gray_enh, 1.35, cv2.GaussianBlur(gray_enh, (0, 0), 1.4), -0.35, 0)
        texto_enh = pytesseract.image_to_string(gray_sharp, lang="spa+eng", config="--psm 6")
        if not resultado["placa_recibo"]:
            resultado["placa_recibo"] = extraer_placa_de_texto(texto_enh)
        if not resultado["n_factura"]:
            resultado["n_factura"] = _extraer_num_factura_ocr(texto_enh)
        if resultado["valor"] == 0:
            resultado["valor"] = _extraer_valor_total_ocr(texto_enh)
        if not resultado["qr_detectado"] and (resultado["fecha_dudosa"] or resultado["fecha_recibo"] == hoy_colombia().strftime("%Y-%m-%d")):
            fec2, dud2, raw2 = extraer_fecha_recibo_texto(texto_enh)
            if not dud2 and fec2 != hoy_colombia().strftime("%Y-%m-%d"):
                resultado["fecha_recibo"] = fec2
                resultado["fecha_dudosa"] = False
                resultado["fecha_ocr_cruda"] = ""
        texto = texto + "\n" + texto_enh

    # Zoom dedicado en franja media si aún no se detecta la placa
    if not resultado["placa_recibo"]:
        h, w = gray.shape
        zona_media = gray[int(h * 0.30):int(h * 0.72), :]
        if zona_media.size > 0:
            escala_z = 1.8 if max(zona_media.shape[:2]) < 1400 else 1.2
            zona_zoom = cv2.resize(zona_media, None, fx=escala_z, fy=escala_z, interpolation=cv2.INTER_CUBIC)
            clahe_z = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
            texto_zona = pytesseract.image_to_string(clahe_z.apply(zona_zoom), lang="spa+eng", config="--psm 6")
            resultado["placa_recibo"] = extraer_placa_de_texto(texto_zona)

    if not resultado["cufe"]:
        m_cufe_txt = re.search(r"\b([a-f0-9]{64,96})\b", texto.replace("\n", "").replace(" ", ""))
        if m_cufe_txt:
            resultado["cufe"] = m_cufe_txt.group(1)

    try:
        nitidez = float(cv2.Laplacian(gray, cv2.CV_64F).var())
        resultado["nitidez"] = round(nitidez, 1)
        resultado["foto_borrosa_aviso"] = bool(nitidez < 50.0 and not resultado["qr_detectado"])
    except Exception:
        pass

    if resultado["qr_detectado"] or (resultado["valor"] >= 500 and (resultado["placa_recibo"] or resultado["n_factura"])):
        resultado["calidad_ok"] = True

    return resultado

def _parsear_texto_transferencia(texto):
    """Extrae monto, referencia, fecha, canal, destinatario y cuentas/llaves/celulares."""
    res = {
        "valor": 0,
        "referencia": "",
        "fecha": hoy_colombia().strftime("%Y-%m-%d"),
        "canal": "Transferencia",
        "celular_detectado": "",
        "destinatario_texto": "",
        "cuentas_prioritarias": [],
        "cuentas_todas": [],
        "fecha_dudosa": False,
        "fecha_ocr_cruda": "",
    }
    if not texto or not texto.strip():
        return res

    t_up = texto.upper()
    if "BRE-B" in t_up:
        res["canal"] = "Bre-B"
    elif "ENVÍO A BANCO" in t_up or "ENVIO A BANCO" in t_up:
        res["canal"] = "Nequi (Envío a banco)"
    elif "NEQUI" in t_up and ("ENVÍO REALIZADO" in t_up or "ENVIO REALIZADO" in t_up or "NÚMERO NEQUI" in t_up or "NUMERO NEQUI" in t_up):
        res["canal"] = "Nequi"
    elif "DAVIPLATA" in t_up:
        res["canal"] = "Daviplata"
    elif "TRANSFERISTE" in t_up:
        res["canal"] = "Bancolombia (Historial)"
    elif "TRANSFERENCIA EXITOSA" in t_up:
        res["canal"] = "Bancolombia"

    patrones_valor = [
        r"Valor\s+de\s+la\s+transferencia\s*[\n\r\s]*\$?\s*([\d\.,]+)",
        r"Valor\s+enviado\s*[\n\r\s]*\$?\s*([\d\.,]+)",
        r"Cu[áa]nto\??\s*[\n\r\s]*\$?\s*([\d\.,]+)",
        r"Transferiste\s*[\n\r\s]*[\-\$\s]*([\d\.,]+)",
        r"\$\s*([\d]{1,3}(?:\.\d{3})+(?:,\d{2})?)"
    ]
    for pat in patrones_valor:
        m = re.search(pat, texto, re.IGNORECASE)
        if m:
            val = limpiar_valor_cop(m.group(1))
            if val >= 1000:
                res["valor"] = val
                break

    m_ref = re.search(r"(?:Comprobante\s*No\.?|N[úu]mero\s+de\s+comprobante|Referencia)\s*[:\.\n\r\s]*([A-Z0-9]{5,20})", texto, re.IGNORECASE)
    if m_ref:
        res["referencia"] = m_ref.group(1).strip()

    m_f_larga = re.search(r"(\d{1,2})\s+de\s+([a-zA-Z]+)\s+de\s+(\d{4})", texto, re.IGNORECASE)
    m_f_corta = re.search(r"(\d{1,2})\s+([a-zA-Z]{3})\s+(\d{4})", texto, re.IGNORECASE)
    m_f_iso = re.search(r"(\d{4})[/\-](\d{2})[/\-](\d{2})", texto)
    m_f_dmy = re.search(r"\b(\d{2})/(\d{2})/(\d{4})\b", texto)
    fecha_tr_cand = ""
    if m_f_larga and m_f_larga.group(2).upper() in MESES_ES:
        fecha_tr_cand = f"{m_f_larga.group(3)}-{MESES_ES[m_f_larga.group(2).upper()]}-{int(m_f_larga.group(1)):02d}"
    elif m_f_corta and m_f_corta.group(2).upper() in MESES_ES:
        fecha_tr_cand = f"{m_f_corta.group(3)}-{MESES_ES[m_f_corta.group(2).upper()]}-{int(m_f_corta.group(1)):02d}"
    elif m_f_iso:
        fecha_tr_cand = f"{m_f_iso.group(1)}-{m_f_iso.group(2)}-{m_f_iso.group(3)}"
    elif m_f_dmy:
        fecha_tr_cand = f"{m_f_dmy.group(3)}-{m_f_dmy.group(2)}-{m_f_dmy.group(1)}"
    if fecha_tr_cand:
        fec_tr_ok, dud_tr, raw_tr = sanear_fecha_ocr(fecha_tr_cand)
        res["fecha"] = fec_tr_ok.strftime("%Y-%m-%d")
        res["fecha_dudosa"] = dud_tr
        res["fecha_ocr_cruda"] = raw_tr

    m_dest = re.search(r"(?:^|\n)\s*(?:Para|Destinatario)\s*[:\n\r\s]+([^\n\r]{2,55})", texto, re.IGNORECASE)
    if m_dest:
        res["destinatario_texto"] = re.sub(r"\s+", " ", m_dest.group(1)).strip()

    # Excluir tokens que correspondan a la referencia o al monto extraído para evitar falsos positivos
    exclusiones = set()
    if res["referencia"]:
        ref_dig = re.sub(r"\D", "", res["referencia"])
        exclusiones.add(res["referencia"].upper())
        if ref_dig:
            exclusiones.add(ref_dig)
            exclusiones.add(ref_dig.lstrip("0"))
    if res["valor"] > 0:
        exclusiones.add(str(res["valor"]))
        exclusiones.add(str(res["valor"]) + "00")

    def _limpiar_candidatos(fragmento):
        encontrados = []
        for m_arr in re.finditer(r"@[A-Za-z0-9._-]{3,30}", fragmento):
            tk = m_arr.group(0).upper()
            if tk not in encontrados:
                encontrados.append(tk)
        # Bancolombia XXX-XXXXXX-XX / Nequi 3XX XXX XXXX / cuentas 7-16 dígitos
        for m_num in re.finditer(r"(?<!\d)(\d[\d\s\-]{5,22}\d)(?!\d)", fragmento):
            raw_s = m_num.group(1).strip()
            # Evitar fechas tipo 2026-12-25 o 25-12-2026
            if re.match(r"^\d{4}[\-/]\d{2}[\-/]\d{2}$", raw_s) or re.match(r"^\d{2}[\-/]\d{2}[\-/]\d{4}$", raw_s):
                continue
            dig = re.sub(r"\D", "", raw_s)
            if 7 <= len(dig) <= 16 and dig not in exclusiones and dig.lstrip("0") not in exclusiones:
                if dig not in encontrados:
                    encontrados.append(dig)
        for m_alf in re.finditer(r"\b([A-Za-z0-9]{6,20})\b", fragmento):
            cand = m_alf.group(1).upper()
            if cand in exclusiones or cand in _PALABRAS_RUIDO_CUENTA:
                continue
            if re.search(r"[A-Z]", cand) and re.search(r"\d", cand):
                if cand not in encontrados:
                    encontrados.append(cand)
        return encontrados

    # 1. Tokens prioritarios cerca de etiquetas de destino (Nequi, Cuenta destino, Llave, Para)
    pat_destino = re.compile(
        r"(?:N[úu]mero\s+Nequi|Cuenta\s+(?:destino|de\s+ahorros|corriente)?|Producto\s+destino|"
        r"N[úu]mero\s+de\s+cuenta|Llave|A\s+la\s+cuenta|Daviplata\s+destino|Destino)\s*[:\.\n\r\s]{0,12}([^\n\r]{5,45})",
        re.IGNORECASE
    )
    prio = []
    for m_d in pat_destino.finditer(texto):
        for tk in _limpiar_candidatos(m_d.group(1)):
            if tk not in prio:
                prio.append(tk)

    # 2. Todos los candidatos del comprobante
    todas = list(prio)
    for tk in _limpiar_candidatos(texto):
        if tk not in todas:
            todas.append(tk)

    res["cuentas_prioritarias"] = prio
    res["cuentas_todas"] = todas

    m_cel = re.search(r"\b(3\d{2}[\s\-]?\d{3}[\s\-]?\d{4})\b", texto)
    if m_cel:
        res["celular_detectado"] = re.sub(r"\D", "", m_cel.group(1))
    else:
        for tk in prio + todas:
            dig = re.sub(r"\D", "", tk)
            if len(dig) == 10 and dig.startswith("3"):
                res["celular_detectado"] = dig
                break

    return res

@st.cache_data(ttl=600, show_spinner=False)
def analizar_comprobante_transferencia(image_bytes):
    _, gray = preparar_imagen_para_ocr(image_bytes, max_lado=1600)
    texto = pytesseract.image_to_string(gray, lang="spa+eng", config="--psm 6")
    return _parsear_texto_transferencia(texto)

@st.cache_data(ttl=600, show_spinner=False)
def analizar_comprobante_transferencia_pdf(pdf_bytes):
    """Extrae datos y cuenta/llave destino desde comprobantes de transferencia en PDF."""
    textos = []
    try:
        import pypdf
        reader = pypdf.PdfReader(io.BytesIO(pdf_bytes))
        for page in reader.pages[:2]:
            try:
                t_lay = page.extract_text(extraction_mode="layout") or ""
                if t_lay.strip():
                    textos.append(t_lay)
            except TypeError:
                pass
            t_pln = page.extract_text() or ""
            if t_pln.strip():
                textos.append(t_pln)
    except Exception:
        pass
    if not textos:
        try:
            import pdfplumber
            with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
                for page in pdf.pages[:2]:
                    t_pl = page.extract_text() or ""
                    if t_pl.strip():
                        textos.append(t_pl)
        except Exception:
            pass
    if textos:
        res = _parsear_texto_transferencia("\n".join(textos))
        res["canal"] = f"{res['canal']} (PDF)" if "PDF" not in res["canal"] else res["canal"]
        return res
    prev = renderizar_pdf_preview(pdf_bytes, scale=2.0)
    if prev:
        res = analizar_comprobante_transferencia(prev)
        res["canal"] = f"{res['canal']} (PDF)" if "PDF" not in res["canal"] else res["canal"]
        return res
    return _parsear_texto_transferencia("")

# ==============================================================================
# CÁLCULO DINÁMICO DE LIQUIDACIÓN QUINCENAL Y KPIs
# ==============================================================================
def obtener_quincenas_disponibles(df_rec, df_con, df_saldos, df_caja=None):
    qs = {obtener_quincena(hoy_colombia())}
    fuentes = [(df_rec, "QUINCENA"), (df_con, "QUINCENA"), (df_saldos, "QUINCENA_ACTUAL")]
    if df_caja is not None:
        fuentes.append((df_caja, "QUINCENA"))
    for df, col in fuentes:
        if df is not None and not df.empty and col in df.columns:
            qs.update(x.strip() for x in df[col].astype(str) if x.strip())
    return sorted(list(qs), reverse=True)

def calcular_resumen_caja(quincena_sel, df_caja, df_con):
    """Calcula el saldo GLOBAL de la Caja / Fondo de Parqueaderos (todas las flotas).

    El arrastre entre quincenas inicia únicamente desde la primera quincena que tenga
    movimientos registrados en CAJA_MOVIMIENTOS para no distorsionar con históricos previos.
    """
    ing_q = 0
    arrastre_caja_ant = 0
    consig_q = 0
    reint_q = 0
    arrastre_consig_ant = 0
    arrastre_reint_ant = 0
    q_inicio = ""
    tiene_caja_global = False
    df_caja_q = pd.DataFrame()

    if df_caja is not None and not df_caja.empty and "QUINCENA" in df_caja.columns and "MONTO" in df_caja.columns:
        qs_validas = sorted({str(x).strip() for x in df_caja["QUINCENA"].tolist() if str(x).strip()})
        if qs_validas:
            tiene_caja_global = True
            q_inicio = qs_validas[0]
            df_caja_q = df_caja[df_caja["QUINCENA"].astype(str).str.strip() == quincena_sel].copy()
            for _, rc in df_caja.iterrows():
                qc = str(rc.get("QUINCENA", "")).strip()
                mc = a_numero(rc.get("MONTO", 0))
                if not qc:
                    continue
                if qc == quincena_sel:
                    ing_q += mc
                elif qc >= q_inicio and qc < quincena_sel:
                    arrastre_caja_ant += mc

    if df_con is not None and not df_con.empty and "QUINCENA" in df_con.columns:
        for _, r in df_con.iterrows():
            qc = str(r.get("QUINCENA", "")).strip()
            if not qc:
                continue
            vc = a_numero(r.get("VALOR_CONSIGNADO", 0))
            es_r = es_movimiento_reintegro(r)
            if qc == quincena_sel:
                if es_r:
                    reint_q += abs(vc)
                else:
                    consig_q += vc
            elif tiene_caja_global and q_inicio and qc >= q_inicio and qc < quincena_sel:
                if es_r:
                    arrastre_reint_ant += abs(vc)
                else:
                    arrastre_consig_ant += vc

    arrastre_neto_ant = (arrastre_caja_ant - arrastre_consig_ant + arrastre_reint_ant) if (tiene_caja_global and quincena_sel > q_inicio) else 0
    disponible_total = arrastre_neto_ant + ing_q
    salidas_netas_q = consig_q - reint_q
    saldo_quincena = ing_q - salidas_netas_q
    saldo_actual = disponible_total - salidas_netas_q
    pct_usado = (salidas_netas_q / disponible_total * 100.0) if disponible_total > 0 else 0.0

    return {
        "quincena": quincena_sel,
        "q_inicio": q_inicio,
        "tiene_caja_global": tiene_caja_global,
        "tiene_mov_en_q": not df_caja_q.empty,
        "antes_de_inicio": bool(tiene_caja_global and quincena_sel < q_inicio),
        "arrastre_ant": arrastre_neto_ant,
        "ingresos_q": ing_q,
        "disponible_total": disponible_total,
        "consignado_q": consig_q,
        "reintegros_q": reint_q,
        "salidas_netas_q": salidas_netas_q,
        "saldo_quincena": saldo_quincena,
        "saldo_actual": saldo_actual,
        "pct_usado": pct_usado,
        "df_caja_q": df_caja_q,
    }

def calcular_liquidacion_dinamica(quincena_sel, df_users, df_rec, df_con, df_saldos):
    """Liquida estrictamente por USUARIO único (sin duplicar cuando dos personas comparten placa)."""
    idx_u = construir_indice_usuarios(df_users)
    mens_todos = idx_u["mens_todos"]

    consig_por_usr = {}
    reint_por_usr = {}
    if not df_con.empty and "QUINCENA" in df_con.columns:
        df_c_q = df_con[df_con["QUINCENA"].astype(str).str.strip() == quincena_sel]
        for _, r in df_c_q.iterrows():
            owner = resolver_owner_movimiento(
                r, idx_u, col_usr="USUARIO", col_nom="MENSAJERO", col_pla="PLACA",
                permitir_principal_compartida=False
            )
            if owner:
                val_c = a_numero(r.get("VALOR_CONSIGNADO", 0))
                if es_movimiento_reintegro(r):
                    reint_por_usr[owner] = reint_por_usr.get(owner, 0) + abs(val_c)
                else:
                    consig_por_usr[owner] = consig_por_usr.get(owner, 0) + val_c

    gasto_por_usr = {}
    if not df_rec.empty and "QUINCENA" in df_rec.columns:
        df_r_q = df_rec[
            (df_rec["QUINCENA"].astype(str).str.strip() == quincena_sel) &
            (df_rec["ESTADO_AUDITORIA"].astype(str).str.upper().str.strip() == "APROBADO")
        ]
        for _, r in df_r_q.iterrows():
            owner = resolver_owner_movimiento(
                r, idx_u, col_usr="USUARIO", col_nom="MENSAJERO", col_pla="PLACA_ASIGNADA",
                permitir_principal_compartida=False
            )
            if owner:
                gasto_por_usr[owner] = gasto_por_usr.get(owner, 0) + a_numero(r.get("VALOR", 0))

    fav_por_usr = {}
    neg_por_usr = {}
    if not df_saldos.empty and "QUINCENA_ACTUAL" in df_saldos.columns:
        df_s_q = df_saldos[df_saldos["QUINCENA_ACTUAL"].astype(str).str.strip() == quincena_sel]
        for _, r in df_s_q.iterrows():
            owner = resolver_owner_movimiento(
                r, idx_u, col_usr="USUARIO", col_nom="MENSAJERO", col_pla="PLACA",
                permitir_principal_compartida=True
            )
            if owner:
                fav_por_usr[owner] = fav_por_usr.get(owner, 0) + a_numero(r.get("SALDO_A_FAVOR_ANT", 0))
                neg_por_usr[owner] = neg_por_usr.get(owner, 0) + a_numero(r.get("SALDO_NEGATIVO_ANT", 0))

    filas = []
    for _, m in mens_todos.iterrows():
        usr = str(m["USUARIO"]).upper().strip()
        placa = str(m["PLACA_ASIGNADA"]).upper().strip()
        nombre = str(m["NOMBRE_COMPLETO"]).strip()
        tipo = str(m["TIPO_VEHICULO"]).strip()
        est_usr = str(m.get("ESTADO", "ACTIVO")).upper().strip()

        consig = consig_por_usr.get(usr, 0)
        reintegro = reint_por_usr.get(usr, 0)
        gasto = gasto_por_usr.get(usr, 0)
        fav_ant = fav_por_usr.get(usr, 0)
        neg_ant = neg_por_usr.get(usr, 0)

        # Incluir usuarios INACTIVO únicamente en quincenas donde tuvieron movimientos o saldos
        tiene_mov = (consig != 0) or (reintegro != 0) or (gasto != 0) or (fav_ant != 0) or (neg_ant != 0)
        if est_usr != "ACTIVO" and not tiene_mov:
            continue

        base_recibida = consig + fav_ant
        disponible = base_recibida - reintegro
        pend_legalizar = max(0, disponible - gasto)
        pct_legalizado = ((gasto + reintegro) / base_recibida * 100) if base_recibida > 0 else 0.0
        neto = disponible - gasto - neg_ant
        estado = "SALDO A FAVOR" if neto > 0 else ("SALDO EN CONTRA (PAGAR)" if neto < 0 else "A PAZ Y SALVO")

        filas.append({
            "USUARIO": usr,
            "MENSAJERO": nombre,
            "PLACA": placa,
            "FLOTA": tipo,
            "ESTADO_USUARIO": est_usr,
            "CONSIGNADO": consig,
            "REINTEGROS": reintegro,
            "PARQUEADERO": gasto,
            "PEND_LEGALIZAR": pend_legalizar,
            "%_LEGALIZADO": pct_legalizado,
            "SALDO_FAV_ANT": fav_ant,
            "DISPONIBLE": disponible,
            "SALDO_NEG_ANT": neg_ant,
            "SALDO_FINAL": neto,
            "ESTADO": estado
        })
    return pd.DataFrame(filas)

# ==============================================================================
# DIÁLOGOS DE CONFIRMACIÓN Y CANDADO ANTI-DOBLE CLIC
# ==============================================================================
@st.dialog("Confirmar Registro de Recibo")
def dialogo_confirmar_recibo(info, img_bytes, user, mensajero_destino=None, es_carga_admin=False):
    titular = mensajero_destino if (es_carga_admin and mensajero_destino) else user
    ext = str(info.get("ext", "jpg")).lower().lstrip(".") or "jpg"
    mime_type = str(info.get("mime_type", "image/jpeg"))

    st.write("Verifica que los datos estén correctos antes de enviar:")
    detalle_md = ""
    if es_carga_admin:
        detalle_md += (
            f"- **Mensajero titular:** {titular['NOMBRE_COMPLETO']} (`{titular['USUARIO']}`)\n"
            f"- **Registrado por:** {user['NOMBRE_COMPLETO']} (Carga manual ADMIN)\n"
        )
        if info.get("motivo_carga"):
            detalle_md += f"- **Motivo contingencia:** {info['motivo_carga']}\n"

    detalle_md += (
        f"- **Fecha:** {info['fecha_recibo'].strftime('%Y-%m-%d')}\n"
        f"- **Factura / Recibo:** `{info['fac_limpia']}`\n"
        f"- **Placa asignada:** `{info['placa_asig']}` | **Placa leída:** `{info['placa_leida']}`\n"
        f"- **Valor:** **${info['valor']:,.0f}**\n"
        f"- **Validación DIAN:** `{'QR DIAN' if info['qr_detectado'] else ('CUFE PDF' if info.get('cufe_limpio') else 'NO (manual/OCR)')}`\n"
        f"- **Estado auditoría:** `{info['estado_aud']}`"
    )
    st.markdown(detalle_md)

    if info["motivos_rev"]:
        st.warning("⚠️ **Observación de validación:** " + ", ".join(info["motivos_rev"]))

    c1, c2 = st.columns(2)
    if c2.button("❌ Cancelar", use_container_width=True, disabled=st.session_state.procesando_recibo):
        st.rerun()

    if c1.button(
        "✅ Sí, Registrar Recibo" if es_carga_admin else "✅ Sí, Enviar Recibo",
        type="primary",
        use_container_width=True,
        disabled=st.session_state.procesando_recibo
    ):
        st.session_state.procesando_recibo = True
        try:
            with st.spinner("Validando duplicados y guardando..."):
                df_rec = cargar_hoja_sin_cache("REGISTRO_RECIBOS", mostrar_error=False, reintentos=2)
                cufe_limpio = info["cufe_limpio"]
                fac_limpia = info["fac_limpia"]

                dup_cufe = (
                    (cufe_limpio != "") and
                    (not df_rec.empty) and
                    ("CUFE" in df_rec.columns) and
                    (cufe_limpio in df_rec["CUFE"].astype(str).str.strip().values)
                )
                fac_norm = normalizar_num_factura(fac_limpia)
                dup_fac = (
                    (not df_rec.empty) and
                    ("N_FACTURA" in df_rec.columns) and
                    (fac_norm in df_rec["N_FACTURA"].apply(normalizar_num_factura).values)
                )

                if dup_cufe or dup_fac:
                    evento_dup = "INTENTO_DUPLICADO_MANUAL" if es_carga_admin else "INTENTO_DUPLICADO"
                    registrar_log(
                        user["USUARIO"],
                        user["ROL"],
                        evento_dup,
                        f"Factura duplicada bloqueada: {fac_limpia} (Titular: {titular['NOMBRE_COMPLETO']})"
                    )
                    st.error(f"DUPLICADO DETECTADO: La factura {fac_limpia} ya fue registrada anteriormente.")
                    st.session_state.procesando_recibo = False
                    return

                id_reg = str(uuid.uuid4())[:8].upper()
                nombre_archivo = f"{info['fecha_recibo'].strftime('%Y%m%d')}_{info['placa_asig']}_{fac_limpia}_{info['valor']}.{ext}"
                id_archivo_drive = subir_soporte_drive(img_bytes, nombre_archivo, tipo="recibo", mime_type=mime_type)

                nueva_fila = [
                    id_reg,
                    ahora_colombia().strftime("%Y-%m-%d %H:%M:%S"),
                    info["fecha_recibo"].strftime("%Y-%m-%d"),
                    obtener_quincena(info["fecha_recibo"]),
                    str(titular["USUARIO"]).strip().upper(),
                    str(titular["NOMBRE_COMPLETO"]).strip(),
                    info["placa_asig"],
                    info["placa_leida"],
                    fac_limpia,
                    int(info["valor"]),
                    cufe_limpio,
                    id_archivo_drive,
                    info["estado_aud"],
                    info["obs"],
                    "PENDIENTE",
                    ""
                ]
                agregar_fila_sheet("REGISTRO_RECIBOS", nueva_fila)

                # Tareas secundarias en paralelo (no hacen esperar al usuario)
                if es_carga_admin:
                    evento_log = "CARGA_RECIBO_MANUAL_ADMIN"
                    detalle_log = (
                        f"ID {id_reg} | Mensajero: {titular['NOMBRE_COMPLETO']} ({titular['USUARIO']}) | "
                        f"Factura {fac_limpia} | Placa {info['placa_leida']} | ${info['valor']:,} | "
                        f"Estado: {info['estado_aud']} | Motivo: {info.get('motivo_carga', 'N/A')}"
                    )
                else:
                    evento_log = "CARGA_RECIBO"
                    detalle_log = f"ID {id_reg} | Factura {fac_limpia} | Placa {info['placa_leida']} | ${info['valor']:,}"

                registrar_log(user["USUARIO"], user["ROL"], evento_log, detalle_log, async_bg=True)

                etiqueta_origen = f"\n🛠️ <b>Carga manual por:</b> {user['NOMBRE_COMPLETO']}" if es_carga_admin else ""
                motivo_tg = f"\n📌 <b>Motivo:</b> {info.get('motivo_carga', '')}" if (es_carga_admin and info.get("motivo_carga")) else ""

                if info["estado_aud"] == "REVISION MANUAL":
                    motivos_txt = " • ".join(info["motivos_rev"]) if info["motivos_rev"] else "Validación requerida"
                    msg_tg = (
                        f"<b>🚨⚠️ ALERTA: RECIBO EN REVISIÓN MANUAL ⚠️🚨</b>\n\n"
                        f"<b>Motivo:</b> {motivos_txt}\n"
                        f"👤 <b>Mensajero:</b> {titular['NOMBRE_COMPLETO']}\n"
                        f"🏍️ <b>Placa asignada:</b> {info['placa_asig']}\n"
                        f"🔎 <b>Placa leída:</b> {info['placa_leida']}\n"
                        f"🧾 <b>Factura:</b> {fac_limpia}\n"
                        f"💰 <b>Valor:</b> ${info['valor']:,.0f}"
                        f"{etiqueta_origen}{motivo_tg}\n\n"
                        f"🔗 <a href='https://registropagoparqueaderosergem-7ekcgiqo94da3vmybqgmjp.streamlit.app/'>Revisar en Panel SERGEM</a>"
                    )
                else:
                    msg_tg = (
                        f"<b>📥 Nuevo Recibo de Parqueadero{' (Carga Manual)' if es_carga_admin else ''}</b>\n\n"
                        f"👤 <b>Mensajero:</b> {titular['NOMBRE_COMPLETO']}\n"
                        f"🏍️ <b>Placa:</b> {info['placa_asig']} (Leída: {info['placa_leida']})\n"
                        f"🧾 <b>Factura:</b> {fac_limpia}\n"
                        f"💰 <b>Valor:</b> ${info['valor']:,.0f}\n"
                        f"✅ <b>Auditoría:</b> APROBADO"
                        f"{etiqueta_origen}{motivo_tg}\n\n"
                        f"🔗 <a href='https://registropagoparqueaderosergem-7ekcgiqo94da3vmybqgmjp.streamlit.app/'>Abrir Panel SERGEM</a>"
                    )
                enviar_alerta_telegram(msg_tg, async_bg=True)

                if info["estado_aud"] == "APROBADO":
                    conciliar_anticipos_backend(
                        user["USUARIO"],
                        user["ROL"],
                        info["placa_asig"],
                        id_registro=id_reg,
                        usuario_titular=titular["USUARIO"],
                        async_bg=True
                    )

                limpiar_cache_datos()
                if es_carga_admin:
                    st.session_state.ultimo_recibo_visto = (len(df_rec) + 1, id_reg)
                    st.session_state.ultimo_mensajero_recibo_admin = str(titular["USUARIO"]).upper().strip()
                    st.session_state.msg_exito_recibo_admin = (
                        f"✅ Recibo registrado manualmente para **{titular['NOMBRE_COMPLETO']}** "
                        f"(ID: {id_reg} | Factura: {fac_limpia} | Valor: ${info['valor']:,.0f} | Estado: {info['estado_aud']}). "
                        "El formulario está listo para cargar otro recibo."
                    )
                    st.session_state.recibo_admin_key += 1
                else:
                    st.session_state.msg_exito_recibo = (
                        f"✅ Recibo registrado con éxito (ID: {id_reg} | Factura: {fac_limpia} | Valor: ${info['valor']:,.0f}). "
                        "El formulario ha sido limpiado para un nuevo registro."
                    )
                    st.session_state.upload_key += 1
        except Exception as e:
            st.error(f"Error guardando recibo: {e}")
            st.session_state.procesando_recibo = False
            return

        st.session_state.procesando_recibo = False
        st.rerun()


@st.dialog("Confirmar Movimiento y Archivo de Soporte")
def dialogo_confirmar_pago(info, img_bytes, user):
    es_reintegro = bool(info.get("es_reintegro", False))
    tipo_txt = "REINTEGRO (devolución a SERGEM)" if es_reintegro else info.get("tipo_mov_col", "CONSIGNACION")

    st.write("Verifica los datos antes de guardar:")
    if es_reintegro:
        st.markdown(
            f"- **Tipo de movimiento:** **`REINTEGRO / DEVOLUCIÓN A SERGEM`**\n"
            f"- **Mensajero que devuelve:** {info['sel_mens_b']} (`{info['placa_m']}` · Usu: `{info.get('usr_m', '')}`)\n"
            f"- **Valor Reintegrado:** **-${info['val_tr']:,.0f}** *(se descuenta de su saldo a legalizar)*\n"
            f"- **Fecha:** {info['f_tr'].strftime('%Y-%m-%d')}\n"
            f"- **Referencia:** `{info['ref_tr'] or 'N/A (Efectivo)'}`\n"
            f"- **Descontar de anticipos abiertos:** `{'SÍ' if info.get('descontar_anticipos', True) else 'NO'}`"
        )
    else:
        st.markdown(
            f"- **Tipo de movimiento:** `{tipo_txt}`\n"
            f"- **Mensajero:** {info['sel_mens_b']} (`{info['placa_m']}` · Usu: `{info.get('usr_m', '')}`)\n"
            f"- **Valor Transferido:** **${info['val_tr']:,.0f}**\n"
            f"- **Fecha:** {info['f_tr'].strftime('%Y-%m-%d')}\n"
            f"- **Referencia:** `{info['ref_tr'] or 'N/A'}`\n"
            f"- **Vinculado a:** `{info['id_reg_rel_str']}`"
        )
    c1, c2 = st.columns(2)
    if c2.button("❌ Cancelar", use_container_width=True, disabled=st.session_state.procesando_pago):
        st.rerun()

    if c1.button(
        "✅ Sí, Registrar Reintegro" if es_reintegro else "✅ Sí, Confirmar Pago",
        type="primary",
        use_container_width=True,
        disabled=st.session_state.procesando_pago
    ):
        st.session_state.procesando_pago = True
        try:
            with st.spinner("Validando referencia y guardando movimiento..."):
                df_con_fresh = cargar_hoja_sin_cache("CONSIGNACIONES", mostrar_error=False, reintentos=2)
                ref_tr = info["ref_tr"]
                dup_ref = False
                if ref_tr and not df_con_fresh.empty and "OBSERVACIONES" in df_con_fresh.columns:
                    dup_ref = df_con_fresh["OBSERVACIONES"].astype(str).str.contains(re.escape(ref_tr), case=False, na=False).any()

                if dup_ref:
                    registrar_log(user["USUARIO"], user["ROL"], "INTENTO_PAGO_DUPLICADO", f"Referencia bancaria duplicada bloqueada: {ref_tr}", async_bg=True)
                    st.error(f"🚫 COMPROBANTE DUPLICADO: La referencia bancaria **{ref_tr}** ya fue registrada anteriormente.")
                    st.session_state.procesando_pago = False
                    return

                id_pago = str(uuid.uuid4())[:8].upper()
                id_archivado = ""
                if img_bytes is not None:
                    ext = info["nombre_orig"].split(".")[-1].lower() if "." in info["nombre_orig"] else "jpg"
                    prefijo = "REINT" if es_reintegro else "PAGO"
                    nuevo_nom = f"{prefijo}_{info['f_tr'].strftime('%Y%m%d')}_{info['placa_m']}_{info['val_tr']}_{id_pago}.{ext}"

                    if info["file_id_buzon"]:
                        id_archivado = mover_archivo_de_buzon(info["file_id_buzon"], nuevo_nom)
                    else:
                        mime = "application/pdf" if ext == "pdf" else f"image/{'jpeg' if ext in ['jpg', 'jpeg'] else ext}"
                        tipo_drive = "reintegro" if es_reintegro else "transferencia"
                        id_archivado = subir_soporte_drive(img_bytes, nuevo_nom, tipo=tipo_drive, mime_type=mime)

                obs_final = info["obs_tr"] if (not ref_tr or ref_tr in info["obs_tr"]) else f"{info['obs_tr']} | Ref: {ref_tr}"

                if es_reintegro:
                    res_reint = registrar_reintegro_backend({
                        "id_pago": id_pago,
                        "fecha": info["f_tr"].strftime("%Y-%m-%d"),
                        "quincena": obtener_quincena(info["f_tr"]),
                        "mensajero": info["sel_mens_b"],
                        "usuario_titular": str(info.get("usr_m", "")).upper().strip(),
                        "placa": info["placa_m"],
                        "valor": int(info["val_tr"]),
                        "link_comprobante": id_archivado,
                        "referencia": ref_tr,
                        "observaciones": obs_final,
                        "descontar_anticipos": bool(info.get("descontar_anticipos", True)),
                        "id_pago_origen": str(info.get("id_pago_origen", "")).strip(),
                        "usuario": user["USUARIO"],
                        "rol": user["ROL"],
                    })
                    if not res_reint.get("ok"):
                        st.error(
                            f"No se pudo registrar el reintegro: {res_reint.get('error', 'Error desconocido')}. "
                            "Si dice 'Acción POST no reconocida', publica la nueva versión de `Código.gs`."
                        )
                        st.session_state.procesando_pago = False
                        return

                    msg_wa = (
                        f"Hola {info['sel_mens_b']}, desde SERGEM te confirmamos la recepción del reintegro por valor de "
                        f"${info['val_tr']:,.0f} (Comprobante: {ref_tr or id_pago}) correspondiente a devolución de saldo de parqueaderos.\n\n"
                        f"Tu estado de cuenta ya quedó actualizado en la app de Parqueaderos SERGEM."
                    )
                    aj = res_reint.get("anticipos_ajustados", [])
                    etq_res = f"Reintegro de {info['sel_mens_b']} por ${info['val_tr']:,.0f}"
                    if aj:
                        etq_res += f" (descontado de: {', '.join(aj)})"
                    st.session_state.ultimo_whatsapp = {
                        "nombre": info["sel_mens_b"],
                        "titulo": f"✅ {etq_res}",
                        "url": generar_link_whatsapp(info["cel_m"], msg_wa)
                    }
                else:
                    id_rel_guardar = info["id_reg_rel_str"]
                    excedente_pago = int(info.get("excedente_pago", 0) or 0)
                    if excedente_pago > 0 and info["ids_rel"] and "SALDO A FAVOR" not in id_rel_guardar.upper():
                        id_rel_guardar = f"{id_rel_guardar} (Saldo a favor: ${excedente_pago:,.0f})"

                    agregar_fila_sheet("CONSIGNACIONES", [
                        id_pago,
                        info["f_tr"].strftime("%Y-%m-%d"),
                        obtener_quincena(info["f_tr"]),
                        info["sel_mens_b"],
                        info["placa_m"],
                        int(info["val_tr"]),
                        id_archivado,
                        obs_final,
                        id_rel_guardar,
                        str(info.get("usr_m", "")).upper().strip(),
                        tipo_txt
                    ])

                    for rid in info["ids_rel"]:
                        marcar_recibo_pagado(rid, id_archivado)

                    # Si quedó excedente o es anticipo general, cruzar automáticamente recibos pendientes
                    if excedente_pago > 0 or not info["ids_rel"]:
                        conciliar_anticipos_backend(
                            user["USUARIO"],
                            user["ROL"],
                            placa=info["placa_m"],
                            usuario_titular=info.get("usr_m", ""),
                            async_bg=True
                        )

                    origen_log = "PAGO_BUZON" if info["file_id_buzon"] else "PAGO_MANUAL"
                    registrar_log(user["USUARIO"], user["ROL"], origen_log, f"Pago {id_pago} | {info['sel_mens_b']} (Usu: {info.get('usr_m', '')}) | ${info['val_tr']:,} | Ref: {ref_tr} | Vinculado: {info['id_reg_rel_str']}", async_bg=True)

                    msg_wa = (
                        f"Hola {info['sel_mens_b']}, desde SERGEM te confirmamos la transferencia por valor de "
                        f"${info['val_tr']:,.0f} (Comprobante: {ref_tr or id_pago}) correspondiente {info['detalle_wa']}.\n\n"
                        f"Ya puedes consultar y descargar tu comprobante ingresando a tu cuenta en la app de Parqueaderos SERGEM."
                    )
                    st.session_state.ultimo_whatsapp = {
                        "nombre": info["sel_mens_b"],
                        "titulo": f"✅ Pago procesado para {info['sel_mens_b']}",
                        "url": generar_link_whatsapp(info["cel_m"], msg_wa)
                    }

                st.session_state.pago_key += 1
                limpiar_cache_datos()
        except Exception as e:
            st.error(f"Error guardando movimiento: {e}")
            st.session_state.procesando_pago = False
            return

        st.session_state.procesando_pago = False
        st.rerun()

# ==============================================================================
# ESTADOS DE SESIÓN
# ==============================================================================
for key_def, val_def in [
    ("user", None),
    ("upload_key", 0),
    ("pago_key", 0),
    ("recibo_admin_key", 0),
    ("msg_exito_recibo", None),
    ("msg_exito_recibo_admin", None),
    ("msg_auditoria", None),
    ("msg_cruce_pagos", None),
    ("msg_caja", None),
    ("ultimo_todo_ok", None),
    ("caja_form_key", 0),
    ("procesando_caja", False),
    ("ultimo_id_tabla_rec", None),
    ("ultimo_mensajero_recibo_admin", None),
    ("ultimo_whatsapp", None),
    ("ultimo_recibo_visto", None),
    ("alerta_escritorio_pendiente", None),
    ("alerta_nonce", 0),
    ("procesando_recibo", False),
    ("procesando_pago", False),
]:
    if key_def not in st.session_state:
        st.session_state[key_def] = val_def

# ==============================================================================
# SISTEMA DE LOGIN
# ==============================================================================
def mostrar_login():
    st.markdown("<br>", unsafe_allow_html=True)
    col1, col2, col3 = st.columns([1.2, 1.4, 1.2])
    with col2:
        with st.container(border=True):
            c_l1, c_l2, c_l3 = st.columns([1, 2, 1])
            with c_l2:
                st.image("sergemLogo.png", width=190)
            st.markdown(
                "<h4 style='text-align:center; color:#1B365D; margin-bottom:2px;'>Control de Parqueaderos</h4>"
                "<p style='text-align:center; color:#6C757D; font-size:0.88rem; margin-top:0;'>Operación Envigado • SERGEM Mensajería S.A.S.</p>",
                unsafe_allow_html=True
            )
            with st.form("login_form"):
                usuario = st.text_input("Usuario (Placa o usuario asignado)").strip()
                password = st.text_input("Contraseña", type="password").strip()
                submit = st.form_submit_button("Ingresar al Sistema", use_container_width=True, type="primary")

                if submit:
                    with st.spinner("Validando credenciales..."):
                        try:
                            df_users = cargar_hoja("USUARIOS")
                        except Exception as e:
                            st.error(f"Error conectando con Google Sheets. Verifica APPS_SCRIPT_URL en Secrets: {e}")
                            return
                    if not df_users.empty:
                        df_users["USUARIO"] = df_users["USUARIO"].astype(str).str.strip().str.upper()
                        df_users["CONTRASEÑA"] = df_users["CONTRASEÑA"].astype(str).str.strip()
                        match = df_users[
                            (df_users["USUARIO"] == usuario.upper()) &
                            (df_users["CONTRASEÑA"] == password) &
                            (df_users["ESTADO"].astype(str).str.upper().str.strip() == "ACTIVO") &
                            (df_users.apply(es_usuario_valido, axis=1))
                        ]
                        if not match.empty:
                            u_dict = match.iloc[0].to_dict()
                            st.session_state.user = u_dict
                            registrar_log(u_dict["USUARIO"], u_dict["ROL"], "INICIO_SESION", f"Ingreso exitoso: {u_dict['NOMBRE_COMPLETO']}", async_bg=True)
                            st.rerun()
                        else:
                            st.error("Usuario o contraseña incorrectos, o cuenta inactiva.")

# ==============================================================================
# COMPONENTE REUTILIZABLE: DASHBOARD EJECUTIVO (ADMIN Y GERENCIA)
# ==============================================================================
def render_dashboard_ejecutivo(df_users, df_rec, df_con, df_saldos, df_log, df_caja=None, user=None, permitir_editar_caja=False):
    if df_caja is None:
        df_caja = pd.DataFrame()
    quincenas = obtener_quincenas_disponibles(df_rec, df_con, df_saldos, df_caja)
    c_q, c_flota, c_exp = st.columns([1.2, 1.2, 1.2])
    q_sel = c_q.selectbox("📅 Quincena a analizar:", quincenas, key="dash_q")
    f_sel = c_flota.selectbox("🚐 Filtrar por flota:", ["TODAS", "CARRY VAN", "MOTO"], key="dash_f")

    res_caja = calcular_resumen_caja(q_sel, df_caja, df_con)

    idx_u = construir_indice_usuarios(df_users)
    df_liq = calcular_liquidacion_dinamica(q_sel, df_users, df_rec, df_con, df_saldos)
    if f_sel != "TODAS" and not df_liq.empty:
        df_liq = df_liq[df_liq["FLOTA"].astype(str).str.upper() == f_sel]

    rec_q = df_rec[df_rec["QUINCENA"].astype(str).str.strip() == q_sel].copy() if not df_rec.empty else pd.DataFrame()
    if f_sel != "TODAS" and not df_liq.empty and not rec_q.empty:
        usrs_f = set(df_liq["USUARIO"].astype(str).str.upper().str.strip())
        rec_q["_OWNER"] = [
            resolver_owner_movimiento(r, idx_u, col_usr="USUARIO", col_nom="MENSAJERO", col_pla="PLACA_ASIGNADA")
            for _, r in rec_q.iterrows()
        ]
        rec_q = rec_q[rec_q["_OWNER"].isin(usrs_f)].drop(columns=["_OWNER"])

    with c_exp:
        st.markdown("<div style='height: 28px;'></div>", unsafe_allow_html=True)
        excel_bytes = generar_informe_gerencial_excel(q_sel, df_liq, rec_q, df_log, resumen_caja=res_caja, df_caja=df_caja)
        st.download_button(
            "📊 Descargar Informe Gerencial (Excel)",
            data=excel_bytes,
            file_name=f"Informe_Gerencial_Parqueaderos_{q_sel}.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            type="primary",
            use_container_width=True,
            key="btn_excel_dash"
        )

    if st.session_state.msg_caja:
        tipo_cj, txt_cj = st.session_state.msg_caja
        if tipo_cj == "success":
            st.success(txt_cj)
        elif tipo_cj == "warning":
            st.warning(txt_cj)
        else:
            st.error(txt_cj)
        st.session_state.msg_caja = None

    # ------------------------------------------------------------------
    # 0. CONTROL DE CAJA / FONDO DE PARQUEADEROS (GLOBAL)
    # ------------------------------------------------------------------
    st.markdown("**💼 Control de Caja / Fondo de Parqueaderos (Global)**")
    if f_sel != "TODAS":
        st.caption("ℹ️ La Caja es un fondo único para todas las flotas (Carry Van + Motos); el filtro de flota no aplica a este saldo.")

    cj1, cj2, cj3, cj4 = st.columns(4)
    delta_ing = f"Arrastre ant.: ${res_caja['arrastre_ant']:,.0f}" if res_caja["arrastre_ant"] != 0 else None
    cj1.metric(
        f"💼 Ingreso Caja ({q_sel})",
        f"${res_caja['ingresos_q']:,.0f}",
        delta=delta_ing
    )
    cj2.metric(
        "📤 Consignado Neto",
        f"${res_caja['salidas_netas_q']:,.0f}",
        help=f"Consignado bruto: ${res_caja['consignado_q']:,.0f} − Reintegros devueltos a caja: ${res_caja['reintegros_q']:,.0f}"
    )
    cj3.metric(
        "💵 Saldo Restante en Caja",
        f"${res_caja['saldo_actual']:,.0f}",
        help="Disponible total (arrastre desde el inicio del control de caja + ingresos de la quincena) menos lo consignado neto."
    )
    cj4.metric(
        "📊 % Caja Utilizada",
        f"{res_caja['pct_usado']:.1f}%" if res_caja["disponible_total"] > 0 else "—"
    )

    if res_caja["antes_de_inicio"]:
        st.caption(f"ℹ️ El control de caja inicia en `{res_caja['q_inicio']}`; no hay ingresos de caja registrados para `{q_sel}`.")
    elif not res_caja["tiene_caja_global"]:
        if permitir_editar_caja:
            st.info("ℹ️ Aún no hay dinero ingresado en Caja. Abre **➕ Registrar ingreso / movimiento en Caja** abajo para cargar tu base (ej. **$2,000,000** para `2026-12-2Q`).")
        else:
            st.caption("ℹ️ Aún no se han registrado ingresos en Caja.")
    else:
        if res_caja["disponible_total"] > 0:
            st.progress(min(1.0, max(0.0, res_caja["pct_usado"] / 100.0)))
        if res_caja["saldo_actual"] < 0:
            st.warning(
                f"⚠️ La caja presenta un sobregiro de **${abs(res_caja['saldo_actual']):,.0f}**: "
                "se ha consignado más dinero del registrado en `CAJA_MOVIMIENTOS`."
            )
        st.caption(
            f"Detalle `{q_sel}` — Disponible: **${res_caja['disponible_total']:,.0f}** "
            f"(Arrastre: **${res_caja['arrastre_ant']:,.0f}** + Ingreso Q: **${res_caja['ingresos_q']:,.0f}**)  ·  "
            f"Consignado bruto: **${res_caja['consignado_q']:,.0f}**  ·  "
            f"Reintegros devueltos (+): **${res_caja['reintegros_q']:,.0f}**  ·  "
            f"Control activo desde `{res_caja['q_inicio']}`."
        )

    if permitir_editar_caja:
        c_exp_cj, c_hist_cj = st.columns([1.2, 1])
        with c_exp_cj:
            with st.expander("➕ Registrar ingreso / movimiento en Caja", expanded=(not res_caja["tiene_caja_global"])):
                with st.form(f"form_caja_{st.session_state.caja_form_key}"):
                    f_c1, f_c2 = st.columns(2)
                    min_f_cj, max_f_cj = rango_fechas_permitidas()
                    fec_cj = f_c1.date_input("Fecha del ingreso / movimiento", value=hoy_colombia(), min_value=min_f_cj, max_value=max_f_cj)
                    tipo_cj_sel = f_c2.selectbox(
                        "Tipo de movimiento",
                        ["Ingreso / Reposición (+)", "Ajuste / Salida de Caja (-)"]
                    )
                    q_dest_cj = obtener_quincena(fec_cj)
                    st.caption(f"Se registrará en la quincena **`{q_dest_cj}`**.")
                    monto_cj = st.number_input(
                        "Valor ($ COP)",
                        min_value=0,
                        step=50000,
                        value=0,
                        help="Ej: 1000000, 1500000 o 2000000."
                    )
                    concepto_cj = st.text_input(
                        "Concepto",
                        value="Base / Reposición quincenal",
                        placeholder="Ej: Base caja 2Q diciembre / Reposición adicional"
                    ).strip()
                    obs_cj = st.text_input(
                        "Observaciones (opcional)",
                        placeholder="Ej: Entregado por Tesorería / Transferencia a cuenta operativa"
                    ).strip()
                    guardar_cj = st.form_submit_button(
                        "💾 Guardar en Caja",
                        type="primary",
                        use_container_width=True,
                        disabled=st.session_state.procesando_caja
                    )
                    if guardar_cj:
                        if monto_cj <= 0:
                            st.error("El valor debe ser mayor a $0.")
                        else:
                            st.session_state.procesando_caja = True
                            monto_signed = int(monto_cj) if tipo_cj_sel.startswith("Ingreso") else -int(monto_cj)
                            try:
                                with st.spinner("Guardando movimiento en Caja..."):
                                    res_save_cj = registrar_movimiento_caja_backend({
                                        "fecha_ingreso": fec_cj.strftime("%Y-%m-%d"),
                                        "quincena": q_dest_cj,
                                        "monto": monto_signed,
                                        "concepto": concepto_cj or tipo_cj_sel,
                                        "registrado_por": user["NOMBRE_COMPLETO"] if user else "ADMIN",
                                        "observaciones": obs_cj,
                                        "usuario": user["USUARIO"] if user else "ADMIN",
                                        "rol": user["ROL"] if user else "ADMIN",
                                    })
                                if not res_save_cj.get("ok"):
                                    st.error(
                                        f"No se pudo guardar en Caja: {res_save_cj.get('error', 'Error desconocido')}. "
                                        "Si dice 'Acción POST no reconocida', publica la nueva versión de `Código.gs` en Apps Script."
                                    )
                                else:
                                    signo_lbl = f"+${int(monto_cj):,.0f}" if monto_signed > 0 else f"-${int(monto_cj):,.0f}"
                                    st.session_state.msg_caja = (
                                        "success",
                                        f"✅ Movimiento registrado en Caja (**{signo_lbl}** en `{q_dest_cj}` · ID `{res_save_cj.get('id_caja', '')}`). El saldo ya quedó actualizado."
                                    )
                                    st.session_state.caja_form_key += 1
                                    limpiar_cache_datos()
                                    st.session_state.procesando_caja = False
                                    st.rerun()
                            except Exception as e_cj:
                                st.error(f"Error guardando en Caja: {e_cj}")
                            st.session_state.procesando_caja = False
        with c_hist_cj:
            with st.expander("📜 Ver historial de movimientos de Caja", expanded=False):
                if df_caja is not None and not df_caja.empty:
                    df_cj_show = df_caja.copy()
                    if "MONTO" in df_cj_show.columns:
                        df_cj_show["MONTO"] = df_cj_show["MONTO"].apply(a_numero)
                        st.dataframe(
                            df_cj_show.iloc[::-1].style.format({"MONTO": "${:,.0f}"}),
                            use_container_width=True,
                            hide_index=True
                        )
                    else:
                        st.dataframe(df_cj_show.iloc[::-1], use_container_width=True, hide_index=True)
                    st.caption("Para corregir un error de digitación, registra un **Ajuste / Salida de Caja (-)** o edita la fila en la pestaña `CAJA_MOVIMIENTOS` de Google Sheets.")
                else:
                    st.caption("Todavía no hay movimientos en `CAJA_MOVIMIENTOS`.")
    elif df_caja is not None and not df_caja.empty:
        with st.expander("📜 Ver historial de movimientos de Caja", expanded=False):
            df_cj_show = df_caja.copy()
            if "MONTO" in df_cj_show.columns:
                df_cj_show["MONTO"] = df_cj_show["MONTO"].apply(a_numero)
                st.dataframe(
                    df_cj_show.iloc[::-1].style.format({"MONTO": "${:,.0f}"}),
                    use_container_width=True,
                    hide_index=True
                )
            else:
                st.dataframe(df_cj_show.iloc[::-1], use_container_width=True, hide_index=True)

    st.markdown("---")

    total_consig = int(df_liq["CONSIGNADO"].sum()) if not df_liq.empty else 0
    total_reint = int(df_liq["REINTEGROS"].sum()) if (not df_liq.empty and "REINTEGROS" in df_liq.columns) else 0
    total_gasto = int(df_liq["PARQUEADERO"].sum()) if not df_liq.empty else 0
    pend_legalizar = int(df_liq["PEND_LEGALIZAR"].sum()) if not df_liq.empty else 0
    saldo_fav_ant_tot = int(df_liq["SALDO_FAV_ANT"].sum()) if not df_liq.empty else 0
    cartera_favor = int(df_liq[df_liq["SALDO_FINAL"] > 0]["SALDO_FINAL"].sum()) if not df_liq.empty else 0
    reembolso_mensajeros = int(abs(df_liq[df_liq["SALDO_FINAL"] < 0]["SALDO_FINAL"].sum())) if not df_liq.empty else 0
    saldo_neto_flota = cartera_favor - reembolso_mensajeros

    st.markdown("**1. Ejecución de la Quincena (Consignado vs. Legalización y Reintegros)**")
    k1, k2, k3, k4 = st.columns(4)
    k1.metric("🏦 Consignado en Quincena", f"${total_consig:,.0f}")
    k2.metric("↩️ Reintegros (Devuelto)", f"${total_reint:,.0f}")
    k3.metric("💰 Gastado Aprobado", f"${total_gasto:,.0f}")
    k4.metric("⏳ Pendiente por Legalizar", f"${pend_legalizar:,.0f}")

    st.markdown("<br>", unsafe_allow_html=True)
    st.markdown("**2. Desglose de Saldos y Cierre de Cartera**")
    f1, f2, f3, f4 = st.columns(4)
    f1.metric("📌 Saldos a Favor Ant.", f"${saldo_fav_ant_tot:,.0f}")
    f2.metric("🟢 Saldo a Favor SERGEM", f"${cartera_favor:,.0f}")
    f3.metric("🔴 Reembolso a Mensajeros", f"${reembolso_mensajeros:,.0f}")
    f4.metric("⚖️ Saldo Neto Consolidado", f"${saldo_neto_flota:,.0f}")

    st.markdown("<br>", unsafe_allow_html=True)
    st.markdown("**3. Control Operativo y Antifraude**")
    tot_rec = len(rec_q)
    aprob = len(rec_q[rec_q["ESTADO_AUDITORIA"] == "APROBADO"]) if not rec_q.empty else 0
    tasa_aprob = (aprob / tot_rec * 100) if tot_rec > 0 else 100.0
    dups_bloq = len(df_log[df_log["ACCION"].astype(str).str.contains("DUPLICADO", case=False, na=False)]) if (not df_log.empty and "ACCION" in df_log.columns) else 0

    o1, o2, o3 = st.columns(3)
    o1.metric("📄 Recibos en Quincena", tot_rec)
    o2.metric("✅ Tasa Aprobación Automática", f"{tasa_aprob:.1f}%")
    o3.metric("🛡️ Duplicados Bloqueados (Histórico)", dups_bloq)

    st.markdown("---")
    g1, g2 = st.columns(2)

    with g1:
        st.markdown("**📊 Top Gasto por Mensajero (Quincena)**")
        if not df_liq.empty and df_liq["PARQUEADERO"].sum() > 0:
            top_df = df_liq[df_liq["PARQUEADERO"] > 0].sort_values("PARQUEADERO", ascending=False).head(10).copy()
            dups_nom = set(top_df["MENSAJERO"][top_df["MENSAJERO"].duplicated(keep=False)].tolist())
            top_df["_LBL"] = [
                f"{r['MENSAJERO']} ({r['USUARIO']})" if r["MENSAJERO"] in dups_nom else r["MENSAJERO"]
                for _, r in top_df.iterrows()
            ]
            st.bar_chart(top_df.set_index("_LBL")["PARQUEADERO"], color="#E30613")
        else:
            st.info("Sin gastos aprobados registrados en esta quincena.")

    with g2:
        st.markdown("**📈 Evolución Diaria del Gasto (Aprobado)**")
        if not rec_q.empty:
            rec_ap = rec_q[rec_q["ESTADO_AUDITORIA"] == "APROBADO"].copy()
            if not rec_ap.empty:
                rec_ap["VAL_NUM"] = rec_ap["VALOR"].apply(a_numero)
                diario = rec_ap.groupby("FECHA_RECIBO")["VAL_NUM"].sum().sort_index()
                st.line_chart(diario, color="#1B365D")
            else:
                st.info("Sin recibos aprobados para graficar.")
        else:
            st.info("Sin recibos en esta quincena.")

    st.markdown("**🚐 Comparativo por Tipo de Flota (Carry Van vs. Motos)**")
    df_liq_full = calcular_liquidacion_dinamica(q_sel, df_users, df_rec, df_con, df_saldos)
    if not df_liq_full.empty:
        cols_fl_ui = [c for c in ["CONSIGNADO", "REINTEGROS", "PARQUEADERO", "PEND_LEGALIZAR", "SALDO_FINAL"] if c in df_liq_full.columns]
        res_flota = df_liq_full.groupby("FLOTA")[cols_fl_ui].sum().reset_index()
        st.dataframe(
            res_flota.style.format({c: "${:,.0f}" for c in cols_fl_ui}),
            use_container_width=True,
            hide_index=True
        )

# ==============================================================================
# COMPONENTE REUTILIZABLE: LIQUIDACIÓN Y MATRIZ DIARIA (CON FILTROS + EXCEL)
# ==============================================================================
def render_liquidacion_y_matriz(df_users, df_rec, df_con, df_saldos, df_log):
    quincenas = obtener_quincenas_disponibles(df_rec, df_con, df_saldos)

    c_f1, c_f2, c_f3, c_f4 = st.columns([1.1, 1.0, 1.3, 1.8])
    q_sel = c_f1.selectbox("📅 Quincena:", quincenas, key="liq_q_sel")
    flota_sel = c_f2.selectbox("🚐 Flota:", ["TODAS", "CARRY VAN", "MOTO"], key="liq_flota_sel")
    estado_sel = c_f3.selectbox(
        "🏷️ Estado:",
        ["TODOS", "SALDO A FAVOR", "SALDO EN CONTRA (PAGAR)", "A PAZ Y SALVO"],
        key="liq_estado_sel"
    )

    idx_u = construir_indice_usuarios(df_users)
    df_liq = calcular_liquidacion_dinamica(q_sel, df_users, df_rec, df_con, df_saldos)

    opciones_mens = sorted(df_liq["MENSAJERO"].unique().tolist()) if not df_liq.empty else []
    mens_sel = c_f4.multiselect("👤 Mensajero(s) (vacío = todos):", options=opciones_mens, key="liq_mens_sel")

    solo_con_mov = st.checkbox(
        "Mostrar solo mensajeros con movimientos o saldo en esta quincena",
        value=False,
        key="liq_solo_mov"
    )

    df_liq_f = df_liq.copy()
    if not df_liq_f.empty:
        if flota_sel != "TODAS":
            df_liq_f = df_liq_f[df_liq_f["FLOTA"].astype(str).str.upper() == flota_sel]
        if estado_sel != "TODOS":
            df_liq_f = df_liq_f[df_liq_f["ESTADO"].astype(str).str.upper() == estado_sel]
        if mens_sel:
            df_liq_f = df_liq_f[df_liq_f["MENSAJERO"].isin(mens_sel)]
        if solo_con_mov:
            df_liq_f = df_liq_f[
                (df_liq_f["CONSIGNADO"] != 0) |
                (df_liq_f["REINTEGROS"] != 0) |
                (df_liq_f["PARQUEADERO"] != 0) |
                (df_liq_f["SALDO_FAV_ANT"] != 0) |
                (df_liq_f["SALDO_NEG_ANT"] != 0)
            ]

    usrs_validos = set(df_liq_f["USUARIO"].astype(str).str.upper().str.strip()) if not df_liq_f.empty else set()
    rec_q_f = df_rec[df_rec["QUINCENA"].astype(str).str.strip() == q_sel].copy() if not df_rec.empty else pd.DataFrame()
    if not rec_q_f.empty:
        rec_q_f["_OWNER"] = [
            resolver_owner_movimiento(r, idx_u, col_usr="USUARIO", col_nom="MENSAJERO", col_pla="PLACA_ASIGNADA")
            for _, r in rec_q_f.iterrows()
        ]
        if usrs_validos:
            rec_q_f = rec_q_f[rec_q_f["_OWNER"].isin(usrs_validos)].drop(columns=["_OWNER"])
        else:
            rec_q_f = rec_q_f.iloc[0:0].drop(columns=["_OWNER"])

    # Aviso si existe alguna consignación en esta quincena sin usuario identificable en placa compartida
    if not df_con.empty and "QUINCENA" in df_con.columns:
        df_c_chk = df_con[df_con["QUINCENA"].astype(str).str.strip() == q_sel]
        sin_owner = sum(
            1 for _, r in df_c_chk.iterrows()
            if not resolver_owner_movimiento(r, idx_u, col_usr="USUARIO", col_nom="MENSAJERO", col_pla="PLACA", permitir_principal_compartida=False)
        )
        if sin_owner > 0:
            st.warning(f"⚠️ Hay **{sin_owner}** consignación(es) en `{q_sel}` sin usuario/mensajero coincidente en `USUARIOS` (revisa la columna `USUARIO` o `MENSAJERO` en `CONSIGNACIONES`).")

    sub1, sub2 = st.tabs(["📑 Liquidación Quincenal", "🗓️ Matriz Diaria (Fechas × Mensajeros)"])

    with sub1:
        if not df_liq_f.empty:
            cols_mon = ["CONSIGNADO", "REINTEGROS", "PARQUEADERO", "PEND_LEGALIZAR", "SALDO_FAV_ANT", "DISPONIBLE", "SALDO_NEG_ANT", "SALDO_FINAL"]
            formato_cols = {c: "${:,.0f}" for c in cols_mon}
            formato_cols["%_LEGALIZADO"] = "{:.1f}%"
            styler = (
                df_liq_f.style
                .format(formato_cols)
                .map(estilo_semaforo, subset=["ESTADO"])
            )
            st.caption(f"Mostrando **{len(df_liq_f)}** de **{len(df_liq)}** mensajeros.")
            st.dataframe(styler, use_container_width=True, height=520, hide_index=True)

            b_csv, b_xls = st.columns(2)
            csv = df_liq_f.to_csv(index=False).encode("utf-8-sig")
            b_csv.download_button(
                f"⬇️ Descargar Liquidación Filtrada {q_sel} (CSV)",
                csv,
                f"liquidacion_{q_sel}.csv",
                "text/csv",
                use_container_width=True
            )
            excel_bytes = generar_informe_gerencial_excel(q_sel, df_liq_f, rec_q_f, df_log)
            b_xls.download_button(
                f"📊 Descargar Informe Gerencial {q_sel} (Excel)",
                data=excel_bytes,
                file_name=f"Informe_Gerencial_Parqueaderos_{q_sel}.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                type="primary",
                use_container_width=True,
                key="btn_excel_liq"
            )
        else:
            st.info("No hay registros que coincidan con los filtros seleccionados.")

    with sub2:
        if not rec_q_f.empty:
            rec_ap = rec_q_f[rec_q_f["ESTADO_AUDITORIA"].astype(str).str.upper() == "APROBADO"].copy()
            if not rec_ap.empty:
                rec_ap["VAL_NUM"] = rec_ap["VALOR"].apply(a_numero)
                col_piv_ui = "PLACA_ASIGNADA"
                if "USUARIO" in rec_ap.columns and "MENSAJERO" in rec_ap.columns:
                    pl_usrs_ui = rec_ap.groupby(rec_ap["PLACA_ASIGNADA"].astype(str).str.upper().str.strip())["USUARIO"].apply(lambda s: s.astype(str).str.upper().str.strip().nunique())
                    comp_ui = set(pl_usrs_ui[pl_usrs_ui > 1].index)
                    if comp_ui:
                        rec_ap["_COL_MATRIZ"] = [
                            f"{str(r['PLACA_ASIGNADA']).upper().strip()} · {str(r['MENSAJERO']).strip()}"
                            if str(r["PLACA_ASIGNADA"]).upper().strip() in comp_ui
                            else str(r["PLACA_ASIGNADA"]).upper().strip()
                            for _, r in rec_ap.iterrows()
                        ]
                        col_piv_ui = "_COL_MATRIZ"
                matriz = pd.pivot_table(
                    rec_ap,
                    values="VAL_NUM",
                    index="FECHA_RECIBO",
                    columns=col_piv_ui,
                    aggfunc="sum",
                    fill_value=0,
                    margins=True,
                    margins_name="TOTAL"
                )
                st.dataframe(matriz.style.format("${:,.0f}"), use_container_width=True)
                csv_m = matriz.to_csv().encode("utf-8-sig")
                st.download_button(
                    f"⬇️ Descargar Matriz Diaria {q_sel} (CSV)",
                    csv_m,
                    f"matriz_diaria_{q_sel}.csv",
                    "text/csv"
                )
            else:
                st.info(f"No hay recibos aprobados en {q_sel} para los filtros seleccionados.")
        else:
            st.info("Aún no hay recibos registrados para los filtros seleccionados.")

# ==============================================================================
# VISTA MENSAJERO
# ==============================================================================
def vista_mensajero(user):
    st.markdown(
        f'<div class="corp-banner">'
        f'<h3>Bienvenido, {user["NOMBRE_COMPLETO"]}</h3>'
        f'<p>Placa asignada: <b>{user["PLACA_ASIGNADA"]}</b> &nbsp;|&nbsp; Vehículo: <b>{user["TIPO_VEHICULO"]}</b> &nbsp;|&nbsp; Usuario: <b>{user["USUARIO"]}</b></p>'
        f'</div>',
        unsafe_allow_html=True
    )

    _, c_btn = st.columns([4, 1])
    with c_btn:
        if st.button("🔄 Sincronizar", use_container_width=True):
            sincronizar_datos()

    tab1, tab2, tab3 = st.tabs(["📸 Subir Nuevo Recibo", "📋 Mis Recibos y Pagos", "💸 Mis Consignaciones"])

    with tab1:
        if st.session_state.msg_exito_recibo:
            st.success(st.session_state.msg_exito_recibo)
            st.session_state.msg_exito_recibo = None

        st.info("Toma una foto clara y recta de la tirilla (QR y placa visibles) o sube la **Factura Electrónica en PDF** si la máquina no entregó recibo.")
        modo = st.radio("¿Cómo deseas cargar el recibo?", ["Subir archivo (foto o factura PDF)", "Tomar foto con cámara"], horizontal=True)

        ukey = f"uploader_{st.session_state.upload_key}"
        archivo = (
            st.file_uploader("Selecciona la foto del recibo o factura electrónica (PDF)", type=["jpg", "jpeg", "png", "webp", "pdf"], key=ukey)
            if modo == "Subir archivo (foto o factura PDF)"
            else st.camera_input("Toma la foto del recibo", key=ukey)
        )

        if archivo is not None:
            raw_bytes = archivo.getvalue()
            nombre_up = getattr(archivo, "name", "recibo.jpg") or "recibo.jpg"
            ext_orig = nombre_up.rsplit(".", 1)[-1].lower() if "." in nombre_up else "jpg"
            es_pdf_up = (ext_orig == "pdf")
            mime_map_up = {
                "pdf": "application/pdf",
                "png": "image/png",
                "webp": "image/webp",
                "jpg": "image/jpeg",
                "jpeg": "image/jpeg",
            }
            mime_orig = mime_map_up.get(ext_orig, "image/jpeg")
            img_bytes, ext_up, mime_up = (
                (raw_bytes, ext_orig, mime_orig)
                if es_pdf_up
                else optimizar_imagen_subida(raw_bytes, ext_orig, mime_orig)
            )

            col_img, col_data = st.columns([1, 1.2])

            with col_img:
                if es_pdf_up:
                    prev_png = renderizar_pdf_preview(img_bytes)
                    if prev_png:
                        st.image(prev_png, caption=f"Vista previa factura PDF ({nombre_up})", use_container_width=True)
                    else:
                        st.info(f"📄 Factura PDF cargada: **{nombre_up}**")
                else:
                    st.image(img_bytes, caption="Vista previa del recibo", use_container_width=True)

            with col_data:
                datos_base = {
                    "n_factura": "",
                    "fecha_recibo": hoy_colombia().strftime("%Y-%m-%d"),
                    "valor": 0,
                    "cufe": "",
                    "placa_recibo": "",
                    "qr_detectado": False,
                    "es_transferencia_detectada": False,
                    "fecha_dudosa": False,
                    "fecha_ocr_cruda": "",
                    "foto_borrosa_aviso": False,
                    "calidad_ok": False,
                    "es_pdf": es_pdf_up,
                    "fuente_lectura": "PDF" if es_pdf_up else "Imagen",
                    "dependencia_faltante": False,
                }
                if es_pdf_up:
                    with st.spinner("Leyendo factura electrónica PDF y validando CUFE DIAN..."):
                        try:
                            datos = analizar_recibo_pdf(img_bytes)
                        except Exception:
                            datos = datos_base
                else:
                    with st.spinner("Analizando QR DIAN y extrayendo datos..."):
                        try:
                            datos = analizar_recibo(img_bytes)
                        except Exception:
                            datos = datos_base

                if datos.get("es_transferencia_detectada"):
                    st.warning("⚠️ Esta imagen parece un **comprobante de transferencia bancaria o Nequi**, no un recibo de parqueadero. Verifica que estés subiendo la tirilla o factura del parqueadero.")

                if es_pdf_up and datos.get("dependencia_faltante"):
                    st.error("El servidor aún no tiene instalado el lector de PDF (`pypdf`). Contacta al administrador o sube una foto clara de la factura.")
                else:
                    tiene_cufe = bool(str(datos.get("cufe", "")).strip())
                    validado_dian = bool(datos.get("qr_detectado") or (es_pdf_up and tiene_cufe))

                    if datos["qr_detectado"]:
                        st.success("✅ Código QR DIAN leído correctamente.")
                    elif es_pdf_up and tiene_cufe:
                        st.success("✅ Factura Electrónica PDF leída y validada con CUFE DIAN.")
                    elif datos["calidad_ok"]:
                        st.warning("⚠️ No se detectó QR ni CUFE DIAN, pero se extrajeron datos. Verifica los campos; se enviará a **REVISIÓN MANUAL**.")
                    else:
                        extra_tip = " (la foto se ve movida o con poca nitidez; si no se leen los números en la vista previa, tómala de nuevo para evitar un rechazo)" if datos.get("foto_borrosa_aviso") else ""
                        st.warning(
                            "⚠️ No se pudo leer toda la información automáticamente"
                            + extra_tip
                            + ". **Puedes completar los campos manualmente** y el recibo se enviará a **REVISIÓN MANUAL** para que Julieth valide la imagen."
                        )

                    placa_asig = str(user["PLACA_ASIGNADA"]).upper().strip()
                    if datos["placa_recibo"] and re.sub(r"\s+", "", str(datos["placa_recibo"])).upper() != re.sub(r"\s+", "", placa_asig):
                        st.warning(
                            f"⚠️ Atención: La placa detectada ({datos['placa_recibo']}) es diferente a tu placa asignada ({placa_asig}). "
                            "El registro quedará marcado para revisión."
                        )

                    min_f_m, max_f_m = rango_fechas_permitidas()
                    fecha_def_m, dud_m_ui, raw_m_ui = sanear_fecha_ocr(datos.get("fecha_recibo", ""))
                    if datos.get("fecha_dudosa") or dud_m_ui:
                        cruda_m_txt = datos.get("fecha_ocr_cruda") or raw_m_ui
                        st.warning(
                            f"⚠️ La fecha detectada por OCR (`{cruda_m_txt}`) no es válida. "
                            f"Se dejó `{fecha_def_m.strftime('%Y-%m-%d')}` como referencia; selecciona la fecha real del recibo."
                        )

                    hash_img_m = hashlib.md5(raw_bytes).hexdigest()[:8]
                    with st.form(f"confirmar_recibo_{st.session_state.upload_key}_{hash_img_m}"):
                        f_recibo = st.date_input(
                            "Fecha del recibo",
                            value=fecha_def_m,
                            min_value=min_f_m,
                            max_value=max_f_m,
                            key=f"m_fec_{st.session_state.upload_key}_{hash_img_m}"
                        )
                        n_fac = st.text_input(
                            "Número de Factura / Recibo",
                            value=datos["n_factura"],
                            placeholder="Ej: VIA40654 o VID63955"
                        )
                        placa_leida = re.sub(
                            r"\s+",
                            "",
                            st.text_input(
                                "Placa detectada en el recibo",
                                value=datos["placa_recibo"],
                                placeholder=f"Ej: {placa_asig}"
                            )
                        ).upper()
                        valor = st.number_input("Valor Total ($ COP)", min_value=0, step=500, value=int(datos["valor"]))
                        obs = st.text_input("Observaciones (opcional)")
                        enviar = st.form_submit_button("Registrar Recibo", type="primary", use_container_width=True)

                        if enviar:
                            if valor <= 0 or not str(n_fac).strip() or not placa_leida:
                                st.error("Verifica que el valor sea mayor a 0 y que el número de factura y la placa no estén vacíos.")
                            else:
                                fac_limpia = normalizar_num_factura(n_fac)
                                motivos_rev = []
                                if placa_leida != placa_asig:
                                    motivos_rev.append(f"Placa recibo ({placa_leida}) distinta a asignada ({placa_asig})")
                                if not validado_dian:
                                    if es_pdf_up:
                                        motivos_rev.append("Factura PDF sin CUFE/QR DIAN")
                                    elif not datos["calidad_ok"]:
                                        motivos_rev.append("Lectura OCR incompleta (completado manualmente por mensajero)")
                                    else:
                                        motivos_rev.append("Sin código QR DIAN (extraído por OCR)")

                                estado_aud = "REVISION MANUAL" if motivos_rev else "APROBADO"
                                partes_obs = []
                                if es_pdf_up and not motivos_rev:
                                    partes_obs.append("[Factura Electrónica PDF | CUFE DIAN]")
                                elif es_pdf_up:
                                    partes_obs.append("[Factura Electrónica PDF]")
                                if motivos_rev:
                                    partes_obs.append(". ".join(motivos_rev) + ".")
                                if str(obs).strip():
                                    partes_obs.append(str(obs).strip())
                                obs_final = " ".join(partes_obs).strip()

                                dialogo_confirmar_recibo(
                                    {
                                        "fecha_recibo": f_recibo,
                                        "fac_limpia": fac_limpia,
                                        "placa_asig": placa_asig,
                                        "placa_leida": placa_leida,
                                        "valor": int(valor),
                                        "cufe_limpio": str(datos["cufe"]).strip(),
                                        "qr_detectado": bool(datos["qr_detectado"]),
                                        "motivos_rev": motivos_rev,
                                        "estado_aud": estado_aud,
                                        "obs": obs_final,
                                        "ext": ext_up,
                                        "mime_type": mime_up,
                                    },
                                    img_bytes,
                                    user
                                )

    todo_m = cargar_todo()
    df_rec_shared = todo_m["REGISTRO_RECIBOS"]
    df_con_shared = todo_m["CONSIGNACIONES"]
    df_usr_shared = todo_m["USUARIOS"]

    with tab2:
        df_rec = df_rec_shared
        if not df_rec.empty:
            df_usr_t2 = df_usr_shared
            idx_u_t2 = construir_indice_usuarios(df_usr_t2)
            usr_u_t2 = str(user["USUARIO"]).strip().upper()
            mask_t2 = [
                resolver_owner_movimiento(
                    r, idx_u_t2, col_usr="USUARIO", col_nom="MENSAJERO", col_pla="PLACA_ASIGNADA",
                    permitir_principal_compartida=False
                ) == usr_u_t2
                for _, r in df_rec.iterrows()
            ]
            mis_rec = df_rec[mask_t2]
            if not mis_rec.empty:
                cols = [c for c in ["ID_REGISTRO", "FECHA_RECIBO", "N_FACTURA", "PLACA_RECIBO", "VALOR", "ESTADO_AUDITORIA", "ESTADO_PAGO"] if c in mis_rec.columns]
                styler = mis_rec[cols].style.map(estilo_semaforo, subset=[c for c in ["ESTADO_AUDITORIA", "ESTADO_PAGO"] if c in cols])
                st.dataframe(styler, use_container_width=True, hide_index=True)

                st.markdown("**Ver soportes de un registro:**")
                c1, c2, c3 = st.columns([2, 1, 1])
                sel_id = c1.selectbox("Selecciona ID del recibo", mis_rec["ID_REGISTRO"].tolist(), key="m_ver_id")
                fila_sel = mis_rec[mis_rec["ID_REGISTRO"].astype(str) == str(sel_id)].iloc[0]
                if c2.button("👁️ Ver Mi Recibo", use_container_width=True):
                    mostrar_soporte_privado(fila_sel.get("LINK_FOTO_DRIVE", ""), f"Recibo {fila_sel['N_FACTURA']} ({fila_sel['FECHA_RECIBO']})")
                if c3.button("👁️ Ver Soporte Pago", use_container_width=True):
                    mostrar_soporte_privado(fila_sel.get("LINK_PAGO", ""), f"Comprobante de pago - Registro {sel_id}")
            else:
                st.info("Aún no tienes recibos registrados.")
        else:
            st.info("Aún no tienes recibos registrados.")

    with tab3:
        df_con = df_con_shared
        df_rec_m = df_rec_shared
        df_usr_m = df_usr_shared
        idx_u_m = construir_indice_usuarios(df_usr_m)
        usr_u = str(user["USUARIO"]).upper().strip()

        total_consig_u = 0
        total_reint_u = 0
        if not df_con.empty:
            mask_c_u = [
                resolver_owner_movimiento(
                    r, idx_u_m, col_usr="USUARIO", col_nom="MENSAJERO", col_pla="PLACA",
                    permitir_principal_compartida=False
                ) == usr_u
                for _, r in df_con.iterrows()
            ]
            mis_pagos = df_con[mask_c_u]
            if not mis_pagos.empty:
                for _, rp in mis_pagos.iterrows():
                    vp = a_numero(rp.get("VALOR_CONSIGNADO", 0))
                    if es_movimiento_reintegro(rp):
                        total_reint_u += abs(vp)
                    else:
                        total_consig_u += vp
        else:
            mis_pagos = pd.DataFrame()

        total_legalizado_u = 0
        if not df_rec_m.empty:
            mask_r_u = [
                (resolver_owner_movimiento(
                    r, idx_u_m, col_usr="USUARIO", col_nom="MENSAJERO", col_pla="PLACA_ASIGNADA",
                    permitir_principal_compartida=False
                ) == usr_u) and
                (str(r.get("ESTADO_AUDITORIA", "")).upper().strip() == "APROBADO")
                for _, r in df_rec_m.iterrows()
            ]
            mis_rec_ap = df_rec_m[mask_r_u]
            total_legalizado_u = sum(a_numero(v) for v in mis_rec_ap["VALOR"]) if not mis_rec_ap.empty else 0

        pend_legalizar_u = max(0, total_consig_u - total_reint_u - total_legalizado_u)

        m_c1, m_c2, m_c3, m_c4 = st.columns(4)
        m_c1.metric("🏦 Total Consignado", f"${total_consig_u:,.0f}")
        m_c2.metric("↩️ Reintegros Devueltos", f"${total_reint_u:,.0f}")
        m_c3.metric("✅ Legalizado (Aprobado)", f"${total_legalizado_u:,.0f}")
        m_c4.metric("⏳ Pendiente por Legalizar", f"${pend_legalizar_u:,.0f}")
        st.markdown("<br>", unsafe_allow_html=True)

        if not mis_pagos.empty:
            cols_c = [c for c in ["ID_PAGO", "FECHA_CONSIGNACION", "QUINCENA", "TIPO_MOVIMIENTO", "VALOR_CONSIGNADO", "ID_REGISTRO_RELACIONADO", "OBSERVACIONES"] if c in mis_pagos.columns]
            st.dataframe(mis_pagos[cols_c], use_container_width=True, hide_index=True)

            c1, c2 = st.columns([2, 1])
            sel_p = c1.selectbox("Selecciona ID de consignación", mis_pagos["ID_PAGO"].tolist(), key="m_ver_pago")
            fila_p = mis_pagos[mis_pagos["ID_PAGO"].astype(str) == str(sel_p)].iloc[0]
            if c2.button("👁️ Ver Comprobante", use_container_width=True):
                mostrar_soporte_privado(fila_p.get("LINK_COMPROBANTE", ""), f"Transferencia {sel_p} por ${a_numero(fila_p['VALOR_CONSIGNADO']):,.0f}")
        else:
            st.info("Aún no tienes consignaciones registradas.")

# ==============================================================================
# FRAGMENTO DE MONITOREO AUTOMÁTICO (PROTEGIDO CONTRA CORTES TEMPORALES)
# ==============================================================================
@st.fragment(run_every="120s")
def barra_metricas_en_vivo(es_admin_alerta=False):
    try:
        df_rec = cargar_hoja_sin_cache("REGISTRO_RECIBOS", mostrar_error=False, reintentos=1)
        buzon, err_buzon = consultar_buzon_drive()
    except Exception:
        st.caption("⏳ Sincronización automática en espera de respuesta de Google Sheets...")
        return

    pend_pago = (
        int((df_rec["ESTADO_PAGO"].fillna("").replace("", "PENDIENTE").astype(str).str.upper().str.strip() == "PENDIENTE").sum())
        if (not df_rec.empty and "ESTADO_PAGO" in df_rec.columns)
        else len(df_rec)
    )
    rev_man = (
        int((df_rec["ESTADO_AUDITORIA"].fillna("").astype(str).str.upper().str.strip() == "REVISION MANUAL").sum())
        if (not df_rec.empty and "ESTADO_AUDITORIA" in df_rec.columns)
        else 0
    )

    if es_admin_alerta:
        total_r = len(df_rec)
        if total_r > 0:
            ult = df_rec.iloc[-1]
            firma_r = (total_r, str(ult.get("ID_REGISTRO", "")))
            if st.session_state.ultimo_recibo_visto is None:
                st.session_state.ultimo_recibo_visto = firma_r
            elif firma_r != st.session_state.ultimo_recibo_visto:
                prev_n = st.session_state.ultimo_recibo_visto[0]
                diff = max(1, total_r - prev_n)
                nuevos = df_rec.tail(min(diff, 3))
                st.session_state.ultimo_recibo_visto = firma_r
                evs = [
                    {
                        "titulo": "⚠️ Revisión Manual" if str(r.get("ESTADO_AUDITORIA", "")).upper() == "REVISION MANUAL" else "Nuevo Recibo",
                        "detalle": f"{r.get('MENSAJERO', '')} · {r.get('N_FACTURA', '')} · ${a_numero(r.get('VALOR', 0)):,.0f}"
                    }
                    for _, r in nuevos.iterrows()
                ]
                st.session_state.alerta_nonce += 1
                st.session_state.alerta_escritorio_pendiente = (st.session_state.alerta_nonce, evs)
                limpiar_cache_datos(limpiar_archivos_drive=False)
                st.rerun(scope="app")

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("📥 En Buzón Transferencias", len(buzon))
    m2.metric("⏳ Recibos Pendientes Pago", pend_pago)
    m3.metric("⚠️ En Revisión Manual", rev_man)
    m4.metric("🕒 Última sincronización (COL)", ahora_colombia().strftime("%H:%M:%S"))
    if err_buzon:
        st.caption(f"⚠️ No se pudo leer `Buzon_Transferencias`: {err_buzon}")

# ==============================================================================
# VISTA GERENCIA (SOLO LECTURA — 1 SOLA LLAMADA cargar_todo())
# ==============================================================================
def vista_gerencia(user):
    st.markdown(
        f'<div class="corp-banner">'
        f'<h3>Panel Ejecutivo y Auditoría - Parqueaderos Envigado</h3>'
        f'<p>Sesión de consulta: <b>{user["NOMBRE_COMPLETO"]}</b> &nbsp;|&nbsp; Perfil: <b>GERENCIA (Solo Lectura)</b></p>'
        f'</div>',
        unsafe_allow_html=True
    )

    _, c_btn = st.columns([4, 1])
    with c_btn:
        if st.button("🔄 Sincronizar Ahora", type="primary", use_container_width=True):
            sincronizar_datos()

    todo = cargar_todo()
    df_users = todo["USUARIOS"]
    df_rec = todo["REGISTRO_RECIBOS"]
    df_con = todo["CONSIGNACIONES"]
    df_saldos = todo["SALDOS_ANTERIORES"]
    df_log = todo["TRAZABILIDAD"]
    df_caja = todo.get("CAJA_MOVIMIENTOS", pd.DataFrame())

    t_dash, t_liq, t_rec, t_log = st.tabs([
        "📈 Dashboard Ejecutivo",
        "📊 Liquidación y Matriz",
        "🔍 Recibos y Soportes",
        "📜 Trazabilidad"
    ])

    with t_dash:
        render_dashboard_ejecutivo(df_users, df_rec, df_con, df_saldos, df_log, df_caja=df_caja, user=user, permitir_editar_caja=False)

    with t_liq:
        render_liquidacion_y_matriz(df_users, df_rec, df_con, df_saldos, df_log)

    with t_rec:
        if df_rec.empty:
            st.info("No hay recibos registrados todavía.")
        else:
            cols_rec = [c for c in ["ID_REGISTRO", "FECHA_RECIBO", "MENSAJERO", "PLACA_ASIGNADA", "PLACA_RECIBO", "N_FACTURA", "VALOR", "ESTADO_AUDITORIA", "ESTADO_PAGO"] if c in df_rec.columns]
            styler = df_rec[cols_rec].style.map(estilo_semaforo, subset=[c for c in ["ESTADO_AUDITORIA", "ESTADO_PAGO"] if c in cols_rec])
            st.dataframe(styler, use_container_width=True, hide_index=True)

            st.markdown("**👁️ Auditoría visual de soportes:**")
            c1, c2, c3 = st.columns([2, 1, 1])
            id_ver = c1.selectbox("Selecciona ID Registro", df_rec["ID_REGISTRO"].tolist(), key="ger_ver_id")
            fila_v = df_rec[df_rec["ID_REGISTRO"].astype(str) == str(id_ver)].iloc[0]
            if c2.button("👁️ Ver Recibo", use_container_width=True):
                mostrar_soporte_privado(fila_v.get("LINK_FOTO_DRIVE", ""), f"Recibo {fila_v['N_FACTURA']} - {fila_v['MENSAJERO']}")
            if c3.button("👁️ Ver Soporte Pago", use_container_width=True):
                mostrar_soporte_privado(fila_v.get("LINK_PAGO", ""), f"Soporte Pago - ID {id_ver}")

    with t_log:
        if not df_log.empty:
            st.dataframe(df_log.iloc[::-1], use_container_width=True, height=500, hide_index=True)
        else:
            st.info("Aún no hay eventos registrados.")

# ==============================================================================
# VISTA ADMINISTRADOR (JULIETH / JAVIER — 1 SOLA LLAMADA cargar_todo())
# ==============================================================================
def vista_admin(user):
    st.markdown(
        f'<div class="corp-banner">'
        f'<h3>Panel de Control, Auditoría y Pagos - Envigado</h3>'
        f'<p>Operador: <b>{user["NOMBRE_COMPLETO"]}</b> &nbsp;|&nbsp; Control Integral de Parqueaderos SERGEM</p>'
        f'</div>',
        unsafe_allow_html=True
    )

    _, c_btn = st.columns([4, 1])
    with c_btn:
        if st.button("🔄 Sincronizar Ahora", type="primary", use_container_width=True):
            sincronizar_datos()

    barra_metricas_en_vivo(es_admin_alerta=True)
    st.markdown("<br>", unsafe_allow_html=True)

    if st.session_state.alerta_escritorio_pendiente is not None:
        nonce_al, evs_al = st.session_state.alerta_escritorio_pendiente
        for ev in evs_al:
            st.toast(f"🔔 **{ev['titulo']}**: {ev['detalle']}", icon="📥")
        disparar_alerta_escritorio_js(evs_al, nonce_al)
        st.session_state.alerta_escritorio_pendiente = None

    if st.session_state.ultimo_whatsapp:
        wa = st.session_state.ultimo_whatsapp
        with st.container(border=True):
            cw1, cw2 = st.columns([4, 1])
            with cw1:
                st.success(wa.get("titulo") or f"✅ Pago procesado para **{wa['nombre']}**.")
                if wa["url"]:
                    st.markdown(
                        f'<a href="{wa["url"]}" target="_blank" class="whatsapp-btn">📲 Notificar por WhatsApp a {wa["nombre"]}</a>',
                        unsafe_allow_html=True
                    )
                else:
                    st.warning(f"{wa['nombre']} aún no tiene celular en la columna H de USUARIOS.")
            with cw2:
                if st.button("Cerrar aviso", use_container_width=True):
                    st.session_state.ultimo_whatsapp = None
                    st.rerun()

    t_dash, t_pagos, t_subir_recibo, t_recibos, t_liq, t_log = st.tabs([
        "📈 Dashboard KPIs",
        "💳 Procesar Pagos (Buzón / Subida)",
        "📤 Subir Recibo Manual",
        "🔍 Recibos en la Nube",
        "📊 Liquidación y Matriz",
        "📜 Trazabilidad"
    ])

    todo = cargar_todo()
    df_users = todo["USUARIOS"]
    idx_users = construir_indice_usuarios(df_users)
    mensajeros = idx_users["mens_activos"]
    df_rec = todo["REGISTRO_RECIBOS"]
    df_con = todo["CONSIGNACIONES"]
    df_saldos = todo["SALDOS_ANTERIORES"]
    df_log = todo["TRAZABILIDAD"]
    df_caja = todo.get("CAJA_MOVIMIENTOS", pd.DataFrame())

    with t_dash:
        render_dashboard_ejecutivo(df_users, df_rec, df_con, df_saldos, df_log, df_caja=df_caja, user=user, permitir_editar_caja=True)

    # --------------------------------------------------------------------------
    # TAB 2: PROCESAR PAGOS (CON CONFIRMACIÓN Y ANTI-DOBLE CLIC)
    # --------------------------------------------------------------------------
    with t_pagos:
        if st.session_state.msg_cruce_pagos:
            tipo_msg, txt_msg = st.session_state.msg_cruce_pagos
            if tipo_msg == "success":
                st.success(txt_msg)
            else:
                st.info(txt_msg)
            st.session_state.msg_cruce_pagos = None

        c_cr1, c_cr2 = st.columns([2.2, 1])
        with c_cr1:
            btn_cruzar_now = st.button("🔄 Cruzar Anticipos Pendientes Ahora", use_container_width=True)
        with c_cr2:
            btn_reconciliar_todo = st.button("⚡ Conciliar Saldos (Auto)", use_container_width=True, help="Cruza automáticamente recibos aprobados pendientes usando excedentes de consignaciones y anticipos.")
        if btn_cruzar_now or btn_reconciliar_todo:
            with st.spinner("Buscando y cruzando recibos aprobados contra anticipos y saldos a favor..."):
                res_c = conciliar_anticipos_backend(user["USUARIO"], user["ROL"])
            if res_c.get("ok"):
                cant = res_c.get("cruzados", 0)
                pend_rev = 0
                if not df_rec.empty and "ESTADO_AUDITORIA" in df_rec.columns:
                    est_pag_s = df_rec["ESTADO_PAGO"].replace("", "PENDIENTE") if "ESTADO_PAGO" in df_rec.columns else pd.Series(["PENDIENTE"] * len(df_rec))
                    pend_rev = int(((df_rec["ESTADO_AUDITORIA"].astype(str).str.upper().str.strip() == "REVISION MANUAL") & (est_pag_s.astype(str).str.upper().str.strip() != "PAGADO")).sum())
                nota_rev = (
                    f" Nota: hay **{pend_rev}** recibo(s) en **REVISION MANUAL** pendientes; apruébalos con nota en **🔍 Recibos en la Nube** para cruzarlos."
                    if pend_rev > 0 else ""
                )
                omit_list = res_c.get("omitidos", []) or []
                nota_omit = f" ({len(omit_list)} omitido(s) por placa compartida sin USUARIO)" if omit_list else ""
                if cant > 0:
                    st.session_state.msg_cruce_pagos = (
                        "success",
                        f"✅ Se cruzaron automáticamente **{cant}** recibo(s): " + " | ".join(res_c.get("detalle", [])) + nota_rev + nota_omit
                    )
                    limpiar_cache_datos()
                    st.rerun()
                else:
                    st.session_state.msg_cruce_pagos = (
                        "info",
                        "No se encontraron recibos aprobados pendientes que coincidan con un anticipo o saldo a favor disponible." + nota_rev
                    )
                    st.rerun()
            else:
                st.error(f"No se pudo completar la conciliación: {res_c.get('error')}")

        st.markdown("---")

        res_caja_pag = calcular_resumen_caja(obtener_quincena(hoy_colombia()), df_caja, df_con)
        if res_caja_pag["tiene_caja_global"]:
            estado_cj_ico = "⚠️" if res_caja_pag["saldo_actual"] < 0 else "💼"
            st.caption(
                f"{estado_cj_ico} **Caja `{res_caja_pag['quincena']}`:** "
                f"Disponible **${res_caja_pag['disponible_total']:,.0f}** · "
                f"Consignado neto **${res_caja_pag['salidas_netas_q']:,.0f}** · "
                f"**Saldo restante: ${res_caja_pag['saldo_actual']:,.0f}**"
            )

        archivos_buzon, err_buzon_tab = consultar_buzon_drive()

        c_bz_info, c_bz_btn = st.columns([3.2, 1])
        with c_bz_info:
            if err_buzon_tab:
                st.error(f"⚠️ Error leyendo `Buzon_Transferencias`: {err_buzon_tab}")
            elif archivos_buzon:
                st.success(f"📥 Hay **{len(archivos_buzon)}** comprobante(s) pendiente(s) en `Buzon_Transferencias`.")
            else:
                st.info("📭 No hay comprobantes pendientes en `Buzon_Transferencias` por ahora.")
        with c_bz_btn:
            if st.button("🔄 Refrescar buzón", use_container_width=True, key="btn_refrescar_buzon"):
                consultar_buzon_drive.clear()
                obtener_archivo_privado.clear()
                st.rerun()

        idx_origen_def = 0 if archivos_buzon else 1
        origen = st.radio(
            "¿De dónde deseas tomar el comprobante?",
            [
                "📥 Desde Buzón de Drive",
                "📤 Subir comprobante manualmente",
                "💵 Reintegro en efectivo (sin comprobante)"
            ],
            index=idx_origen_def,
            horizontal=True,
            key=f"origen_pago_{st.session_state.pago_key}_{1 if archivos_buzon else 0}"
        )

        img_bytes = None
        nombre_orig = ""
        es_pdf = False
        file_id_buzon = None
        es_modo_efectivo = (origen == "💵 Reintegro en efectivo (sin comprobante)")

        if origen == "📥 Desde Buzón de Drive":
            if not archivos_buzon:
                st.info("No hay comprobantes pendientes en **Buzon_Transferencias**. Comparte uno desde tu banco a Drive o usa **📤 Subir comprobante manualmente**.")
            else:
                opciones_buzon = [f"{a['nombre']} ({a['fecha']})" for a in archivos_buzon]
                idx_sel = st.selectbox("Selecciona el comprobante para previsualizar y cruzar:", range(len(archivos_buzon)), format_func=lambda i: opciones_buzon[i])
                archivo_actual = archivos_buzon[idx_sel]
                file_id_buzon = archivo_actual["id"]
                nombre_orig = archivo_actual["nombre"]
                es_pdf = "pdf" in archivo_actual.get("mime_type", "").lower() or nombre_orig.lower().endswith(".pdf")

                with st.spinner("Cargando vista previa y leyendo comprobante con OCR..."):
                    try:
                        res_file = obtener_archivo_privado(file_id_buzon)
                        if res_file.get("ok"):
                            img_bytes = base64.b64decode(res_file["base64"])
                        else:
                            st.error(f"No se pudo abrir el comprobante seleccionado: {res_file.get('error', 'Error desconocido')}")
                    except Exception as e_dl:
                        st.error(f"Error descargando la vista previa desde Drive: {e_dl}")
        elif origen == "📤 Subir comprobante manualmente":
            archivo_up = st.file_uploader(
                "Sube el comprobante de transferencia o reintegro (Imagen o PDF)",
                type=["jpg", "jpeg", "png", "webp", "pdf"],
                key=f"up_pago_{st.session_state.pago_key}"
            )
            if archivo_up is not None:
                img_bytes = archivo_up.getvalue()
                nombre_orig = archivo_up.name
                es_pdf = nombre_orig.lower().endswith(".pdf")

        if img_bytes is not None or es_modo_efectivo:
            if es_modo_efectivo:
                datos_tr = {
                    "valor": 0,
                    "referencia": "",
                    "fecha": hoy_colombia().strftime("%Y-%m-%d"),
                    "canal": "Efectivo",
                    "celular_detectado": "",
                    "destinatario_texto": "",
                    "cuentas_prioritarias": [],
                    "cuentas_todas": [],
                }
            elif es_pdf:
                with st.spinner("Leyendo datos del comprobante PDF..."):
                    datos_tr = analizar_comprobante_transferencia_pdf(img_bytes)
            else:
                datos_tr = analizar_comprobante_transferencia(img_bytes)

            col_prev, col_form = st.columns([1, 1.35])
            with col_prev:
                if es_modo_efectivo:
                    st.info("💵 **Reintegro en efectivo**: no requiere imagen adjunta. Verifica el valor devuelto, la fecha y el mensajero.")
                elif es_pdf:
                    prev_tr_png = renderizar_pdf_preview(img_bytes)
                    if prev_tr_png:
                        st.image(prev_tr_png, caption=f"Vista previa PDF ({nombre_orig})", use_container_width=True)
                    else:
                        st.info(f"📄 Documento PDF cargado: **{nombre_orig}**")
                else:
                    st.image(img_bytes, caption=f"Vista previa ({datos_tr['canal']})", use_container_width=True)

            with col_form:
                k_suf = "EFEC" if es_modo_efectivo else (file_id_buzon or st.session_state.pago_key)
                if idx_users["mens_todos"].empty:
                    st.warning("No hay mensajeros válidos registrados en la hoja USUARIOS.")
                else:
                    # Detectar coincidencia con cuentas/celulares primero para poder sugerir Reintegro si apunta a ADMIN
                    usrs_activos_lista = [str(u).strip().upper() for u in mensajeros["USUARIO"].tolist()] if not mensajeros.empty else []
                    det_match = detectar_mensajero_comprobante(datos_tr, df_users, usrs_activos_lista) if not es_modo_efectivo else {
                        "usr_match": None, "metodo": "", "token_match": "", "alerta": "",
                        "detalle_alerta": "", "sugerir_reintegro": True, "motivo_reintegro": ""
                    }

                    opciones_tipo_mov = [
                        "Pago de recibo(s) pendiente(s)",
                        "Anticipo / Adelanto",
                        "Reintegro / Devolución a SERGEM"
                    ]
                    idx_tipo_ini = 2 if (es_modo_efectivo or det_match.get("sugerir_reintegro")) else 0
                    tipo_mov = st.radio(
                        "Tipo de movimiento:",
                        opciones_tipo_mov,
                        index=idx_tipo_ini,
                        horizontal=True,
                        key=f"tipo_mov_sel_{k_suf}"
                    )
                    es_reintegro = (tipo_mov == "Reintegro / Devolución a SERGEM")

                    if det_match.get("sugerir_reintegro") and det_match.get("motivo_reintegro") and not es_modo_efectivo:
                        st.info(f"↩️ Posible **Reintegro** detectado: {det_match['motivo_reintegro']}. Selecciona el mensajero que devolvió el dinero.")

                    incluir_inactivos = st.checkbox(
                        "Incluir mensajeros inactivos (para reintegros o cierres de retiro)",
                        value=es_reintegro,
                        key=f"inc_inact_{k_suf}_{'R' if es_reintegro else 'P'}"
                    )

                    base_mens = idx_users["mens_todos"] if incluir_inactivos else mensajeros
                    if base_mens.empty:
                        st.warning("No hay mensajeros disponibles con ese filtro.")
                    else:
                        mens_orden = base_mens.sort_values("NOMBRE_COMPLETO").reset_index(drop=True)
                        lista_usrs_p = [str(u).strip().upper() for u in mens_orden["USUARIO"].tolist()]
                        mapa_etq_p = {}
                        for _, r_m in mens_orden.iterrows():
                            u_key = str(r_m["USUARIO"]).strip().upper()
                            lbl_base = etiqueta_mensajero_select(r_m, idx_users["placas_compartidas"])
                            if str(r_m.get("ESTADO", "ACTIVO")).upper().strip() != "ACTIVO":
                                lbl_base += " · INACTIVO"
                            mapa_etq_p[u_key] = lbl_base

                        # En modo Pago/Anticipo, validar también contra la lista visible (incluye INACTIVO si se activó la casilla)
                        usr_sugerido = None
                        if not es_reintegro and not es_modo_efectivo:
                            det_vis = detectar_mensajero_comprobante(datos_tr, df_users, lista_usrs_p)
                            if det_vis["usr_match"] in lista_usrs_p:
                                usr_sugerido = det_vis["usr_match"]
                                st.success(
                                    f"✅ Mensajero detectado por **{det_vis['metodo']}** "
                                    f"(`{det_vis['token_match']}`): **{mapa_etq_p[usr_sugerido]}**"
                                )
                            elif det_vis["alerta"] == "ambiguo":
                                st.warning(f"⚠️ {det_vis['detalle_alerta']}")
                            elif det_vis["alerta"] == "inactivo":
                                st.warning(f"⚠️ {det_vis['detalle_alerta']} Marca **Incluir mensajeros inactivos** si necesitas seleccionarlo.")
                            elif not det_vis.get("sugerir_reintegro"):
                                toks_leidos = datos_tr.get("cuentas_prioritarias") or datos_tr.get("cuentas_todas") or []
                                if toks_leidos:
                                    st.warning(
                                        f"⚠️ No se encontró coincidencia en `CUENTA AHORROS/ NEQUI/ LLAVE` ni `CELULAR` "
                                        f"para: `{', '.join(toks_leidos[:4])}`. Selecciónalo manualmente."
                                    )
                                else:
                                    st.info("ℹ️ No se detectó cuenta/celular legible en el comprobante. Selecciona manualmente el mensajero.")

                        opciones_sel_usr = [""] + lista_usrs_p
                        idx_mens = opciones_sel_usr.index(usr_sugerido) if usr_sugerido else 0
                        etiqueta_sel = "Mensajero que devuelve el dinero (reintegro)" if es_reintegro else "Mensajero destinatario"
                        sel_usr_b = st.selectbox(
                            etiqueta_sel,
                            options=opciones_sel_usr,
                            index=idx_mens,
                            format_func=lambda u: "— Selecciona un mensajero —" if u == "" else mapa_etq_p[u],
                            key=f"pago_mens_{k_suf}_{'R' if es_reintegro else 'P'}_{'ALL' if incluir_inactivos else 'ACT'}"
                        )

                        sel_mens_b = ""
                        usr_m = ""
                        placa_m = ""
                        cel_m = ""
                        sel_vincs = []
                        mapa_rec = {}
                        descontar_anticipos = True
                        id_pago_origen = ""

                        if sel_usr_b == "":
                            st.caption("Selecciona el mensajero en la lista antes de confirmar.")
                        else:
                            m_info = mens_orden[mens_orden["USUARIO"].astype(str).str.strip().str.upper() == sel_usr_b].iloc[0]
                            sel_mens_b = str(m_info["NOMBRE_COMPLETO"]).strip()
                            usr_m = str(m_info["USUARIO"]).strip().upper()
                            placa_m = str(m_info["PLACA_ASIGNADA"]).strip().upper()
                            cel_m = m_info["CELULAR"] if "CELULAR" in m_info else ""

                            if placa_m in idx_users["placas_compartidas"]:
                                st.caption(f"ℹ️ Placa compartida **`{placa_m}`**: este movimiento quedará asignado exclusivamente al usuario **`{usr_m}`** ({sel_mens_b}).")

                            if es_reintegro:
                                # Mostrar saldo pendiente actual y anticipos abiertos del mensajero
                                q_reint_preview = obtener_quincena(hoy_colombia())
                                try:
                                    q_reint_preview = obtener_quincena(datetime.strptime(datos_tr["fecha"], "%Y-%m-%d").date())
                                except Exception:
                                    pass
                                liq_tmp = calcular_liquidacion_dinamica(q_reint_preview, df_users, df_rec, df_con, df_saldos)
                                fila_liq_u = liq_tmp[liq_tmp["USUARIO"] == usr_m] if not liq_tmp.empty else pd.DataFrame()
                                if not fila_liq_u.empty:
                                    r_lu = fila_liq_u.iloc[0]
                                    st.info(
                                        f"📊 Estado en `{q_reint_preview}`: "
                                        f"Consignado **${int(r_lu['CONSIGNADO']):,.0f}** · "
                                        f"Reintegros **${int(r_lu['REINTEGROS']):,.0f}** · "
                                        f"Recibos aprobados **${int(r_lu['PARQUEADERO']):,.0f}** · "
                                        f"Pendiente por legalizar **${int(r_lu['PEND_LEGALIZAR']):,.0f}**"
                                    )

                                df_abiertos = obtener_saldos_disponibles_df(
                                    df_con, placa=placa_m, usuario_titular=usr_m, idx_users=idx_users
                                )
                                if not df_abiertos.empty:
                                    descontar_anticipos = st.checkbox(
                                        "Descontar este reintegro de los anticipos/saldos a favor abiertos de este mensajero",
                                        value=True,
                                        key=f"reint_desc_{k_suf}_{usr_m}"
                                    )
                                    if descontar_anticipos:
                                        opts_ori = ["AUTO"] + [str(x).strip() for x in df_abiertos["ID_PAGO"].tolist()]
                                        mapa_ori = {"AUTO": "Automático (primer saldo disponible)"}
                                        for _, s_r in df_abiertos.iterrows():
                                            pid_s = str(s_r["ID_PAGO"]).strip()
                                            mapa_ori[pid_s] = f"{pid_s} | {s_r.get('FECHA_CONSIGNACION', '')} | Disp: ${int(s_r['SALDO_DISPONIBLE']):,.0f} | {s_r.get('OBSERVACIONES', '')}"
                                        sel_ori = st.selectbox(
                                            "Anticipo/saldo origen (opcional):",
                                            options=opts_ori,
                                            format_func=lambda x: mapa_ori[x],
                                            key=f"reint_ori_{k_suf}_{usr_m}"
                                        )
                                        id_pago_origen = "" if sel_ori == "AUTO" else sel_ori
                                else:
                                    descontar_anticipos = False
                                    st.caption("ℹ️ No hay filas con `ANTICIPO_GENERAL` o `Saldo a favor` abierto; el reintegro se registrará directamente en negativo para dejar su liquidación en paz y salvo.")
                            elif tipo_mov == "Pago de recibo(s) pendiente(s)":
                                opciones_vinc = []
                                if not df_rec.empty:
                                    est_pag_col = (
                                        df_rec["ESTADO_PAGO"].fillna("").replace("", "PENDIENTE").astype(str).str.upper().str.strip()
                                        if "ESTADO_PAGO" in df_rec.columns else pd.Series(["PENDIENTE"] * len(df_rec), index=df_rec.index)
                                    )
                                    mask_rec_m = [
                                        (resolver_owner_movimiento(
                                            r, idx_users, col_usr="USUARIO", col_nom="MENSAJERO", col_pla="PLACA_ASIGNADA",
                                            permitir_principal_compartida=False
                                        ) == usr_m) and
                                        (est_pag_col.loc[i_r] == "PENDIENTE")
                                        for i_r, r in df_rec.iterrows()
                                    ]
                                    rec_m = df_rec[mask_rec_m]
                                    for _, r in rec_m.iterrows():
                                        lbl = f"{r['ID_REGISTRO']} | {r['FECHA_RECIBO']} | {r['N_FACTURA']} | ${a_numero(r['VALOR']):,.0f}"
                                        opciones_vinc.append(lbl)
                                        mapa_rec[lbl] = r

                                if opciones_vinc:
                                    sel_vincs = st.multiselect(
                                        "Selecciona uno o varios recibos pendientes a cruzar:",
                                        options=opciones_vinc,
                                        default=opciones_vinc[:1],
                                        key=f"pago_vinc_{k_suf}_{usr_m}"
                                    )
                                    if sel_vincs:
                                        cols_prev = st.columns(min(len(sel_vincs), 3))
                                        for idx_pv, lbl_pv in enumerate(sel_vincs[:3]):
                                            r_pv = mapa_rec[lbl_pv]
                                            if cols_prev[idx_pv].button(
                                                f"👁️ Ver Recibo {r_pv['N_FACTURA']}",
                                                key=f"btn_pv_{k_suf}_{r_pv['ID_REGISTRO']}",
                                                use_container_width=True
                                            ):
                                                mostrar_soporte_privado(
                                                    r_pv.get("LINK_FOTO_DRIVE", ""),
                                                    f"Recibo {r_pv['N_FACTURA']} | {r_pv['FECHA_RECIBO']} | ${a_numero(r_pv['VALOR']):,.0f}"
                                                )
                                else:
                                    st.info("ℹ️ Este mensajero no tiene recibos pendientes por pagar. El movimiento se registrará automáticamente como **ANTICIPO GENERAL**.")
                            else:
                                st.info("ℹ️ Este movimiento se registrará como **ANTICIPO GENERAL** (adelanto a favor del mensajero).")

                        c1, c2 = st.columns(2)
                        lbl_val = "Valor Reintegrado ($ COP)" if es_reintegro else "Valor Transferido ($ COP)"
                        lbl_fec = "Fecha Reintegro" if es_reintegro else "Fecha Transferencia"
                        val_tr = c1.number_input(lbl_val, min_value=0, step=500, value=int(datos_tr["valor"]), key=f"pago_val_{k_suf}")
                        min_f_tr, max_f_tr = rango_fechas_permitidas()
                        fec_def_tr, dud_tr_ui, raw_tr_ui = sanear_fecha_ocr(datos_tr.get("fecha", ""))
                        if datos_tr.get("fecha_dudosa") or dud_tr_ui:
                            cruda_tr_txt = datos_tr.get("fecha_ocr_cruda") or raw_tr_ui
                            st.warning(
                                f"⚠️ La fecha leída en el comprobante (`{cruda_tr_txt}`) no es válida. "
                                f"Se dejó `{fec_def_tr.strftime('%Y-%m-%d')}` como referencia; verifícala antes de confirmar."
                            )
                        f_tr = c2.date_input(
                            lbl_fec,
                            value=fec_def_tr,
                            min_value=min_f_tr,
                            max_value=max_f_tr,
                            key=f"pago_fec_{k_suf}"
                        )
                        ref_tr = st.text_input("N° Comprobante / Referencia" + (" (opcional si fue efectivo)" if es_modo_efectivo else ""), value=datos_tr["referencia"], key=f"pago_ref_{k_suf}").strip()
                        obs_default = (
                            f"[REINTEGRO] {datos_tr['canal']}" + (f" Ref: {datos_tr['referencia']}" if datos_tr["referencia"] else "")
                            + (f" | Destino: {datos_tr['destinatario_texto']}" if datos_tr.get("destinatario_texto") else "")
                            if es_reintegro
                            else (f"{datos_tr['canal']} Ref: {datos_tr['referencia']}" if datos_tr["referencia"] else datos_tr["canal"])
                        )
                        obs_tr = st.text_input("Observaciones", value=obs_default, key=f"pago_obs_{k_suf}_{'R' if es_reintegro else 'P'}")

                        if (not es_reintegro) and sel_vincs:
                            total_recibos_sel = sum(limpiar_valor_cop(mapa_rec[lbl]["VALOR"]) for lbl in sel_vincs)
                            dif = val_tr - total_recibos_sel
                            if dif > 0:
                                st.warning(f"⚠️ **Transferencia MAYOR a los recibos (${total_recibos_sel:,.0f}):** Excedente de **${dif:,.0f}** (Saldo a Favor).")
                            elif dif < 0:
                                st.error(f"⚠️ **Transferencia MENOR a los recibos (${total_recibos_sel:,.0f}):** Faltan **${abs(dif):,.0f}** (Saldo en Contra).")
                            else:
                                st.success(f"✅ El valor transferido coincide exactamente con los recibos seleccionados (${total_recibos_sel:,.0f}).")

                        txt_confirmar = "↩️ Registrar Reintegro" if es_reintegro else "✅ Confirmar Pago y Archivar Soporte"
                        if st.button(txt_confirmar, type="primary", use_container_width=True):
                            if not sel_usr_b:
                                st.error("Selecciona primero el mensajero antes de guardar.")
                            elif val_tr <= 0:
                                st.error("El valor debe ser mayor a 0.")
                            else:
                                ids_rel = [lbl.split(" | ")[0] for lbl in sel_vincs]
                                if es_reintegro:
                                    id_reg_rel_str = "REINTEGRO_SALDO"
                                    tipo_mov_col = "REINTEGRO"
                                    detalle_wa = "a reintegro de saldo de parqueaderos"
                                elif ids_rel:
                                    id_reg_rel_str = ", ".join(ids_rel)
                                    tipo_mov_col = "CONSIGNACION"
                                    facs = ", ".join(str(mapa_rec[lbl]["N_FACTURA"]) for lbl in sel_vincs)
                                    detalle_wa = f"a los recibos ({facs})" if len(sel_vincs) > 1 else f"al recibo {facs}"
                                else:
                                    id_reg_rel_str = "ANTICIPO_GENERAL"
                                    tipo_mov_col = "ANTICIPO"
                                    detalle_wa = "a anticipo de parqueaderos"

                                dialogo_confirmar_pago(
                                    {
                                        "sel_mens_b": sel_mens_b,
                                        "usr_m": usr_m,
                                        "placa_m": placa_m,
                                        "cel_m": cel_m,
                                        "val_tr": int(val_tr),
                                        "f_tr": f_tr,
                                        "ref_tr": ref_tr,
                                        "obs_tr": obs_tr,
                                        "ids_rel": ids_rel,
                                        "id_reg_rel_str": id_reg_rel_str,
                                        "excedente_pago": max(0, int(val_tr) - int(total_recibos_sel)) if ((not es_reintegro) and sel_vincs) else 0,
                                        "detalle_wa": detalle_wa,
                                        "nombre_orig": nombre_orig,
                                        "file_id_buzon": file_id_buzon,
                                        "es_reintegro": es_reintegro,
                                        "tipo_mov_col": tipo_mov_col,
                                        "descontar_anticipos": descontar_anticipos,
                                        "id_pago_origen": id_pago_origen,
                                    },
                                    img_bytes,
                                    user
                                )

    # --------------------------------------------------------------------------
    # TAB 3: SUBIR RECIBO MANUAL (CONTINGENCIA ADMIN)
    # --------------------------------------------------------------------------
    with t_subir_recibo:
        if st.session_state.msg_exito_recibo_admin:
            st.success(st.session_state.msg_exito_recibo_admin)
            st.session_state.msg_exito_recibo_admin = None

        st.info(
            "Carga de contingencia: usa esta opción cuando un mensajero no pueda subir sus recibos "
            "(por ejemplo, celular sin memoria, fallas de red o cámara dañada). "
            "El recibo quedará registrado directamente en el historial y la liquidación del mensajero seleccionado."
        )

        if mensajeros.empty:
            st.warning("No hay mensajeros activos registrados en la hoja USUARIOS.")
        else:
            mens_rec_ord = mensajeros.sort_values("NOMBRE_COMPLETO").reset_index(drop=True)
            lista_usrs_rec = [str(u).strip().upper() for u in mens_rec_ord["USUARIO"].tolist()]
            mapa_etq_rec = {
                str(r["USUARIO"]).strip().upper(): etiqueta_mensajero_select(r, idx_users["placas_compartidas"])
                for _, r in mens_rec_ord.iterrows()
            }
            idx_mens_def = 0
            if st.session_state.ultimo_mensajero_recibo_admin in lista_usrs_rec:
                idx_mens_def = lista_usrs_rec.index(st.session_state.ultimo_mensajero_recibo_admin)

            c_sel_m, c_info_m = st.columns([1.8, 1.2])
            sel_usr_rec = c_sel_m.selectbox(
                "👤 Mensajero al que pertenece el recibo:",
                options=lista_usrs_rec,
                index=idx_mens_def,
                format_func=lambda u: mapa_etq_rec[u],
                key=f"adm_rec_mens_{st.session_state.recibo_admin_key}"
            )
            m_info_rec = mens_rec_ord[mens_rec_ord["USUARIO"].astype(str).str.strip().str.upper() == sel_usr_rec].iloc[0].to_dict()
            sel_mens_rec = str(m_info_rec["NOMBRE_COMPLETO"]).strip()
            usr_asig_rec = str(m_info_rec["USUARIO"]).upper().strip()
            placa_asig_rec = str(m_info_rec["PLACA_ASIGNADA"]).upper().strip()
            vehiculo_rec = str(m_info_rec.get("TIPO_VEHICULO", "")).strip()
            with c_info_m:
                st.markdown("<div style='height: 28px;'></div>", unsafe_allow_html=True)
                st.caption(f"Placa: **`{placa_asig_rec}`** &nbsp;|&nbsp; Usuario: **`{usr_asig_rec}`** &nbsp;|&nbsp; Vehículo: **`{vehiculo_rec}`**")

            archivo_rec_adm = st.file_uploader(
                "Sube la foto o PDF del recibo de parqueadero",
                type=["jpg", "jpeg", "png", "webp", "pdf"],
                key=f"up_recibo_adm_{st.session_state.recibo_admin_key}"
            )

            if archivo_rec_adm is not None:
                raw_bytes_adm = archivo_rec_adm.getvalue()
                nombre_orig_adm = archivo_rec_adm.name
                ext_orig_adm = nombre_orig_adm.rsplit(".", 1)[-1].lower() if "." in nombre_orig_adm else "jpg"
                es_pdf_adm = (ext_orig_adm == "pdf")
                mime_map = {
                    "pdf": "application/pdf",
                    "png": "image/png",
                    "webp": "image/webp",
                    "jpg": "image/jpeg",
                    "jpeg": "image/jpeg",
                }
                mime_orig_adm = mime_map.get(ext_orig_adm, "image/jpeg")
                img_bytes_adm, ext_adm, mime_adm = (
                    (raw_bytes_adm, ext_orig_adm, mime_orig_adm)
                    if es_pdf_adm
                    else optimizar_imagen_subida(raw_bytes_adm, ext_orig_adm, mime_orig_adm)
                )

                col_img_adm, col_form_adm = st.columns([1, 1.3])
                with col_img_adm:
                    if es_pdf_adm:
                        prev_png_adm = renderizar_pdf_preview(img_bytes_adm)
                        if prev_png_adm:
                            st.image(prev_png_adm, caption=f"Vista previa PDF ({nombre_orig_adm})", use_container_width=True)
                        else:
                            st.info(f"📄 Documento PDF cargado: **{nombre_orig_adm}**")
                    else:
                        st.image(img_bytes_adm, caption=f"Vista previa ({nombre_orig_adm})", use_container_width=True)

                with col_form_adm:
                    datos_adm = {
                        "n_factura": "",
                        "fecha_recibo": hoy_colombia().strftime("%Y-%m-%d"),
                        "valor": 0,
                        "cufe": "",
                        "placa_recibo": "",
                        "qr_detectado": False,
                        "calidad_ok": False
                    }
                    if es_pdf_adm:
                        with st.spinner("Leyendo factura electrónica PDF y extrayendo datos..."):
                            try:
                                datos_adm = analizar_recibo_pdf(img_bytes_adm)
                            except Exception:
                                st.warning("⚠️ No se pudo ejecutar la lectura automática en este PDF. Ingresa los datos manualmente.")
                    else:
                        with st.spinner("Analizando QR DIAN y extrayendo datos..."):
                            try:
                                datos_adm = analizar_recibo(img_bytes_adm)
                            except Exception:
                                st.warning("⚠️ No se pudo ejecutar la lectura automática en esta imagen. Ingresa los datos manualmente.")

                    tiene_cufe_adm = bool(str(datos_adm.get("cufe", "")).strip())
                    if datos_adm.get("es_transferencia_detectada"):
                        st.error("🚫 Esta imagen parece un **comprobante de transferencia bancaria o Nequi (pago o reintegro)**, NO un recibo de parqueadero. Cárgalo en la pestaña **💳 Procesar Pagos (Buzón / Subida)** para no alterar la liquidación.")
                    if es_pdf_adm and datos_adm.get("dependencia_faltante"):
                        st.warning("📄 PDF cargado: instala `pypdf` en `requirements.txt` para lectura automática. Mientras tanto ingresa los datos manualmente.")
                    elif datos_adm["qr_detectado"]:
                        st.success("✅ Código QR DIAN leído correctamente.")
                    elif es_pdf_adm and tiene_cufe_adm and datos_adm["calidad_ok"]:
                        st.success("✅ Factura Electrónica PDF leída y validada con CUFE DIAN.")
                    elif datos_adm["calidad_ok"]:
                        st.warning("⚠️ No se detectó QR/CUFE, pero se extrajeron datos automáticamente. Verifica los campos.")
                    else:
                        st.warning("⚠️ No se pudo extraer toda la información automáticamente. Puedes digitar o corregir los campos manualmente.")

                    if datos_adm["placa_recibo"] and datos_adm["placa_recibo"] != placa_asig_rec:
                        st.warning(
                            f"⚠️ Atención: La placa detectada ({datos_adm['placa_recibo']}) es diferente a la placa asignada "
                            f"de {sel_mens_rec} ({placa_asig_rec})."
                        )

                    min_f_adm, max_f_adm = rango_fechas_permitidas()
                    fecha_def_adm, dud_adm_ui, raw_adm_ui = sanear_fecha_ocr(datos_adm.get("fecha_recibo", ""))
                    if datos_adm.get("fecha_dudosa") or dud_adm_ui:
                        cruda_adm_txt = datos_adm.get("fecha_ocr_cruda") or raw_adm_ui
                        st.warning(
                            f"⚠️ La fecha detectada por OCR (`{cruda_adm_txt}`) no es válida. "
                            f"Se dejó `{fecha_def_adm.strftime('%Y-%m-%d')}` como referencia; selecciona la fecha real del recibo."
                        )

                    motivos_base = []
                    if es_pdf_adm:
                        if not datos_adm["qr_detectado"] and not tiene_cufe_adm:
                            motivos_base.append("Soporte PDF (sin CUFE/QR DIAN detectado)")
                    elif not datos_adm["qr_detectado"]:
                        motivos_base.append("Sin código QR DIAN (carga manual admin)")

                    placa_difiere_ocr = bool(datos_adm["placa_recibo"] and datos_adm["placa_recibo"] != placa_asig_rec)
                    idx_est_def = 1 if (motivos_base or placa_difiere_ocr) else 0

                    hash_img_adm = hashlib.md5(img_bytes_adm).hexdigest()[:8]
                    with st.form(f"form_recibo_admin_{st.session_state.recibo_admin_key}_{usr_asig_rec}_{hash_img_adm}"):
                        c_r1, c_r2 = st.columns(2)
                        f_rec_adm = c_r1.date_input(
                            "Fecha del recibo",
                            value=fecha_def_adm,
                            min_value=min_f_adm,
                            max_value=max_f_adm,
                            key=f"adm_fec_{st.session_state.recibo_admin_key}_{usr_asig_rec}_{hash_img_adm}"
                        )
                        val_adm = c_r2.number_input("Valor Total ($ COP)", min_value=0, step=500, value=int(datos_adm["valor"]))

                        c_r3, c_r4 = st.columns(2)
                        n_fac_adm = c_r3.text_input("Número de Factura / Recibo", value=datos_adm["n_factura"])
                        placa_leida_adm = re.sub(
                            r"\s+",
                            "",
                            c_r4.text_input(
                                "Placa en el recibo",
                                value=datos_adm["placa_recibo"],
                                placeholder=f"Ej: {placa_asig_rec}"
                            )
                        ).upper()

                        motivo_carga = st.selectbox(
                            "Motivo de la carga manual:",
                            [
                                "Celular del mensajero sin memoria / almacenamiento lleno",
                                "Falla de red / datos móviles del mensajero",
                                "Equipo dañado o sin cámara funcional",
                                "Soporte recibido por WhatsApp / correo",
                                "Otro (especificar en observaciones)"
                            ]
                        )

                        estado_aud_adm = st.selectbox(
                            "Estado inicial de auditoría:",
                            ["APROBADO", "REVISION MANUAL"],
                            index=idx_est_def,
                            help="Puedes aprobarlo de inmediato tras verificar la tirilla o dejarlo en Revisión Manual."
                        )

                        obs_extra_adm = st.text_input("Observaciones adicionales (opcional)")
                        enviar_adm = st.form_submit_button(
                            "Registrar Recibo para el Mensajero",
                            type="primary",
                            use_container_width=True
                        )

                        if enviar_adm:
                            if val_adm <= 0 or not str(n_fac_adm).strip() or not placa_leida_adm:
                                st.error("Verifica que el valor sea mayor a 0 y que el número de factura y la placa no estén vacíos.")
                            else:
                                fac_limpia_adm = normalizar_num_factura(n_fac_adm)
                                motivos_rev_adm = list(motivos_base)
                                if placa_leida_adm != placa_asig_rec:
                                    motivos_rev_adm.append(f"Placa recibo ({placa_leida_adm}) distinta a asignada ({placa_asig_rec})")

                                prefijo_obs = f"[Carga manual por {user['NOMBRE_COMPLETO']} | Motivo: {motivo_carga}]"
                                partes_obs = [prefijo_obs]
                                if motivos_rev_adm:
                                    partes_obs.append(". ".join(motivos_rev_adm) + ".")
                                if str(obs_extra_adm).strip():
                                    partes_obs.append(str(obs_extra_adm).strip())
                                obs_final_adm = " ".join(partes_obs)

                                dialogo_confirmar_recibo(
                                    {
                                        "fecha_recibo": f_rec_adm,
                                        "fac_limpia": fac_limpia_adm,
                                        "placa_asig": placa_asig_rec,
                                        "placa_leida": placa_leida_adm,
                                        "valor": int(val_adm),
                                        "cufe_limpio": str(datos_adm["cufe"]).strip(),
                                        "qr_detectado": bool(datos_adm["qr_detectado"]),
                                        "motivos_rev": motivos_rev_adm,
                                        "estado_aud": estado_aud_adm,
                                        "obs": obs_final_adm,
                                        "motivo_carga": motivo_carga,
                                        "ext": ext_adm,
                                        "mime_type": mime_adm
                                    },
                                    img_bytes_adm,
                                    user,
                                    mensajero_destino=m_info_rec,
                                    es_carga_admin=True
                                )

    # --------------------------------------------------------------------------
    # TAB 4: RECIBOS EN LA NUBE
    # --------------------------------------------------------------------------
    with t_recibos:
        if st.session_state.msg_auditoria:
            tipo_a, txt_a = st.session_state.msg_auditoria
            if tipo_a == "success":
                st.success(txt_a)
            elif tipo_a == "warning":
                st.warning(txt_a)
            else:
                st.info(txt_a)
            st.session_state.msg_auditoria = None

        st.caption("¿Un mensajero no pudo subir un recibo por falta de memoria o fallas en el celular? Usa la pestaña **📤 Subir Recibo Manual**.")
        if df_rec.empty:
            st.info("No hay recibos registrados todavía.")
        else:
            # Conteos por mensajero sobre el total para mostrarlos en el desplegable
            conteos_mens = (
                df_rec["MENSAJERO"].astype(str).str.strip().value_counts().to_dict()
                if "MENSAJERO" in df_rec.columns else {}
            )
            lista_mens_filtro = ["TODOS"] + sorted(k for k in conteos_mens.keys() if k)

            c_f0, c_f1, c_f2 = st.columns([1.5, 1, 1])
            filtro_mens = c_f0.selectbox(
                "Filtrar por mensajero:",
                options=lista_mens_filtro,
                format_func=lambda m: f"TODOS ({len(df_rec)})" if m == "TODOS" else f"{m} ({conteos_mens.get(m, 0)})",
                key="adm_filtro_mens"
            )
            filtro_aud = c_f1.selectbox(
                "Filtrar por auditoría:",
                ["TODOS", "REVISION MANUAL", "APROBADO", "RECHAZADO"],
                key="adm_filtro_aud"
            )
            filtro_pago = c_f2.selectbox(
                "Filtrar por pago:",
                ["TODOS", "PENDIENTE", "PAGADO"],
                key="adm_filtro_pago"
            )

            df_show = df_rec.copy()
            if filtro_mens != "TODOS" and "MENSAJERO" in df_show.columns:
                df_show = df_show[df_show["MENSAJERO"].astype(str).str.strip() == filtro_mens]
            if filtro_aud != "TODOS":
                df_show = df_show[df_show["ESTADO_AUDITORIA"].astype(str).str.upper().str.strip() == filtro_aud]
            if filtro_pago != "TODOS" and "ESTADO_PAGO" in df_show.columns:
                df_show = df_show[df_show["ESTADO_PAGO"].replace("", "PENDIENTE").astype(str).str.upper().str.strip() == filtro_pago]

            df_show = df_show.reset_index(drop=True)

            # Resumen compacto en una sola línea (sin tarjetas redundantes)
            tot_mostrados = len(df_show)
            val_mostrados = int(df_show["VALOR"].apply(a_numero).sum()) if (not df_show.empty and "VALOR" in df_show.columns) else 0
            cant_aprob = int((df_show["ESTADO_AUDITORIA"].astype(str).str.upper().str.strip() == "APROBADO").sum()) if (not df_show.empty and "ESTADO_AUDITORIA" in df_show.columns) else 0
            cant_rev = int((df_show["ESTADO_AUDITORIA"].astype(str).str.upper().str.strip() == "REVISION MANUAL").sum()) if (not df_show.empty and "ESTADO_AUDITORIA" in df_show.columns) else 0
            cant_rech = int((df_show["ESTADO_AUDITORIA"].astype(str).str.upper().str.strip() == "RECHAZADO").sum()) if (not df_show.empty and "ESTADO_AUDITORIA" in df_show.columns) else 0
            cant_pend_p = int((df_show["ESTADO_PAGO"].replace("", "PENDIENTE").astype(str).str.upper().str.strip() != "PAGADO").sum()) if (not df_show.empty and "ESTADO_PAGO" in df_show.columns) else 0

            st.caption(
                f"Mostrando **{tot_mostrados}** de **{len(df_rec)}** recibo(s)  ·  "
                f"Total: **${val_mostrados:,.0f}**  |  "
                f"Aprobados: **{cant_aprob}**  ·  "
                f"Revisión Manual: **{cant_rev}**  ·  "
                f"Rechazados: **{cant_rech}**  ·  "
                f"Pendientes pago: **{cant_pend_p}**"
            )

            cols_rec = [c for c in [
                "ID_REGISTRO", "FECHA_RECIBO", "MENSAJERO", "PLACA_ASIGNADA", "PLACA_RECIBO",
                "N_FACTURA", "VALOR", "ESTADO_AUDITORIA", "ESTADO_PAGO", "OBSERVACIONES"
            ] if c in df_show.columns]
            styler = df_show[cols_rec].style.map(estilo_semaforo, subset=[c for c in ["ESTADO_AUDITORIA", "ESTADO_PAGO"] if c in cols_rec])

            evt_tabla = st.dataframe(
                styler,
                use_container_width=True,
                hide_index=True,
                on_select="rerun",
                selection_mode="single-row",
                key=f"tbl_recibos_{filtro_mens}_{filtro_aud}_{filtro_pago}"
            )

            # Detectar fila seleccionada en la tabla para vistas previas rápidas
            sel_rows = []
            if evt_tabla is not None:
                sel_obj = getattr(evt_tabla, "selection", None)
                if sel_obj is not None:
                    sel_rows = list(sel_obj.rows) if hasattr(sel_obj, "rows") else list(sel_obj.get("rows", []))

            fila_tabla_sel = None
            id_tabla_sel = None
            if sel_rows and 0 <= sel_rows[0] < len(df_show):
                fila_tabla_sel = df_show.iloc[sel_rows[0]]
                id_tabla_sel = str(fila_tabla_sel.get("ID_REGISTRO", "")).strip()

            # Barra compacta de vista previa directa asociada a la fila seleccionada
            cp_info, cp_rec, cp_pag = st.columns([2.2, 1, 1])
            if fila_tabla_sel is not None:
                link_rec_tbl = str(fila_tabla_sel.get("LINK_FOTO_DRIVE", "")).strip()
                link_pag_tbl = str(fila_tabla_sel.get("LINK_PAGO", "")).strip()
                with cp_info:
                    st.markdown(
                        f"Fila seleccionada: **`{id_tabla_sel}`** · {fila_tabla_sel.get('MENSAJERO', '')} · "
                        f"`{fila_tabla_sel.get('N_FACTURA', '')}` · **{fila_tabla_sel.get('VALOR', '')}**"
                    )
                if cp_rec.button(
                    "👁️ Ver Recibo",
                    use_container_width=True,
                    disabled=(not link_rec_tbl),
                    help="Abre el recibo o factura PDF en vista privada." if link_rec_tbl else "Sin archivo de recibo adjunto.",
                    key=f"tbl_btn_rec_{id_tabla_sel}"
                ):
                    mostrar_soporte_privado(
                        link_rec_tbl,
                        f"Recibo {fila_tabla_sel.get('N_FACTURA', '')} - {fila_tabla_sel.get('MENSAJERO', '')}"
                    )
                if cp_pag.button(
                    "👁️ Ver Transferencia",
                    use_container_width=True,
                    disabled=(not link_pag_tbl),
                    help="Abre el comprobante de transferencia vinculado." if link_pag_tbl else "Este recibo aún no tiene transferencia vinculada.",
                    key=f"tbl_btn_pag_{id_tabla_sel}"
                ):
                    mostrar_soporte_privado(
                        link_pag_tbl,
                        f"Soporte Transferencia - ID {id_tabla_sel} ({fila_tabla_sel.get('MENSAJERO', '')})"
                    )
            else:
                cp_info.caption("💡 Haz clic en la casilla izquierda de cualquier fila para ver aquí su recibo y transferencia, y cargarla abajo en Auditoría.")

            st.markdown("---")
            st.markdown("### ⚖️ Revisión Manual, Nota y Cruce Directo")

            # Priorizar cola: 1) REVISION MANUAL pendientes, 2) PENDIENTE de pago, 3) resto
            df_ord = df_rec.copy()
            df_ord["_EST_AUD"] = df_ord["ESTADO_AUDITORIA"].astype(str).str.upper().str.strip()
            df_ord["_EST_PAG"] = (
                df_ord["ESTADO_PAGO"].replace("", "PENDIENTE").astype(str).str.upper().str.strip()
                if "ESTADO_PAGO" in df_ord.columns else "PENDIENTE"
            )
            def _prio_rec(row):
                if row["_EST_AUD"] == "REVISION MANUAL" and row["_EST_PAG"] != "PAGADO":
                    return 0
                if row["_EST_AUD"] == "REVISION MANUAL":
                    return 1
                if row["_EST_PAG"] != "PAGADO":
                    return 2
                return 3
            df_ord["_PRIO"] = df_ord.apply(_prio_rec, axis=1)
            df_ord = df_ord.sort_values(["_PRIO", "FECHA_RECIBO"], ascending=[True, False])

            opciones_rec = []
            mapa_rec_aud = {}
            for _, r_opt in df_ord.iterrows():
                rid_o = str(r_opt["ID_REGISTRO"]).strip()
                est_a_o = r_opt["_EST_AUD"]
                est_p_o = r_opt["_EST_PAG"]
                icono_o = "⚠️" if est_a_o == "REVISION MANUAL" else ("⏳" if est_p_o != "PAGADO" else "✅")
                lbl_o = f"{icono_o} {rid_o} | {r_opt.get('MENSAJERO', '')} | {r_opt.get('N_FACTURA', '')} | {r_opt.get('VALOR', '')} | {est_a_o} · {est_p_o}"
                opciones_rec.append(rid_o)
                mapa_rec_aud[rid_o] = lbl_o

            # Sincronizar el desplegable de auditoría cuando Julieth selecciona una fila distinta en la tabla
            if id_tabla_sel and id_tabla_sel != st.session_state.ultimo_id_tabla_rec and id_tabla_sel in opciones_rec:
                st.session_state.ultimo_id_tabla_rec = id_tabla_sel
                st.session_state["adm_aud_unificado_id"] = id_tabla_sel
            elif not id_tabla_sel:
                st.session_state.ultimo_id_tabla_rec = None

            id_sel_aud = st.selectbox(
                "Selecciona el recibo a revisar / auditar (prioriza Revisión Manual y Pendientes):",
                options=opciones_rec,
                format_func=lambda x: mapa_rec_aud[x],
                key="adm_aud_unificado_id"
            )

            fila_sel_aud = df_rec[df_rec["ID_REGISTRO"].astype(str).str.strip() == id_sel_aud].iloc[0]
            est_aud_act = str(fila_sel_aud.get("ESTADO_AUDITORIA", "")).upper().strip()
            est_pag_act = str(fila_sel_aud.get("ESTADO_PAGO", "") or "PENDIENTE").upper().strip()
            placa_asig_aud = str(fila_sel_aud.get("PLACA_ASIGNADA", "")).upper().strip()
            placa_rec_aud = str(fila_sel_aud.get("PLACA_RECIBO", "")).upper().strip()
            usr_titular_aud = resolver_owner_movimiento(
                fila_sel_aud, idx_users, col_usr="USUARIO", col_nom="MENSAJERO", col_pla="PLACA_ASIGNADA",
                permitir_principal_compartida=False
            )
            valor_rec_aud = a_numero(fila_sel_aud.get("VALOR", 0))
            obs_act_aud = str(fila_sel_aud.get("OBSERVACIONES", "")).strip()

            df_saldos_disp = obtener_saldos_disponibles_df(
                df_con, placa=placa_asig_aud, usuario_titular=usr_titular_aud, idx_users=idx_users
            )
            df_saldos_cubren = (
                df_saldos_disp[df_saldos_disp["SALDO_DISPONIBLE"] >= valor_rec_aud].copy()
                if (not df_saldos_disp.empty and valor_rec_aud > 0)
                else pd.DataFrame()
            )

            col_vis, col_aud = st.columns([1.05, 1.25])

            with col_vis:
                with st.container(border=True):
                    st.markdown(f"**📄 Resumen del recibo `{id_sel_aud}`**")
                    st.markdown(
                        f"- **Mensajero:** {fila_sel_aud.get('MENSAJERO', '')} (`Usu: {usr_titular_aud or fila_sel_aud.get('USUARIO', '')}`)\n"
                        f"- **Factura:** `{fila_sel_aud.get('N_FACTURA', '')}` | **Fecha:** `{fila_sel_aud.get('FECHA_RECIBO', '')}`\n"
                        f"- **Valor:** **${valor_rec_aud:,.0f}**\n"
                        f"- **Placa asignada:** `{placa_asig_aud}` | **Placa leída (OCR):** `{placa_rec_aud}`\n"
                        f"- **Estado actual:** `{est_aud_act}` | **Pago:** `{est_pag_act}`"
                    )
                    usr_hoja_aud = str(fila_sel_aud.get("USUARIO", "")).strip().upper()
                    if usr_hoja_aud and usr_titular_aud and usr_hoja_aud != usr_titular_aud:
                        st.warning(
                            f"⚠️ En `REGISTRO_RECIBOS`, la columna `USUARIO` dice `{usr_hoja_aud}`, "
                            f"pero `MENSAJERO` corresponde a `{usr_titular_aud}`. La app lo atribuye a "
                            f"`{usr_titular_aud}`; actualiza esa celda en Google Sheets para mantener el histórico limpio."
                        )
                    if obs_act_aud:
                        st.caption(f"📝 **Observaciones actuales:** {obs_act_aud}")

                    b1, b2 = st.columns(2)
                    if b1.button("👁️ Ver Recibo", use_container_width=True, key=f"btn_ver_rec_{id_sel_aud}"):
                        mostrar_soporte_privado(
                            fila_sel_aud.get("LINK_FOTO_DRIVE", ""),
                            f"Recibo {fila_sel_aud.get('N_FACTURA', '')} - {fila_sel_aud.get('MENSAJERO', '')}"
                        )
                    if b2.button("👁️ Ver Soporte Pago", use_container_width=True, key=f"btn_ver_pag_{id_sel_aud}"):
                        mostrar_soporte_privado(
                            fila_sel_aud.get("LINK_PAGO", ""),
                            f"Soporte Pago - ID {id_sel_aud}"
                        )

                    if est_pag_act != "PAGADO":
                        if not df_saldos_cubren.empty:
                            st.success(f"💳 Hay **{len(df_saldos_cubren)}** anticipo(s) / saldo(s) a favor en `{placa_asig_aud}` que cubren **${valor_rec_aud:,.0f}**:")
                            for _, s_row in df_saldos_cubren.iterrows():
                                st.caption(
                                    f"• `{s_row.get('ID_PAGO', '')}` ({s_row.get('FECHA_CONSIGNACION', '')}) — "
                                    f"Disponible: **${int(s_row['SALDO_DISPONIBLE']):,.0f}** | {s_row.get('OBSERVACIONES', '')}"
                                )
                        elif not df_saldos_disp.empty:
                            tot_disp = int(df_saldos_disp["SALDO_DISPONIBLE"].sum())
                            st.warning(f"💳 `{placa_asig_aud}` tiene saldo disponible de **${tot_disp:,.0f}**, pero no alcanza para cubrir **${valor_rec_aud:,.0f}** en un solo pago.")
                        else:
                            st.info(f"Sin anticipos ni saldos a favor disponibles para `{placa_asig_aud}`.")

            with col_aud:
                with st.container(border=True):
                    st.markdown("**✏️ Dictamen de auditoría y cruce**")
                    opciones_est = ["APROBADO", "RECHAZADO", "REVISION MANUAL"]
                    idx_est_sug = 0 if est_aud_act == "REVISION MANUAL" else (opciones_est.index(est_aud_act) if est_aud_act in opciones_est else 0)
                    nuevo_est = st.selectbox("Nuevo Estado", opciones_est, index=idx_est_sug, key=f"aud_est_{id_sel_aud}")

                    placa_a_guardar = ""
                    if placa_rec_aud != placa_asig_aud:
                        st.warning(f"Diferencia de placa: leída `{placa_rec_aud}` vs asignada `{placa_asig_aud}`.")
                        usar_asig = st.checkbox(
                            f"Corregir placa leída a la placa asignada (`{placa_asig_aud}`) por error de OCR",
                            value=False,
                            key=f"aud_fix_pla_{id_sel_aud}"
                        )
                        if usar_asig:
                            placa_a_guardar = placa_asig_aud
                        else:
                            placa_edit = st.text_input(
                                "O escribe la placa correcta del recibo (opcional):",
                                value=placa_rec_aud,
                                key=f"aud_pla_txt_{id_sel_aud}"
                            ).upper().strip()
                            if placa_edit and placa_edit != placa_rec_aud:
                                placa_a_guardar = placa_edit

                    nota_req = (est_aud_act == "REVISION MANUAL" and nuevo_est in ["APROBADO", "RECHAZADO"])
                    nota_aud = st.text_area(
                        "Nota / Justificación de auditoría" + (" *" if nota_req else " (opcional)"),
                        placeholder="Ej: Error OCR (la tirilla sí dice GDY873) / Se autoriza recibo de moto prestada por mantenimiento...",
                        height=80,
                        key=f"aud_nota_{id_sel_aud}"
                    ).strip()

                    cruzar_al_guardar = False
                    id_pago_elegido = ""
                    if nuevo_est == "APROBADO" and est_pag_act != "PAGADO" and not df_saldos_cubren.empty:
                        cruzar_al_guardar = st.checkbox(
                            "Cruzar automáticamente con anticipo / saldo a favor al guardar",
                            value=True,
                            key=f"aud_cruzar_{id_sel_aud}"
                        )
                        if cruzar_al_guardar:
                            opts_pago = ["AUTO"] + [str(x).strip() for x in df_saldos_cubren["ID_PAGO"].tolist()]
                            mapa_pago = {"AUTO": "Automático (primer saldo disponible)"}
                            for _, s_row in df_saldos_cubren.iterrows():
                                pid = str(s_row["ID_PAGO"]).strip()
                                mapa_pago[pid] = f"{pid} | {s_row.get('FECHA_CONSIGNACION', '')} | Disp: ${int(s_row['SALDO_DISPONIBLE']):,.0f} | {s_row.get('OBSERVACIONES', '')}"
                            sel_p_aud = st.selectbox(
                                "Consignación / saldo a aplicar:",
                                options=opts_pago,
                                format_func=lambda x: mapa_pago[x],
                                key=f"aud_sel_pago_{id_sel_aud}"
                            )
                            id_pago_elegido = "" if sel_p_aud == "AUTO" else sel_p_aud

                    txt_boton = "✅ Guardar Auditoría y Cruzar" if cruzar_al_guardar else "💾 Guardar Auditoría"
                    if st.button(txt_boton, type="primary", use_container_width=True, key=f"btn_guardar_aud_{id_sel_aud}"):
                        if nota_req and not nota_aud:
                            st.error("Escribe una nota breve explicando por qué se aprueba o rechaza este recibo de revisión manual.")
                        else:
                            with st.spinner("Actualizando auditoría y ejecutando cruce..."):
                                res_act = actualizar_estado_recibo(
                                    id_sel_aud,
                                    nuevo_est,
                                    nota=nota_aud,
                                    usuario=user["NOMBRE_COMPLETO"],
                                    placa_recibo=placa_a_guardar
                                )
                                if not res_act.get("ok"):
                                    st.error(f"No se pudo actualizar el estado: {res_act.get('error', 'Error desconocido')}")
                                else:
                                    det_log = f"ID {id_sel_aud} cambiado a {nuevo_est}"
                                    if placa_a_guardar:
                                        det_log += f" | Placa OCR: {placa_rec_aud}->{placa_a_guardar}"
                                    if nota_aud:
                                        det_log += f" | Nota: {nota_aud}"
                                    registrar_log(user["USUARIO"], user["ROL"], "CAMBIO_ESTADO", det_log, async_bg=True)

                                    aviso_extra = ""
                                    tipo_final = "success"
                                    if (nota_aud or placa_a_guardar) and ("nota_guardada" not in res_act):
                                        tipo_final = "warning"
                                        aviso_extra += " ⚠️ El estado sí cambió, pero tu `Código.gs` aún no tiene el bloque actualizado para guardar la nota/corrección de placa en `OBSERVACIONES`."

                                    if cruzar_al_guardar:
                                        res_cr = conciliar_anticipos_backend(
                                            user["USUARIO"],
                                            user["ROL"],
                                            placa=placa_asig_aud,
                                            id_registro=id_sel_aud,
                                            id_pago=id_pago_elegido,
                                            usuario_titular=usr_titular_aud,
                                            async_bg=False
                                        )
                                        if res_cr.get("ok") and res_cr.get("cruzados", 0) > 0:
                                            aviso_extra += " | 💳 " + " ; ".join(res_cr.get("detalle", []))
                                        else:
                                            tipo_final = "warning"
                                            aviso_extra += " | ⚠️ No se completó el cruce automático. Si el anticipo es un 'Saldo a favor' parcial, actualiza el bloque `conciliar_anticipos` en `Código.gs`."

                                    st.session_state.msg_auditoria = (
                                        tipo_final,
                                        f"✅ Registro **{id_sel_aud}** actualizado a **{nuevo_est}**." + aviso_extra
                                    )
                                    limpiar_cache_datos()
                                    st.rerun()

    # --------------------------------------------------------------------------
    # TAB 5: LIQUIDACIÓN Y MATRIZ DIARIA
    # --------------------------------------------------------------------------
    with t_liq:
        render_liquidacion_y_matriz(df_users, df_rec, df_con, df_saldos, df_log)

    # --------------------------------------------------------------------------
    # TAB 6: TRAZABILIDAD
    # --------------------------------------------------------------------------
    with t_log:
        if not df_log.empty:
            st.dataframe(df_log.iloc[::-1], use_container_width=True, height=500, hide_index=True)
        else:
            st.info("Aún no hay eventos registrados en la trazabilidad.")

# ==============================================================================
# CONTROLADOR PRINCIPAL
# ==============================================================================
if st.session_state.user is None:
    mostrar_login()
else:
    rol_actual = str(st.session_state.user["ROL"]).upper().strip()
    with st.sidebar:
        st.image("sergemLogo.png", width=180)
        st.markdown("---")
        st.write(f"👤 **{st.session_state.user['NOMBRE_COMPLETO']}**")
        st.write(f"🏷️ Perfil: `{st.session_state.user['ROL']}`")
        if st.button("Cerrar Sesión", use_container_width=True):
            registrar_log(st.session_state.user["USUARIO"], st.session_state.user["ROL"], "CIERRE_SESION", "Salida del sistema", async_bg=True)
            st.session_state.user = None
            st.session_state.ultimo_whatsapp = None
            st.rerun()

        if rol_actual == "ADMIN":
            st.divider()
            st.caption("🔔 **Alertas en Escritorio y Sonido:**")
            components.html(f"""
            <div style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; padding: 2px 0;">
                <button id="btnActivarAlertasPark" style="width:100%; background:#1B365D; color:#FFF; border:none; border-radius:7px; padding:8px 10px; font-size:12.5px; font-weight:600; cursor:pointer; margin-bottom:6px;">
                    🔔 Activar Alertas y Sonido
                </button>
                <div id="estadoAlertasPark" style="font-size:11.5px; color:#475569; text-align:center;">Verificando permisos...</div>
            </div>
            <audio id="testBeepPark" preload="auto">
                <source src="data:audio/wav;base64,{AUDIO_ALERTA_B64}" type="audio/wav">
            </audio>
            <script>
            (function() {{
                const btn = document.getElementById("btnActivarAlertasPark");
                const stEl = document.getElementById("estadoAlertasPark");
                const audio = document.getElementById("testBeepPark");

                function getNotifObj() {{
                    try {{ if (window.parent && "Notification" in window.parent) return window.parent.Notification; }} catch(e) {{}}
                    if ("Notification" in window) return window.Notification;
                    return null;
                }}

                function actualizarUI() {{
                    const N = getNotifObj();
                    if (!N) {{
                        stEl.innerHTML = "⚠️ Navegador sin soporte de escritorio (solo sonido).";
                        return;
                    }}
                    if (N.permission === "granted") {{
                        btn.innerText = "🔊 Probar Alerta y Sonido";
                        btn.style.background = "#1E4620";
                        stEl.innerHTML = "✅ Alertas activas (funciona minimizado)";
                        stEl.style.color = "#1E4620";
                    }} else if (N.permission === "denied") {{
                        btn.innerText = "🔇 Permiso bloqueado en Chrome";
                        btn.style.background = "#64748B";
                        stEl.innerHTML = "Habilita notificaciones en el candado de la URL.";
                        stEl.style.color = "#9C0006";
                    }} else {{
                        btn.innerText = "🔔 Activar Alertas y Sonido";
                        btn.style.background = "#1B365D";
                        stEl.innerHTML = "Haz clic una vez para recibir avisos minimizado.";
                    }}
                }}

                function sonar() {{
                    try {{ audio.currentTime = 0; audio.volume = 0.85; audio.play().catch(function(){{}}); }} catch(e) {{}}
                }}

                btn.addEventListener("click", function() {{
                    sonar();
                    const N = getNotifObj();
                    if (!N) return;
                    if (N.permission === "granted") {{
                        try {{ new N("SERGEM Parqueaderos · Alertas Activas", {{ body: "Las notificaciones de escritorio y sonido funcionan correctamente." }}); }} catch(e) {{}}
                    }} else {{
                        N.requestPermission().then(function(p) {{
                            actualizarUI();
                            if (p === "granted") {{
                                try {{ new N("SERGEM Parqueaderos · Alertas Activadas", {{ body: "Recibirás avisos aquí aunque minimices el navegador." }}); }} catch(e) {{}}
                            }}
                        }});
                    }}
                }});

                actualizarUI();
            }})();
            </script>
            """, height=76)

            if st.button("📲 Probar Telegram", use_container_width=True, key="btn_test_tg"):
                hora_p = ahora_colombia().strftime("%Y-%m-%d %H:%M:%S")
                msg_prueba = (
                    f"<b>✅ Prueba de Conexión SERGEM</b>\n\n"
                    f"El bot de Telegram para <b>Control de Parqueaderos Envigado</b> está activo.\n"
                    f"👤 <b>Solicitado por:</b> {st.session_state.user['NOMBRE_COMPLETO']}\n"
                    f"🕒 <b>Hora (COL):</b> {hora_p}"
                )
                if enviar_alerta_telegram(msg_prueba):
                    st.success("✅ Mensaje de prueba enviado al celular.")
                else:
                    st.error("❌ No se pudo enviar. Revisa TELEGRAM_BOT_TOKEN y TELEGRAM_CHAT_ID en Secrets.")

    if rol_actual == "ADMIN":
        vista_admin(st.session_state.user)
    elif rol_actual == "GERENCIA":
        vista_gerencia(st.session_state.user)
    else:
        vista_mensajero(st.session_state.user)

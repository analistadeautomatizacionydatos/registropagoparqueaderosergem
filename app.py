import io
import re
import uuid
import base64
from urllib.parse import quote
from datetime import datetime, date
import numpy as np
import pandas as pd
import requests
import cv2
import pytesseract
from pyzbar.pyzbar import decode as decode_qr
from PIL import Image
import streamlit as st

# ==============================================================================
# CONFIGURACIÓN DE PÁGINA E IDENTIDAD VISUAL SERGEM
# ==============================================================================
st.set_page_config(
    page_title="SERGEM | Control de Parqueaderos Envigado",
    page_icon="sergem.ico",
    layout="wide",
    initial_sidebar_state="expanded"
)

st.markdown("""
    <style>
    .stButton>button {
        border-radius: 8px;
        font-weight: 600;
    }
    div[data-testid="stMetricValue"] {
        color: #1B365D;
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
    </style>
""", unsafe_allow_html=True)

APPS_SCRIPT_URL = st.secrets["APPS_SCRIPT_URL"]

# ==============================================================================
# CONEXIÓN CON GOOGLE APPS SCRIPT (SHEETS + DRIVE PRIVADO + BUZÓN)
# ==============================================================================
@st.cache_data(ttl=60, show_spinner=False)
def cargar_hoja(nombre_hoja):
    resp = requests.get(APPS_SCRIPT_URL, params={"hoja": nombre_hoja}, timeout=30)
    resp.raise_for_status()
    data_json = resp.json()
    if not data_json.get("ok"):
        st.error(f"Error leyendo {nombre_hoja}: {data_json.get('error')}")
        return pd.DataFrame()
    filas = data_json.get("data", [])
    if len(filas) <= 1:
        return pd.DataFrame(columns=filas[0] if filas else [])
    return pd.DataFrame(filas[1:], columns=filas[0])

@st.cache_data(ttl=60, show_spinner=False)
def cargar_matriz_raw(nombre_hoja):
    resp = requests.get(APPS_SCRIPT_URL, params={"hoja": nombre_hoja}, timeout=30)
    resp.raise_for_status()
    data_json = resp.json()
    return data_json.get("data", []) if data_json.get("ok") else []

@st.cache_data(ttl=30, show_spinner=False)
def listar_buzon_drive():
    resp = requests.get(APPS_SCRIPT_URL, params={"accion": "listar_buzon"}, timeout=30)
    resp.raise_for_status()
    data_json = resp.json()
    return data_json.get("archivos", []) if data_json.get("ok") else []

@st.cache_data(ttl=300, show_spinner=False)
def obtener_archivo_privado(file_id):
    resp = requests.get(APPS_SCRIPT_URL, params={"accion": "ver_archivo", "id": str(file_id)}, timeout=45)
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
    resp = requests.post(APPS_SCRIPT_URL, json=payload, timeout=45)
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
    resp = requests.post(APPS_SCRIPT_URL, json=payload, timeout=30)
    resp.raise_for_status()
    res = resp.json()
    if not res.get("ok"):
        raise RuntimeError(res.get("error", "Error moviendo archivo del buzón"))
    return res.get("id", file_id)

def agregar_fila_sheet(hoja, fila):
    payload = {"accion": "agregar_fila", "hoja": hoja, "fila": fila}
    resp = requests.post(APPS_SCRIPT_URL, json=payload, timeout=30)
    resp.raise_for_status()
    res = resp.json()
    if not res.get("ok"):
        raise RuntimeError(res.get("error", "Error guardando en Google Sheets"))

def actualizar_estado_recibo(id_registro, nuevo_estado):
    payload = {
        "accion": "actualizar_estado",
        "id_registro": str(id_registro),
        "nuevo_estado": nuevo_estado
    }
    resp = requests.post(APPS_SCRIPT_URL, json=payload, timeout=30)
    resp.raise_for_status()
    return resp.json().get("ok", False)

def marcar_recibo_pagado(id_registro, id_pago_archivo):
    payload = {
        "accion": "marcar_pagado",
        "id_registro": str(id_registro),
        "id_pago_archivo": str(id_pago_archivo)
    }
    resp = requests.post(APPS_SCRIPT_URL, json=payload, timeout=30)
    resp.raise_for_status()
    return resp.json().get("ok", False)

def registrar_log(usuario, rol, evento, detalle):
    try:
        payload = {
            "accion": "registrar_log",
            "fecha_hora": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "usuario": str(usuario),
            "rol": str(rol),
            "evento": evento,
            "detalle": detalle
        }
        requests.post(APPS_SCRIPT_URL, json=payload, timeout=15)
    except Exception:
        pass

def sincronizar_datos():
    st.cache_data.clear()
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

    if "pdf" in mime.lower():
        st.info("Este soporte es un documento PDF.")
        st.download_button("⬇️ Descargar PDF", raw_bytes, file_name=nombre, mime="application/pdf", type="primary")
    else:
        st.image(raw_bytes, use_container_width=True)
        st.download_button("⬇️ Descargar Imagen", raw_bytes, file_name=nombre, mime=mime)

# ==============================================================================
# MOTORES OCR GRATUITOS: RECIBOS PARQUEADERO + COMPROBANTES TRANSFERENCIA
# ==============================================================================
MESES_ES = {
    "ENERO": "01", "FEBRERO": "02", "MARZO": "03", "ABRIL": "04",
    "MAYO": "05", "JUNIO": "06", "JULIO": "07", "AGOSTO": "08",
    "SEPTIEMBRE": "09", "OCTUBRE": "10", "NOVIEMBRE": "11", "DICIEMBRE": "12",
    "ENE": "01", "FEB": "02", "MAR": "03", "ABR": "04",
    "MAY": "05", "JUN": "06", "JUL": "07", "AGO": "08",
    "SEP": "09", "OCT": "10", "NOV": "11", "DIC": "12"
}

def limpiar_valor_cop(texto_num):
    sin_dec = re.sub(r"[\.,]\d{2}$", "", str(texto_num).strip())
    solo_digitos = re.sub(r"\D", "", sin_dec)
    return int(solo_digitos) if solo_digitos.isdigit() else 0

def extraer_placa_de_texto(texto):
    m_ctx = re.search(
        r"(?:Placa|Prepago|repago)\s*[:;\.\-\s]*([A-Z0-9]{3}\s?[A-Z0-9]{3})",
        texto,
        re.IGNORECASE
    )
    if m_ctx:
        return re.sub(r"\s+", "", m_ctx.group(1)).upper()
    m_gen = re.search(r"\b([A-Z]{3}\s?\d{3}|[A-Z]{3}\s?\d{2}[A-Z])\b", texto.upper())
    if m_gen:
        return re.sub(r"\s+", "", m_gen.group(1))
    return ""

def analizar_recibo(image_bytes):
    pil_img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    img_bgr = cv2.cvtColor(np.array(pil_img), cv2.COLOR_RGB2BGR)
    gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)

    resultado = {
        "n_factura": "",
        "fecha_recibo": date.today().strftime("%Y-%m-%d"),
        "valor": 0,
        "cufe": "",
        "placa_recibo": "",
        "qr_detectado": False,
        "calidad_ok": False
    }

    qr_texto = ""
    for variante in [gray, cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[1]]:
        qrs = decode_qr(variante)
        if qrs:
            qr_mayor = max(qrs, key=lambda q: len(q.data))
            qr_texto = qr_mayor.data.decode("utf-8", errors="ignore")
            break

    if qr_texto:
        resultado["qr_detectado"] = True
        m_fac = re.search(r"NumFac[:=]\s*([A-Z0-9\-]+)", qr_texto, re.IGNORECASE)
        m_fec = re.search(r"FecFac[:=]\s*(\d{4}-\d{2}-\d{2})", qr_texto, re.IGNORECASE)
        m_val = re.search(r"ValTolFac[:=]\s*([\d\.]+)", qr_texto, re.IGNORECASE)
        m_cufe = re.search(r"(?:CUFE|documentkey)[:=]\s*([a-fA-F0-9]{40,})", qr_texto, re.IGNORECASE)

        if m_fac: resultado["n_factura"] = m_fac.group(1).strip()
        if m_fec: resultado["fecha_recibo"] = m_fec.group(1).strip()
        if m_val: resultado["valor"] = int(float(m_val.group(1)))
        if m_cufe: resultado["cufe"] = m_cufe.group(1).strip()

    texto = pytesseract.image_to_string(gray, lang="spa+eng", config="--psm 4")
    resultado["placa_recibo"] = extraer_placa_de_texto(texto)

    if not resultado["placa_recibo"]:
        h, w = gray.shape
        zona_media = gray[int(h * 0.35):int(h * 0.65), :]
        zona_zoom = cv2.resize(zona_media, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC)
        clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
        texto_zona = pytesseract.image_to_string(clahe.apply(zona_zoom), lang="spa+eng", config="--psm 6")
        resultado["placa_recibo"] = extraer_placa_de_texto(texto_zona)

    if not resultado["n_factura"]:
        m_vid = re.search(r"\b(VID[\-\s]?\d+)\b", texto, re.IGNORECASE)
        if m_vid:
            resultado["n_factura"] = m_vid.group(1).upper().replace(" ", "-")

    if not resultado["qr_detectado"]:
        m_f1 = re.search(r"(\d{4})[\-\/]([A-Z]{3})[\-\/](\d{2})", texto.upper())
        m_f2 = re.search(r"(\d{2})[\-\/]([A-Z]{3})[\-\/](\d{4})", texto.upper())
        if m_f1 and m_f1.group(2) in MESES_ES:
            resultado["fecha_recibo"] = f"{m_f1.group(1)}-{MESES_ES[m_f1.group(2)]}-{m_f1.group(3)}"
        elif m_f2 and m_f2.group(2) in MESES_ES:
            resultado["fecha_recibo"] = f"{m_f2.group(3)}-{MESES_ES[m_f2.group(2)]}-{m_f2.group(1)}"

    if resultado["valor"] == 0:
        m_tot = re.search(r"TOTAL\s*[:\.\s]*\$?\s*([\d\.,]+)", texto, re.IGNORECASE)
        if m_tot:
            resultado["valor"] = limpiar_valor_cop(m_tot.group(1))

    if not resultado["cufe"]:
        m_cufe_txt = re.search(r"\b([a-f0-9]{64,96})\b", texto.replace("\n", "").replace(" ", ""))
        if m_cufe_txt:
            resultado["cufe"] = m_cufe_txt.group(1)

    if resultado["qr_detectado"] or (resultado["valor"] >= 1000 and (resultado["placa_recibo"] or resultado["n_factura"])):
        resultado["calidad_ok"] = True

    return resultado

def analizar_comprobante_transferencia(image_bytes):
    pil_img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    gray = cv2.cvtColor(np.array(pil_img), cv2.COLOR_RGB2GRAY)
    texto = pytesseract.image_to_string(gray, lang="spa+eng", config="--psm 6")

    res = {
        "valor": 0,
        "referencia": "",
        "fecha": date.today().strftime("%Y-%m-%d"),
        "canal": "Transferencia",
        "celular_detectado": ""
    }

    t_up = texto.upper()
    if "BRE-B" in t_up:
        res["canal"] = "Bre-B"
    elif "NEQUI" in t_up and ("ENVÍO REALIZADO" in t_up or "ENVIO REALIZADO" in t_up):
        res["canal"] = "Nequi"
    elif "TRANSFERISTE" in t_up:
        res["canal"] = "Bancolombia (Historial)"
    elif "TRANSFERENCIA EXITOSA" in t_up:
        res["canal"] = "Bancolombia"

    patrones_valor = [
        r"Valor\s+de\s+la\s+transferencia\s*[\n\r\s]*\$?\s*([\d\.,]+)",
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

    m_ref = re.search(r"(?:Comprobante\s*No\.?|Referencia)\s*[:\.\n\r\s]*([A-Z0-9]{5,20})", texto, re.IGNORECASE)
    if m_ref:
        res["referencia"] = m_ref.group(1).strip()

    m_f_larga = re.search(r"(\d{1,2})\s+de\s+([a-zA-Z]+)\s+de\s+(\d{4})", texto, re.IGNORECASE)
    m_f_corta = re.search(r"(\d{1,2})\s+([a-zA-Z]{3})\s+(\d{4})", texto, re.IGNORECASE)
    if m_f_larga and m_f_larga.group(2).upper() in MESES_ES:
        res["fecha"] = f"{m_f_larga.group(3)}-{MESES_ES[m_f_larga.group(2).upper()]}-{int(m_f_larga.group(1)):02d}"
    elif m_f_corta and m_f_corta.group(2).upper() in MESES_ES:
        res["fecha"] = f"{m_f_corta.group(3)}-{MESES_ES[m_f_corta.group(2).upper()]}-{int(m_f_corta.group(1)):02d}"

    # Detectar número celular colombiano (3XX XXX XXXX) para sugerir mensajero
    m_cel = re.search(r"\b(3\d{2}[\s\-]?\d{3}[\s\-]?\d{4})\b", texto)
    if m_cel:
        res["celular_detectado"] = re.sub(r"\D", "", m_cel.group(1))

    return res

# ==============================================================================
# ESTADOS DE SESIÓN
# ==============================================================================
if "user" not in st.session_state:
    st.session_state.user = None
if "upload_key" not in st.session_state:
    st.session_state.upload_key = 0
if "msg_exito_recibo" not in st.session_state:
    st.session_state.msg_exito_recibo = None
if "ultimo_whatsapp" not in st.session_state:
    st.session_state.ultimo_whatsapp = None

# ==============================================================================
# SISTEMA DE LOGIN
# ==============================================================================
def mostrar_login():
    col1, col2, col3 = st.columns([1, 1.5, 1])
    with col2:
        st.image("sergemLogo.png", use_container_width=True)
        st.markdown("<h3 style='text-align:center;'>Control de Parqueaderos - Envigado</h3>", unsafe_allow_html=True)
        with st.form("login_form"):
            usuario = st.text_input("Usuario (Tu placa o usuario asignado)").strip()
            password = st.text_input("Contraseña", type="password").strip()
            submit = st.form_submit_button("Ingresar", use_container_width=True, type="primary")

            if submit:
                with st.spinner("Validando credenciales..."):
                    st.cache_data.clear()
                    df_users = cargar_hoja("USUARIOS")
                if not df_users.empty:
                    df_users["USUARIO"] = df_users["USUARIO"].astype(str).str.strip().str.upper()
                    df_users["CONTRASEÑA"] = df_users["CONTRASEÑA"].astype(str).str.strip()
                    match = df_users[
                        (df_users["USUARIO"] == usuario.upper()) &
                        (df_users["CONTRASEÑA"] == password) &
                        (df_users["ESTADO"].astype(str).str.upper() == "ACTIVO")
                    ]
                    if not match.empty:
                        u_dict = match.iloc[0].to_dict()
                        st.session_state.user = u_dict
                        registrar_log(u_dict["USUARIO"], u_dict["ROL"], "INICIO_SESION", f"Ingreso exitoso: {u_dict['NOMBRE_COMPLETO']}")
                        st.rerun()
                    else:
                        st.error("Usuario o contraseña incorrectos, o cuenta inactiva.")

# ==============================================================================
# VISTA MENSAJERO
# ==============================================================================
def vista_mensajero(user):
    c_tit, c_btn = st.columns([4, 1])
    with c_tit:
        st.subheader(f"Bienvenido, {user['NOMBRE_COMPLETO']}")
        st.caption(f"Placa asignada: **{user['PLACA_ASIGNADA']}** | Vehículo: **{user['TIPO_VEHICULO']}**")
    with c_btn:
        if st.button("🔄 Sincronizar", use_container_width=True):
            sincronizar_datos()

    tab1, tab2, tab3 = st.tabs(["📸 Subir Nuevo Recibo", "📋 Mis Recibos y Pagos", "💸 Mis Consignaciones"])

    with tab1:
        if st.session_state.msg_exito_recibo:
            st.success(st.session_state.msg_exito_recibo)
            st.session_state.msg_exito_recibo = None

        st.info("Toma una foto clara y recta de la tirilla asegurándote de que el código QR y la placa sean visibles.")
        modo = st.radio("¿Cómo deseas cargar el recibo?", ["Subir desde galería", "Tomar foto con cámara"], horizontal=True)

        ukey = f"uploader_{st.session_state.upload_key}"
        archivo = (
            st.file_uploader("Selecciona la foto del recibo", type=["jpg", "jpeg", "png"], key=ukey)
            if modo == "Subir desde galería"
            else st.camera_input("Toma la foto del recibo", key=ukey)
        )

        if archivo is not None:
            img_bytes = archivo.getvalue()
            col_img, col_data = st.columns([1, 1.2])

            with col_img:
                st.image(img_bytes, caption="Vista previa del recibo", use_container_width=True)

            with col_data:
                with st.spinner("Analizando QR DIAN y extrayendo datos..."):
                    datos = analizar_recibo(img_bytes)

                if not datos["calidad_ok"]:
                    st.error("La foto está borrosa o incompleta. No se pudo leer el QR ni los datos mínimos. Por favor tómala de nuevo con mejor luz.")
                else:
                    if datos["qr_detectado"]:
                        st.success("Código QR DIAN leído correctamente.")
                    else:
                        st.warning("No se detectó QR, pero se extrajeron datos por OCR. Verifica los campos.")

                    placa_asig = str(user["PLACA_ASIGNADA"]).upper().strip()
                    if datos["placa_recibo"] and datos["placa_recibo"] != placa_asig:
                        st.warning(
                            f"⚠️ Atención: La placa detectada ({datos['placa_recibo']}) es diferente a tu placa asignada ({placa_asig}). "
                            "El registro quedará marcado para revisión."
                        )

                    with st.form(f"confirmar_recibo_{st.session_state.upload_key}"):
                        f_recibo = st.date_input("Fecha del recibo", value=datetime.strptime(datos["fecha_recibo"], "%Y-%m-%d").date())
                        n_fac = st.text_input("Número de Factura / Recibo", value=datos["n_factura"])
                        placa_leida = st.text_input("Placa detectada en el recibo", value=datos["placa_recibo"]).upper().strip()
                        valor = st.number_input("Valor Total ($ COP)", min_value=0, step=500, value=int(datos["valor"]))
                        obs = st.text_input("Observaciones (opcional)")
                        enviar = st.form_submit_button("Registrar Recibo", type="primary", use_container_width=True)

                        if enviar:
                            if valor <= 0 or not n_fac or not placa_leida:
                                st.error("Verifica que el valor sea mayor a 0 y que el número de factura y la placa no estén vacíos.")
                            else:
                                with st.spinner("Validando duplicados y guardando de forma segura..."):
                                    st.cache_data.clear()
                                    df_rec = cargar_hoja("REGISTRO_RECIBOS")
                                    dup_cufe = (datos["cufe"] != "") and (not df_rec.empty) and (datos["cufe"] in df_rec["CUFE"].astype(str).values)
                                    dup_fac = (not df_rec.empty) and (n_fac in df_rec["N_FACTURA"].astype(str).values)

                                    if dup_cufe or dup_fac:
                                        registrar_log(user["USUARIO"], user["ROL"], "INTENTO_DUPLICADO", f"Factura duplicada bloqueada: {n_fac}")
                                        st.error(f"DUPLICADO DETECTADO: La factura {n_fac} ya fue registrada anteriormente.")
                                    else:
                                        id_reg = str(uuid.uuid4())[:8].upper()
                                        nombre_archivo = f"{f_recibo.strftime('%Y%m%d')}_{placa_asig}_{n_fac}_{valor}.jpg"
                                        id_archivo_drive = subir_soporte_drive(img_bytes, nombre_archivo, tipo="recibo", mime_type="image/jpeg")

                                        estado_aud = "APROBADO" if placa_leida == placa_asig else "REVISION MANUAL"
                                        if estado_aud == "REVISION MANUAL":
                                            obs = f"Placa recibo ({placa_leida}) distinta a asignada ({placa_asig}). " + obs

                                        nueva_fila = [
                                            id_reg,
                                            datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                                            f_recibo.strftime("%Y-%m-%d"),
                                            obtener_quincena(f_recibo),
                                            user["USUARIO"],
                                            user["NOMBRE_COMPLETO"],
                                            placa_asig,
                                            placa_leida,
                                            n_fac,
                                            int(valor),
                                            datos["cufe"],
                                            id_archivo_drive,
                                            estado_aud,
                                            obs,
                                            "PENDIENTE",
                                            ""
                                        ]
                                        agregar_fila_sheet("REGISTRO_RECIBOS", nueva_fila)
                                        registrar_log(user["USUARIO"], user["ROL"], "CARGA_RECIBO", f"ID {id_reg} | Factura {n_fac} | Placa {placa_leida} | ${valor:,}")
                                        st.cache_data.clear()

                                        st.session_state.msg_exito_recibo = (
                                            f"✅ Recibo registrado con éxito (ID: {id_reg} | Factura: {n_fac} | Valor: ${valor:,.0f}). "
                                            "El formulario ha sido limpiado para un nuevo registro."
                                        )
                                        st.session_state.upload_key += 1
                                        st.rerun()

    with tab2:
        df_rec = cargar_hoja("REGISTRO_RECIBOS")
        if not df_rec.empty:
            mis_rec = df_rec[df_rec["USUARIO"].astype(str).str.upper() == str(user["USUARIO"]).upper()]
            if not mis_rec.empty:
                cols = [c for c in ["ID_REGISTRO", "FECHA_RECIBO", "N_FACTURA", "PLACA_RECIBO", "VALOR", "ESTADO_AUDITORIA", "ESTADO_PAGO"] if c in mis_rec.columns]
                st.dataframe(mis_rec[cols], use_container_width=True, hide_index=True)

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
        df_con = cargar_hoja("CONSIGNACIONES")
        if not df_con.empty:
            mis_pagos = df_con[df_con["PLACA"].astype(str).str.upper() == str(user["PLACA_ASIGNADA"]).upper()]
            if not mis_pagos.empty:
                cols_c = [c for c in ["ID_PAGO", "FECHA_CONSIGNACION", "QUINCENA", "VALOR_CONSIGNADO", "ID_REGISTRO_RELACIONADO", "OBSERVACIONES"] if c in mis_pagos.columns]
                st.dataframe(mis_pagos[cols_c], use_container_width=True, hide_index=True)

                c1, c2 = st.columns([2, 1])
                sel_p = c1.selectbox("Selecciona ID de consignación", mis_pagos["ID_PAGO"].tolist(), key="m_ver_pago")
                fila_p = mis_pagos[mis_pagos["ID_PAGO"].astype(str) == str(sel_p)].iloc[0]
                if c2.button("👁️ Ver Comprobante", use_container_width=True):
                    mostrar_soporte_privado(fila_p.get("LINK_COMPROBANTE", ""), f"Transferencia {sel_p} por ${fila_p['VALOR_CONSIGNADO']}")
            else:
                st.info("Aún no tienes consignaciones registradas.")
        else:
            st.info("Aún no hay consignaciones en el sistema.")

# ==============================================================================
# FRAGMENTO DE MONITOREO AUTOMÁTICO (ACTUALIZA CADA 60 SEGUNDOS)
# ==============================================================================
@st.fragment(run_every=60)
def barra_metricas_en_vivo():
    df_rec = cargar_hoja("REGISTRO_RECIBOS")
    buzon = listar_buzon_drive()
    pend_pago = len(df_rec[df_rec["ESTADO_PAGO"].replace("", "PENDIENTE") == "PENDIENTE"]) if (not df_rec.empty and "ESTADO_PAGO" in df_rec.columns) else len(df_rec)
    rev_man = len(df_rec[df_rec["ESTADO_AUDITORIA"] == "REVISION MANUAL"]) if (not df_rec.empty and "ESTADO_AUDITORIA" in df_rec.columns) else 0

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("📥 En Buzón Transferencias", len(buzon))
    m2.metric("⏳ Recibos Pendientes Pago", pend_pago)
    m3.metric("⚠️ En Revisión Manual", rev_man)
    m4.metric("🕒 Última sincronización", datetime.now().strftime("%H:%M:%S"))

# ==============================================================================
# VISTA ADMINISTRADOR (JULIETH / JAVIER)
# ==============================================================================
def vista_admin(user):
    c_tit, c_btn = st.columns([4, 1])
    with c_tit:
        st.subheader("Panel de Control, Auditoría y Pagos - Envigado")
    with c_btn:
        if st.button("🔄 Sincronizar Ahora", type="primary", use_container_width=True):
            sincronizar_datos()

    barra_metricas_en_vivo()
    st.markdown("---")

    t_buzon, t_recibos, t_liq, t_consig, t_log = st.tabs([
        "📥 Buzón de Transferencias",
        "🔍 Recibos en la Nube",
        "📊 Liquidación Quincenal",
        "💸 Consignación Manual",
        "📜 Trazabilidad"
    ])

    df_users = cargar_hoja("USUARIOS")
    mensajeros = df_users[df_users["ROL"].astype(str).str.upper() == "MENSAJERO"] if not df_users.empty else pd.DataFrame()
    df_rec = cargar_hoja("REGISTRO_RECIBOS")

    # --------------------------------------------------------------------------
    # TAB 1: BUZÓN DE TRANSFERENCIAS DESDE DRIVE (CERO REPROCESO)
    # --------------------------------------------------------------------------
    with t_buzon:
        st.info("Los comprobantes que compartas desde Bancolombia, Bre-B o Nequi a la carpeta **Buzon_Transferencias** aparecen aquí automáticamente.")
        archivos_buzon = listar_buzon_drive()

        if st.session_state.ultimo_whatsapp:
            wa = st.session_state.ultimo_whatsapp
            st.success(f"✅ Pago procesado para **{wa['nombre']}**.")
            if wa["url"]:
                st.markdown(
                    f'<a href="{wa["url"]}" target="_blank" class="whatsapp-btn">📲 Notificar por WhatsApp a {wa["nombre"]}</a>',
                    unsafe_allow_html=True
                )
            else:
                st.warning(f"{wa['nombre']} aún no tiene celular en la columna H de USUARIOS.")
            if st.button("Cerrar aviso de WhatsApp"):
                st.session_state.ultimo_whatsapp = None
                st.rerun()
            st.markdown("---")

        if not archivos_buzon:
            st.success("🎉 ¡El buzón está al día! No hay comprobantes pendientes por procesar.")
        else:
            opciones_buzon = [f"{a['nombre']} ({a['fecha']})" for a in archivos_buzon]
            idx_sel = st.selectbox("Selecciona un comprobante del buzón:", range(len(archivos_buzon)), format_func=lambda i: opciones_buzon[i])
            archivo_actual = archivos_buzon[idx_sel]

            with st.spinner("Leyendo comprobante con OCR..."):
                res_file = obtener_archivo_privado(archivo_actual["id"])

            if res_file.get("ok"):
                img_bytes = base64.b64decode(res_file["base64"])
                datos_tr = analizar_comprobante_transferencia(img_bytes)

                col_prev, col_form = st.columns([1, 1.3])
                with col_prev:
                    st.image(img_bytes, caption=f"Detectado: {datos_tr['canal']}", use_container_width=True)

                with col_form:
                    # Intentar preseleccionar el mensajero si se detectó el celular
                    lista_mens = mensajeros["NOMBRE_COMPLETO"].tolist() if not mensajeros.empty else []
                    idx_mens = 0
                    if datos_tr["celular_detectado"] and not mensajeros.empty and "CELULAR" in mensajeros.columns:
                        cels_limpios = mensajeros["CELULAR"].astype(str).apply(lambda x: re.sub(r"\D", "", x)[-10:])
                        match_c = mensajeros[cels_limpios == datos_tr["celular_detectado"][-10:]]
                        if not match_c.empty:
                            idx_mens = lista_mens.index(match_c.iloc[0]["NOMBRE_COMPLETO"])
                            st.success(f"✅ Mensajero identificado automáticamente por celular: **{match_c.iloc[0]['NOMBRE_COMPLETO']}**")

                    sel_mens_b = st.selectbox("Mensajero destinatario", lista_mens, index=idx_mens, key="buzon_mens")
                    m_info = mensajeros[mensajeros["NOMBRE_COMPLETO"] == sel_mens_b].iloc[0]
                    placa_m = m_info["PLACA_ASIGNADA"]
                    cel_m = m_info["CELULAR"] if "CELULAR" in m_info else ""

                    # Buscar recibos pendientes de ese mensajero
                    opciones_vinc = ["ANTICIPO_GENERAL (Sin atar a un solo recibo)"]
                    mapa_rec = {}
                    if not df_rec.empty:
                        rec_m = df_rec[
                            (df_rec["PLACA_ASIGNADA"].astype(str).str.upper() == str(placa_m).upper()) &
                            (df_rec.get("ESTADO_PAGO", pd.Series(["PENDIENTE"]*len(df_rec))).replace("", "PENDIENTE") == "PENDIENTE")
                        ]
                        for _, r in rec_m.iterrows():
                            lbl = f"{r['ID_REGISTRO']} | {r['FECHA_RECIBO']} | {r['N_FACTURA']} | ${r['VALOR']}"
                            opciones_vinc.append(lbl)
                            mapa_rec[lbl] = r

                    sel_vinc = st.selectbox("Asociar a registro pendiente:", opciones_vinc, key="buzon_vinc")

                    c1, c2 = st.columns(2)
                    val_tr = c1.number_input("Valor Transferido ($ COP)", min_value=0, step=500, value=int(datos_tr["valor"]), key="buzon_val")
                    f_tr = c2.date_input("Fecha Transferencia", value=datetime.strptime(datos_tr["fecha"], "%Y-%m-%d").date(), key="buzon_fec")
                    ref_tr = st.text_input("N° Comprobante / Referencia", value=datos_tr["referencia"], key="buzon_ref")
                    obs_tr = st.text_input("Observaciones", value=f"{datos_tr['canal']} Ref: {datos_tr['referencia']}" if datos_tr["referencia"] else datos_tr["canal"], key="buzon_obs")

                    # Alerta automática si el valor transferido difiere del recibo seleccionado
                    if sel_vinc in mapa_rec:
                        val_recibo = limpiar_valor_cop(mapa_rec[sel_vinc]["VALOR"])
                        dif = val_tr - val_recibo
                        if dif > 0:
                            st.warning(f"⚠️ **Transferencia MAYOR al recibo:** Se transfieren **${dif:,.0f} de más** (quedará como **Saldo a Favor** en la liquidación quincenal).")
                        elif dif < 0:
                            st.error(f"⚠️ **Transferencia MENOR al recibo:** Faltan **${abs(dif):,.0f}** por cubrir (quedará como **Saldo en Contra / Por Pagar**).")
                        else:
                            st.success("✅ El valor transferido coincide exactamente con el valor del recibo.")

                    if st.button("✅ Confirmar Pago y Archivar en Carpeta Privada", type="primary", use_container_width=True):
                        if val_tr <= 0:
                            st.error("El valor transferido debe ser mayor a 0.")
                        else:
                            with st.spinner("Archivando soporte en carpeta privada y actualizando Sheets..."):
                                id_pago = str(uuid.uuid4())[:8].upper()
                                id_reg_rel = sel_vinc.split(" | ")[0] if sel_vinc in mapa_rec else "ANTICIPO_GENERAL"
                                ext = archivo_actual["nombre"].split(".")[-1] if "." in archivo_actual["nombre"] else "jpg"
                                nuevo_nom = f"PAGO_{f_tr.strftime('%Y%m%d')}_{placa_m}_{val_tr}_{id_pago}.{ext}"

                                id_archivado = mover_archivo_de_buzon(archivo_actual["id"], nuevo_nom)

                                agregar_fila_sheet("CONSIGNACIONES", [
                                    id_pago,
                                    f_tr.strftime("%Y-%m-%d"),
                                    obtener_quincena(f_tr),
                                    sel_mens_b,
                                    placa_m,
                                    int(val_tr),
                                    id_archivado,
                                    obs_tr,
                                    id_reg_rel
                                ])

                                if id_reg_rel != "ANTICIPO_GENERAL":
                                    marcar_recibo_pagado(id_reg_rel, id_archivado)

                                registrar_log(user["USUARIO"], user["ROL"], "PAGO_BUZON", f"Pago {id_pago} | {sel_mens_b} | ${val_tr:,} | Ref: {ref_tr} | Vinculado: {id_reg_rel}")

                                detalle_wa = f"al recibo {mapa_rec[sel_vinc]['N_FACTURA']} del {mapa_rec[sel_vinc]['FECHA_RECIBO']}" if sel_vinc in mapa_rec else "a anticipo de parqueaderos"
                                msg_wa = (
                                    f"Hola {sel_mens_b}, desde SERGEM te confirmamos la transferencia por valor de "
                                    f"${val_tr:,.0f} (Comprobante: {ref_tr or id_pago}) correspondiente {detalle_wa}.\n\n"
                                    f"Ya puedes consultar y descargar tu comprobante ingresando a la app de Parqueaderos SERGEM."
                                )
                                st.session_state.ultimo_whatsapp = {
                                    "nombre": sel_mens_b,
                                    "url": generar_link_whatsapp(cel_m, msg_wa)
                                }
                                st.cache_data.clear()
                                st.rerun()

    # --------------------------------------------------------------------------
    # TAB 2: RECIBOS EN LA NUBE (AUDITORÍA + VISTA PREVIA PRIVADA)
    # --------------------------------------------------------------------------
    with t_recibos:
        if df_rec.empty:
            st.info("No hay recibos registrados todavía.")
        else:
            c_f1, c_f2 = st.columns(2)
            filtro_aud = c_f1.selectbox("Filtrar por auditoría:", ["TODOS", "REVISION MANUAL", "APROBADO", "RECHAZADO"])
            filtro_pago = c_f2.selectbox("Filtrar por pago:", ["TODOS", "PENDIENTE", "PAGADO"])

            df_show = df_rec.copy()
            if filtro_aud != "TODOS":
                df_show = df_show[df_show["ESTADO_AUDITORIA"] == filtro_aud]
            if filtro_pago != "TODOS" and "ESTADO_PAGO" in df_show.columns:
                df_show = df_show[df_show["ESTADO_PAGO"].replace("", "PENDIENTE") == filtro_pago]

            cols_rec = [c for c in [
                "ID_REGISTRO", "FECHA_RECIBO", "MENSAJERO", "PLACA_ASIGNADA", "PLACA_RECIBO",
                "N_FACTURA", "VALOR", "ESTADO_AUDITORIA", "ESTADO_PAGO"
            ] if c in df_show.columns]
            st.dataframe(df_show[cols_rec], use_container_width=True, hide_index=True)

            st.markdown("---")
            col_vis, col_aud = st.columns(2)

            with col_vis:
                st.markdown("**👁️ Ver soportes en ventana privada:**")
                id_ver = st.selectbox("Selecciona ID Registro", df_rec["ID_REGISTRO"].tolist(), key="adm_ver_id")
                fila_v = df_rec[df_rec["ID_REGISTRO"].astype(str) == str(id_ver)].iloc[0]
                b1, b2 = st.columns(2)
                if b1.button("👁️ Ver Recibo Parqueadero", use_container_width=True):
                    mostrar_soporte_privado(fila_v.get("LINK_FOTO_DRIVE", ""), f"Recibo {fila_v['N_FACTURA']} - {fila_v['MENSAJERO']}")
                if b2.button("👁️ Ver Soporte de Pago", use_container_width=True):
                    mostrar_soporte_privado(fila_v.get("LINK_PAGO", ""), f"Soporte Pago - ID {id_ver}")

            with col_aud:
                st.markdown("**✏️ Cambiar estado de auditoría:**")
                id_aud = st.selectbox("ID Registro a auditar", df_rec["ID_REGISTRO"].tolist(), key="adm_aud_id")
                nuevo_est = st.selectbox("Nuevo Estado", ["APROBADO", "RECHAZADO", "REVISION MANUAL"])
                if st.button("Actualizar Estado", type="primary", use_container_width=True):
                    if actualizar_estado_recibo(id_aud, nuevo_est):
                        registrar_log(user["USUARIO"], user["ROL"], "CAMBIO_ESTADO", f"ID {id_aud} cambiado a {nuevo_est}")
                        st.cache_data.clear()
                        st.success(f"Registro {id_aud} actualizado a {nuevo_est}.")
                        st.rerun()

    # --------------------------------------------------------------------------
    # TAB 3: LIQUIDACIÓN QUINCENAL
    # --------------------------------------------------------------------------
    with t_liq:
        valores = cargar_matriz_raw("LIQUIDACION_QUINCENAL")
        if len(valores) > 4:
            df_liq = pd.DataFrame(valores[4:], columns=valores[3])
            st.dataframe(df_liq, use_container_width=True, height=550, hide_index=True)
            csv = df_liq.to_csv(index=False).encode("utf-8-sig")
            st.download_button("⬇️ Descargar Liquidación (CSV)", csv, "liquidacion_envigado.csv", "text/csv")

    # --------------------------------------------------------------------------
    # TAB 4: CONSIGNACIÓN MANUAL (RESPALDO CON OCR)
    # --------------------------------------------------------------------------
    with t_consig:
        st.markdown("Usa esta opción si deseas subir un comprobante directamente desde tu computador o galería.")
        archivo_man = st.file_uploader("Subir comprobante de transferencia (Imagen o PDF)", type=["jpg", "jpeg", "png", "pdf"], key="up_man_consig")
        datos_man = {"valor": 0, "referencia": "", "fecha": date.today().strftime("%Y-%m-%d"), "canal": "Transferencia"}

        if archivo_man is not None and not archivo_man.name.lower().endswith(".pdf"):
            with st.spinner("Leyendo comprobante con OCR..."):
                datos_man = analizar_comprobante_transferencia(archivo_man.getvalue())
            st.success(f"OCR detectado ({datos_man['canal']}): **${datos_man['valor']:,.0f}** | Ref: **{datos_man['referencia']}**")

        if not mensajeros.empty:
            with st.form("form_consig_manual"):
                c1, c2 = st.columns(2)
                f_pago = c1.date_input("Fecha de consignación", value=datetime.strptime(datos_man["fecha"], "%Y-%m-%d").date())
                sel_mens = c2.selectbox("Mensajero", mensajeros["NOMBRE_COMPLETO"].tolist())
                val_pago = st.number_input("Valor Consignado ($ COP)", min_value=0, step=500, value=int(datos_man["valor"]))
                obs_pago = st.text_input("Observaciones", value=f"{datos_man['canal']} Ref: {datos_man['referencia']}" if datos_man["referencia"] else "")
                guardar_pago = st.form_submit_button("Guardar Consignación", type="primary")

                if guardar_pago and val_pago > 0:
                    with st.spinner("Guardando soporte privado y registrando consignación..."):
                        m_info = mensajeros[mensajeros["NOMBRE_COMPLETO"] == sel_mens].iloc[0]
                        placa_m = m_info["PLACA_ASIGNADA"]
                        cel_m = m_info["CELULAR"] if "CELULAR" in m_info else ""

                        id_sop = ""
                        if archivo_man is not None:
                            ext = archivo_man.name.split(".")[-1].lower()
                            mime = "application/pdf" if ext == "pdf" else f"image/{'jpeg' if ext in ['jpg', 'jpeg'] else ext}"
                            nom_sop = f"ANTICIPO_{f_pago.strftime('%Y%m%d')}_{placa_m}_{int(val_pago)}.{ext}"
                            id_sop = subir_soporte_drive(archivo_man.getvalue(), nom_sop, tipo="transferencia", mime_type=mime)

                        id_pago = str(uuid.uuid4())[:8].upper()
                        agregar_fila_sheet("CONSIGNACIONES", [
                            id_pago,
                            f_pago.strftime("%Y-%m-%d"),
                            obtener_quincena(f_pago),
                            sel_mens,
                            placa_m,
                            int(val_pago),
                            id_sop,
                            obs_pago,
                            "ANTICIPO_GENERAL"
                        ])
                        registrar_log(user["USUARIO"], user["ROL"], "ANTICIPO_MANUAL", f"ID {id_pago} | {sel_mens} | ${val_pago:,}")
                        st.cache_data.clear()
                        st.success(f"✅ Consignación de ${val_pago:,.0f} registrada para {sel_mens}.")

                        msg_wa = (
                            f"Hola {sel_mens}, desde SERGEM te confirmamos el envío de transferencia para parqueaderos "
                            f"por valor de ${val_pago:,.0f} ({f_pago.strftime('%Y-%m-%d')}). Ya puedes ver tu soporte en la app."
                        )
                        url_wa = generar_link_whatsapp(cel_m, msg_wa)
                        if url_wa:
                            st.markdown(
                                f'<a href="{url_wa}" target="_blank" class="whatsapp-btn">📲 Notificar por WhatsApp a {sel_mens}</a>',
                                unsafe_allow_html=True
                            )

    # --------------------------------------------------------------------------
    # TAB 5: TRAZABILIDAD
    # --------------------------------------------------------------------------
    with t_log:
        df_log = cargar_hoja("TRAZABILIDAD")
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
    with st.sidebar:
        st.image("sergemLogo.png", use_container_width=True)
        st.markdown("---")
        st.write(f"👤 **{st.session_state.user['NOMBRE_COMPLETO']}**")
        st.write(f"🏷️ Rol: `{st.session_state.user['ROL']}`")
        if st.button("Cerrar Sesión", use_container_width=True):
            registrar_log(st.session_state.user["USUARIO"], st.session_state.user["ROL"], "CIERRE_SESION", "Salida del sistema")
            st.session_state.user = None
            st.session_state.ultimo_whatsapp = None
            st.rerun()

    if str(st.session_state.user["ROL"]).upper() == "ADMIN":
        vista_admin(st.session_state.user)
    else:
        vista_mensajero(st.session_state.user)

import io
import re
import uuid
import base64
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
    </style>
""", unsafe_allow_html=True)

APPS_SCRIPT_URL = st.secrets["APPS_SCRIPT_URL"]

# ==============================================================================
# CONEXIÓN CON GOOGLE APPS SCRIPT (SHEETS + DRIVE)
# ==============================================================================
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

def cargar_matriz_raw(nombre_hoja):
    resp = requests.get(APPS_SCRIPT_URL, params={"hoja": nombre_hoja}, timeout=30)
    resp.raise_for_status()
    data_json = resp.json()
    return data_json.get("data", []) if data_json.get("ok") else []

def subir_soporte_drive(file_bytes, filename, tipo="recibo", mime_type="image/jpeg"):
    payload = {
        "accion": "subir_soporte",
        "tipo": tipo,  # "recibo" o "transferencia"
        "nombre_archivo": filename,
        "mime_type": mime_type,
        "archivo_base64": base64.b64encode(file_bytes).decode("utf-8")
    }
    resp = requests.post(APPS_SCRIPT_URL, json=payload, timeout=45)
    resp.raise_for_status()
    res = resp.json()
    if not res.get("ok"):
        raise RuntimeError(res.get("error", "Error subiendo archivo a Drive"))
    return res.get("url", "")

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

def obtener_quincena(fecha_dt):
    q = "1Q" if fecha_dt.day <= 15 else "2Q"
    return f"{fecha_dt.strftime('%Y-%m')}-{q}"

# ==============================================================================
# MOTOR DE LECTURA: QR DIAN (pyzbar) + OCR TESSERACT (COSTO $0)
# ==============================================================================
MESES_ES = {
    "ENE": "01", "FEB": "02", "MAR": "03", "ABR": "04",
    "MAY": "05", "JUN": "06", "JUL": "07", "AGO": "08",
    "SEP": "09", "OCT": "10", "NOV": "11", "DIC": "12"
}

def limpiar_valor_cop(texto_num):
    """Convierte '$21.000,00' o '21,000.00' a entero 21000 sin cortar en 21."""
    sin_dec = re.sub(r"[\.,]\d{2}$", "", texto_num.strip())
    solo_digitos = re.sub(r"\D", "", sin_dec)
    return int(solo_digitos) if solo_digitos.isdigit() else 0

def analizar_recibo(image_bytes):
    pil_img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    img_np = np.array(pil_img)
    img_bgr = cv2.cvtColor(img_np, cv2.COLOR_RGB2BGR)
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

    # 1. Lector QR DIAN con pyzbar (intenta en gris y con alto contraste Otsu)
    qr_texto = ""
    for variante in [gray, cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[1]]:
        qrs = decode_qr(variante)
        if qrs:
            # Toma el QR más largo (el de la DIAN tiene el CUFE; el pequeño de abajo es solo URL)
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

    # 2. OCR Tesseract sobre escala de grises limpia (sin adaptiveThreshold destructivo)
    texto = pytesseract.image_to_string(gray, lang="spa+eng", config="--psm 4")

    # Placa después de 'Placa' o 'Prepago'
    m_placa_ctx = re.search(r"(?:Placa|Prepago)\s*[:\-]?\s*([A-Z0-9]{6})", texto, re.IGNORECASE)
    if m_placa_ctx:
        resultado["placa_recibo"] = m_placa_ctx.group(1).upper()
    else:
        m_placa_gen = re.search(r"\b([A-Z]{3}\d{3}|[A-Z]{3}\d{2}[A-Z])\b", texto.upper())
        if m_placa_gen:
            resultado["placa_recibo"] = m_placa_gen.group(1)

    # Respaldo de Número de Factura (VID-XXXXX)
    if not resultado["n_factura"]:
        m_vid = re.search(r"\b(VID[\-\s]?\d+)\b", texto, re.IGNORECASE)
        if m_vid:
            resultado["n_factura"] = m_vid.group(1).upper().replace(" ", "-")

    # Respaldo de Fecha (formato 2026-DIC-10 o 10/DIC/2026)
    if not resultado["qr_detectado"]:
        m_f1 = re.search(r"(\d{4})[\-\/]([A-Z]{3})[\-\/](\d{2})", texto.upper())
        m_f2 = re.search(r"(\d{2})[\-\/]([A-Z]{3})[\-\/](\d{4})", texto.upper())
        if m_f1 and m_f1.group(2) in MESES_ES:
            resultado["fecha_recibo"] = f"{m_f1.group(1)}-{MESES_ES[m_f1.group(2)]}-{m_f1.group(3)}"
        elif m_f2 and m_f2.group(2) in MESES_ES:
            resultado["fecha_recibo"] = f"{m_f2.group(3)}-{MESES_ES[m_f2.group(2)]}-{m_f2.group(1)}"

    # Respaldo de Valor Total
    if resultado["valor"] == 0:
        m_tot = re.search(r"TOTAL\s*[:\.\s]*\$?\s*([\d\.,]+)", texto, re.IGNORECASE)
        if m_tot:
            resultado["valor"] = limpiar_valor_cop(m_tot.group(1))

    # Respaldo de CUFE
    if not resultado["cufe"]:
        m_cufe_txt = re.search(r"\b([a-f0-9]{64,96})\b", texto.replace("\n", "").replace(" ", ""))
        if m_cufe_txt:
            resultado["cufe"] = m_cufe_txt.group(1)

    if resultado["qr_detectado"] or (resultado["valor"] >= 1000 and (resultado["placa_recibo"] or resultado["n_factura"])):
        resultado["calidad_ok"] = True

    return resultado

# ==============================================================================
# SISTEMA DE LOGIN
# ==============================================================================
if "user" not in st.session_state:
    st.session_state.user = None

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
                        st.session_state.user = match.iloc[0].to_dict()
                        st.rerun()
                    else:
                        st.error("Usuario o contraseña incorrectos, o cuenta inactiva.")

# ==============================================================================
# VISTA MENSAJERO
# ==============================================================================
def vista_mensajero(user):
    st.subheader(f"Bienvenido, {user['NOMBRE_COMPLETO']}")
    st.caption(f"Placa asignada: **{user['PLACA_ASIGNADA']}** | Vehículo: **{user['TIPO_VEHICULO']}**")

    tab1, tab2 = st.tabs(["📸 Subir Nuevo Recibo", "📋 Mis Recibos Registrados"])

    with tab1:
        st.info("Toma una foto clara y recta de la tirilla asegurándote de que el código QR y la placa sean visibles.")
        modo = st.radio("¿Cómo deseas cargar el recibo?", ["Subir desde galería", "Tomar foto con cámara"], horizontal=True)
        archivo = st.file_uploader("Selecciona la foto del recibo", type=["jpg", "jpeg", "png"]) if modo == "Subir desde galería" else st.camera_input("Toma la foto del recibo")

        if archivo is not None:
            img_bytes = archivo.getvalue()
            col_img, col_data = st.columns([1, 1.2])

            with col_img:
                st.image(img_bytes, caption="Vista previa del recibo", use_container_width=True)

            with col_data:
                with st.spinner("Analizando QR DIAN y extrayendo datos..."):
                    datos = analizar_recibo(img_bytes)

                if not datos["calidad_ok"]:
                    st.error("❌ La foto está borrosa o incompleta. No se pudo leer el QR ni los datos mínimos. Tómala de nuevo con mejor luz.")
                else:
                    if datos["qr_detectado"]:
                        st.success("✅ Código QR DIAN leído correctamente.")
                    else:
                        st.warning("⚠️ No se detectó QR, pero se extrajeron datos por OCR. Verifica los campos.")

                    with st.form("confirmar_recibo"):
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
                                with st.spinner("Validando duplicados y guardando en Drive..."):
                                    df_rec = cargar_hoja("REGISTRO_RECIBOS")
                                    dup_cufe = (datos["cufe"] != "") and (not df_rec.empty) and (datos["cufe"] in df_rec["CUFE"].astype(str).values)
                                    dup_fac = (not df_rec.empty) and (n_fac in df_rec["N_FACTURA"].astype(str).values)

                                    if dup_cufe or dup_fac:
                                        st.error(f"🚫 DUPLICADO DETECTADO: La factura {n_fac} ya fue registrada anteriormente.")
                                    else:
                                        nombre_archivo = f"{f_recibo.strftime('%Y%m%d')}_{user['PLACA_ASIGNADA']}_{n_fac}_{valor}.jpg"
                                        link_drive = subir_soporte_drive(img_bytes, nombre_archivo, tipo="recibo", mime_type="image/jpeg")

                                        estado_aud = "APROBADO" if placa_leida == str(user["PLACA_ASIGNADA"]).upper() else "REVISION MANUAL"
                                        if estado_aud == "REVISION MANUAL":
                                            obs = f"Placa recibo ({placa_leida}) distinta a asignada ({user['PLACA_ASIGNADA']}). " + obs

                                        nueva_fila = [
                                            str(uuid.uuid4())[:8].upper(),
                                            datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                                            f_recibo.strftime("%Y-%m-%d"),
                                            obtener_quincena(f_recibo),
                                            user["USUARIO"],
                                            user["NOMBRE_COMPLETO"],
                                            user["PLACA_ASIGNADA"],
                                            placa_leida,
                                            n_fac,
                                            int(valor),
                                            datos["cufe"],
                                            link_drive,
                                            estado_aud,
                                            obs
                                        ]
                                        agregar_fila_sheet("REGISTRO_RECIBOS", nueva_fila)
                                        st.success("✅ ¡Recibo registrado con éxito!")
                                        st.balloons()

    with tab2:
        df_rec = cargar_hoja("REGISTRO_RECIBOS")
        if not df_rec.empty:
            mis_recibos = df_rec[df_rec["USUARIO"].astype(str).str.upper() == str(user["USUARIO"]).upper()]
            st.dataframe(
                mis_recibos[["FECHA_RECIBO", "N_FACTURA", "VALOR", "ESTADO_AUDITORIA", "LINK_FOTO_DRIVE"]],
                use_container_width=True,
                column_config={"LINK_FOTO_DRIVE": st.column_config.LinkColumn("Ver Foto")}
            )
        else:
            st.info("Aún no tienes recibos registrados.")

# ==============================================================================
# VISTA ADMINISTRADOR (JULIETH / JAVIER)
# ==============================================================================
def vista_admin(user):
    st.subheader("Panel de Control y Liquidación - Envigado")
    t1, t2, t3 = st.tabs(["📊 Liquidación Quincenal", "🔍 Auditoría de Recibos", "💸 Registrar Consignación"])

    with t1:
        valores = cargar_matriz_raw("LIQUIDACION_QUINCENAL")
        if len(valores) > 4:
            df_liq = pd.DataFrame(valores[4:], columns=valores[3])
            st.dataframe(df_liq, use_container_width=True, height=550)
            csv = df_liq.to_csv(index=False).encode("utf-8-sig")
            st.download_button("⬇️ Descargar Liquidación (CSV)", csv, "liquidacion_envigado.csv", "text/csv")

    with t2:
        df_rec = cargar_hoja("REGISTRO_RECIBOS")
        if df_rec.empty:
            st.info("No hay recibos registrados todavía.")
        else:
            filtro = st.selectbox("Filtrar por estado:", ["TODOS", "REVISION MANUAL", "APROBADO", "RECHAZADO"])
            df_show = df_rec if filtro == "TODOS" else df_rec[df_rec["ESTADO_AUDITORIA"] == filtro]
            st.dataframe(
                df_show[["ID_REGISTRO", "FECHA_RECIBO", "MENSAJERO", "PLACA_ASIGNADA", "PLACA_RECIBO", "N_FACTURA", "VALOR", "ESTADO_AUDITORIA", "LINK_FOTO_DRIVE"]],
                use_container_width=True,
                column_config={"LINK_FOTO_DRIVE": st.column_config.LinkColumn("Foto en Drive")}
            )

            with st.expander("Cambiar estado de un recibo"):
                c1, c2, c3 = st.columns(3)
                id_sel = c1.selectbox("ID Registro", df_rec["ID_REGISTRO"].tolist())
                nuevo_est = c2.selectbox("Nuevo Estado", ["APROBADO", "RECHAZADO", "REVISION MANUAL"])
                if c3.button("Actualizar Estado", type="primary"):
                    if actualizar_estado_recibo(id_sel, nuevo_est):
                        st.success(f"Registro {id_sel} actualizado a {nuevo_est}.")
                        st.rerun()
                    else:
                        st.error("No se pudo actualizar el estado.")

    with t3:
        df_users = cargar_hoja("USUARIOS")
        mensajeros = df_users[df_users["ROL"] == "MENSAJERO"]
        with st.form("form_consignacion"):
            c1, c2 = st.columns(2)
            f_pago = c1.date_input("Fecha de consignación", value=date.today())
            sel_mens = c2.selectbox("Mensajero", mensajeros["NOMBRE_COMPLETO"].tolist())
            val_pago = st.number_input("Valor Consignado ($ COP)", min_value=0, step=1000)
            soporte_file = st.file_uploader("Subir comprobante de transferencia (Imagen o PDF)", type=["jpg", "jpeg", "png", "pdf"])
            obs_pago = st.text_input("Observaciones")
            guardar_pago = st.form_submit_button("Guardar Consignación", type="primary")

            if guardar_pago and val_pago > 0:
                with st.spinner("Subiendo comprobante y registrando consignación..."):
                    placa_m = mensajeros[mensajeros["NOMBRE_COMPLETO"] == sel_mens]["PLACA_ASIGNADA"].values[0]
                    link_sop = ""
                    if soporte_file is not None:
                        ext = soporte_file.name.split(".")[-1].lower()
                        mime = "application/pdf" if ext == "pdf" else f"image/{'jpeg' if ext in ['jpg', 'jpeg'] else ext}"
                        nom_sop = f"PAGO_{f_pago.strftime('%Y%m%d')}_{placa_m}_{int(val_pago)}.{ext}"
                        link_sop = subir_soporte_drive(soporte_file.getvalue(), nom_sop, tipo="transferencia", mime_type=mime)

                    agregar_fila_sheet("CONSIGNACIONES", [
                        str(uuid.uuid4())[:8].upper(),
                        f_pago.strftime("%Y-%m-%d"),
                        obtener_quincena(f_pago),
                        sel_mens,
                        placa_m,
                        int(val_pago),
                        link_sop,
                        obs_pago
                    ])
                    st.success(f"✅ Consignación de ${val_pago:,.0f} registrada para {sel_mens}.")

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
            st.session_state.user = None
            st.rerun()

    if st.session_state.user["ROL"] == "ADMIN":
        vista_admin(st.session_state.user)
    else:
        vista_mensajero(st.session_state.user)

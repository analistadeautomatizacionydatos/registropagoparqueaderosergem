import io
import re
import uuid
from datetime import datetime, date
import numpy as np
import pandas as pd
import cv2
import pytesseract
from PIL import Image
import streamlit as st
import gspread
from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseUpload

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
    .main-header {
        display: flex;
        align-items: center;
        padding-bottom: 10px;
        border-bottom: 2px solid #E30613;
        margin-bottom: 20px;
    }
    .stButton>button {
        border-radius: 8px;
        font-weight: 600;
    }
    div[data-testid="stMetricValue"] {
        color: #1B365D;
    }
    </style>
""", unsafe_allow_html=True)

# ==============================================================================
# CONEXIÓN A GOOGLE SHEETS Y GOOGLE DRIVE
# ==============================================================================
SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive"
]

@st.cache_resource
def get_google_clients():
    creds_dict = dict(st.secrets["gcp_service_account"])
    creds = Credentials.from_service_account_info(creds_dict, scopes=SCOPES)
    gc = gspread.authorize(creds)
    drive_service = build("drive", "v3", credentials=creds)
    sheet = gc.open_by_key(st.secrets["SPREADSHEET_ID"])
    return sheet, drive_service

def cargar_hoja(nombre_hoja):
    sheet, _ = get_google_clients()
    ws = sheet.worksheet(nombre_hoja)
    data = ws.get_all_records()
    return pd.DataFrame(data), ws

def subir_imagen_drive(image_bytes, filename):
    _, drive_service = get_google_clients()
    folder_id = st.secrets["DRIVE_FOLDER_ID"]
    file_metadata = {"name": filename, "parents": [folder_id]}
    media = MediaIoBaseUpload(io.BytesIO(image_bytes), mimetype="image/jpeg", resumable=True)
    uploaded = drive_service.files().create(
        body=file_metadata,
        media_body=media,
        fields="id, webViewLink",
        supportsAllDrives=True
    ).execute()
    return uploaded.get("webViewLink", "")

def obtener_quincena(fecha_dt):
    q = "1Q" if fecha_dt.day <= 15 else "2Q"
    return f"{fecha_dt.strftime('%Y-%m')}-{q}"

# ==============================================================================
# MOTOR DE LECTURA: QR DIAN + OCR TESSERACT (COSTO $0)
# ==============================================================================
def analizar_recibo(image_bytes):
    pil_img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    img_np = np.array(pil_img)
    img_bgr = cv2.cvtColor(img_np, cv2.COLOR_RGB2BGR)

    resultado = {
        "n_factura": "",
        "fecha_recibo": date.today().strftime("%Y-%m-%d"),
        "valor": 0,
        "cufe": "",
        "placa_recibo": "",
        "qr_detectado": False,
        "calidad_ok": False,
        "texto_ocr": ""
    }

    # 1. Intentar leer Código QR DIAN con OpenCV
    detector = cv2.QRCodeDetector()
    qr_data, _, _ = detector.detectAndDecode(img_bgr)

    if qr_data:
        resultado["qr_detectado"] = True
        # Extraer campos típicos del QR de Factura Electrónica DIAN
        m_fac = re.search(r"NumFac[:=]\s*([A-Z0-9\-]+)", qr_data, re.IGNORECASE)
        m_fec = re.search(r"FecFac[:=]\s*(\d{4}-\d{2}-\d{2})", qr_data, re.IGNORECASE)
        m_val = re.search(r"ValTolFac[:=]\s*([\d\.]+)", qr_data, re.IGNORECASE)
        m_cufe = re.search(r"(?:CUFE|documentkey)[:=]\s*([a-fA-F0-9]{40,})", qr_data, re.IGNORECASE)

        if m_fac: resultado["n_factura"] = m_fac.group(1).strip()
        if m_fec: resultado["fecha_recibo"] = m_fec.group(1).strip()
        if m_val: resultado["valor"] = int(float(m_val.group(1)))
        if m_cufe: resultado["cufe"] = m_cufe.group(1).strip()

    # 2. Preprocesamiento + OCR (Tesseract) para Placa y respaldo de datos
    gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)
    gray = cv2.GaussianBlur(gray, (3, 3), 0)
    thresh = cv2.adaptiveThreshold(
        gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 15, 8
    )
    texto = pytesseract.image_to_string(thresh, lang="spa+eng", config="--psm 6")
    resultado["texto_ocr"] = texto

    # Buscar placa (Carros: ABC123 | Motos: ABC12D) después de 'Placa' o 'Prepago'
    m_placa_ctx = re.search(r"(?:Placa|Prepago)\s*[:\-]?\s*([A-Z]{3}\d{2}[A-Z0-9])", texto, re.IGNORECASE)
    if m_placa_ctx:
        resultado["placa_recibo"] = m_placa_ctx.group(1).upper()
    else:
        m_placa_gen = re.search(r"\b([A-Z]{3}\d{3}|[A-Z]{3}\d{2}[A-Z])\b", texto.upper())
        if m_placa_gen:
            resultado["placa_recibo"] = m_placa_gen.group(1)

    # Respaldo de Número de Factura (ej. VID-61269) si el QR no lo dio
    if not resultado["n_factura"]:
        m_vid = re.search(r"\b(VID-\d+)\b", texto, re.IGNORECASE)
        if m_vid:
            resultado["n_factura"] = m_vid.group(1).upper()

    # Respaldo de Valor Total si el QR no lo dio
    if resultado["valor"] == 0:
        m_tot = re.search(r"TOTAL\s*[:$]?\s*\$?\s*([\d\.,]+)", texto, re.IGNORECASE)
        if m_tot:
            val_limpio = m_tot.group(1).replace(".", "").split(",")[0]
            if val_limpio.isdigit():
                resultado["valor"] = int(val_limpio)

    # Respaldo de CUFE por texto si el QR no se leyó
    if not resultado["cufe"]:
        m_cufe_txt = re.search(r"\b([a-f0-9]{64,96})\b", texto.replace("\n", "").replace(" ", ""))
        if m_cufe_txt:
            resultado["cufe"] = m_cufe_txt.group(1)

    # Validar calidad mínima (si leyó QR o al menos Valor + Placa/Factura)
    if resultado["qr_detectado"] or (resultado["valor"] > 0 and (resultado["placa_recibo"] or resultado["n_factura"])):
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
                df_users, _ = cargar_hoja("USUARIOS")
                df_users["USUARIO"] = df_users["USUARIO"].astype(str).str.strip().str.upper()
                df_users["CONTRASEÑA"] = df_users["CONTRASEÑA"].astype(str).str.strip()

                match = df_users[
                    (df_users["USUARIO"] == usuario.upper()) &
                    (df_users["CONTRASEÑA"] == password) &
                    (df_users["ESTADO"].str.upper() == "ACTIVO")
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
                    st.error("❌ La foto está borrosa o incompleta. No se pudo leer el QR ni los datos mínimos. Por favor tómala de nuevo con mejor luz.")
                else:
                    if datos["qr_detectado"]:
                        st.success("✅ Código QR DIAN leído correctamente.")
                    else:
                        st.warning("⚠️ No se detectó QR, pero se extrajeron datos por OCR. Verifica los campos.")

                    with st.form("confirmar_recibo"):
                        f_recibo = st.date_input("Fecha del recibo", value=datetime.strptime(datos["fecha_recibo"], "%Y-%m-%d").date())
                        n_fac = st.text_input("Número de Factura / Recibo", value=datos["n_factura"])
                        placa_leida = st.text_input("Placa detectada en el recibo", value=datos["placa_recibo"] or user["PLACA_ASIGNADA"]).upper().strip()
                        valor = st.number_input("Valor Total ($ COP)", min_value=0, step=500, value=int(datos["valor"]))
                        obs = st.text_input("Observaciones (opcional)")
                        enviar = st.form_submit_button("Registrar Recibo", type="primary", use_container_width=True)

                        if enviar:
                            if valor <= 0 or not n_fac:
                                st.error("El valor debe ser mayor a 0 y debe tener número de factura.")
                            else:
                                df_rec, ws_rec = cargar_hoja("REGISTRO_RECIBOS")
                                # Validación antifraude de duplicados (CUFE o N° Factura)
                                dup_cufe = (datos["cufe"] != "") and (not df_rec.empty) and (datos["cufe"] in df_rec["CUFE"].astype(str).values)
                                dup_fac = (not df_rec.empty) and (n_fac in df_rec["N_FACTURA"].astype(str).values)

                                if dup_cufe or dup_fac:
                                    st.error(f"🚫 DUPLICADO DETECTADO: La factura {n_fac} ya fue registrada anteriormente.")
                                else:
                                    with st.spinner("Guardando foto en Drive y registrando en Sheets..."):
                                        nombre_archivo = f"{f_recibo.strftime('%Y%m%d')}_{user['PLACA_ASIGNADA']}_{n_fac}_{valor}.jpg"
                                        link_drive = subir_imagen_drive(img_bytes, nombre_archivo)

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
                                        ws_rec.append_row(nueva_fila, value_input_option="USER_ENTERED")
                                        st.success("✅ ¡Recibo registrado con éxito!")
                                        st.balloons()

    with tab2:
        df_rec, _ = cargar_hoja("REGISTRO_RECIBOS")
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
        sheet, _ = get_google_clients()
        ws_liq = sheet.worksheet("LIQUIDACION_QUINCENAL")
        valores = ws_liq.get_all_values()
        if len(valores) > 4:
            headers = valores[3]
            df_liq = pd.DataFrame(valores[4:], columns=headers)
            st.dataframe(df_liq, use_container_width=True, height=550)
            csv = df_liq.to_csv(index=False).encode("utf-8-sig")
            st.download_button("⬇️ Descargar Liquidación (CSV)", csv, "liquidacion_envigado.csv", "text/csv")

    with t2:
        df_rec, ws_rec = cargar_hoja("REGISTRO_RECIBOS")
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
                    cell = ws_rec.find(str(id_sel))
                    if cell:
                        ws_rec.update_cell(cell.row, 13, nuevo_est)
                        st.success(f"Registro {id_sel} actualizado a {nuevo_est}.")
                        st.rerun()

    with t3:
        df_users, _ = cargar_hoja("USUARIOS")
        mensajeros = df_users[df_users["ROL"] == "MENSAJERO"]
        with st.form("form_consignacion"):
            c1, c2 = st.columns(2)
            f_pago = c1.date_input("Fecha de consignación", value=date.today())
            sel_mens = c2.selectbox("Mensajero", mensajeros["NOMBRE_COMPLETO"].tolist())
            val_pago = st.number_input("Valor Consignado ($ COP)", min_value=0, step=1000)
            link_sop = st.text_input("Link del comprobante (opcional)")
            obs_pago = st.text_input("Observaciones")
            guardar_pago = st.form_submit_button("Guardar Consignación", type="primary")

            if guardar_pago and val_pago > 0:
                placa_m = mensajeros[mensajeros["NOMBRE_COMPLETO"] == sel_mens]["PLACA_ASIGNADA"].values[0]
                _, ws_con = cargar_hoja("CONSIGNACIONES")
                ws_con.append_row([
                    str(uuid.uuid4())[:8].upper(),
                    f_pago.strftime("%Y-%m-%d"),
                    obtener_quincena(f_pago),
                    sel_mens,
                    placa_m,
                    int(val_pago),
                    link_sop,
                    obs_pago
                ], value_input_option="USER_ENTERED")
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

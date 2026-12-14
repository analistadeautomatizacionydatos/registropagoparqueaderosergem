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
# CONEXIÓN CON GOOGLE APPS SCRIPT (SHEETS + DRIVE + TRAZABILIDAD)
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
        "tipo": tipo,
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

def marcar_recibo_pagado(id_registro, link_pago):
    payload = {
        "accion": "marcar_pagado",
        "id_registro": str(id_registro),
        "link_pago": link_pago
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
# MOTOR DE LECTURA: QR DIAN (pyzbar) + OCR TESSERACT DOBLE PASADA (COSTO $0)
# ==============================================================================
MESES_ES = {
    "ENE": "01", "FEB": "02", "MAR": "03", "ABR": "04",
    "MAY": "05", "JUN": "06", "JUL": "07", "AGO": "08",
    "SEP": "09", "OCT": "10", "NOV": "11", "DIC": "12"
}

def limpiar_valor_cop(texto_num):
    sin_dec = re.sub(r"[\.,]\d{2}$", "", texto_num.strip())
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

    # 1. Lector QR DIAN con pyzbar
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

    # 2. Primera pasada OCR
    texto = pytesseract.image_to_string(gray, lang="spa+eng", config="--psm 4")
    resultado["placa_recibo"] = extraer_placa_de_texto(texto)

    # 3. Segunda pasada enfocada (Zoom 2x + CLAHE en franja media) si no halló placa
    if not resultado["placa_recibo"]:
        h, w = gray.shape
        zona_media = gray[int(h * 0.35):int(h * 0.65), :]
        zona_zoom = cv2.resize(zona_media, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC)
        clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
        zona_contraste = clahe.apply(zona_zoom)
        texto_zona = pytesseract.image_to_string(zona_contraste, lang="spa+eng", config="--psm 6")
        resultado["placa_recibo"] = extraer_placa_de_texto(texto_zona)

    # Respaldos si no hubo QR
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
    st.subheader(f"Bienvenido, {user['NOMBRE_COMPLETO']}")
    st.caption(f"Placa asignada: **{user['PLACA_ASIGNADA']}** | Vehículo: **{user['TIPO_VEHICULO']}**")

    tab1, tab2, tab3 = st.tabs(["📸 Subir Nuevo Recibo", "📋 Mis Recibos y Estado de Pago", "💸 Mis Consignaciones Recibidas"])

    with tab1:
        # Mensaje profesional tras carga exitosa y limpieza del formulario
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

                    # Alerta informativa (no bloqueante) si la placa leída difiere de la asignada
                    placa_asig = str(user["PLACA_ASIGNADA"]).upper().strip()
                    if datos["placa_recibo"] and datos["placa_recibo"] != placa_asig:
                        st.warning(
                            f"⚠️ Atención: La placa detectada en el recibo ({datos['placa_recibo']}) "
                            f"es diferente a tu placa asignada ({placa_asig}). El registro quedará marcado para revisión."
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
                                with st.spinner("Validando duplicados y guardando en la nube..."):
                                    df_rec = cargar_hoja("REGISTRO_RECIBOS")
                                    dup_cufe = (datos["cufe"] != "") and (not df_rec.empty) and (datos["cufe"] in df_rec["CUFE"].astype(str).values)
                                    dup_fac = (not df_rec.empty) and (n_fac in df_rec["N_FACTURA"].astype(str).values)

                                    if dup_cufe or dup_fac:
                                        registrar_log(user["USUARIO"], user["ROL"], "INTENTO_DUPLICADO", f"Factura duplicada bloqueada: {n_fac}")
                                        st.error(f"DUPLICADO DETECTADO: La factura {n_fac} ya fue registrada anteriormente.")
                                    else:
                                        id_reg = str(uuid.uuid4())[:8].upper()
                                        nombre_archivo = f"{f_recibo.strftime('%Y%m%d')}_{placa_asig}_{n_fac}_{valor}.jpg"
                                        link_drive = subir_soporte_drive(img_bytes, nombre_archivo, tipo="recibo", mime_type="image/jpeg")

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
                                            link_drive,
                                            estado_aud,
                                            obs,
                                            "PENDIENTE",
                                            ""
                                        ]
                                        agregar_fila_sheet("REGISTRO_RECIBOS", nueva_fila)
                                        registrar_log(user["USUARIO"], user["ROL"], "CARGA_RECIBO", f"ID {id_reg} | Factura {n_fac} | Placa {placa_leida} | ${valor:,}")

                                        # Limpiar formulario y mostrar confirmación profesional
                                        st.session_state.msg_exito_recibo = (
                                            f"✅ Recibo registrado con éxito (ID: {id_reg} | Factura: {n_fac} | Valor: ${valor:,.0f}). "
                                            "Ya puedes cargar un nuevo recibo."
                                        )
                                        st.session_state.upload_key += 1
                                        st.rerun()

    with tab2:
        df_rec = cargar_hoja("REGISTRO_RECIBOS")
        if not df_rec.empty:
            mis_recibos = df_rec[df_rec["USUARIO"].astype(str).str.upper() == str(user["USUARIO"]).upper()]
            cols = [c for c in ["ID_REGISTRO", "FECHA_RECIBO", "N_FACTURA", "PLACA_RECIBO", "VALOR", "ESTADO_AUDITORIA", "ESTADO_PAGO", "LINK_FOTO_DRIVE", "LINK_PAGO"] if c in mis_recibos.columns]
            st.dataframe(
                mis_recibos[cols],
                use_container_width=True,
                column_config={
                    "LINK_FOTO_DRIVE": st.column_config.LinkColumn("Mi Recibo"),
                    "LINK_PAGO": st.column_config.LinkColumn("Comprobante Pago")
                }
            )
        else:
            st.info("Aún no tienes recibos registrados.")

    with tab3:
        df_con = cargar_hoja("CONSIGNACIONES")
        if not df_con.empty:
            mis_pagos = df_con[df_con["PLACA"].astype(str).str.upper() == str(user["PLACA_ASIGNADA"]).upper()]
            if not mis_pagos.empty:
                cols_c = [c for c in ["ID_PAGO", "FECHA_CONSIGNACION", "QUINCENA", "VALOR_CONSIGNADO", "ID_REGISTRO_RELACIONADO", "OBSERVACIONES", "LINK_COMPROBANTE"] if c in mis_pagos.columns]
                st.dataframe(
                    mis_pagos[cols_c],
                    use_container_width=True,
                    column_config={"LINK_COMPROBANTE": st.column_config.LinkColumn("Ver Soporte Transferencia")}
                )
            else:
                st.info("Aún no tienes consignaciones registradas.")
        else:
            st.info("Aún no hay consignaciones en el sistema.")

# ==============================================================================
# VISTA ADMINISTRADOR (JULIETH / JAVIER)
# ==============================================================================
def vista_admin(user):
    st.subheader("Panel de Control, Auditoría y Pagos - Envigado")
    t1, t2, t3, t4 = st.tabs([
        "📊 Liquidación Quincenal",
        "🔍 Recibos en la Nube y Pagos",
        "💸 Consignaciones / Anticipos",
        "📜 Trazabilidad"
    ])

    df_users = cargar_hoja("USUARIOS")
    mensajeros = df_users[df_users["ROL"].astype(str).str.upper() == "MENSAJERO"] if not df_users.empty else pd.DataFrame()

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
                "N_FACTURA", "VALOR", "ESTADO_AUDITORIA", "ESTADO_PAGO", "LINK_FOTO_DRIVE", "LINK_PAGO"
            ] if c in df_show.columns]

            st.dataframe(
                df_show[cols_rec],
                use_container_width=True,
                column_config={
                    "LINK_FOTO_DRIVE": st.column_config.LinkColumn("Recibo Parqueadero"),
                    "LINK_PAGO": st.column_config.LinkColumn("Soporte Pago")
                }
            )

            st.markdown("---")
            col_aud, col_pag = st.columns(2)

            with col_aud:
                with st.expander("✏️ Cambiar estado de auditoría", expanded=False):
                    id_sel = st.selectbox("ID Registro", df_rec["ID_REGISTRO"].tolist(), key="sel_aud_id")
                    nuevo_est = st.selectbox("Nuevo Estado", ["APROBADO", "RECHAZADO", "REVISION MANUAL"])
                    if st.button("Actualizar Estado", type="primary"):
                        if actualizar_estado_recibo(id_sel, nuevo_est):
                            registrar_log(user["USUARIO"], user["ROL"], "CAMBIO_ESTADO", f"ID {id_sel} cambiado a {nuevo_est}")
                            st.success(f"Registro {id_sel} actualizado a {nuevo_est}.")
                            st.rerun()
                        else:
                            st.error("No se pudo actualizar el estado.")

            with col_pag:
                with st.expander("💳 Adjuntar comprobante de pago a un registro", expanded=True):
                    opciones_rec = [
                        f"{r['ID_REGISTRO']} | {r['MENSAJERO']} | {r['N_FACTURA']} | ${r['VALOR']}"
                        for _, r in df_rec.iterrows()
                    ]
                    sel_label = st.selectbox("Selecciona el registro a pagar", opciones_rec)
                    id_elegido = sel_label.split(" | ")[0]
                    reg_info = df_rec[df_rec["ID_REGISTRO"].astype(str) == id_elegido].iloc[0]

                    soporte_reg = st.file_uploader("Adjuntar comprobante de transferencia (Imagen o PDF)", type=["jpg", "jpeg", "png", "pdf"], key="up_pago_reg")
                    obs_reg_pago = st.text_input("Nota del pago (opcional)", key="obs_pago_reg")

                    if st.button("Registrar Pago y Generar WhatsApp", type="primary", use_container_width=True):
                        if soporte_reg is None:
                            st.error("Por favor adjunta el comprobante de transferencia.")
                        else:
                            with st.spinner("Subiendo comprobante y vinculando al registro..."):
                                ext = soporte_reg.name.split(".")[-1].lower()
                                mime = "application/pdf" if ext == "pdf" else f"image/{'jpeg' if ext in ['jpg', 'jpeg'] else ext}"
                                f_hoy = date.today()
                                valor_limpio = int(re.sub(r"\D", "", str(reg_info["VALOR"])) or 0)
                                nom_sop = f"PAGO_{f_hoy.strftime('%Y%m%d')}_{reg_info['PLACA_ASIGNADA']}_{id_elegido}.{ext}"
                                link_sop = subir_soporte_drive(soporte_reg.getvalue(), nom_sop, tipo="transferencia", mime_type=mime)

                                # 1. Guardar en CONSIGNACIONES vinculado al ID_REGISTRO
                                id_pago = str(uuid.uuid4())[:8].upper()
                                agregar_fila_sheet("CONSIGNACIONES", [
                                    id_pago,
                                    f_hoy.strftime("%Y-%m-%d"),
                                    obtener_quincena(f_hoy),
                                    reg_info["MENSAJERO"],
                                    reg_info["PLACA_ASIGNADA"],
                                    valor_limpio,
                                    link_sop,
                                    obs_reg_pago or f"Pago factura {reg_info['N_FACTURA']}",
                                    id_elegido
                                ])
                                # 2. Marcar registro como PAGADO en REGISTRO_RECIBOS
                                marcar_recibo_pagado(id_elegido, link_sop)
                                registrar_log(user["USUARIO"], user["ROL"], "PAGO_REGISTRO", f"Pago {id_pago} vinculado a ID {id_elegido} ({reg_info['MENSAJERO']}) por ${valor_limpio:,}")

                                # 3. Preparar botón de WhatsApp usando columna H (CELULAR)
                                cel = ""
                                if not mensajeros.empty and "CELULAR" in mensajeros.columns:
                                    m_row = mensajeros[mensajeros["PLACA_ASIGNADA"].astype(str).str.upper() == str(reg_info["PLACA_ASIGNADA"]).upper()]
                                    if not m_row.empty:
                                        cel = m_row.iloc[0]["CELULAR"]

                                msg_wa = (
                                    f"Hola {reg_info['MENSAJERO']}, desde SERGEM te enviamos el soporte de transferencia "
                                    f"correspondiente al parqueadero del {reg_info['FECHA_RECIBO']} (Factura {reg_info['N_FACTURA']}) "
                                    f"por valor de ${valor_limpio:,.0f}.\n\nPuedes ver tu comprobante aquí: {link_sop}"
                                )
                                st.session_state.ultimo_whatsapp = {
                                    "nombre": reg_info["MENSAJERO"],
                                    "url": generar_link_whatsapp(cel, msg_wa),
                                    "cel": cel
                                }
                                st.success(f"✅ Pago registrado y vinculado al registro {id_elegido}.")

            if st.session_state.ultimo_whatsapp:
                wa = st.session_state.ultimo_whatsapp
                if wa["url"]:
                    st.markdown(
                        f'<a href="{wa["url"]}" target="_blank" class="whatsapp-btn">📲 Enviar comprobante por WhatsApp a {wa["nombre"]}</a>',
                        unsafe_allow_html=True
                    )
                else:
                    st.warning(f"El pago se guardó, pero {wa['nombre']} aún no tiene número de celular en la columna H de USUARIOS.")

    with t3:
        st.markdown("Usa esta opción para registrar **anticipos generales** (no atados a un solo recibo).")
        if not mensajeros.empty:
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
                        m_info = mensajeros[mensajeros["NOMBRE_COMPLETO"] == sel_mens].iloc[0]
                        placa_m = m_info["PLACA_ASIGNADA"]
                        cel_m = m_info["CELULAR"] if "CELULAR" in m_info else ""

                        link_sop = ""
                        if soporte_file is not None:
                            ext = soporte_file.name.split(".")[-1].lower()
                            mime = "application/pdf" if ext == "pdf" else f"image/{'jpeg' if ext in ['jpg', 'jpeg'] else ext}"
                            nom_sop = f"ANTICIPO_{f_pago.strftime('%Y%m%d')}_{placa_m}_{int(val_pago)}.{ext}"
                            link_sop = subir_soporte_drive(soporte_file.getvalue(), nom_sop, tipo="transferencia", mime_type=mime)

                        id_pago = str(uuid.uuid4())[:8].upper()
                        agregar_fila_sheet("CONSIGNACIONES", [
                            id_pago,
                            f_pago.strftime("%Y-%m-%d"),
                            obtener_quincena(f_pago),
                            sel_mens,
                            placa_m,
                            int(val_pago),
                            link_sop,
                            obs_pago,
                            "ANTICIPO_GENERAL"
                        ])
                        registrar_log(user["USUARIO"], user["ROL"], "ANTICIPO_CONSIGNADO", f"ID {id_pago} | {sel_mens} | ${val_pago:,}")
                        st.success(f"✅ Consignación de ${val_pago:,.0f} registrada para {sel_mens}.")

                        msg_wa = (
                            f"Hola {sel_mens}, desde SERGEM te confirmamos el envío de transferencia para parqueaderos "
                            f"por valor de ${val_pago:,.0f} ({f_pago.strftime('%Y-%m-%d')})."
                            + (f"\n\nSoporte: {link_sop}" if link_sop else "")
                        )
                        url_wa = generar_link_whatsapp(cel_m, msg_wa)
                        if url_wa:
                            st.markdown(
                                f'<a href="{url_wa}" target="_blank" class="whatsapp-btn">📲 Enviar soporte por WhatsApp a {sel_mens}</a>',
                                unsafe_allow_html=True
                            )
                        else:
                            st.info("Agrega el celular en la columna H de USUARIOS para habilitar el botón de WhatsApp.")

    with t4:
        df_log = cargar_hoja("TRAZABILIDAD")
        if not df_log.empty:
            st.dataframe(df_log.iloc[::-1], use_container_width=True, height=500)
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

import io
import os
import re
import uuid
import pandas as pd
from decimal import Decimal
from typing import List, Optional
from datetime import datetime
from fastapi import FastAPI, Depends, HTTPException, status, UploadFile, File
from fastapi.security import OAuth2PasswordRequestForm
from fastapi.responses import StreamingResponse, HTMLResponse
from sqlalchemy.orm import Session

from database import engine, Base, SessionLocal, get_db
from models import (
    Usuario, Cartera, Deudor, Gestion, AuditLog, RolEnum,
    DeudaDetalle, DeudaAfiliado, PagoAFPRegistrado, PagoGARegistrado,
    DeudaHistorial, CargaFallida
)
from schemas import (
    UsuarioCreate, UsuarioOut, UsuarioRolUpdate, UsuarioPasswordReset,
    CarteraCreate, CarteraOut,
    DeudorOut, AsignarDeudorRequest,
    DeudaDetalleOut, CambioEstadoMesRequest, ScoringEmpresaOut,
    GestionCreate, GestionOut,
    ReporteFiltroRequest, HistorialFiltroRequest, FallidasFiltroRequest, AfiliadosFiltroRequest
)
from auth import (
    verify_password, get_password_hash, create_access_token, get_current_user
)

Base.metadata.create_all(bind=engine)

app = FastAPI(title="BI System OTSAC - Neon Edition", version="5.0.0")

MASTER_ADMIN_EMAIL = "vtiburcioaliaga@gmail.com"
ESTADOS_MES_VALIDOS = {"DEUDA", "PAGADO PARCIAL", "PAGADO", "PAGO CON GA"}
REGEX_PERIODO_VALIDO = re.compile(r"^(19|20)\d{2}-(0[1-9]|1[0-2])$")
CLASES_GESTION_VALIDAS = {"Llamada", "Visita", "Masiva", "Ajuste"}
CLASES_GESTOR = {"Llamada", "Visita"}

def get_active_user(
    current_user: Usuario = Depends(get_current_user),
    db: Session = Depends(get_db)
) -> Usuario:
    ahora = datetime.utcnow()
    ult = getattr(current_user, "ultima_actividad", None)
    if ult is None or (ahora - ult).total_seconds() >= 60:
        try:
            current_user.ultima_actividad = ahora
            db.commit()
        except Exception:
            db.rollback()
    return current_user

@app.on_event("startup")
def crear_admin_inicial():
    db = SessionLocal()
    try:
        if db.query(Usuario).count() == 0:
            admin_email = os.getenv("ADMIN_EMAIL", MASTER_ADMIN_EMAIL)
            admin_pass = os.getenv("ADMIN_PASSWORD", "Admin2026*")
            admin = Usuario(
                nombre="Administrador Principal",
                email=admin_email,
                password_hash=get_password_hash(admin_pass),
                rol=RolEnum.ADMINISTRADOR,
                supervisor_id=None,
                activo=True
            )
            db.add(admin)
            db.commit()
    except Exception:
        db.rollback()
    finally:
        db.close()

CATALOGO_OTSAC = {
    "34": {"desc": "Actualizo datos", "afp": "396", "tipo": "61", "peso": 370, "efectividad": "NO EFECTIVO", "visibleGestor": True},
    "15": {"desc": "Compromiso de pago", "afp": "44", "tipo": "61", "peso": 70, "efectividad": "EFECTIVO", "visibleGestor": True},
    "18": {"desc": "Pagará gastos administrativos", "afp": "48", "tipo": "61", "peso": 50, "efectividad": "EFECTIVO", "visibleGestor": True},
    "24": {"desc": "Fuera de servicio", "afp": "53", "tipo": "61", "peso": 385, "efectividad": "NO EFECTIVO", "visibleGestor": True},
    "39": {"desc": "Probabilidad de pago", "afp": "166", "tipo": "62", "peso": 80, "efectividad": "EFECTIVO", "visibleGestor": True},
    "42": {"desc": "Mensaje en grabadora", "afp": "55", "tipo": "61", "peso": 410, "efectividad": "NO EFECTIVO", "visibleGestor": True},
    "25": {"desc": "Hará descargo", "afp": "45", "tipo": "61", "peso": 330, "efectividad": "NO EFECTIVO", "visibleGestor": True},
    "27": {"desc": "Llamar luego", "afp": "49", "tipo": "61", "peso": 130, "efectividad": "EFECTIVO", "visibleGestor": True},
    "17": {"desc": "No quiere pagar", "afp": "43", "tipo": "61", "peso": 150, "efectividad": "EFECTIVO", "visibleGestor": False},
    "19": {"desc": "Mensaje efectivo", "afp": "50", "tipo": "61", "peso": 110, "efectividad": "EFECTIVO", "visibleGestor": True},
    "208": {"desc": "Se envió correo de cobranza", "afp": "208", "tipo": "500", "peso": 375, "efectividad": "NO EFECTIVO", "visibleGestor": False},
    "21": {"desc": "Pide correo reporte deuda", "afp": "46", "tipo": "62", "peso": 90, "efectividad": "EFECTIVO", "visibleGestor": True}
}

def normalizar_clase_gestion(clase_raw: Optional[str]) -> Optional[str]:
    if not clase_raw:
        return None
    val = clase_raw.strip().lower()
    mapa = {
        "llamada": "Llamada",
        "visita": "Visita",
        "masiva": "Masiva",
        "ajuste": "Ajuste"
    }
    return mapa.get(val)

def calcular_efectividad_por_clase(clase: str, cat: dict) -> str:
    if clase in ("Llamada", "Visita"):
        return cat["efectividad"]
    return "NO EFECTIVO"

def registrar_auditoria(db: Session, usuario_id: int, accion: str, detalle: str):
    try:
        log = AuditLog(usuario_id=usuario_id, accion=accion, detalle=detalle)
        db.add(log)
        db.commit()
    except Exception:
        db.rollback()

def limpiar_texto(val) -> str:
    if pd.isna(val) or val is None:
        return ""
    s = str(val).strip()
    if s.lower() in ("nan", "none", "null", "nat"):
        return ""
    return s

def limpiar_monto(val) -> float:
    s = limpiar_texto(val).replace("S/", "").replace("$", "").strip()
    if not s:
        return 0.0
    if "," in s and "." in s:
        s = s.replace(",", "")
    elif "," in s:
        s = s.replace(",", ".")
    try:
        return round(float(s), 2)
    except ValueError:
        return 0.0

def normalizar_periodo_estricto(val) -> Optional[str]:
    s = limpiar_texto(val)
    if not s:
        return None
    if " " in s:
        s = s.split(" ")[0]
    s = s.replace("/", "-")
    if s.endswith(".0"):
        s = s[:-2]
    candidato = ""
    if len(s) == 6 and s.isdigit():
        candidato = f"{s[:4]}-{s[4:]}"
    elif len(s) >= 7 and s[4] == "-":
        candidato = s[:7]
    else:
        return None
    if REGEX_PERIODO_VALIDO.match(candidato):
        return candidato
    return None

def formatear_telefono_afpnet(prefijo_raw, numero_raw) -> Optional[str]:
    num = re.sub(r"\D", "", limpiar_texto(numero_raw))
    pref = re.sub(r"\D", "", limpiar_texto(prefijo_raw))
    if not num or num == "0" or len(num) < 6:
        return None
    if pref and pref != "0":
        return f"{pref}-{num}"
    return num

def registrar_falla_carga(
    db: Session,
    lote_id: str,
    tipo_carga: str,
    cartera_id: Optional[int],
    usuario_id: int,
    fila_excel: int,
    ruc: str,
    valor_referencia: str,
    motivo_error: str
):
    db.add(CargaFallida(
        lote_id=lote_id,
        tipo_carga=tipo_carga,
        cartera_id=cartera_id,
        usuario_id=usuario_id,
        fila_excel=fila_excel,
        ruc=(ruc or "")[:40],
        valor_referencia=(valor_referencia or "")[:150],
        motivo_error=motivo_error
    ))

def registrar_historial_mes(db: Session, det: DeudaDetalle, tipo_evento: str):
    db.add(DeudaHistorial(
        deudor_id=det.deudor_id,
        cartera_id=det.cartera_id,
        ruc=det.ruc,
        periodo=det.periodo,
        tipo_evento=tipo_evento,
        fondo_deuda=det.fondo_original,
        afp_deuda=det.afp_original,
        pagado_afp_acum=det.pagado_total,
        ga_pagado_acum=det.ga_pagado_monto,
        estado_mes=det.estado_mes
    ))

def evaluar_estado_periodo(det: DeudaDetalle):
    m_orig = float(det.monto_original or 0)
    m_pag = float(det.pagado_total or 0)
    ga_ok = bool(det.ga_pagado_flag)

    if m_orig <= 0 and m_pag > 0:
        det.estado_mes = "PAGO CON GA" if ga_ok else "PAGADO"
    elif m_pag >= m_orig and m_orig > 0:
        det.estado_mes = "PAGO CON GA" if ga_ok else "PAGADO"
    elif m_pag > 0:
        det.estado_mes = "PAGADO PARCIAL"
    else:
        det.estado_mes = "DEUDA"
    det.fecha_ultima_actualizacion = datetime.utcnow()

def recalcular_saldos_deudor(db: Session, deudor: Deudor):
    periodos = db.query(DeudaDetalle).filter(DeudaDetalle.deudor_id == deudor.id).all()
    saldo_pendiente_total = 0.0
    for p in periodos:
        if p.estado_mes in ("DEUDA", "PAGADO PARCIAL"):
            rem = max(0.0, float(p.monto_original or 0) - float(p.pagado_total or 0))
            saldo_pendiente_total += rem
    saldo_pendiente_total = round(saldo_pendiente_total, 2)
    deudor.saldo_total = Decimal(f"{saldo_pendiente_total:.2f}")
    if saldo_pendiente_total > 0:
        ga_calc = max(50.0, round(saldo_pendiente_total * 0.15, 2))
        deudor.ga_total_pendiente = Decimal(f"{ga_calc:.2f}")
        deudor.puesto_ranking = "IMPORTANTE" if saldo_pendiente_total > 5000 else "MASIVA"
    else:
        deudor.ga_total_pendiente = Decimal("0.00")
        deudor.puesto_ranking = "MASIVA"

def leer_dataframe_archivo(file: UploadFile) -> pd.DataFrame:
    contents = file.file.read()
    fname = (file.filename or "").lower()
    if fname.endswith(".csv"):
        texto = contents.decode("utf-8", errors="ignore")
        lineas = texto.splitlines()
        sep = ";" if (lineas and ";" in lineas[0]) else ","
        return pd.read_csv(io.StringIO(texto), sep=sep, dtype=str)
    return pd.read_excel(io.BytesIO(contents), dtype=str)

def serializar_usuario(u: Usuario, db: Session) -> dict:
    carteras_nombres = []
    if u.rol == RolEnum.SUPERVISOR:
        carteras_nombres = [c.nombre_cartera for c in u.carteras_cargo]
    elif u.rol == RolEnum.GESTOR:
        rows = (
            db.query(Cartera.nombre_cartera)
            .join(Deudor, Deudor.cartera_id == Cartera.id)
            .filter(Deudor.gestor_id == u.id)
            .distinct()
            .all()
        )
        carteras_nombres = [r[0] for r in rows]

    ult = getattr(u, "ultima_actividad", None)
    en_linea = False
    mins_inactivo = None
    if ult:
        diff_min = int((datetime.utcnow() - ult).total_seconds() // 60)
        mins_inactivo = max(0, diff_min)
        en_linea = diff_min < 5

    return {
        "id": u.id,
        "nombre": u.nombre,
        "email": u.email,
        "rol": u.rol,
        "supervisor_id": u.supervisor_id,
        "activo": bool(getattr(u, "activo", True)),
        "en_linea": en_linea,
        "minutos_inactivo": mins_inactivo,
        "ultima_actividad": ult,
        "carteras": carteras_nombres
    }

def es_cuenta_maestra(u: Usuario) -> bool:
    admin_env = os.getenv("ADMIN_EMAIL", MASTER_ADMIN_EMAIL).lower().strip()
    email_u = (u.email or "").lower().strip()
    return email_u in (MASTER_ADMIN_EMAIL, admin_env)

def calcular_ranking_telefonos(deudor: Deudor, db: Session) -> List[dict]:
    fonos_lista = [x.strip() for x in (deudor.telefonos or "").split(",") if x.strip()]
    mapa_origen = {}
    if getattr(deudor, "telefonos_detalle", None):
        for item in deudor.telefonos_detalle.split("|"):
            item = item.strip()
            if ":" in item:
                tel_k, orig_v = item.split(":", 1)
                mapa_origen[tel_k.strip()] = orig_v.strip()

    llamadas = (
        db.query(Gestion)
        .filter(
            Gestion.deudor_id == deudor.id,
            Gestion.canal == "Llamada",
            Gestion.telefono_marcado.isnot(None)
        )
        .all()
    )

    stats = {}
    for tel in fonos_lista:
        stats[tel] = {
            "telefono": tel,
            "origen_contacto": mapa_origen.get(tel),
            "total_llamadas": 0,
            "llamadas_efectivas": 0,
            "mejor_peso": 9999,
            "mejor_resultado": None
        }

    for g in llamadas:
        t = (g.telefono_marcado or "").strip()
        if not t:
            continue
        if t not in stats:
            stats[t] = {
                "telefono": t,
                "origen_contacto": mapa_origen.get(t) or g.contacto_telefono_nuevo,
                "total_llamadas": 0,
                "llamadas_efectivas": 0,
                "mejor_peso": 9999,
                "mejor_resultado": None
            }
        stats[t]["total_llamadas"] += 1
        cat = CATALOGO_OTSAC.get(g.codigo_otsac)
        peso = cat["peso"] if cat else 9999
        desc = f"{g.codigo_otsac} - {cat['desc']}" if cat else g.codigo_otsac
        if g.efectividad == "EFECTIVO":
            stats[t]["llamadas_efectivas"] += 1
            if peso < stats[t]["mejor_peso"]:
                stats[t]["mejor_peso"] = peso
                stats[t]["mejor_resultado"] = desc
        elif stats[t]["mejor_resultado"] is None:
            stats[t]["mejor_resultado"] = desc

    ordenados = sorted(
        stats.values(),
        key=lambda x: (-x["llamadas_efectivas"], x["mejor_peso"], -x["total_llamadas"])
    )

    for idx, item in enumerate(ordenados):
        if item["llamadas_efectivas"] > 0 and idx == 0:
            item["etiqueta_efectividad"] = "MÁS EFECTIVO"
        elif item["llamadas_efectivas"] > 0:
            item["etiqueta_efectividad"] = f"EFECTIVO ({item['llamadas_efectivas']})"
        elif item["total_llamadas"] > 0:
            item["etiqueta_efectividad"] = "SIN CONTACTO"
        else:
            item["etiqueta_efectividad"] = "SIN GESTIONES"

    return ordenados

# ------------------------------------------------------------------------------
# SERVIR INTERFAZ WEB PRINCIPAL (index.html)
# ------------------------------------------------------------------------------
@app.get("/", response_class=HTMLResponse)
def serve_frontend():
    if not os.path.exists("index.html"):
        return HTMLResponse("<h1>Error: Falta el archivo index.html en el directorio raíz.</h1>", status_code=404)
    with open("index.html", "r", encoding="utf-8") as f:
        return HTMLResponse(content=f.read(), status_code=200)

# ------------------------------------------------------------------------------
# AUTENTICACIÓN Y CATÁLOGO
# ------------------------------------------------------------------------------
@app.post("/login", response_model=dict)
def login(form_data: OAuth2PasswordRequestForm = Depends(), db: Session = Depends(get_db)):
    usuario = db.query(Usuario).filter(Usuario.email == form_data.username).first()
    if not usuario or not verify_password(form_data.password, usuario.password_hash):
        raise HTTPException(status_code=400, detail="Correo o contraseña incorrectos.")
    if not getattr(usuario, "activo", True):
        raise HTTPException(status_code=403, detail="Usuario inactivo. Contacte al Administrador.")

    usuario.ultima_actividad = datetime.utcnow()
    db.commit()

    access_token = create_access_token(
        data={"user_id": usuario.id, "email": usuario.email, "rol": usuario.rol.value}
    )
    registrar_auditoria(db, usuario.id, "LOGIN", "Inicio de sesión exitoso.")
    return {
        "access_token": access_token,
        "token_type": "bearer",
        "rol": usuario.rol.value,
        "user_id": usuario.id,
        "nombre": usuario.nombre
    }

@app.get("/catalogo-otsac")
def obtener_catalogo(current_user: Usuario = Depends(get_active_user)):
    if current_user.rol == RolEnum.GESTOR:
        return {k: v for k, v in CATALOGO_OTSAC.items() if v["visibleGestor"]}
    return CATALOGO_OTSAC

# ------------------------------------------------------------------------------
# USUARIOS Y JERARQUÍA
# ------------------------------------------------------------------------------
@app.get("/usuarios", response_model=List[UsuarioOut])
def listar_usuarios(current_user: Usuario = Depends(get_active_user), db: Session = Depends(get_db)):
    if current_user.rol == RolEnum.ADMINISTRADOR:
        usuarios = db.query(Usuario).order_by(Usuario.id.asc()).all()
        return [serializar_usuario(u, db) for u in usuarios]
    elif current_user.rol == RolEnum.SUPERVISOR:
        gestores = (
            db.query(Usuario)
            .filter(Usuario.rol == RolEnum.GESTOR, Usuario.supervisor_id == current_user.id)
            .order_by(Usuario.id.asc())
            .all()
        )
        return [serializar_usuario(u, db) for u in gestores]
    else:
        return [serializar_usuario(current_user, db)]

@app.post("/usuarios", response_model=UsuarioOut, status_code=status.HTTP_201_CREATED)
def crear_usuario(
    usuario_in: UsuarioCreate,
    current_user: Usuario = Depends(get_active_user),
    db: Session = Depends(get_db)
):
    if current_user.rol != RolEnum.ADMINISTRADOR:
        raise HTTPException(status_code=403, detail="Solo el Administrador crea usuarios.")
    if db.query(Usuario).filter(Usuario.email == usuario_in.email).first():
        raise HTTPException(status_code=400, detail="El correo ya está registrado.")

    nuevo = Usuario(
        nombre=usuario_in.nombre,
        email=usuario_in.email,
        password_hash=get_password_hash(usuario_in.password),
        rol=usuario_in.rol,
        supervisor_id=usuario_in.supervisor_id,
        activo=True
    )
    db.add(nuevo)
    db.commit()
    db.refresh(nuevo)
    registrar_auditoria(db, current_user.id, "CREAR_USUARIO", f"Usuario {nuevo.id} ({nuevo.rol.value}).")
    return serializar_usuario(nuevo, db)

@app.put("/usuarios/{gestor_id}/asignar-supervisor/{supervisor_id}", response_model=UsuarioOut)
def asignar_gestor_a_supervisor(
    gestor_id: int,
    supervisor_id: int,
    current_user: Usuario = Depends(get_active_user),
    db: Session = Depends(get_db)
):
    if current_user.rol != RolEnum.ADMINISTRADOR:
        raise HTTPException(status_code=403, detail="Solo el Administrador asigna equipos.")
    gestor = db.query(Usuario).filter(Usuario.id == gestor_id, Usuario.rol == RolEnum.GESTOR).first()
    supervisor = db.query(Usuario).filter(Usuario.id == supervisor_id, Usuario.rol == RolEnum.SUPERVISOR).first()
    if not gestor or not supervisor:
        raise HTTPException(status_code=404, detail="Gestor o Supervisor no encontrado.")
    gestor.supervisor_id = supervisor.id
    db.commit()
    db.refresh(gestor)
    registrar_auditoria(db, current_user.id, "ASIGNAR_EQUIPO", f"Gestor {gestor.id} -> Supervisor {supervisor.id}.")
    return serializar_usuario(gestor, db)

@app.put("/usuarios/{usuario_id}/rol", response_model=UsuarioOut)
def actualizar_rol_usuario(
    usuario_id: int,
    payload: UsuarioRolUpdate,
    current_user: Usuario = Depends(get_active_user),
    db: Session = Depends(get_db)
):
    if current_user.rol != RolEnum.ADMINISTRADOR:
        raise HTTPException(status_code=403, detail="Solo el Administrador puede cambiar roles.")
    target = db.query(Usuario).filter(Usuario.id == usuario_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="Usuario no encontrado.")
    if es_cuenta_maestra(target) or target.id == current_user.id:
        raise HTTPException(status_code=400, detail="No se puede modificar el rol de la cuenta maestra o propia.")

    target.rol = payload.rol
    if payload.rol != RolEnum.GESTOR:
        target.supervisor_id = None
    db.commit()
    db.refresh(target)
    registrar_auditoria(db, current_user.id, "CAMBIO_ROL", f"Usuario {target.id} -> {payload.rol.value}.")
    return serializar_usuario(target, db)

@app.put("/usuarios/{usuario_id}/estado", response_model=UsuarioOut)
def alternar_estado_usuario(
    usuario_id: int,
    current_user: Usuario = Depends(get_active_user),
    db: Session = Depends(get_db)
):
    target = db.query(Usuario).filter(Usuario.id == usuario_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="Usuario no encontrado.")

    if current_user.rol == RolEnum.ADMINISTRADOR:
        if es_cuenta_maestra(target) or target.id == current_user.id:
            raise HTTPException(status_code=400, detail="No se puede desactivar la cuenta maestra o propia.")
    elif current_user.rol == RolEnum.SUPERVISOR:
        if target.rol != RolEnum.GESTOR or target.supervisor_id != current_user.id:
            raise HTTPException(status_code=403, detail="Solo puede activar/desactivar gestores de su equipo.")
    else:
        raise HTTPException(status_code=403, detail="Acceso denegado.")

    target.activo = not bool(getattr(target, "activo", True))
    db.commit()
    db.refresh(target)
    estado_txt = "ACTIVO" if target.activo else "INACTIVO"
    registrar_auditoria(db, current_user.id, "CAMBIO_ESTADO", f"Usuario {target.id} -> {estado_txt}.")
    return serializar_usuario(target, db)

@app.put("/usuarios/{usuario_id}/reset-password", response_model=dict)
def resetear_password_usuario(
    usuario_id: int,
    payload: UsuarioPasswordReset,
    current_user: Usuario = Depends(get_active_user),
    db: Session = Depends(get_db)
):
    target = db.query(Usuario).filter(Usuario.id == usuario_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="Usuario no encontrado.")

    if current_user.rol == RolEnum.ADMINISTRADOR:
        pass
    elif current_user.rol == RolEnum.SUPERVISOR:
        if target.rol != RolEnum.GESTOR or target.supervisor_id != current_user.id:
            raise HTTPException(status_code=403, detail="Solo puede cambiar la clave de gestores de su equipo.")
    else:
        raise HTTPException(status_code=403, detail="Acceso denegado.")

    target.password_hash = get_password_hash(payload.new_password)
    db.commit()
    registrar_auditoria(db, current_user.id, "RESET_PASSWORD", f"Clave actualizada para Usuario {target.id}.")
    return {"status": "ok", "message": f"Contraseña actualizada para {target.nombre}."}

# ------------------------------------------------------------------------------
# CARTERAS
# ------------------------------------------------------------------------------
@app.get("/carteras", response_model=List[CarteraOut])
def listar_carteras(current_user: Usuario = Depends(get_active_user), db: Session = Depends(get_db)):
    if current_user.rol == RolEnum.ADMINISTRADOR:
        return db.query(Cartera).all()
    elif current_user.rol == RolEnum.SUPERVISOR:
        return db.query(Cartera).filter(Cartera.supervisor_id == current_user.id).all()
    else:
        subq = db.query(Deudor.cartera_id).filter(Deudor.gestor_id == current_user.id).distinct()
        return db.query(Cartera).filter(Cartera.id.in_(subq)).all()

@app.post("/carteras", response_model=CarteraOut, status_code=status.HTTP_201_CREATED)
def crear_cartera(
    cartera_in: CarteraCreate,
    current_user: Usuario = Depends(get_active_user),
    db: Session = Depends(get_db)
):
    if current_user.rol not in [RolEnum.ADMINISTRADOR, RolEnum.SUPERVISOR]:
        raise HTTPException(status_code=403, detail="Acceso denegado.")
    sup_id = current_user.id if current_user.rol == RolEnum.SUPERVISOR else cartera_in.supervisor_id
    nueva = Cartera(
        nombre_cartera=cartera_in.nombre_cartera,
        cliente_institucional=cartera_in.cliente_institucional,
        supervisor_id=sup_id
    )
    db.add(nueva)
    db.commit()
    db.refresh(nueva)
    registrar_auditoria(db, current_user.id, "CREAR_CARTERA", f"Cartera {nueva.id} creada.")
    return nueva

# ------------------------------------------------------------------------------
# DEUDORES, DESGLOSE MENSUAL, SCORING, RANKING TELEFÓNICO Y 6 MOTORES DE CARGA
# ------------------------------------------------------------------------------
@app.get("/deudores", response_model=List[DeudorOut])
def listar_deudores(
    cartera_id: Optional[int] = None,
    search: Optional[str] = None,
    current_user: Usuario = Depends(get_active_user),
    db: Session = Depends(get_db)
):
    query = db.query(Deudor).join(Cartera, Deudor.cartera_id == Cartera.id)
    if current_user.rol == RolEnum.SUPERVISOR:
        query = query.filter(Cartera.supervisor_id == current_user.id)
    elif current_user.rol == RolEnum.GESTOR:
        query = query.filter(Deudor.gestor_id == current_user.id)

    if cartera_id:
        query = query.filter(Deudor.cartera_id == cartera_id)
    if search:
        term = f"%{search}%"
        query = query.filter((Deudor.ruc.ilike(term)) | (Deudor.nombre.ilike(term)))

    return query.limit(200).all()

@app.get("/deudores/{deudor_id}/periodos-y-scoring", response_model=ScoringEmpresaOut)
def obtener_periodos_y_scoring(
    deudor_id: int,
    current_user: Usuario = Depends(get_active_user),
    db: Session = Depends(get_db)
):
    deudor = db.query(Deudor).filter(Deudor.id == deudor_id).first()
    if not deudor:
        raise HTTPException(status_code=404, detail="Empresa no encontrada.")
    if current_user.rol == RolEnum.SUPERVISOR and deudor.cartera.supervisor_id != current_user.id:
        raise HTTPException(status_code=403, detail="Empresa fuera de su cartera.")
    if current_user.rol == RolEnum.GESTOR and deudor.gestor_id != current_user.id:
        raise HTTPException(status_code=403, detail="Empresa no asignada a su usuario.")

    periodos = (
        db.query(DeudaDetalle)
        .filter(DeudaDetalle.deudor_id == deudor.id)
        .order_by(DeudaDetalle.periodo.asc())
        .all()
    )
    total_afiliados = db.query(DeudaAfiliado).filter(DeudaAfiliado.deudor_id == deudor.id).count()
    telefonos_ranking = calcular_ranking_telefonos(deudor, db)

    tot = len(periodos)
    pagados = sum(1 for p in periodos if p.estado_mes in ("PAGADO", "PAGO CON GA"))
    con_ga = sum(1 for p in periodos if p.estado_mes == "PAGO CON GA")
    parciales = sum(1 for p in periodos if p.estado_mes == "PAGADO PARCIAL")
    en_deuda = sum(1 for p in periodos if p.estado_mes == "DEUDA")

    pct = round((pagados / tot) * 100, 1) if tot > 0 else 0.0
    if tot == 0:
        clase = "SIN HISTORIAL"
        etiqueta = "Sin periodos registrados"
    elif pct >= 75.0:
        clase = "CLASE A"
        etiqueta = f"Pagador Puntual ({pct}%)"
    elif pct >= 40.0:
        clase = "CLASE B"
        etiqueta = f"Pagador Intermitente ({pct}%)"
    else:
        clase = "CLASE C"
        etiqueta = f"Moroso Crónico ({pct}%)"

    return {
        "deudor_id": deudor.id,
        "ruc": deudor.ruc,
        "nombre": deudor.nombre,
        "clase_scoring": clase,
        "etiqueta_scoring": etiqueta,
        "porcentaje_cumplimiento": pct,
        "meses_totales": tot,
        "meses_pagados": pagados,
        "meses_en_deuda": en_deuda,
        "meses_parciales": parciales,
        "meses_con_ga": con_ga,
        "total_afiliados": total_afiliados,
        "periodos": periodos,
        "telefonos_ranking": telefonos_ranking
    }

@app.put("/deudores/periodos/{periodo_id}/estado", response_model=DeudaDetalleOut)
def cambiar_estado_periodo_manual(
    periodo_id: int,
    payload: CambioEstadoMesRequest,
    current_user: Usuario = Depends(get_active_user),
    db: Session = Depends(get_db)
):
    if current_user.rol not in [RolEnum.ADMINISTRADOR, RolEnum.SUPERVISOR]:
        raise HTTPException(status_code=403, detail="Solo Supervisor o Administrador pueden reclasificar periodos.")
    nuevo_est = (payload.estado_mes or "").strip().upper()
    if nuevo_est not in ESTADOS_MES_VALIDOS:
        raise HTTPException(status_code=400, detail=f"Estado inválido. Use: {', '.join(ESTADOS_MES_VALIDOS)}")

    det = db.query(DeudaDetalle).filter(DeudaDetalle.id == periodo_id).first()
    if not det:
        raise HTTPException(status_code=404, detail="Periodo no encontrado.")
    deudor = db.query(Deudor).filter(Deudor.id == det.deudor_id).first()
    if current_user.rol == RolEnum.SUPERVISOR and deudor.cartera.supervisor_id != current_user.id:
        raise HTTPException(status_code=403, detail="Periodo fuera de su cartera.")

    det.estado_mes = nuevo_est
    if nuevo_est == "PAGO CON GA":
        det.ga_pagado_flag = True
        if float(det.pagado_total or 0) < float(det.monto_original or 0):
            det.pagado_total = det.monto_original
    elif nuevo_est == "PAGADO":
        if float(det.pagado_total or 0) < float(det.monto_original or 0):
            det.pagado_total = det.monto_original
    elif nuevo_est == "DEUDA":
        det.pagado_fondo = Decimal("0.00")
        det.pagado_afp = Decimal("0.00")
        det.pagado_total = Decimal("0.00")
        det.ga_pagado_flag = False

    det.fecha_ultima_actualizacion = datetime.utcnow()
    registrar_historial_mes(db, det, "CAMBIO_MANUAL")
    recalcular_saldos_deudor(db, deudor)
    db.commit()
    db.refresh(det)
    registrar_auditoria(db, current_user.id, "ESTADO_MES_MANUAL", f"RUC {det.ruc} ({det.periodo}) -> {nuevo_est}.")
    return det

@app.put("/deudores/{deudor_id}/asignar-gestor", response_model=DeudorOut)
def asignar_deudor_a_gestor(
    deudor_id: int,
    payload: AsignarDeudorRequest,
    current_user: Usuario = Depends(get_active_user),
    db: Session = Depends(get_db)
):
    if current_user.rol not in [RolEnum.ADMINISTRADOR, RolEnum.SUPERVISOR]:
        raise HTTPException(status_code=403, detail="Solo Supervisor o Admin asignan empresas.")
    deudor = db.query(Deudor).filter(Deudor.id == deudor_id).first()
    if not deudor:
        raise HTTPException(status_code=404, detail="Empresa no encontrada.")
    if current_user.rol == RolEnum.SUPERVISOR and deudor.cartera.supervisor_id != current_user.id:
        raise HTTPException(status_code=403, detail="Empresa fuera de su cartera.")
    deudor.gestor_id = payload.gestor_id
    db.commit()
    db.refresh(deudor)
    return deudor

@app.post("/carteras/{cartera_id}/carga-turbo/{tipo}")
def carga_turbo_otsac(
    cartera_id: int,
    tipo: str,
    file: UploadFile = File(...),
    current_user: Usuario = Depends(get_active_user),
    db: Session = Depends(get_db)
):
    cartera = db.query(Cartera).filter(Cartera.id == cartera_id).first()
    if not cartera:
        raise HTTPException(status_code=404, detail="Cartera no encontrada.")
    if current_user.rol == RolEnum.SUPERVISOR and cartera.supervisor_id != current_user.id:
        raise HTTPException(status_code=403, detail="Cartera no pertenece al Supervisor.")
    if current_user.rol == RolEnum.GESTOR:
        raise HTTPException(status_code=403, detail="Acceso denegado.")

    lote_id = f"{tipo.upper()}-{datetime.now().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6].upper()}"

    try:
        df = leer_dataframe_archivo(file)
        procesados = 0
        fallidos = 0

        deudores_cartera = db.query(Deudor).filter(Deudor.cartera_id == cartera_id).all()
        mapa_deudores = {d.ruc.strip(): d for d in deudores_cartera}

        # ======================================================================
        # MOTOR 2: DEUDA CONSOLIDADA DESDE REPORTE DE AFILIADOS (DETALLE_AFILIADOS)
        # ======================================================================
        if tipo == "deuda":
            agrupado_por_ruc = {}
            afiliados_por_ruc_periodo = {}
            tramo_por_ruc = {}

            for idx_row, row in df.iterrows():
                fila_excel = idx_row + 2
                vals = list(row.values)
                ruc = limpiar_texto(vals[0]) if len(vals) > 0 else ""
                if not ruc or len(ruc) != 11 or not ruc.isdigit():
                    registrar_falla_carga(db, lote_id, "DEUDA_AFILIADOS", cartera_id, current_user.id, fila_excel, ruc, "", "RUC inválido (debe tener 11 dígitos)")
                    fallidos += 1
                    continue

                if ruc not in mapa_deudores:
                    registrar_falla_carga(db, lote_id, "DEUDA_AFILIADOS", cartera_id, current_user.id, fila_excel, ruc, "", "RUC no registrado previamente en el Padrón de esta cartera")
                    fallidos += 1
                    continue

                raw_per = limpiar_texto(vals[5]) if len(vals) > 5 else ""
                periodo = normalizar_periodo_estricto(raw_per)
                if not periodo:
                    registrar_falla_carga(db, lote_id, "DEUDA_AFILIADOS", cartera_id, current_user.id, fila_excel, ruc, raw_per, "Formato de mes inválido en Columna F (debe ser AAAAMM o AAAA-MM)")
                    fallidos += 1
                    continue

                m_fondo = limpiar_monto(vals[18]) if len(vals) > 18 else 0.0
                m_afp = limpiar_monto(vals[19]) if len(vals) > 19 else 0.0
                if (m_fondo + m_afp) <= 0:
                    registrar_falla_carga(db, lote_id, "DEUDA_AFILIADOS", cartera_id, current_user.id, fila_excel, ruc, periodo, "Monto de Fondo + AFP igual o menor a 0")
                    fallidos += 1
                    continue

                tipo_deuda = limpiar_texto(vals[4]) if len(vals) > 4 else ""
                if tipo_deuda:
                    tramo_por_ruc[ruc] = tipo_deuda

                planilla = limpiar_texto(vals[7]) if len(vals) > 7 else ""
                dni_af = limpiar_texto(vals[8]) if len(vals) > 8 else ""
                ap1 = limpiar_texto(vals[10]) if len(vals) > 10 else ""
                ap2 = limpiar_texto(vals[11]) if len(vals) > 11 else ""
                nom = limpiar_texto(vals[12]) if len(vals) > 12 else ""
                nombre_af = " ".join([x for x in [ap1, ap2, nom] if x]).strip()
                salario = limpiar_monto(vals[17]) if len(vals) > 17 else 0.0

                agrupado_por_ruc.setdefault(ruc, {})
                agrupado_por_ruc[ruc].setdefault(periodo, {"fondo": 0.0, "afp": 0.0})
                agrupado_por_ruc[ruc][periodo]["fondo"] = round(agrupado_por_ruc[ruc][periodo]["fondo"] + m_fondo, 2)
                agrupado_por_ruc[ruc][periodo]["afp"] = round(agrupado_por_ruc[ruc][periodo]["afp"] + m_afp, 2)

                afiliados_por_ruc_periodo.setdefault((ruc, periodo), []).append({
                    "nro_planilla": planilla,
                    "dni": dni_af,
                    "nombre_completo": nombre_af,
                    "salario": salario,
                    "fondo": m_fondo,
                    "afp": m_afp,
                    "total": round(m_fondo + m_afp, 2),
                    "tipo_deuda": tipo_deuda
                })

            for ruc, periodos_nuevos in agrupado_por_ruc.items():
                deudor = mapa_deudores[ruc]
                if ruc in tramo_por_ruc:
                    deudor.tramo_mora = tramo_por_ruc[ruc][:120]

                existentes = (
                    db.query(DeudaDetalle)
                    .filter(DeudaDetalle.deudor_id == deudor.id, DeudaDetalle.cartera_id == cartera_id)
                    .all()
                )
                mapa_existentes = {e.periodo: e for e in existentes}

                for e in existentes:
                    registrar_historial_mes(db, e, "CIERRE_CORTE")
                    if e.periodo not in periodos_nuevos and e.estado_mes in ("DEUDA", "PAGADO PARCIAL"):
                        e.estado_mes = "PAGO CON GA" if e.ga_pagado_flag else "PAGADO"
                        e.fecha_ultima_actualizacion = datetime.utcnow()
                        registrar_historial_mes(db, e, "CONCILIADO_PAGADO_CORTE")

                db.query(DeudaAfiliado).filter(
                    DeudaAfiliado.deudor_id == deudor.id,
                    DeudaAfiliado.cartera_id == cartera_id
                ).delete()

                for per, montos in periodos_nuevos.items():
                    f_val = montos["fondo"]
                    a_val = montos["afp"]
                    tot_val = round(f_val + a_val, 2)
                    det = mapa_existentes.get(per)
                    if not det:
                        det = DeudaDetalle(
                            deudor_id=deudor.id,
                            cartera_id=cartera_id,
                            ruc=ruc,
                            periodo=per,
                            fondo_original=Decimal(f"{f_val:.2f}"),
                            afp_original=Decimal(f"{a_val:.2f}"),
                            monto_original=Decimal(f"{tot_val:.2f}"),
                            estado_mes="DEUDA"
                        )
                        db.add(det)
                        db.flush()
                    else:
                        det.fondo_original = Decimal(f"{f_val:.2f}")
                        det.afp_original = Decimal(f"{a_val:.2f}")
                        det.monto_original = Decimal(f"{tot_val:.2f}")
                        evaluar_estado_periodo(det)
                    registrar_historial_mes(db, det, "CARGA_DEUDA")
                    procesados += 1

                    for af_item in afiliados_por_ruc_periodo.get((ruc, per), []):
                        db.add(DeudaAfiliado(
                            deudor_id=deudor.id,
                            cartera_id=cartera_id,
                            ruc=ruc,
                            periodo=per,
                            nro_planilla=af_item["nro_planilla"],
                            dni=af_item["dni"],
                            nombre_completo=af_item["nombre_completo"],
                            salario=Decimal(f"{af_item['salario']:.2f}"),
                            fondo=Decimal(f"{af_item['fondo']:.2f}"),
                            afp=Decimal(f"{af_item['afp']:.2f}"),
                            total=Decimal(f"{af_item['total']:.2f}"),
                            tipo_deuda=af_item["tipo_deuda"]
                        ))

                recalcular_saldos_deudor(db, deudor)

            db.commit()
            registrar_auditoria(db, current_user.id, "CARGA_DEUDA_AFILIADOS", f"Lote {lote_id}: {procesados} periodos consolidados, {fallidos} filas rechazadas.")
            return {"status": "éxito", "tipo": tipo, "procesados": procesados, "fallidos": fallidos, "lote_id": lote_id}

        # ======================================================================
        # MOTOR 1 (PADRÓN), MOTOR 3 (CONTACTOS AFPNET 45 COLS), MOTOR 4 (MASIVA/AJUSTE)
        # ======================================================================
        for idx_row, row in df.iterrows():
            fila_excel = idx_row + 2
            vals = list(row.values)
            ruc = limpiar_texto(vals[0]) if len(vals) > 0 else ""

            if not ruc or len(ruc) != 11 or not ruc.isdigit():
                registrar_falla_carga(db, lote_id, tipo.upper(), cartera_id, current_user.id, fila_excel, ruc, "", "RUC inválido (debe tener 11 dígitos)")
                fallidos += 1
                continue

            deudor = mapa_deudores.get(ruc)

            if tipo == "padron":
                nombre = limpiar_texto(vals[1]) if len(vals) > 1 else ""
                if not nombre:
                    registrar_falla_carga(db, lote_id, "PADRON", cartera_id, current_user.id, fila_excel, ruc, "", "Razón Social vacía en Columna B")
                    fallidos += 1
                    continue
                tramo = limpiar_texto(vals[2]) if len(vals) > 2 else "GENERAL"
                if not deudor:
                    deudor = Deudor(cartera_id=cartera_id, ruc=ruc, nombre=nombre[:200], tramo_mora=tramo[:120], estado="ACTIVO")
                    db.add(deudor)
                    mapa_deudores[ruc] = deudor
                else:
                    deudor.nombre = nombre[:200]
                    deudor.tramo_mora = tramo[:120]
                procesados += 1

            elif tipo == "afpnet":
                if not deudor:
                    registrar_falla_carga(db, lote_id, "AFPNET_CONTACTOS", cartera_id, current_user.id, fila_excel, ruc, "", "RUC no registrado en el Padrón de esta cartera")
                    fallidos += 1
                    continue

                fonos_nuevos = []
                pares_fonos = [
                    (None, 19), (20, 21),
                    (None, 25), (26, 27),
                    (None, 33), (34, 35),
                    (None, 40), (41, 42)
                ]
                for idx_pref, idx_num in pares_fonos:
                    val_num = vals[idx_num] if len(vals) > idx_num else None
                    val_pref = vals[idx_pref] if (idx_pref is not None and len(vals) > idx_pref) else None
                    tel_limpio = formatear_telefono_afpnet(val_pref, val_num)
                    if tel_limpio:
                        fonos_nuevos.append(tel_limpio)

                if fonos_nuevos:
                    existentes_tel = [x.strip() for x in (deudor.telefonos or "").split(",") if x.strip()]
                    for fn in fonos_nuevos:
                        if fn not in existentes_tel:
                            existentes_tel.append(fn)
                    deudor.telefonos = ",".join(existentes_tel)

                rep_dni = limpiar_texto(vals[23]) if len(vals) > 23 else ""
                rep_nom = limpiar_texto(vals[24]) if len(vals) > 24 else ""
                rep_car = limpiar_texto(vals[29]) if len(vals) > 29 else ""
                if rep_dni:
                    deudor.rep_legal_dni = rep_dni[:20]
                if rep_nom:
                    deudor.rep_legal_nombre = rep_nom[:200]
                if rep_car:
                    deudor.rep_legal_cargo = rep_car[:100]

                extras = []
                adm_dni = limpiar_texto(vals[31]) if len(vals) > 31 else ""
                adm_nom = limpiar_texto(vals[32]) if len(vals) > 32 else ""
                if adm_nom and adm_nom.upper() != rep_nom.upper():
                    extras.append(f"ADM: {adm_nom} (DNI: {adm_dni or 'S/N'})")

                con_dni = limpiar_texto(vals[38]) if len(vals) > 38 else ""
                con_nom = limpiar_texto(vals[39]) if len(vals) > 39 else ""
                con_car = limpiar_texto(vals[44]) if len(vals) > 44 else ""
                if con_nom and con_nom.upper() not in (rep_nom.upper(), adm_nom.upper()):
                    extras.append(f"CONTACTO ({con_car or 'General'}): {con_nom} (DNI: {con_dni or 'S/N'})")

                if extras:
                    deudor.contactos_extra = " | ".join(extras)

                correos_exist = [c.strip().lower() for c in (deudor.correos or "").split(",") if c.strip()]
                for idx_mail in (28, 36, 43):
                    if len(vals) > idx_mail:
                        mail_raw = limpiar_texto(vals[idx_mail]).lower()
                        if "@" in mail_raw and "." in mail_raw and mail_raw not in correos_exist:
                            correos_exist.append(mail_raw)
                if correos_exist:
                    deudor.correos = ", ".join(correos_exist)

                procesados += 1

            elif tipo == "masiva":
                if not deudor:
                    registrar_falla_carga(db, lote_id, "MASIVA", cartera_id, current_user.id, fila_excel, ruc, "", "RUC no registrado en el Padrón de esta cartera")
                    fallidos += 1
                    continue
                cod = limpiar_texto(vals[1]) if len(vals) > 1 else ""
                cat = CATALOGO_OTSAC.get(cod)
                if not cat:
                    registrar_falla_carga(db, lote_id, "MASIVA", cartera_id, current_user.id, fila_excel, ruc, cod, "Código OTSAC inválido en Columna B")
                    fallidos += 1
                    continue

                clase_raw = limpiar_texto(vals[2]) if len(vals) > 2 else ""
                clase_norm = normalizar_clase_gestion(clase_raw)
                if clase_norm not in ("Masiva", "Ajuste"):
                    registrar_falla_carga(db, lote_id, "MASIVA", cartera_id, current_user.id, fila_excel, ruc, clase_raw, "Clase inválida en Columna C (debe ser MASIVA o AJUSTE)")
                    fallidos += 1
                    continue

                obs = limpiar_texto(vals[6]) if len(vals) > 6 else f"Carga {clase_norm}"
                # Regla: Masiva y Ajuste siempre son NO EFECTIVO y NO modifican deudor.contactabilidad
                db.add(Gestion(
                    deudor_id=deudor.id,
                    gestor_id=current_user.id,
                    codigo_otsac=cod,
                    tipo_afp=cat["tipo"],
                    codigo_afp=cat["afp"],
                    efectividad="NO EFECTIVO",
                    comentario_o_observacion=obs or f"Carga {clase_norm}",
                    canal=clase_norm
                ))
                procesados += 1

        db.commit()
        registrar_auditoria(db, current_user.id, f"CARGA_{tipo.upper()}", f"Lote {lote_id}: {procesados} procesados, {fallidos} fallidos.")
        return {"status": "éxito", "tipo": tipo, "procesados": procesados, "fallidos": fallidos, "lote_id": lote_id}
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Error procesando archivo: {str(e)}")

# ------------------------------------------------------------------------------
# MOTORES DE CARGA ACUMULATIVA DE PAGOS (AFP Y GA) CON VALIDADOR DE MES Y FALLIDOS
# ------------------------------------------------------------------------------
@app.post("/cargas/pagos-afp")
def cargar_pagos_afp_acumulativo(
    file: UploadFile = File(...),
    current_user: Usuario = Depends(get_active_user),
    db: Session = Depends(get_db)
):
    if current_user.rol not in [RolEnum.ADMINISTRADOR, RolEnum.SUPERVISOR]:
        raise HTTPException(status_code=403, detail="Solo Supervisor o Administrador cargan pagos.")

    lote_id = f"PAGOS-AFP-{datetime.now().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6].upper()}"

    try:
        df = leer_dataframe_archivo(file)
        carteras_db = db.query(Cartera).all()
        mapa_carteras = {c.nombre_cartera.strip().upper(): c for c in carteras_db}

        nuevos = 0
        omitidos_duplicados = 0
        fallidos = 0
        deudores_afectados = {}

        for idx_row, row in df.iterrows():
            fila_excel = idx_row + 2
            vals = list(row.values)

            planilla = limpiar_texto(vals[2]) if len(vals) > 2 else ""
            raw_dev = limpiar_texto(vals[3]) if len(vals) > 3 else ""
            ruc = limpiar_texto(vals[5]) if len(vals) > 5 else ""
            ticket = limpiar_texto(vals[7]) if len(vals) > 7 else ""
            fecha_pago = limpiar_texto(vals[14]) if len(vals) > 14 else ""
            m_fondo = limpiar_monto(vals[15]) if len(vals) > 15 else 0.0
            m_afp = limpiar_monto(vals[16]) if len(vals) > 16 else 0.0
            cartera_nombre = limpiar_texto(vals[18]).upper() if len(vals) > 18 else ""

            if not ruc or len(ruc) != 11 or not ruc.isdigit():
                registrar_falla_carga(db, lote_id, "PAGOS_AFP", None, current_user.id, fila_excel, ruc, raw_dev, "RUC inválido en Columna F")
                fallidos += 1
                continue

            devengue = normalizar_periodo_estricto(raw_dev)
            if not devengue:
                registrar_falla_carga(db, lote_id, "PAGOS_AFP", None, current_user.id, fila_excel, ruc, raw_dev, "Formato de Devengue inválido en Columna D (debe ser AAAA-MM)")
                fallidos += 1
                continue

            if not cartera_nombre:
                registrar_falla_carga(db, lote_id, "PAGOS_AFP", None, current_user.id, fila_excel, ruc, devengue, "Falta nombre de Cartera en Columna S")
                fallidos += 1
                continue

            cartera = mapa_carteras.get(cartera_nombre)
            if not cartera:
                registrar_falla_carga(db, lote_id, "PAGOS_AFP", None, current_user.id, fila_excel, ruc, cartera_nombre, f"Cartera '{cartera_nombre}' no existe en el sistema")
                fallidos += 1
                continue

            if current_user.rol == RolEnum.SUPERVISOR and cartera.supervisor_id != current_user.id:
                registrar_falla_carga(db, lote_id, "PAGOS_AFP", cartera.id, current_user.id, fila_excel, ruc, cartera_nombre, "Cartera asignada a otro Supervisor")
                fallidos += 1
                continue

            if (m_fondo + m_afp) <= 0:
                registrar_falla_carga(db, lote_id, "PAGOS_AFP", cartera.id, current_user.id, fila_excel, ruc, devengue, "Monto pagado Fondo + AFP igual o menor a 0")
                fallidos += 1
                continue

            deudor = db.query(Deudor).filter(Deudor.cartera_id == cartera.id, Deudor.ruc == ruc).first()
            if not deudor:
                registrar_falla_carga(db, lote_id, "PAGOS_AFP", cartera.id, current_user.id, fila_excel, ruc, devengue, f"RUC no registrado en cartera '{cartera.nombre_cartera}'")
                fallidos += 1
                continue

            llave = f"{planilla}|{ticket}|{devengue}|{ruc}|{cartera.id}"
            ya_existe = db.query(PagoAFPRegistrado).filter(PagoAFPRegistrado.llave_unica == llave).first()
            if ya_existe:
                omitidos_duplicados += 1
                continue

            m_tot = round(m_fondo + m_afp, 2)
            db.add(PagoAFPRegistrado(
                llave_unica=llave,
                deudor_id=deudor.id,
                cartera_id=cartera.id,
                ruc=ruc,
                periodo=devengue,
                num_planilla=planilla or "S/N",
                num_ticket=ticket or "S/N",
                fecha_pago=fecha_pago,
                monto_fondo=Decimal(f"{m_fondo:.2f}"),
                monto_afp=Decimal(f"{m_afp:.2f}"),
                monto_total=Decimal(f"{m_tot:.2f}")
            ))

            det = (
                db.query(DeudaDetalle)
                .filter(
                    DeudaDetalle.deudor_id == deudor.id,
                    DeudaDetalle.cartera_id == cartera.id,
                    DeudaDetalle.periodo == devengue
                )
                .first()
            )
            if not det:
                det = DeudaDetalle(
                    deudor_id=deudor.id,
                    cartera_id=cartera.id,
                    ruc=ruc,
                    periodo=devengue,
                    fondo_original=Decimal("0.00"),
                    afp_original=Decimal("0.00"),
                    monto_original=Decimal("0.00"),
                    pagado_fondo=Decimal(f"{m_fondo:.2f}"),
                    pagado_afp=Decimal(f"{m_afp:.2f}"),
                    pagado_total=Decimal(f"{m_tot:.2f}")
                )
                db.add(det)
                db.flush()
            else:
                det.pagado_fondo = Decimal(f"{(float(det.pagado_fondo or 0) + m_fondo):.2f}")
                det.pagado_afp = Decimal(f"{(float(det.pagado_afp or 0) + m_afp):.2f}")
                det.pagado_total = Decimal(f"{(float(det.pagado_total or 0) + m_tot):.2f}")

            evaluar_estado_periodo(det)
            registrar_historial_mes(db, det, "PAGO_AFP")
            deudores_afectados[deudor.id] = deudor
            nuevos += 1

        for d_obj in deudores_afectados.values():
            recalcular_saldos_deudor(db, d_obj)

        db.commit()
        registrar_auditoria(
            db, current_user.id, "CARGA_PAGOS_AFP",
            f"Lote {lote_id}: Nuevos={nuevos}, Duplicados={omitidos_duplicados}, Fallidos={fallidos}."
        )
        return {
            "status": "éxito",
            "nuevos": nuevos,
            "omitidos_duplicados": omitidos_duplicados,
            "fallidos": fallidos,
            "lote_id": lote_id
        }
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Error procesando Pagos AFP: {str(e)}")

@app.post("/cargas/pagos-ga")
def cargar_pagos_ga_acumulativo(
    file: UploadFile = File(...),
    current_user: Usuario = Depends(get_active_user),
    db: Session = Depends(get_db)
):
    if current_user.rol not in [RolEnum.ADMINISTRADOR, RolEnum.SUPERVISOR]:
        raise HTTPException(status_code=403, detail="Solo Supervisor o Administrador cargan pagos GA.")

    lote_id = f"PAGOS-GA-{datetime.now().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6].upper()}"

    try:
        df = leer_dataframe_archivo(file)
        carteras_db = db.query(Cartera).all()
        mapa_carteras = {c.nombre_cartera.strip().upper(): c for c in carteras_db}

        nuevos = 0
        omitidos_duplicados = 0
        fallidos = 0
        deudores_afectados = {}

        for idx_row, row in df.iterrows():
            fila_excel = idx_row + 2
            vals = list(row.values)

            ruc = limpiar_texto(vals[0]) if len(vals) > 0 else ""
            raw_dev = limpiar_texto(vals[1]) if len(vals) > 1 else ""
            cartera_nombre = limpiar_texto(vals[2]).upper() if len(vals) > 2 else ""
            m_ga = limpiar_monto(vals[3]) if len(vals) > 3 else 0.0
            fecha_pago = limpiar_texto(vals[4]) if len(vals) > 4 else ""

            if not ruc or len(ruc) != 11 or not ruc.isdigit():
                registrar_falla_carga(db, lote_id, "PAGOS_GA", None, current_user.id, fila_excel, ruc, raw_dev, "RUC inválido en Columna A")
                fallidos += 1
                continue

            devengue = normalizar_periodo_estricto(raw_dev)
            if not devengue:
                registrar_falla_carga(db, lote_id, "PAGOS_GA", None, current_user.id, fila_excel, ruc, raw_dev, "Formato de Devengue inválido en Columna B (debe ser AAAA-MM)")
                fallidos += 1
                continue

            if not cartera_nombre:
                registrar_falla_carga(db, lote_id, "PAGOS_GA", None, current_user.id, fila_excel, ruc, devengue, "Falta nombre de Cartera en Columna C")
                fallidos += 1
                continue

            cartera = mapa_carteras.get(cartera_nombre)
            if not cartera:
                registrar_falla_carga(db, lote_id, "PAGOS_GA", None, current_user.id, fila_excel, ruc, cartera_nombre, f"Cartera '{cartera_nombre}' no existe en el sistema")
                fallidos += 1
                continue

            if current_user.rol == RolEnum.SUPERVISOR and cartera.supervisor_id != current_user.id:
                registrar_falla_carga(db, lote_id, "PAGOS_GA", cartera.id, current_user.id, fila_excel, ruc, cartera_nombre, "Cartera asignada a otro Supervisor")
                fallidos += 1
                continue

            if m_ga <= 0:
                registrar_falla_carga(db, lote_id, "PAGOS_GA", cartera.id, current_user.id, fila_excel, ruc, devengue, "Monto GA pagado igual o menor a 0 en Columna D")
                fallidos += 1
                continue

            deudor = db.query(Deudor).filter(Deudor.cartera_id == cartera.id, Deudor.ruc == ruc).first()
            if not deudor:
                registrar_falla_carga(db, lote_id, "PAGOS_GA", cartera.id, current_user.id, fila_excel, ruc, devengue, f"RUC no registrado en cartera '{cartera.nombre_cartera}'")
                fallidos += 1
                continue

            llave = f"{ruc}|{devengue}|{cartera.id}|{m_ga:.2f}|{fecha_pago}"
            ya_existe = db.query(PagoGARegistrado).filter(PagoGARegistrado.llave_unica == llave).first()
            if ya_existe:
                omitidos_duplicados += 1
                continue

            db.add(PagoGARegistrado(
                llave_unica=llave,
                deudor_id=deudor.id,
                cartera_id=cartera.id,
                ruc=ruc,
                periodo=devengue,
                monto_ga=Decimal(f"{m_ga:.2f}"),
                fecha_pago=fecha_pago
            ))

            det = (
                db.query(DeudaDetalle)
                .filter(
                    DeudaDetalle.deudor_id == deudor.id,
                    DeudaDetalle.cartera_id == cartera.id,
                    DeudaDetalle.periodo == devengue
                )
                .first()
            )
            if not det:
                det = DeudaDetalle(
                    deudor_id=deudor.id,
                    cartera_id=cartera.id,
                    ruc=ruc,
                    periodo=devengue,
                    ga_pagado_monto=Decimal(f"{m_ga:.2f}"),
                    ga_pagado_flag=True,
                    estado_mes="DEUDA"
                )
                db.add(det)
                db.flush()
            else:
                det.ga_pagado_monto = Decimal(f"{(float(det.ga_pagado_monto or 0) + m_ga):.2f}")
                det.ga_pagado_flag = True

            evaluar_estado_periodo(det)
            registrar_historial_mes(db, det, "PAGO_GA")
            deudores_afectados[deudor.id] = deudor
            nuevos += 1

        for d_obj in deudores_afectados.values():
            recalcular_saldos_deudor(db, d_obj)

        db.commit()
        registrar_auditoria(
            db, current_user.id, "CARGA_PAGOS_GA",
            f"Lote {lote_id}: Nuevos GA={nuevos}, Duplicados={omitidos_duplicados}, Fallidos={fallidos}."
        )
        return {
            "status": "éxito",
            "nuevos": nuevos,
            "omitidos_duplicados": omitidos_duplicados,
            "fallidos": fallidos,
            "lote_id": lote_id
        }
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Error procesando Pagos GA: {str(e)}")

# ------------------------------------------------------------------------------
# DESCARGA DE REPORTE DE CARGAS FALLIDAS (INMEDIATO POR LOTE Y POR FILTRO)
# ------------------------------------------------------------------------------
@app.get("/cargas/fallidas/{lote_id}/excel")
def descargar_fallidas_por_lote(
    lote_id: str,
    current_user: Usuario = Depends(get_active_user),
    db: Session = Depends(get_db)
):
    if current_user.rol == RolEnum.GESTOR:
        raise HTTPException(status_code=403, detail="Acceso denegado.")

    query = db.query(CargaFallida).filter(CargaFallida.lote_id == lote_id)
    if current_user.rol == RolEnum.SUPERVISOR:
        query = query.filter(CargaFallida.usuario_id == current_user.id)

    filas = []
    for f in query.order_by(CargaFallida.fila_excel.asc()).all():
        filas.append({
            "LOTE_ID": f.lote_id,
            "TIPO_CARGA": f.tipo_carga,
            "FILA_EXCEL": f.fila_excel,
            "RUC": f.ruc or "",
            "VALOR_OBSERVADO": f.valor_referencia or "",
            "MOTIVO_ERROR": f.motivo_error,
            "FECHA_CARGA": f.fecha_registro.strftime("%Y-%m-%d %H:%M:%S") if f.fecha_registro else ""
        })

    output = io.BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        pd.DataFrame(filas).to_excel(writer, index=False, sheet_name="Cargas_Fallidas")
    output.seek(0)
    return StreamingResponse(
        output,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename=Fallidas_{lote_id}.xlsx"}
    )

@app.post("/reportes/exportar-fallidas")
def exportar_fallidas_historico(
    filtro: FallidasFiltroRequest,
    current_user: Usuario = Depends(get_active_user),
    db: Session = Depends(get_db)
):
    if current_user.rol == RolEnum.GESTOR:
        raise HTTPException(status_code=403, detail="Acceso denegado.")

    query = db.query(CargaFallida)
    if current_user.rol == RolEnum.SUPERVISOR:
        query = query.filter(CargaFallida.usuario_id == current_user.id)
    if filtro.tipo_carga:
        query = query.filter(CargaFallida.tipo_carga == filtro.tipo_carga.strip().upper())
    if filtro.fecha_inicio and filtro.fecha_fin:
        query = query.filter(CargaFallida.fecha_registro.between(filtro.fecha_inicio, filtro.fecha_fin))

    filas = []
    for f in query.order_by(CargaFallida.fecha_registro.desc(), CargaFallida.fila_excel.asc()).limit(10000).all():
        filas.append({
            "FECHA_CARGA": f.fecha_registro.strftime("%Y-%m-%d %H:%M:%S") if f.fecha_registro else "",
            "LOTE_ID": f.lote_id,
            "TIPO_CARGA": f.tipo_carga,
            "CARTERA_ID": f.cartera_id or "",
            "FILA_EXCEL": f.fila_excel,
            "RUC": f.ruc or "",
            "VALOR_OBSERVADO": f.valor_referencia or "",
            "MOTIVO_ERROR": f.motivo_error
        })

    output = io.BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        pd.DataFrame(filas).to_excel(writer, index=False, sheet_name="Historico_Fallidas")
    output.seek(0)
    filename = f"Reporte_Cargas_Fallidas_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
    return StreamingResponse(
        output,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename={filename}"}
    )

# ------------------------------------------------------------------------------
# GESTIONES Y MONITOR DE AUDITORÍA ENRIQUECIDO PARA SUPERVISOR
# ------------------------------------------------------------------------------
@app.get("/gestiones", response_model=List[GestionOut])
def listar_gestiones(
    deudor_id: Optional[int] = None,
    gestor_id: Optional[int] = None,
    clase: Optional[str] = None,
    current_user: Usuario = Depends(get_active_user),
    db: Session = Depends(get_db)
):
    query = (
        db.query(Gestion, Deudor, Usuario)
        .join(Deudor, Gestion.deudor_id == Deudor.id)
        .join(Cartera, Deudor.cartera_id == Cartera.id)
        .join(Usuario, Gestion.gestor_id == Usuario.id)
    )
    if current_user.rol == RolEnum.SUPERVISOR:
        query = query.filter(Cartera.supervisor_id == current_user.id)
    elif current_user.rol == RolEnum.GESTOR:
        query = query.filter(Gestion.gestor_id == current_user.id)

    if deudor_id:
        query = query.filter(Gestion.deudor_id == deudor_id)
    if gestor_id:
        query = query.filter(Gestion.gestor_id == gestor_id)
    if clase:
        clase_norm = normalizar_clase_gestion(clase)
        if clase_norm:
            query = query.filter(Gestion.canal == clase_norm)

    resultados = []
    for g, d, u in query.order_by(Gestion.fec_gestion.desc()).limit(250).all():
        resultados.append({
            "id": g.id,
            "deudor_id": g.deudor_id,
            "gestor_id": g.gestor_id,
            "gestor_nombre": u.nombre,
            "deudor_ruc": d.ruc,
            "deudor_nombre": d.nombre,
            "fec_gestion": g.fec_gestion,
            "codigo_otsac": g.codigo_otsac,
            "tipo_afp": g.tipo_afp,
            "codigo_afp": g.codigo_afp,
            "efectividad": g.efectividad,
            "fec_compromiso": g.fec_compromiso,
            "mto_compromiso": g.mto_compromiso,
            "comentario_o_observacion": g.comentario_o_observacion,
            "canal": g.canal,
            "telefono_marcado": g.telefono_marcado,
            "contacto_telefono_nuevo": getattr(g, "contacto_telefono_nuevo", None),
            "sms_texto": g.sms_texto,
            "call_audio_url": g.call_audio_url
        })
    return resultados

@app.post("/gestiones", response_model=GestionOut, status_code=status.HTTP_201_CREATED)
def registrar_gestion(
    gestion_in: GestionCreate,
    current_user: Usuario = Depends(get_active_user),
    db: Session = Depends(get_db)
):
    deudor = db.query(Deudor).filter(Deudor.id == gestion_in.deudor_id).first()
    if not deudor:
        raise HTTPException(status_code=404, detail="Empresa no encontrada.")
    if current_user.rol == RolEnum.GESTOR and deudor.gestor_id != current_user.id:
        raise HTTPException(status_code=403, detail="Empresa no asignada a su usuario.")
    if current_user.rol == RolEnum.SUPERVISOR and deudor.cartera.supervisor_id != current_user.id:
        raise HTTPException(status_code=403, detail="Empresa fuera de sus carteras.")

    clase_norm = normalizar_clase_gestion(gestion_in.canal)
    if not clase_norm or clase_norm not in CLASES_GESTION_VALIDAS:
        raise HTTPException(status_code=400, detail="Clase de gestión inválida (Llamada, Visita, Masiva o Ajuste).")

    if current_user.rol == RolEnum.GESTOR and clase_norm not in CLASES_GESTOR:
        raise HTTPException(status_code=403, detail="Los Gestores solo pueden registrar gestiones de clase Llamada o Visita.")

    cat = CATALOGO_OTSAC.get(gestion_in.codigo_otsac)
    if not cat:
        raise HTTPException(status_code=400, detail="Código OTSAC inválido.")

    tel_limpio = (gestion_in.telefono_marcado or "").strip()
    digitos_tel = re.sub(r"\D", "", tel_limpio)

    if clase_norm == "Llamada" and len(digitos_tel) < 6:
        raise HTTPException(status_code=400, detail="Para gestiones de clase Llamada es obligatorio indicar un teléfono válido.")

    contacto_nuevo = (gestion_in.contacto_telefono_nuevo or "").strip()
    if tel_limpio:
        fonos_existentes = [x.strip() for x in (deudor.telefonos or "").split(",") if x.strip()]
        if tel_limpio not in fonos_existentes:
            if not contacto_nuevo:
                raise HTTPException(
                    status_code=400,
                    detail="Este teléfono es nuevo en la empresa: debe indicar obligatoriamente qué persona brindó el número."
                )
            fonos_existentes.append(tel_limpio)
            deudor.telefonos = ",".join(fonos_existentes)

            detalles_prev = [x.strip() for x in (deudor.telefonos_detalle or "").split("|") if x.strip()]
            detalles_prev.append(f"{tel_limpio}: {contacto_nuevo}")
            deudor.telefonos_detalle = " | ".join(detalles_prev)

    efectividad_final = calcular_efectividad_por_clase(clase_norm, cat)

    nueva = Gestion(
        deudor_id=gestion_in.deudor_id,
        gestor_id=current_user.id,
        codigo_otsac=gestion_in.codigo_otsac,
        tipo_afp=cat["tipo"],
        codigo_afp=cat["afp"],
        efectividad=efectividad_final,
        fec_compromiso=gestion_in.fec_compromiso,
        mto_compromiso=gestion_in.mto_compromiso,
        comentario_o_observacion=gestion_in.comentario_o_observacion,
        canal=clase_norm,
        telefono_marcado=tel_limpio or None,
        contacto_telefono_nuevo=contacto_nuevo or None,
        sms_texto=gestion_in.sms_texto,
        sms_id=gestion_in.sms_id,
        call_audio_url=gestion_in.call_audio_url,
        call_duration=gestion_in.call_duration
    )

    # Solo Llamada y Visita actualizan la contactabilidad de la empresa; Masiva y Ajuste no la alteran
    if clase_norm in ("Llamada", "Visita"):
        deudor.contactabilidad = efectividad_final

    db.add(nueva)
    db.commit()
    db.refresh(nueva)
    registrar_auditoria(db, current_user.id, "GESTION", f"Gestión {nueva.id} ({clase_norm} - Cód {nueva.codigo_otsac}) en RUC {deudor.ruc}.")
    return {
        "id": nueva.id,
        "deudor_id": nueva.deudor_id,
        "gestor_id": nueva.gestor_id,
        "gestor_nombre": current_user.nombre,
        "deudor_ruc": deudor.ruc,
        "deudor_nombre": deudor.nombre,
        "fec_gestion": nueva.fec_gestion,
        "codigo_otsac": nueva.codigo_otsac,
        "tipo_afp": nueva.tipo_afp,
        "codigo_afp": nueva.codigo_afp,
        "efectividad": nueva.efectividad,
        "fec_compromiso": nueva.fec_compromiso,
        "mto_compromiso": nueva.mto_compromiso,
        "comentario_o_observacion": nueva.comentario_o_observacion,
        "canal": nueva.canal,
        "telefono_marcado": nueva.telefono_marcado,
        "contacto_telefono_nuevo": nueva.contacto_telefono_nuevo,
        "sms_texto": nueva.sms_texto,
        "call_audio_url": nueva.call_audio_url
    }

# ------------------------------------------------------------------------------
# REPORTES DINÁMICOS: GESTIONES, HISTORIAL/SCORING Y AFILIADOS BAJO DEMANDA
# ------------------------------------------------------------------------------
@app.post("/reportes/exportar-excel")
def exportar_reporte_excel(
    filtro: ReporteFiltroRequest,
    current_user: Usuario = Depends(get_active_user),
    db: Session = Depends(get_db)
):
    if current_user.rol == RolEnum.GESTOR:
        raise HTTPException(status_code=403, detail="Acceso denegado para exportación.")

    query = db.query(
        Gestion, Deudor, Usuario, Cartera
    ).join(Deudor, Gestion.deudor_id == Deudor.id)\
     .join(Usuario, Gestion.gestor_id == Usuario.id)\
     .join(Cartera, Deudor.cartera_id == Cartera.id)

    if current_user.rol == RolEnum.SUPERVISOR:
        query = query.filter(Cartera.supervisor_id == current_user.id)

    if filtro.fecha_inicio and filtro.fecha_fin:
        query = query.filter(Gestion.fec_gestion.between(filtro.fecha_inicio, filtro.fecha_fin))
    if filtro.contactabilidad:
        query = query.filter(Deudor.contactabilidad == filtro.contactabilidad)
    if filtro.codigo_otsac:
        query = query.filter(Gestion.codigo_otsac == filtro.codigo_otsac)
    if filtro.puesto_ranking:
        query = query.filter(Deudor.puesto_ranking == filtro.puesto_ranking)
    if filtro.gestor_id:
        query = query.filter(Gestion.gestor_id == filtro.gestor_id)
    if filtro.cartera_id:
        query = query.filter(Deudor.cartera_id == filtro.cartera_id)

    filas = []
    for g, d, u, c in query.all():
        filas.append({
            "RUC": d.ruc,
            "EMPRESA": d.nombre,
            "CARTERA": c.nombre_cartera,
            "RANKING": d.puesto_ranking,
            "DEUDA_AFP": float(d.saldo_total),
            "HONORARIOS_GA": float(d.ga_total_pendiente),
            "REP_LEGAL_DNI": d.rep_legal_dni or "",
            "REP_LEGAL_NOMBRE": d.rep_legal_nombre or "",
            "CORREOS": d.correos or "",
            "TELEFONOS": d.telefonos or "",
            "GESTOR": u.nombre,
            "CLASE_GESTION": g.canal,
            "TELEFONO_MARCADO": g.telefono_marcado or "",
            "ORIGEN_TELEFONO_NUEVO": getattr(g, "contacto_telefono_nuevo", None) or "",
            "FEC_GESTION": g.fec_gestion.strftime("%Y-%m-%d %H:%M:%S") if g.fec_gestion else "",
            "FEC_COMPROMISO": g.fec_compromiso.strftime("%Y-%m-%d") if g.fec_compromiso else "N/A",
            "TIPO_AFP": g.tipo_afp,
            "COD_AFP": g.codigo_afp,
            "MTO_COMPROMISO": float(g.mto_compromiso or 0),
            "COD_OTSAC": g.codigo_otsac,
            "EFECTIVIDAD": g.efectividad,
            "AUDIO_VOIP": g.call_audio_url or "",
            "COMENTARIO": g.comentario_o_observacion or ""
        })

    df = pd.DataFrame(filas)
    output = io.BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        df.to_excel(writer, index=False, sheet_name="Reporte_AFPNet_OTSAC")
    output.seek(0)
    filename = f"Reporte_OTSAC_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
    registrar_auditoria(db, current_user.id, "EXPORTAR_REPORTE", f"Excel exportado con {len(filas)} filas.")

    return StreamingResponse(
        output,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename={filename}"}
    )

@app.post("/reportes/exportar-historial-periodos")
def exportar_historial_periodos(
    filtro: HistorialFiltroRequest,
    current_user: Usuario = Depends(get_active_user),
    db: Session = Depends(get_db)
):
    if current_user.rol == RolEnum.GESTOR:
        raise HTTPException(status_code=403, detail="Acceso denegado para exportación.")

    q_det = (
        db.query(DeudaDetalle, Deudor, Cartera)
        .join(Deudor, DeudaDetalle.deudor_id == Deudor.id)
        .join(Cartera, DeudaDetalle.cartera_id == Cartera.id)
    )
    q_hist = (
        db.query(DeudaHistorial, Deudor, Cartera)
        .join(Deudor, DeudaHistorial.deudor_id == Deudor.id)
        .join(Cartera, DeudaHistorial.cartera_id == Cartera.id)
    )

    if current_user.rol == RolEnum.SUPERVISOR:
        q_det = q_det.filter(Cartera.supervisor_id == current_user.id)
        q_hist = q_hist.filter(Cartera.supervisor_id == current_user.id)

    if filtro.cartera_id:
        q_det = q_det.filter(DeudaDetalle.cartera_id == filtro.cartera_id)
        q_hist = q_hist.filter(DeudaHistorial.cartera_id == filtro.cartera_id)
    if filtro.ruc:
        term = f"%{filtro.ruc.strip()}%"
        q_det = q_det.filter(DeudaDetalle.ruc.ilike(term))
        q_hist = q_hist.filter(DeudaHistorial.ruc.ilike(term))
    if filtro.estado_mes:
        q_det = q_det.filter(DeudaDetalle.estado_mes == filtro.estado_mes.strip().upper())
        q_hist = q_hist.filter(DeudaHistorial.estado_mes == filtro.estado_mes.strip().upper())

    filas_estado_actual = []
    resumen_ruc = {}
    for det, d, c in q_det.order_by(DeudaDetalle.ruc.asc(), DeudaDetalle.periodo.asc()).all():
        filas_estado_actual.append({
            "CARTERA": c.nombre_cartera,
            "RUC": d.ruc,
            "RAZON_SOCIAL": d.nombre,
            "PERIODO": det.periodo,
            "FONDO_ORIGINAL": float(det.fondo_original or 0),
            "AFP_ORIGINAL": float(det.afp_original or 0),
            "DEUDA_ORIGINAL_TOTAL": float(det.monto_original or 0),
            "PAGADO_FONDO": float(det.pagado_fondo or 0),
            "PAGADO_AFP": float(det.pagado_afp or 0),
            "PAGADO_AFP_TOTAL": float(det.pagado_total or 0),
            "GA_PAGADO": float(det.ga_pagado_monto or 0),
            "ESTADO_MES": det.estado_mes,
            "ULTIMA_ACTUALIZACION": det.fecha_ultima_actualizacion.strftime("%Y-%m-%d %H:%M:%S") if det.fecha_ultima_actualizacion else ""
        })
        key = (c.nombre_cartera, d.ruc, d.nombre)
        resumen_ruc.setdefault(key, {"tot": 0, "pag": 0, "ga": 0, "parcial": 0, "deuda": 0})
        resumen_ruc[key]["tot"] += 1
        if det.estado_mes in ("PAGADO", "PAGO CON GA"):
            resumen_ruc[key]["pag"] += 1
        if det.estado_mes == "PAGO CON GA":
            resumen_ruc[key]["ga"] += 1
        if det.estado_mes == "PAGADO PARCIAL":
            resumen_ruc[key]["parcial"] += 1
        if det.estado_mes == "DEUDA":
            resumen_ruc[key]["deuda"] += 1

    filas_scoring = []
    for (cart_nom, ruc_k, emp_nom), st in resumen_ruc.items():
        pct = round((st["pag"] / st["tot"]) * 100, 1) if st["tot"] > 0 else 0.0
        clase = "CLASE A - PUNTUAL" if pct >= 75 else ("CLASE B - INTERMITENTE" if pct >= 40 else "CLASE C - MOROSO")
        filas_scoring.append({
            "CARTERA": cart_nom,
            "RUC": ruc_k,
            "RAZON_SOCIAL": emp_nom,
            "MESES_TOTALES": st["tot"],
            "MESES_PAGADOS": st["pag"],
            "MESES_PAGO_CON_GA": st["ga"],
            "MESES_PARCIALES": st["parcial"],
            "MESES_EN_DEUDA": st["deuda"],
            "PCT_CUMPLIMIENTO": pct,
            "CALIFICACION_SCORING": clase
        })

    filas_bitacora = []
    for h, d, c in q_hist.order_by(DeudaHistorial.fecha_evento.desc()).limit(5000).all():
        filas_bitacora.append({
            "FECHA_EVENTO": h.fecha_evento.strftime("%Y-%m-%d %H:%M:%S") if h.fecha_evento else "",
            "CARTERA": c.nombre_cartera,
            "RUC": h.ruc,
            "RAZON_SOCIAL": d.nombre,
            "PERIODO": h.periodo,
            "EVENTO": h.tipo_evento,
            "FONDO_DEUDA": float(h.fondo_deuda or 0),
            "AFP_DEUDA": float(h.afp_deuda or 0),
            "PAGADO_AFP_ACUM": float(h.pagado_afp_acum or 0),
            "GA_PAGADO_ACUM": float(h.ga_pagado_acum or 0),
            "ESTADO_MES": h.estado_mes
        })

    output = io.BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        pd.DataFrame(filas_estado_actual).to_excel(writer, index=False, sheet_name="Estado_Periodos")
        pd.DataFrame(filas_scoring).to_excel(writer, index=False, sheet_name="Scoring_Empresas")
        pd.DataFrame(filas_bitacora).to_excel(writer, index=False, sheet_name="Historial_Cortes")
    output.seek(0)
    filename = f"Historial_Periodos_Scoring_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
    registrar_auditoria(db, current_user.id, "EXPORTAR_HISTORIAL_PERIODOS", f"Exportado con {len(filas_estado_actual)} periodos.")

    return StreamingResponse(
        output,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename={filename}"}
    )

@app.post("/reportes/exportar-afiliados")
def exportar_afiliados_bajo_demanda(
    filtro: AfiliadosFiltroRequest,
    current_user: Usuario = Depends(get_active_user),
    db: Session = Depends(get_db)
):
    if current_user.rol == RolEnum.GESTOR:
        raise HTTPException(status_code=403, detail="Acceso denegado para exportación.")

    q = (
        db.query(DeudaAfiliado, Deudor, Cartera)
        .join(Deudor, DeudaAfiliado.deudor_id == Deudor.id)
        .join(Cartera, DeudaAfiliado.cartera_id == Cartera.id)
    )
    if current_user.rol == RolEnum.SUPERVISOR:
        q = q.filter(Cartera.supervisor_id == current_user.id)
    if filtro.cartera_id:
        q = q.filter(DeudaAfiliado.cartera_id == filtro.cartera_id)
    if filtro.ruc:
        q = q.filter(DeudaAfiliado.ruc == filtro.ruc.strip())
    if filtro.periodo:
        per_norm = normalizar_periodo_estricto(filtro.periodo)
        if per_norm:
            q = q.filter(DeudaAfiliado.periodo == per_norm)

    filas = []
    for af, d, c in q.order_by(DeudaAfiliado.ruc.asc(), DeudaAfiliado.periodo.asc()).limit(25000).all():
        filas.append({
            "CARTERA": c.nombre_cartera,
            "RUC": af.ruc,
            "RAZON_SOCIAL": d.nombre,
            "PERIODO": af.periodo,
            "TIPO_DEUDA": af.tipo_deuda or "",
            "NRO_PLANILLA": af.nro_planilla or "",
            "DNI_AFILIADO": af.dni or "",
            "APELLIDOS_Y_NOMBRES": af.nombre_completo or "",
            "SALARIO": float(af.salario or 0),
            "FONDO": float(af.fondo or 0),
            "AFP": float(af.afp or 0),
            "TOTAL": float(af.total or 0)
        })

    output = io.BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        pd.DataFrame(filas).to_excel(writer, index=False, sheet_name="Detalle_Afiliados")
    output.seek(0)
    filename = f"Detalle_Afiliados_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
    registrar_auditoria(db, current_user.id, "EXPORTAR_AFILIADOS", f"Exportado con {len(filas)} trabajadores.")

    return StreamingResponse(
        output,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename={filename}"}
    )
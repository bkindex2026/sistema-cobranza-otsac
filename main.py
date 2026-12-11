import io
import os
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
    DeudaDetalle, PagoAFPRegistrado, PagoGARegistrado, DeudaHistorial
)
from schemas import (
    UsuarioCreate, UsuarioOut, UsuarioRolUpdate, UsuarioPasswordReset,
    CarteraCreate, CarteraOut,
    DeudorOut, AsignarDeudorRequest,
    DeudaDetalleOut, CambioEstadoMesRequest, ScoringEmpresaOut,
    GestionCreate, GestionOut,
    ReporteFiltroRequest, HistorialFiltroRequest
)
from auth import (
    verify_password, get_password_hash, create_access_token, get_current_user
)

Base.metadata.create_all(bind=engine)

app = FastAPI(title="BI System OTSAC - Neon Edition", version="3.0.0")

MASTER_ADMIN_EMAIL = "vtiburcioaliaga@gmail.com"
ESTADOS_MES_VALIDOS = {"DEUDA", "PAGADO PARCIAL", "PAGADO", "PAGO CON GA"}

# ------------------------------------------------------------------------------
# SEED INICIAL AUTOMÁTICO: CREACIÓN DEL PRIMER ADMINISTRADOR SI DB ESTÁ VACÍA
# ------------------------------------------------------------------------------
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

def registrar_auditoria(db: Session, usuario_id: int, accion: str, detalle: str):
    try:
        log = AuditLog(usuario_id=usuario_id, accion=accion, detalle=detalle)
        db.add(log)
        db.commit()
    except Exception:
        db.rollback()

def limpiar_monto(val) -> float:
    if pd.isna(val) or val is None:
        return 0.0
    s = str(val).replace("S/", "").replace("$", "").strip()
    if "," in s and "." in s:
        s = s.replace(",", "")
    elif "," in s:
        s = s.replace(",", ".")
    try:
        return round(float(s), 2)
    except ValueError:
        return 0.0

def normalizar_periodo(val) -> str:
    if pd.isna(val) or val is None:
        return ""
    s = str(val).strip()
    if not s or s.lower() == "nan":
        return ""
    if " " in s:
        s = s.split(" ")[0]
    if len(s) >= 7 and s[4] == "-":
        return s[:7]
    if len(s) == 6 and s.isdigit():
        return f"{s[:4]}-{s[4:]}"
    return s

def registrar_historial_mes(db: Session, det: DeudaDetalle, tipo_evento: str):
    h = DeudaHistorial(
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
    )
    db.add(h)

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
    return {
        "id": u.id,
        "nombre": u.nombre,
        "email": u.email,
        "rol": u.rol,
        "supervisor_id": u.supervisor_id,
        "activo": bool(getattr(u, "activo", True)),
        "carteras": carteras_nombres
    }

def es_cuenta_maestra(u: Usuario) -> bool:
    admin_env = os.getenv("ADMIN_EMAIL", MASTER_ADMIN_EMAIL).lower().strip()
    email_u = (u.email or "").lower().strip()
    return email_u in (MASTER_ADMIN_EMAIL, admin_env)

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
def obtener_catalogo(current_user: Usuario = Depends(get_current_user)):
    if current_user.rol == RolEnum.GESTOR:
        return {k: v for k, v in CATALOGO_OTSAC.items() if v["visibleGestor"]}
    return CATALOGO_OTSAC

# ------------------------------------------------------------------------------
# USUARIOS Y JERARQUÍA (GET, POST, PUT - OPCIÓN B)
# ------------------------------------------------------------------------------
@app.get("/usuarios", response_model=List[UsuarioOut])
def listar_usuarios(current_user: Usuario = Depends(get_current_user), db: Session = Depends(get_db)):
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
    current_user: Usuario = Depends(get_current_user),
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
    current_user: Usuario = Depends(get_current_user),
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
    current_user: Usuario = Depends(get_current_user),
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
    current_user: Usuario = Depends(get_current_user),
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
    current_user: Usuario = Depends(get_current_user),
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
# CARTERAS (GET y POST)
# ------------------------------------------------------------------------------
@app.get("/carteras", response_model=List[CarteraOut])
def listar_carteras(current_user: Usuario = Depends(get_current_user), db: Session = Depends(get_db)):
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
    current_user: Usuario = Depends(get_current_user),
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
# DEUDORES, DESGLOSE MENSUAL, SCORING Y MOTORES DE CARGA
# ------------------------------------------------------------------------------
@app.get("/deudores", response_model=List[DeudorOut])
def listar_deudores(
    cartera_id: Optional[int] = None,
    search: Optional[str] = None,
    current_user: Usuario = Depends(get_current_user),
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
    current_user: Usuario = Depends(get_current_user),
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
        "periodos": periodos
    }

@app.put("/deudores/periodos/{periodo_id}/estado", response_model=DeudaDetalleOut)
def cambiar_estado_periodo_manual(
    periodo_id: int,
    payload: CambioEstadoMesRequest,
    current_user: Usuario = Depends(get_current_user),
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
    current_user: Usuario = Depends(get_current_user),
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
    current_user: Usuario = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    cartera = db.query(Cartera).filter(Cartera.id == cartera_id).first()
    if not cartera:
        raise HTTPException(status_code=404, detail="Cartera no encontrada.")
    if current_user.rol == RolEnum.SUPERVISOR and cartera.supervisor_id != current_user.id:
        raise HTTPException(status_code=403, detail="Cartera no pertenece al Supervisor.")
    if current_user.rol == RolEnum.GESTOR:
        raise HTTPException(status_code=403, detail="Acceso denegado.")

    try:
        df = leer_dataframe_archivo(file)
        procesados = 0

        if tipo == "deuda":
            # Agrupar por RUC + PERIODO dentro del archivo cargado
            agrupado_por_ruc = {}
            for _, row in df.iterrows():
                vals = list(row.values)
                ruc = str(vals[0]).strip() if len(vals) > 0 and pd.notna(vals[0]) else ""
                if not ruc or ruc.lower() == "nan":
                    continue
                periodo = normalizar_periodo(vals[1]) if len(vals) > 1 else ""
                if not periodo:
                    periodo = "GENERAL"
                m_fondo = limpiar_monto(vals[2]) if len(vals) > 2 else 0.0
                m_afp = limpiar_monto(vals[3]) if len(vals) > 3 else 0.0

                agrupado_por_ruc.setdefault(ruc, {})
                if periodo not in agrupado_por_ruc[ruc]:
                    agrupado_por_ruc[ruc][periodo] = {"fondo": 0.0, "afp": 0.0}
                agrupado_por_ruc[ruc][periodo]["fondo"] = round(agrupado_por_ruc[ruc][periodo]["fondo"] + m_fondo, 2)
                agrupado_por_ruc[ruc][periodo]["afp"] = round(agrupado_por_ruc[ruc][periodo]["afp"] + m_afp, 2)

            for ruc, periodos_nuevos in agrupado_por_ruc.items():
                deudor = db.query(Deudor).filter(Deudor.cartera_id == cartera_id, Deudor.ruc == ruc).first()
                if not deudor:
                    continue

                existentes = (
                    db.query(DeudaDetalle)
                    .filter(DeudaDetalle.deudor_id == deudor.id, DeudaDetalle.cartera_id == cartera_id)
                    .all()
                )
                mapa_existentes = {e.periodo: e for e in existentes}

                # 1. Instantánea histórica previa de los periodos activos de este RUC en esta cartera
                for e in existentes:
                    registrar_historial_mes(db, e, "CIERRE_CORTE")
                    if e.periodo not in periodos_nuevos and e.estado_mes in ("DEUDA", "PAGADO PARCIAL"):
                        e.estado_mes = "PAGO CON GA" if e.ga_pagado_flag else "PAGADO"
                        e.fecha_ultima_actualizacion = datetime.utcnow()
                        registrar_historial_mes(db, e, "CONCILIADO_PAGADO_CORTE")

                # 2. Actualizar o insertar los periodos vigentes del nuevo Excel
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

                recalcular_saldos_deudor(db, deudor)

            db.commit()
            registrar_auditoria(db, current_user.id, "CARGA_DEUDA_PERIODOS", f"{procesados} periodos procesados en Cartera {cartera_id}.")
            return {"status": "éxito", "tipo": tipo, "procesados": procesados}

        # Flujos estándar para padron, afpnet y masiva
        for _, row in df.iterrows():
            vals = list(row.values)
            ruc = str(vals[0]).strip() if len(vals) > 0 and pd.notna(vals[0]) else ""
            if not ruc or ruc.lower() == "nan":
                continue

            deudor = db.query(Deudor).filter(Deudor.cartera_id == cartera_id, Deudor.ruc == ruc).first()

            if tipo == "padron":
                nombre = str(vals[1]).strip() if len(vals) > 1 and pd.notna(vals[1]) else "SIN NOMBRE"
                tramo = str(vals[2]).strip() if len(vals) > 2 and pd.notna(vals[2]) else "GENERAL"
                if not deudor:
                    deudor = Deudor(cartera_id=cartera_id, ruc=ruc, nombre=nombre, tramo_mora=tramo, estado="ACTIVO")
                    db.add(deudor)
                else:
                    deudor.nombre = nombre
                    deudor.tramo_mora = tramo
                procesados += 1

            elif tipo == "afpnet" and deudor:
                indices = [19, 20, 25, 26, 31, 32, 38, 39]
                fonos = []
                for idx in indices:
                    if len(vals) > idx and pd.notna(vals[idx]):
                        f_str = str(vals[idx]).strip()
                        if len(f_str) > 6 and f_str.lower() != "nan":
                            fonos.append(f_str)
                if fonos:
                    existentes = set(deudor.telefonos.split(",")) if deudor.telefonos else set()
                    existentes.update(fonos)
                    deudor.telefonos = ",".join([x for x in existentes if x])
                procesados += 1

            elif tipo == "masiva" and deudor:
                cod = str(vals[1]).strip() if len(vals) > 1 else ""
                cat = CATALOGO_OTSAC.get(cod)
                if cat:
                    obs = str(vals[6]).strip() if len(vals) > 6 and pd.notna(vals[6]) else "Carga Masiva"
                    g = Gestion(
                        deudor_id=deudor.id,
                        gestor_id=current_user.id,
                        codigo_otsac=cod,
                        tipo_afp=cat["tipo"],
                        codigo_afp=cat["afp"],
                        efectividad=cat["efectividad"],
                        comentario_o_observacion=obs,
                        canal="Masiva"
                    )
                    db.add(g)
                    procesados += 1

        db.commit()
        registrar_auditoria(db, current_user.id, f"CARGA_{tipo.upper()}", f"{procesados} filas en Cartera {cartera_id}.")
        return {"status": "éxito", "tipo": tipo, "procesados": procesados}
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Error procesando archivo: {str(e)}")

# ------------------------------------------------------------------------------
# MOTORES DE CARGA ACUMULATIVA DE PAGOS (AFP Y GASTOS ADMINISTRATIVOS GA)
# ------------------------------------------------------------------------------
@app.post("/cargas/pagos-afp")
def cargar_pagos_afp_acumulativo(
    file: UploadFile = File(...),
    current_user: Usuario = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    if current_user.rol not in [RolEnum.ADMINISTRADOR, RolEnum.SUPERVISOR]:
        raise HTTPException(status_code=403, detail="Solo Supervisor o Administrador cargan pagos.")

    try:
        df = leer_dataframe_archivo(file)
        carteras_db = db.query(Cartera).all()
        mapa_carteras = {c.nombre_cartera.strip().upper(): c for c in carteras_db}

        nuevos = 0
        omitidos_duplicados = 0
        omitidos_sin_match = 0
        deudores_afectados = {}

        for _, row in df.iterrows():
            vals = list(row.values)
            if len(vals) < 19:
                omitidos_sin_match += 1
                continue

            planilla = str(vals[2]).strip() if pd.notna(vals[2]) else ""
            devengue = normalizar_periodo(vals[3])
            ruc = str(vals[5]).strip() if pd.notna(vals[5]) else ""
            ticket = str(vals[7]).strip() if pd.notna(vals[7]) else ""
            fecha_pago = str(vals[14]).strip() if pd.notna(vals[14]) else ""
            m_fondo = limpiar_monto(vals[15])
            m_afp = limpiar_monto(vals[16])
            cartera_nombre = str(vals[18]).strip().upper() if pd.notna(vals[18]) else ""

            if not ruc or not devengue or not cartera_nombre or (m_fondo + m_afp) <= 0:
                omitidos_sin_match += 1
                continue

            cartera = mapa_carteras.get(cartera_nombre)
            if not cartera:
                omitidos_sin_match += 1
                continue
            if current_user.rol == RolEnum.SUPERVISOR and cartera.supervisor_id != current_user.id:
                omitidos_sin_match += 1
                continue

            deudor = db.query(Deudor).filter(Deudor.cartera_id == cartera.id, Deudor.ruc == ruc).first()
            if not deudor:
                omitidos_sin_match += 1
                continue

            llave = f"{planilla}|{ticket}|{devengue}|{ruc}|{cartera.id}"
            ya_existe = db.query(PagoAFPRegistrado).filter(PagoAFPRegistrado.llave_unica == llave).first()
            if ya_existe:
                omitidos_duplicados += 1
                continue

            m_tot = round(m_fondo + m_afp, 2)
            reg_pago = PagoAFPRegistrado(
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
            )
            db.add(reg_pago)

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
            f"Nuevos: {nuevos}, Duplicados omitidos: {omitidos_duplicados}, Sin cruce: {omitidos_sin_match}."
        )
        return {
            "status": "éxito",
            "nuevos": nuevos,
            "omitidos_duplicados": omitidos_duplicados,
            "omitidos_sin_match": omitidos_sin_match
        }
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Error procesando Pagos AFP: {str(e)}")

@app.post("/cargas/pagos-ga")
def cargar_pagos_ga_acumulativo(
    file: UploadFile = File(...),
    current_user: Usuario = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    if current_user.rol not in [RolEnum.ADMINISTRADOR, RolEnum.SUPERVISOR]:
        raise HTTPException(status_code=403, detail="Solo Supervisor o Administrador cargan pagos GA.")

    try:
        df = leer_dataframe_archivo(file)
        carteras_db = db.query(Cartera).all()
        mapa_carteras = {c.nombre_cartera.strip().upper(): c for c in carteras_db}

        nuevos = 0
        omitidos_duplicados = 0
        omitidos_sin_match = 0
        deudores_afectados = {}

        for _, row in df.iterrows():
            vals = list(row.values)
            if len(vals) < 4:
                omitidos_sin_match += 1
                continue

            ruc = str(vals[0]).strip() if pd.notna(vals[0]) else ""
            devengue = normalizar_periodo(vals[1])
            cartera_nombre = str(vals[2]).strip().upper() if pd.notna(vals[2]) else ""
            m_ga = limpiar_monto(vals[3])
            fecha_pago = str(vals[4]).strip() if len(vals) > 4 and pd.notna(vals[4]) else ""

            if not ruc or not devengue or not cartera_nombre or m_ga <= 0:
                omitidos_sin_match += 1
                continue

            cartera = mapa_carteras.get(cartera_nombre)
            if not cartera:
                omitidos_sin_match += 1
                continue
            if current_user.rol == RolEnum.SUPERVISOR and cartera.supervisor_id != current_user.id:
                omitidos_sin_match += 1
                continue

            deudor = db.query(Deudor).filter(Deudor.cartera_id == cartera.id, Deudor.ruc == ruc).first()
            if not deudor:
                omitidos_sin_match += 1
                continue

            llave = f"{ruc}|{devengue}|{cartera.id}|{m_ga:.2f}|{fecha_pago}"
            ya_existe = db.query(PagoGARegistrado).filter(PagoGARegistrado.llave_unica == llave).first()
            if ya_existe:
                omitidos_duplicados += 1
                continue

            reg_ga = PagoGARegistrado(
                llave_unica=llave,
                deudor_id=deudor.id,
                cartera_id=cartera.id,
                ruc=ruc,
                periodo=devengue,
                monto_ga=Decimal(f"{m_ga:.2f}"),
                fecha_pago=fecha_pago
            )
            db.add(reg_ga)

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
            f"Nuevos GA: {nuevos}, Duplicados omitidos: {omitidos_duplicados}, Sin cruce: {omitidos_sin_match}."
        )
        return {
            "status": "éxito",
            "nuevos": nuevos,
            "omitidos_duplicados": omitidos_duplicados,
            "omitidos_sin_match": omitidos_sin_match
        }
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Error procesando Pagos GA: {str(e)}")

# ------------------------------------------------------------------------------
# GESTIONES Y MONITOR DE AUDITORÍA (GET y POST)
# ------------------------------------------------------------------------------
@app.get("/gestiones", response_model=List[GestionOut])
def listar_gestiones(
    deudor_id: Optional[int] = None,
    current_user: Usuario = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    query = db.query(Gestion).join(Deudor, Gestion.deudor_id == Deudor.id).join(Cartera, Deudor.cartera_id == Cartera.id)
    if current_user.rol == RolEnum.SUPERVISOR:
        query = query.filter(Cartera.supervisor_id == current_user.id)
    elif current_user.rol == RolEnum.GESTOR:
        query = query.filter(Gestion.gestor_id == current_user.id)
    if deudor_id:
        query = query.filter(Gestion.deudor_id == deudor_id)
    return query.order_by(Gestion.fec_gestion.desc()).limit(200).all()

@app.post("/gestiones", response_model=GestionOut, status_code=status.HTTP_201_CREATED)
def registrar_gestion(
    gestion_in: GestionCreate,
    current_user: Usuario = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    deudor = db.query(Deudor).filter(Deudor.id == gestion_in.deudor_id).first()
    if not deudor:
        raise HTTPException(status_code=404, detail="Empresa no encontrada.")
    if current_user.rol == RolEnum.GESTOR and deudor.gestor_id != current_user.id:
        raise HTTPException(status_code=403, detail="Empresa no asignada a su usuario.")
    if current_user.rol == RolEnum.SUPERVISOR and deudor.cartera.supervisor_id != current_user.id:
        raise HTTPException(status_code=403, detail="Empresa fuera de sus carteras.")

    cat = CATALOGO_OTSAC.get(gestion_in.codigo_otsac)
    if not cat:
        raise HTTPException(status_code=400, detail="Código OTSAC inválido.")

    nueva = Gestion(
        deudor_id=gestion_in.deudor_id,
        gestor_id=current_user.id,
        codigo_otsac=gestion_in.codigo_otsac,
        tipo_afp=cat["tipo"],
        codigo_afp=cat["afp"],
        efectividad=cat["efectividad"],
        fec_compromiso=gestion_in.fec_compromiso,
        mto_compromiso=gestion_in.mto_compromiso,
        comentario_o_observacion=gestion_in.comentario_o_observacion,
        canal=gestion_in.canal,
        telefono_marcado=gestion_in.telefono_marcado,
        sms_texto=gestion_in.sms_texto,
        sms_id=gestion_in.sms_id,
        call_audio_url=gestion_in.call_audio_url,
        call_duration=gestion_in.call_duration
    )
    deudor.contactabilidad = cat["efectividad"]
    db.add(nueva)
    db.commit()
    db.refresh(nueva)
    registrar_auditoria(db, current_user.id, "GESTION", f"Gestión {nueva.id} (Cód {nueva.codigo_otsac}) en RUC {deudor.ruc}.")
    return nueva

# ------------------------------------------------------------------------------
# MOTOR DE REPORTES DINÁMICOS Y EXPORTACIÓN DE HISTORIAL DE PERIODOS/SCORING
# ------------------------------------------------------------------------------
@app.post("/reportes/exportar-excel")
def exportar_reporte_excel(
    filtro: ReporteFiltroRequest,
    current_user: Usuario = Depends(get_current_user),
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
            "TELEFONOS": d.telefonos or "",
            "GESTOR": u.nombre,
            "FEC_GESTION": g.fec_gestion.strftime("%Y-%m-%d %H:%M:%S") if g.fec_gestion else "",
            "FEC_COMPROMISO": g.fec_compromiso.strftime("%Y-%m-%d") if g.fec_compromiso else "N/A",
            "TIPO_AFP": g.tipo_afp,
            "COD_AFP": g.codigo_afp,
            "MTO_COMPROMISO": float(g.mto_compromiso or 0),
            "COD_OTSAC": g.codigo_otsac,
            "EFECTIVIDAD": g.efectividad,
            "CANAL": g.canal,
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
    current_user: Usuario = Depends(get_current_user),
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
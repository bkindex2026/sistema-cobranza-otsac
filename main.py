import io
import os
import pandas as pd
from typing import List, Optional
from datetime import datetime
from fastapi import FastAPI, Depends, HTTPException, status, UploadFile, File
from fastapi.security import OAuth2PasswordRequestForm
from fastapi.responses import StreamingResponse, HTMLResponse
from sqlalchemy.orm import Session

from database import engine, Base, SessionLocal, get_db
from models import Usuario, Cartera, Deudor, Gestion, AuditLog, RolEnum
from schemas import (
    UsuarioCreate, UsuarioOut, UsuarioRolUpdate, UsuarioPasswordReset,
    CarteraCreate, CarteraOut,
    DeudorOut, AsignarDeudorRequest,
    GestionCreate, GestionOut,
    ReporteFiltroRequest
)
from auth import (
    verify_password, get_password_hash, create_access_token, get_current_user
)

Base.metadata.create_all(bind=engine)

app = FastAPI(title="BI System OTSAC - Neon Edition", version="2.1.0")

MASTER_ADMIN_EMAIL = "vtiburcioaliaga@gmail.com"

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
    s = str(val).replace("S/", "").replace("$", "").replace(",", ".").strip()
    try:
        return float(s)
    except ValueError:
        return 0.0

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
# DEUDORES / EMPRESAS Y MOTORES TURBO (GET, PUT, POST MASIVO)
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
        contents = file.file.read()
        if file.filename.endswith(".csv"):
            texto = contents.decode("utf-8", errors="ignore")
            sep = ";" if ";" in texto.splitlines()[0] else ","
            df = pd.read_csv(io.StringIO(texto), sep=sep, dtype=str)
        else:
            df = pd.read_excel(io.BytesIO(contents), dtype=str)

        procesados = 0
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

            elif tipo == "deuda" and deudor:
                m1 = limpiar_monto(vals[2]) if len(vals) > 2 else 0.0
                m2 = limpiar_monto(vals[3]) if len(vals) > 3 else 0.0
                total = m1 + m2
                ga = max(50.0, total * 0.15)
                deudor.saldo_total = total
                deudor.ga_total_pendiente = ga
                deudor.puesto_ranking = "IMPORTANTE" if total > 5000 else "MASIVA"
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
# MOTOR DE REPORTES DINÁMICOS CON 5 FILTROS COMBINABLES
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
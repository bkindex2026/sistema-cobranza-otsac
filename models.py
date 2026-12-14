import enum
from datetime import datetime
from sqlalchemy import Column, Integer, String, Numeric, DateTime, ForeignKey, Enum as SQLEnum, Text, Boolean
from sqlalchemy.orm import relationship
from database import Base

class RolEnum(str, enum.Enum):
    ADMINISTRADOR = "Administrador"
    SUPERVISOR = "Supervisor"
    GESTOR = "Gestor"

class Usuario(Base):
    __tablename__ = "usuarios"

    id = Column(Integer, primary_key=True, index=True)
    nombre = Column(String(150), nullable=False)
    email = Column(String(150), unique=True, index=True, nullable=False)
    password_hash = Column(String(255), nullable=False)
    rol = Column(SQLEnum(RolEnum), nullable=False, default=RolEnum.GESTOR)
    supervisor_id = Column(Integer, ForeignKey("usuarios.id"), nullable=True)
    activo = Column(Boolean, nullable=False, default=True)
    ultima_actividad = Column(DateTime, nullable=True)

    subordinados = relationship("Usuario", backref="supervisor", remote_side=[id])
    carteras_cargo = relationship("Cartera", back_populates="supervisor")
    deudores_asignados = relationship("Deudor", back_populates="gestor")
    gestiones = relationship("Gestion", back_populates="gestor")
    auditorias = relationship("AuditLog", back_populates="usuario")

class Cartera(Base):
    __tablename__ = "carteras"

    id = Column(Integer, primary_key=True, index=True)
    nombre_cartera = Column(String(150), nullable=False)
    cliente_institucional = Column(String(150), nullable=False, default="PRIMA AFP")
    supervisor_id = Column(Integer, ForeignKey("usuarios.id"), nullable=False)
    fecha_creacion = Column(DateTime, default=datetime.utcnow)

    supervisor = relationship("Usuario", back_populates="carteras_cargo")
    deudores = relationship("Deudor", back_populates="cartera", cascade="all, delete-orphan")

class Deudor(Base):
    __tablename__ = "deudores"

    id = Column(Integer, primary_key=True, index=True)
    cartera_id = Column(Integer, ForeignKey("carteras.id"), nullable=False)
    gestor_id = Column(Integer, ForeignKey("usuarios.id"), nullable=True)
    ruc = Column(String(20), index=True, nullable=False)
    nombre = Column(String(200), nullable=False)
    estado = Column(String(50), nullable=False, default="ACTIVO")
    saldo_total = Column(Numeric(12, 2), nullable=False, default=0.00)
    ga_total_pendiente = Column(Numeric(12, 2), nullable=False, default=0.00)
    puesto_ranking = Column(String(50), nullable=False, default="MASIVA")
    tramo_mora = Column(String(120), nullable=False, default="CORRIENTE")
    telefonos = Column(Text, nullable=True)
    telefonos_detalle = Column(Text, nullable=True)
    contactabilidad = Column(String(50), nullable=False, default="NO CONTACTADO")

    rep_legal_dni = Column(String(20), nullable=True)
    rep_legal_nombre = Column(String(200), nullable=True)
    rep_legal_cargo = Column(String(100), nullable=True)
    correos = Column(Text, nullable=True)
    contactos_extra = Column(Text, nullable=True)

    cartera = relationship("Cartera", back_populates="deudores")
    gestor = relationship("Usuario", back_populates="deudores_asignados")
    gestiones = relationship("Gestion", back_populates="deudor", cascade="all, delete-orphan")
    periodos_detalle = relationship("DeudaDetalle", back_populates="deudor", cascade="all, delete-orphan")
    afiliados_detalle = relationship("DeudaAfiliado", back_populates="deudor", cascade="all, delete-orphan")
    historial_cortes = relationship("DeudaHistorial", back_populates="deudor", cascade="all, delete-orphan")

class DeudaDetalle(Base):
    __tablename__ = "deudas_detalle"

    id = Column(Integer, primary_key=True, index=True)
    deudor_id = Column(Integer, ForeignKey("deudores.id"), index=True, nullable=False)
    cartera_id = Column(Integer, ForeignKey("carteras.id"), index=True, nullable=False)
    ruc = Column(String(20), index=True, nullable=False)
    periodo = Column(String(30), index=True, nullable=False)
    fondo_original = Column(Numeric(12, 2), nullable=False, default=0.00)
    afp_original = Column(Numeric(12, 2), nullable=False, default=0.00)
    monto_original = Column(Numeric(12, 2), nullable=False, default=0.00)
    pagado_fondo = Column(Numeric(12, 2), nullable=False, default=0.00)
    pagado_afp = Column(Numeric(12, 2), nullable=False, default=0.00)
    pagado_total = Column(Numeric(12, 2), nullable=False, default=0.00)
    ga_pagado_monto = Column(Numeric(12, 2), nullable=False, default=0.00)
    ga_pagado_flag = Column(Boolean, nullable=False, default=False)
    estado_mes = Column(String(30), nullable=False, default="DEUDA")
    fecha_ultima_actualizacion = Column(DateTime, default=datetime.utcnow)

    deudor = relationship("Deudor", back_populates="periodos_detalle")

class DeudaAfiliado(Base):
    __tablename__ = "deudas_afiliados"

    id = Column(Integer, primary_key=True, index=True)
    deudor_id = Column(Integer, ForeignKey("deudores.id"), index=True, nullable=False)
    cartera_id = Column(Integer, ForeignKey("carteras.id"), index=True, nullable=False)
    ruc = Column(String(20), index=True, nullable=False)
    periodo = Column(String(30), index=True, nullable=False)
    nro_planilla = Column(String(80), nullable=True)
    dni = Column(String(30), nullable=True)
    nombre_completo = Column(String(220), nullable=True)
    salario = Column(Numeric(12, 2), nullable=False, default=0.00)
    fondo = Column(Numeric(12, 2), nullable=False, default=0.00)
    afp = Column(Numeric(12, 2), nullable=False, default=0.00)
    total = Column(Numeric(12, 2), nullable=False, default=0.00)
    tipo_deuda = Column(String(120), nullable=True)
    fecha_registro = Column(DateTime, default=datetime.utcnow)

    deudor = relationship("Deudor", back_populates="afiliados_detalle")

class PagoAFPRegistrado(Base):
    __tablename__ = "pagos_afp_registrados"

    id = Column(Integer, primary_key=True, index=True)
    llave_unica = Column(String(200), unique=True, index=True, nullable=False)
    deudor_id = Column(Integer, ForeignKey("deudores.id"), nullable=False)
    cartera_id = Column(Integer, ForeignKey("carteras.id"), nullable=False)
    ruc = Column(String(20), index=True, nullable=False)
    periodo = Column(String(30), nullable=False)
    num_planilla = Column(String(80), nullable=False)
    num_ticket = Column(String(80), nullable=False)
    fecha_pago = Column(String(50), nullable=True)
    monto_fondo = Column(Numeric(12, 2), nullable=False, default=0.00)
    monto_afp = Column(Numeric(12, 2), nullable=False, default=0.00)
    monto_total = Column(Numeric(12, 2), nullable=False, default=0.00)
    fecha_registro = Column(DateTime, default=datetime.utcnow)

class PagoGARegistrado(Base):
    __tablename__ = "pagos_ga_registrados"

    id = Column(Integer, primary_key=True, index=True)
    llave_unica = Column(String(200), unique=True, index=True, nullable=False)
    deudor_id = Column(Integer, ForeignKey("deudores.id"), nullable=False)
    cartera_id = Column(Integer, ForeignKey("carteras.id"), nullable=False)
    ruc = Column(String(20), index=True, nullable=False)
    periodo = Column(String(30), nullable=False)
    monto_ga = Column(Numeric(12, 2), nullable=False, default=0.00)
    fecha_pago = Column(String(50), nullable=True)
    fecha_registro = Column(DateTime, default=datetime.utcnow)

class DeudaHistorial(Base):
    __tablename__ = "deudas_historial"

    id = Column(Integer, primary_key=True, index=True)
    deudor_id = Column(Integer, ForeignKey("deudores.id"), index=True, nullable=False)
    cartera_id = Column(Integer, ForeignKey("carteras.id"), index=True, nullable=False)
    ruc = Column(String(20), index=True, nullable=False)
    periodo = Column(String(30), nullable=False)
    tipo_evento = Column(String(40), nullable=False)
    fondo_deuda = Column(Numeric(12, 2), nullable=False, default=0.00)
    afp_deuda = Column(Numeric(12, 2), nullable=False, default=0.00)
    pagado_afp_acum = Column(Numeric(12, 2), nullable=False, default=0.00)
    ga_pagado_acum = Column(Numeric(12, 2), nullable=False, default=0.00)
    estado_mes = Column(String(30), nullable=False)
    fecha_evento = Column(DateTime, default=datetime.utcnow)

    deudor = relationship("Deudor", back_populates="historial_cortes")

class CargaFallida(Base):
    __tablename__ = "cargas_fallidas"

    id = Column(Integer, primary_key=True, index=True)
    lote_id = Column(String(60), index=True, nullable=False)
    tipo_carga = Column(String(40), nullable=False)
    cartera_id = Column(Integer, nullable=True)
    usuario_id = Column(Integer, ForeignKey("usuarios.id"), nullable=False)
    fila_excel = Column(Integer, nullable=False)
    ruc = Column(String(40), nullable=True)
    valor_referencia = Column(String(150), nullable=True)
    cod_error = Column(String(20), nullable=True, default="ERR-GEN-00")
    motivo_error = Column(Text, nullable=False)
    fecha_registro = Column(DateTime, default=datetime.utcnow, index=True)

class Gestion(Base):
    __tablename__ = "gestiones"

    id = Column(Integer, primary_key=True, index=True)
    deudor_id = Column(Integer, ForeignKey("deudores.id"), nullable=False)
    gestor_id = Column(Integer, ForeignKey("usuarios.id"), nullable=False)
    fec_gestion = Column(DateTime, default=datetime.utcnow, index=True)
    codigo_otsac = Column(String(20), nullable=False)
    tipo_afp = Column(String(20), nullable=False)
    codigo_afp = Column(String(20), nullable=False)
    efectividad = Column(String(30), nullable=False, default="NO EFECTIVO")
    fec_compromiso = Column(DateTime, nullable=True)
    mto_compromiso = Column(Numeric(12, 2), nullable=True, default=0.00)
    comentario_o_observacion = Column(Text, nullable=True)
    canal = Column(String(50), nullable=False, default="Llamada")
    telefono_marcado = Column(String(30), nullable=True)
    contacto_telefono_nuevo = Column(String(150), nullable=True)

    sms_texto = Column(Text, nullable=True)
    sms_id = Column(String(100), nullable=True)
    call_audio_url = Column(String(500), nullable=True)
    call_duration = Column(Integer, nullable=True, default=0)

    deudor = relationship("Deudor", back_populates="gestiones")
    gestor = relationship("Usuario", back_populates="gestiones")

class AuditLog(Base):
    __tablename__ = "audit_logs"

    id = Column(Integer, primary_key=True, index=True)
    usuario_id = Column(Integer, ForeignKey("usuarios.id"), nullable=False)
    accion = Column(String(100), nullable=False)
    detalle = Column(Text, nullable=False)
    fecha_hora = Column(DateTime, default=datetime.utcnow)

    usuario = relationship("Usuario", back_populates="auditorias")
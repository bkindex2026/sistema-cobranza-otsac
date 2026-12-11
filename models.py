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
    tramo_mora = Column(String(50), nullable=False, default="CORRIENTE")
    telefonos = Column(Text, nullable=True)  # Lista separada por comas desde AFPNET
    contactabilidad = Column(String(50), nullable=False, default="NO CONTACTADO")

    cartera = relationship("Cartera", back_populates="deudores")
    gestor = relationship("Usuario", back_populates="deudores_asignados")
    gestiones = relationship("Gestion", back_populates="deudor", cascade="all, delete-orphan")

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

    # Campos reservados para integraciones futuras (SMS y VoIP)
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
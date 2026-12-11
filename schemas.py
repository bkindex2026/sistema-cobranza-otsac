from pydantic import BaseModel, EmailStr, Field
from typing import Optional, List
from datetime import datetime
from decimal import Decimal
from models import RolEnum

class TokenData(BaseModel):
    user_id: int
    email: str
    rol: RolEnum

class UsuarioCreate(BaseModel):
    nombre: str
    email: EmailStr
    password: str
    rol: RolEnum
    supervisor_id: Optional[int] = None

class UsuarioRolUpdate(BaseModel):
    rol: RolEnum

class UsuarioPasswordReset(BaseModel):
    new_password: str = Field(..., min_length=6)

class UsuarioOut(BaseModel):
    id: int
    nombre: str
    email: EmailStr
    rol: RolEnum
    supervisor_id: Optional[int] = None
    activo: bool = True
    en_linea: bool = False
    minutos_inactivo: Optional[int] = None
    ultima_actividad: Optional[datetime] = None
    carteras: List[str] = []

    class Config:
        from_attributes = True

class CarteraCreate(BaseModel):
    nombre_cartera: str
    cliente_institucional: str = "PRIMA AFP"
    supervisor_id: int

class CarteraOut(BaseModel):
    id: int
    nombre_cartera: str
    cliente_institucional: str
    supervisor_id: int
    fecha_creacion: datetime

    class Config:
        from_attributes = True

class DeudaDetalleOut(BaseModel):
    id: int
    deudor_id: int
    cartera_id: int
    ruc: str
    periodo: str
    fondo_original: Decimal
    afp_original: Decimal
    monto_original: Decimal
    pagado_fondo: Decimal
    pagado_afp: Decimal
    pagado_total: Decimal
    ga_pagado_monto: Decimal
    ga_pagado_flag: bool
    estado_mes: str
    fecha_ultima_actualizacion: Optional[datetime] = None

    class Config:
        from_attributes = True

class CambioEstadoMesRequest(BaseModel):
    estado_mes: str

class TelefonoRankingOut(BaseModel):
    telefono: str
    origen_contacto: Optional[str] = None
    total_llamadas: int = 0
    llamadas_efectivas: int = 0
    mejor_peso: int = 9999
    mejor_resultado: Optional[str] = None
    etiqueta_efectividad: str = "SIN GESTIONES"

class ScoringEmpresaOut(BaseModel):
    deudor_id: int
    ruc: str
    nombre: str
    clase_scoring: str
    etiqueta_scoring: str
    porcentaje_cumplimiento: float
    meses_totales: int
    meses_pagados: int
    meses_en_deuda: int
    meses_parciales: int
    meses_con_ga: int
    total_afiliados: int = 0
    periodos: List[DeudaDetalleOut] = []
    telefonos_ranking: List[TelefonoRankingOut] = []

class DeudorOut(BaseModel):
    id: int
    cartera_id: int
    gestor_id: Optional[int] = None
    ruc: str
    nombre: str
    estado: str
    saldo_total: Decimal
    ga_total_pendiente: Decimal
    puesto_ranking: str
    tramo_mora: str
    telefonos: Optional[str] = None
    telefonos_detalle: Optional[str] = None
    contactabilidad: str
    rep_legal_dni: Optional[str] = None
    rep_legal_nombre: Optional[str] = None
    rep_legal_cargo: Optional[str] = None
    correos: Optional[str] = None
    contactos_extra: Optional[str] = None

    class Config:
        from_attributes = True

class AsignarDeudorRequest(BaseModel):
    gestor_id: int

class GestionCreate(BaseModel):
    deudor_id: int
    codigo_otsac: str
    fec_compromiso: Optional[datetime] = None
    mto_compromiso: Optional[Decimal] = 0.00
    comentario_o_observacion: Optional[str] = ""
    canal: str = "Llamada"
    telefono_marcado: Optional[str] = None
    contacto_telefono_nuevo: Optional[str] = None
    sms_texto: Optional[str] = None
    sms_id: Optional[str] = None
    call_audio_url: Optional[str] = None
    call_duration: Optional[int] = 0

class GestionOut(BaseModel):
    id: int
    deudor_id: int
    gestor_id: int
    gestor_nombre: Optional[str] = None
    deudor_ruc: Optional[str] = None
    deudor_nombre: Optional[str] = None
    fec_gestion: datetime
    codigo_otsac: str
    tipo_afp: str
    codigo_afp: str
    efectividad: str
    fec_compromiso: Optional[datetime] = None
    mto_compromiso: Optional[Decimal] = None
    comentario_o_observacion: Optional[str] = None
    canal: str
    telefono_marcado: Optional[str] = None
    contacto_telefono_nuevo: Optional[str] = None
    sms_texto: Optional[str] = None
    call_audio_url: Optional[str] = None

    class Config:
        from_attributes = True

class ReporteFiltroRequest(BaseModel):
    fecha_inicio: Optional[datetime] = None
    fecha_fin: Optional[datetime] = None
    contactabilidad: Optional[str] = None
    codigo_otsac: Optional[str] = None
    puesto_ranking: Optional[str] = None
    gestor_id: Optional[int] = None
    cartera_id: Optional[int] = None

class HistorialFiltroRequest(BaseModel):
    cartera_id: Optional[int] = None
    ruc: Optional[str] = None
    estado_mes: Optional[str] = None

class FallidasFiltroRequest(BaseModel):
    tipo_carga: Optional[str] = None
    fecha_inicio: Optional[datetime] = None
    fecha_fin: Optional[datetime] = None

class AfiliadosFiltroRequest(BaseModel):
    cartera_id: Optional[int] = None
    ruc: Optional[str] = None
    periodo: Optional[str] = None
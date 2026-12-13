# Sistema de Gestión y Reportabilidad Territorial — Municipalidad de La Serena
**VanguardSystemsGroup · Proyecto Integrado — INACAP La Serena 2026**

---

## Requisitos del Sistema

| Componente | Versión |
|---|---|
| Python | 3.11+ |
| Django | 6.1.1 |
| Django Channels | 4.3.2 |
| Daphne (ASGI) | 4.2.3 |
| openpyxl | 3.1.5 |
| Pillow | 12.3.0 (procesamiento de fotos de perfil) |

---

## Instalación y Puesta en Marcha

```bash
# 1. Crear entorno virtual
python -m venv .venv
.venv\Scripts\activate        # Windows
# source .venv/bin/activate   # Linux/Mac

# 2. Instalar dependencias
pip install -r requirements.txt

# 3. Aplicar migraciones
python manage.py migrate

# 4. Poblar la base de datos (delegaciones, ítems, períodos, organizaciones, atenciones, cuentas)
python manage.py seed_data

# 5. Iniciar servidor con soporte WebSocket (Daphne)
python -m daphne -b 0.0.0.0 -p 8000 config.asgi:application
```

---

## 🌐 Despliegue en AWS
- **URL Pública:** `http://34.227.36.243`
- **Ruta del proyecto en servidor:** `/var/www/sgr-laserena`
- **Servidor Web y ASGI:** Nginx 1.24 (Reverse Proxy) + Daphne / Gunicorn (`sgr.service`)
- **Base de Datos:** MySQL / SQLite persistente con soporte transaccional
- **Soporte:** HTTP y WebSockets (`ws://` / `wss://`) operativos en producción con `DEBUG=False`.

---

## 🔑 Cuentas del Sistema (Seed)

> **Nota sobre inicio de sesión:**
> - Los **Funcionarios** pueden ingresar con su **usuario** (generado como inicial + apellido paterno al crear nuevos registros) o con su **correo electrónico**.
> - Los **Vecinos** y **Organizaciones / JJVV** pueden ingresar con su **RUT** o con su **correo electrónico** (los vecinos generados por el seed usan contraseña `Cliente1234!`).

| Tipo | Usuario / RUT | Correo | Contraseña | Rol | Ámbito / Delegación |
|---|---|---|---|---|---|
| Evaluación ➊ | `admin_a` | `admin_a@laserena.cl` | `Admin1234!` | **Administrador** | Delegación Centro (conmutación global) |
| Evaluación ➋ | `editor_a` | `editor_a@laserena.cl` | `Editor1234!` | **Operador** | Delegación Centro |
| Evaluación ➌ | `lector_a` | `lector_a@laserena.cl` | `Lector1234!` | **Consultor** | Delegación Centro |
| Evaluación ➍ | `lector_b` | `lector_b@laserena.cl` | `Lector1234!` | **Consultor** | Delegación Norte (Las Compañías) |
| Evaluación ➎ | `cliente_1` (`12.345.678-9`) | `cliente1@vecino.cl` | `Cliente1234!` | **Cliente / Vecino** | Portal Ciudadano (Centro) |
| Evaluación ➏ | `cliente_2` (`9.876.543-2`) | `cliente2@vecino.cl` | `Cliente1234!` | **Cliente / Vecino** | Portal Ciudadano (Norte) |
| Operación | `admin_sgr` | `admin@laserena.cl` | `Admin1234!` | **Administrador** | Global (Todas las delegaciones) |
| Operación | `coordinador_sgr` | `patricia.morales@laserena.cl` | `User1234!` | **Coordinador** | Global (Todas las delegaciones) |
| Operación | `delegado_centro` | `delegado.centro@laserena.cl` | `User1234!` | **Delegado Municipal** | Delegación Centro |
| Operación | `delegado_companias` | `delegado.companias@laserena.cl` | `User1234!` | **Delegado Municipal** | Delegación Norte (Las Compañías) |
| Operación | `delegado_sur` | `delegado.sur@laserena.cl` | `User1234!` | **Delegado Municipal** | Delegación Sur |
| Operación | `delegado_rural` | `delegado.rural@laserena.cl` | `User1234!` | **Delegado Municipal** | Delegación Rural |
| Operación | `funcionario_juan` | `juan.perez@laserena.cl` | `User1234!` | **Operador** | Delegación Centro |
| Operación | `consultor_ana` | `ana.ejemplo@laserena.cl` | `User1234!` | **Consultor** | Delegación Centro |
| Organización / JJVV | `65.111.001-7` | `jjvv.centro@organizacion.cl` | `Cliente1234!` | **Cliente / Organización** | JJVV N° 1 Casco Histórico · Centro |
| Organización / JJVV | `65.111.002-5` | `jjvv.norte@organizacion.cl` | `Cliente1234!` | **Cliente / Organización** | JJVV N° 12 Las Compañías · Norte |
| Organización / JJVV | `65.111.003-3` | `jjvv.sur@organizacion.cl` | `Cliente1234!` | **Cliente / Organización** | JJVV El Milagro I · Sur |
| Organización / JJVV | `65.111.004-1` | `jjvv.rural@organizacion.cl` | `Cliente1234!` | **Cliente / Organización** | JJVV Algarrobito · Rural |

---

## 👥 Perfiles Activos y Matriz de Responsabilidades

El sistema contempla **6 roles activos**: **Administrador**, **Coordinador**, **Delegado Municipal**, **Operador**, **Consultor** y **Cliente**.

| Perfil | Ámbito / Delegación | Responsabilidad y Permisos Principales | Restricciones Clave |
|---|---|---|---|
| **Administrador** | Global (conmutación entre delegaciones) | Control total del sistema: delegaciones, roles, funcionarios, catálogos, metas, ajustes, aprobación de evidencias, reportes consolidados y supervisión opcional en Chat. | Para crear registros territoriales (atenciones, vecinos, JJVV, felicitaciones/reclamos) debe seleccionar una delegación activa. |
| **Coordinador** | Global (conmutación entre delegaciones) | Supervisión comunal con las mismas capacidades operativas que Administrador: gestión de metas, planilla fija de reportes, ajustes de metas, tabla de todos los funcionarios, aprobación de evidencias y supervisión en Chat. | Mismas reglas de selección de delegación activa al crear registros territoriales. |
| **Delegado Municipal** | Fijo en su Delegación | Dirección territorial de su delegación: gestiona atenciones, compromisos sectoriales, vecinos, JJVV, usuarios de su territorio, ajustes de desempeño (vacaciones, licencias, emergencias, días administrativos), reportes y resumen de equipo de su delegación. | Restringido estrictamente a su delegación; no administra catálogos globales (`Delegaciones`, `Roles`, `Ítems y Períodos`). |
| **Operador** | Fijo en su Delegación | Ingreso y seguimiento operativo de Atenciones, Tubo de Compromiso, Cartas, Felicitaciones/Reclamos/Sugerencias y carga de evidencias (`Antes`/`Después`). Ve su cumplimiento personal y el Puntaje General Promediado en Reportes. | No puede eliminar registros ni ver planillas individuales de otros funcionarios ni la pestaña `Resumen por Colaborador`. |
| **Consultor** | Fijo en su Delegación | Lectura, consulta, filtros y exportación a Excel de los registros autorizados de su delegación y su planilla personal en Reportes. | Solo lectura: no puede crear, editar, eliminar ni mover tarjetas en Canvas. |
| **Cliente** | Personal (Portal Ciudadano) | Consulta exclusiva de sus propias atenciones/solicitudes y edición limitada de datos de contacto, contraseña y foto de perfil en `/perfil/`. | Sin acceso a `/gestion/...`, chat interno ni datos de terceros. |

---

## 📊 Datos Semilla (`seed_data`)

| Entidad | Cantidad Sembrada | Fuente / Detalle |
|---|---|---|
| Organizaciones Comunitarias / JJVV | **2.713** | `fixtures/base_datos_JJVV.xlsx` + 4 JJVV destacadas con directiva y cuentas `ORG-` |
| Atenciones Ciudadanas | **2.600+** | `fixtures/matriz_sgr.xlsx` + registros con ítem asignado (`IT001`–`IT006`), Tubo y estados unificados |
| Compromisos Sectoriales | **5+** | Compromisos vinculados directamente a la delegación y sector (sin JJVV ni organización) |
| Felicitaciones, Reclamos y Sugerencias | **6** | Casos de felicitación (`IT007`), reclamo (`IT008`) y sugerencias (incluye persona externa y reserva de identidad) |
| Cartas (Tubo de Cartas) | **45** | Hojas oficiales de `fixtures/matriz_sgr.xlsx` + muestras en las 4 delegaciones |
| Vecinos | **64** | Padrón con RUT Módulo 11, nombres estructurados y cuentas ciudadanas `VEC-` |
| Períodos e Ítems Fijos | **4 períodos / 8 ítems** | Trimestres completos del año (`dias_computables` + días hábiles de Chile) y metas base (`IT001`–`IT008`) |
| Ajustes y Validaciones | **5 ajustes / 24 evidencias** | Días libres/vacaciones/emergencias y evidencias `Antes`/`Después` aprobadas y pendientes |
| Usuarios | **82** | Funcionarios (Administrador, Coordinador, Delegados, Operadores, Consultores) + vecinos + cuentas `ORG-` |

> Para ejecutar o actualizar la semilla de forma idempotente: `python manage.py seed_data`

---

## 🧩 Alcance Funcional del Sistema

### 1. Atenciones Ciudadanas y Tubo de Compromiso
- **Estados unificados:** `Ingresado` (`Registrada` cuando va al Tubo en un período/trimestre futuro), `Pendiente`, `En Proceso`, `Vencida` (asignado automáticamente al superar fecha propuesta/trimestre), `Realizado` (`Resuelta`, asignado **exclusivamente** al aprobarse evidencias `Antes` y `Después`) y `Cancelada`.
- **Vista Tabla y Vista Canvas:** tablero Kanban de **4 columnas** (`1. INGRESADOS`, `2. PENDIENTES`, `3. EN PROCESO`, `4. REALIZADOS`; el estado `Vencida` se mantiene en las tarjetas KPI y en la vista Tabla, oculto en Canvas).
- **Resumen por Colaborador:** pestaña y exportación Excel independiente visible únicamente para **Administrador**, **Coordinador** y **Delegado Municipal**.
- **Reglas territoriales y de directiva:**
  - En Atenciones, al marcar representación de JJVV u organización se valida que el vecino pertenezca a la directiva (`Presidente`, `Tesorero` o `Secretario`).
  - Los **Compromisos Sectoriales** se vinculan exclusivamente a la delegación activa y sector (sin vecino ni JJVV).
  - El ítem de medición (`IT001`–`IT006`) es obligatorio; seleccionar `Soluciones al ingreso al tubo` (`IT006`) deriva automáticamente la atención al Tubo de Compromiso.

### 2. Felicitaciones, Reclamos y Sugerencias
- Formulario territorial dedicado (`/gestion/felicitaciones-reclamos/`) conectado con **Reportes**:
  - **Felicitación (`IT007`):** bonifica `+10%` por registro (meta máx. `3`, sin tope del `120%`).
  - **Reclamo (`IT008`):** descuenta `-10%` por registro en la evaluación (sin tope del `120%`).
  - **Sugerencia:** registro ciudadano sin impacto en puntaje.
- Soporta autocompletado desde vecino registrado (campos de solo lectura), validación opcional contra directiva de JJVV, modo **Persona externa** con verificación opcional en otra delegación, adjuntos múltiples, declaración de veracidad, firma y reserva de identidad.

### 3. Planilla de Reportes, Semáforo y Ajustes de Metas
- **Planilla Fija de Cumplimiento (`/gestion/reportes/`):**
  - 6 ítems base ponderados que suman `100%` (con tope computable del `120%`) + zona inferior de **Felicitaciones** y **Reclamos** (sin tope de `120%`).
  - Metas trimestrales y avance en valores enteros por funcionario (`ConfiguracionMeta`), ajustables por **Administrador**, **Coordinador** y **Delegado** según alcance.
  - **Ajustes de Desempeño:** cálculo automático del `%` de reducción a partir de los días ingresados (`Licencias`, `Vacaciones`, `Emergencias`, `Días Administrativos`) o edición manual, con respaldo de archivo opcional.
- **Tarjetas superiores:** **Administrador**, **Coordinador** y **Delegado Municipal** pueden alternar entre *Vista General* y filtrado por funcionario; **Operador** y **Consultor** visualizan sus métricas personales.
- **Tabla Semáforo Consolidada:** muestra días totales computables, objetivo al día ajustado, umbral `60%`, avance y estado (`Verde` / `Ámbar` / `Rojo`).

### 4. Ítems y Períodos
- Pestaña **Períodos** primero: muestra días totales del rango y días hábiles de Chile, bloquea solapamientos de fechas al crear nuevos períodos y reconcilia automáticamente los registros al modificar fechas.
- Códigos institucionales unificados (`DEL001`, `SEC001`, `ROL001`, `VEC001`, `PER001`, `IT001`, `TA001`, `SA001`, `AA001`, códigos por rol en funcionarios `ADM`/`COO`/`DLM`/`OPE`/`CON`, `ATN-XXXXXX`, `TUB-XXXXXX`, `EVI-XXXXXX`, `FEL-`/`REC-`/`SUG-XXXXXX`).

---

## 🌐 WebSocket Real-Time y Chat en Vivo (Django Channels)

### Sincronización CRUD sin recargar
1. Al crear/editar/eliminar un registro → Django emite `publish_module_changed()` en `transaction.on_commit()`.
2. Channels notifica al grupo de la delegación correspondiente (`ws/crud/<modulo>/`).
3. Los navegadores conectados recargan las tablas silenciosamente vía AJAX.

### Chat en Vivo (`/chat/`)
- **Acceso:** exclusivo para funcionarios y roles municipales internos (**Consultor**, **Operador**, **Delegado Municipal**, **Coordinador** y **Administrador**). Los usuarios **Cliente** son redirigidos a `/portal-cliente/`.
- **Chats privados 1 a 1 y Soporte Técnico:** cada conversación directa usa `chat_id` canónico (`direct_<menor_id>_<mayor_id>`), indicador de no leídos en tiempo real, edición y eliminación de mensajes propios y canal compartido de **Soporte Técnico**.
- **Modo Supervisión / Auditoría (activable en el chat):** **Administrador** y **Coordinador** disponen de un interruptor **Supervisión / Auditoría** dentro del chat (desactivado por defecto). Al activarlo pueden consultar todas las conversaciones activas en modo **solo lectura** (sin marcar como leído ni enviar mensajes) y contactar a funcionarios de cualquier delegación; al desactivarlo recuperan el aislamiento privado estándar.

---

## 📋 Módulos del Sistema

| Módulo | URL | Rol mínimo |
|---|---|---|
| Dashboard | `/` | Consultor (roles municipales) |
| Atenciones Ciudadanas | `/gestion/atenciones/` | Consultor (lectura) / Operador (edición) |
| Tubo de Compromiso | `/gestion/tubo/` | Consultor (lectura) / Operador (edición) |
| Tubo de Cartas | `/gestion/tubo-cartas/` | Consultor (lectura) / Operador (edición) |
| Felicitaciones, Reclamos y Sugerencias | `/gestion/felicitaciones-reclamos/` | Consultor (lectura) / Operador (edición) |
| Reportes | `/gestion/reportes/` | Consultor (personal) / Delegado+ (equipo) |
| Vecinos | `/gestion/vecinos/` | Consultor (lectura) / Operador (edición) |
| Organizaciones / JJVV | `/gestion/organizaciones/` | Consultor (lectura) / Operador (edición) |
| Sectores / Territorio | `/gestion/sectores/` | Consultor (lectura) / Operador (edición) |
| Metas (Ítems y Períodos) | `/gestion/metas/` | Coordinador / Administrador |
| Tipos de Atención | `/gestion/tipo-atencion/` | Coordinador / Administrador |
| Sub Atención | `/gestion/sub-atencion/` | Coordinador / Administrador |
| Áreas y Cuadrillas de Apoyo | `/gestion/areas-apoyo/` | Coordinador / Administrador |
| Delegaciones | `/gestion/delegaciones/` | Administrador / Coordinador |
| Roles | `/gestion/roles/` | Administrador / Coordinador |
| Funcionarios / Usuarios | `/gestion/usuarios/` | Delegado / Coordinador / Administrador |
| Chat en Vivo | `/chat/` | Roles internos municipales (**excluye Clientes**) |
| Portal Ciudadano | `/portal-cliente/` | Cliente |
| Mi Perfil (Croppr.js) | `/perfil/` | Todos (incluye Clientes) |
| API Móvil REST v1 | `/api/v1/` | Autenticación por token / roles internos |

---

## 📤 Exportación a Excel (.xlsx) y Utilidades

- **Exportación a Excel (.xlsx)** en todas las tablas del sistema (con exportaciones independientes por pestaña/tabla en **Atenciones**, **Tubo de Compromiso**, **Reportes** e **Ítems y Períodos**).
- **Validación RUT Chileno (Módulo 11)** y formato automático en frontend (`data-rut="true"`) y backend (`validar_rut()`), más prefijo `+56` y validación telefónica en formularios.
- **Paginación persistente en sesión:** `5 / 15 / 30` registros (`?page_size=5|15|30`).
- **Páginas de error personalizadas:** `400`, `403`, `404`, `500` (`templates/errors/`).

---

## 🗂️ Estructura del Proyecto

```
VanguardSystemsGroup/
├── accounts/          # Modelos: Delegacion, Sector, Cargo, Rol, Funcionario, FuncionarioRol
├── activities/        # AtencionCiudadana, Actividad, Evidencia, ValidacionEvidencia, Vecino, OrganizacionComunitaria, FelicitacionReclamo
├── agenda/            # CompromisoAgenda (compromisos sectoriales) y AjusteDesempenio
├── analytics/         # Analítica auxiliar
├── cartas/            # Módulo independiente Tubo de Cartas / Oficina de Partes
├── configuration/     # Periodo, TipoAtencion, SubAtencion, ItemMedicion, ConfiguracionMeta, AreaApoyo, planilla fija
├── core/              # Views principales, utils, context_processors, API móvil v1 y seed_data.py
├── websocket/         # Django Channels: Chat en vivo (supervisión activable) y CRUD en tiempo real
├── config/            # settings.py, urls.py, asgi.py
├── templates/
│   ├── base.html
│   ├── auth/          # login, perfil (Croppr.js), recuperación y cambio inicial de contraseña
│   ├── cartas/        # listado, detalle y formularios de Cartas
│   ├── errors/        # 400, 403, 404, 500
│   ├── gestion/       # módulos territoriales, administrativos e includes/ reutilizables
│   ├── portal/        # Portal ciudadano cliente
│   └── websocket/     # Chat en vivo y Soporte Técnico
├── fixtures/
│   ├── base_datos_JJVV.xlsx
│   └── matriz_sgr.xlsx
└── media/             # Fotos de perfil, evidencias y adjuntos
```

---

## 🔧 Variables de Entorno (.env)

```env
SECRET_KEY=tu_clave_secreta_aqui
DEBUG=True
ALLOWED_HOSTS=localhost,127.0.0.1
DATABASE_URL=sqlite:///db.sqlite3
```

---

*Sistema desarrollado como proyecto académico para la asignatura Proyecto Integrado — INACAP La Serena, 2026.*

# Nuam Exchange | Sistema de Ingesta Inteligente IDP/OCR

Aplicación local para recibir certificados tributarios ficticios, extraer sus
campos con IDP/OCR, revisar excepciones y registrar aprobaciones manuales.
La demo cubre formatos de Chile, Colombia y Perú.

## Requisitos

- Windows con PowerShell.
- Python 3.11 o compatible.
- Docker Desktop instalado y en ejecución.
- Conexión a Internet para cargar Tailwind CSS y Font Awesome desde CDN.
- Tesseract OCR con los idiomas `spa` y `eng` para procesar PDFs escaneados.
  Los certificados sintéticos de esta demo tienen texto nativo y no requieren
  Tesseract.

## Puesta en marcha

Ejecuta los comandos desde la carpeta raíz del proyecto:

```powershell
cd "C:\Users\USUARIO\Desktop\proyecto nuam"
```

### 1. Crear el entorno Python e instalar dependencias

La creación del entorno virtual se hace una vez:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

Si PowerShell bloquea la activación del entorno, permite scripts solo en esa
ventana y vuelve a activarlo:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
```

### 2. Iniciar PostgreSQL y MongoDB

Con Docker Desktop abierto:

```powershell
docker compose up -d
docker compose ps
```

Servicios publicados localmente:

| Servicio | Dirección | Base de datos |
|---|---|---|
| PostgreSQL | `localhost:5432` | `nuam_idp` |
| MongoDB | `localhost:27017` | `nuam_idp` |

El backend crea las tablas, colecciones e índices al iniciar. Las credenciales
de desarrollo de PostgreSQL están en `docker-compose.yml`; no las uses en
producción.

### 3. Generar los PDFs de la demostración

Desde la raíz, genera los seis documentos de prueba en `pdfs_demo/`. Los tres
PDFs originales se conservan y no se sobrescriben si ya existen:

```powershell
python backend/generar_pdfs_prueba.py
```

Se crearán:

- `pdfs_demo/01_certificado_chile_ok.pdf` — campos completos para aprobación
  automática.
- `pdfs_demo/02_certificado_colombia_ok.pdf` — NIT y formato colombiano para
  aprobación automática.
- `pdfs_demo/03_certificado_peru_excepcion.pdf` — RUC parcial y monto pendiente
  para revisión manual.
- `pdfs_demo/04_chile_formato_tabla_sii.pdf` — tabla estilo Certificado N° 70
  SII para aprobación automática.
- `pdfs_demo/05_colombia_formato_carta_dian.pdf` — certificación narrativa
  conforme al Art. 381 para aprobación automática.
- `pdfs_demo/06_peru_boleta_incompleta_excepcion.pdf` — comprobante horizontal
  con importe ilegible para revisión de excepción.

Son datos sintéticos, solo para pruebas y demostración.

### 4. Arrancar el backend

En una ventana de PowerShell, desde la raíz y con `.venv` activo:

```powershell
$env:SECRET_KEY = "reemplaza-por-una-clave-local-larga-y-aleatoria"
python -m uvicorn backend.main:app --reload
```

La API y su documentación estarán en:

- API: `http://localhost:8000`
- Swagger: `http://localhost:8000/docs`
- Estado: `http://localhost:8000/health`

Deja esta ventana abierta mientras uses la aplicación.

### 5. Abrir el frontend

En otra ventana de PowerShell, desde la raíz:

```powershell
py -m http.server 5500 --directory "C:\Users\USUARIO\Desktop\proyecto nuam\frontend"
```

Abre `http://localhost:5500` en el navegador. Sirve los archivos estáticos por
HTTP para que las llamadas Fetch al backend y la vista PDF autenticada funcionen
de forma consistente. No se requiere Node.js ni un proceso de compilación.

## Credenciales demo

Los usuarios se crean automáticamente al arrancar el backend. Cada contraseña
es `Pass1234!`.

| Perfil | Usuario | Acceso en la interfaz |
|---|---|---|
| Corredor | `corredor@nuam.cl` | Dashboard y carga de documentos |
| Analista | `analista@nuam.cl` | Dashboard y panel de excepciones |
| Administrador | `admin@nuam.cl` | Todas las vistas |

## Guion técnico para la demostración en vivo

1. Inicia Docker, genera los PDFs y arranca el backend y frontend siguiendo los
   pasos anteriores.
2. Ingresa como **Corredor** (`corredor@nuam.cl`) y muestra el Dashboard y las
   opciones disponibles según su rol.
3. En **Carga de documentos**, sube `01_certificado_chile_ok.pdf`. Muestra los
   campos extraídos, el score y la aprobación automática.
4. Sube `02_certificado_colombia_ok.pdf` y compara la detección de NIT,
   período, monto y tipo de certificado.
5. Sube `03_certificado_peru_excepcion.pdf`. El score debe quedar bajo 90% y el
   resultado será `PENDIENTE_EXCEPCION`. El Corredor no puede abrir el panel de
   validación; cierra sesión para continuar con un usuario autorizado.
6. Ingresa como **Analista**, abre **Panel de excepciones** y selecciona el
   certificado peruano. Revisa el PDF original en el panel izquierdo y los
   campos resaltados a la derecha.
7. Corrige el RUC parcial y el monto, pulsa **Corregir y aprobar datos** y
   confirma que el certificado sale de la bandeja de pendientes.
8. Revisa el Dashboard: el documento debe figurar como `APROBADO_MANUAL`.
   Finalmente, si se desea, ingresa como **Administrador** para mostrar todas
   las secciones.

El endpoint de aprobación acepta campos editados en JSON y registra la acción
en la tabla de auditoría de PostgreSQL. El token JWT se guarda en el navegador
durante la sesión.

## Ejecutar la suite de QA

Con las dependencias instaladas, desde la raíz:

```powershell
pytest backend/test_qa_sistema.py -v
```

La suite usa SQLite en memoria y colecciones MongoDB simuladas para aislar las
pruebas; no necesita iniciar Docker. Los PDFs demo sí deben estar generados o
se crearán automáticamente si faltan.

La suite verifica:

- Extracción de campos y aprobación automática en Chile y Colombia.
- Estado de excepción de Perú y flujo de aprobación manual.
- Restricción RBAC: un Corredor recibe HTTP 403 al aprobar.
- Rechazo de extensiones/MIME inválidos y contenido ejecutable disfrazado de
  PDF.
- Procesamiento del certificado de prueba en menos de 5 segundos.

## Detener servicios

- Backend y servidor estático: `Ctrl+C` en sus respectivas ventanas.
- Contenedores, conservando los datos: `docker compose stop`.
- Para retirar también los volúmenes de datos de desarrollo:
  `docker compose down -v`.

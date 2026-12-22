#!/usr/bin/env python3
"""Estados de cuenta de AirDrop Web: los reconoce, los archiva en orden y los manda a Finanzas.

Cuando llega un PDF que es un estado de cuenta conocido, en vez de quedar en
Documentos/Bancarios se archiva en su propia carpeta, por BANCO / TIPO / AÑO:

    ~/Downloads/AirDrop/Estados de cuenta/NU/CREDITO/2026/11_Noviembre_2026_NU.pdf

y se reenvía en segundo plano a finanzas-dashboard (POST /api/estados, solo a esta máquina).

Reconocer un estado de cuenta
  Banco, tipo y fecha salen de UNA fuente: el JSON del extractor
  (extractor-pdf-bancario/estado_cuenta.py, el mismo código que usa Finanzas). Las marcas del
  emisor (pdftotext, páginas 1 a 3) solo sirven de veto: si no respaldan lo que dice el
  extractor, o es un banco/tipo sin muestras, el PDF sigue su camino normal
  (Documentos/Bancarios). Nunca se adivina. Productos reconocidos:

    NU crédito       «Producto: Tarjeta de Crédito Nu» + «Fecha de corte» + «Pago mínimo»
    NU débito        «Cuenta Nu:» + «Nubank, S.A.» + «Saldo inicial», sin «Pago mínimo»
    BBVA crédito     «TARJETA AZUL BBVA» + «Fecha de corte» + «Pago mínimo»
    BANAMEX crédito  «JOY BANAMEX», «Tarjetas Banamex S.A.» o «Grupo Financiero Banamex»
                     + «Fecha de corte» + «Pago mínimo»

  El mes es el de la fecha de corte (crédito) o el del fin del periodo (débito); nunca el
  nombre del archivo ni el encabezado de Nu ("Este es tu estado de cuenta de octubre").

Sincronizar con Finanzas
  Cada estado archivado entra a una cola (~/.config/airdrop-web/estados-cola.json) y se envía
  uno por uno. Antes de enviarlo se revisa que Finanzas no lo tenga ya guardado (mismo id que
  calcula el dashboard): volver a subirlo lo reemplazaría y borraría las correcciones del modo
  Debug. Si Finanzas está apagado se reintenta cada 5 minutos y en la siguiente llegada.

  La primera llegada con estados reconocidos abre la vista de llegada de Finanzas (/?llegada=<id>) en
  una ventana nueva. Mientras Finanzas siga abierto en este equipo, las siguientes llegan en vivo a
  esa misma ventana y no se abre otra. Finanzas recibe un aviso con lo que llegó (y los PDF bancarios no
  reconocidos) y, por cada estado, otro con su resultado: enviado, ya estaba, no guardado, etc.

Privacidad: en logs, avisos, cola y salida solo aparecen banco, tipo, mes y nombres de archivo
generados aquí; nunca números de tarjeta o cuenta, terminaciones, nombres ni direcciones.

Uso (también como: python3 server.py estados …):
  python3 estados.py                       archiva los estados de Documentos/Bancarios y envía los pendientes
  python3 estados.py --sin-enviar          lo mismo, pero los deja en la cola sin enviarlos
  python3 estados.py importar CARPETA…     COPIA (no mueve) a la carpeta de estados los que reconozca
  python3 estados.py importar … --enviar   … y los pone en la cola para Finanzas
  python3 estados.py enviar ARCHIVO…       (re)envía estados ya archivados (no pisa los que Finanzas ya tiene)
  python3 estados.py probar CARPETA…       solo detecta; compara con la carpeta y el nombre actuales
  python3 estados.py ver                   muestra la cola de envíos

Variables de entorno:
  AIRDROP_ESTADOS        0 para no archivar ni enviar estados de cuenta
  AIRDROP_ESTADOS_DIR    carpeta de estados de cuenta (<AIRDROP_DIR>/Estados de cuenta)
  AIRDROP_FINANZAS_URL   finanzas-dashboard (http://127.0.0.1:3124); vacío o 0: no enviar.
                         Solo se acepta localhost: los PDFs nunca salen de esta máquina.
  AIRDROP_EXTRACTOR      carpeta de extractor-pdf-bancario (../Mega_Proyecto/extractor-pdf-bancario)
  AIRDROP_FINANZAS_ABRIR   0 para no abrir la página de Finanzas al llegar un estado (también
                           se omite con AIRDROP_NOTIFY=0, p. ej. en instancias de prueba)
  AIRDROP_FINANZAS_PAGINA  la página que se abre (http://localhost:3124/)

Sin dependencias: solo la librería estándar (más pdftotext y el entorno del extractor).
"""
from __future__ import annotations

import datetime as dt
import fcntl
import hashlib
import html
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Iterator

ROOT = Path(__file__).resolve().parent
DEST = Path(os.environ.get("AIRDROP_DIR", "~/Downloads/AirDrop")).expanduser()
ENABLED = os.environ.get("AIRDROP_ESTADOS", "1") != "0"
ARCHIVE = Path(os.environ.get("AIRDROP_ESTADOS_DIR") or DEST / "Estados de cuenta").expanduser()
INBOX = DEST / "Documentos" / "Bancarios"  # donde el organizador deja lo bancario que no reconoce
EXTRACTOR = Path(os.environ.get("AIRDROP_EXTRACTOR")
                 or ROOT.parent / "Mega_Proyecto" / "extractor-pdf-bancario").expanduser()
FINANZAS_URL = os.environ.get("AIRDROP_FINANZAS_URL", "http://127.0.0.1:3124").strip().rstrip("/")
# Página que se abre al llegar un estado nuevo (si no hay una abierta en este equipo). Con
# "localhost", como la usas, conserva tu tema y modo debug (se guardan por dirección).
FINANZAS_PAGINA = (os.environ.get("AIRDROP_FINANZAS_PAGINA")
                   or f"http://localhost:{urllib.parse.urlsplit(FINANZAS_URL).port or 3124}/")
OPEN_PAGE = os.environ.get("AIRDROP_FINANZAS_ABRIR", "1") != "0"
# s: una ventana recién abierta tarda en conectarse a Finanzas y aún no cuenta como abierta; durante
# este tiempo no se abre otra (al conectarse recibe también lo que llegó mientras tanto).
REOPEN_AFTER = 20
# Navegadores que abren una ventana nueva (no una pestaña escondida en otra ventana) con --new-window.
NEW_WINDOW_BROWSERS = re.compile(r"brave|chrom|google-chrome|microsoft-edge|vivaldi|opera|firefox|librewolf", re.I)
CONF_DIR = Path(os.environ.get("XDG_CONFIG_HOME", "~/.config")).expanduser() / "airdrop-web"
QUEUE_FILE = CONF_DIR / "estados-cola.json"
QUEUE_LOCK = CONF_DIR / "estados-cola.lock"  # lecturas/escrituras de la cola (breve)
SEND_LOCK = CONF_DIR / "estados-envio.lock"  # un solo envío a la vez, entre el servicio y la terminal

LOOPBACK = {"127.0.0.1", "localhost", "::1"}
EXTRACT_TIMEOUT = 60       # el extractor tarda 0.3 s (3 s si necesita OCR)
CHECK_TIMEOUT = 20         # GET de lo que Finanzas ya tiene guardado
SEND_TIMEOUT = 11 * 60     # Finanzas corta su propia extracción a los 10 min
RETRY_EVERY = 5 * 60       # revisar la cola de pendientes
MAX_SERVER_ERRORS = 5      # errores 5xx seguidos antes de dejar de insistir

BANKS = {"NU": "Nu", "BBVA": "BBVA", "BANAMEX": "Banamex"}  # carpeta → como lo escribe el extractor
BANK_KEYS = {v: k for k, v in BANKS.items()}
TYPES = {"tarjeta_credito": "CREDITO", "cuenta_debito": "DEBITO"}
TYPE_WORD = {"CREDITO": "crédito", "DEBITO": "débito"}
MONTHS = ("Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio", "Julio", "Agosto",
          "Septiembre", "Octubre", "Noviembre", "Diciembre")
MONTHS_SHORT = ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic")

# Marcas del emisor, sobre el texto normalizado (minúsculas, sin acentos, espacios simples).
# Un "." en lugar de la vocal acentuada tolera la fuente rota de Banamex ("cr©dito", "m¥nimo").
CREDIT_MARKS = (r"fecha de corte", r"pago m.nimo")
PRODUCTS: dict[tuple[str, str], tuple[str, ...]] = {
    ("NU", "CREDITO"): (r"producto: ?tarjeta de cr.dito nu\b",),
    ("NU", "DEBITO"): (r"cuenta nu:", r"nubank, ?s\. ?a\.", r"saldo inicial"),
    ("BBVA", "CREDITO"): (r"tarjeta azul bbva",),
    # Los Banamex con fuente rota (ene, mar, may, jul, sep) no traen "JOY BANAMEX" como texto.
    ("BANAMEX", "CREDITO"): (r"joy banamex|tarjetas banamex,? s\. ?a\.|grupo financiero banamex",),
}

STATE_WORDS = {
    "pendiente": "pendiente",
    "enviado": "enviado a Finanzas",
    "ya_estaba": "ya estaba en Finanzas",
    "no_guardado": "Finanzas no lo guardó",
    "error": "no se pudo enviar",
}

OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # nunca por un proxy


def log(msg: str) -> None:
    sys.stderr.write(msg + "\n")
    sys.stderr.flush()


def pretty(path: Path) -> str:
    home = str(Path.home())
    return "~" + str(path)[len(home):] if str(path).startswith(home) else str(path)


def show(path: Path) -> str:
    """Ruta corta para logs y salida: 'Estados de cuenta/NU/CREDITO/2026/11_Noviembre_2026_NU.pdf'."""
    for base in (DEST, ARCHIVE.parent):
        try:
            return str(path.relative_to(base))
        except ValueError:
            continue
    return pretty(path)


def inside(path: Path, folder: Path) -> bool:
    try:
        path.resolve().relative_to(folder.resolve())
        return True
    except (ValueError, OSError):
        return False


# ------------------------------------------------------------------- detectar

@dataclass(frozen=True)
class Estado:
    banco: str      # NU | BBVA | BANAMEX
    tipo: str       # CREDITO | DEBITO
    fecha: dt.date  # corte (crédito) o fin del periodo (débito)

    @property
    def folder(self) -> Path:
        return Path(self.banco, self.tipo, str(self.fecha.year))

    @property
    def filename(self) -> str:
        m = self.fecha.month
        return f"{m:02d}_{MONTHS[m - 1]}_{self.fecha.year}_{self.banco}.pdf"

    @property
    def label(self) -> str:
        return label(self.banco, self.tipo, self.fecha.year, self.fecha.month)


def label(banco: str, tipo: str, year: int, month: int) -> str:
    """'NU crédito · nov 2026'"""
    return f"{banco} {TYPE_WORD.get(tipo, tipo.lower())} · {MONTHS_SHORT[month - 1]} {year}"


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.lower())
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", text)


def pdf_text(path: Path) -> str:
    """Texto de las páginas 1 a 3 ("" si no se puede leer). BBVA empieza con una de publicidad."""
    if not shutil.which("pdftotext"):
        return ""
    try:
        out = subprocess.run(["pdftotext", "-layout", "-l", "3", "-enc", "UTF-8", "-q", str(path), "-"],
                             capture_output=True, timeout=15, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return ""
    return _norm(out.stdout.decode("utf-8", "ignore"))


def marks_match(text: str, banco: str, tipo: str) -> bool:
    """¿Trae el texto (ya normalizado) las marcas del emisor de ese producto?"""
    patterns = PRODUCTS.get((banco, tipo))
    if not patterns or not all(re.search(p, text) for p in patterns):
        return False
    credit = all(re.search(p, text) for p in CREDIT_MARKS)
    return credit if tipo == "CREDITO" else not credit


def maybe_statement(text: str) -> bool:
    """Filtro barato (pdftotext) antes de correr el extractor."""
    return any(marks_match(text, banco, tipo) for banco, tipo in PRODUCTS)


def analyze(path: Path) -> dict | None:
    """JSON del extractor (estado_cuenta.py) o None. Se queda en memoria: nunca se registra."""
    python, script = EXTRACTOR / ".venv" / "bin" / "python", EXTRACTOR / "estado_cuenta.py"
    if not python.exists() or not script.exists():
        return None
    try:
        out = subprocess.run([str(python), str(script), str(path)], cwd=EXTRACTOR, capture_output=True,
                             timeout=EXTRACT_TIMEOUT, stdin=subprocess.DEVNULL)
        data = json.loads(out.stdout) if out.returncode == 0 else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return data if isinstance(data, dict) else None


def _iso(value: object) -> dt.date | None:
    if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        try:
            return dt.date.fromisoformat(value)
        except ValueError:
            return None
    return None


def detect_full(path: Path) -> tuple[Estado, dict] | None:
    """(Estado, JSON del extractor) si el PDF es un estado de cuenta reconocido con seguridad."""
    text = pdf_text(path)
    if not text or not maybe_statement(text):
        return None
    analysis = analyze(path)
    if not analysis:
        return None
    banco, tipo = BANK_KEYS.get(analysis.get("banco")), TYPES.get(analysis.get("tipo"))
    if not banco or not tipo or not marks_match(text, banco, tipo):
        return None  # el extractor y el emisor no coinciden: no adivinar
    periodo = analysis.get("periodo") if isinstance(analysis.get("periodo"), dict) else {}
    fecha = (_iso(analysis.get("fecha_corte")) if tipo == "CREDITO"
             else _iso(periodo.get("fin")) or _iso(analysis.get("fecha_corte")))
    if not fecha or not dt.date(2000, 1, 1) <= fecha <= dt.date.today() + dt.timedelta(days=62):
        return None
    return Estado(banco, tipo, fecha), analysis


def detect(path: Path) -> Estado | None:
    found = detect_full(path)
    return found[0] if found else None


def _slug(text: str) -> str:
    text = unicodedata.normalize("NFD", text.upper())
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-")[:80]


def dashboard_id(analysis: dict) -> str | None:
    """El id con el que Finanzas guarda ese estado (idParaGuardar / idDebito del dashboard)."""
    banco, corte = analysis.get("banco"), _iso(analysis.get("fecha_corte"))
    if not isinstance(banco, str) or not banco or not corte:
        return None
    if analysis.get("tipo") == "cuenta_debito":
        term = analysis.get("cuenta_terminacion")
        term = term if isinstance(term, str) and re.fullmatch(r"\d{4}", term) else "cuenta"
        return _slug(f"debito-{banco}-{term}-{corte.isoformat()}")
    term = analysis.get("tarjeta_terminacion")
    if analysis.get("tipo") != "tarjeta_credito" or not (isinstance(term, str) and re.fullmatch(r"\d{4}", term)):
        return None
    return _slug(f"{banco}-{term}-{corte.isoformat()}")


# ------------------------------------------------------------------- archivar

def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _link_new(source: Path, target: Path) -> bool:
    """Crea target con el contenido de source sin pisar nada; False si target ya existe."""
    try:
        os.link(source, target)  # atómico
        return True
    except FileExistsError:
        return False
    except OSError:  # sistema de archivos sin hardlinks: copia con creación exclusiva
        try:
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        except FileExistsError:
            return False
        with os.fdopen(fd, "wb") as out, open(source, "rb") as src:
            shutil.copyfileobj(src, out)
        return True


def store(src: Path, estado: Estado, *, move: bool) -> tuple[Path, bool]:
    """Pone src en <ARCHIVE>/BANCO/TIPO/AÑO/MM_Mes_AAAA_BANCO.pdf. Devuelve (ruta, nuevo).

    Si ya hay un archivo con ese nombre (o 'nombre (2)', 'nombre (3)'…) y el mismo contenido,
    no se duplica; con contenido distinto se agrega ' (2)'. move=False nunca toca src.
    """
    folder = ARCHIVE / estado.folder
    folder.mkdir(parents=True, exist_ok=True)
    size, digest = src.stat().st_size, _sha256(src)
    stem, ext = os.path.splitext(estado.filename)
    variant = re.compile(re.escape(stem) + r"(?: \(\d+\))?" + re.escape(ext))

    def same(p: Path) -> bool:
        try:
            return p.is_file() and p.stat().st_size == size and _sha256(p) == digest
        except OSError:
            return False

    def done(path: Path, new: bool) -> tuple[Path, bool]:
        if move:
            src.unlink(missing_ok=True)
        return path, new

    for p in sorted(folder.iterdir()):
        if variant.fullmatch(p.name) and same(p):
            return done(p, False)

    staging = None
    source = src
    if not move or src.stat().st_dev != folder.stat().st_dev:
        staging = folder / f".{secrets.token_hex(6)}.part"
        shutil.copy2(src, staging)
        source = staging
    try:
        for i in range(1, 1000):
            target = folder / (estado.filename if i == 1 else f"{stem} ({i}){ext}")
            if _link_new(source, target):
                return done(target, True)
            if same(target):  # otro envío idéntico llegó al mismo tiempo
                return done(target, False)
        raise OSError("demasiados archivos con el mismo nombre")
    finally:
        if staging:
            staging.unlink(missing_ok=True)


def archive_incoming(tmp: Path, name: str) -> Path | None:
    """Gancho de server.Incoming.finish: si el archivo recibido es un estado de cuenta, lo archiva.

    Devuelve la ruta final (tmp ya se consumió) o None (tmp queda intacto y sigue el camino normal).
    Nunca lanza: un error aquí no debe impedir recibir el archivo.
    """
    if not ENABLED or os.path.splitext(name)[1].lower() != ".pdf":
        return None
    try:
        estado = detect(tmp)
        if not estado:
            return None
        path, new = store(tmp, estado, move=True)
    except Exception as e:  # noqa: BLE001
        log(f"estados   no se pudo archivar ({type(e).__name__}); sigue el camino normal")
        return None
    log(f"estados   {estado.label} → {show(path)}" + ("" if new else "  (ya estaba archivado)"))
    return path


def from_archive_path(path: Path) -> Estado | None:
    """Banco/tipo/mes de un archivo que ya está en la carpeta de estados (por su ruta)."""
    try:
        parts = path.resolve().relative_to(ARCHIVE.resolve()).parts
    except (ValueError, OSError):
        return None
    m = re.fullmatch(r"(\d{2})_[A-Za-z]+_(\d{4})_([A-Z]+)(?: \(\d+\))?\.pdf", parts[-1])
    if len(parts) != 4 or not m or parts[0] not in BANKS or parts[1] not in TYPE_WORD:
        return None
    month, year = int(m.group(1)), int(m.group(2))
    if m.group(3) != parts[0] or parts[2] != str(year) or not 1 <= month <= 12:
        return None
    return Estado(parts[0], parts[1], dt.date(year, month, 1))


# ------------------------------------------------------------------ la cola

@contextmanager
def _flock(path: Path, *, wait: bool = True, on_wait: Callable[[], None] | None = None) -> Iterator[bool]:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            got = True
        except BlockingIOError:
            got = False
            if wait:
                if on_wait:
                    on_wait()
                fcntl.flock(fd, fcntl.LOCK_EX)
                got = True
        yield got
    finally:
        os.close(fd)  # suelta el candado


def _load() -> dict[str, dict]:
    try:
        data = json.loads(QUEUE_FILE.read_text())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        log("estados   la cola estaba dañada; se guarda aparte y se empieza de nuevo")
        try:
            QUEUE_FILE.replace(QUEUE_FILE.with_name(QUEUE_FILE.name + ".dañada"))
        except OSError:
            pass
        return {}
    items = data.get("estados") if isinstance(data, dict) else None
    return {k: v for k, v in items.items() if isinstance(v, dict)} if isinstance(items, dict) else {}


def _save(items: dict[str, dict]) -> None:
    CONF_DIR.mkdir(parents=True, exist_ok=True)
    tmp = QUEUE_FILE.with_name(f".{QUEUE_FILE.name}.{secrets.token_hex(4)}.tmp")
    tmp.write_text(json.dumps({"version": 1, "estados": items}, ensure_ascii=False, indent=1) + "\n")
    tmp.chmod(0o600)
    os.replace(tmp, QUEUE_FILE)


@contextmanager
def _queue() -> Iterator[dict[str, dict]]:
    """La cola, con candado; se guarda al salir del bloque (si no hubo excepción)."""
    with _flock(QUEUE_LOCK):
        items = _load()
        yield items
        _save(items)


def _now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def entry_label(e: dict) -> str:
    try:
        year, month = (int(x) for x in str(e.get("mes", "")).split("-"))
        return label(str(e.get("banco")), str(e.get("tipo")), year, month)
    except ValueError:
        return f"{e.get('banco')} {e.get('tipo')}"


def enqueue(path: Path, estado: Estado, *, again: bool = False, llegada: str | None = None) -> str:
    """Pone un estado archivado en la cola de envío. again=True lo vuelve a poner aunque ya se haya
    procesado (de todos modos no se envía si Finanzas ya lo tiene). llegada: id de la llegada que lo
    trajo (la vista de llegada de Finanzas recibe su resultado). Devuelve su clave (sha256)."""
    key = _sha256(path)
    with _queue() as items:
        old = items.get(key)
        if old and not again:
            if old.get("ruta") != str(path) and not Path(str(old.get("ruta"))).exists():
                old["ruta"] = str(path)  # se movió o renombró dentro de la carpeta
            return key
        items[key] = {
            "ruta": str(path), "banco": estado.banco, "tipo": estado.tipo,
            "mes": f"{estado.fecha.year}-{estado.fecha.month:02d}",
            "estado": "pendiente", "intentos": 0, "errores": 0, "siguiente": 0, "nota": "",
            "creado": (old or {}).get("creado") or _now(), "cambio": _now(),
            **({"llegada": llegada} if llegada else {}),
        }
    return key


def queue_items() -> dict[str, dict]:
    with _queue() as items:
        return {k: dict(v) for k, v in items.items()}


def has_pending() -> bool:
    return any(e.get("estado") == "pendiente" and inside(Path(str(e.get("ruta"))), ARCHIVE)
               for e in queue_items().values())


# ----------------------------------------------------------------- Finanzas

def finanzas_url() -> str | None:
    """URL de Finanzas, o None si el envío está desactivado o no apunta a esta máquina."""
    if not ENABLED or FINANZAS_URL in ("", "0"):
        return None
    url = urllib.parse.urlsplit(FINANZAS_URL)
    if url.scheme != "http" or url.hostname not in LOOPBACK:
        return None
    return FINANZAS_URL


def _saved_ids(url: str) -> set[str]:
    """Ids de los estados que Finanzas ya tiene (crédito y débito)."""
    ids: set[str] = set()
    for route in ("/api/estados/guardados", "/api/debito"):
        with OPENER.open(url + route, timeout=CHECK_TIMEOUT) as resp:
            data = json.load(resp)
        lista = data.get("estados") if isinstance(data, dict) else None
        if not isinstance(lista, list):
            raise ValueError("respuesta inesperada")
        ids |= {e["id"] for e in lista if isinstance(e, dict) and isinstance(e.get("id"), str)}
    return ids


def _post(url: str, path: Path, lote: tuple[int, int] = (1, 1), llegada: str | None = None) -> dict:
    """POST /api/estados. X-Origen y X-Lote ("2/3") le dicen a la página abierta que llega del
    iPhone y cuántos faltan; ella se actualiza sola. X-Llegada: la llegada que lo trajo."""
    boundary = "airdrop-" + secrets.token_hex(12)
    name = re.sub(r'["\r\n\\]', "", path.name)
    head = (f'--{boundary}\r\nContent-Disposition: form-data; name="archivo"; filename="{name}"\r\n'
            "Content-Type: application/pdf\r\n\r\n").encode()
    body = head + path.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
    headers = {"Content-Type": f"multipart/form-data; boundary={boundary}",
               "X-Origen": "airdrop", "X-Lote": f"{lote[0]}/{lote[1]}"}
    if llegada and re.fullmatch(r"\d{10,16}", llegada):
        headers["X-Llegada"] = llegada
    req = urllib.request.Request(url + "/api/estados", data=body, method="POST", headers=headers)
    with OPENER.open(req, timeout=SEND_TIMEOUT) as resp:
        data = json.load(resp)  # trae el texto completo del estado: nunca se registra
    if not isinstance(data, dict):
        raise ValueError("respuesta inesperada")
    return data


def _why(e: BaseException) -> str:
    if isinstance(e, urllib.error.HTTPError):
        return f"Finanzas respondió {e.code}"
    reason = getattr(e, "reason", e)
    if isinstance(reason, ConnectionRefusedError):
        return "Finanzas no está corriendo"
    if isinstance(reason, TimeoutError):
        return "Finanzas tardó demasiado"
    return "Finanzas no responde"


def _http_error_text(e: urllib.error.HTTPError) -> str:
    try:
        data = json.loads(e.read(64 << 10) or b"{}")
        text = data.get("error") if isinstance(data, dict) else None
    except (OSError, ValueError):
        text = None
    return str(text)[:200] if text else f"Finanzas respondió {e.code}"


def _aviso(url: str, payload: dict) -> bool:
    """POST /api/estados/avisos (JSON) para la vista de llegada. Best effort: si Finanzas no
    responde, no pasa nada. Nunca se registra la respuesta."""
    req = urllib.request.Request(url + "/api/estados/avisos", method="POST",
                                 data=json.dumps(payload, ensure_ascii=False).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with OPENER.open(req, timeout=CHECK_TIMEOUT) as resp:
            resp.read(4096)
        return True
    except urllib.error.HTTPError as e:
        e.close()
        return False
    except (urllib.error.URLError, OSError, ValueError):
        return False


def _aviso_resultado(url: str, entry: dict) -> None:
    """Resultado de un estado de una llegada (solo si la entrada vino de una llegada)."""
    llegada = entry.get("llegada")
    if not (isinstance(llegada, str) and re.fullmatch(r"\d{10,16}", llegada)):
        return
    _aviso(url, {"tipo": "resultado", "llegada": llegada,
                 "nombre": Path(str(entry.get("ruta"))).name[:200], "etiqueta": entry_label(entry)[:80],
                 "estado": entry.get("estado"), "nota": str(entry.get("nota") or "")[:200]})


def _send(url: str, entry: dict, lote: tuple[int, int] = (1, 1)) -> tuple[str, str]:
    """Envía un estado a Finanzas. Devuelve (resultado, nota):
    enviado | ya_estaba | no_guardado | error (definitivos), caido | fallo (se reintenta)."""
    path = Path(str(entry.get("ruta")))
    if not path.is_file():
        return "error", "el PDF ya no está en la carpeta de estados de cuenta"
    if not (EXTRACTOR / ".venv" / "bin" / "python").exists():
        return "caido", "falta el extractor"  # p. ej. a media reinstalación: se reintenta
    found = detect_full(path)
    if not found:  # ya se había reconocido al archivarlo: probablemente algo pasajero (cuenta como fallo)
        return "fallo", "el extractor no pudo leerlo"
    ident = dashboard_id(found[1])  # se calcula aquí y no se guarda (lleva la terminación)
    try:
        saved = _saved_ids(url)
    except urllib.error.HTTPError as e:
        e.close()
        return "fallo", _why(e)
    except (urllib.error.URLError, OSError, ValueError) as e:
        return "caido", _why(e)
    if ident and ident in saved:
        return "ya_estaba", ""
    try:
        data = _post(url, path, lote, entry.get("llegada"))
    except urllib.error.HTTPError as e:
        try:
            return ("fallo", _why(e)) if e.code >= 500 else ("no_guardado", _http_error_text(e))
        finally:
            e.close()
    except (urllib.error.URLError, OSError) as e:  # incluye el tiempo agotado
        return "caido", _why(e)
    except ValueError:
        return "fallo", "Finanzas dio una respuesta inesperada"
    results = data.get("resultados")
    first = results[0] if isinstance(results, list) and results and isinstance(results[0], dict) else {}
    if first.get("guardado"):
        return "enviado", ""
    why = first.get("noGuardado") or first.get("error") or data.get("error") or "Finanzas no lo guardó"
    return "no_guardado", str(why)[:200]


def drain(*, force: bool, wait: bool, on_send: Callable[[dict], None] | None = None,
          on_wait: Callable[[], None] | None = None) -> list[dict]:
    """Envía los pendientes, uno por uno. force: sin esperar el reintento programado.
    Devuelve las entradas que se procesaron (con 'clave' y su estado nuevo)."""
    url = finanzas_url()
    done: list[dict] = []
    if not url:
        return done
    with _flock(SEND_LOCK, wait=wait, on_wait=on_wait) as got:
        if not got:
            return done  # otro proceso está enviando; él se encarga
        tried: set[str] = set()
        while True:
            now = time.time()
            with _queue() as items:
                # Del más viejo al más nuevo (por llegada y luego por mes de corte).
                due = sorted((str(e.get("creado")), str(e.get("mes")), k) for k, e in items.items()
                             if e.get("estado") == "pendiente" and k not in tried
                             and inside(Path(str(e.get("ruta"))), ARCHIVE)
                             and (force or float(e.get("siguiente") or 0) <= now))
                key = due[0][2] if due else None
                entry = dict(items[key]) if key else {}
            if not key:
                break
            tried.add(key)
            if on_send:
                on_send(entry)
            outcome, note = _send(url, entry, (len(done) + 1, len(done) + len(due)))
            with _queue() as items:
                e = items.get(key)
                if e is None:
                    continue
                e["intentos"] = int(e.get("intentos") or 0) + 1
                e["nota"], e["cambio"] = note, _now()
                if outcome in ("caido", "fallo"):
                    e["errores"] = int(e.get("errores") or 0) + (outcome == "fallo")
                    if e["errores"] >= MAX_SERVER_ERRORS:
                        e["estado"] = "error"
                    else:
                        e["siguiente"] = time.time() + min(3600, RETRY_EVERY * 2 ** min(e["intentos"] - 1, 4))
                else:
                    e["estado"] = outcome
                result = dict(e, clave=key)
            log(f"finanzas  {entry_label(result)} → {STATE_WORDS[result['estado']]}"
                + (f" ({note})" if note else ""))
            _aviso_resultado(url, result)  # la vista de llegada muestra si se actualizó o no
            done.append(result)
            if outcome == "caido":
                break  # Finanzas no está: no tiene caso intentar los demás ahora
    return done


# ------------------------------------------------------------------- avisos

def notify(env_fn: Callable[[], dict | None] | None, entries: list[dict]) -> None:
    """Aviso de GNOME: 'Estado de cuenta NU crédito · nov 2026 → enviado a Finanzas'."""
    if not entries or env_fn is None or not shutil.which("notify-send"):
        return
    env = env_fn()
    if not env:
        return
    if len(entries) == 1:
        e = entries[0]
        title = f"Estado de cuenta {entry_label(e)} → {STATE_WORDS.get(e['estado'], e['estado'])}"
        body = e.get("nota") or ""
        if e["estado"] == "pendiente":
            body = (body + ". " if body else "") + "Se reintentará solo."
    else:
        title = f"{len(entries)} estados de cuenta"
        body = "\n".join(f"{entry_label(e)} → {STATE_WORDS.get(e['estado'], e['estado'])}" for e in entries)
    try:
        subprocess.run(["notify-send", "--app-name=AirDrop Web", "--icon=x-office-document",
                        title, html.escape(body, quote=False)],
                       env=env, capture_output=True, timeout=5, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        pass


# ------------------------------------------------- ganchos para server.py

def after_arrival(paths: list[Path], env_fn: Callable[[], dict | None] | None = None) -> None:
    """Gancho de server.on_arrival (una vez por tanda): encola los estados que llegaron y envía
    los pendientes en un hilo aparte. El iPhone nunca espera a Finanzas."""
    if not ENABLED or not finanzas_url():
        return
    pdfs = [p for p in paths if p.suffix.lower() == ".pdf"]  # archivados y no reconocidos (INBOX)
    threading.Thread(target=_after_arrival, args=(pdfs, env_fn), name="estados", daemon=True).start()


_opened_at: float | None = None
_open_lock = threading.Lock()


def _pages(url: str) -> dict | None:
    """GET /api/estados/paginas: {"total", "locales", "llegada"} (None: Finanzas no responde)."""
    try:
        with OPENER.open(url + "/api/estados/paginas", timeout=CHECK_TIMEOUT) as resp:
            data = json.load(resp)
    except urllib.error.HTTPError as e:  # p. ej. un Finanzas sin esta ruta: mejor no abrir
        e.close()
        return None
    except (urllib.error.URLError, OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def page_url(llegada: str | None = None) -> str:
    """FINANZAS_PAGINA con ?llegada=<id> (respeta la query y el #ancla que ya traiga)."""
    if not llegada:
        return FINANZAS_PAGINA
    u = urllib.parse.urlsplit(FINANZAS_PAGINA)
    query = [(k, v) for k, v in urllib.parse.parse_qsl(u.query, keep_blank_values=True) if k != "llegada"]
    query.append(("llegada", llegada))
    return urllib.parse.urlunsplit((u.scheme, u.netloc, u.path or "/", urllib.parse.urlencode(query), u.fragment))


def _desktop_exec(desktop: str, env: dict) -> str | None:
    """Ejecutable del archivo .desktop (p. ej. brave-browser.desktop → brave), o None."""
    if not re.fullmatch(r"[\w.+-]+\.desktop", desktop):
        return None
    dirs = [env.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")]
    dirs += (env.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":")
    for d in dirs:
        try:
            text = (Path(d) / "applications" / desktop).read_text(errors="ignore")
        except OSError:
            continue
        entry = re.search(r"^\[Desktop Entry\](.*?)(?=^\[|\Z)", text, re.M | re.S)
        exe = re.search(r"^Exec=(\S+)", entry.group(1) if entry else text, re.M)
        if exe:
            return shutil.which(exe.group(1), path=env.get("PATH")) or None
    return None


def _browser_cmd(url: str, env: dict) -> list[str]:
    """Abre url en una VENTANA nueva del navegador predeterminado (Brave, Chrome, Chromium, Edge,
    Vivaldi, Opera o Firefox: --new-window). Con otro navegador, xdg-open (como antes)."""
    try:
        desktop = subprocess.run(["xdg-settings", "get", "default-web-browser"], env=env, capture_output=True,
                                 text=True, timeout=5, stdin=subprocess.DEVNULL).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        desktop = ""
    exe = _desktop_exec(desktop, env)
    if exe and NEW_WINDOW_BROWSERS.search(Path(exe).name):
        return [exe, "--new-window", url]
    return ["xdg-open", url]


def _xdg_open(url: str, env: dict) -> bool:
    """Abre la página en una ventana nueva del navegador predeterminado. True si se lanzó."""
    cmd = _browser_cmd(url, env)
    if os.environ.get("INVOCATION_ID") and shutil.which("systemd-run"):
        # Bajo systemd el navegador quedaría dentro del servicio: va en su propio scope.
        cmd = ["systemd-run", "--user", "--scope", "--collect", "--quiet", "--"] + cmd
    try:
        proc = subprocess.Popen(cmd, env=env, start_new_session=True, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return proc.wait(timeout=10) == 0
    except subprocess.TimeoutExpired:
        return True
    except OSError:
        return False


def open_page(env_fn: Callable[[], dict | None] | None,
              opener: Callable[[str, dict], bool] | None = None, *, llegada: str | None = None) -> bool:
    """Abre la vista de llegada de Finanzas (/?llegada=<id>) en una ventana nueva. True si la abrió.

    Una sola ventana: si Finanzas ya está abierto en este equipo, esa página recibe la llegada en vivo
    y no se abre otra. Tampoco abre si Finanzas no responde o si se abrió una hace menos de
    REOPEN_AFTER s (aún se está conectando)."""
    global _opened_at
    url = finanzas_url()
    if not OPEN_PAGE or not url or env_fn is None:
        return False
    with _open_lock:
        if _opened_at is not None and time.monotonic() - _opened_at < REOPEN_AFTER:
            return False
        pages = _pages(url)
        if pages is None:
            return False  # Finanzas no responde: no abrir una página muerta
        if pages.get("locales"):
            log("finanzas  ya hay una ventana abierta: se actualiza ahí")
            return False
        target = page_url(llegada)
        env = env_fn()
        if not env or not (opener or _xdg_open)(target, env):
            return False
        _opened_at = time.monotonic()
    log(f"finanzas  página abierta en el navegador ({target})")
    return True


def _already(e: dict) -> dict:
    """Un archivo idéntico a uno ya enviado: el aviso dice 'ya estaba', no 'enviado' otra vez."""
    return dict(e, estado="ya_estaba", nota="") if e.get("estado") == "enviado" else e


def _after_arrival(paths: list[Path], env_fn: Callable[[], dict | None] | None) -> None:
    """Una tanda: encola los estados reconocidos (aunque ya se hubieran enviado: Finanzas dice si
    ya los tenía), avisa a Finanzas qué llegó, los envía y, ya con todo cargado en Finanzas, abre
    la vista de llegada (si Finanzas no está ya abierto en este equipo)."""
    try:
        llegada: str | None = None
        found: dict[str, tuple[Path, Estado]] = {}
        for p in paths:
            if p.suffix.lower() != ".pdf" or not inside(p, ARCHIVE):
                continue
            estado = from_archive_path(p) or detect(p)
            if estado:
                found.setdefault(_sha256(p), (p, estado))  # el mismo archivo dos veces en la tanda
        unknown = [p.name[:200] for p in paths if p.suffix.lower() == ".pdf" and inside(p, INBOX)][:50]
        keys: list[str] = []
        if found:
            llegada = str(int(time.time() * 1000))
            keys = [enqueue(p, estado, again=True, llegada=llegada) for p, estado in found.values()]
            url = finanzas_url()
            if url:
                _aviso(url, {"tipo": "llegada", "llegada": llegada, "noReconocidos": unknown,
                             "items": [{"nombre": p.name[:200], "etiqueta": estado.label[:80]}
                                       for p, estado in list(found.values())[:50]]})
        elif not has_pending():
            return
        done = drain(force=True, wait=True)
        by_key = {e["clave"]: e for e in done}
        current = queue_items()
        # Ya se procesó: se abre la ventana con la información lista (resultado, saldos y avisos).
        # Solo por una llegada (nunca desde los reintentos) y si Finanzas terminó con al menos uno.
        if llegada and any(current.get(k, {}).get("estado") not in (None, "pendiente") for k in keys):
            open_page(env_fn, llegada=llegada)
        report = [by_key.get(k) or _already(dict(current.get(k, {}), clave=k)) for k in keys]
        report += [e for e in done if e["clave"] not in keys and e["estado"] != "pendiente"]
        notify(env_fn, [e for e in report if e.get("estado")])
    except Exception as e:  # noqa: BLE001
        log(f"estados   error al enviar a Finanzas: {type(e).__name__}")


def _retry_loop(env_fn: Callable[[], dict | None] | None) -> None:
    time.sleep(15)  # que el servidor termine de arrancar
    while True:
        try:
            done = drain(force=False, wait=False)
            notify(env_fn, [e for e in done if e["estado"] != "pendiente"])
        except Exception as e:  # noqa: BLE001
            log(f"estados   error al reintentar: {type(e).__name__}")
        time.sleep(RETRY_EVERY)


def start(env_fn: Callable[[], dict | None] | None = None) -> str:
    """Gancho de server.serve: arranca los reintentos. Devuelve la línea para el arranque."""
    if not ENABLED:
        return "Estados de cuenta: desactivado (AIRDROP_ESTADOS=0)"
    url = finanzas_url()
    if url:
        threading.Thread(target=_retry_loop, args=(env_fn,), name="estados-reintentos", daemon=True).start()
    elif FINANZAS_URL not in ("", "0"):
        log("estados   AIRDROP_FINANZAS_URL no apunta a esta máquina: no se enviará nada")
    warn = "" if (EXTRACTOR / ".venv" / "bin" / "python").exists() else \
        f" · ⚠ falta el extractor en {pretty(EXTRACTOR)} (no se reconocerán estados)"
    return f"Estados de cuenta: {pretty(ARCHIVE)} · Finanzas: {url or 'sin envío'}{warn}"


# --------------------------------------------------------------- terminal

def _pdfs(args: Iterable[str]) -> list[Path]:
    found: list[Path] = []
    for arg in args:
        p = Path(arg).expanduser()
        if p.is_dir():
            found += sorted(q for q in p.rglob("*") if q.suffix.lower() == ".pdf" and q.is_file()
                            and not q.is_symlink() and not any(s.startswith(".") for s in q.relative_to(p).parts))
        elif p.suffix.lower() == ".pdf" and p.is_file():
            found.append(p)
        else:
            print(f"  (se ignora {arg}: no es un PDF ni una carpeta)")
    return found


def _fold(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c)).upper()


def expected_from_path(path: Path) -> tuple[str, str, int, int] | None:
    """(banco, tipo, año, mes) según la carpeta y el nombre actuales, para la autoprueba.
    Entiende 2026/<Banco>/<TIPO>/<archivo> y <Banco>/<TIPO>/2026/<archivo>."""
    parts = [_fold(p) for p in path.parent.parts]
    if len(parts) >= 3 and re.fullmatch(r"\d{4}", parts[-1]):    # BANCO/TIPO/AÑO/archivo
        banco, tipo, year = parts[-3], parts[-2], int(parts[-1])
    elif len(parts) >= 3 and re.fullmatch(r"\d{4}", parts[-3]):  # AÑO/Banco/TIPO/archivo
        banco, tipo, year = parts[-2], parts[-1], int(parts[-3])
    else:
        return None
    stem = _fold(path.stem)
    in_name = re.search(r"(?<!\d)(20\d{2})(?!\d)", stem)
    if in_name and int(in_name.group(1)) != year:
        return None  # la carpeta y el nombre no dicen el mismo año: nada que comparar
    month = next((i + 1 for i, name in enumerate(MONTHS) if re.search(rf"(?<![A-Z]){_fold(name)}(?![A-Z])", stem)), None)
    if banco not in BANKS or tipo not in TYPE_WORD or not month:
        return None
    return banco, tipo, year, month


def _print_drain(results: list[dict]) -> None:
    for e in results:
        note = f"  ({e['nota']})" if e.get("nota") else ""
        print(f"  {STATE_WORDS.get(e['estado'], e['estado']):24} {entry_label(e)}{note}")


def _drain_verbose() -> list[dict]:
    if not finanzas_url():
        print("Envío a Finanzas desactivado (AIRDROP_FINANZAS_URL vacío, 0 o fuera de esta máquina).")
        return []
    print(f"Enviando pendientes a {FINANZAS_URL} (cada uno puede tardar unos minutos)…")
    results = drain(force=True, wait=True,
                    on_send=lambda e: print(f"  enviando {entry_label(e)}…", flush=True),
                    on_wait=lambda: print("  el servicio está enviando otro; esperando a que termine…", flush=True))
    _print_drain(results)
    if not results:
        print("  no había pendientes")
    return results


def cmd_default(send: bool) -> int:
    print(f"Revisando {pretty(INBOX)}…")
    moved = 0
    if INBOX.is_dir():
        for p in sorted(INBOX.iterdir()):
            if p.suffix.lower() != ".pdf" or not p.is_file() or p.is_symlink():
                continue
            estado = detect(p)
            if not estado:
                continue
            target, new = store(p, estado, move=True)  # llegó por AirDrop: se puede mover
            print(f"  {p.name}  →  {show(target)}" + ("" if new else "  (ya estaba archivado; se quitó el repetido)"))
            moved += 1
            if finanzas_url():
                enqueue(target, estado)
    print(f"  {moved} estado(s) de cuenta archivado(s)")
    if send:
        _drain_verbose()
    elif finanzas_url():
        print("Quedan en la cola; se enviarán con 'python3 server.py estados' o con el servicio.")
    return 0


def cmd_import(args: list[str], send: bool) -> int:
    paths = _pdfs(args)
    copied = same = skipped = 0
    for p in paths:
        estado = detect(p)
        if not estado:
            print(f"  no reconocido (se queda donde está): {pretty(p)}")
            skipped += 1
            continue
        target, new = store(p, estado, move=False)  # copia: el original no se toca
        print(f"  {pretty(p)}  →  {show(target)}" + ("" if new else "  (ya estaba)"))
        copied += new
        same += not new
        if send and finanzas_url():
            enqueue(target, estado)
    print(f"{copied} copiado(s), {same} ya estaban, {skipped} no reconocido(s). Los originales no se tocaron.")
    if send:
        _drain_verbose()
    return 0


def cmd_send(args: list[str]) -> int:
    if not finanzas_url():
        _drain_verbose()
        return 1
    for p in _pdfs(args):
        estado = from_archive_path(p) if inside(p, ARCHIVE) else None
        if not estado:
            print(f"  (se ignora {pretty(p)}: no está archivado en {pretty(ARCHIVE)})")
            continue
        enqueue(p, estado, again=True)
    _drain_verbose()
    return 0


def cmd_probe(args: list[str]) -> int:
    paths = _pdfs(args)
    ok = bad = unknown = 0
    for p in paths:
        estado = detect(p)
        expected = expected_from_path(p)
        got = (estado.banco, estado.tipo, estado.fecha.year, estado.fecha.month) if estado else None
        if expected is None:
            status = "  ·  "
            unknown += 1
        elif got == expected:
            status = " OK  "
            ok += 1
        else:
            status = "FALLA"
            bad += 1
        result = f"{estado.label}  →  {estado.folder / estado.filename}" if estado else "no reconocido"
        print(f"{status} {pretty(p)}\n        {result}")
    print(f"\n{ok} coinciden, {bad} no coinciden, {unknown} sin carpeta/nombre que comparar (de {len(paths)} PDFs)")
    return 1 if bad else 0


def cmd_show() -> int:
    items = queue_items()
    if not items:
        print("La cola de envíos a Finanzas está vacía.")
        return 0
    for e in sorted(items.values(), key=lambda e: str(e.get("creado"))):
        note = f"  ({e['nota']})" if e.get("nota") else ""
        print(f"  {e.get('estado', '?'):12} {entry_label(e):27} {show(Path(str(e.get('ruta'))))}{note}")
    return 0


def cli(args: list[str]) -> int:
    if not ENABLED:
        print("Estados de cuenta desactivados (AIRDROP_ESTADOS=0).")
        return 1
    send = "--sin-enviar" not in args
    rest = [a for a in args if a not in ("--sin-enviar", "--enviar")]
    cmd, rest = (rest[0], rest[1:]) if rest else ("", [])
    if cmd == "":
        return cmd_default(send)
    if cmd == "importar" and rest:
        return cmd_import(rest, "--enviar" in args)
    if cmd == "enviar" and rest:
        return cmd_send(rest)
    if cmd == "probar" and rest:
        return cmd_probe(rest)
    if cmd == "ver":
        return cmd_show()
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(cli(sys.argv[1:]))

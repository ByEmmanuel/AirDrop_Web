#!/usr/bin/env python3
"""AirDrop Web: recibe archivos del iPhone (o de cualquier navegador) en esta PC por la red local.

Uso:
  python3 server.py             inicia el servidor
  python3 server.py url         muestra las direcciones para abrir en el iPhone
  python3 server.py new-token   genera un token nuevo (los enlaces anteriores dejan de funcionar)
  python3 server.py organize    ordena en carpetas los archivos sueltos de la carpeta de recibidos
  python3 server.py estados     archiva los estados de cuenta de Documentos/Bancarios y reenvía a
                                Finanzas los pendientes (más opciones: python3 server.py estados ayuda)
  python3 server.py send RUTA…  deja archivos o carpetas (van en .zip) listos para el iPhone / iPad:
                                aparecen en la página, en "De la PC"

Variables de entorno:
  AIRDROP_PORT      puerto (8765)
  AIRDROP_HTTPS_PORT  puerto HTTPS para "Guardar en Fotos" (AIRDROP_PORT + 1; 0 lo desactiva)
  AIRDROP_DIR       carpeta donde se guardan los archivos (~/Downloads/AirDrop)
  AIRDROP_NOTIFY    0 para no mostrar el aviso "Ver / Ignorar" al recibir
  AIRDROP_ORGANIZE  0 para guardar todo junto, sin ordenar en carpetas (ver organizer.py)
  AIRDROP_OUTBOX    carpeta con lo que la PC le ofrece al iPhone / iPad
                    (<AIRDROP_DIR>/Para el iPhone y iPad)
  AIRDROP_ESTADOS, AIRDROP_ESTADOS_DIR, AIRDROP_FINANZAS_URL, AIRDROP_EXTRACTOR
                    estados de cuenta y su envío a finanzas-dashboard (ver estados.py)

Sin dependencias: solo la librería estándar de Python.
"""
from __future__ import annotations

import html
import json
import mimetypes
import os
import re
import secrets
import shutil
import socket
import socketserver
import ssl
import subprocess
import sys
import threading
import time
import urllib.parse
import zipfile
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import estados
import https_local
import organizer

ROOT = Path(__file__).resolve().parent
WEB = ROOT / "web"
PORT = int(os.environ.get("AIRDROP_PORT", "8765"))
HTTPS_PORT = int(os.environ.get("AIRDROP_HTTPS_PORT") or PORT + 1)
DEST = Path(os.environ.get("AIRDROP_DIR", "~/Downloads/AirDrop")).expanduser()
NOTIFY = os.environ.get("AIRDROP_NOTIFY", "1") != "0"
ORGANIZE = os.environ.get("AIRDROP_ORGANIZE", "1") != "0"
OUTBOX = Path(os.environ.get("AIRDROP_OUTBOX") or DEST / "Para el iPhone y iPad").expanduser()
CONF_DIR = Path(os.environ.get("XDG_CONFIG_HOME", "~/.config")).expanduser() / "airdrop-web"
TOKEN_FILE = CONF_DIR / "token"
HOST = socket.gethostname()
CHUNK = 1 << 20  # 1 MiB
TOKEN_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"  # sin 0/o ni 1/l para escribirlo fácil
FILE_FIELDS = {"file", "files", "archivo", "archivos"}
STATIC = {
    "": ("index.html", "text/html; charset=utf-8"),
    "app.css": ("app.css", "text/css; charset=utf-8"),
    "app.js": ("app.js", "text/javascript; charset=utf-8"),
    "icon.png": ("icon.png", "image/png"),
    "icon.svg": ("icon.svg", "image/svg+xml"),
}
TOKEN = ""
CA_CERT: Path | None = None  # certificado para el iPhone; None si no hay HTTPS


class BadUpload(Exception):
    """El cliente mandó algo que no se puede interpretar."""


# ---------------------------------------------------------------- utilidades

def load_token(regenerate: bool = False) -> str:
    if not regenerate:
        try:
            token = TOKEN_FILE.read_text().strip()
            if re.fullmatch(r"[a-z0-9]{4,64}", token):
                return token
        except FileNotFoundError:
            pass
    token = "".join(secrets.choice(TOKEN_ALPHABET) for _ in range(6))
    CONF_DIR.mkdir(parents=True, exist_ok=True)
    TOKEN_FILE.write_text(token + "\n")
    TOKEN_FILE.chmod(0o600)
    return token


def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return ""


def pretty(path: Path) -> str:
    home = str(Path.home())
    return "~" + str(path)[len(home):] if str(path).startswith(home) else str(path)


def rel(path: Path) -> str:
    """Ruta dentro de la carpeta de recibidos: 'Documentos/Bancarios/estado.pdf'."""
    try:
        return str(path.relative_to(DEST))
    except ValueError:
        return str(path)


def destination(path: Path, name: str) -> Path:
    """Carpeta donde va un archivo según el organizador."""
    return DEST / organizer.classify(path, name) if ORGANIZE else DEST


def clean_name(raw: str) -> str:
    """Deja solo el nombre del archivo (sin rutas ni caracteres de control)."""
    name = raw.replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(c if c.isprintable() else (" " if c.isspace() else "") for c in name)
    name = name.strip().lstrip(".").strip()
    stem, ext = os.path.splitext(name)
    if len(ext) > 16:
        stem, ext = name, ""
    stem = stem.encode()[: 200 - len(ext.encode())].decode("utf-8", "ignore").rstrip()
    return stem + ext if stem else ""


def guess_ext(head: bytes) -> str:
    """Extensión a partir de los primeros bytes, para archivos que llegan sin ella."""
    if head.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if head.startswith(b"%PDF"):
        return ".pdf"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return ".webp"
    if head.startswith(b"PK\x03\x04"):
        return ".zip"
    if head.startswith(b"ID3"):
        return ".mp3"
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand in (b"heic", b"heix", b"heim", b"heis", b"hevc", b"hevx", b"mif1", b"msf1"):
            return ".heic"
        if brand in (b"avif", b"avis"):
            return ".avif"
        if brand == b"qt  ":
            return ".mov"
        if brand in (b"M4A ", b"M4B "):
            return ".m4a"
        return ".mp4"
    for cut in range(4):  # ¿texto UTF-8? (el último carácter puede venir cortado)
        try:
            text = head[: len(head) - cut].decode("utf-8")
        except UnicodeDecodeError:
            continue
        if text and all(c.isprintable() or c.isspace() for c in text):
            return ".txt"
        break
    return ""


def place(tmp: Path, folder: Path, name: str) -> Path:
    """Mueve tmp a folder/name sin pisar nada: 'foto.jpg', 'foto (2).jpg', ..."""
    folder.mkdir(parents=True, exist_ok=True)
    stem, ext = os.path.splitext(name)
    for i in range(1, 100_000):
        target = folder / (name if i == 1 else f"{stem} ({i}){ext}")
        try:
            os.link(tmp, target)  # atómico: falla si ya existe
        except FileExistsError:
            continue
        except OSError:  # sistema de archivos sin hardlinks
            if target.exists():
                continue
            os.replace(tmp, target)
            return target
        tmp.unlink()
        return target
    raise OSError("demasiados archivos con el mismo nombre")


def lan_ips() -> list[str]:
    try:
        out = subprocess.run(["ip", "-j", "-4", "addr", "show", "up"],
                             capture_output=True, text=True, timeout=3).stdout
        ifaces = json.loads(out or "[]")
    except (OSError, ValueError, subprocess.SubprocessError):
        return []
    skip = ("lo", "docker", "br-", "veth", "virbr")
    return [a["local"] for i in ifaces if not i.get("ifname", "").startswith(skip)
            for a in i.get("addr_info", []) if a.get("family") == "inet"]


def avahi_active() -> bool:
    try:
        return subprocess.run(["systemctl", "is-active", "--quiet", "avahi-daemon"], timeout=3).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def session_env() -> dict[str, str]:
    """Entorno gráfico actual (el servicio puede arrancar antes que Sway)."""
    env = dict(os.environ)
    try:
        out = subprocess.run(["systemctl", "--user", "show-environment"],
                             capture_output=True, text=True, timeout=3).stdout
    except (OSError, subprocess.SubprocessError):
        return env
    for line in out.splitlines():
        key, _, value = line.partition("=")
        if key in {"WAYLAND_DISPLAY", "DISPLAY", "SWAYSOCK", "XDG_CURRENT_DESKTOP", "XDG_SESSION_TYPE"} and value:
            env[key] = value
    return env


# ------------------------------------------------- avisar y ver lo que llega

NOTIFY_SECONDS = 15  # el aviso "Ver / Ignorar" desaparece solo tras este tiempo


def log(msg: str) -> None:
    sys.stderr.write(msg + "\n")


def launch(cmd: list[str], env: dict[str, str], own_scope: bool = True) -> bool:
    """Lanza un programa del escritorio; True si funcionó (o si sigue abierto a los 5 s)."""
    if own_scope and os.environ.get("INVOCATION_ID") and shutil.which("systemd-run"):
        # Bajo systemd, la app abierta quedaría dentro del servicio y se cerraría al reiniciarlo:
        # se lanza en su propio scope, como cualquier app del escritorio.
        cmd = ["systemd-run", "--user", "--scope", "--collect", "--quiet", "--"] + cmd
    try:
        proc = subprocess.Popen(cmd, env=env, start_new_session=True, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return proc.wait(timeout=5) == 0
    except subprocess.TimeoutExpired:
        return True  # la app quedó abierta: todo bien
    except OSError:
        return False


def desktop_env() -> dict[str, str] | None:
    """Entorno de la sesión gráfica, o None si no hay nadie con sesión iniciada."""
    env = session_env()
    return env if env.get("WAYLAND_DISPLAY") or env.get("DISPLAY") else None


def open_path(target: Path) -> bool:
    env = desktop_env()
    return bool(env) and launch(["xdg-open", str(target)], env)


def reveal(path: Path) -> bool:
    """Abre la carpeta del archivo con él seleccionado."""
    env = desktop_env()
    if not env:
        return False
    if shutil.which("gdbus") and launch(
            ["gdbus", "call", "--session", "--dest", "org.freedesktop.FileManager1",
             "--object-path", "/org/freedesktop/FileManager1",
             "--method", "org.freedesktop.FileManager1.ShowItems", f"['{path.as_uri()}']", ""],
            env, own_scope=False):
        return True
    return launch(["xdg-open", str(path.parent)], env)


def label(folder: Path) -> str:
    return rel(folder) if folder != DEST else DEST.name


def view(paths: list[Path]) -> None:
    """"Ver": un archivo se abre en su app; varios, en UNA sola ventana de su carpeta.

    Nunca se le pasan varios archivos a Nautilus: abriría una pestaña por cada uno.
    """
    if len(paths) == 1:
        path = paths[0]
        if organizer.safe_to_open(path) and open_path(path):
            log(f"abierto   {rel(path)}")
        elif reveal(path):  # zip, script… (nunca se abren solos) o sin app para ese tipo
            log(f"mostrado  {rel(path)}")
        return
    folders = {p.parent for p in paths}
    folder = folders.pop() if len(folders) == 1 else Path(os.path.commonpath(paths))
    if open_path(folder):
        log(f"mostrada  {label(folder)}/  ({len(paths)} archivos)")


def summary(paths: list[Path], expected: int) -> tuple[str, str]:
    """Título y texto del aviso: los nombres si son pocos, cuántos por carpeta si son muchos."""
    n = len(paths)
    title = "Archivo recibido" if n == 1 else f"{n} archivos recibidos"
    if expected > n:
        title = f"{n} de {expected} archivos recibidos"
    if n == 1:
        text = f"{paths[0].name}\nen {label(paths[0].parent)}"
    elif n <= 3:
        text = "\n".join(f"{p.name} → {label(p.parent)}" for p in paths)
    else:
        per_folder = Counter(label(p.parent) for p in paths)
        text = "\n".join(f"{count} en {folder}" for folder, count in per_folder.most_common())
    return title, text


def banners_on(env: dict[str, str]) -> bool:
    """False si GNOME está en "No molestar"."""
    try:
        out = subprocess.run(["gsettings", "get", "org.gnome.desktop.notifications", "show-banners"],
                             env=env, capture_output=True, text=True, timeout=3).stdout
    except (OSError, subprocess.SubprocessError):
        return True
    return out.strip() != "false"


def close_notification(nid: str, env: dict[str, str]) -> None:
    try:
        subprocess.run(["gdbus", "call", "--session", "--dest", "org.freedesktop.Notifications",
                        "--object-path", "/org/freedesktop/Notifications",
                        "--method", "org.freedesktop.Notifications.CloseNotification", nid],
                       env=env, capture_output=True, timeout=3)
    except (OSError, subprocess.SubprocessError):
        pass


def ask(paths: list[Path], expected: int) -> None:
    """Aviso de GNOME con "Ver" e "Ignorar" que desaparece solo a los NOTIFY_SECONDS."""
    env = desktop_env()
    if not NOTIFY or not env or not shutil.which("notify-send"):
        return
    title, text = summary(paths, expected)
    # Crítico = el globo queda a la vista hasta que lo cerramos (si no, GNOME lo esconde a los ~4 s
    # y no respeta el tiempo pedido). En "No molestar" se respeta: va directo a la bandeja.
    urgency = "critical" if banners_on(env) else "normal"
    cmd = ["notify-send", "--app-name=AirDrop Web", "--icon=folder-download", f"--urgency={urgency}",
           f"--expire-time={NOTIFY_SECONDS * 1000}", "--print-id",
           "--action=default=Ver", "--action=ver=Ver", "--action=ignorar=Ignorar",
           title, html.escape(text, quote=False)]
    try:
        proc = subprocess.Popen(cmd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, text=True)
    except OSError:
        return
    nid = proc.stdout.readline().strip()  # --print-id: el id llega al instante
    try:
        choice = proc.communicate(timeout=NOTIFY_SECONDS)[0].strip()
    except subprocess.TimeoutExpired:
        proc.kill()
        choice = proc.communicate()[0].strip()
    if choice in ("default", "ver"):
        view(paths)
    elif nid.isdigit():
        close_notification(nid, env)  # Ignorar o sin respuesta: que tampoco quede en la bandeja


def on_arrival(paths: list[Path], expected: int) -> None:
    """Se llama una vez por tanda completa."""
    title, _ = summary(paths, expected)
    log(f"tanda     {title}")
    threading.Thread(target=ask, args=(paths, expected), daemon=True).start()
    try:  # estados de cuenta → Finanzas, en su propio hilo (nunca bloquea ni rompe la recepción)
        estados.after_arrival(paths, desktop_env if NOTIFY else None)
    except Exception as e:  # noqa: BLE001
        log(f"estados   error: {type(e).__name__}")


class Batch:
    def __init__(self) -> None:
        self.paths: list[Path] = []
        self.expected = 0     # cuántos archivos anunció el cliente (0: no lo dijo)
        self.active = 0       # envíos de esta tanda en curso
        self.done = False     # el cliente avisó que ya terminó
        self.last = time.monotonic()


class Arrivals:
    """Junta los archivos de un mismo envío y avisa UNA vez, cuando llegó todo.

    La web y el Atajo mandan un archivo por petición. Cada tanda se reconoce por la cabecera
    X-Batch (o, si no viene, por la IP del cliente) y puede anunciar cuántos archivos trae con
    X-Total. Se da por completa cuando no hay envíos en curso y además:
      - ya llegaron los X-Total anunciados, o
      - el cliente avisó que terminó (POST /TOKEN/done), o
      - pasaron QUIET s sin nada nuevo (PATIENCE s si anunció un total y faltan: quizá reintenta).
    """

    QUIET = 3.0
    PATIENCE = 30.0

    def __init__(self, handler):
        self.handler = handler
        self.cond = threading.Condition()
        self.batches: dict[str, Batch] = {}

    def start(self) -> None:
        threading.Thread(target=self._loop, name="arrivals", daemon=True).start()

    def begin(self, key: str, expected: int) -> None:
        with self.cond:
            batch = self.batches.setdefault(key, Batch())
            batch.active += 1
            batch.expected = max(batch.expected, expected)
            batch.last = time.monotonic()

    def end(self, key: str, saved: list[Path]) -> None:
        with self.cond:
            batch = self.batches[key]  # no se cierra mientras tenga envíos en curso
            batch.active -= 1
            batch.paths += saved
            batch.last = time.monotonic()
            self.cond.notify()

    def finish(self, key: str) -> None:
        with self.cond:
            if batch := self.batches.get(key):
                batch.done = True
                self.cond.notify()

    def _left(self, batch: Batch, now: float) -> float | None:
        """Segundos para cerrar la tanda (<= 0: ya), o None si hay envíos en curso."""
        if batch.active:
            return None
        if batch.done or (batch.expected and len(batch.paths) >= batch.expected):
            return 0
        return batch.last + (self.PATIENCE if batch.expected else self.QUIET) - now

    def _loop(self) -> None:
        while True:
            with self.cond:
                while True:
                    now = time.monotonic()
                    lefts = {key: left for key, b in self.batches.items()
                             if (left := self._left(b, now)) is not None}
                    ready = [key for key, left in lefts.items() if left <= 0]
                    if ready:
                        break
                    self.cond.wait(min(lefts.values()) if lefts else None)
                closed = [self.batches.pop(key) for key in ready]
            for batch in closed:
                if not batch.paths:  # todo falló: nada que avisar
                    continue
                try:
                    self.handler(batch.paths, batch.expected)
                except Exception as e:  # que un error no detenga los avisos siguientes
                    log(f"error al avisar: {e!r}")


ARRIVALS = Arrivals(on_arrival)


# ------------------------------------------- de la PC al iPhone / iPad

# Se descargan como archivo y aislados: abiertos aquí correrían JavaScript con el token en la URL.
RISKY_INLINE = {".html", ".htm", ".xhtml", ".xht", ".shtml", ".svg", ".svgz", ".xml", ".js", ".mjs"}
EXTRA_TYPES = {".heic": "image/heic", ".heif": "image/heif", ".webp": "image/webp", ".avif": "image/avif",
               ".dng": "image/x-adobe-dng", ".key": "application/vnd.apple.keynote",
               ".numbers": "application/vnd.apple.numbers"}


def outbox_items() -> list[dict]:
    """Lo que hay en la carpeta de salida, lo más reciente primero."""
    items = []
    try:
        with os.scandir(OUTBOX) as entries:
            for entry in entries:
                if entry.name.startswith(".") or not entry.is_file(follow_symlinks=False):
                    continue
                try:
                    st = entry.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue
                # ctime = cuándo se puso aquí (el enlace o la copia la actualizan; mtime es la del original)
                items.append({"name": entry.name, "size": st.st_size, "added": int(max(st.st_ctime, st.st_mtime)),
                              "type": content_type(Path(entry.name))})
    except (FileNotFoundError, NotADirectoryError):
        pass
    return sorted(items, key=lambda i: (-i["added"], i["name"]))


def outbox_file(raw: str) -> Path | None:
    """Archivo de la carpeta de salida a partir del nombre en la URL, o None si no es válido."""
    name = urllib.parse.unquote(raw)  # la ruta llega codificada: se decodifica una sola vez
    if (not name or name.startswith(".") or name.endswith(".part")
            or any(c in name for c in "/\\\0")):
        return None
    path = OUTBOX / name
    return path if path.is_file() and not path.is_symlink() else None


def content_type(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in RISKY_INLINE:
        return "application/octet-stream"
    ctype = EXTRA_TYPES.get(ext) or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return ctype + ("; charset=utf-8" if ctype.startswith("text/") else "")


def disposition(name: str, download: bool) -> str:
    ascii_name = "".join(c if 32 <= ord(c) < 127 and c not in '"\\' else "_" for c in name)
    kind = "attachment" if download else "inline"
    return f"{kind}; filename=\"{ascii_name}\"; filename*=UTF-8''{urllib.parse.quote(name, safe='')}"


def stage(src: Path) -> Path:
    """Deja src en la carpeta de salida sin pisar nada; las carpetas van en .zip.

    Los archivos se enlazan (enlace duro: no ocupa más disco) y, si no se puede, se copian.
    """
    OUTBOX.mkdir(parents=True, exist_ok=True)
    tmp = OUTBOX / f".{secrets.token_hex(6)}.part"
    try:
        if src.is_dir():
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
                for f in sorted(src.rglob("*")):
                    if f.is_file() and not f.is_symlink():
                        z.write(f, f.relative_to(src.parent))
            name = f"{src.name}.zip"
        else:
            try:
                os.link(src, tmp)
            except OSError:  # otro disco o sin permiso para enlazar
                shutil.copy2(src, tmp)
            name = src.name
        return place(tmp, OUTBOX, clean_name(name) or "archivo")
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def trash(path: Path) -> bool:
    """Manda a la papelera (se puede recuperar: quizá era la única copia)."""
    if shutil.which("gio"):
        try:
            if subprocess.run(["gio", "trash", "--", str(path)], capture_output=True, timeout=15).returncode == 0:
                return True
        except (OSError, subprocess.SubprocessError):
            pass
    try:
        if path.stat().st_nlink > 1:  # sin papelera, solo se borra si el original sigue en otro lado
            path.unlink()
            return True
    except OSError:
        pass
    return False


def send_cli(args: list[str]) -> int:
    """python3 server.py send RUTA…  (con --nautilus lee la selección de Nautilus)."""
    from_nautilus = "--nautilus" in args
    if from_nautilus:
        raw = [p for p in os.environ.get("NAUTILUS_SCRIPT_SELECTED_FILE_PATHS", "").split("\n") if p]
    else:
        raw = [a for a in args if a != "--"]
    if not raw:
        print("Uso: python3 server.py send ARCHIVO_O_CARPETA…")
        return 2
    staged, failed = [], []
    for arg in raw:
        src = Path(arg).expanduser()
        try:
            if not (src.is_file() or src.is_dir()):
                raise FileNotFoundError("no existe o no es un archivo normal")
            staged.append(stage(src))
            print(f"  listo   {staged[-1].name}")
        except OSError as e:
            failed.append(src.name or arg)
            print(f"  error   {arg}: {e.strerror or e}", file=sys.stderr)
    if staged:
        what = staged[0].name if len(staged) == 1 else f"{len(staged)} archivos"
        urls = base_urls(load_token())
        print(f"\n{what} en {pretty(OUTBOX)}")
        print("En el iPhone / iPad: abre «Enviar a PC» → De la PC" + (f"  ({urls[0]})" if urls else ""))
    env = desktop_env() if NOTIFY else None
    if env and shutil.which("notify-send") and (staged or from_nautilus):
        if staged:
            title = "Listo para el iPhone / iPad"
            text = (staged[0].name if len(staged) == 1 else f"{len(staged)} archivos") + \
                "\nÁbrelo en la app «Enviar a PC» → De la PC"
        else:
            title, text = "No se pudo enviar", "\n".join(failed[:4])
        if staged and failed:
            text += f"\nNo se pudieron enviar: {', '.join(failed[:3])}"
        subprocess.run(["notify-send", "--app-name=AirDrop Web", "--icon=phone", "--transient", title,
                        html.escape(text, quote=False)], env=env, capture_output=True, timeout=10)
    return 0 if staged and not failed else 1


# ------------------------------------------------------------ recepción

class Body:
    """Lee el cuerpo de la petición por bloques (Content-Length o chunked)."""

    def __init__(self, rfile, headers):
        self.rfile = rfile
        self.chunked = "chunked" in headers.get("Transfer-Encoding", "").lower()
        self.remaining = 0 if self.chunked else int(headers.get("Content-Length") or 0)
        self.chunk_left = 0
        self.done = False

    def read(self, size: int = CHUNK) -> bytes:
        if self.done:
            return b""
        if not self.chunked:
            if self.remaining <= 0:
                self.done = True
                return b""
            data = self.rfile.read(min(size, self.remaining))
            if not data:
                raise ConnectionError("la conexión se cortó")
            self.remaining -= len(data)
            return data
        if self.chunk_left == 0:
            line = self.rfile.readline(1024)
            if not line:
                raise ConnectionError("la conexión se cortó")
            self.chunk_left = int(line.split(b";", 1)[0].strip(), 16)
            if self.chunk_left == 0:  # último chunk; saltar trailers
                while self.rfile.readline(1024) not in (b"\r\n", b"\n", b""):
                    pass
                self.done = True
                return b""
        data = self.rfile.read(min(size, self.chunk_left))
        if not data:
            raise ConnectionError("la conexión se cortó")
        self.chunk_left -= len(data)
        if self.chunk_left == 0:
            self.rfile.readline(8)  # CRLF que cierra el chunk
        return data


class Incoming:
    """Archivo en camino: se escribe como .part y se renombra solo si llega completo."""

    def __init__(self, name: str):
        DEST.mkdir(parents=True, exist_ok=True)
        self.name = name
        self.tmp = DEST / f".{secrets.token_hex(6)}.part"
        self.fh = open(self.tmp, "wb")
        self.head = b""
        self.size = 0

    def write(self, data) -> None:
        if len(self.head) < 16:
            self.head += bytes(data[: 16 - len(self.head)])
        self.fh.write(data)
        self.size += len(data)

    def abort(self) -> None:
        self.fh.close()
        self.tmp.unlink(missing_ok=True)

    def finish(self) -> Path | None:
        self.fh.close()
        if not self.name and self.size == 0:  # campo de archivo vacío
            self.tmp.unlink(missing_ok=True)
            return None
        name = self.name or time.strftime("Recibido %Y-%m-%d %H-%M-%S")  # sin puntos: no es extensión
        if not os.path.splitext(name)[1]:
            name += guess_ext(self.head)
        if ORGANIZE and (archived := estados.archive_incoming(self.tmp, name)):
            return archived  # estado de cuenta: Estados de cuenta/BANCO/TIPO/AÑO/MM_Mes_AAAA_BANCO.pdf
        return place(self.tmp, destination(self.tmp, name), name)


def receive_raw(body: Body, name: str) -> list[Path]:
    sink = Incoming(clean_name(name))
    try:
        while data := body.read():
            sink.write(data)
    except BaseException:
        sink.abort()
        raise
    path = sink.finish()
    return [path] if path else []


def parse_disposition(value: str) -> dict[str, str]:
    params: dict[str, str] = {}
    for m in re.finditer(r';\s*([\w*.-]+)\s*=\s*(?:"((?:[^"\\]|\\.)*)"|([^;]*))', value):
        key = m.group(1).lower()
        params[key] = re.sub(r"\\(.)", r"\1", m.group(2)) if m.group(2) is not None else m.group(3).strip()
    if "filename*" in params:  # RFC 5987: filename*=UTF-8''nombre%20codificado
        charset, _, encoded = params["filename*"].partition("'")
        _, _, encoded = encoded.partition("'")
        try:
            params["filename"] = urllib.parse.unquote(encoded, encoding=charset or "utf-8")
        except LookupError:
            pass
    return params


def multipart_boundary(content_type: str) -> bytes | None:
    if not content_type.lower().startswith("multipart/form-data"):
        return None
    m = re.search(r'boundary=(?:"([^"]+)"|([^;\s]+))', content_type, re.I)
    if not m:
        raise BadUpload("Formulario sin boundary")
    return (m.group(1) or m.group(2)).encode("latin-1")


def receive_multipart(body: Body, boundary: bytes) -> list[Path]:
    """Parser multipart/form-data en streaming (no carga archivos en memoria)."""
    delim = b"--" + boundary
    sep = b"\r\n" + delim
    keep = len(sep) - 1
    buf = bytearray()
    saved: list[Path] = []

    def more() -> None:
        data = body.read()
        if not data:
            raise BadUpload("El envío llegó incompleto")
        buf.extend(data)

    while (i := buf.find(delim)) < 0:  # preámbulo
        del buf[: max(0, len(buf) - len(delim))]
        more()
    del buf[: i + len(delim)]

    while True:
        while len(buf) < 2:
            more()
        if buf[:2] == b"--":  # delimitador final
            break
        while (i := buf.find(b"\r\n")) < 0:
            more()
        del buf[: i + 2]

        while True:  # cabeceras de la parte
            if buf.startswith(b"\r\n"):
                raw_headers = b""
                del buf[:2]
                break
            i = buf.find(b"\r\n\r\n")
            if i >= 0:
                raw_headers = bytes(buf[:i])
                del buf[: i + 4]
                break
            if len(buf) > 65536:
                raise BadUpload("Cabeceras demasiado grandes")
            more()

        headers = {}
        for line in raw_headers.decode("utf-8", "replace").split("\r\n"):
            key, colon, value = line.partition(":")
            if colon:
                headers[key.strip().lower()] = value.strip()
        disp = parse_disposition(headers.get("content-disposition", ""))
        part_type = headers.get("content-type", "").lower()
        is_file = ("filename" in disp or disp.get("name", "").lower() in FILE_FIELDS
                   or (part_type != "" and not part_type.startswith("text/plain")))
        sink = Incoming(clean_name(disp.get("filename", ""))) if is_file else None

        try:
            while (i := buf.find(sep)) < 0:
                if len(buf) > keep:
                    if sink:
                        sink.write(buf[:-keep])
                    del buf[:-keep]
                more()
            if sink:
                sink.write(buf[:i])
            del buf[: i + len(sep)]
        except BaseException:
            if sink:
                sink.abort()
            raise
        if sink and (path := sink.finish()):
            saved.append(path)

    while body.read():  # epílogo
        pass
    return saved


# ----------------------------------------------------------------- servidor

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "AirDropWeb/1.0"
    sys_version = ""
    timeout = 120  # segundos sin datos antes de cortar una conexión colgada

    def log_message(self, fmt, *args):
        sys.stderr.write(f"{self.client_address[0].removeprefix('::ffff:')}  {fmt % args}\n")

    def reply(self, code: int, body: bytes | str = b"", ctype: str = "text/plain; charset=utf-8",
              headers: dict[str, str] | None = None) -> None:
        if isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def route(self) -> tuple[str | None, urllib.parse.SplitResult]:
        """Devuelve la ruta tras el token, o None si el token no es válido."""
        url = urllib.parse.urlsplit(self.path)
        token, _, rest = url.path.lstrip("/").partition("/")
        valid = secrets.compare_digest(token.encode(), TOKEN.encode())
        return (rest if valid else None), url

    def do_GET(self):
        rest, url = self.route()
        if rest is None:
            return self.reply(404, "No encontrado\n")
        if url.path == f"/{TOKEN}":
            return self.reply(301, headers={"Location": f"/{TOKEN}/"})
        if rest == "info":
            info = {"host": HOST, "dest": pretty(DEST)}
            if CA_CERT and avahi_active():  # el certificado es de NOMBRE.local: sin avahi no se encuentra
                info |= {"http": f"http://{HOST}.local:{PORT}", "https": f"https://{HOST}.local:{HTTPS_PORT}"}
            return self.reply(200, json.dumps(info), "application/json", {"Cache-Control": "no-store"})
        if rest == "ca.crt" and CA_CERT:
            return self.reply(200, CA_CERT.read_bytes(), "application/x-x509-ca-cert",
                              {"Cache-Control": "no-store"})  # sin attachment: iOS debe verlo como perfil
        if rest == "outbox":
            return self.reply(200, json.dumps(outbox_items()), "application/json", {"Cache-Control": "no-store"})
        if rest.startswith("outbox/"):
            path = outbox_file(rest.removeprefix("outbox/"))
            if not path:
                return self.reply(404, "No encontrado\n")
            return self.send_file(path, "dl" in urllib.parse.parse_qs(url.query))
        if rest in STATIC:
            fname, ctype = STATIC[rest]
            try:
                body = (WEB / fname).read_bytes()
            except FileNotFoundError:
                return self.reply(404, "No encontrado\n")
            cache = "max-age=86400" if fname.startswith("icon") else "no-cache"
            return self.reply(200, body, ctype, {"Cache-Control": cache})
        return self.reply(404, "No encontrado\n")

    do_HEAD = do_GET

    def send_file(self, path: Path, download: bool) -> None:
        """Manda un archivo por bloques, con rangos (sin 206 el iPhone no reproduce videos)."""
        try:
            fh = open(path, "rb")
        except OSError:
            return self.reply(404, "No encontrado\n")
        with fh:
            size = os.fstat(fh.fileno()).st_size
            start, end, code = 0, size - 1, 200
            m = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", "").strip())
            if m and m.group(1) + m.group(2):  # un solo rango; varios rangos → archivo completo
                if m.group(1):
                    start = int(m.group(1))
                    end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
                else:  # bytes=-N: los últimos N
                    start = max(0, size - int(m.group(2)))
                if start >= size or start > end:
                    return self.reply(416, headers={"Content-Range": f"bytes */{size}"})
                code = 206
            risky = path.suffix.lower() in RISKY_INLINE
            self.send_response(code)
            self.send_header("Content-Type", content_type(path))
            self.send_header("Content-Length", str(max(0, end - start + 1)))
            self.send_header("Accept-Ranges", "bytes")
            if code == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.send_header("Content-Disposition", disposition(path.name, download or risky))
            self.send_header("Last-Modified", self.date_time_string(int(os.fstat(fh.fileno()).st_mtime)))
            self.send_header("Cache-Control", "private, max-age=3600")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            if risky:  # (a todo lo demás no: el sandbox impide ver los PDF en el navegador)
                self.send_header("Content-Security-Policy", "sandbox")
            self.end_headers()
            if self.command == "HEAD":
                return
            fh.seek(start)
            left = end - start + 1
            while left > 0 and (data := fh.read(min(CHUNK, left))):
                self.wfile.write(data)
                left -= len(data)

    def do_DELETE(self):
        rest, _ = self.route()
        if self.headers.get("Content-Length", "0") != "0" or "Transfer-Encoding" in self.headers:
            self.close_connection = True  # no esperamos cuerpo: no reutilizar la conexión
        path = outbox_file(rest.removeprefix("outbox/")) if rest and rest.startswith("outbox/") else None
        if not path:
            return self.reply(404, "No encontrado\n")
        if not trash(path):
            return self.reply(500, "No se pudo quitar\n")
        self.log_message("quitado de la salida  %s", path.name)
        return self.reply(200, "ok\n")

    def do_POST(self):
        rest, url = self.route()
        if rest == "done":  # la web avisa que terminó de mandar su tanda
            if self.headers.get("Content-Length", "0") != "0" or "Transfer-Encoding" in self.headers:
                self.close_connection = True  # no esperamos cuerpo: no reutilizar la conexión
            ARRIVALS.finish(self.batch_key())
            return self.reply(200, "ok\n")
        if rest != "upload":
            self.close_connection = True
            return self.reply(404, "No encontrado\n")
        key = self.batch_key()
        saved: list[Path] = []
        ARRIVALS.begin(key, self.announced_total())  # mientras haya envíos en curso, la tanda sigue abierta
        try:
            self.upload(url, saved)
        finally:
            ARRIVALS.end(key, saved)

    def batch_key(self) -> str:
        """Tanda a la que pertenece la petición: X-Batch (la web) o, si no, la IP (el Atajo, curl)."""
        batch = self.headers.get("X-Batch", "")
        if re.fullmatch(r"[A-Za-z0-9_-]{1,40}", batch):
            return f"batch:{batch}"
        return f"ip:{self.client_address[0]}"

    def announced_total(self) -> int:
        """Cuántos archivos dijo el cliente que trae la tanda (cabecera X-Total)."""
        total = self.headers.get("X-Total", "").strip()
        return int(total) if total.isdigit() and 0 < int(total) <= 100_000 else 0

    def upload(self, url: urllib.parse.SplitResult, saved: list[Path]) -> None:
        started = time.monotonic()
        try:
            body = Body(self.rfile, self.headers)
            boundary = multipart_boundary(self.headers.get("Content-Type", ""))
            if boundary:
                saved += receive_multipart(body, boundary)
            else:
                name = urllib.parse.unquote(self.headers.get("X-Filename", ""))
                name = name or urllib.parse.parse_qs(url.query).get("name", [""])[0]
                saved += receive_raw(body, name)
        except BadUpload as e:
            self.close_connection = True
            return self.reply(400, f"{e}\n")
        except (OSError, ValueError) as e:  # conexión cortada, disco lleno, cuerpo mal formado...
            self.close_connection = True
            self.log_message("envío fallido: %s", e)
            try:
                self.reply(500, "La PC no pudo guardar el archivo\n")
            except OSError:
                pass
            return
        if not saved:
            return self.reply(400, "No llegó ningún archivo\n")
        secs = max(time.monotonic() - started, 1e-3)
        total = 0
        for path in saved:
            size = path.stat().st_size
            total += size
            self.log_message("recibido  %s  (%s)", rel(path), human(size))
        if total > 4 * CHUNK:
            self.log_message("velocidad %s/s", human(total / secs))
        paths = [rel(p) for p in saved]
        return self.reply(200, f"Enviado a {HOST}: {', '.join(paths)}\n",
                          headers={"X-Saved": json.dumps(paths)})  # la web muestra la carpeta


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def server_bind(self):
        socketserver.TCPServer.server_bind(self)  # sin getfqdn(): evita esperas de DNS al arrancar
        self.server_name, self.server_port = HOST, self.server_address[1]

    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError, ssl.SSLError)):
            return  # el iPhone cerró una conexión inactiva: es normal, no ensuciar el log
        super().handle_error(request, client_address)


class Server6(Server):
    address_family = socket.AF_INET6

    def server_bind(self):
        self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)  # IPv4 + IPv6
        super().server_bind()


class SecureServer(Server6):
    """El mismo servidor por HTTPS. El saludo TLS va en el hilo de cada conexión: uno lento no frena a los demás."""

    def __init__(self, address, handler, context: ssl.SSLContext):
        self.context = context
        super().__init__(address, handler)

    def finish_request(self, request, client_address):
        request.settimeout(15)
        with self.context.wrap_socket(request, server_side=True) as tls:
            super().finish_request(tls, client_address)
            try:
                tls.shutdown(socket.SHUT_WR)
            except OSError:
                pass


def start_https() -> str:
    """Arranca HTTPS en su hilo. Si algo falla, la página HTTP sigue funcionando igual que siempre."""
    global CA_CERT
    if not HTTPS_PORT:
        return "HTTPS: desactivado"
    try:
        folder = https_local.ensure(CONF_DIR, HOST)
        server = SecureServer(("::", HTTPS_PORT), Handler, https_local.context(folder))
    except (OSError, subprocess.SubprocessError) as e:
        return f"HTTPS: no disponible ({e})"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    CA_CERT = folder / "ca.crt"
    return f"HTTPS (para «Guardar en Fotos»): puerto {HTTPS_PORT}"


def base_urls(token: str) -> list[str]:
    urls = [f"http://{HOST}.local:{PORT}/{token}/"] if avahi_active() else []
    return urls + [f"http://{ip}:{PORT}/{token}/" for ip in lan_ips()]


def print_urls(token: str) -> None:
    urls = base_urls(token)
    if not urls:
        print("No hay conexión de red.")
        return
    print("Abre esto en el iPhone (Safari):")
    for url in urls:
        print(f"  {url}")
    print("\nURL para el Atajo de Compartir:")
    print(f"  {urls[0]}upload")
    if not avahi_active():
        print(f"\nTip: con 'sudo systemctl enable --now avahi-daemon' tendrás una dirección fija:"
              f"\n  http://{HOST}.local:{PORT}/{token}/  (no cambia aunque cambie tu IP)")
    if shutil.which("qrencode"):
        print()
        subprocess.run(["qrencode", "-t", "ansiutf8", "-m", "2", urls[0]])


def serve() -> None:
    global TOKEN
    TOKEN = load_token()
    DEST.mkdir(parents=True, exist_ok=True)
    for stale in [*DEST.glob(".*.part"), *OUTBOX.glob(".*.part")]:  # restos de envíos interrumpidos
        if re.fullmatch(r"\.[0-9a-f]{12}\.part", stale.name):
            stale.unlink(missing_ok=True)
    try:
        server = Server6(("::", PORT), Handler)
    except OSError:
        server = Server(("0.0.0.0", PORT), Handler)
    ARRIVALS.start()
    print(f"AirDrop Web escuchando en el puerto {PORT} · guardando en {pretty(DEST)}")
    print(estados.start(desktop_env if NOTIFY else None))  # y reintenta los envíos pendientes a Finanzas
    print(start_https())
    print(f"Ordenar en carpetas: {'sí' if ORGANIZE else 'no'} · avisar al recibir: {'sí' if NOTIFY else 'no'}\n")
    print_urls(TOKEN)
    sys.stdout.flush()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


def organize_existing() -> None:
    """Ordena los archivos sueltos en la raíz de la carpeta de recibidos."""
    if not DEST.is_dir():
        print(f"No existe {pretty(DEST)}")
        return
    moved = 0
    for path in sorted(DEST.iterdir()):
        if path.name.startswith(".") or not path.is_file() or path.is_symlink():
            continue
        folder = DEST / organizer.classify(path, path.name)
        if folder != DEST:
            target = place(path, folder, path.name)
            print(f"  {path.name}  →  {rel(target.parent)}/")
            moved += 1
    print(f"{moved} archivo(s) ordenado(s) en {pretty(DEST)}")


def main(argv: list[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else "serve"
    if cmd == "serve":
        serve()
    elif cmd == "url":
        print_urls(load_token())
    elif cmd == "new-token":
        print_urls(load_token(regenerate=True))
        print("\nReinicia el servicio para usarlo: systemctl --user restart airdrop-web")
    elif cmd in ("organize", "organizar"):
        organize_existing()
    elif cmd == "estados":
        return estados.cli(argv[2:])
    elif cmd in ("send", "enviar"):
        return send_cli(argv[2:])
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

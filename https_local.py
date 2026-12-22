"""HTTPS en la red local, para que el iPhone pueda usar el menú Compartir desde la página.

Safari solo deja que una página comparta archivos (navigator.share → «Guardar en Fotos») si se abre
por HTTPS con un certificado de confianza. Aquí se crea, una sola vez, una autoridad propia y el
certificado de NOMBRE.local; en el iPhone se instala la autoridad (ca.crt).

La clave de la autoridad se borra en cuanto firma: nadie, ni esta PC, puede emitir después otro
certificado en el que confíe el iPhone. A cambio, cuando el certificado vence (unos 2 años) se crea
todo de nuevo y hay que repetir la instalación en el iPhone.
"""
from __future__ import annotations

import os
import shutil
import ssl
import subprocess
import tempfile
from pathlib import Path

DAYS = 820  # Apple rechaza certificados de servidor de más de 825 días


def _openssl(*args: str) -> None:
    subprocess.run(["openssl", *args], check=True, capture_output=True, timeout=60)


def _valid(folder: Path) -> bool:
    if not all((folder / f).is_file() for f in ("ca.crt", "server.crt", "server.key")):
        return False
    return subprocess.run(["openssl", "x509", "-checkend", "0", "-noout", "-in", str(folder / "server.crt")],
                          capture_output=True, timeout=10).returncode == 0


def ensure(base: Path, host: str) -> Path:
    """Carpeta con ca.crt, server.crt y server.key de host.local; los crea si faltan o vencieron."""
    folder = base / "https" / host
    if _valid(folder):
        return folder
    folder.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=".nuevo-", dir=folder.parent))  # 0700
    try:
        (tmp / "ext").write_text(
            f"subjectAltName=DNS:{host}.local\nextendedKeyUsage=serverAuth\n"
            "subjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid\n"
            "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\n")
        _openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-sha256", "-days", str(DAYS),
                 "-subj", f"/CN=AirDrop Web ({host})"[:67],
                 "-addext", "basicConstraints=critical,CA:TRUE,pathlen:0",
                 "-addext", "keyUsage=critical,keyCertSign,cRLSign",
                 "-keyout", str(tmp / "ca.key"), "-out", str(tmp / "ca.crt"))
        _openssl("req", "-new", "-newkey", "rsa:2048", "-nodes", "-sha256", "-subj", f"/CN={host}.local"[:67],
                 "-keyout", str(tmp / "server.key"), "-out", str(tmp / "csr"))
        _openssl("x509", "-req", "-sha256", "-days", str(DAYS), "-in", str(tmp / "csr"),
                 "-CA", str(tmp / "ca.crt"), "-CAkey", str(tmp / "ca.key"),
                 "-set_serial", str(int.from_bytes(os.urandom(15), "big") + 1),
                 "-extfile", str(tmp / "ext"), "-out", str(tmp / "server.crt"))
        for extra in ("ca.key", "csr", "ext"):
            (tmp / extra).unlink()
        (tmp / "server.key").chmod(0o600)
        if folder.exists():
            shutil.rmtree(folder)
        tmp.rename(folder)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return folder


def context(folder: Path) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(folder / "server.crt", folder / "server.key")
    return ctx

#!/bin/sh
# Nautilus → clic derecho → Scripts → "Enviar al iPhone o iPad" (lo instala install.sh).
# Deja los archivos seleccionados en la carpeta de salida de AirDrop Web: el iPhone / iPad
# los ve en la página, en "De la PC". Las carpetas se mandan como .zip.
exec /usr/bin/python3 "@DIR@/server.py" send --nautilus

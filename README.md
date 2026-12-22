# AirDrop Web

Envía fotos, videos y documentos del iPhone a esta PC por el WiFi, sin instalar nada en el teléfono,
**y de la PC al iPhone o iPad** (ver [De la PC al iPhone / iPad](#de-la-pc-al-iphone--ipad)).
Una página web servida desde la PC + (opcional) un Atajo de iOS para el menú **Compartir**.

- Sin dependencias: Python estándar (`server.py`, `organizer.py`) y HTML/CSS/JS sin frameworks (`web/`).
- Archivos directo a disco por streaming (no se cargan en memoria), sin límite de tamaño.
- Protegido con un token en la URL: otros en tu red no pueden enviarte nada sin él.
- **Un solo aviso por envío**, aunque mandes 20 fotos: la PC sabe cuántos archivos vienen y espera
  a tenerlos todos. El aviso de GNOME dice qué llegó y dónde quedó, con **Ver** e **Ignorar**,
  y desaparece solo a los 15 segundos.
- **Ver** abre un archivo en su app (visor de fotos, PDF, Office…); si son varios, abre **una** sola
  ventana con su carpeta (nunca una pestaña por archivo).
- Se guardan **ordenados** en `~/Downloads/AirDrop` (sin pisar nada: `foto.jpg`, `foto (2).jpg`, …).

## Organizador

```
~/Downloads/AirDrop/
├── Fotos y videos/
├── Documentos/
│   ├── Bancarios/     estados de cuenta, comprobantes SPEI, CLABE, tarjetas…
│   ├── Facturas/      CFDI (PDF y XML), SAT, RFC, constancia de situación fiscal…
│   ├── Escolares/     tareas, kardex, boletas, apuntes, universidad…
│   ├── Trabajo/       nómina, CV, contratos laborales, cotizaciones…
│   ├── Salud/         recetas, estudios de laboratorio, diagnósticos…
│   ├── Personales/    INE, CURP, acta de nacimiento, pasaporte, comprobante de domicilio…
│   └── Otros/         documentos sin un tema claro
├── Audio/
└── Otros/             zip, scripts, apps y todo lo demás
```

El tema de un documento sale de palabras clave en el **nombre** (pesan el triple) y en el **texto**
(primeras 3 páginas del PDF con `pdftotext`; Word, Excel, PowerPoint y LibreOffice leyendo su XML).
Si no hay evidencia suficiente o hay empate, va a `Documentos/Otros`: mejor no adivinar.
Una foto cuyo nombre dice claramente qué es (`INE frente.jpg`, `comprobante SPEI.png`) se archiva
como documento. Las palabras clave están al inicio de `organizer.py` (`TOPICS`): agrega las tuyas
(tu escuela, tu banco…) y reinicia el servicio.

```sh
python3 organizer.py archivo.pdf …   # ver dónde iría un archivo y por qué (no mueve nada)
python3 server.py organize           # ordenar archivos sueltos que ya estén en ~/Downloads/AirDrop
```

**Seguridad:** **Ver** solo abre en su app los tipos que van a un visor (fotos, videos, audio, PDF,
Office, texto). Scripts, `.desktop`, ejecutables, HTML, zip… nunca se abren: se muestran en su carpeta.

## Estados de cuenta → carpeta propia y Finanzas

Los estados de cuenta que se reconocen con seguridad **no** van a `Documentos/Bancarios`: se archivan
por **BANCO / TIPO / AÑO** con un nombre fijo y se reenvían solos a
[finanzas-dashboard](../Mega_Proyecto/finanzas-dashboard) (`estados.py`).

```
~/Downloads/AirDrop/Estados de cuenta/
├── NU/CREDITO/2026/11_Noviembre_2026_NU.pdf
├── NU/DEBITO/2026/09_Septiembre_2026_NU.pdf
├── BBVA/CREDITO/2026/10_Octubre_2026_BBVA.pdf
└── BANAMEX/CREDITO/2026/01_Enero_2026_BANAMEX.pdf …
```

- **Qué se reconoce:** NU crédito, NU débito, BBVA crédito (Tarjeta Azul) y BANAMEX crédito (Joy).
  Banco, tipo y fecha salen del JSON del extractor (`extractor-pdf-bancario/estado_cuenta.py`, el mismo
  que usa Finanzas; tarda ~0.3 s, ~3 s si necesita OCR). Las marcas del emisor (`pdftotext`, páginas 1–3)
  tienen que respaldarlo; si no coinciden, o es otro banco o un débito de BBVA/Banamex (sin muestras),
  el PDF va a `Documentos/Bancarios` como siempre. Nunca se adivina.
- **El mes es el de la fecha de corte** (crédito) o el del fin del periodo (débito), nunca el del nombre
  del archivo ni el del encabezado de Nu ("Este es tu estado de cuenta de octubre" con corte 21 SEP → `09_Septiembre`).
- **Sin duplicados:** si ya existe un archivo con ese nombre y el mismo contenido, no se copia otra vez;
  con contenido distinto queda como `… (2).pdf`.
- **Envío a Finanzas:** al terminar la tanda, en un hilo aparte (el iPhone no espera), uno por uno, a
  `POST http://127.0.0.1:3124/api/estados`. Antes se pregunta a Finanzas qué tiene guardado: si ya tiene
  ese estado **no se reenvía** (lo reemplazaría y se perderían las correcciones del modo Debug).
  Si Finanzas está apagado o falla, queda en la cola (`~/.config/airdrop-web/estados-cola.json`) y se
  reintenta cada 5 minutos y en la siguiente llegada.
- **Aviso de GNOME** al terminar el envío: *Estado de cuenta NU crédito · nov 2026 → enviado a Finanzas*
  (o *pendiente*, *ya estaba en Finanzas*, *Finanzas no lo guardó*).
- **La página de Finanzas se abre sola en una ventana nueva** al llegar estados reconocidos,
  con la vista de llegada (`http://localhost:3124/?llegada=<id>`). Se abre **cuando ya se procesó**: primero
  se envía a Finanzas y, con todo cargado, se abre la ventana con qué llegó y si Finanzas se actualizó o no
  (actualizado, *ya estaba*, no guardado…), lo que debes (por banco y en total), tu capital y los avisos
  de fechas. Aunque el mismo estado ya se hubiera enviado, se vuelve a revisar (Finanzas dice si ya lo
  tenía; nunca se reemplaza). **Una sola ventana:** mientras Finanzas siga abierto en esta PC,
  las siguientes llegadas se agregan ahí en vivo; si la cierras, la próxima abre otra. Con Brave, Chrome, Chromium, Edge,
  Vivaldi, Opera o Firefox se usa `--new-window`; con otro navegador, `xdg-open`. No se abre si Finanzas
  no pudo procesar nada (p. ej. está apagado), ni desde los reintentos o la terminal.
  `AIRDROP_FINANZAS_ABRIR=0` lo desactiva. Los PDF bancarios de la misma tanda que no se reconocieron
  también se listan.
- **Fechas:** Finanzas avisa cuando el último estado de una tarjeta o cuenta ya tiene un sucesor que el
  banco debió emitir (corte siguiente + 5 días). P. ej. si tu capital sale del débito de septiembre y ya
  es noviembre: «Este capital usa el saldo de … al 30 sep: ya debería estar el estado con corte del 31 oct».
- **Privacidad:** los PDFs solo viajan a esta máquina (solo se acepta una URL de localhost y nunca por
  proxy). En logs, avisos, cola y salida solo aparecen banco, tipo, mes y nombres generados aquí:
  nunca números de tarjeta o cuenta, terminaciones, CLABE, RFC, nombre ni dirección.

```sh
python3 server.py estados                      # archiva lo de Documentos/Bancarios y envía los pendientes
python3 server.py estados --sin-enviar         # … pero los deja en la cola
python3 server.py estados ver                  # cola de envíos y su estado
python3 server.py estados probar CARPETA       # solo detecta y compara con la carpeta/nombre actuales
python3 server.py estados importar CARPETA     # COPIA (no mueve) los que reconozca a la carpeta de estados
python3 server.py estados importar CARPETA --enviar   # … y los manda a Finanzas (salta los que ya tiene)
python3 server.py estados enviar ARCHIVO.pdf   # reenvía uno ya archivado (salta si Finanzas ya lo tiene)
python3 -m unittest test_estados -v            # pruebas con datos sintéticos
```

Variables: `AIRDROP_ESTADOS=0` lo desactiva; `AIRDROP_ESTADOS_DIR` (`<AIRDROP_DIR>/Estados de cuenta`);
`AIRDROP_FINANZAS_URL` (`http://127.0.0.1:3124`; vacío o `0` para no enviar); `AIRDROP_EXTRACTOR`
(`../Mega_Proyecto/extractor-pdf-bancario`). Con `AIRDROP_ORGANIZE=0` tampoco se archivan.
`AIRDROP_FINANZAS_ABRIR=0` para no abrir la página (tampoco se abre con `AIRDROP_NOTIFY=0`);
`AIRDROP_FINANZAS_PAGINA` cambia la dirección que se abre.

Para probar sin tocar lo real: una instancia aparte con su propia configuración y su propio Finanzas
(`ESTADOS_DIR`/`DEBITO_DIR` del dashboard en carpetas temporales):

```sh
XDG_CONFIG_HOME=/tmp/x AIRDROP_PORT=8799 AIRDROP_DIR=/tmp/a AIRDROP_NOTIFY=0 \
  AIRDROP_FINANZAS_URL=http://127.0.0.1:3199 python3 server.py
```

## De la PC al iPhone / iPad

En Nautilus: selecciona archivos o carpetas → **clic derecho → Scripts → Enviar al iPhone o iPad**.
Quedan en `~/Downloads/AirDrop/Para el iPhone y iPad/` y la página del iPhone / iPad los muestra
arriba, en **De la PC** (se actualiza sola cada 5 s mientras está abierta).

### Guardar en Fotos con un toque (recomendado)

Safari solo deja que una página abra el menú **Compartir** (*Guardar imagen*, *Guardar en Archivos*) por
HTTPS. El servidor lo ofrece en el puerto 8766 con un certificado propio; el 8765 sigue igual por HTTP.
Se configura una vez por dispositivo: en la página, **Guardar todas en Fotos…** muestra los pasos
(descargar el certificado en Safari → instalar el perfil → activar la confianza en *Ajustes → General →
Información → Ajustes de confianza de certificados* → volver a agregar el ícono de inicio). Después:

- **Guardar N en Fotos** manda todas las fotos nuevas al menú Compartir (en grupos de hasta 10 o 60 MB).
- **↓** abre el mismo menú para un video, PDF, etc. Lo que iOS no deje compartir, o pese más de 200 MB,
  se descarga como antes.
- El certificado está en `~/.config/airdrop-web/https/`. La clave que firma se borra al crearlo, así que no
  puede emitir otros. Vence en unos 2 años (o si cambia el nombre de la PC): se crea otro y hay que
  repetir los pasos. Necesita `openssl` y avahi (usa `NOMBRE-DE-LA-PC.local`).

### Sin configurar nada

- **Tocar** un archivo lo abre: una foto se guarda manteniéndola presionada → **Guardar en Fotos**; un
  video o PDF, con el botón de compartir. **✕** lo quita de la lista (va a la papelera de la PC, se
  puede recuperar).
- **↓ guarda el archivo.** Sin el Atajo, en Safari iOS pregunta una vez y lo deja en Archivos ›
  Descargas; desde el ícono de la pantalla de inicio iOS no descarga bien, así que ↓ ofrece el Atajo.
  **Con el Atajo «Guardar de la PC», ↓ lo guarda solo**, sin preguntar, en la carpeta que elegiste
  (en la página: *Guardar sin preguntar*). Se crea una vez en la app Atajos:
  1. **+** → nombre exacto **Guardar de la PC**.
  2. **Obtener contenido de URL** (Get Contents of URL) con URL = **Entrada del atajo** (Shortcut Input).
  3. **Guardar archivo** (Save File): en **Archivo** (File) pon **Contenido de URL** (Contents of URL), desactiva **Preguntar dónde guardar** y elige la carpeta.

  La página lo abre con `shortcuts://run-shortcut?name=Guardar%20de%20la%20PC&input=text&text=URL_DEL_ARCHIVO`.
  La primera vez iOS pide permiso para conectarse a la PC (**Permitir siempre**); Safari puede preguntar
  «¿Abrir en Atajos?»; al terminar se vuelve con **◀**.
- No ocupa más disco: se enlaza al original (enlace duro); solo se copia si está en otro disco.
  Las carpetas se mandan como `.zip` (la app Archivos los abre).
- También puedes arrastrar archivos directo a esa carpeta, o desde la terminal:
  `python3 server.py send foto.jpg "Mi carpeta"`.
- Los videos se pueden ver sin descargarlos (el servidor permite adelantar y retroceder).

**Límites (sin instalar nada en el iPhone):** la PC no puede "empujar" nada al teléfono ni avisarle;
el iPhone ve lo nuevo cuando abres la página. Una página web tampoco puede guardar sin que iOS pregunte:
para eso está el Atajo. Si quieres envío instantáneo con aviso en el teléfono,
eso requiere una app en ambos lados (por ejemplo LocalSend).

Lo que pongas en la carpeta de salida lo puede ver cualquiera que tenga el enlace con el token.
Por seguridad, HTML, SVG, XML y JS nunca se abren en la página: siempre se descargan.

## Cómo sabe la PC cuántos archivos vienen

Cada archivo llega en su propia petición; la PC los junta en una **tanda** y avisa al completarla:

- **La web** manda en cada archivo `X-Batch` (id de la tanda) y `X-Total` (cuántos trae), y al
  terminar la cola avisa con `POST /TOKEN/done`. Si alguno falló, el aviso dice "18 de 20 archivos recibidos".
- **El Atajo** se agrupa por la IP del iPhone. Si además le agregas la cabecera `X-Total` = **Contar**
  (paso recomendado en las instrucciones de la página), la PC sabe exactamente cuántos esperar;
  sin ella, da la tanda por terminada tras 3 s sin envíos nuevos.

Mientras haya un envío en curso (un video grande, por ejemplo) la tanda sigue abierta.

## Instalar (arranca solo al iniciar sesión)

```sh
./install.sh
```

Muestra las URLs para el iPhone. Para verlas de nuevo: `python3 server.py url`.
También agrega **Scripts → Enviar al iPhone o iPad** al clic derecho de Nautilus.

## En el iPhone

1. Abre la URL en **Safari** → **Compartir → Agregar a pantalla de inicio**. Queda como app: tócala, elige fotos o archivos y se envían solos.
2. Para enviar desde cualquier app (**Compartir → Enviar a PC**), crea el Atajo. En la página, el enlace *Enviar desde el menú Compartir* tiene los pasos y un botón para copiar la URL:
   - Atajos → **+** → nombre **Enviar a PC** → **ⓘ** → **Detalles** → *Mostrar en la hoja de compartir* → **Listo**.
   - Acción **Repetir con cada** sobre *Entrada del atajo*.
   - Dentro: **Obtener contenido de URL** → URL `http://…/TOKEN/upload`, método **POST**, cuerpo **Formulario**, campo **Archivo** `file` = *Elemento repetido*.

## Dirección fija (recomendado)

La IP de la PC puede cambiar. Con avahi el iPhone la encuentra por nombre (`http://NOMBRE-DE-LA-PC.local:8765/…`):

```sh
sudo systemctl enable --now avahi-daemon
```

## Comandos

```sh
systemctl --user status airdrop-web        # estado
journalctl --user -u airdrop-web -f        # ver lo que llega
python3 server.py new-token                # invalidar el enlace actual
python3 server.py send ARCHIVO…            # dejar archivos listos para el iPhone / iPad
systemctl --user disable --now airdrop-web # desactivar
```

Variables (en el servicio con `systemctl --user edit airdrop-web`): `AIRDROP_PORT` (8765),
`AIRDROP_HTTPS_PORT` (el siguiente, 8766; `0` lo desactiva),
`AIRDROP_DIR` (`~/Downloads/AirDrop`), `AIRDROP_NOTIFY=0` para no mostrar el aviso,
`AIRDROP_ORGANIZE=0` para guardar todo junto sin carpetas, `AIRDROP_OUTBOX` (carpeta de salida).
Si cambias `AIRDROP_DIR` o `AIRDROP_OUTBOX` en el servicio, ponlas también en el script de Nautilus
(`~/.local/share/nautilus/scripts/Enviar al iPhone o iPad`), que corre fuera del servicio.

El servicio corre siempre (`Restart=always`) y, con `loginctl enable-linger $USER`, arranca con la PC
aunque no hayas iniciado sesión (lo que llegue antes se guarda y ordena; el aviso sale solo con sesión).
Con "No molestar" activo, el aviso no salta: va a la bandeja y también se borra a los 15 s.

## API

`POST /TOKEN/upload` acepta `multipart/form-data` (uno o varios archivos) o el archivo en crudo
con el nombre en la cabecera `X-Filename` (URL-encoded) o en `?name=`. Opcionales: `X-Batch` (id de
tanda), `X-Total` (cuántos archivos trae la tanda); `POST /TOKEN/done` con `X-Batch` la cierra. Si llega sin extensión,
se deduce del contenido (jpg, png, heic, mov, mp4, pdf, …).

La respuesta dice dónde quedó cada archivo (`Enviado a PC: Documentos/Bancarios/estado.pdf`) y la
cabecera `X-Saved` lo trae como JSON.

De la PC al dispositivo: `GET /TOKEN/outbox` (lista JSON: `name`, `size`, `added`),
`GET /TOKEN/outbox/NOMBRE` (con `Range`; `?dl=1` para descargar) y `DELETE /TOKEN/outbox/NOMBRE`
(a la papelera).

```sh
curl -F file=@foto.jpg http://NOMBRE-DE-LA-PC.local:8765/TOKEN/upload
```

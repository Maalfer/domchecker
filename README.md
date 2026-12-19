# domchecker
Script de Python que sirve para comprobar los dominios que se encuentren operativos a partir de un archivo .txt con todos los dominios proporcionados

## INSTALACIÓN

### WINDOWS

```
pip install aiohttp
```

### LINUX

```
apt install python3-aiohttp
```

![imagen](https://github.com/user-attachments/assets/18845e1d-b132-4fa0-9040-5bde8ee01222)

## USO

```bash
python3 domchecker.py dominios.txt
python3 domchecker.py dominios.txt -o vivos.txt
python3 domchecker.py dominios.txt > vivos.txt
python3 domchecker.py dominios.txt --strict --concurrency 100 --rps 50
```

Los dominios activos se imprimen por **stdout** (uno por línea) y el banner, el progreso y el resumen van por **stderr**, así que puedes redirigir `> vivos.txt` sin contaminar el resultado.

El fichero de entrada admite un dominio por línea y se normaliza automáticamente: esquemas (`http://`), rutas (`dominio.com/ruta`), credenciales (`user@dominio.com`), punto final de FQDN, mayúsculas/minúsculas, comentarios `#`, líneas vacías y duplicados.

Se considera **activo** cualquier dominio que responda por HTTPS o HTTP (2xx, 3xx, 401, 403, 5xx...); usa `--strict` si solo quieres contar los que respondan 2xx.

| Opción | Descripción |
| --- | --- |
| `-o`, `--output FICHERO` | Guardar además los dominios activos en un fichero. |
| `--concurrency N` | Comprobaciones simultáneas (por defecto: `50`). |
| `--rps N` | Peticiones por segundo **en total** (por defecto: `20`; `0` = sin límite). |
| `--connect-timeout SEG` | Timeout de conexión TCP/TLS (por defecto: `3`). |
| `--first-byte-timeout SEG` | Timeout para el primer byte del cuerpo (por defecto: `8`). |
| `--read-min-bytes N` | Bytes mínimos de cuerpo a esperar (por defecto: `64`). |
| `--total-timeout SEG` | Timeout total por petición (por defecto: `15`). |
| `--strict` | Solo marcar como activos los que respondan 2xx. |
| `--ipv4-only` | Resolver únicamente IPv4. |
| `--no-ansi` | Desactivar los códigos ANSI de la línea de progreso. |
| `--user-agent UA` | User-Agent personalizado para las peticiones. |

Al terminar (o al interrumpir con Ctrl+C) muestra un resumen por stderr con comprobados, activos y tiempo empleado; con `-o` guarda los activos encontrados hasta ese momento.

Le pasamos el archivo dominios.txt y el script comprobará cuales de los anteriores dominios están operativos:

<img width="1205" height="611" alt="imagen" src="https://github.com/user-attachments/assets/deb593dd-e51a-4d34-9762-59a15e9b1bdb" />


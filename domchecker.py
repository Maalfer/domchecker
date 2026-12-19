#!/usr/bin/env python3
"""
domchecker — Comprueba qué dominios/subdominios de un fichero están operativos.

Lee un fichero con un dominio (o subdominio) por línea y los comprueba en
paralelo por HTTPS y HTTP. Los activos se imprimen por stdout (uno por línea)
y el banner/progreso/resumen van por stderr, de forma que stdout queda limpio
para redirigir directamente a un fichero:

    python3 domchecker.py dominios.txt > vivos.txt
"""

import argparse
import asyncio
import aiohttp
import time
import socket
import signal
import sys
import os
from typing import List, Optional, Tuple

try:
    from colorama import init as colorama_init, Fore, Style
    colorama_init(autoreset=True)
    YELLOW = Style.BRIGHT + Fore.YELLOW
    RESET = Style.RESET_ALL
except Exception:
    YELLOW = "\033[93;1m"
    RESET = "\033[0m"

BANNER = f"""

8888888b.                          .d8888b.  888                        888
888  "Y88b                        d88P  Y88b 888                        888
888    888                        888    888 888                        888
888    888  .d88b.  88888b.d88b.  888        88888b.   .d88b.   .d8888b 888  888  .d88b.  888d888
888    888 d88""88b 888 "888 "88b 888        888 "88b d8P  Y8b d88P"    888 .88P d8P  Y8b 888P"
888    888 888  888 888  888  888 888    888 888  888 88888888 888      888888K  88888888 888
888  .d88P Y88..88P 888  888  888 Y88b  d88P 888  888 Y8b.     Y88b.    888 "88b Y8b.     888
8888888P"   "Y88P"  888  888  888  "Y8888P"  888  888  "Y8888   "Y8888P 888  888  "Y8888  888


{YELLOW}By 'El Pingüino de Mario'{RESET}
"""

# ─── Carga y normalización del fichero de dominios ──────────────────────────

def normalizar_dominio(linea: str) -> Optional[str]:
    """
    Normaliza una línea del fichero de entrada a 'host[:puerto]'.
    Tolera esquemas (http://), credenciales (user@host), rutas y query
    (host/ruta?x=1), puntos finales de FQDN, comentarios (#) y líneas vacías.
    Devuelve None si la línea no aporta ningún dominio.
    """
    d = linea.strip()
    if not d or d.startswith('#'):
        return None
    d = d.lower()
    if '://' in d:
        d = d.split('://', 1)[1]
    if '@' in d:
        d = d.split('@', 1)[1]
    d = d.split('/', 1)[0]      # quita ruta y query
    d = d.rstrip('.')           # quita el punto final de un FQDN
    if not d or ' ' in d:
        return None
    return d

def cargar_dominios(ruta: str) -> List[str]:
    """Lee el fichero, normaliza cada línea y elimina duplicados conservando el orden."""
    with open(ruta, 'r', encoding='utf-8') as f:
        lineas = f.readlines()
    dominios: List[str] = []
    vistos = set()
    for linea in lineas:
        d = normalizar_dominio(linea)
        if d and d not in vistos:
            vistos.add(d)
            dominios.append(d)
    return dominios

# ─── Peticiones HTTP ────────────────────────────────────────────────────────

async def get_with_ttfb(
    session: aiohttp.ClientSession,
    url: str,
    connect_timeout: float,
    first_byte_timeout: float,
    read_min_bytes: int,
    total_timeout: float
) -> Tuple[int, float, float]:
    """
    Realiza una petición GET midiendo:
    - Tiempo hasta headers (TTFB estricto)
    - Tiempo hasta primer byte del cuerpo (más permisivo)
    """
    timeout = aiohttp.ClientTimeout(
        total=total_timeout,
        connect=connect_timeout,        # conexión TCP/TLS
        sock_read=first_byte_timeout    # espera máxima entre bytes
    )
    start = time.perf_counter()
    async with session.get(url, timeout=timeout, allow_redirects=True, max_redirects=5) as resp:
        elapsed_headers = time.perf_counter() - start

        want = read_min_bytes
        got = 0
        first_byte_elapsed: Optional[float] = None

        while got < want:
            try:
                chunk = await asyncio.wait_for(
                    resp.content.read(min(8192, want - got)),
                    timeout=first_byte_timeout  # mismo timeout permisivo para lectura
                )
            except asyncio.TimeoutError:
                raise asyncio.TimeoutError("Timeout esperando cuerpo")
            if not chunk:
                break   # fin del cuerpo: respuesta sin cuerpo o más corta de lo esperado
            if first_byte_elapsed is None:
                first_byte_elapsed = time.perf_counter() - start
            got += len(chunk)

        # Un cuerpo vacío o más corto que read_min_bytes NO es un error:
        # una respuesta HTTP válida ya demuestra que el host está vivo.
        return resp.status, round(elapsed_headers, 3), round(first_byte_elapsed if first_byte_elapsed is not None else 0.0, 3)

async def probe(
    domain: str,
    session: aiohttp.ClientSession,
    connect_timeout: float,
    first_byte_timeout: float,
    read_min_bytes: int,
    total_timeout: float,
    strict: bool
):
    # Probamos primero HTTPS y, si falla (sin TLS, puerto cerrado...), HTTP.
    for scheme in ('https://', 'http://'):
        url = scheme + domain
        try:
            status, _, _ = await get_with_ttfb(
                session, url, connect_timeout, first_byte_timeout,
                read_min_bytes, total_timeout
            )
            # Cualquier respuesta HTTP demuestra que el host está operativo
            # (el DNS resuelve y hay un servidor respondiendo): 403, 401,
            # 302, 502... también son subdominios vivos. Con --strict se
            # exige un 2xx como en las versiones anteriores.
            alive = (200 <= status < 300) if strict else True
            return domain, alive
        except Exception:
            continue
    return domain, False

# ─── Interfaz de progreso ───────────────────────────────────────────────────

class UI:
    """Progreso y resultados. Los dominios activos van a stdout y el resto a stderr."""

    def __init__(self, total: int, use_ansi: bool):
        self.total = total
        self.use_ansi = use_ansi
        self.alive = 0
        self.done = 0
        self.printed_domains = 0
        self._print_initial()

    def _progress_str(self) -> str:
        return f"Completados {self.done}/{self.total} - Activos: {self.alive}"

    def _print_initial(self):
        sys.stderr.write(self._progress_str() + "\n\n")
        sys.stderr.flush()

    def update_progress(self):
        if self.use_ansi:
            up = self.printed_domains + 1
            sys.stderr.write(f"\x1b[{up}A\r{self._progress_str()}\x1b[K\x1b[{up}B\r")
            sys.stderr.flush()
        else:
            sys.stderr.write("\r" + self._progress_str())
            sys.stderr.flush()

    def print_active(self, domain: str):
        sys.stdout.write(f"{domain.strip()}\n")
        sys.stdout.flush()
        self.printed_domains += 1

# ─── Workers ────────────────────────────────────────────────────────────────

async def worker(
    name: int,
    queue: asyncio.Queue,
    session: aiohttp.ClientSession,
    connect_timeout: float,
    first_byte_timeout: float,
    read_min_bytes: int,
    total_timeout: float,
    per_request_delay: float,
    counters: dict,
    activos_list: list,
    ui: UI,
    stop_event: asyncio.Event,
    strict: bool
):
    while True:
        if stop_event.is_set():
            return
        try:
            domain = await asyncio.wait_for(queue.get(), timeout=0.2)
        except asyncio.TimeoutError:
            if queue.empty():
                return
            continue
        try:
            if stop_event.is_set():
                queue.put_nowait(domain)
                return
            try:
                dom, alive = await probe(
                    domain, session, connect_timeout, first_byte_timeout,
                    read_min_bytes, total_timeout, strict
                )
            except Exception:
                # Ninguna falla inesperada debe abortar el trabajador:
                # el dominio se cuenta como no respondiente.
                dom, alive = domain, False
            counters['done'] += 1
            ui.done = counters['done']
            if alive:
                counters['alive'] += 1
                ui.alive = counters['alive']
                activos_list.append(dom)
                ui.print_active(dom)
            ui.update_progress()
        finally:
            queue.task_done()
            if per_request_delay > 0:
                await asyncio.sleep(per_request_delay)

def drain_queue(q: asyncio.Queue):
    try:
        while True:
            q.get_nowait()
            q.task_done()
    except asyncio.QueueEmpty:
        pass

# ─── Orquestación ───────────────────────────────────────────────────────────

async def main_async(
    domains_file: str,
    concurrency: int,
    rps: float,
    connect_timeout: float,
    first_byte_timeout: float,
    read_min_bytes: int,
    total_timeout: float,
    ipv4_only: bool,
    force_no_ansi: bool,
    strict: bool,
    output_file: Optional[str],
    user_agent: str
) -> int:
    inicio = time.perf_counter()
    print(BANNER, file=sys.stderr)

    dominios = cargar_dominios(domains_file)
    total = len(dominios)
    if total == 0:
        print("No hay dominios que comprobar en el fichero.", file=sys.stderr)
        return 0

    # Límite global de peticiones: el descanso se reparte entre los workers
    # (concurrency / rps por worker), de modo que la tasa total sea ~rps
    # sea cual sea el número de comprobaciones simultáneas.
    if rps > 0:
        per_request_delay = concurrency / rps
    else:
        per_request_delay = 0.0

    connector_kwargs = {
        "limit": max(concurrency, 20),
        "limit_per_host": max(5, min(10, concurrency)),
        "ssl": True,
        "use_dns_cache": True
    }
    if ipv4_only:
        connector_kwargs["family"] = socket.AF_INET
    connector = aiohttp.TCPConnector(**connector_kwargs)
    headers = {'User-Agent': user_agent}
    counters = {"done": 0, "alive": 0}
    activos_list: List[str] = []
    stop_event = asyncio.Event()
    try:
        loop = asyncio.get_running_loop()
        loop.add_signal_handler(signal.SIGINT, stop_event.set)
        loop.add_signal_handler(signal.SIGTERM, stop_event.set)
    except (NotImplementedError, RuntimeError):
        pass
    use_ansi = (not force_no_ansi) and sys.stdout.isatty()
    ui = UI(total=total, use_ansi=use_ansi)
    async with aiohttp.ClientSession(connector=connector, headers=headers) as session:
        queue: asyncio.Queue = asyncio.Queue()
        for d in dominios:
            queue.put_nowait(d)
        tasks = [
            asyncio.create_task(
                worker(i, queue, session, connect_timeout, first_byte_timeout,
                       read_min_bytes, total_timeout, per_request_delay,
                       counters, activos_list, ui, stop_event, strict),
                name=f"worker-{i}"
            )
            for i in range(concurrency)
        ]
        try:
            while True:
                try:
                    await asyncio.wait_for(queue.join(), timeout=0.2)
                    break
                except asyncio.TimeoutError:
                    if stop_event.is_set():
                        drain_queue(queue)
                        break
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    # Guardar los activos (también si se interrumpió: los parciales valen).
    if output_file:
        try:
            with open(output_file, 'w', encoding='utf-8') as f:
                for d in activos_list:
                    f.write(d + "\n")
        except OSError as e:
            print(f"No se pudo escribir la salida en '{output_file}': {e}", file=sys.stderr)

    duracion = time.perf_counter() - inicio
    estado = "Interrumpido" if stop_event.is_set() else "Finalizado"
    print(f"\n[{estado}] {counters['done']}/{total} comprobados - {counters['alive']} activos - {duracion:.1f}s", file=sys.stderr)
    if output_file and not stop_event.is_set():
        print(f"Activos guardados en: {output_file}", file=sys.stderr)

    return 130 if stop_event.is_set() else 0

# ─── Punto de entrada ───────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        prog='domchecker',
        description='Comprueba qué dominios/subdominios de un fichero están operativos (HTTPS/HTTP).',
        epilog="Ejemplo: python3 domchecker.py dominios.txt -o vivos.txt --concurrency 100"
    )
    parser.add_argument('domains_file',
                        help='fichero de texto con un dominio por línea (se normalizan esquemas, rutas y comentarios #)')
    parser.add_argument('-o', '--output', metavar='FICHERO',
                        help='guardar además los dominios activos en este fichero')
    parser.add_argument('--concurrency', type=int, default=50,
                        help='comprobaciones simultáneas (por defecto: 50)')
    parser.add_argument('--rps', type=float, default=20.0,
                        help='peticiones por segundo en total (por defecto: 20; 0 = sin límite)')
    parser.add_argument('--connect-timeout', type=float, default=3.0,
                        help='timeout de conexión TCP/TLS en segundos (por defecto: 3)')
    parser.add_argument('--first-byte-timeout', type=float, default=8.0,
                        help='timeout para el primer byte del cuerpo en segundos (por defecto: 8)')
    parser.add_argument('--read-min-bytes', type=int, default=64,
                        help='bytes mínimos de cuerpo a esperar (por defecto: 64)')
    parser.add_argument('--total-timeout', type=float, default=15.0,
                        help='timeout total por petición en segundos (por defecto: 15)')
    parser.add_argument('--strict', action='store_true',
                        help='solo marcar como activos los que respondan 2xx (por defecto, cualquier respuesta HTTP cuenta)')
    parser.add_argument('--ipv4-only', action='store_true',
                        help='resolver únicamente IPv4')
    parser.add_argument('--no-ansi', action='store_true',
                        help='desactivar los códigos ANSI de la línea de progreso')
    parser.add_argument('--user-agent', default='Mozilla/5.0 (compatible; DomainChecker/1.5)',
                        help='User-Agent para las peticiones')
    args = parser.parse_args()

    # Validaciones: avisar con un mensaje claro en vez de un traceback.
    if not os.path.isfile(args.domains_file):
        parser.error(f"el fichero '{args.domains_file}' no existe")
    if args.concurrency < 1:
        parser.error('--concurrency debe ser >= 1')
    if args.rps < 0:
        parser.error('--rps debe ser >= 0 (0 = sin límite)')
    if args.connect_timeout <= 0:
        parser.error('--connect-timeout debe ser > 0')
    if args.first_byte_timeout <= 0:
        parser.error('--first-byte-timeout debe ser > 0')
    if args.total_timeout <= 0:
        parser.error('--total-timeout debe ser > 0')
    if args.read_min_bytes < 0:
        parser.error('--read-min-bytes debe ser >= 0')

    exit_code = 0
    try:
        exit_code = asyncio.run(main_async(
            args.domains_file, args.concurrency, args.rps,
            args.connect_timeout, args.first_byte_timeout,
            args.read_min_bytes, args.total_timeout,
            args.ipv4_only, args.no_ansi,
            args.strict, args.output, args.user_agent
        ))
    except KeyboardInterrupt:
        print("\nCancelado por el usuario (Ctrl+C).", file=sys.stderr)
        exit_code = 130
    finally:
        try:
            sys.stdout.flush()
        except Exception:
            pass
    sys.exit(exit_code)

if __name__ == '__main__':
    main()

import psycopg  # Si usas psycopg2, cambia a: import psycopg2 as psycopg

def validar_nodos_postgresql(pub: dict, sub: dict):
    resultados = []

    # 1. Probar conexión al Publicador y revisar wal_level y slots
    try:
        conn_pub = psycopg.connect(
            host=pub["host"], port=pub["port"], dbname=pub["db"],
            user=pub["user"], password=pub["password"], connect_timeout=5
        )
        resultados.append({
            "titulo": "Conexión al Publicador",
            "detalle": f"Conectado exitosamente a {pub['host']}:{pub['port']} ({pub['db']})",
            "ok": True
        })

        with conn_pub.cursor() as cur:
            # Validar wal_level = logical
            cur.execute("SHOW wal_level;")
            wal_level = cur.fetchone()[0]
            resultados.append({
                "titulo": "Parámetro wal_level (Publicador)",
                "detalle": f"Valor actual: '{wal_level}' (se requiere 'logical')",
                "ok": (wal_level == "logical")
            })

            # Validar slots disponibles
            cur.execute("SELECT setting::int FROM pg_settings WHERE name = 'max_replication_slots';")
            max_slots = cur.fetchone()[0]
            cur.execute("SELECT count(*) FROM pg_replication_slots;")
            usados = cur.fetchone()[0]
            libres = max_slots - usados
            resultados.append({
                "titulo": "Replication Slots disponibles",
                "detalle": f"{libres} libres de {max_slots} configurados",
                "ok": (libres > 0)
            })

        conn_pub.close()
    except Exception as e:
        resultados.append({
            "titulo": "Conexión al Publicador",
            "detalle": f"No se pudo conectar: {e}",
            "ok": False
        })

    # 2. Probar conexión al Suscriptor
    try:
        conn_sub = psycopg.connect(
            host=sub["host"], port=sub["port"], dbname=sub["db"],
            user=sub["user"], password=sub["password"], connect_timeout=5
        )
        resultados.append({
            "titulo": "Conexión al Suscriptor",
            "detalle": f"Conectado exitosamente a {sub['host']}:{sub['port']} ({sub['db']})",
            "ok": True
        })
        conn_sub.close()
    except Exception as e:
        resultados.append({
            "titulo": "Conexión al Suscriptor",
            "detalle": f"No se pudo conectar: {e}",
            "ok": False
        })

    todo_ok = all(item["ok"] for item in resultados)
    return resultados, todo_ok

# =============================================================== #
# =============================================================== #
# =============================================================== #

from psycopg import sql

# Diccionario global en memoria para mantener viva la conexión de replicación entre el Paso 2 y el Paso 3
SESIONES_SNAPSHOT = {}

def crear_publicacion_y_snapshot(pub: dict, cfg: dict):
    """
    1. Crea o actualiza el rol de replicación escapando identificadores y contraseña con psycopg.sql.
    2. Crea la publicación en la base de datos origen.
    3. Abre una conexión con protocolo de replicación (replication='database')
       y ejecuta CREATE_REPLICATION_SLOT para capturar el snapshot_name y mantenerlo vivo.
    """
    rep_user = cfg["rep_user"]
    rep_pass = cfg["rep_pass"]
    pub_name = cfg["pub_name"]
    slot_name = cfg["slot_name"]
    alcance = cfg["alcance_tablas"]
    lista_tablas = cfg.get("lista_tablas", "").strip()

    # Si había una sesión previa abierta con ese slot en memoria, la cerramos primero
    if slot_name in SESIONES_SNAPSHOT:
        try:
            SESIONES_SNAPSHOT[slot_name].close()
            del SESIONES_SNAPSHOT[slot_name]
        except Exception:
            pass

    # Fase A: Conexión SQL estándar para usuario, permisos, limpieza de slot viejo y publicación
    with psycopg.connect(
        host=pub["host"], port=pub["port"], dbname=pub["db"],
        user=pub["user"], password=pub["password"], autocommit=True
    ) as conn:
        with conn.cursor() as cur:
            # 1. Crear o actualizar rol de replicación (usando sql.Literal para la contraseña)
            cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s;", (rep_user,))
            if not cur.fetchone():
                query_role = sql.SQL("CREATE ROLE {} WITH REPLICATION LOGIN PASSWORD {};").format(
                    sql.Identifier(rep_user),
                    sql.Literal(rep_pass)
                )
            else:
                query_role = sql.SQL("ALTER ROLE {} WITH REPLICATION LOGIN PASSWORD {};").format(
                    sql.Identifier(rep_user),
                    sql.Literal(rep_pass)
                )
            cur.execute(query_role)

            # 2. Dar permisos de lectura sobre esquemas y tablas existentes/futuras
            cur.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {};").format(sql.Identifier(rep_user)))
            cur.execute(sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA public TO {};").format(sql.Identifier(rep_user)))
            cur.execute(sql.SQL("ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO {};").format(sql.Identifier(rep_user)))

            # 3. Eliminar el slot si quedó huérfano de un intento anterior
            cur.execute("SELECT 1 FROM pg_replication_slots WHERE slot_name = %s;", (slot_name,))
            if cur.fetchone():
                cur.execute("SELECT pg_drop_replication_slot(%s);", (slot_name,))

            # 4. Recrear publicación
            cur.execute(sql.SQL("DROP PUBLICATION IF EXISTS {};").format(sql.Identifier(pub_name)))
            if alcance == "CUSTOM" and lista_tablas:
                # Separar esquema.tabla de forma segura
                tablas_ident = []
                for t in lista_tablas.split(","):
                    partes = [p.strip() for p in t.strip().split(".") if p.strip()]
                    if len(partes) == 2:
                        tablas_ident.append(sql.Identifier(partes[0], partes[1]))
                    elif len(partes) == 1:
                        tablas_ident.append(sql.Identifier(partes[0]))
                query_pub = sql.SQL("CREATE PUBLICATION {} FOR TABLE {};").format(
                    sql.Identifier(pub_name),
                    sql.SQL(", ").join(tablas_ident)
                )
                cur.execute(query_pub)
            else:
                cur.execute(sql.SQL("CREATE PUBLICATION {} FOR ALL TABLES;").format(sql.Identifier(pub_name)))

    # Fase B: Conexión especial en modo replicación para congelar el Snapshot
    conn_rep = psycopg.connect(
        host=pub["host"], port=pub["port"], dbname=pub["db"],
        user=pub["user"], password=pub["password"],
        replication="database", autocommit=True
    )

    cur_rep = conn_rep.cursor()
    # Ejecutamos el comando de protocolo que exporta el snapshot
    cur_rep.execute(f'CREATE_REPLICATION_SLOT "{slot_name}" LOGICAL pgoutput;')
    fila = cur_rep.fetchone()
    # fila devuelve: (slot_name, consistent_point, snapshot_name, output_plugin)
    snapshot_id = fila[2]

    # Guardamos la conexión abierta en memoria para que el snapshot siga válido hasta el Paso 3
    SESIONES_SNAPSHOT[slot_name] = conn_rep
    return snapshot_id

# ============================================================== #
# ============================================================== #
# ============================================================== #
import os
import shutil
import subprocess
from pathlib import Path
import threading

# Estado en memoria del progreso por slot_name
PROGRESO_BACKUP = {}

def obtener_binario_pg(nombre_exe: str) -> str:
    """
    Busca pg_dump.exe o pg_restore.exe en:
    1. Una carpeta 'bin' local dentro del proyecto/ejecutable.
    2. El PATH del sistema.
    3. Rutas estándar de instalación de PostgreSQL y pgAdmin 4 en Windows.
    """
    exe = f"{nombre_exe}.exe" if os.name == "nt" else nombre_exe

    raiz_proyecto = Path(__file__).resolve().parent.parent.parent
    local_bin = raiz_proyecto / "bin" / exe
    if local_bin.exists():
        return str(local_bin)

    en_path = shutil.which(exe)
    if en_path:
        return en_path

    if os.name == "nt":
        posibles_bases = [
            Path(r"C:\Program Files\PostgreSQL"),
            Path(r"C:\Program Files (x86)\PostgreSQL"),
            Path(r"C:\Program Files\pgAdmin 4"),
        ]
        for base in posibles_bases:
            if base.exists():
                encontrados = sorted(base.rglob(exe), reverse=True)
                if encontrados:
                    return str(encontrados[0])

    raise FileNotFoundError(
        f"No se encontró '{exe}'. Instala PostgreSQL Client/pgAdmin 4 en este equipo "
        f"o copia '{exe}' y sus DLLs dentro de la carpeta '{raiz_proyecto / 'bin'}'."
    )

def _consultar_tamano_bytes(conn_info: dict, db_name: str) -> int:
    try:
        with psycopg.connect(
            host=conn_info["host"], port=conn_info["port"], dbname=db_name,
            user=conn_info["user"], password=conn_info["password"], connect_timeout=5
        ) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT pg_database_size(%s);", (db_name,))
                return int(cur.fetchone()[0] or 0)
    except Exception:
        return 0

def _worker_backup_restore(pub: dict, sub: dict, snapshot_id: str, slot_name: str, cfg: dict):
    estado = PROGRESO_BACKUP[slot_name]
    ruta_dir = Path(cfg["ruta_temp"])
    ruta_dir.mkdir(parents=True, exist_ok=True)
    archivo_dump = ruta_dir / f"wizard_{pub['db']}_{slot_name}.dump"
    jobs = str(cfg.get("jobs", "4"))

    try:
        pg_dump_bin = obtener_binario_pg("pg_dump")
        pg_restore_bin = obtener_binario_pg("pg_restore")

        # Tamaño base de referencia en el Publicador (respaldo de 30 GB si la consulta falla)
        tamano_origen = _consultar_tamano_bytes(pub, pub["db"])
        if tamano_origen <= 0:
            tamano_origen = 30 * (1024 ** 3)

        # Estimación de tamaño comprimido (~25% del tamaño original)
        tamano_dump_estimado = int(tamano_origen * 0.25)

        # --- FASE 1: BACKUP (pg_dump) ---
        estado["fase"] = "BACKUP"
        estado["mensaje"] = f"Exportando backup comprimido desde {pub['host']}..."
        estado["logs"].append(f"[1/3] Iniciando pg_dump con snapshot {snapshot_id}...")

        env_pub = os.environ.copy()
        env_pub["PGPASSWORD"] = pub["password"]

        cmd_dump = [
            pg_dump_bin, "-h", pub["host"], "-p", str(pub["port"]),
            "-U", pub["user"], "-F", "c", f"--snapshot={snapshot_id}",
            "-d", pub["db"], "-f", str(archivo_dump),
        ]

        proc_dump = subprocess.Popen(cmd_dump, env=env_pub, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

        while proc_dump.poll() is None:
            if archivo_dump.exists():
                actual = archivo_dump.stat().st_size
                pct = min(int((actual / tamano_dump_estimado) * 100), 95)
                mb_actual = round(actual / (1024 * 1024), 1)
                estado["porcentaje"] = pct
                estado["detalle"] = f"Generando .dump: {mb_actual} MB escritos"
            threading.Event().wait(1.2)

        _, stderr_dump = proc_dump.communicate()

        if slot_name in SESIONES_SNAPSHOT:
            try:
                SESIONES_SNAPSHOT[slot_name].close()
                del SESIONES_SNAPSHOT[slot_name]
                estado["logs"].append("[OK] Sesión de snapshot liberada en el Publicador.")
            except Exception:
                pass

        if proc_dump.returncode != 0:
            raise RuntimeError(f"Error en pg_dump:\n{stderr_dump}")

        tamano_mb = round(archivo_dump.stat().st_size / (1024 * 1024), 2)
        estado["porcentaje"] = 100
        estado["logs"].append(f"[OK] Backup completado: {archivo_dump} ({tamano_mb} MB).")

        # --- FASE 2: RESTAURACIÓN (pg_restore) ---
        estado["fase"] = "RESTORE"
        estado["porcentaje"] = 1
        estado["mensaje"] = f"Restaurando datos e índices en {sub['host']} ({jobs} hilos)..."
        estado["logs"].append(f"[2/3] Iniciando pg_restore en {sub['db']}...")

        env_sub = os.environ.copy()
        env_sub["PGPASSWORD"] = sub["password"]

        cmd_restore = [
            pg_restore_bin, "-h", sub["host"], "-p", str(sub["port"]),
            "-U", sub["user"], "-d", sub["db"], "--clean", "--if-exists",
            "--no-owner", "-j", jobs, str(archivo_dump),
        ]

        proc_restore = subprocess.Popen(cmd_restore, env=env_sub, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

        while proc_restore.poll() is None:
            if tamano_origen > 0:
                tamano_actual_sub = _consultar_tamano_bytes(sub, sub["db"])
                pct = min(int((tamano_actual_sub / tamano_origen) * 100), 98)
                gb_sub = round(tamano_actual_sub / (1024 ** 3), 2)
                gb_orig = round(tamano_origen / (1024 ** 3), 2)
                estado["porcentaje"] = max(pct, 2)
                estado["detalle"] = f"Tamaño restaurado: {gb_sub} GB de ~{gb_orig} GB (incluye construcción de índices al final)"
            threading.Event().wait(2.0)

        _, stderr_restore = proc_restore.communicate()

        if proc_restore.returncode > 1:
            raise RuntimeError(f"Error crítico en pg_restore:\n{stderr_restore}")

        if stderr_restore.strip():
            estado["logs"].append(f"[AVISO pg_restore]:\n{stderr_restore.strip()}")

        estado["logs"].append(f"[OK] Restauración completada al 100% en {sub['db']}.")

        # --- FASE 3: LIMPIEZA ---
        if cfg.get("eliminar_dump") == "SI" and archivo_dump.exists():
            archivo_dump.unlink()
            estado["logs"].append("[3/3] Archivo temporal .dump eliminado.")

        estado["fase"] = "COMPLETADO"
        estado["porcentaje"] = 100
        estado["mensaje"] = "Backup y restauración finalizados correctamente."
        estado["detalle"] = "Listo para activar la suscripción en el Paso 4."
        estado["terminado"] = True
        estado["exito"] = True

    except Exception as e:
        estado["fase"] = "ERROR"
        estado["mensaje"] = "El proceso se detuvo por un error."
        estado["detalle"] = str(e)
        estado["logs"].append(f"[ERROR] {e}")
        estado["terminado"] = True
        estado["exito"] = False

def iniciar_backup_async(pub: dict, sub: dict, snapshot_id: str, slot_name: str, cfg: dict):
    PROGRESO_BACKUP[slot_name] = {
        "fase": "INICIANDO",
        "porcentaje": 0,
        "mensaje": "Preparando herramientas y calculando tamaño de base de datos...",
        "detalle": "",
        "logs": [],
        "terminado": False,
        "exito": False,
    }
    hilo = threading.Thread(
        target=_worker_backup_restore,
        args=(pub, sub, snapshot_id, slot_name, cfg),
        daemon=True
    )
    hilo.start()

def obtener_estado_backup(slot_name: str) -> dict:
    return PROGRESO_BACKUP.get(slot_name, {
        "fase": "IDLE", "porcentaje": 0, "mensaje": "", "detalle": "",
        "logs": [], "terminado": False, "exito": False
    })

# =============================================================== #
# =============================================================== #
# =============================================================== #

import time

def crear_suscripcion_desde_backup(pub: dict, sub: dict, snapshot_cfg: dict, sub_cfg: dict):
    """
    1. Se conecta al Suscriptor y crea la suscripción atada al slot existente
       con create_slot = false y copy_data = false.
    2. Si se solicitó modo Activo/Pasivo, configura default_transaction_read_only = 'on'.
    """
    sub_name = sub_cfg["sub_name"]
    rep_user = snapshot_cfg["rep_user"]
    rep_pass = snapshot_cfg["rep_pass"]
    pub_name = snapshot_cfg["pub_name"]
    slot_name = snapshot_cfg["slot_name"]
    solo_lectura = sub_cfg.get("modo_solo_lectura") == "SI"

    conn_str = (
        f"host={pub['host']} port={pub['port']} "
        f"user={rep_user} password={rep_pass} dbname={pub['db']}"
    )

    with psycopg.connect(
        host=sub["host"], port=sub["port"], dbname=sub["db"],
        user=sub["user"], password=sub["password"], autocommit=True
    ) as conn:
        with conn.cursor() as cur:
            # Limpiar suscripción previa si existiera con el mismo nombre
            cur.execute(sql.SQL("DROP SUBSCRIPTION IF EXISTS {};").format(sql.Identifier(sub_name)))

            # Construir CREATE SUBSCRIPTION con literales escapados de forma segura
            sql_sub = sql.SQL("""
                CREATE SUBSCRIPTION {}
                CONNECTION {}
                PUBLICATION {}
                WITH (
                    create_slot = false,
                    slot_name = {},
                    copy_data = false
                );
            """).format(
                sql.Identifier(sub_name),
                sql.Literal(conn_str),
                sql.Identifier(pub_name),
                sql.Literal(slot_name)
            )
            cur.execute(sql_sub)

            if solo_lectura:
                cur.execute(
                    sql.SQL("ALTER DATABASE {} SET default_transaction_read_only = 'on';").format(
                        sql.Identifier(sub["db"])
                    )
                )

    # Breve pausa para permitir que el apply worker se conecte al publicador
    time.sleep(2)


def consultar_estado_replicacion(pub: dict, sub_name: str):
    """
    Consulta pg_stat_replication en el Publicador para verificar el estado
    (streaming) y el lag de WAL en bytes.
    """
    filas = []
    with psycopg.connect(
        host=pub["host"], port=pub["port"], dbname=pub["db"],
        user=pub["user"], password=pub["password"], connect_timeout=5
    ) as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT application_name,
                       COALESCE(client_addr::text, 'local'),
                       state,
                       sync_state,
                       pg_size_pretty(pg_wal_lsn_diff(pg_current_wal_lsn(), sent_lsn)) AS lag_wal
                FROM pg_stat_replication
                WHERE application_name = %s;
            """, (sub_name,))
            for r in cur.fetchall():
                filas.append({
                    "application_name": r[0],
                    "client_addr": r[1],
                    "state": r[2],
                    "sync_state": r[3],
                    "lag_wal": r[4],
                })
    return filas
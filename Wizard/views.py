from django.shortcuts import render, redirect
from django.contrib import messages
from django.http import JsonResponse
from .services.pg_engine import (
    validar_nodos_postgresql,
    crear_publicacion_y_snapshot,
    iniciar_backup_async,
    obtener_estado_backup,
    crear_suscripcion_desde_backup,
    consultar_estado_replicacion,
    PROGRESO_BACKUP,
)

def paso1_conexion(request):
    contexto = {
        "paso": 1,
        "datos": request.session.get("wizard_datos", {}),
        "diagnostico": None,
        "validacion_exitosa": False,
    }

    if request.method == "POST":
        datos = {
            "pub": {
                "host": request.POST.get("pub_host", "").strip(),
                "port": request.POST.get("pub_port", "5432").strip(),
                "db": request.POST.get("pub_db", "").strip(),
                "user": request.POST.get("pub_user", "").strip(),
                "password": request.POST.get("pub_pass", ""),
            },
            "sub": {
                "host": request.POST.get("sub_host", "").strip(),
                "port": request.POST.get("sub_port", "5432").strip(),
                "db": request.POST.get("sub_db", "").strip(),
                "user": request.POST.get("sub_user", "").strip(),
                "password": request.POST.get("sub_pass", ""),
            },
        }

        # Guardamos en sesión para persistir los datos en los siguientes pasos
        request.session["wizard_datos"] = datos
        contexto["datos"] = datos

        # Ejecutamos las pruebas de red y parámetros en PostgreSQL
        diagnostico, todo_ok = validar_nodos_postgresql(datos["pub"], datos["sub"])
        request.session["paso1_ok"] = todo_ok

        contexto["diagnostico"] = diagnostico
        contexto["validacion_exitosa"] = todo_ok

    return render(request, "pasos/paso1_conexion.html", contexto)

def paso2_snapshot(request):
    # Si el usuario entra directo sin haber validado el Paso 1, lo regresamos
    datos = request.session.get("wizard_datos")
    if not datos or not request.session.get("paso1_ok"):
        messages.warning(request, "Primero debes validar la conexión a los servidores.")
        return redirect("paso1_conexion")

    contexto = {
        "paso": 2,
        "datos": datos,
        "snapshot_cfg": request.session.get("snapshot_cfg", {}),
        "snapshot_id": request.session.get("snapshot_id"),
    }

    if request.method == "POST":
        cfg = {
            "rep_user": request.POST.get("rep_user", "usuario_rep").strip(),
            "rep_pass": request.POST.get("rep_pass", ""),
            "pub_name": request.POST.get("pub_name", "pub_replicacion").strip(),
            "slot_name": request.POST.get("slot_name", "slot_migracion_backup").strip(),
            "alcance_tablas": request.POST.get("alcance_tablas", "ALL"),
            "lista_tablas": request.POST.get("lista_tablas", "").strip(),
        }
        request.session["snapshot_cfg"] = cfg
        contexto["snapshot_cfg"] = cfg

        try:
            snapshot_id = crear_publicacion_y_snapshot(datos["pub"], cfg)
            request.session["snapshot_id"] = snapshot_id
            # Limpiamos el progreso previo del Paso 3 al generar un snapshot nuevo
            request.session["paso3_ok"] = False
            PROGRESO_BACKUP.pop(cfg["slot_name"], None)

            contexto["snapshot_id"] = snapshot_id
            messages.success(request, f"Publicación '{cfg['pub_name']}' creada y Snapshot congelado correctamente.")
        except Exception as e:
            messages.error(request, f"Error al generar la publicación o el snapshot: {e}")

    return render(request, "pasos/paso2_snapshot.html", contexto)


def paso3_backup(request):
    datos = request.session.get("wizard_datos")
    snapshot_id = request.session.get("snapshot_id")
    snapshot_cfg = request.session.get("snapshot_cfg")

    if not datos or not snapshot_id or not snapshot_cfg:
        messages.warning(request, "Primero debes generar la publicación y el snapshot en el Paso 2.")
        return redirect("paso2_snapshot")

    slot_name = snapshot_cfg["slot_name"]
    estado_actual = obtener_estado_backup(slot_name)

    # Si es una petición AJAX para iniciar el proceso en segundo plano
    if request.method == "POST":
        request.session["paso3_ok"] = False
        cfg = {
            "ruta_temp": request.POST.get("ruta_temp", r"C:\Temp\pg_wizard_backup").strip(),
            "jobs": request.POST.get("jobs", "4").strip(),
            "eliminar_dump": request.POST.get("eliminar_dump", "SI"),
        }
        request.session["backup_cfg"] = cfg
        iniciar_backup_async(datos["pub"], datos["sub"], snapshot_id, slot_name, cfg)
        return JsonResponse({"ok": True})

    # Solo es True si existe una ejecución terminada con éxito en esta sesión del servidor
    completado_real = bool(estado_actual.get("terminado") and estado_actual.get("exito"))
    request.session["paso3_ok"] = completado_real

    contexto = {
        "paso": 3,
        "datos": datos,
        "snapshot_id": snapshot_id,
        "snapshot_cfg": snapshot_cfg,
        "backup_cfg": request.session.get("backup_cfg", {}),
        "paso3_ok": completado_real,
        "en_ejecucion": estado_actual.get("fase") in ("INICIANDO", "BACKUP", "RESTORE"),
    }
    return render(request, "pasos/paso3_backup.html", contexto)

def paso3_estado_api(request):
    snapshot_cfg = request.session.get("snapshot_cfg", {})
    slot_name = snapshot_cfg.get("slot_name", "")
    estado = obtener_estado_backup(slot_name)

    if estado.get("terminado") and estado.get("exito"):
        request.session["paso3_ok"] = True

    return JsonResponse({
        "fase": estado["fase"],
        "porcentaje": estado["porcentaje"],
        "mensaje": estado["mensaje"],
        "detalle": estado["detalle"],
        "logs_texto": "\n".join(estado["logs"]),
        "terminado": estado["terminado"],
        "exito": estado["exito"],
    })

def paso4_suscripcion(request):
    datos = request.session.get("wizard_datos")
    snapshot_cfg = request.session.get("snapshot_cfg")

    if not datos or not snapshot_cfg or not request.session.get("paso3_ok"):
        messages.warning(request, "Primero debes completar el respaldo y la restauración en el Paso 3.")
        return redirect("paso3_backup")

    sub_cfg = request.session.get("sub_cfg", {
        "sub_name": "sub_replicacion_backup",
        "modo_solo_lectura": "SI",
    })
    suscripcion_activa = request.session.get("suscripcion_activa", False)
    estado_replicacion = []

    if request.method == "POST":
        accion = request.POST.get("accion", "crear_suscripcion")

        if accion == "crear_suscripcion":
            sub_cfg = {
                "sub_name": request.POST.get("sub_name", "sub_replicacion_backup").strip(),
                "modo_solo_lectura": "SI" if request.POST.get("modo_solo_lectura") == "SI" else "NO",
            }
            request.session["sub_cfg"] = sub_cfg

            try:
                crear_suscripcion_desde_backup(
                    pub=datos["pub"],
                    sub=datos["sub"],
                    snapshot_cfg=snapshot_cfg,
                    sub_cfg=sub_cfg,
                )
                suscripcion_activa = True
                request.session["suscripcion_activa"] = True
                messages.success(request, f"Suscripción '{sub_cfg['sub_name']}' activada sin recopiar datos históricos.")
            except Exception as e:
                messages.error(request, f"Error al crear la suscripción: {e}")

    # Si la suscripción ya está activa (al crearla o al pulsar "Actualizar Métricas"), consultamos el estado
    if suscripcion_activa:
        try:
            estado_replicacion = consultar_estado_replicacion(datos["pub"], sub_cfg["sub_name"])
        except Exception as e:
            messages.warning(request, f"No se pudo consultar el estado en vivo: {e}")

    contexto = {
        "paso": 4,
        "datos": datos,
        "snapshot_cfg": snapshot_cfg,
        "sub_cfg": sub_cfg,
        "suscripcion_activa": suscripcion_activa,
        "estado_replicacion": estado_replicacion,
    }
    return render(request, "pasos/paso4_suscripcion.html", contexto)
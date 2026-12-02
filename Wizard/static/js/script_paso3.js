document.addEventListener('DOMContentLoaded', function () {
    const form = document.getElementById('form-backup');
    const urlEstado = form.dataset.urlEstado || '/backup/estado/';
    const btnEjecutar = document.getElementById('btn-ejecutar-backup');
    const btnSiguiente = document.getElementById('btn-siguiente-paso4');
    const panelProgreso = document.getElementById('panel-progreso');
    const barra = document.getElementById('barra-progreso');
    const lblFase = document.getElementById('lbl-fase');
    const lblPorcentaje = document.getElementById('lbl-porcentaje');
    const lblMensaje = document.getElementById('lbl-mensaje');
    const lblDetalle = document.getElementById('lbl-detalle');
    const contenedorLogs = document.getElementById('contenedor-logs');
    const terminalLogs = document.getElementById('terminal-logs');

    let intervaloSondeo = null;

    function actualizarUI(data) {
        
        // Reiniciar visualmente la barra a 0% antes de iniciar el sondeo
        panelProgreso.classList.remove('d-none');
        contenedorLogs.classList.remove('d-none');
        barra.style.width = '0%';
        barra.textContent = '0%';
        lblPorcentaje.textContent = '0%';
        lblFase.textContent = 'INICIANDO RESPALDO...';
        lblMensaje.textContent = 'Calculando tamaño de base de datos origen...';
        lblDetalle.textContent = '';
        barra.classList.remove('bg-success', 'bg-danger', 'bg-info');
        barra.classList.add('bg-primary', 'progress-bar-animated');

        const pct = data.porcentaje + '%';
        barra.style.width = pct;
        barra.textContent = pct;
        lblPorcentaje.textContent = pct;
        lblMensaje.textContent = data.mensaje || '';
        lblDetalle.textContent = data.detalle || '';

        if (data.logs_texto) {
            terminalLogs.textContent = data.logs_texto;
            terminalLogs.scrollTop = terminalLogs.scrollHeight;
        }

        barra.classList.remove('bg-primary', 'bg-info', 'bg-success', 'bg-danger');
        if (data.fase === 'BACKUP') {
            lblFase.textContent = 'FASE 1 DE 2: EXPORTANDO BACKUP (pg_dump)';
            barra.classList.add('bg-primary', 'progress-bar-animated');
        } else if (data.fase === 'RESTORE') {
            lblFase.textContent = 'FASE 2 DE 2: RESTAURANDO EN RÉPLICA (pg_restore)';
            barra.classList.add('bg-info', 'progress-bar-animated');
        } else if (data.fase === 'COMPLETADO') {
            lblFase.textContent = 'PROCESO COMPLETADO';
            barra.classList.remove('progress-bar-animated');
            barra.classList.add('bg-success');
        } else if (data.fase === 'ERROR') {
            lblFase.textContent = 'ERROR EN EJECUCIÓN';
            barra.classList.remove('progress-bar-animated');
            barra.classList.add('bg-danger');
        }

        if (data.terminado) {
            clearInterval(intervaloSondeo);
            btnEjecutar.disabled = false;
            btnEjecutar.innerHTML = '<i class="bi bi-play-circle-fill me-1"></i> Ejecutar Backup y Restaurar en Réplica';

            if (data.exito) {
                btnSiguiente.classList.remove('btn-secondary', 'disabled');
                btnSiguiente.classList.add('btn-primary');
            }
        }
    }

    function iniciarSondeo() {
        if (intervaloSondeo) clearInterval(intervaloSondeo);
        intervaloSondeo = setInterval(() => {
            fetch(urlEstado)
                .then(res => res.json())
                .then(data => actualizarUI(data))
                .catch(err => console.error('Error consultando progreso:', err));
        }, 1500);
    }

    form.addEventListener('submit', function (e) {
        e.preventDefault();

        btnEjecutar.disabled = true;
        btnEjecutar.innerHTML = '<span class="spinner-border spinner-border-sm me-1"></span> Ejecutando en segundo plano...';
        btnSiguiente.classList.add('btn-secondary', 'disabled');
        btnSiguiente.classList.remove('btn-primary');

        const formData = new FormData(form);

        fetch(form.action, {
            method: 'POST',
            body: formData,
            headers: { 'X-Requested-With': 'XMLHttpRequest' }
        })
        .then(res => res.json())
        .then(data => {
            if (data.ok) {
                iniciarSondeo();
            }
        })
        .catch(err => {
            alert('Error al iniciar el proceso: ' + err);
            btnEjecutar.disabled = false;
        });
    });

    if (btnEjecutar.disabled) {
        iniciarSondeo();
    }
});
function actualizarPreviewSQL() {
    const subName = document.getElementById('sub_name').value.trim() || 'sub_replicacion_backup';
    const soloLectura = document.getElementById('modo_solo_lectura').checked;
    const preview = document.getElementById('sql-preview');

    let sql = `CREATE SUBSCRIPTION ${subName}\n` +
                `CONNECTION 'host={{ datos.pub.host }} port={{ datos.pub.port }} user={{ snapshot_cfg.rep_user }} password=******** dbname={{ datos.pub.db }}'\n` +
                `PUBLICATION {{ snapshot_cfg.pub_name }}\n` +
                `WITH (\n` +
                `    create_slot = false,\n` +
                `    slot_name = '{{ snapshot_cfg.slot_name }}',\n` +
                `    copy_data = false\n` +
                `);`;

    if (soloLectura) {
        sql += `\n\nALTER DATABASE {{ datos.sub.db }} SET default_transaction_read_only = 'on';`;
    }

    preview.textContent = sql;
}

document.getElementById('form-suscripcion').addEventListener('submit', function(e) {
    if (e.submitter && e.submitter.value === 'crear_suscripcion') {
        const btn = document.getElementById('btn-crear-sub');
        btn.disabled = true;
        btn.innerHTML = '<span class="spinner-border spinner-border-sm me-1"></span> Creando Suscripción...';
    }
});
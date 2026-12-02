    function toggleTablasEspecificas() {
        const select = document.getElementById('alcance_tablas');
        const box = document.getElementById('box_tablas_custom');
        if (select.value === 'CUSTOM') {
            box.classList.remove('d-none');
        } else {
            box.classList.add('d-none');
        }
    }
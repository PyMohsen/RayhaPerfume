(() => {
    const rows = [...document.querySelectorAll('.fragrance-scent-row')];
    if (!rows.length) return;

    const charts = rows.map((row) => {
        const label = row.querySelector('.fragrance-scent-label');
        const bar = row.querySelector('.fragrance-scent-bar');
        const measure = document.createElement('span');
        measure.className = 'fragrance-scent-measure';
        measure.setAttribute('aria-hidden', 'true');
        measure.append(label.firstElementChild.cloneNode(true));
        row.append(measure);
        return { row, bar, measure };
    });

    function updatePlacement({ row, bar, measure }) {
        const style = getComputedStyle(row);
        const inset = parseFloat(style.getPropertyValue('--scent-inset'));
        const icon = parseFloat(style.getPropertyValue('--scent-icon-size'));
        const gap = parseFloat(style.getPropertyValue('--scent-gap'));
        const rowWidth = row.getBoundingClientRect().width;
        const barWidth = bar.getBoundingClientRect().width;
        const labelWidth = measure.getBoundingClientRect().width;
        const labelFits = barWidth >= labelWidth + 2 * inset;
        const outsideFits = rowWidth - barWidth >= labelWidth + gap;
        const placement = labelFits ? 'inside' : outsideFits ? 'outside' : 'stacked';
        const showLeaf = placement === 'inside'
            ? barWidth >= labelWidth + 2 * inset + icon + gap
            : placement === 'outside' && barWidth >= 2 * inset + icon;

        for (const state of ['inside', 'outside', 'stacked']) {
            row.classList.toggle(`is-${state}`, placement === state);
        }
        row.classList.toggle('has-leaf', showLeaf);
    }

    let frame = 0;
    function scheduleUpdate() {
        if (frame) return;
        frame = requestAnimationFrame(() => {
            frame = 0;
            charts.forEach(updatePlacement);
        });
    }

    if ('ResizeObserver' in window) {
        const observer = new ResizeObserver(scheduleUpdate);
        charts.forEach(({ row, measure }) => {
            observer.observe(row);
            observer.observe(measure);
        });
    }
    window.addEventListener('resize', scheduleUpdate, { passive: true });
    if (document.fonts) document.fonts.ready.then(scheduleUpdate);
    scheduleUpdate();
})();

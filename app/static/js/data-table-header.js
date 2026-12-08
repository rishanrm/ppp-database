(function () {
    var table = document.querySelector('.data-layout #table, .data-layout #summary-table');
    var pageHeader = document.querySelector('.header');
    var mobile = window.matchMedia('(max-width: 600px)');
    var frame = 0;
    var previousOffset;

    // The table owns horizontal scrolling. Move its real header within it
    // so columns, filters, and focus stay aligned while the page scrolls.
    function updateHeader() {
        frame = 0;
        var offset = 0;
        if (mobile.matches && table.tHead && table.tHead.offsetHeight) {
            var bounds = table.getBoundingClientRect();
            var limit = bounds.height - table.tHead.offsetHeight;
            offset = Math.round(Math.max(0, Math.min(limit, pageHeader.getBoundingClientRect().bottom - bounds.top)));
        }
        if (offset !== previousOffset) {
            table.style.setProperty('--table-header-offset', offset + 'px');
            previousOffset = offset;
        }
    }

    function scheduleHeaderUpdate() {
        if (!frame) frame = requestAnimationFrame(updateHeader);
    }

    window.addEventListener('scroll', scheduleHeaderUpdate, {passive: true});
    window.addEventListener('resize', scheduleHeaderUpdate);
    if (window.ResizeObserver) new ResizeObserver(scheduleHeaderUpdate).observe(table);
    scheduleHeaderUpdate();
})();

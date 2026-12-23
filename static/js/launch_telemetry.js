/* Best-effort first-party observations. No document content, raw URLs or PII. */
document.addEventListener('DOMContentLoaded', () => {
    const config = document.getElementById('launch-telemetry');
    const panel = document.getElementById('aiAgentSidebar');
    const icon = document.getElementById('ai-agent-toggle');
    if (!config || !panel || !window.crypto?.randomUUID) return;
    const path = location.pathname.toLowerCase();
    const page = path.includes('dashboard') ? 'dashboard' : path.includes('profile') ? 'profile'
        : /deal.room|chat/.test(path) ? 'deal_room' : /pricing|membership|billing/.test(path) ? 'pricing' : 'other';
    let session = null, opened = false, lastTick = null;
    function send(kind, extra = {}) {
        if (!session) return;
        fetch(config.dataset.url, {
            method: 'POST', credentials: 'same-origin', keepalive: true,
            headers: {'Content-Type': 'application/json', 'X-CSRFToken': config.dataset.csrf},
            body: JSON.stringify({kind, key: crypto.randomUUID(), session, page, ...extra}),
        }).catch(() => {});
    }
    function flush() {
        if (lastTick !== null) {
            const seconds = Math.min(60, Math.max(0, (performance.now() - lastTick) / 1000));
            if (seconds > 0) send('zelda_panel_heartbeat', {seconds});
        }
        lastTick = opened && !document.hidden ? performance.now() : null;
    }
    icon?.addEventListener('click', () => {
        if (!session || !opened) session = crypto.randomUUID();
        send('zelda_icon_click');
    });
    panel.addEventListener('shown.bs.offcanvas', () => {
        if (opened) return;
        session = session || crypto.randomUUID();
        opened = true;
        lastTick = document.hidden ? null : performance.now();
        send('zelda_panel_open');
    });
    function close() {
        if (!opened) return;
        flush();
        send('zelda_panel_close');
        opened = false;
        lastTick = null;
        session = null;
    }
    panel.addEventListener('hidden.bs.offcanvas', close);
    document.addEventListener('visibilitychange', flush);
    window.addEventListener('pagehide', close);
    setInterval(flush, 30000);
});

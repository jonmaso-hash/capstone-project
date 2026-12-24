const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');

const source = fs.readFileSync(path.join(__dirname, '../../static/js/launch_telemetry.js'), 'utf8');

function fixture() {
    const handlers = new Map(), sends = [];
    let now = 0, sequence = 0, interval;
    function surface(name, data = {}) {
        return {...data, addEventListener: (event, fn) => handlers.set(`${name}:${event}`, fn)};
    }
    const config = {dataset: {url: '/telemetry/launch/', csrf: 'csrf-test'}};
    const panel = surface('panel'), icon = surface('icon');
    const document = surface('document', {hidden: false,
        getElementById: id => ({'launch-telemetry': config, aiAgentSidebar: panel, 'ai-agent-toggle': icon}[id])});
    const window = surface('window', {crypto: {randomUUID: () => `uuid-${++sequence}`}});
    vm.runInNewContext(source, {document, window, crypto: window.crypto,
        location: {pathname: '/accounts/profile/private-user/?evidence=secret'},
        performance: {now: () => now},
        setInterval: fn => { interval = fn; },
        fetch: (url, options) => { sends.push({url, options, payload: JSON.parse(options.body)}); return Promise.resolve(); },
    });
    handlers.get('document:DOMContentLoaded')();
    return {document, sends, tick: milliseconds => { now += milliseconds; },
        emit: (name, event) => handlers.get(`${name}:${event}`)(), pulse: () => interval()};
}

test('icon, panel opening, heartbeat and close share a session and distinct event keys', () => {
    const f = fixture();
    f.emit('icon', 'click');
    f.emit('panel', 'shown.bs.offcanvas');
    f.tick(30000);
    f.pulse();
    f.tick(10000);
    f.emit('panel', 'hidden.bs.offcanvas');
    const events = f.sends.map(s => s.payload);
    assert.deepEqual(events.map(e => e.kind), ['zelda_icon_click', 'zelda_panel_open', 'zelda_panel_heartbeat', 'zelda_panel_heartbeat', 'zelda_panel_close']);
    assert.equal(new Set(events.map(e => e.session)).size, 1);
    assert.equal(new Set(events.map(e => e.key)).size, events.length);
    assert.deepEqual(events.filter(e => 'seconds' in e).map(e => e.seconds), [30, 10]);
    assert.ok(events.every(e => e.page === 'profile'));
    assert.ok(!JSON.stringify(events).includes('private-user'));
    assert.ok(f.sends.every(s => s.options.headers['X-CSRFToken'] === 'csrf-test' && s.options.keepalive));
});

test('hidden tab time and closed panel time are not counted', () => {
    const f = fixture();
    f.emit('icon', 'click');
    f.emit('panel', 'shown.bs.offcanvas');
    f.tick(5000);
    f.document.hidden = true;
    f.emit('document', 'visibilitychange');
    f.tick(300000);
    f.pulse();
    f.document.hidden = false;
    f.emit('document', 'visibilitychange');
    f.tick(10000);
    f.emit('window', 'pagehide');
    f.tick(30000);
    f.pulse();
    assert.deepEqual(f.sends.filter(s => s.payload.kind === 'zelda_panel_heartbeat').map(s => s.payload.seconds), [5, 10]);
});

test('reopening uses a new session and delayed heartbeats are capped', () => {
    const f = fixture();
    f.emit('icon', 'click');
    f.emit('panel', 'shown.bs.offcanvas');
    f.tick(300000);
    f.pulse();
    f.emit('panel', 'hidden.bs.offcanvas');
    f.emit('icon', 'click');
    f.emit('panel', 'shown.bs.offcanvas');
    const clicks = f.sends.filter(s => s.payload.kind === 'zelda_icon_click');
    assert.notEqual(clicks[0].payload.session, clicks[1].payload.session);
    assert.equal(f.sends.find(s => s.payload.kind === 'zelda_panel_heartbeat').payload.seconds, 60);
});

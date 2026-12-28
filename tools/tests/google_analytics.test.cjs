const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { test } = require('node:test');
const { runInNewContext } = require('node:vm');

const source = readFileSync('static/js/google-analytics.js', 'utf8');
const context = {
    measurementId: 'G-TEST567890',
    pageLocation: 'https://interlinkfoundry.com/explore/',
    pageTitle: 'Explore pitches',
};

function runLoader(navigator = {}) {
    const scripts = [];
    const window = {};
    const document = {
        currentScript: { dataset: context },
        referrer: 'https://example.net/private?data=private#private',
        createElement() { return {}; },
        head: { appendChild(script) { scripts.push(script); } },
    };
    runInNewContext(source, { URL, Date, navigator, window, document, encodeURIComponent });
    return {
        scripts,
        commands: JSON.parse(JSON.stringify((window.dataLayer || []).map(args => Array.from(args)))),
    };
}

test('loads only the Analytics tag and queues a single sanitized pageview', () => {
    const { scripts, commands } = runLoader();
    assert.equal(scripts.length, 1);
    assert.equal(scripts[0].src, 'https://www.googletagmanager.com/gtag/js?id=' + context.measurementId);
    assert.equal(scripts[0].referrerPolicy, 'origin');
    const fields = commands.find(command => command[0] === 'set')[1];
    assert.deepEqual(fields, {
        page_location: context.pageLocation,
        page_title: context.pageTitle,
        page_referrer: 'https://example.net/',
    });
    assert.equal(commands.find(command => command[0] === 'config')[2].send_page_view, false);
    assert.deepEqual(commands.filter(command => command[0] === 'event'), [
        ['event', 'page_view', { send_to: context.measurementId }],
    ]);
    assert.equal(commands[0][2].ad_storage, 'denied');
});

test('browser privacy signals prevent the Google request even with a rendered loader', () => {
    for (const signal of [{globalPrivacyControl: true}, {doNotTrack: '1'}, {doNotTrack: 'yes'}]) {
        assert.deepEqual(runLoader(signal), { scripts: [], commands: [] });
    }
});

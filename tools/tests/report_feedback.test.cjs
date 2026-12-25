const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');

const source = fs.readFileSync(path.join(__dirname, '../../static/js/report_feedback.js'), 'utf8');
const flush = () => new Promise(resolve => setImmediate(resolve));

function fixture(initial = {ready: true, will_use: null, comment: ''}, options = {}) {
    const handlers = new Map(), requests = [], timers = [];
    const storage = options.storage || new Map();
    let fail = false, current = initial;
    const button = value => ({dataset: {vote: value}, attrs: {}, disabled: false,
        setAttribute(name, value) { this.attrs[name] = value; },
        addEventListener(event, handler) { handlers.set(`${value}:${event}`, handler); }});
    const yes = button('yes'), no = button('no'), close = button('close'), skip = button('skip'), submit = {disabled: false};
    const comment = {value: ''}, followUp = {hidden: true}, question = {}, status = {};
    const form = {elements: {comment}, querySelectorAll: () => [yes, no, skip, submit], reportValidity: () => true,
        addEventListener(event, handler) { handlers.set(`form:${event}`, handler); }};
    const widget = {dataset: {url: options.url || '/report/feedback/', viewer: options.viewer || 'user1'}, hidden: true,
        querySelectorAll: selector => selector === '[data-dismiss-feedback]' ? [close, skip] : [yes, no],
        querySelector: selector => ({form, '[data-follow-up]': followUp,
            '[data-follow-up-question]': question, '[data-feedback-status]': status}[selector])};
    const context = {document: {querySelectorAll: () => [widget]},
        sessionStorage: {
            getItem(key) { if (options.blockStorage) throw new Error('Storage disabled'); return storage.get(key); },
            setItem(key, value) { if (options.blockStorage) throw new Error('Storage disabled'); storage.set(key, value); },
        },
        FormData: class extends Map {
            constructor() {
                super([['csrfmiddlewaretoken', 'csrf-test']]);
                if (!comment.disabled) this.set('comment', comment.value);
            }
        },
        setTimeout: fn => timers.push(fn),
        fetch: async (url, options) => {
            requests.push({url, options});
            if (fail) return {ok: false};
            if (options.method === 'POST') {
                current = {ready: true, will_use: options.body.get('will_use'), comment: options.body.get('comment')};
            }
            return {ok: true, json: async () => current};
        },
    };
    vm.runInNewContext(source, context);
    return {widget, yes, no, comment, followUp, question, status, requests, timers, storage,
        click: value => handlers.get(`${value}:click`)(),
        submit: () => handlers.get('form:submit')({preventDefault() {}}),
        fail: () => { fail = true; }, ready: () => { current = {...current, ready: true}; },
        reinitialize: () => vm.runInNewContext(source, context)};
}

test('Yes saves immediately; the matching optional comment saves separately with CSRF', async () => {
    const f = fixture();
    await flush();
    assert.equal(f.widget.hidden, false);
    assert.equal(f.followUp.hidden, true);
    f.click('yes');
    await flush();
    assert.equal(f.yes.attrs['aria-pressed'], 'true');
    assert.equal(f.followUp.hidden, false);
    assert.equal(f.question.textContent, 'What stood out?');
    f.comment.value = 'Clear next steps';
    f.submit();
    await flush();
    const request = f.requests.at(-1);
    assert.equal(request.options.body.get('comment'), 'Clear next steps');
    assert.equal(request.options.body.get('csrfmiddlewaretoken'), 'csrf-test');
    assert.equal(request.options.credentials, 'same-origin');
});

test('No selects the actionable follow-up and reloading restores a saved answer', async () => {
    const f = fixture({ready: true, will_use: 'no', comment: 'More specifics'});
    await flush();
    assert.equal(f.no.attrs['aria-pressed'], 'true');
    assert.equal(f.comment.value, 'More specifics');
    assert.equal(f.question.textContent, 'What would make this report more actionable?');
    f.click('yes');
    await flush();
    assert.equal(f.question.textContent, 'What stood out?');
    assert.equal(f.no.attrs['aria-pressed'], 'false');
});

test('failed saves retain the previous selection and permit retry without a false thank-you', async () => {
    const f = fixture({ready: true, will_use: 'yes', comment: ''});
    await flush();
    f.fail();
    f.click('no');
    await flush();
    assert.equal(f.yes.attrs['aria-pressed'], 'true');
    assert.match(f.status.textContent, /could not be saved/);
    assert.equal(f.no.disabled, false);
});

test('pending reports stay hidden and appear after completion without refreshing', async () => {
    const f = fixture({ready: false, will_use: null, comment: ''});
    await flush();
    assert.equal(f.widget.hidden, true);
    assert.equal(f.timers.length, 1);
    f.ready();
    f.timers.shift()();
    await flush();
    assert.equal(f.widget.hidden, false);
});

test('duplicate script execution and fast double-clicks do not duplicate saves', async () => {
    const f = fixture();
    await flush();
    f.reinitialize();
    assert.equal(f.requests.length, 1);
    f.click('yes');
    f.click('yes');
    await flush();
    assert.equal(f.requests.filter(r => r.options.method === 'POST').length, 1);
});

for (const control of ['close', 'skip']) {
    test(`${control} dismisses without submitting a vote and persists on a revisit in the same tab`, async () => {
        const f = fixture();
        await flush();
        f.click(control);
        assert.equal(f.widget.hidden, true);
        assert.equal(f.requests.filter(r => r.options.method === 'POST').length, 0);
        const revisit = fixture(undefined, {storage: f.storage});
        await flush();
        assert.equal(revisit.widget.hidden, true);
        assert.equal(revisit.requests.length, 0);
    });
}

test('a dismissal is scoped to the current viewer and report', async () => {
    const f = fixture();
    await flush();
    f.click('skip');
    const otherReport = fixture(undefined, {storage: f.storage, url: '/another/report/feedback/'});
    const otherViewer = fixture(undefined, {storage: f.storage, viewer: 'user2'});
    await flush();
    assert.equal(otherReport.widget.hidden, false);
    assert.equal(otherViewer.widget.hidden, false);
});

test('closing a saved Yes does not delete or change the saved response', async () => {
    const f = fixture({ready: true, will_use: 'yes', comment: 'Clear next steps'});
    await flush();
    f.click('close');
    assert.equal(f.requests.filter(r => r.options.method === 'POST').length, 0);
    assert.equal(f.yes.attrs['aria-pressed'], 'true');
    assert.equal(f.comment.value, 'Clear next steps');
});

test('dismissal still works when browser storage is disabled', async () => {
    const f = fixture(undefined, {blockStorage: true});
    await flush();
    assert.equal(f.widget.hidden, false);
    f.click('close');
    assert.equal(f.widget.hidden, true);
    assert.equal(f.requests.filter(r => r.options.method === 'POST').length, 0);
});

const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');

const source = fs.readFileSync(path.join(__dirname, '../../static/js/report_feedback.js'), 'utf8');
const flush = () => new Promise(resolve => setImmediate(resolve));

function fixture(initial = {ready: true, will_use: null, comment: ''}) {
    const handlers = new Map(), requests = [], timers = [];
    let fail = false, current = initial;
    const button = value => ({dataset: {vote: value}, attrs: {}, disabled: false,
        setAttribute(name, value) { this.attrs[name] = value; },
        addEventListener(event, handler) { handlers.set(`${value}:${event}`, handler); }});
    const yes = button('yes'), no = button('no'), submit = {disabled: false};
    const comment = {value: ''}, followUp = {hidden: true}, question = {}, status = {};
    const form = {elements: {comment}, querySelectorAll: () => [yes, no, submit], reportValidity: () => true,
        addEventListener(event, handler) { handlers.set(`form:${event}`, handler); }};
    const widget = {dataset: {url: '/report/feedback/'}, hidden: true,
        querySelectorAll: () => [yes, no],
        querySelector: selector => ({form, '[data-follow-up]': followUp,
            '[data-follow-up-question]': question, '[data-feedback-status]': status}[selector])};
    const context = {document: {querySelectorAll: () => [widget]},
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
    return {widget, yes, no, comment, followUp, question, status, requests, timers,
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

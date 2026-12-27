const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../../static/js/zelda_search.js'), 'utf8');

function setup(...responses) {
    class Element {
        constructor() {
            this.children = [];
            this.handlers = {};
            this.attributes = {};
        }
        addEventListener(name, handler) { this.handlers[name] = handler; }
        append(...children) { this.children.push(...children); }
        replaceChildren(...children) { this.children = children; }
        setAttribute(name, value) { this.attributes[name] = value; }
        removeAttribute(name) { delete this.attributes[name]; }
        focus() {}
    }

    const form = new Element();
    const submit = new Element();
    const status = new Element();
    const matches = new Element();
    const retry = new Element();
    const signIn = new Element();
    const input = {
        q: {value: ' robotics '},
        founders: {checked: false},
        investors: {checked: true},
        bulletins: {checked: false},
        csrfmiddlewaretoken: {value: 'mock-csrf'},
    };
    form.action = '/accounts/search-api/';
    form.dataset = {loginUrl: '/accounts/login/'};
    form.elements = {namedItem: name => input[name]};
    form.querySelector = () => submit;
    form.requestSubmit = () => form.handlers.submit({preventDefault() {}});
    const elements = {
        'zelda-search-form': form,
        'zelda-search-results': new Element(),
        'zelda-search-status': status,
        'zelda-search-matches': matches,
        'zelda-search-retry': retry,
        'zelda-search-sign-in': signIn,
    };
    const requests = [];
    vm.runInNewContext(source, {
        document: {
            getElementById: id => elements[id],
            createElement: () => new Element(),
            activeElement: submit,
        },
        URL, location: {origin: 'https://interlink.example'},
        fetch: async (url, options) => {
            requests.push({url, ...options});
            const {status = 200, data} = responses.shift();
            return {ok: status === 200, status, json: async () => data};
        },
    });
    return {submit, status, matches, retry, signIn, requests, input, search: form.requestSubmit};
}

test('posts JSON and a CSRF token to the rendered route and links safe results', async () => {
    const ui = setup({data: {status: 'success', results: [
        {title: 'Orbit Capital', description: '<img src=bad>', url: '/accounts/profile/orbit/'},
        {title: 'Offsite', url: '//other.example/link'},
    ]}});
    await ui.search();
    const request = ui.requests[0];
    assert.equal(request.url, '/accounts/search-api/');
    assert.equal(request.method, 'POST');
    assert.equal(request.credentials, 'same-origin');
    assert.equal(request.headers['X-CSRFToken'], 'mock-csrf');
    assert.deepEqual(JSON.parse(request.body), {
        q: 'robotics', founders: false, investors: true, bulletins: false,
    });
    assert.equal(ui.matches.children[0].children[1].children[0].href, 'https://interlink.example/accounts/profile/orbit/');
    assert.equal(ui.matches.children[0].children[2].textContent, '<img src=bad>');
    assert.equal(ui.matches.children[1].children[1].children.length, 0);
    assert.equal(ui.status.textContent, '2 results');
});

test('a failed search can be retried without losing the query or showing an API error', async () => {
    const ui = setup({status: 500}, {data: {status: 'success', results: []}});
    await ui.search();
    assert.equal(ui.retry.hidden, false);
    assert.equal(ui.submit.disabled, false);
    assert.match(ui.status.textContent, /Try again or use Smart Filter/);
    await ui.retry.handlers.click();
    assert.equal(ui.input.q.value, ' robotics ');
    assert.equal(ui.requests.length, 2);
    assert.equal(ui.retry.hidden, true);
    assert.match(ui.status.textContent, /^No matches/);
});

test('an expired session offers a sign-in link and an unselected scope makes no request', async () => {
    const ui = setup({status: 403});
    ui.input.investors.checked = false;
    await ui.search();
    assert.equal(ui.requests.length, 0);
    assert.match(ui.status.textContent, /Choose at least one/);
    ui.input.investors.checked = true;
    await ui.search();
    assert.equal(ui.signIn.hidden, false);
    assert.equal(ui.signIn.href, '/accounts/login/');
});

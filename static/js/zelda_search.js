(() => {
    const form = document.getElementById('zelda-search-form');
    if (!form) return;

    const query = form.elements.namedItem('q');
    const submit = form.querySelector('button[type="submit"]');
    const results = document.getElementById('zelda-search-results');
    const status = document.getElementById('zelda-search-status');
    const matches = document.getElementById('zelda-search-matches');
    const retry = document.getElementById('zelda-search-retry');
    const signIn = document.getElementById('zelda-search-sign-in');

    function renderMatch(item) {
        const row = document.createElement('li');
        row.className = 'list-group-item px-0';
        const kind = document.createElement('span');
        kind.className = 'small text-muted d-block';
        kind.textContent = item.type || 'Match';
        const heading = document.createElement('h3');
        heading.className = 'h6 mb-1';
        let link;
        if (typeof item.url === 'string' && item.url.startsWith('/')) {
            const url = new URL(item.url, location.origin);
            if (url.origin === location.origin) {
                link = document.createElement('a');
                link.href = url.href;
            }
        }
        (link || heading).textContent = item.title || 'Search result';
        if (link) heading.append(link);
        const description = document.createElement('p');
        description.className = 'small mb-0';
        description.textContent = item.description || '';
        row.append(kind, heading, description);
        return row;
    }

    form.addEventListener('submit', async event => {
        event.preventDefault();
        if (submit.disabled) return;

        retry.hidden = true;
        signIn.hidden = true;
        matches.replaceChildren();
        const q = query.value.trim();
        if (!q) {
            status.textContent = 'Enter a name or keyword.';
            query.focus();
            return;
        }

        const scopes = Object.fromEntries(['founders', 'investors', 'bulletins'].map(
            name => [name, form.elements.namedItem(name).checked],
        ));
        if (!Object.values(scopes).some(Boolean)) {
            status.textContent = 'Choose at least one place to search.';
            return;
        }

        status.textContent = 'Searching…';
        submit.disabled = true;
        results.setAttribute('aria-busy', 'true');
        try {
            const response = await fetch(form.action, {
                method: 'POST',
                credentials: 'same-origin',
                headers: {
                    'Accept': 'application/json',
                    'Content-Type': 'application/json',
                    'X-CSRFToken': form.elements.namedItem('csrfmiddlewaretoken').value,
                },
                body: JSON.stringify({q, ...scopes}),
            });
            if (response.status === 401 || response.status === 403) {
                status.textContent = 'Refresh this page or sign in again to continue searching.';
                signIn.href = form.dataset.loginUrl;
                signIn.hidden = false;
                return;
            }
            if (!response.ok) throw new Error('Search request failed');
            const data = await response.json();
            if (data.status !== 'success' || !Array.isArray(data.results)) throw new Error('Unexpected result');
            matches.replaceChildren(...data.results.map(renderMatch));
            const count = data.results.length;
            status.textContent = count
                ? `${count} result${count === 1 ? '' : 's'}`
                : 'No matches. Try a shorter name, a different keyword, or Smart Filter.';
        } catch {
            status.textContent = 'Search is temporarily unavailable. Try again or use Smart Filter.';
            retry.hidden = false;
        } finally {
            results.removeAttribute('aria-busy');
            submit.disabled = false;
            if (document.activeElement === document.body) {
                (retry.hidden ? query : retry).focus();
            }
        }
    });

    retry.addEventListener('click', () => form.requestSubmit());
})();

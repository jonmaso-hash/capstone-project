(() => {
    'use strict';
    document.querySelectorAll('[data-report-feedback]').forEach(widget => {
        if (widget.dataset.initialized) return;
        widget.dataset.initialized = 'true';
        const dismissalKey = `interlink-report-feedback:${widget.dataset.viewer}:${widget.dataset.url}`;
        let dismissed = false;
        try { dismissed = sessionStorage.getItem(dismissalKey) === '1'; } catch (_) { /* Storage may be disabled. */ }
        if (dismissed) return;
        const form = widget.querySelector('form');
        const buttons = [...widget.querySelectorAll('[data-vote]')];
        const comment = form.elements.comment;
        const followUp = widget.querySelector('[data-follow-up]');
        const question = widget.querySelector('[data-follow-up-question]');
        const status = widget.querySelector('[data-feedback-status]');
        let vote = null;
        let saving = false;
        let polls = 0;

        widget.querySelectorAll('[data-dismiss-feedback]').forEach(button => button.addEventListener('click', () => {
            dismissed = true;
            widget.hidden = true;
            try { sessionStorage.setItem(dismissalKey, '1'); } catch (_) { /* Still dismiss on this page. */ }
        }));

        function showVote(value) {
            vote = value;
            buttons.forEach(button => button.setAttribute('aria-pressed', String(button.dataset.vote === vote)));
            followUp.hidden = !vote;
            question.textContent = vote === 'no' ? 'What would make this report more actionable?' : 'What stood out?';
        }

        async function load() {
            if (dismissed) return;
            try {
                const response = await fetch(widget.dataset.url, {credentials: 'same-origin', headers: {Accept: 'application/json'}});
                if (!response.ok) return;
                const data = await response.json();
                if (dismissed) return;
                if (!data.ready) {
                    if (++polls < 60) setTimeout(load, 5000);
                    return;
                }
                showVote(data.will_use);
                comment.value = data.comment;
                status.textContent = vote ? 'Thanks for your feedback.' : '';
                widget.hidden = false;
            } catch (_) {
                // Feedback availability must never interrupt reading a report.
            }
        }

        async function save(nextVote, withComment) {
            if (saving) return;
            saving = true;
            form.querySelectorAll('button').forEach(button => { button.disabled = true; });
            status.textContent = 'Saving…';
            const body = new FormData(form);
            comment.disabled = true;
            body.set('will_use', nextVote);
            // Switching an answer starts the corresponding optional follow-up afresh.
            if (!withComment) body.set('comment', '');
            try {
                const response = await fetch(widget.dataset.url, {
                    method: 'POST', credentials: 'same-origin', body,
                    headers: {Accept: 'application/json'},
                });
                if (!response.ok) throw new Error('save failed');
                const data = await response.json();
                showVote(data.will_use);
                comment.value = data.comment;
                status.textContent = 'Thanks for your feedback.';
            } catch (_) {
                status.textContent = 'Your feedback could not be saved. Please try again.';
            } finally {
                saving = false;
                comment.disabled = false;
                form.querySelectorAll('button').forEach(button => { button.disabled = false; });
            }
        }
        buttons.forEach(button => button.addEventListener('click', () => save(button.dataset.vote, button.dataset.vote === vote)));
        form.addEventListener('submit', event => {
            event.preventDefault();
            if (vote && form.reportValidity()) save(vote, true);
        });
        load();
    });
})();

(() => {
    const { measurementId, pageLocation, pageTitle } = document.currentScript.dataset;
    if (navigator.globalPrivacyControl === true ||
        ['1', 'yes'].includes(navigator.doNotTrack) ||
        window.doNotTrack === '1') {
        return;
    }

    let referrer = '';
    if (document.referrer) {
        const url = new URL(document.referrer);
        if (url.protocol === 'https:' || url.protocol === 'http:') {
            referrer = url.origin + '/';
        }
    }

    window.dataLayer = window.dataLayer || [];
    function gtag() {
        window.dataLayer.push(arguments);
    }

    // This loader only renders after opt-in. Leave advertising consent off.
    gtag('consent', 'default', {
        analytics_storage: 'granted',
        ad_storage: 'denied',
        ad_user_data: 'denied',
        ad_personalization: 'denied',
    });
    gtag('js', new Date());
    gtag('set', {
        page_location: pageLocation,
        page_title: pageTitle,
        page_referrer: referrer,
    });
    gtag('config', measurementId, {
        send_page_view: false,
        allow_google_signals: false,
        allow_ad_personalization_signals: false,
        cookie_domain: 'none',
        cookie_flags: 'SameSite=Lax;Secure',
        cookie_expires: 31536000,
    });
    gtag('event', 'page_view', { send_to: measurementId });

    const tag = document.createElement('script');
    tag.async = true;
    tag.referrerPolicy = 'origin';
    tag.src = 'https://www.googletagmanager.com/gtag/js?id=' + encodeURIComponent(measurementId);
    document.head.appendChild(tag);
})();

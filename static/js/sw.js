const CACHE_NAME = 'cbs-3icell-v10';
const PRECACHE_ASSETS = [
    '/pwa-launch',
    '/',
    '/offline',
    '/static/css/portal-bundle.min.css',
    '/static/js/portal-bundle.min.js',
    '/static/css/style.css',
    '/static/css/app-layout.css',
    '/static/css/responsive-suite.css',
    '/static/js/main.js',
    '/static/js/offline-notifications.js',
    '/static/images/cbs_official_seal.png',
    '/static/images/campus.jpeg?v=20261126',
    '/static/images/logo_crest.png',
    '/static/images/logo1.png',
    '/static/images/logo-192.png',
    '/static/images/logo-512.png',
    '/static/images/logo-maskable-512.png',
    '/static/images/apple-touch-icon.png',
    '/static/vendor/phosphor/regular/style.css',
    '/static/vendor/phosphor/bold/style.css',
    '/static/vendor/phosphor/fill/style.css',
    '/static/vendor/phosphor/duotone/style.css'
];

self.addEventListener('install', (event) => {
    self.skipWaiting();
    event.waitUntil(
        caches.open(CACHE_NAME).then((cache) =>
            Promise.allSettled(
                PRECACHE_ASSETS.map((url) =>
                    cache.add(new Request(url, { cache: 'reload' })).catch(() => null)
                )
            )
        )
    );
});

self.addEventListener('activate', (event) => {
    event.waitUntil(
        caches.keys().then((keys) =>
            Promise.all(
                keys.map((key) => {
                    if (key !== CACHE_NAME) return caches.delete(key);
                })
            )
        )
    );
    self.clients.claim();
});

self.addEventListener('fetch', (event) => {
    if (event.request.method !== 'GET') return;
    const reqUrl = new URL(event.request.url);
    if (
        !event.request.url.startsWith(self.location.origin) &&
        !reqUrl.hostname.includes('fonts.googleapis.com') &&
        !reqUrl.hostname.includes('fonts.gstatic.com')
    ) {
        return;
    }

    // 1. Instant <20ms Cache-First + background refresh for PWA launch shell
    if (reqUrl.pathname === '/pwa-launch') {
        event.respondWith(
            caches.open(CACHE_NAME).then((cache) =>
                cache.match('/pwa-launch').then((cached) => {
                    const networkFetch = fetch(event.request)
                        .then((resp) => {
                            if (resp && resp.status === 200) {
                                cache.put('/pwa-launch', resp.clone());
                            }
                            return resp;
                        })
                        .catch(() => cached);
                    return cached || networkFetch;
                })
            )
        );
        return;
    }

    // 2. Keep SW & Web Manifest always fresh + never intercept API calls
    if (reqUrl.pathname === '/sw.js' || reqUrl.pathname === '/static/js/sw.js' || reqUrl.pathname === '/static/manifest.json') {
        event.respondWith(fetch(event.request).catch(() => caches.match(event.request)));
        return;
    }
    if (reqUrl.pathname.startsWith('/api/')) {
        return;
    }

    // 3. Static assets (CSS, JS, images, vendor fonts): Stale-While-Revalidate for instant speed
    if (
        event.request.method === 'GET' &&
        (reqUrl.pathname.startsWith('/static/css/') ||
         reqUrl.pathname.startsWith('/static/js/') ||
         reqUrl.pathname.startsWith('/static/images/') ||
         reqUrl.pathname.startsWith('/static/vendor/'))
    ) {
        event.respondWith(
            caches.open(CACHE_NAME).then((cache) =>
                cache.match(event.request, { ignoreSearch: false }).then((cached) => {
                    const revalidate = fetch(event.request)
                        .then((networkResp) => {
                            if (networkResp && networkResp.status === 200) {
                                cache.put(event.request, networkResp.clone());
                            }
                            return networkResp;
                        })
                        .catch(() => cached);
                    return cached || revalidate;
                })
            )
        );
        return;
    }

    // 4. HTML page navigations: live network-first with offline fallback
    if (event.request.mode === 'navigate') {
        event.respondWith(
            fetch(event.request).catch(() =>
                caches.match(event.request).then((response) => response || caches.match('/offline'))
            )
        );
        return;
    }
});


// ── Web Push / FCM Event Listener (Receives notifications when app/tab is closed) ──
function sanitizeSwPath(rawUrl) {
    try {
        const s = String(rawUrl || '/').trim();
        if (!s || s.startsWith('//') || s.startsWith('\\\\')) return '/';
        if (s.startsWith('/')) return s;
        const parsed = new URL(s, self.location.origin);
        if (parsed.origin === self.location.origin) {
            return parsed.pathname + parsed.search + parsed.hash;
        }
    } catch (_) {}
    return '/';
}

self.addEventListener('push', (event) => {
    let raw = {};
    if (event.data) {
        try {
            raw = event.data.json() || {};
        } catch (e) {
            raw = { body: event.data.text() };
        }
    }

    const notif = raw.notification || {};
    const dataObj = raw.data || {};
    const title = notif.title || raw.title || dataObj.title || 'CBS Placement Cell (3i-cell)';
    const body = notif.body || raw.body || dataObj.body || 'New verified placement circular or opportunity released.';
    const icon = notif.icon || raw.icon || '/static/images/cbs_official_seal.png';
    const badge = notif.badge || raw.badge || '/static/images/logo-192.png';
    const targetPath = sanitizeSwPath(
        (raw.fcmOptions && raw.fcmOptions.link) ||
        (notif.click_action) ||
        dataObj.link ||
        dataObj.url ||
        raw.url ||
        '/'
    );
    const pushTag = raw.tag || dataObj.tag || 'cbs-3icell-push';

    const options = {
        body: body,
        icon: icon,
        badge: badge,
        tag: pushTag,
        renotify: true,
        vibrate: [100, 50, 100],
        data: {
            url: targetPath,
            notif_type: dataObj.type || 'general'
        },
        actions: [
            { action: 'explore', title: 'Open Portal' }
        ]
    };

    event.waitUntil(
        self.registration.showNotification(title, options)
    );
});

// ── Notification Click Handler (Opens relevant destination on user click) ────
self.addEventListener('notificationclick', (event) => {
    event.notification.close();
    const targetUrl = sanitizeSwPath(
        (event.notification.data && event.notification.data.url) ? event.notification.data.url : '/'
    );

    event.waitUntil(
        clients.matchAll({ type: 'window', includeUncontrolled: true }).then((clientList) => {
            for (const client of clientList) {
                if (client.url && client.url.startsWith(self.location.origin) && 'focus' in client) {
                    if ('navigate' in client) {
                        return client.navigate(targetUrl).then(() => client.focus()).catch(() => client.focus());
                    }
                    return client.focus();
                }
            }
            if (clients.openWindow) {
                return clients.openWindow(self.location.origin + targetUrl);
            }
        })
    );
});

const CACHE = 'slotnow-public-v5-app1';
const ASSETS = [
  '/static/images/brand/slotnow-logo.png',
  '/static/images/brand/slotnow-symbol.png',
  '/static/images/brand/slotnow-logo-full.png',
  '/static/images/brand/favicon-32x32.png',
  '/static/images/brand/icon-192.png',
  '/static/images/brand/icon-512.png',
  '/static/icon.svg',
  '/static/css/next.css',
  '/static/css/premium.css',
  '/static/css/app-mobile.css',
  '/static/js/app-mobile.js',
  '/static/offline.html'
];
self.addEventListener('install', e => {
  self.skipWaiting();
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(ASSETS)));
});
self.addEventListener('activate', e => {
  e.waitUntil(
    caches.keys().then(keys =>
      Promise.all(keys.filter(k => k.startsWith('slotnow-public-') && k !== CACHE).map(k => caches.delete(k)))
    ).then(() => self.clients.claim())
  );
});
self.addEventListener('fetch', e => {
  if (e.request.method !== 'GET' || new URL(e.request.url).origin !== self.location.origin) return;
  if (e.request.mode === 'navigate') {
    e.respondWith(fetch(e.request).catch(() => caches.match('/static/offline.html')));
  } else if (ASSETS.includes(new URL(e.request.url).pathname)) {
    e.respondWith(caches.match(e.request).then(r => r || fetch(e.request)));
  }
});

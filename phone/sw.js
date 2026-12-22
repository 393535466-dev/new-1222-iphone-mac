const CACHE = 'phonemac-rebuild.v1-static-21-release-1400';
const ASSETS = ['/', '/index.html', '/style.css', '/app.mjs', '/core.mjs', '/interaction.mjs', '/keyboard.mjs', '/inline-keyboard.mjs', '/pinyin-client.mjs', '/pinyin-worker.mjs', '/pinyin-engine.mjs', '/pinyin-data/dict.json', '/apps.mjs', '/voice.mjs', '/app-placeholder.svg', '/pcm-worklet.js', '/icon.svg', '/icon-192.png', '/icon-512.png', '/apple-touch-icon.png', '/manifest.webmanifest', '/offline.html'];
self.addEventListener('install', event => { event.waitUntil(caches.open(CACHE).then(cache => cache.addAll(ASSETS)).then(() => self.skipWaiting())); });
self.addEventListener('activate', event => { event.waitUntil(caches.keys().then(keys => Promise.all(keys.filter(key => key.startsWith('phonemac-rebuild.v1-static-') && key !== CACHE).map(key => caches.delete(key)))).then(() => self.clients.claim())); });
self.addEventListener('fetch', event => {
  const url = new URL(event.request.url);
  if (event.request.method !== 'GET' || url.origin !== self.location.origin || url.pathname.startsWith('/api/') || url.pathname === '/ws' || !ASSETS.includes(url.pathname)) return;
  event.respondWith(fetch(event.request).then(response => { if (response.ok) { const copy = response.clone(); caches.open(CACHE).then(cache => cache.put(new Request(url.pathname),copy)); } return response; }).catch(async () => (await caches.match(url.pathname)) || (event.request.mode === 'navigate' ? caches.match('/offline.html') : Response.error())));
});

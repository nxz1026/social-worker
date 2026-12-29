/* 社工工作台 PWA 离线壳：仅缓存 /app/ 静态资源，/sw-api/ 永不缓存。 */
const CACHE_NAME = 'sw-app-shell-v1';
const SHELL_URLS = ['/app/', '/app/manifest.json'];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches
      .open(CACHE_NAME)
      .then((cache) => cache.addAll(SHELL_URLS))
      .catch(() => undefined)
      .then(() => self.skipWaiting()),
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) => Promise.all(keys.filter((key) => key !== CACHE_NAME).map((key) => caches.delete(key))))
      .then(() => self.clients.claim()),
  );
});

async function networkFirst(request) {
  const cache = await caches.open(CACHE_NAME);
  try {
    const response = await fetch(request);
    if (response && response.ok) {
      cache.put(request, response.clone()).catch(() => undefined);
    }
    return response;
  } catch (err) {
    const cached = await cache.match(request);
    if (cached) return cached;
    const shell = await cache.match('/app/');
    if (shell) return shell;
    const index = await cache.match('/app/index.html');
    if (index) return index;
    throw err;
  }
}

async function cacheFirst(request) {
  const cache = await caches.open(CACHE_NAME);
  const cached = await cache.match(request);
  if (cached) return cached;
  const response = await fetch(request);
  if (response && response.ok) {
    cache.put(request, response.clone()).catch(() => undefined);
  }
  return response;
}

self.addEventListener('fetch', (event) => {
  const request = event.request;
  if (request.method !== 'GET') return;

  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;

  // 接口请求绝对不缓存
  if (url.pathname.startsWith('/sw-api/')) {
    event.respondWith(fetch(request));
    return;
  }

  // HTML / 导航：network-first
  if (
    request.mode === 'navigate' ||
    request.destination === 'document' ||
    url.pathname === '/app/' ||
    url.pathname === '/app' ||
    url.pathname.endsWith('.html')
  ) {
    event.respondWith(networkFirst(request));
    return;
  }

  // 静态资源：cache-first
  if (
    url.pathname.startsWith('/app/assets/') ||
    url.pathname.startsWith('/app/mascot/') ||
    url.pathname === '/app/manifest.json'
  ) {
    event.respondWith(cacheFirst(request));
  }
});

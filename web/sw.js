/* 社工工作台 PWA 离线壳：仅缓存无查询串的 /app/assets/ 哈希资源，/api/ 与 /sw-api/ 永不拦截缓存。 */
const CACHE_NAME = 'sw-shegong-v2';
const SHELL_URLS = ['/app/', '/app/manifest.json'];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches
      .open(CACHE_NAME)
      .then((cache) => cache.addAll(SHELL_URLS))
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

async function networkFirst(request, cacheable) {
  const cache = await caches.open(CACHE_NAME);
  try {
    const response = await fetch(request);
    if (cacheable && response && response.ok && response.type === 'basic') {
      cache.put(request, response.clone()).catch(() => undefined);
    }
    return response;
  } catch (err) {
    const cached = await cache.match(request);
    if (cached) return cached;
    if (request.mode === 'navigate' || request.destination === 'document') {
      const shell = await cache.match('/app/');
      if (shell) return shell;
      const index = await cache.match('/app/index.html');
      if (index) return index;
    }
    throw err;
  }
}

async function cacheFirst(request) {
  const cache = await caches.open(CACHE_NAME);
  const cached = await cache.match(request);
  if (cached) return cached;
  const response = await fetch(request);
  if (response && response.ok && response.type === 'basic') {
    cache.put(request, response.clone()).catch(() => undefined);
  }
  return response;
}

self.addEventListener('fetch', (event) => {
  const request = event.request;
  if (request.method !== 'GET') return;

  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;

  // 接口请求直通网络，永不拦截/缓存
  if (url.pathname.startsWith('/sw-api/') || url.pathname.startsWith('/api/')) {
    return;
  }

  const hasQuery = Boolean(url.search);

  // HTML / 导航：network-first（带查询串如 ?code= 的 URL 不写入缓存）
  if (
    request.mode === 'navigate' ||
    request.destination === 'document' ||
    url.pathname === '/app/' ||
    url.pathname === '/app' ||
    url.pathname.endsWith('.html')
  ) {
    event.respondWith(networkFirst(request, !hasQuery));
    return;
  }

  // 带哈希的静态构建产物（无查询串）：cache-first
  if (!hasQuery && url.pathname.startsWith('/app/assets/')) {
    event.respondWith(cacheFirst(request));
    return;
  }

  // 未带哈希的静态资源（图标、manifest 等）：network-first
  if (
    !hasQuery &&
    (url.pathname.startsWith('/app/mascot/') || url.pathname === '/app/manifest.json')
  ) {
    event.respondWith(networkFirst(request, true));
  }
});

/* Cross-origin isolation shim for static hosts (GitHub Pages cannot set COOP/COEP headers).
   Stockfish's multithreaded WASM build needs SharedArrayBuffer, which needs isolation.
   As a page script it registers itself as a service worker and reloads once; as a service
   worker it adds the two headers to every response. */
(() => {
  if (typeof window === 'undefined') {
    self.addEventListener('install', () => self.skipWaiting());
    self.addEventListener('activate', (e) => e.waitUntil(self.clients.claim()));
    self.addEventListener('fetch', (e) => {
      const r = e.request;
      if (r.cache === 'only-if-cached' && r.mode !== 'same-origin') return;
      e.respondWith(
        fetch(r).then((res) => {
          if (res.status === 0) return res;
          const h = new Headers(res.headers);
          h.set('Cross-Origin-Embedder-Policy', 'require-corp');
          h.set('Cross-Origin-Opener-Policy', 'same-origin');
          return new Response(res.body, { status: res.status, statusText: res.statusText, headers: h });
        }).catch((err) => { console.error(err); return Response.error(); }),
      );
    });
  } else {
    const src = document.currentScript && document.currentScript.src;
    if (window.crossOriginIsolated || !('serviceWorker' in navigator) || !src) return;
    navigator.serviceWorker.register(src).then((reg) => {
      reg.addEventListener('updatefound', () => location.reload());
      if (reg.active && !navigator.serviceWorker.controller) location.reload();
    }).catch((e) => console.warn('coi service worker failed', e));
  }
})();

/* LeaseFlow TH — Minimal PDPA-Safe Service Worker
 *
 * CRITICAL SECURITY / PDPA INVARIANTS (MASTER_RULES.md):
 * 1. NEVER cache any request whose path starts with /api/
 * 2. NEVER cache any URL containing X-Amz-Signature=, token=, sign_token=, or signer_token=
 * 3. NEVER cache non-GET requests or requests carrying Authorization / X-Signer-Token headers
 * 4. NEVER cache cross-origin storage URLs (Supabase / R2 signed URLs)
 * 5. Only cache the minimal static App Shell assets for PWA installability.
 */

const SHELL_CACHE = "leaseflow-shell-v2";
const ALLOWED_SHELL_PATHS = new Set([
  "/",
  "/static/manifest.json",
  "/static/icon-192.png",
  "/static/icon-512.png",
]);

function isSensitiveOrUncacheable(request, url) {
  if (request.method !== "GET") return true;

  // Never touch cross-origin requests (e.g. Supabase/R2 Signed URLs, external CDNs)
  if (url.origin !== self.location.origin) return true;

  // Strictly bypass all API endpoints
  if (url.pathname.startsWith("/api/")) return true;

  // Never cache private PDFs or uploaded image files (check both pathname and full URL)
  const pathLower = url.pathname.toLowerCase();
  const fullUrlLower = url.href.toLowerCase();
  if (
    pathLower.endsWith(".pdf") ||
    fullUrlLower.includes(".pdf") ||
    pathLower.endsWith(".jpg") ||
    pathLower.endsWith(".jpeg") ||
    pathLower.endsWith(".webp") ||
    pathLower.endsWith(".heic") ||
    pathLower.endsWith(".heif")
  ) {
    return true;
  }

  // Strictly bypass any signed URL or token-bearing query parameters (PDPA protection)
  if (
    fullUrlLower.includes("x-amz-signature=") ||
    fullUrlLower.includes("token=") ||
    fullUrlLower.includes("sign_token=") ||
    fullUrlLower.includes("signer_token=") ||
    fullUrlLower.includes("signature=")
  ) {
    return true;
  }

  // Never cache authenticated requests
  if (
    request.headers.has("Authorization") ||
    request.headers.has("X-Signer-Token")
  ) {
    return true;
  }

  return false;
}

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches
      .open(SHELL_CACHE)
      .then((cache) => cache.addAll(Array.from(ALLOWED_SHELL_PATHS)))
      .catch(() => {})
      .then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) =>
        Promise.all(
          keys
            .filter((key) => key !== SHELL_CACHE)
            .map((key) => caches.delete(key))
        )
      )
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const { request } = event;
  let url;
  try {
    url = new URL(request.url);
  } catch {
    return;
  }

  // Absolute PDPA bypass: let the browser fetch directly with zero cache interaction
  if (isSensitiveOrUncacheable(request, url)) {
    return;
  }

  // Only handle explicitly whitelisted App Shell paths (without sensitive query params)
  if (!ALLOWED_SHELL_PATHS.has(url.pathname) || url.search.length > 0) {
    return;
  }

  // Network-first for root HTML so deploys appear immediately; fallback to cache offline
  if (url.pathname === "/") {
    event.respondWith(
      fetch(request)
        .then((response) => {
          if (
            response &&
            response.ok &&
            response.type === "basic" &&
            !(response.headers.get("cache-control") || "").includes("no-store")
          ) {
            const copy = response.clone();
            caches.open(SHELL_CACHE).then((cache) => cache.put("/", copy)).catch(() => {});
          }
          return response;
        })
        .catch(() => caches.match("/"))
    );
    return;
  }

  // Cache-first for static manifest & icons
  event.respondWith(
    caches.match(request).then((cached) => {
      if (cached) return cached;
      return fetch(request).then((response) => {
        if (response && response.ok && response.type === "basic") {
          const copy = response.clone();
          caches.open(SHELL_CACHE).then((cache) => cache.put(request, copy)).catch(() => {});
        }
        return response;
      });
    })
  );
});

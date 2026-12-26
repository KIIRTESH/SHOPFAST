# SHOPFAST — Stage 8 Offline & Store-Network Readiness

---

## 1. Local LAN Operation vs Disconnected Browser

- **Supermarket Local-Network (LAN) Mode (no external WAN internet):** If SHOPFAST backend + PostgreSQL run on an in-store local server/LAN, browsers connect to that LAN host cleanly. With Stage 8 bundling `/static/vendor/html5-qrcode.min.js`, cold-start loading works with **zero external internet**.
- **True Disconnected Client (no LAN & no server reachable):** Not supported as full offline PWA/IndexedDB checkout — SHOPFAST requires the backend for authoritative prices, stock reservation, demo payment settlement, and counter assignment. Disconnected browsers display the clear offline banner (`"Offline — check your connection. Changes will sync when you are back online."`) and keep client cart state visible without fabricating server orders.

## 2. External CDN & Runtime Dependency Audit

| Asset | Previous Source | Stage 8 Status | Offline Behavior |
|---|---|---|---|
| `html5-qrcode@2.3.8` (`index.html`, `staff.html`) | `unpkg.com` + `jsdelivr` | **Bundled locally** at [frontend/vendor/html5-qrcode.min.js](file:///home/kiirtesh/SHOPFAST/shopfast/frontend/vendor/html5-qrcode.min.js) (`367 KB`, Apache-2.0) | Loads from `/static/vendor/html5-qrcode.min.js` first; **verified `PASS` in offline sandbox without route mocking**. |
| `qrcodejs@1.0.0` (`index.html`) | `cdn.jsdelivr.net` | Added `defer` (non-blocking) | Fast-Pass QR uses authenticated backend `/api/v1/orders/{n}/qr-image` (`segno`/`qrcode[pil]` PNG) — works **100% offline**. |
| `JsBarcode@3.11.6`, `canvas-confetti@1.9.3` | `cdn.jsdelivr.net` | Added `defer` (non-blocking) | Visual enhancements only; guarded by `if (window.JsBarcode)` / `if (window.confetti)` so offline cold-start never throws JS errors. |
| Google Fonts (`Plus Jakarta Sans`, `JetBrains Mono`) | `fonts.googleapis.com` | External non-blocking `<link>` | Falls back cleanly to system `-apple-system, BlinkMacSystemFont, sans-serif` / `monospace`. |
| `?decoder=wasm` opt-in polyfill (`index.html`) | `cdn.jsdelivr.net` (`barcode-detector@3.2.5`) | Opt-in URL flag only | Default mode uses native `BarcodeDetector` (Android/Chrome) or bundled local `html5-qrcode` JS (works offline). |

## 3. Verification Summary

- Verified in Playwright headless Chromium inside the outbound-network-blocked sandbox (**zero CDN interception**): `customerHtml5QrcodeLoadedNoIntercept: true`, `staffHtml5QrcodeLoadedNoIntercept: true`, `cameraStartedLocalOffline: true`, manual barcode entry, refresh recovery, Demo Payment, Fast-Pass QR/Barcode display, Staff verification, and Admin management all succeeded with zero page errors (`pageErrors: []`).
- Real supermarket LAN / spotty aisle Wi-Fi behavior remains to be tested physically by the owner ([manual_device_testing.md](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage8/manual_device_testing.md)).

# Offline, External Asset & Barcode Scanner Audit (Stages 1–10)

---

## 1. Local Offline Operation vs External Dependency Audit

| Frontend Asset | Source in Repo | When Loaded | Behaviour When Public Internet Is Blocked | Risk Level |
|---|---|---|---|---|
| **Barcode Camera Decoder** | `/static/vendor/html5-qrcode.min.js` (`frontend/vendor/html5-qrcode.min.js`, local first; CDN fallback only if local unavailable) | Synchronous `<script>` on `/shop` and `/staff` | **`PASS`:** Verified loaded locally in Chrome (`hasHtml5QrcodeLocal: true`) with zero external internet access. | **Low** |
| **Customer Fast-Pass QR Code** | Backend `/api/v1/orders/{n}/qr-image` & `/api/v1/customer/orders/{n}/qr-image` (PNG) + `defer` `qrcodejs` | Fast-Pass modal / History detail | Degrades cleanly: `qrcodejs` CDN unavailable does not break Checkout or Exit Pass because server PNG QR + crisp CSS/DOM token code render independently. | **Low** |
| **Linear Barcodes** | `defer` `jsbarcode@3.11.6` + SVG fallback `generateSvgBarcode()` | Demo Shelf / Receipt barcode | Falls back to built-in SVG bar renderer + numeric order code (`renderCustomerBarcode`). | **Low** |
| **Celebration Confetti & Fonts** | `defer` `canvas-confetti` + Google Fonts `Plus Jakarta Sans` / `JetBrains Mono` | Cleared screen / initial style | Clean `window.confetti` guard; OS sans/monospace font stack fallback applies seamlessly with zero layout breakage. | **Negligible** |
| **Opt-in WASM Polyfill (`?decoder=wasm`)** | External `cdn.jsdelivr.net/npm/barcode-detector@3.2.5/dist/iife/polyfill.js` | Loaded ONLY when URL explicitly sets `?decoder=wasm` | If unreachable offline, scanner falls back cleanly to bundled `Html5Qrcode` JS decoder. | **Low** |

> **Important Distinction (`BUG-IND-010` & Offline Boundaries):**  
> - **LAN / Local Server Without Internet (`SUPPORTED`):** Customer `/shop`, `/staff`, `/admin`, cart operations, manual scanning, simulated payments, and server-rendered QR PNGs operate cleanly on local LAN/localhost without external internet.  
> - **Completely Disconnected Device Without Server (`NOT SUPPORTED`):** Offline shoppers cannot fetch live server catalog/prices, hold stock reservations, or confirm payments; `#offlineBanner` warns users when offline (`navigator.onLine === false`) and `rehydrateCart()` resyncs upon reconnect.

---

## 2. Barcode Formats & Seed Catalog Check

- **Scanner Decoder Configuration (`frontend/index.html:6465–6473`):** Explicitly enables `EAN_13`, `EAN_8`, `UPC_A`, `UPC_E`, `CODE_128`, `CODE_39`, `QR_CODE`.
- **Manual Barcode Entry:** Present on scanner screen (`#manualBarcodeInput`), triggers live server lookup with duplicate debounce, unknown-barcode feedback card (`unknownBarcodeHandled: true`), out-of-stock block, camera stop cleanly upon navigation (`scannerCleanedUpOnLeave: true`).
- **Seed Catalog Format Audit (`SEED_PRODUCTS`, 23 items):** `15` are 13-digit barcodes, `8` are 12-digit; **`13` pass strict GS1 check digits and `10` fail strict GS1 check digits (`BUG-IND-010`)**. Physical retail packaging used in a store pilot must use verified catalog SKUs with real printed barcodes.

---

## 3. Physical Hardware Checklist (`ALL HARDWARE ITEMS CURRENTLY NOT TESTED`)

> **Rule:** Headless Chromium fake-camera & synthetic tests (`SIMULATED`) **never** replace physical hardware testing. Record model, OS/browser version, and pass/fail on site before pilot admission:

- [ ] **iPhone Safari (`/shop?scandebug=1`):** Verify `Start Scanning` user-tap gesture, inline `playsinline` video, sharp rear camera autofocus at `15–25cm`, `?decoder=wasm` A/B speed, permission deny (`Settings > Safari` prompt), lock/background `Resume`, `EAN-13`/`EAN-8`/`UPC-A`/`UPC-E`, Demo Pay -> Exit Clearance.
- [ ] **iPhone Home-Screen PWA:** Verify camera access vs Safari fallback notice and persistent cart across app restart.
- [ ] **Android Chrome & Samsung Internet + Android PWA:** Verify main rear lens selection (no blurry ultra-wide lens), `🔄` camera switch, `⚡` torch, tab switch stops LED/track immediately, keyboard does not obscure manual input or CTAs.
- [ ] **USB & Bluetooth HID Barcode Scanners (`/staff`):** Scan `20+` items continuously inside and outside `#manualBarcodeInput` verifying zero clipped digits under `150ms` inter-key timer and accurate discrepancy detection.
- [ ] **Supermarket Lighting & Weak Wi-Fi:** Scan curved metal cans / glossy bottles / pouches under fluorescent aisles and walk through corner dead zones (`Airplane mode 10s -> reconnect`) confirming zero lost cart lines.

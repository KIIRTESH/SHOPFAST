# SHOPFAST — Stage 9 Physical-Device Acceptance Matrix

> **Baseline Classification Rule:** Synthetic Chromium checks (`stage7_qa_suite.js`, `stage8_full_acceptance.js`) are recorded strictly as **`SIMULATED`** or desktop/headless **`PASS`**, **NEVER** as physical-device passes.  
> **Hardware Pilot Sign-off:** All physical rows below are **`NOT TESTED`** prior to on-site supermarket execution. Complete every applicable row before admitting general pilot shoppers.

| Target Matrix Row | Pre-Pilot Automated Check | Physical Test Procedure | Physical Status | Device Model / OS / Browser | Observed Metrics & Defects |
|---|---|---|---|---|---|
| **iPhone Safari (camera + flow)** | Chromium mobile viewports + fake-cam **`SIMULATED`** (`0px` overflow) | Open `/shop?scandebug=1`; test inline feed (`playsinline`), distance 15/25 cm, aisle lighting, `?decoder=wasm` A/B, permission denial (`Settings > Safari`), lock/resume, Guest→Demo Pay→History. | **NOT TESTED** | *(Record during pilot)* | *(Time to first decode, FPS/resolution, pass/fail)* |
| **iPhone Home-Screen PWA** | Desktop/mobile standalone mode detection present in JS | Add `/shop` to Home Screen; test if iOS grants camera cleanly or prompts Safari fallback; verify cart persistence across reopen. | **NOT TESTED** | *(Record during pilot)* | |
| **Android Chrome (camera + flow)** | Headless Chromium viewports **`PASS`**, fake-cam **`SIMULATED`** | Test rear main lens focus (ensure no ultra-wide trap), camera switch (`🔄`), torch (`⚡`), permission deny/retry, tab switch stop/resume. | **NOT TESTED** | *(Record during pilot)* | |
| **Android Samsung Internet** | Not runnable in Linux container | Repeat full scan → cart → Demo Pay → Fast-Pass → logout inside Samsung Internet. | **NOT TESTED** | *(Record during pilot)* | |
| **Android Installed PWA** | Not runnable in container | Install PWA from Chrome; verify virtual keyboard does not obscure manual input or Demo Pay buttons at `360dp`/`412dp`. | **NOT TESTED** | *(Record during pilot)* | |
| **Staff Tablet + USB HID Barcode Wand** | Keydown buffer inspected (`150ms` timeout); API scans **`PASS`** | Scan 20 consecutive items (`EAN-13`, `EAN-8`, `UPC-A`, `CODE-128`) rapidly in `/staff` with focus inside & outside `#manualBarcodeInput`. | **NOT TESTED** | *(Record during pilot)* | |
| **Staff Tablet + Bluetooth Barcode Wand** | Not runnable in container | Pair Bluetooth HID scanner; verify zero clipped leading/trailing digits under `150ms` inter-key timer. | **NOT TESTED** | *(Record during pilot)* | |
| **Supermarket Lighting Glare/Shadow** | Lab/fake feed **`SIMULATED`** | Scan glossy bottles, curved cans, frosted pouches under cool fluorescent & dim corners; compare default vs `?decoder=wasm`. | **NOT TESTED** | *(Record during pilot)* | |
| **Weak Wi-Fi / Network Loss Recovery** | Offline vendor asset **`PASS`**; reconnect `rehydrateCart()` **`PASS`** | Walk through dead-zone corner during active cart; toggle Airplane mode 10s → reconnect → confirm cart/session & WS recover without losing items. | **NOT TESTED** | *(Record during pilot)* | |
| **Browser Refresh & Multi-Tab Sync** | Chromium refresh & Tab-2 sync **`PASS`** | Scan 2 items, force reload on mobile browser; verify `cartId` and `session_code` match server state cleanly. | **NOT TESTED (on phone OS)** | *(Record during pilot)* | |

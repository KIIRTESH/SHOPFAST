# SHOPFAST — Stage 7 Browser & Multi-Terminal Test Results

> **Executed:** 2026-12-25 via [stage7_qa_suite.js](file:///home/kiirtesh/SHOPFAST/shopfast/scanner-bench/stage7_qa_suite.js)  
> **Browser:** Headless Chromium `161.0.8219.4` (Playwright)  
> **Isolated Environment:** `/tmp/shopfast_s7_qa.db`, `ENVIRONMENT=development`, `http://127.0.0.1:8029`  
> **Offline Sandbox Note:** External CDN requests fail inside the sandbox (`net::ERR_INTERNET_DISCONNECTED`), so `html5-qrcode@2.3.8` was served from local `scanner-bench/html5-qrcode-2.3.8.min.js` via Playwright route interception. All camera tests are labeled **`SIMULATED`**.

---

## 1. Customer Mobile-Browser Acceptance Results

| Check | Status | Observed Evidence |
|---|---|---|
| `360×800` Customer Home layout | **PASS** | `scrollW: 360`, `clientW: 360`, `overflowPx: 0` |
| `375×812` Customer Home layout | **PASS** | `scrollW: 375`, `clientW: 375`, `overflowPx: 0` |
| `390×844` Customer Home layout | **PASS** | `scrollW: 390`, `clientW: 390`, `overflowPx: 0` |
| `430×932` Customer Home layout | **PASS** | `scrollW: 430`, `clientW: 430`, `overflowPx: 0` |
| `768×1024` Tablet Customer Home layout | **PASS** | `scrollW: 768`, `clientW: 768`, `overflowPx: 0` |
| Bottom navigation & manual input touch targets | **PASS** | All 5 `.nav-btn` height = `44px`; `#manualBarcodeInput` height = `44px` |
| Guest session start & persistent cart ID | **PASS** | Created `SES-...`, persistent `cartId` recovered after `page.reload()` (`refreshCartRecovered: true`) |
| Multi-tab session consistency | **PASS** | Adding `8909106022645` in Tab 2 reflected on Tab 1 `rehydrateCart()` (`multiTabSynced: true`) |
| Demo payment & authoritative counter assignment | **PASS** | Order `#FS-EC0AD4`, `paymentMode: DEMO`, `paymentStatus: SIMULATED_SUCCESS`, counter `03` |
| Order history & token isolation | **PASS** | Order visible in `#screen-history`; `tokenExposedInDom: false`; `rawTokenLeakedInServerLog: false` |
| Logout revokes token | **PASS** | `/api/v1/auth/me` returned `401` after `doLogout()` |

## 2. Camera & Barcode Scanner Results (`SIMULATED` + Manual Input)

| Check | Status | Observed Evidence |
|---|---|---|
| Fake camera stream (`fake_cam.y4m`) startup & video attributes | **SIMULATED** | `videoCount: 1`, `playsinline: true`, `muted: true`, `readyState: 4` |
| Live Y4M barcode decode inside browser | **SIMULATED** | Auto-decoded `8901058003765` (Maggi) into cart during 2.6s scan window |
| Stop on leaving scanner + reopen without duplicate `<video>` | **SIMULATED** | `videoCountAfterLeave: 0`, `videoCountAfterReopen: 1` |
| Camera permission denied handling (`NotAllowedError` stub) | **SIMULATED** | Displays `"Camera permission blocked — allow Camera for this site in iPhone Settings > Safari..."` + `Retry` |
| Unknown barcode (`0000000000000`) & invalid (`!!INVALID!!`) manual input | **PASS** | Both show clear user-friendly feedback banner without crash; `404` handled gracefully |
| Valid EAN-13 (`8901719128608`) & 12-digit fallback (`890103038384`) | **PASS** | Both added via manual entry; `BUG-013` `#scannerBarItemLabel` renders `"Item"` (`1`) and `"Items"` (`2+`) |
| Physical camera optics / lens autofocus / rear lens switch on real phone | **NOT TESTED** | Requires physical iPhone / Android device |
| Physical USB / Bluetooth barcode wand input | **NOT TESTED** | Requires physical scanner hardware |

## 3. Staff Mobile (`390×844`) & Counter Operations Results

| Check | Status | Observed Evidence |
|---|---|---|
| Staff mobile viewport (`390×844`) | **PASS** | `scrollW: 390`, `clientW: 390`, `overflowPx: 0` |
| Wrong-counter staff blocked from accepting order | **PASS** | Wrong counter returned HTTP `403` |
| Assigned queue loaded & concurrent `Accept` calls | **PASS** | `#FS-EC0AD4` visible in queue; parallel accept calls returned `200` safely |
| Staff camera start (`playsinline`/`muted`) & cleanup on tab switch | **SIMULATED** | `present: true, playsinline: true, muted: true`; `cameraStoppedOnTabLeave: true` (`0` videos) |
| Unexpected item discrepancy escalate → resolve → complete verification | **PASS** | Complete `200`; duplicate completion rejected `409` (`completedAndDuplicateBlocked: true`) |
| Logout revokes staff token | **PASS** | `/api/v1/staff/dashboard` returned `401` after `staffLogout()` |

## 4. Multi-Terminal, Race & `AUD-007` Admin Checks

| Check | Status | Observed Evidence |
|---|---|---|
| 5 concurrent shoppers vs `stock_qty = 2` (`S7RACE01`) | **PASS** | `2` orders succeeded (`201`), `3` rejected (`400`), stock never negative |
| Customer `preferred_counter: "04"` override attempt | **PASS** | Ignored by backend; assigned counter `03` via orchestration engine |
| Admin `BUG-011` burst of 5 toasts + XSS string `<script>alert(1)</script>` | **PASS** | Capped at `4` vertical stacked pills, `overlaps: 0`, `escapedXss: true` |
| Admin `OUT OF STOCK` badge & Catalog search & `Deactivate` visibility | **PASS** | `oosHeightPx: 21` (single line), `searchWidthPx: 210`, `deactivateVisibleInsideCard: true` |

## 5. Saved Artifacts & Screenshots

- Results JSON: [stage7_qa_results.json](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage7/stage7_qa_results.json)
- [01_customer_mobile_390_home.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage7/01_customer_mobile_390_home.png)
- [02_customer_scanner_1_item.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage7/02_customer_scanner_1_item.png)
- [03_scanner_camera_denied_390.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage7/03_scanner_camera_denied_390.png)
- [04_staff_mobile_390_queue.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage7/04_staff_mobile_390_queue.png)
- [05_admin_aud007_toasts_and_badge.png](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage7/05_admin_aud007_toasts_and_badge.png)

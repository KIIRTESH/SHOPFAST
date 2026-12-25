# SHOPFAST — Stage 8 Owner Manual Device & Store Testing Plan

> Status of every item below is currently **`NOT TESTED`** (requires real hardware outside the Linux container).  
> Record **`PASS`**, **`FAIL`**, or **`NOT TESTED`** alongside device model, OS version, and browser version. Keep [mobile-scanner-verification.md](file:///home/kiirtesh/SHOPFAST/shopfast/docs/mobile-scanner-verification.md) alongside for iOS `?scandebug=1` metrics.

---

## 1. Customer iPhone Safari & Installed PWA (HTTPS)

1. Navigate to `https://<host>/shop` (test once normally and once with `?scandebug=1`).
2. Tap `Continue as Guest` → verify `44px` bottom navigation and guest banner.
3. Tap `Start Scanning` → verify camera permission prompt → confirm **inline** rear video feed (`playsinline` + `muted`) without full-screen takeover.
4. Scan real store barcodes (`EAN-13`, `EAN-8`, `UPC-A`, `UPC-E`, `CODE-128`) at 15 cm and 25 cm under bright & shaded lighting; test `?decoder=wasm` if Safari JS struggles on dense UPC-E/EAN-13 labels.
5. Verify duplicate debounce prevents rapid accidental double-add, while deliberate 2nd scan increments cart quantity.
6. Deny camera permission in Safari settings → confirm clear guidance + `Retry` + manual barcode fallback.
7. Lock screen / switch tabs / return to `Cart` → verify camera indicator turns off (`stopCameraScanner`) and `Resume` cleanly restarts video.
8. Switch to `Sign Up` → link guest cart → refresh page → confirm cart survives refresh.
9. Complete `Demo Payment` (`DEMO • SIMULATED_SUCCESS`) → check backend Counter # → follow live verification alerts → `Log Out`.
10. Repeat scan & session lifecycle from **iOS Home Screen PWA** mode.

## 2. Customer Android Chrome, Samsung Internet & Android PWA

1. Run separate passes on **Google Chrome (Android)** and **Samsung Internet**.
2. Confirm rear main autofocus camera is selected (not ultra-wide macro lens) and switch cameras (`🔄`) / torch (`⚡`).
3. Scan `EAN-13`, `EAN-8`, `UPC-A`, `UPC-E`, `CODE-128`, `CODE-39`.
4. Toggle Airplane Mode briefly mid-session → verify offline alert banner appears, no cart items are lost, and state syncs cleanly once Wi-Fi returns.
5. Test Android installed PWA at `360dp` / `412dp` viewport width with soft keyboard open over manual barcode input.

## 3. Staff Counter Tablet & Hardware Barcode Wand

1. Sign in as `staff01` (`Counter 01`) on cashier tablet/desktop; verify `Counter 02` orders return `403`/are isolated.
2. Connect physical **USB or Bluetooth HID barcode wand**; scan fast continuous sequence into `tab-verify` (focus both outside and inside scan box) to confirm zero dropped digits.
3. Test staff Camera Scanner toggle (`📷`) → switch tabs / lock tablet / logout → verify camera indicator turns off (`stopStaffCamera()`).
4. Run discrepancy (`ESCALATE`) → verify live customer alert → `RESOLVE_AND_RESUME` → finish scans → double-tap `Grant Exit Clearance` (`409` duplicate block).
5. Refresh / briefly disconnect Wi-Fi → confirm queue & active order reload accurately from server.

## 4. Admin Operations & Seed Barcode Plan Note

- **GS1 Seed Barcode Plan (`BUG-015`):** Audit confirmed `13/23` seed barcodes pass GS1 check digits and `10/23` fail. Do **not** alter existing live/seed barcodes mid-flight while tests/history rely on them; instead, validate real GS1 check digits on newly imported store SKUs and schedule any seed-cleanup mapping strictly via controlled migration before live supermarket go-live.

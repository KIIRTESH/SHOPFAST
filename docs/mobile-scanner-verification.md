# ShopFast Mobile & Desktop Scanner Verification Guide

Use this guide to test the ShopFast barcode scanner on real phones and desktop browsers. You do **not** need programming knowledge to follow these steps.

> **Important:** Automated computer tests cannot prove real phone camera behavior. Only mark a section as **Verified** after completing it on that physical device.

## How to turn on the Diagnostics Panel (`?scandebug=1`)

Add `?scandebug=1` to the end of `/shop` when opening the site over **HTTPS**:

- **Default decoder (JS on iPhone, native where supported):** `https://<your-site>/shop?scandebug=1`
- **WASM A/B test (loads `barcode-detector@3.2.5` if native is absent):** `https://<your-site>/shop?scandebug=1&decoder=wasm`

A dark box appears below the manual barcode box after you tap **Scan**. It shows:
- `UA`: browser name/version
- `iOS`: `yes` or `no` | `Standalone` (home-screen app mode): `yes` or `no`
- `Camera`: which lens/camera was picked
- `Video`: actual camera picture size (aim for `1280 x 720` or similar HD)
- `Decoder`: `native BarcodeDetector`, `WASM (barcode-detector@3.2.5)`, or `html5-qrcode JS`
- `First decode (from start)`: milliseconds from camera start to the first barcode read
- `Last 5 new barcodes (first decode)`: time taken for each new product barcode

**Note:** Normal customers visiting `/shop` without `?scandebug=1` never see this box.

## How to report an issue safely

Copy and paste **only** these details (never share passwords, PINs, database URLs, or login tokens):

1. Device model & OS version (for example: `iPhone 13, iOS 18.2` or `Samsung Galaxy S23, Android 14`)
2. Browser & mode (for example: `Safari`, `iPhone Home-Screen App`, `Android Chrome`, `Samsung Internet`)
3. Full test URL used (without anything after `#` if worried)
4. Exact text from the `?scandebug=1` dark box (or a screenshot cropped to avoid personal info)
5. Which step failed and what you saw on screen (black box, stuck loading, wrong camera, double add, etc.)
6. Any red error messages from the browser console (optional, only if you connect the phone to a computer)

---

## Common Barcode Set to Test

Test real retail items covering these formats (or type them manually if testing fallback):
- **EAN-13** (most Indian/international groceries — e.g. `8901058003765`, `8902519009807`, `8901719128608`)
- **EAN-8** (small packs)
- **UPC-A** and **UPC-E** (imported snacks/drinks)
- **CODE-128** and **CODE-39** (store/warehouse stickers or ShopFast Fast-Pass codes)

---

## 1. iPhone Safari Manual Testing

Open Safari directly (not WhatsApp/Instagram in-app browsers and not a home-screen shortcut).

### Steps
1. Open `https://<your-site>/shop?scandebug=1`.
2. Tap **Continue as Guest** (or log in).
3. Tap **Scan** in the bottom bar.
4. When Safari asks for camera access, tap **Allow**.
5. Point the rear camera at a barcode from 15–20 cm away. Hold it steady for **2 seconds**.
6. Move the barcode away for 1 second, scan a **different** product, then scan the **first** product again.
7. Tap the **switch camera** button (🔄) if shown, then switch back to the rear camera.
8. Switch to **Cart**, then return to **Scan**. Confirm the camera preview restarts cleanly.
9. While scanning, swipe up to switch to another app for 3 seconds, then return to Safari.
10. Tap **Resume** on the scanner status bar.
11. Deny camera permission once via **iPhone Settings → Safari → Camera → Deny**, reload, and tap **Scan** to check the error text. Reset it back to **Allow** or **Ask**.
12. Repeat steps 1–6 using `https://<your-site>/shop?scandebug=1&decoder=wasm` and compare.

### Expected behavior
- Camera preview appears inline inside the box (never jumps to fullscreen).
- Preview stays visible **after** scanning the first item (does not turn black).
- Holding one barcode for 2 seconds adds **1 unit** (not 2+).
- Scanning A → B → A gives **A = 2, B = 1**.
- Returning from another app shows **Camera paused / Resume**; tapping **Resume** restarts the live preview.
- Denied permission shows a message mentioning **`iPhone Settings > Safari`** and a **Retry** button.
- Leaving to **Cart** turns off the camera indicator (orange/green dot in the iPhone status bar).

### What indicates failure
- Preview turns black after the first scan.
- Same item keeps adding automatically every ~1 second.
- Camera opens fullscreen or stays frozen after returning from another app.
- Generic error instead of mentioning `iPhone Settings > Safari` when denied.
- Green camera dot stays on while on **Cart**, **Home**, or **History**.

### Info to collect
- `?scandebug=1` output for both default and `?decoder=wasm` (especially `Video`, `Decoder`, `Camera`, `First decode`).
- Whether the phone picked the main wide lens (`1×`) or ultra-wide (`0.5×`) and whether it focused clearly at 12–20 cm.

---

## 2. iPhone Installed PWA (Home-Screen App) Testing

1. In Safari on `https://<your-site>/shop?scandebug=1`, tap **Share → Add to Home Screen**.
2. Open the new **ShopFast** icon from the home screen.
3. Repeat steps 3–10 from Section 1.

### Expected behavior
- `?scandebug=1` shows `iOS: yes | Standalone: yes`.
- Camera permission prompt appears cleanly inside the home-screen app, preview stays inline, and switching apps shows **Resume**.

### What indicates failure
- Camera API missing, permanently blocked, or white/black preview only in home-screen mode while working in regular Safari.

### Info to collect
- iPhone model, iOS version, and `?scandebug=1` box confirming `Standalone: yes`.

---

## 3. Android Chrome Manual Testing

1. Open Chrome on Android and go to `https://<your-site>/shop?scandebug=1`.
2. Tap **Continue as Guest**, then tap **Scan**.
3. Tap **Allow** on the camera prompt.
4. Confirm the **rear** camera opens with crisp live preview.
5. Test holding one barcode for 2 seconds, then scanning A → B → A.
6. Test **torch/flashlight** (⚡) if the phone supports it; leave **Scan** and come back — torch button must reset to off.
7. Test switching cameras (🔄) and selecting a lens from the dropdown if multiple cameras appear.
8. Lock the phone screen for 5 seconds, unlock, return to Chrome, and tap **Resume**.
9. Switch to another browser tab for 3 seconds, switch back, and tap **Resume**.
10. Deny camera in Chrome site settings (lock/tune icon → **Permissions → Camera → Block**), reload, tap **Scan**, confirm error + **Retry**, then re-enable.
11. Open `https://<your-site>/shop#scan` directly (logged in) and confirm Android auto-starts the camera without a tap.
12. Test barcodes in EAN-13, EAN-8, UPC-A, UPC-E, CODE-128, and CODE-39.

### Expected behavior
- Rear camera opens fast, stays visible after scanning, and turns off (green camera icon disappears) when leaving **Scan**.
- Holding a barcode adds **1 unit**; A → B → A gives **A = 2, B = 1**.
- Screen lock / tab switch pauses the camera and shows **Resume**; tapping **Resume** restores the live feed.
- Torch resets cleanly when leaving **Scan** or switching cameras.
- Manual entry (`Enter barcode manually...` + **+ Add**) works if a barcode is damaged.

### What indicates failure
- Front camera picked by default.
- Camera stays active (green dot in Android status bar) on **Cart** / **Home**.
- Torch button stays stuck lit after leaving **Scan**.
- Camera fails to restart after unlocking the screen or denying/re-allowing permissions.

### Info to collect
- Phone model, Android version, Chrome version, and `?scandebug=1` output (note whether `Decoder` is `native BarcodeDetector` or `html5-qrcode JS`).

---

## 4. Android Samsung Internet Testing

1. Open **Samsung Internet** on Android and visit `https://<your-site>/shop?scandebug=1`.
2. Repeat steps 2–10 from Section 3.

### Expected behavior
- Same as Android Chrome: rear camera opens inline, scans cleanly, holds do not double-add, backgrounding/locking shows **Resume**, and leaving **Scan** turns off the camera indicator.

### What indicates failure
- Permission prompt loops, camera dropdown is empty or switches to wrong lens, preview turns black after scan, or barcodes fail to decode in good light.

### Info to collect
- Phone model, Android version, Samsung Internet version, and `?scandebug=1` box text.

---

## 5. Android Installed PWA Testing

1. In Android Chrome, open `https://<your-site>/shop?scandebug=1` and tap **Menu (⋮) → Add to Home screen / Install app**.
2. Launch the installed **ShopFast** app.
3. Repeat steps 3–9 from Section 3.

### Expected behavior
- `?scandebug=1` shows `iOS: no | Standalone: yes`.
- Rear camera starts, scans, pauses on lock/app-switch, resumes cleanly, and releases the camera when navigating away.

### What indicates failure
- Black preview, permission errors, or green camera indicator stuck on after leaving **Scan**.

### Info to collect
- Phone model, Android version, Chrome version, and `?scandebug=1` output confirming `Standalone: yes`.

---

## 6. Desktop Browser Regression Testing

Run on Chrome, Edge, or Firefox on a laptop/desktop with a webcam (or test manual entry if there is no webcam).

### Steps
1. Open `https://<your-site>/shop` (no `?scandebug=1`).
2. Confirm **no** dark diagnostics box appears.
3. Tap **Scan**, allow webcam, and verify webcam preview appears cleanly.
4. Enter a valid seeded barcode manually (for example `8901058003765`) and click **+ Add**.
5. Navigate to **Cart**, confirm the webcam light turns **off**, and verify price/totals come from the server (Demo Payment flow still intact).
6. Enter an unknown barcode (for example `0000000000000`) and confirm a clear "not found" message appears.

### Expected behavior
- Diagnostics panel stays hidden without `?scandebug=1`.
- Webcam opens without crashing, turns off immediately when leaving **Scan**, and manual entry adds the item cleanly.
- If no webcam exists, a clear `No camera found` message appears with manual entry still usable.

### What indicates failure
- Diagnostics box visible on normal `/shop`.
- Webcam light stays on after leaving **Scan**.
- Manual entry does not add the item or throws an error.

### Info to collect
- OS, browser name/version, webcam present (yes/no), and any failure details.

---

## Reference: Detailed iPhone A/B Matrix

For the 5-product × 3-distance × 2-lighting A/B comparison sheet (Default vs `?decoder=wasm`), use [ios-scanner-test.md](ios-scanner-test.md).

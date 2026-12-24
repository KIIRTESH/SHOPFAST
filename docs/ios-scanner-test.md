# iPhone Safari Barcode Scanner Test Checklist

Run this checklist on a **real iPhone in Safari** (not the home-screen standalone app, and not an in-app browser like WhatsApp/Instagram).

## Setup

- Ensure the branch is deployed to an **HTTPS** URL (camera API requires secure context).
- Open Safari directly to:
  1. **Default decoder + diagnostics:** `https://<your-host>/shop?scandebug=1`
  2. **WASM decoder A/B test + diagnostics:** `https://<your-host>/shop?scandebug=1&decoder=wasm`
- Record the top fields from the dark diagnostics panel once per run:
  - `UA`:
  - `iOS`: (should be `yes`) | `Standalone`: (should be `no`)
  - `Camera`: (selected track label)
  - `Video`: (`width x height` — check whether it gets `1280 x 720` or close)
  - `Decoder`: (expected `html5-qrcode JS` on default, `WASM (barcode-detector@3.2.5)` on `?decoder=wasm`)
- Tap **Scan** to start the camera. Do **not** rely on opening `#scan` directly without a tap.

## Quick Lifecycle Checks (run once per mode)

- [ ] **Normal use (no `?scandebug=1`)**: diagnostics panel does not appear.
- [ ] **Permission denied test**: deny Camera in iOS prompt (or `Settings > Safari > Camera > Deny`), tap Scan -> message mentions `iPhone Settings > Safari` and shows **Retry**. Reset back to **Allow** / **Ask**.
- [ ] **Background/switch apps**: while scanning, swipe to Home / another app, wait 3s, return -> camera stopped and status shows **Camera paused / Resume** (does not freeze black).
- [ ] **Leave & return to Scan**: switch to Cart then back to Scan twice -> camera restarts cleanly each time.
- [ ] **Duplicate-scan debounce**: hold one barcode steady for 2 seconds -> item is added once (not spammed every frame).
- [ ] **Manual fallback**: type a valid barcode in `Enter barcode manually...` and tap **+ Add** -> item adds to cart.

## Test Matrix (5 products × 3 distances × 2 lighting conditions)

Use 5 real retail products (ideally a mix of EAN-13, EAN-8/UPC-A, glossy wrapper, matte box, and curved bottle/pouch).

Distances:
- **Near:** ~10–12 cm
- **Mid:** ~18–22 cm
- **Far:** ~30–35 cm

Lighting:
- **Bright:** overhead store/room light, no heavy glare
- **Dim:** shaded area / evening indoor lighting

Record for each cell: `Pass/Fail`, `First decode (ms)`, and `Last 5 new barcodes (first decode ms)` from the diagnostics panel (stop after 10 seconds if it fails to decode).

### Mode A — Default Decoder (`?scandebug=1`)

| # | Product / Barcode Type | Lighting | Distance | Pass/Fail | Video W×H | First Decode (ms) | New Barcode Time (ms) | Notes |
|---|---|---|---|---|---|---|---|---|
| 1 | | Bright | Near (10–12 cm) | | | | | |
| 1 | | Bright | Mid (18–22 cm) | | | | | |
| 1 | | Bright | Far (30–35 cm) | | | | | |
| 1 | | Dim | Near (10–12 cm) | | | | | |
| 1 | | Dim | Mid (18–22 cm) | | | | | |
| 1 | | Dim | Far (30–35 cm) | | | | | |
| 2 | | Bright | Near (10–12 cm) | | | | | |
| 2 | | Bright | Mid (18–22 cm) | | | | | |
| 2 | | Bright | Far (30–35 cm) | | | | | |
| 2 | | Dim | Near (10–12 cm) | | | | | |
| 2 | | Dim | Mid (18–22 cm) | | | | | |
| 2 | | Dim | Far (30–35 cm) | | | | | |
| 3 | | Bright | Near (10–12 cm) | | | | | |
| 3 | | Bright | Mid (18–22 cm) | | | | | |
| 3 | | Bright | Far (30–35 cm) | | | | | |
| 3 | | Dim | Near (10–12 cm) | | | | | |
| 3 | | Dim | Mid (18–22 cm) | | | | | |
| 3 | | Dim | Far (30–35 cm) | | | | | |
| 4 | | Bright | Near (10–12 cm) | | | | | |
| 4 | | Bright | Mid (18–22 cm) | | | | | |
| 4 | | Bright | Far (30–35 cm) | | | | | |
| 4 | | Dim | Near (10–12 cm) | | | | | |
| 4 | | Dim | Mid (18–22 cm) | | | | | |
| 4 | | Dim | Far (30–35 cm) | | | | | |
| 5 | | Bright | Near (10–12 cm) | | | | | |
| 5 | | Bright | Mid (18–22 cm) | | | | | |
| 5 | | Bright | Far (30–35 cm) | | | | | |
| 5 | | Dim | Near (10–12 cm) | | | | | |
| 5 | | Dim | Mid (18–22 cm) | | | | | |
| 5 | | Dim | Far (30–35 cm) | | | | | |

### Mode B — WASM Decoder (`?scandebug=1&decoder=wasm`)

| # | Product / Barcode Type | Lighting | Distance | Pass/Fail | Video W×H | First Decode (ms) | New Barcode Time (ms) | Notes |
|---|---|---|---|---|---|---|---|---|
| 1 | | Bright | Near (10–12 cm) | | | | | |
| 1 | | Bright | Mid (18–22 cm) | | | | | |
| 1 | | Bright | Far (30–35 cm) | | | | | |
| 1 | | Dim | Near (10–12 cm) | | | | | |
| 1 | | Dim | Mid (18–22 cm) | | | | | |
| 1 | | Dim | Far (30–35 cm) | | | | | |
| 2 | | Bright | Near (10–12 cm) | | | | | |
| 2 | | Bright | Mid (18–22 cm) | | | | | |
| 2 | | Bright | Far (30–35 cm) | | | | | |
| 2 | | Dim | Near (10–12 cm) | | | | | |
| 2 | | Dim | Mid (18–22 cm) | | | | | |
| 2 | | Dim | Far (30–35 cm) | | | | | |
| 3 | | Bright | Near (10–12 cm) | | | | | |
| 3 | | Bright | Mid (18–22 cm) | | | | | |
| 3 | | Bright | Far (30–35 cm) | | | | | |
| 3 | | Dim | Near (10–12 cm) | | | | | |
| 3 | | Dim | Mid (18–22 cm) | | | | | |
| 3 | | Dim | Far (30–35 cm) | | | | | |
| 4 | | Bright | Near (10–12 cm) | | | | | |
| 4 | | Bright | Mid (18–22 cm) | | | | | |
| 4 | | Bright | Far (30–35 cm) | | | | | |
| 4 | | Dim | Near (10–12 cm) | | | | | |
| 4 | | Dim | Mid (18–22 cm) | | | | | |
| 4 | | Dim | Far (30–35 cm) | | | | | |
| 5 | | Bright | Near (10–12 cm) | | | | | |
| 5 | | Bright | Mid (18–22 cm) | | | | | |
| 5 | | Bright | Far (30–35 cm) | | | | | |
| 5 | | Dim | Near (10–12 cm) | | | | | |
| 5 | | Dim | Mid (18–22 cm) | | | | | |
| 5 | | Dim | Far (30–35 cm) | | | | | |

## Summary Comparison

- Default mode pass rate: `___ / 30` | median first decode: `___ ms`
- WASM mode pass rate: `___ / 30` | median first decode: `___ ms`
- Which iPhone model & iOS version: `____________________`
- Did the selected camera use the ultra-wide lens (0.5×) or main wide lens (1×)? `____________________`
- Decision: keep default JS decoder / make WASM polyfill default on iOS.

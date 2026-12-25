# SHOPFAST — Stage 7 Physical Device & Store Environment Checklist

> Use this checklist on real phones, cashier devices, and staging PostgreSQL before production rollout. Mark each row **`PASS`**, **`FAIL`**, or **`NOT TESTED`** with device OS/browser version.
> Keep [mobile-scanner-verification.md](file:///home/kiirtesh/SHOPFAST/shopfast/docs/mobile-scanner-verification.md) alongside for iOS `?scandebug=1` & `?decoder=wasm` A/B logs.

---

## 1. Customer iPhone Safari & Installed PWA Checklist (HTTPS Required)

- [ ] Open `/shop` in iPhone Safari (`?scandebug=1` for first test pass).
- [ ] Start Guest Session (`Continue as Guest`) → verify persistent session banner & `44px+` bottom tabs.
- [ ] Tap `Scan` / `Start Scanning` → grant camera permission → confirm inline rear camera feed starts (no full-screen native video player; `playsinline` + `muted` working).
- [ ] Scan 3 real store products (`EAN-13`, `UPC-A`, `EAN-8`) at ~15 cm, ~25 cm, bright aisle light and dim corner → record first-decode time from `?scandebug=1`.
- [ ] If Safari JS decoder struggles on dense/glossy EAN-13/UPC-E labels, repeat with `?decoder=wasm` and record comparison.
- [ ] Verify duplicate-scan debounce stops rapid accidental double-adds while re-scanning a 2nd unit after short pause succeeds.
- [ ] Switch camera (`🔄`) and toggle torch (`⚡`) if supported.
- [ ] Deny camera permission cleanly in Safari settings → verify clear `Settings > Safari` prompt + `Retry` button + working manual barcode entry.
- [ ] Lock phone / switch apps for 10 seconds → return → verify `Resume` works cleanly without stale black video frame.
- [ ] Switch to `Cart` → check `Scan` light turns off; return to `Scan` → check camera restarts cleanly.
- [ ] Refresh browser & open second tab → confirm active cart recovers from backend DB.
- [ ] Complete `Demo Payment` (verify **"Simulation only — no real money transferred"** wording), check backend-assigned Counter #, open `History`, then tap `Log Out`.
- [ ] Test Add-to-Home-Screen installed PWA mode separately from regular Safari tab.

## 2. Customer Android Chrome & Samsung Internet & PWA Checklist

- [ ] Open `/shop` in **Android Chrome** and **Samsung Internet** (separate test runs).
- [ ] Verify automatic/user-initiated rear camera selection picks primary main lens (not ultra-wide/macro with poor focus).
- [ ] Scan `EAN-13`, `EAN-8`, `UPC-A`, `UPC-E`, `CODE-128`, `CODE-39`.
- [ ] Lock screen & switch tabs → verify camera tracks stop and resume cleanly.
- [ ] Toggle Airplane Mode briefly during cart edit → verify offline notice shows cleanly and cart reconciles when Wi-Fi returns.
- [ ] Test installed Android PWA standalone window (`360dp` and `412dp` widths, virtual keyboard overlapping inputs/modals).

## 3. Staff Counter Device & Hardware Barcode Wand Checklist

- [ ] Log in as Counter 01 staff (`staff01`) on cashier tablet/phone; verify Counter 02 orders are hidden/blocked (`403`).
- [ ] Open an assigned paid order → test **USB/Bluetooth HID barcode wand** in both unfocused window (keydown capture) and barcode input box; confirm no missed leading/trailing digits at wand speed.
- [ ] Test staff **Camera Scanner** toggle → verify stop on tab switch / page background / logout (no active camera indicator left on tablet).
- [ ] Simulate scanning: expected item → unexpected item → escalate customer alert → verify customer sees assistance alert live → `Resolve Flag & Resume` → finish scan → `Grant Exit Clearance`.
- [ ] Click `Grant Exit Clearance` twice rapidly → second returns `409` safely without double-counting metrics.
- [ ] Disconnect Wi-Fi for 15 seconds, reconnect → verify WS status recovers and queue refreshes to authoritative server state.

## 4. Admin Store Operations & Inventory Safety Verification (on Staging PostgreSQL)

- [ ] Verify **Overview `Store-Wide Queue`** matches settled active `orders` awaiting cashier clearance (`AUD-006`).
- [ ] Create unpaid reservation order (`defer_payment=True`) → verify `Inventory Catalog` shows `Physical / Reserved / Available` and blocks `Reconcile` (`409`).
- [ ] Pay or expire order → run `Reconcile` (`200`) → open `History` to verify full `INITIAL_STOCK → RESERVATION_CREATED → SALE_FINALIZED/EXPIRED → RECONCILIATION` ledger + Price Change History.
- [ ] Export CSV → open in Excel/LibreOffice Sheets → confirm formula-like names begin with `'`.
- [ ] Import CSV with intentional bad row → confirm `400` row errors write **0** rows; import valid update without `confirm_updates` → confirm `409`; confirm & import → check catalog.

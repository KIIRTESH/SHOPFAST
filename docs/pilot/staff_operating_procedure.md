# SHOPFAST — Staff Standard Operating Procedure (Cashier & Floor Pilot Guide)

> **Portal URL:** `https://<pilot-host>/staff`  
> **Scope:** Cashiers assigned to active pilot counters (`01`, `02`, `03`). Do not leave logged-in terminals unattended.

---

## 1. Shift Start & Readiness

1. Open `/staff` on the counter tablet/workstation and sign in with your personal staff credentials.
2. Verify header displays your assigned counter (`Counter 01` / `03`) and WS indicator shows **`Online`**.
3. Set sidebar availability dropdown (`#staffAvailabilitySelect`) to **`Status: AVAILABLE`**.
4. Confirm physical USB/Bluetooth barcode scanner works (or verify tablet Camera Scanner toggle `📷 Camera Scanner`).

## 2. Normal Verification Workflow (Order Arrives)

1. Watch **Counter Operations (`tab-dashboard`)** → **Orders Waiting**. New settled demo orders appear live via WebSocket (`New order assigned`) without refreshing.
2. Tap **`Accept`** on the incoming customer order card, then tap **`Open`** (opens **Verify Customer `tab-verify`** and transitions status to `IN_PROGRESS`).
3. Ask the customer to show their **Fast-Pass** screen (verify `#FS-XXXXXX` matches the opened order).
4. Physically scan every product from the customer's basket one unit at a time using the handheld barcode gun or camera scanner (or enter barcode in `#manualBarcodeInput` + **`Scan Item`**).
5. Watch progress bar & item rows update (`Verified` matches `Expected`, `MATCHED` beep/banner).
6. When `100%` of expected items are verified, **`✓ Grant Exit Clearance`** turns green and enables. Click it **once** and verbally clear the customer to exit (`CLEARED` status syncs immediately to customer's phone).

## 3. Handling Discrepancies (`ITEM NOT IN PAID CART` / Mismatch)

If a physical item is **not** in the paid order or exceeds paid quantity (`⚠️ ITEM NOT IN PAID CART`):
1. Pause scanning and calmly inform the customer (`Do not add to customer's ShopFast order`).
2. Choose one of the real workflow actions:
   - **`🗑️ Remove Item & Continue`**: If customer removes the extra/unpaid item from their basket.
   - **`🛒 Escalate to Supervisor`**: Locks/flags the order (`FLAGGED`), alerts the Store Admin (`ORDER_FLAGGED`), and notifies the customer phone to remain at the counter for supervisor assistance.
3. Once the Store Admin/customer resolves the physical issue (extra item removed or handled outside demo pilot), click **`✓ Resolve Flag & Resume`** (`RESOLVE_AND_RESUME`), verify all remaining paid items, and tap **`✓ Grant Exit Clearance`**.

## 4. Breaks & Shift End

1. Before stepping away, switch `#staffAvailabilitySelect` to **`Status: BREAK`** or **`Status: OFFLINE`** first (prevents new orders from routing to an unstaffed lane).
2. Complete any `IN_PROGRESS` orders before going on break.
3. At end of shift, stop camera scanner (`⏹ Stop Camera` if open) and click **`Log Out`** (`token` is revoked immediately).

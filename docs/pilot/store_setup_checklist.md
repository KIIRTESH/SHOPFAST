# SHOPFAST — Stage 9 Supervised Pilot Store Setup Checklist

> **Architecture:** Single supermarket store (`SHOPFAST-STORE-01`), single Uvicorn worker with managed PostgreSQL (`DATABASE_URL` set in hosting environment), clearly labelled **DEMO / SIMULATED** payments only (real payments disabled).  
> **Credentials Rule:** Never use development defaults (`1234` / `333333`) in a live or staging pilot environment. Provision unique credentials securely at setup time.

---

## 1. Environment & Configuration Settings

| Setting | Pilot Value | Purpose |
|---|---|---|
| `ENVIRONMENT` | `production` | Disables `DEBUG`, forces `ALLOW_COUNTER_OVERRIDE=false`, disables demo credential seeding. |
| `ALLOW_DEFAULT_CREDENTIALS` | `false` | Ensures default accounts (`admin`/`staff01`/`customer`) are never created. |
| `ALLOW_COUNTER_OVERRIDE` | `false` | Ensures backend counter orchestration cannot be overridden by customers. |
| `INITIAL_ADMIN_USERNAME` | `<pilot_admin_username>` | Provisioned on first startup if no store admin exists (`role=store_admin`). |
| `INITIAL_ADMIN_PIN` | `<strong_8+_char_credential>` | Entered securely in host environment dashboard only (never stored in Git). |
| `DATABASE_URL` | `postgresql+asyncpg://...?sslmode=require` | Single shared PostgreSQL instance (staged & migrated prior to pilot open). |
| `REQUIRE_EXPLICIT_STAFF_HEARTBEAT` | `true` | Requires live `/staff` heartbeat within `STAFF_HEARTBEAT_TIMEOUT_SECONDS` (`180s`) so offline terminals cannot receive new orders. |
| `STAFF_HEARTBEAT_TIMEOUT_SECONDS` | `180` | Marks stale cashier tabs unavailable for auto-assignment after 3 minutes. |
| `STOCK_RESERVATION_MINUTES` | `15` | Releases unpaid `PENDING` order stock reservations automatically after 15 minutes. |
| `LOW_STOCK_THRESHOLD` | `10` | Flags low-stock SKUs in Catalog & Business Analytics (`tab-analytics`). |
| `SHOPPING_SESSION_EXPIRE_MINUTES` | `120` | Expires idle customer shopping sessions after 2 hours. |
| `ASSIGNMENT_ACCEPT_TIMEOUT_SECONDS` | `300` | Marks unaccepted orders stale after 5 minutes for admin/auto recovery. |
| `DEFAULT_COUNTER_MAX_ACTIVE_ORDERS` | `5` (override per counter in UI) | Keeps pilot lane queues bounded cleanly across 2–3 active counters. |

## 2. Store Entities & Accounts To Configure Before Pilot Opening

- [ ] **Store Admin (1 account):** Sign into `/admin` with `INITIAL_ADMIN_USERNAME`. Rotate initial credential via **Settings → Change Administrator PIN** if shared during provisioning.
- [ ] **Active Pilot Counters (2–3 of 5 registers):** In `/admin` → **Counter Management (`tab-counters`)**:
  - Set `Counter 01` (Standard), `Counter 03` (Express `<= 5 items`), and optionally `Counter 02` (Standard) to **`ACTIVE`** with capacity **`5`**.
  - Set unused registers (`Counter 04`, `Counter 07`) to **`OFFLINE`** or **`MAINTENANCE`** so zero pilot orders route to unstaffed lanes.
- [ ] **Pilot Staff Accounts (2–3 accounts):** In **Staff Accounts (`tab-staff`) → ＋ Provision New Staff Account**, create one named cashier account per active counter (`01`, `03`, optionally `02`) with strong non-default PINs/passwords.
- [ ] **Controlled Pilot Catalogue (15–25 real packaged SKUs):**
  - Clear/deactivate non-pilot SKUs or curate only physically tagged pilot products with verified **GS1 check digits**, exact shelf price (including understanding current server math: `5%` tax and `₹15.00` discount when `subtotal > 50` in `orders.py` / `payments.py`), and physical shelf counts matching `available_stock`.
  - Confirm shelf barcode labels scan cleanly and print a fallback barcode sheet at each cashier counter.

## 3. Physical Store Readiness

- [ ] Printed A4/tabletop signage at aisles and pilot counters stating: **Simulated / Demo Pilot — Cash/POS confirmation at counter only**.
- [ ] Cashier tablets/laptops connected to store Wi-Fi + USB/Bluetooth barcode scanners paired & tested on `/staff`.
- [ ] Physical lighting checked in pilot aisles (note shadows/glare spots for [device_acceptance_matrix.md](file:///home/kiirtesh/SHOPFAST/shopfast/docs/pilot/device_acceptance_matrix.md)).
- [ ] Pre-pilot PostgreSQL snapshot verified per [backup_recovery_plan.md](file:///home/kiirtesh/SHOPFAST/shopfast/docs/qa/stage8/backup_recovery_plan.md).

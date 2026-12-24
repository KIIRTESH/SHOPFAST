# ⚡ ShopFast (FASTSHOP) — Smart Self-Checkout & Queue Intelligence

> **Production-Ready Self-Checkout Platform for Modern Retail & Supermarkets.**  
> Turn every customer's smartphone into a self-checkout scanner: scan items in-aisle, pay digitally via UPI/Cards, and clear checkout in under 15 seconds through express verification lanes.

---

## 🌟 Key Highlights

- **📱 Mobile-First In-Aisle Scanner**: Real-time camera barcode scanner powered by `html5-qrcode` + WebAssembly ZXing. Scans standard retail 1D formats (`EAN-13`, `EAN-8`, `Code-128`, `Code-39`, `UPC-A`, `UPC-E`) and 2D QR codes with hardware acceleration, continuous autofocus, and haptic feedback.
- **🖥️ Cashier POS Verification Terminal**: Real-time counter clearance interface with synchronized camera/hardware gun barcode scanning, item-by-item verification, discrepancy flagging, audio synth beeps, and digital invoice generation.
- **⚡ Zero-Queue Fast-Pass**: Generates high-contrast Code-128 barcodes and dynamic QR codes linked to the customer's verified, paid transaction for instant clearance.
- **🛡️ Resilient Dual CDN & Full-Frame Engine**: Both customer and admin scanners run on a resilient full-frame (10 FPS) engine with unpkg + jsDelivr redundancy, free from `qrbox` dimensional crashes and canvas buffer collapse.
- **🧠 Queue Load Balancing**: Intelligent least-load counter assignment algorithm with express lane routing (≤ 5 items).
- **🔄 Live Store WebSockets**: Bi-directional real-time stock synchronization and instant checkout clearance chimes.
- **☁️ 100% Free-Tier Ready**: Single-service architecture optimized for **Render Free Tier**, Railway, Fly.io, or Docker with zero-config async SQLite or managed PostgreSQL.

---

## 🏗️ System Architecture

```
                                    ┌────────────────────────────────────────────────────────┐
                                    │                Render Free Web Service                 │
                                    │                                                        │
┌─────────────────────────┐         │  ┌───────────────────────┐   ┌──────────────────────┐  │
│  Customer Mobile Phone  │─────────┼─▶│ FastAPI Unified Server│──▶│ SQLite / PostgreSQL  │  │
│  (/shop - Self-Checkout)│◀────────┼──│ (REST API + WebSockets│◀──│ (Async SQLAlchemy)   │  │
└─────────────────────────┘  HTTPS  │  └───────────────────────┘   └──────────────────────┘  │
                             WSS    │              │                                         │
┌─────────────────────────┐         │              ▼                                         │
│ Cashier Verification POS│─────────┼─▶┌───────────────────────┐                             │
│ (/admin - Counter Lane) │◀────────┼──│ Static Web Apps       │                             │
└─────────────────────────┘         │  │ / (Landing), /shop,   │                             │
                                    │  │ /admin, /docs         │                             │
                                    │  └───────────────────────┘                             │
                                    └────────────────────────────────────────────────────────┘
```

---

## 🚀 Quick Start (Localhost)

### 1. Prerequisites
- **Python 3.11+** installed
- Modern browser (Chrome, Edge, Safari, Firefox)

### 2. Setup & Installation
```powershell
# Clone the repository
git clone https://github.com/KIIRTESH/SHOPFAST.git
cd SHOPFAST

# Create and activate virtual environment
python -m venv .venv
.\.venv\Scripts\Activate.ps1   # On Linux/macOS: source .venv/bin/activate

# Install dependencies
pip install -r requirements.txt
```

### 3. Run Development Server
```powershell
# Windows PowerShell
python -m uvicorn app.main:app --app-dir backend --reload --port 8000

# Linux / macOS
uvicorn app.main:app --app-dir backend --reload --port 8000
```

Open your browser:
- 🌐 **Store Showcase / Landing:** [http://localhost:8000/](http://localhost:8000/)
- 🛍️ **Customer Self-Checkout:** [http://localhost:8000/shop](http://localhost:8000/shop)
- 🖥️ **Cashier Staff POS Terminal:** [http://localhost:8000/staff](http://localhost:8000/staff)
- 🛡️ **Store Admin Portal:** [http://localhost:8000/admin](http://localhost:8000/admin)
- 📖 **Interactive API Documentation:** [http://localhost:8000/docs](http://localhost:8000/docs)

---

## ☁️ Deploying to Render Free Tier

### Method A: 1-Click Blueprint (Recommended)
1. Push this repository to **GitHub** (`KIIRTESH/SHOPFAST`).
2. Go to the [Render Dashboard](https://dashboard.render.com/).
3. Click **New +** → **Blueprint**.
4. Select `KIIRTESH/SHOPFAST`. Render automatically detects `render.yaml` (with `autoDeployTrigger: checksPass`, so Render waits for GitHub Actions CI before deploying `main`).
5. Manually enter these required environment variables in Render (`sync: false` in `render.yaml`):
   - `DATABASE_URL` — external free PostgreSQL URL (recommended: Neon; Render's free Postgres expires after 30 days).
   - `INITIAL_ADMIN_USERNAME` — your chosen store admin username.
   - `INITIAL_ADMIN_PIN` — your private admin PIN (never commit it to Git).
6. Click **Apply**. Your app will build and deploy after CI checks pass.

### Method B: Manual Web Service
1. Click **New +** → **Web Service**.
2. Connect your repository: `KIIRTESH/SHOPFAST`.
3. Configure the following settings:
   - **Environment:** `Python 3`
   - **Branch:** `main`
   - **Build Command:** `pip install -r requirements.txt`
   - **Start Command:** `uvicorn app.main:app --host 0.0.0.0 --port $PORT --app-dir backend`
   - **Health Check Path:** `/health`
   - **Auto-Deploy:** `After CI checks pass`
   - **Instance Type:** `Free`
4. Set `ENVIRONMENT=production`, `DEBUG=false`, `ALLOW_DEFAULT_CREDENTIALS=false`, `CORS_ORIGINS`, `DATABASE_URL`, `INITIAL_ADMIN_USERNAME`, and `INITIAL_ADMIN_PIN` manually in Render's Environment tab.
5. Click **Create Web Service**.

### GitHub Branch Protection (Manual Setup Required)
GitHub Actions CI alone does **not** protect `main`. In GitHub go to **Settings → Branches → Add branch ruleset / rule** for `main` and enable:
1. **Require a pull request before merging** (blocks direct pushes to `main`).
2. **Require status checks to pass before merging** → select **`Backend tests & frontend syntax`** (from `.github/workflows/ci.yml`).
3. **Require branches to be up to date before merging**.
4. **Block force pushes** and **restrict deletions**.

---

## 🔑 Development-Only Demo Credentials

> **Production Warning:** These accounts are **NOT** seeded in production (`ENVIRONMENT=production`, `ALLOW_DEFAULT_CREDENTIALS=false`). In production, create your first store admin with `INITIAL_ADMIN_USERNAME` and `INITIAL_ADMIN_PIN` environment variables, then create staff accounts inside `/admin`.

In local **development** mode only (`ENVIRONMENT=development`), the database seeds these test accounts:

| Role | Username | PIN | Assigned Counter / Notes |
| :--- | :--- | :--- | :--- |
| **Store Admin (Dev)** | `admin` | `1234` | Store-wide admin (`/admin`) |
| **Admin Station (Dev)** | `admin3` | `333333` | Counter 03 (`/staff`) |
| **Cashier 01–04, 07 (Dev)** | `staff01`–`staff04`, `staff07` | `1234` | Assigned counter (`/staff`) |
| **Customer (Dev)** | `customer` / `customer01` | `1234` | Pre-registered test shoppers (`/shop`) |
| **Guest Shopper** | *Instant 1-Tap* | *None* | Unique guest identity created per session |

---

## 🏷️ Test Barcodes (Instant Testing)

Use these seeded grocery barcodes with your webcam, smartphone camera, or manual input bar:

| Barcode | Product Name | Category | Price |
| :--- | :--- | :--- | :--- |
| `890105885264` | Maggi 2-Minute Noodles (4-Pack) | Instant Food | ₹56.00 |
| `890149110183` | Lay's India's Magic Masala | Snacks | ₹30.00 |
| `890103035821` | Nescafe Classic Coffee 50g | Beverage | ₹180.00 |
| `762220172584` | Cadbury Oreo Vanilla 120g | Biscuits | ₹50.00 |
| `7622201412389`| Cadbury Dairy Milk Silk 150g | Chocolates | ₹175.00 |
| `9002490100070`| Red Bull Energy Drink 250ml | Beverage | ₹125.00 |
| `890106301201` | Tropicana Orange Juice 1L | Beverage | ₹95.00 |
| `8901396388431`| Dettol Original Bathing Soap | Personal Care | ₹45.00 |
| `8901058003765` | Maggi 2-Minute Noodles | Instant Food | ₹56.00 |
| `8902519009807` | Classmate Notebook | Stationery | ₹35.00 |
| `8901719128608` | Parle-G Royale | Biscuits | ₹25.00 |
| `8901063029255` | JimJam | Biscuits | ₹20.00 |
| `8901063065406` | Britannia Good Day Biscuits | Biscuits | ₹40.00 |
| `8901499008502`| Doritos Cheese Supreme Nachos | Snacks | ₹50.00 |

---

## 📷 Barcode Scanner Specifications & Architecture

Both the **Customer Self-Checkout** (`/shop`) and the **Cashier Terminal** (`/admin`) use an identical camera barcode engine:

- **Library & Redundancy:** `html5-qrcode` v2.3.8 loaded from `unpkg.com` with automatic fallback to `cdn.jsdelivr.net`.
- **Supported 1D/2D Formats:** EAN-13, EAN-8, UPC-A, UPC-E, Code-128, Code-39, QR Code.
- **Engine Configuration:**
  - **Full-Frame Decoding:** Runs at 10 FPS without fixed `qrbox` boundaries, eliminating `config.qrbox dimensions should not be greater than root element` exceptions.
  - **Non-Destructive CSS:** Retains complete canvas buffer resolution (no `width:0`/`height:0` canvas destruction), allowing ZXing full access to raw image frames.
  - **Adaptive Constraint Ladder:**
    - *Mobile Phones:* Auto-selects rear environment camera (`facingMode: "environment"`) with front camera fallback.
    - *Desktop/POS Terminals:* Connects directly to webcam (`facingMode: "user"`), avoiding `OverconstrainedError`.
  - **Stream Track Optimizations:** Automatically applies `playsinline`, `autoplay`, and continuous autofocus/autoexposure where supported by hardware.
  - **Debounce Protection:** 1.2-second scan throttle prevents duplicate network calls when an item remains in the camera's field of view.
  - **Manual Barcode Fallback:** Dedicated manual SKU/barcode entry input allows cashier and customer to enter items if the physical barcode is torn or unreadable.
  - **Hardware Scanners:** Native keyboard wedge support for USB and Bluetooth 1D/2D barcode guns.

> **Note on Mobile Browsers:** Mobile operating systems (iOS Safari, Android Chrome) enforce camera access **only under Secure Contexts (HTTPS)** or `localhost`. When deploying to production, ensure traffic is served over HTTPS.

---

## ⚙️ Environment Variables (Optional)

| Variable | Default Value | Description |
| :--- | :--- | :--- |
| `ENVIRONMENT` | `production` | Enables HTTPS redirects and security headers |
| `DEBUG` | `false` | Controls SQL query logging |
| `DATABASE_URL` | `sqlite+aiosqlite:///./fastshop.db` | Supports SQLite or Render PostgreSQL (`postgres://` is auto-converted) |
| `CORS_ORIGINS` | `https://*.onrender.com` | Allowed CORS origins for external integrations |
| `BASE_ITEM_SCAN_SECONDS`| `2.5` | Average scan time per item for queue wait time estimates |
| `BASE_PAYMENT_SECONDS`  | `20.0` | Average payment duration |

---

## 📜 License

MIT License. Designed and engineered for high-throughput retail deployments.

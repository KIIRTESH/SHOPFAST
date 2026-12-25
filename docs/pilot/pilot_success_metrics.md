# SHOPFAST — Stage 9 Supervised Pilot Success Criteria & KPI Targets

> **Honesty Rule:** Zero live pilot metrics have been recorded yet. All **`Actual Pilot Result`** cells stay **`PENDING PILOT`** until measured in the real store.

| Metric | Measurement Source | Go / Target Threshold | Actual Pilot Result |
|---|---|---|---|
| **Pilot sample size** | Admin `Business Analytics` & `Customers & Sessions` | `>= 20` supervised customer trips across `>= 2` counters (`>= 3` multi-item carts each) | **PENDING PILOT** |
| **Customer session completion rate** | Completed orders / non-accidental active sessions (excl. intentional cancels) | `>= 90%` complete without staff intervention due to app bug | **PENDING PILOT** |
| **Barcode scan accuracy** | Manual fallback rate & mis-decode reports (`?scandebug=1` + observer sheet) | `>= 95%` first-pass/second-pass camera or wand read on undamaged SKUs | **PENDING PILOT** |
| **Checkout & demo payment reliability** | `orders` / `payments` (`SIMULATED_SUCCESS`) | `100%` paid orders create 1 order + 1 `DEMO-` ref (`0` duplicate charges, `0` silent failures) | **PENDING PILOT** |
| **Counter assignment accuracy** | `order_assignment_logs` & Admin `Store Overview` | `100%` settled orders routed to `ACTIVE` + `AVAILABLE` counters (`0` routed to `OFFLINE`/`PAUSED`; `UNASSIGNED` alerts resolved) | **PENDING PILOT** |
| **Staff acceptance latency** | `accepted_at - assigned_at` (Admin Business Analytics `Avg Wait`) | Median `< 30s`, max `< 120s` (well below `300s` timeout) | **PENDING PILOT** |
| **Verification completion duration** | `verified_at - verification_started_at` (`Avg Verify`) | `< 45s` for `<= 5` items (Express lane) | **PENDING PILOT** |
| **Discrepancy detection & resolution** | Scripted fault test (`>= 3` extra/wrong item scenarios) + live staff logs | `100%` blocked exit clearance until removed or escalated + resolved (`RESOLVE_AND_RESUME`) | **PENDING PILOT** |
| **End-of-pilot inventory consistency** | Physical shelf count vs `physical_stock` + `Inventory Adjustment History` | `0` unexplained unit variances; `0` negative stocks; all adjustments/refunds/expiries accounted for | **PENDING PILOT** |
| **Cross-terminal live WS sync** | Customer Fast-Pass & Staff/Admin dashboards without manual reload | `>= 95%` status transitions reflect `< 3s` (100% accuracy on reconnect/reload) | **PENDING PILOT** |
| **P0/P1 defects & unplanned downtime** | Server logs (`req=` telemetry), browser console checks, incident log | `0` P0/P1 security, stock-loss, or crash incidents; `0` unrecovered crashes | **PENDING PILOT** |

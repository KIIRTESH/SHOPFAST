"""Tests for backend counter-assignment authority, policy enforcement, load accuracy, and concurrency."""
import asyncio
import pytest
import httpx
from sqlalchemy import update, delete

from app.core.config import Settings, settings
from app.db.session import async_session_maker
from app.main import app
from app.models.counter import Counter
from app.models.order import Order
from app.models.payment import Payment


def _order_payload(qty: int = 1, preferred_counter: str | None = None) -> dict:
    body = {
        "payment_method": "UPI",
        "items": [
            {
                "product_barcode": "8901719128608",
                "product_name": "Parle-G Royale",
                "unit_price": 25.0,
                "quantity": qty,
            }
        ],
    }
    if preferred_counter is not None:
        body["preferred_counter"] = preferred_counter
    return body


def test_config_default_and_production_cannot_enable_override():
    default_cfg = Settings(ENVIRONMENT="development")
    assert default_cfg.ALLOW_COUNTER_OVERRIDE is False
    assert default_cfg.counter_override_enabled is False

    # Production forces False even when env/kwarg asks for True
    prod_cfg = Settings(ENVIRONMENT="production", ALLOW_COUNTER_OVERRIDE=True)
    assert prod_cfg.ALLOW_COUNTER_OVERRIDE is False
    assert prod_cfg.counter_override_enabled is False

    # Runtime mutation in production still evaluates to False
    prod_cfg.ALLOW_COUNTER_OVERRIDE = True
    assert prod_cfg.counter_override_enabled is False

    # Staging/arbitrary environment also cannot enable override
    staging_cfg = Settings(ENVIRONMENT="staging", ALLOW_COUNTER_OVERRIDE=True)
    assert staging_cfg.counter_override_enabled is False

    # Explicit dev/test opt-in works
    dev_cfg = Settings(ENVIRONMENT="development", ALLOW_COUNTER_OVERRIDE=True)
    assert dev_cfg.counter_override_enabled is True


@pytest.mark.asyncio
async def test_customer_cannot_override_assigned_counter_by_default(customer_auth_headers):
    assert settings.ALLOW_COUNTER_OVERRIDE is False
    async with async_session_maker() as db:
        await db.execute(delete(Payment))
        await db.execute(delete(Order))
        await db.commit()

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # Express counter 03 is preferred for <= 5 units; requesting 04 must be ignored
        res = await client.post("/api/v1/orders", json=_order_payload(qty=1, preferred_counter="04"), headers=customer_auth_headers)
        assert res.status_code == 201
        assert res.json()["assigned_counter_number"] == "03"

        # Large order (>5 units) avoids express counters; requesting 03 must be ignored.
        # Among idle general counters, 02 wins deterministically (speed_factor 1.1 > 1.0 > 0.95).
        big_res = await client.post("/api/v1/orders", json=_order_payload(qty=6, preferred_counter="03"), headers=customer_auth_headers)
        assert big_res.status_code == 201
        assert big_res.json()["assigned_counter_number"] == "02"


@pytest.mark.asyncio
async def test_invalid_or_inactive_override_falls_back_even_when_override_enabled(customer_auth_headers, allow_counter_override):
    async with async_session_maker() as db:
        await db.execute(delete(Payment))
        await db.execute(delete(Order))
        await db.execute(update(Counter).where(Counter.counter_number == "04").values(is_active=False))
        await db.commit()

    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            r_missing = await client.post("/api/v1/orders", json=_order_payload(qty=1, preferred_counter="99"), headers=customer_auth_headers)
            assert r_missing.status_code == 201
            assert r_missing.json()["assigned_counter_number"] == "03"

            # With 03 now at effective load 0.5, inactive 04 must be ignored
            # and the other express counter 07 (-0.5 effective load) must be chosen.
            r_inactive = await client.post("/api/v1/orders", json=_order_payload(qty=1, preferred_counter="04"), headers=customer_auth_headers)
            assert r_inactive.status_code == 201
            assert r_inactive.json()["assigned_counter_number"] == "07"
    finally:
        async with async_session_maker() as db:
            await db.execute(update(Counter).where(Counter.counter_number == "04").values(is_active=True))
            await db.commit()


@pytest.mark.asyncio
async def test_no_active_counters_returns_503(customer_auth_headers):
    async with async_session_maker() as db:
        await db.execute(update(Counter).values(is_active=False))
        await db.commit()
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            res = await client.post("/api/v1/orders", json=_order_payload(qty=1), headers=customer_auth_headers)
            assert res.status_code == 503
    finally:
        async with async_session_maker() as db:
            await db.execute(update(Counter).values(is_active=True))
            await db.commit()


@pytest.mark.asyncio
async def test_cancelled_and_refunded_orders_do_not_inflate_counter_load(customer_auth_headers):
    async with async_session_maker() as db:
        await db.execute(delete(Payment))
        await db.execute(delete(Order))
        # Seed 5 cancelled/refunded unverified orders on Counter 01 and 1 active pending on Counter 02 & 04
        for idx in range(5):
            db.add(Order(
                order_number=f"FS-CAN{idx:03d}",
                customer_identifier="Cancelled User",
                subtotal=25.0, tax_amount=1.25, discount_amount=0.0, total_amount=26.25,
                payment_status="REFUNDED" if idx % 2 else "PAID",
                verification_status="CANCELLED",
                is_verified_by_cashier=False,
                assigned_counter_number="01",
                qr_token=f"FS-CAN{idx:03d}",
            ))
        for cnum in ("02", "04"):
            db.add(Order(
                order_number=f"FS-ACT{cnum}",
                customer_identifier="Active User",
                subtotal=25.0, tax_amount=1.25, discount_amount=0.0, total_amount=26.25,
                payment_status="PAID",
                verification_status="PENDING",
                is_verified_by_cashier=False,
                assigned_counter_number=cnum,
                qr_token=f"FS-ACT{cnum}",
            ))
        await db.commit()

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # Large order (>5 units) avoids express counters 03 and 07.
        # Because cancelled/refunded orders on 01 are excluded, 01 has load 0 (lowest).
        res = await client.post("/api/v1/orders", json=_order_payload(qty=6), headers=customer_auth_headers)
        assert res.status_code == 201
        assert res.json()["assigned_counter_number"] == "01"


@pytest.mark.asyncio
async def test_concurrent_order_assignment_distributes_load(customer_auth_headers):
    async with async_session_maker() as db:
        await db.execute(delete(Payment))
        await db.execute(delete(Order))
        await db.commit()

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # 6 concurrent large orders (>5 units) must spread evenly across general counters 01, 02, 04
        responses = await asyncio.gather(*[
            client.post("/api/v1/orders", json=_order_payload(qty=6), headers=customer_auth_headers)
            for _ in range(6)
        ])
        assert all(r.status_code == 201 for r in responses), [r.text for r in responses]
        counts: dict[str, int] = {}
        for r in responses:
            c = r.json()["assigned_counter_number"]
            counts[c] = counts.get(c, 0) + 1
        assert counts == {"01": 2, "02": 2, "04": 2}

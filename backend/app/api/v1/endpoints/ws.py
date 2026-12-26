import logging
from datetime import datetime, timezone
from typing import Optional, Tuple
from fastapi import APIRouter, WebSocket, WebSocketDisconnect, Query, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from app.db.session import engine
from app.models.session import UserSession
from app.models.user import User
from app.services.websocket_manager import ws_manager

logger = logging.getLogger("fastshop.ws_router")
router = APIRouter(tags=["WebSockets"])


async def _get_user_from_token(token: Optional[str]) -> Tuple[bool, Optional[User]]:
    """
    Validates a session token asynchronously without keeping an open DB session.
    Returns (is_token_present, user_or_none).
    """
    if not token or not token.strip():
        return False, None

    clean_token = token.removeprefix("Bearer ").strip()
    async with AsyncSession(engine) as db:
        stmt = select(UserSession).where(UserSession.token == clean_token)
        res = await db.execute(stmt)
        session = res.scalars().first()
        if not session:
            return True, None

        now = datetime.now(timezone.utc)
        exp = session.expires_at
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        if exp < now:
            return True, None

        user = session.user
        if not user or not user.is_active:
            return True, None

        return True, user


async def _authorize_counter_ws(token: Optional[str], counter_number: str) -> bool:
    """Allow store_admin on any counter, or staff/counter-admin on their own counter only."""
    has_token, user = await _get_user_from_token(token)
    if not has_token or not user:
        return False
    if user.role == "store_admin":
        return True
    if user.role in ("admin", "staff"):
        return bool(user.counter_number and user.counter_number == counter_number)
    return False


async def _authorize_order_ws(token: Optional[str], order_number: str) -> bool:
    """Allow order owner, assigned counter staff, or store_admin."""
    has_token, user = await _get_user_from_token(token)
    if not has_token or not user:
        return False
    if user.role == "store_admin":
        return True

    from app.models.order import Order
    async with AsyncSession(engine) as db:
        res = await db.execute(select(Order).where(Order.order_number == order_number))
        order = res.scalars().first()
    if not order:
        return False
    if user.role in ("admin", "staff"):
        return bool(user.counter_number and order.assigned_counter_number == user.counter_number)
    return order.user_id == user.id


async def _authorize_cart_ws(token: Optional[str], cart_id: str) -> bool:
    """Allow cart owner or store_admin; reject anonymous, other customers, and unassigned staff."""
    has_token, user = await _get_user_from_token(token)
    if not has_token or not user:
        return False
    if user.role == "store_admin":
        return True

    from app.models.cart import Cart
    async with AsyncSession(engine) as db:
        res = await db.execute(select(Cart).where(Cart.id == cart_id))
        cart = res.scalars().first()
    if not cart:
        return False
    if cart.user_id is not None:
        return cart.user_id == user.id
    return bool(cart.customer_identifier and cart.customer_identifier == user.username)


@router.websocket("/ws/counter/{counter_number}")
async def counter_websocket_endpoint(
    websocket: WebSocket,
    counter_number: str,
    token: Optional[str] = Query(None)
):
    """
    Real-time WebSocket connection for Counter POS screens.
    Requires authenticated staff assigned to this counter, or store_admin.
    """
    if not await _authorize_counter_ws(token, counter_number):
        logger.warning(f"Unauthorized WS subscription attempt to Counter {counter_number}")
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    channel = f"counter:{counter_number}"
    await ws_manager.connect(websocket, channel)
    
    try:
        while True:
            data = await websocket.receive_text()
            if data == "ping":
                await websocket.send_text('{"event":"pong"}')
    except WebSocketDisconnect:
        ws_manager.disconnect(websocket, channel)
    except Exception as e:
        logger.warning(f"WebSocket connection error on {channel}: {e}")
        ws_manager.disconnect(websocket, channel)


@router.websocket("/ws/store-overview")
async def store_overview_websocket(
    websocket: WebSocket,
    token: Optional[str] = Query(None)
):
    """Authenticated WebSocket feed for store-wide catalog, stock, and counter open/closed updates."""
    has_token, user = await _get_user_from_token(token)
    if not has_token or not user:
        logger.warning("Unauthorized attempt to connect to /ws/store-overview")
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    channel = "global"
    await ws_manager.connect(websocket, channel)
    try:
        while True:
            data = await websocket.receive_text()
            if data == "ping":
                await websocket.send_text('{"event":"pong"}')
    except WebSocketDisconnect:
        ws_manager.disconnect(websocket, channel)


@router.websocket("/ws/admin")
async def admin_websocket_endpoint(
    websocket: WebSocket,
    token: Optional[str] = Query(None)
):
    """
    Real-time WebSocket connection for Store Administrator.
    Strictly requires authenticated store_admin session.
    """
    has_token, user = await _get_user_from_token(token)
    if not has_token or not user or user.role != "store_admin":
        logger.warning("Unauthorized attempt to connect to /ws/admin")
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    channel = "admin"
    await ws_manager.connect(websocket, channel)
    try:
        while True:
            data = await websocket.receive_text()
            if data == "ping":
                await websocket.send_text('{"event":"pong"}')
    except WebSocketDisconnect:
        ws_manager.disconnect(websocket, channel)


@router.websocket("/ws/order/{order_number}")
async def order_websocket_endpoint(
    websocket: WebSocket,
    order_number: str,
    token: Optional[str] = Query(None)
):
    """Real-time customer tracking feed for a specific order (owner, assigned staff, or store_admin)."""
    if not await _authorize_order_ws(token, order_number):
        logger.warning(f"Unauthorized attempt to connect to /ws/order/{order_number}")
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    channel = f"order:{order_number}"
    await ws_manager.connect(websocket, channel)
    try:
        while True:
            data = await websocket.receive_text()
            if data == "ping":
                await websocket.send_text('{"event":"pong"}')
    except WebSocketDisconnect:
        ws_manager.disconnect(websocket, channel)


@router.websocket("/ws/cart/{cart_id}")
async def cart_websocket_endpoint(
    websocket: WebSocket,
    cart_id: str,
    token: Optional[str] = Query(None)
):
    """Real-time cart feed strictly for the authenticated cart owner or store_admin."""
    if not await _authorize_cart_ws(token, cart_id):
        logger.warning("Unauthorized attempt to connect to /ws/cart")
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    channel = f"cart:{cart_id}"
    await ws_manager.connect(websocket, channel)
    try:
        while True:
            data = await websocket.receive_text()
            if data == "ping":
                await websocket.send_text('{"event":"pong"}')
    except WebSocketDisconnect:
        ws_manager.disconnect(websocket, channel)
    except Exception as e:
        logger.warning(f"WebSocket connection error on {channel}: {e}")
        ws_manager.disconnect(websocket, channel)


@router.websocket("/ws")
async def generic_ws_router(
    websocket: WebSocket,
    counter_number: Optional[str] = Query(None),
    order_number: Optional[str] = Query(None),
    cart_id: Optional[str] = Query(None),
    channel: Optional[str] = Query(None),
    token: Optional[str] = Query(None)
):
    """
    Unified WebSocket endpoint supporting query parameters:
    ?counter_number=01&token=...
    ?order_number=FS-XXXX&token=...
    ?cart_id=...&token=...
    ?channel=admin&token=...
    """
    target_channel = "global"

    if channel == "admin":
        has_token, user = await _get_user_from_token(token)
        if not has_token or not user or user.role != "store_admin":
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
            return
        target_channel = "admin"
    elif counter_number:
        if not await _authorize_counter_ws(token, counter_number):
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
            return
        target_channel = f"counter:{counter_number}"
    elif order_number:
        if not await _authorize_order_ws(token, order_number):
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
            return
        target_channel = f"order:{order_number}"
    elif cart_id:
        if not await _authorize_cart_ws(token, cart_id):
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
            return
        target_channel = f"cart:{cart_id}"
    else:
        has_token, user = await _get_user_from_token(token)
        if not has_token or not user:
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
            return

    await ws_manager.connect(websocket, target_channel)
    try:
        while True:
            data = await websocket.receive_text()
            if data == "ping":
                await websocket.send_text('{"event":"pong"}')
    except WebSocketDisconnect:
        ws_manager.disconnect(websocket, target_channel)
    except Exception as e:
        logger.warning(f"WebSocket error on {target_channel}: {e}")
        ws_manager.disconnect(websocket, target_channel)

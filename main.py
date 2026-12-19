"""RikShare – Geo-Spatial Auto-Pooling & Dynamic Fare-Splitting Engine.

Two-sided peer-to-peer Auto-Rickshaw Ride-Sharing, Fare-Splitting, and
Driver Dispatch web application. Designed to run comfortably under 150 MB RAM
using FastAPI, SQLite3, hashlib, secrets, and pure Python math.
"""

from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import math
import os
import secrets
import sqlite3
from typing import Literal, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, status
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")
DB_PATH = os.environ.get("RIKSHARE_DB_PATH", os.path.join(BASE_DIR, "rikshare.db"))

EARTH_RADIUS_KM = 6371.0
MAX_AUTO_SEATS = 3
PICKUP_MATCH_RADIUS_KM = 0.8
DROP_MATCH_RADIUS_KM = 1.0
CORRIDOR_MAX_ANGLE_DEG = 35.0
SESSION_TTL_DAYS = 7


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


def hash_password(password: str, salt: Optional[str] = None) -> str:
    """Create a salted SHA-256 password hash using stdlib hashlib + secrets."""
    actual_salt = salt or secrets.token_hex(16)
    digest = hashlib.sha256(f"{actual_salt}{password}".encode("utf-8")).hexdigest()
    return f"{actual_salt}${digest}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify password against salted SHA-256 hash using constant-time compare."""
    if "$" not in stored_hash:
        return False
    salt, _ = stored_hash.split("$", 1)
    candidate = hash_password(password, salt=salt)
    return hmac.compare_digest(candidate, stored_hash)


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Calculate great-circle distance in kilometers between two coordinates."""
    d_lat = math.radians(lat2 - lat1)
    d_lng = math.radians(lng2 - lng1)
    a = (
        math.sin(d_lat / 2) ** 2
        + math.cos(math.radians(lat1))
        * math.cos(math.radians(lat2))
        * math.sin(d_lng / 2) ** 2
    )
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return EARTH_RADIUS_KM * c


def bearing_deg(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Calculate forward azimuth bearing in degrees (0-360) from point 1 to point 2."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_lng = math.radians(lng2 - lng1)
    x = math.sin(d_lng) * math.cos(phi2)
    y = math.cos(phi1) * math.sin(phi2) - math.sin(phi1) * math.cos(phi2) * math.cos(d_lng)
    return (math.degrees(math.atan2(x, y)) + 360.0) % 360.0


def angle_diff_deg(a1: float, a2: float) -> float:
    """Return smallest angular difference in degrees between two bearings."""
    diff = abs(a1 - a2) % 360.0
    return diff if diff <= 180.0 else 360.0 - diff


def calculate_auto_fare(distance_km: float) -> int:
    """Calculate auto-rickshaw fare: Base Rs 25 for first 1.5 km + Rs 15/km after."""
    safe_dist = max(0.2, distance_km)
    if safe_dist <= 1.5:
        return 25
    return round(25.0 + (safe_dist - 1.5) * 15.0)


def allocate_proportional_shares(total_fare: int, distances: list[float]) -> list[int]:
    """Split total_fare proportionally by distance, rounded cleanly to nearest Rs 1."""
    if not distances:
        return []
    total_dist = sum(max(0.1, d) for d in distances)
    raw_shares = [total_fare * (max(0.1, d) / total_dist) for d in distances]
    floored = [math.floor(x) for x in raw_shares]
    remainder = total_fare - sum(floored)

    order = sorted(
        range(len(raw_shares)),
        key=lambda idx: (raw_shares[idx] - floored[idx], -idx),
        reverse=True,
    )
    for i in range(max(0, remainder)):
        floored[order[i % len(order)]] += 1
    return floored


@contextmanager
def get_db():
    """Yield a short-lived SQLite connection configured for low-memory concurrency."""
    conn = sqlite3.connect(DB_PATH, timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def ensure_columns(
    conn: sqlite3.Connection, table_name: str, column_defs: list[tuple[str, str]]
) -> None:
    """Idempotently add missing columns to an existing SQLite table."""
    existing = {
        row["name"]
        for row in conn.execute(f"PRAGMA table_info({table_name})").fetchall()
    }
    for col_name, col_sql in column_defs:
        if col_name not in existing:
            conn.execute(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_sql}")


def init_db() -> None:
    """Create/migrate SQLite schema and ensure no demo accounts remain."""
    with get_db() as conn:
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                role TEXT NOT NULL DEFAULT 'passenger',
                full_name TEXT NOT NULL,
                identifier TEXT NOT NULL UNIQUE,
                phone TEXT NOT NULL DEFAULT '',
                password_hash TEXT NOT NULL,
                commuter_badge TEXT NOT NULL DEFAULT 'Daily Commuter',
                vehicle_number TEXT NOT NULL DEFAULT '',
                vehicle_model TEXT NOT NULL DEFAULT '',
                license_number TEXT NOT NULL DEFAULT '',
                seat_capacity INTEGER NOT NULL DEFAULT 3,
                is_online INTEGER NOT NULL DEFAULT 0,
                rides_shared INTEGER NOT NULL DEFAULT 0,
                total_saved INTEGER NOT NULL DEFAULT 0,
                trips_completed INTEGER NOT NULL DEFAULT 0,
                total_earnings INTEGER NOT NULL DEFAULT 0,
                is_demo INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS sessions (
                token TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS rides (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                creator_id INTEGER NOT NULL,
                driver_id INTEGER,
                status TEXT NOT NULL,
                is_solo INTEGER NOT NULL DEFAULT 0,
                pickup_label TEXT NOT NULL,
                pickup_lat REAL NOT NULL,
                pickup_lng REAL NOT NULL,
                drop_label TEXT NOT NULL,
                drop_lat REAL NOT NULL,
                drop_lng REAL NOT NULL,
                primary_distance_km REAL NOT NULL,
                total_fare INTEGER NOT NULL,
                max_seats INTEGER NOT NULL DEFAULT 3,
                seats_occupied INTEGER NOT NULL DEFAULT 1,
                auto_number TEXT NOT NULL DEFAULT '',
                driver_name TEXT NOT NULL DEFAULT '',
                driver_phone TEXT NOT NULL DEFAULT '',
                vehicle_number TEXT NOT NULL DEFAULT '',
                vehicle_model TEXT NOT NULL DEFAULT '',
                license_number TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                started_at TEXT,
                completed_at TEXT,
                FOREIGN KEY (creator_id) REFERENCES users(id) ON DELETE CASCADE,
                FOREIGN KEY (driver_id) REFERENCES users(id) ON DELETE SET NULL
            );

            CREATE TABLE IF NOT EXISTS ride_riders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ride_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                seats_requested INTEGER NOT NULL DEFAULT 1,
                pickup_label TEXT NOT NULL,
                pickup_lat REAL NOT NULL,
                pickup_lng REAL NOT NULL,
                drop_label TEXT NOT NULL,
                drop_lat REAL NOT NULL,
                drop_lng REAL NOT NULL,
                distance_km REAL NOT NULL,
                solo_fare INTEGER NOT NULL,
                split_fare INTEGER NOT NULL,
                saved_amount INTEGER NOT NULL DEFAULT 0,
                joined_at TEXT NOT NULL,
                UNIQUE(ride_id, user_id),
                FOREIGN KEY (ride_id) REFERENCES rides(id) ON DELETE CASCADE,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ride_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                sender_name TEXT NOT NULL,
                sender_badge TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY (ride_id) REFERENCES rides(id) ON DELETE CASCADE,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS split_requests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ride_id INTEGER NOT NULL,
                requester_id INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                seats_requested INTEGER NOT NULL DEFAULT 1,
                pickup_label TEXT NOT NULL,
                pickup_lat REAL NOT NULL,
                pickup_lng REAL NOT NULL,
                drop_label TEXT NOT NULL,
                drop_lat REAL NOT NULL,
                drop_lng REAL NOT NULL,
                distance_km REAL NOT NULL,
                solo_fare INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                responded_at TEXT,
                FOREIGN KEY (ride_id) REFERENCES rides(id) ON DELETE CASCADE,
                FOREIGN KEY (requester_id) REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_rides_status ON rides(status);
            CREATE INDEX IF NOT EXISTS idx_rides_driver ON rides(driver_id);
            CREATE INDEX IF NOT EXISTS idx_ride_riders_ride ON ride_riders(ride_id);
            CREATE INDEX IF NOT EXISTS idx_messages_ride ON messages(ride_id);
            CREATE INDEX IF NOT EXISTS idx_split_req_ride ON split_requests(ride_id, status);
            CREATE INDEX IF NOT EXISTS idx_split_req_user ON split_requests(requester_id, status);
            """
        )

        # Ensure backward compatibility if upgrading an existing database file.
        ensure_columns(
            conn,
            "users",
            [
                ("role", "TEXT NOT NULL DEFAULT 'passenger'"),
                ("phone", "TEXT NOT NULL DEFAULT ''"),
                ("vehicle_number", "TEXT NOT NULL DEFAULT ''"),
                ("vehicle_model", "TEXT NOT NULL DEFAULT ''"),
                ("license_number", "TEXT NOT NULL DEFAULT ''"),
                ("seat_capacity", "INTEGER NOT NULL DEFAULT 3"),
                ("is_online", "INTEGER NOT NULL DEFAULT 0"),
                ("trips_completed", "INTEGER NOT NULL DEFAULT 0"),
                ("total_earnings", "INTEGER NOT NULL DEFAULT 0"),
                ("upi_id", "TEXT NOT NULL DEFAULT ''"),
            ],
        )
        ensure_columns(
            conn,
            "rides",
            [
                ("driver_id", "INTEGER"),
                ("is_solo", "INTEGER NOT NULL DEFAULT 0"),
                ("driver_name", "TEXT NOT NULL DEFAULT ''"),
                ("driver_phone", "TEXT NOT NULL DEFAULT ''"),
                ("driver_upi", "TEXT NOT NULL DEFAULT ''"),
                ("vehicle_number", "TEXT NOT NULL DEFAULT ''"),
                ("vehicle_model", "TEXT NOT NULL DEFAULT ''"),
                ("license_number", "TEXT NOT NULL DEFAULT ''"),
                ("started_at", "TEXT"),
            ],
        )
        ensure_columns(
            conn,
            "ride_riders",
            [
                ("payment_status", "TEXT NOT NULL DEFAULT 'unpaid'"),
                ("payment_method", "TEXT NOT NULL DEFAULT ''"),
                ("paid_at", "TEXT"),
            ],
        )

        # Normalize legacy ride statuses if present.
        conn.execute(
            "UPDATE rides SET status = 'searching_pool' WHERE status = 'searching'"
        )
        conn.execute(
            "UPDATE rides SET status = 'waiting_driver' WHERE status IN ('matched', 'active', 'solo')"
        )

        conn.execute("DELETE FROM users WHERE is_demo = 1")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Initialize SQLite database on startup."""
    init_db()
    yield


app = FastAPI(
    title="RikShare",
    description="Geo-Spatial Auto-Pooling & Dynamic Fare-Splitting Engine",
    version="2.0.0",
    lifespan=lifespan,
)


# ---------------------------------------------------------------------------
# Pydantic Schemas
# ---------------------------------------------------------------------------
class RegisterRequest(BaseModel):
    role: Literal["passenger", "driver"] = "passenger"
    full_name: str = Field(..., min_length=2, max_length=60)
    identifier: str = Field(..., min_length=3, max_length=80)
    password: str = Field(..., min_length=4, max_length=128)
    commuter_badge: str = Field(default="Daily Commuter", min_length=2, max_length=32)
    vehicle_number: str = Field(default="", max_length=24)
    vehicle_model: str = Field(default="", max_length=48)
    license_number: str = Field(default="", max_length=36)
    seat_capacity: int = Field(default=3, ge=1, le=6)
    upi_id: str = Field(default="", max_length=64)


class LoginRequest(BaseModel):
    identifier: str = Field(..., min_length=3, max_length=80)
    password: str = Field(..., min_length=1, max_length=128)


class RidePoint(BaseModel):
    label: str = Field(..., min_length=1, max_length=120)
    lat: float = Field(..., ge=-90.0, le=90.0)
    lng: float = Field(..., ge=-180.0, le=180.0)


class RideSearchRequest(BaseModel):
    pickup: RidePoint
    drop: RidePoint
    seats_requested: int = Field(default=1, ge=1, le=2)
    route_distance_km: Optional[float] = Field(default=None, gt=0.05, le=120.0)
    exclude_ride_ids: list[int] = Field(default_factory=list)


class RideCreateRequest(RideSearchRequest):
    mode: Literal["searching_pool", "waiting_driver"] = "waiting_driver"
    is_solo: bool = False


class RideJoinRequest(BaseModel):
    pickup: RidePoint
    drop: RidePoint
    seats_requested: int = Field(default=1, ge=1, le=2)
    route_distance_km: Optional[float] = Field(default=None, gt=0.05, le=120.0)


class DutyToggleRequest(BaseModel):
    is_online: bool


class MessageRequest(BaseModel):
    content: str = Field(..., min_length=1, max_length=280)


class SplitRespondRequest(BaseModel):
    action: Literal["accept", "decline"]


class DriverUpiRequest(BaseModel):
    upi_id: str = Field(..., min_length=3, max_length=64)


class PaymentIntentRequest(BaseModel):
    method: Literal["upi", "cash"]


class MarkPaidRequest(BaseModel):
    paid: bool = True
    method: Literal["upi", "cash"] = "upi"


# ---------------------------------------------------------------------------
# Auth & Role Helpers
# ---------------------------------------------------------------------------
def serialize_user(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "role": row["role"],
        "full_name": row["full_name"],
        "identifier": row["identifier"],
        "phone": row["phone"] or row["identifier"],
        "commuter_badge": row["commuter_badge"],
        "vehicle_number": row["vehicle_number"],
        "vehicle_model": row["vehicle_model"],
        "license_number": row["license_number"],
        "seat_capacity": row["seat_capacity"],
        "is_online": bool(row["is_online"]),
        "rides_shared": row["rides_shared"],
        "total_saved": row["total_saved"],
        "trips_completed": row["trips_completed"],
        "total_earnings": row["total_earnings"],
        "upi_id": row["upi_id"],
        "is_demo": bool(row["is_demo"]),
    }


def create_session(conn: sqlite3.Connection, user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    expires = now + timedelta(days=SESSION_TTL_DAYS)
    conn.execute(
        "INSERT INTO sessions (token, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
        (token, user_id, now.isoformat(), expires.isoformat()),
    )
    return token


def get_current_user(authorization: Optional[str] = Header(default=None)) -> dict:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid Bearer token",
        )
    token = authorization[7:].strip()
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Empty session token",
        )
    with get_db() as conn:
        row = conn.execute(
            """
            SELECT u.*, s.expires_at
            FROM sessions s
            JOIN users u ON u.id = s.user_id
            WHERE s.token = ?
            """,
            (token,),
        ).fetchone()
        if not row:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Session expired or invalid",
            )
        if datetime.fromisoformat(row["expires_at"]) < datetime.now(timezone.utc):
            conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Session expired",
            )
        user = serialize_user(row)
        user["token"] = token
        return user


def require_driver(current_user: dict = Depends(get_current_user)) -> dict:
    if current_user["role"] != "driver":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Auto Driver (Captain) access required.",
        )
    return current_user


def require_passenger(current_user: dict = Depends(get_current_user)) -> dict:
    if current_user["role"] != "passenger":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Passenger account required for this action.",
        )
    return current_user


# ---------------------------------------------------------------------------
# Geo-Spatial Matching & Fare Recalculation Helpers
# ---------------------------------------------------------------------------
def resolve_trip_distance_km(
    pickup: RidePoint, drop: RidePoint, route_distance_km: Optional[float]
) -> float:
    """Use OSRM road distance when supplied and reasonable, else Haversine fallback."""
    straight_km = haversine_km(pickup.lat, pickup.lng, drop.lat, drop.lng)
    if straight_km < 0.1:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Pickup and drop points must be at least 100 meters apart.",
        )
    if route_distance_km is not None and route_distance_km >= straight_km * 0.9:
        return round(min(route_distance_km, straight_km * 3.5 + 2.0), 2)
    return round(straight_km, 2)


def evaluate_geo_match(
    host_ride: sqlite3.Row, pickup: RidePoint, drop: RidePoint
) -> Optional[dict]:
    """Check if incoming rider's pickup & drop match host_ride using pure Python math."""
    pickup_dist_km = haversine_km(
        host_ride["pickup_lat"], host_ride["pickup_lng"], pickup.lat, pickup.lng
    )
    if pickup_dist_km > PICKUP_MATCH_RADIUS_KM:
        return None

    drop_dist_km = haversine_km(
        host_ride["drop_lat"], host_ride["drop_lng"], drop.lat, drop.lng
    )
    primary_straight_km = haversine_km(
        host_ride["pickup_lat"],
        host_ride["pickup_lng"],
        host_ride["drop_lat"],
        host_ride["drop_lng"],
    )
    incoming_straight_km = haversine_km(pickup.lat, pickup.lng, drop.lat, drop.lng)
    if primary_straight_km < 0.1 or incoming_straight_km < 0.1:
        return None

    b_host = bearing_deg(
        host_ride["pickup_lat"],
        host_ride["pickup_lng"],
        host_ride["drop_lat"],
        host_ride["drop_lng"],
    )
    b_in_from_host = bearing_deg(
        host_ride["pickup_lat"], host_ride["pickup_lng"], drop.lat, drop.lng
    )
    b_in_own = bearing_deg(pickup.lat, pickup.lng, drop.lat, drop.lng)
    b_host_from_in = bearing_deg(
        pickup.lat, pickup.lng, host_ride["drop_lat"], host_ride["drop_lng"]
    )

    corridor_angle = min(
        angle_diff_deg(b_host, b_in_from_host),
        angle_diff_deg(b_host, b_in_own),
    )
    reverse_corridor_angle = min(
        angle_diff_deg(b_in_own, b_host_from_in),
        angle_diff_deg(b_in_own, b_host),
    )

    in_drop_proximity = drop_dist_km <= DROP_MATCH_RADIUS_KM
    along_host_corridor = (
        corridor_angle <= CORRIDOR_MAX_ANGLE_DEG
        and incoming_straight_km <= primary_straight_km + 0.15
    )
    host_along_in_corridor = (
        reverse_corridor_angle <= CORRIDOR_MAX_ANGLE_DEG
        and primary_straight_km <= incoming_straight_km + 0.15
    )

    if not (in_drop_proximity or along_host_corridor or host_along_in_corridor):
        return None

    longer = max(primary_straight_km, incoming_straight_km)
    shorter = min(primary_straight_km, incoming_straight_km)
    if in_drop_proximity:
        overlap_pct = round(max(78.0, min(99.0, 100.0 - (drop_dist_km * 12.0))))
        match_reason = f"Drops within {round(drop_dist_km * 1000)}m"
    else:
        best_angle = min(corridor_angle, reverse_corridor_angle)
        ratio = shorter / longer if longer > 0 else 1.0
        overlap_pct = round(max(62.0, min(96.0, ratio * 100.0 - best_angle * 0.4)))
        match_reason = f"Same corridor ({round(best_angle)}° alignment)"

    return {
        "pickup_distance_m": round(pickup_dist_km * 1000),
        "drop_distance_m": round(drop_dist_km * 1000),
        "overlap_pct": overlap_pct,
        "match_reason": match_reason,
    }


def recalculate_ride_fares(conn: sqlite3.Connection, ride_id: int) -> None:
    """Recompute total auto fare and proportional split shares for all riders in a ride."""
    riders = conn.execute(
        "SELECT * FROM ride_riders WHERE ride_id = ? ORDER BY id ASC", (ride_id,)
    ).fetchall()
    if not riders:
        return

    max_distance_km = max(r["distance_km"] for r in riders)
    total_fare = calculate_auto_fare(max_distance_km)
    total_seats = sum(r["seats_requested"] for r in riders)

    if len(riders) == 1:
        r = riders[0]
        solo = calculate_auto_fare(r["distance_km"])
        conn.execute(
            "UPDATE ride_riders SET split_fare = ?, saved_amount = 0 WHERE id = ?",
            (solo, r["id"]),
        )
        conn.execute(
            "UPDATE rides SET primary_distance_km = ?, total_fare = ?, seats_occupied = ? WHERE id = ?",
            (max_distance_km, solo, total_seats, ride_id),
        )
        return

    distances = [r["distance_km"] for r in riders]
    shares = allocate_proportional_shares(total_fare, distances)
    for rider_row, share in zip(riders, shares):
        saved = max(0, rider_row["solo_fare"] - share)
        conn.execute(
            "UPDATE ride_riders SET split_fare = ?, saved_amount = ? WHERE id = ?",
            (share, saved, rider_row["id"]),
        )

    conn.execute(
        "UPDATE rides SET primary_distance_km = ?, total_fare = ?, seats_occupied = ? WHERE id = ?",
        (max_distance_km, total_fare, total_seats, ride_id),
    )


def build_ride_payload(conn: sqlite3.Connection, ride_id: int) -> dict:
    """Assemble full ride state including riders, assigned driver vehicle card, and messages."""
    ride = conn.execute("SELECT * FROM rides WHERE id = ?", (ride_id,)).fetchone()
    if not ride:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ride not found")

    riders = conn.execute(
        """
        SELECT rr.*, u.full_name, u.commuter_badge
        FROM ride_riders rr
        JOIN users u ON u.id = rr.user_id
        WHERE rr.ride_id = ?
        ORDER BY rr.id ASC
        """,
        (ride_id,),
    ).fetchall()

    messages = conn.execute(
        """
        SELECT id, user_id, sender_name, sender_badge, content, created_at
        FROM messages
        WHERE ride_id = ?
        ORDER BY id ASC
        """,
        (ride_id,),
    ).fetchall()

    total_rider_distance = sum(r["distance_km"] for r in riders) or 1.0
    existing_distances = [r["distance_km"] for r in riders]

    pending_reqs_rows = conn.execute(
        """
        SELECT sr.*, u.full_name AS requester_name, u.commuter_badge AS requester_badge
        FROM split_requests sr
        JOIN users u ON u.id = sr.requester_id
        WHERE sr.ride_id = ? AND sr.status = 'pending'
        ORDER BY sr.id ASC
        """,
        (ride_id,),
    ).fetchall()

    pending_split_requests = []
    for sr in pending_reqs_rows:
        all_dists = existing_distances + [sr["distance_km"]]
        combined_fare = calculate_auto_fare(max(all_dists))
        shares = allocate_proportional_shares(combined_fare, all_dists)
        pending_split_requests.append(
            {
                "id": sr["id"],
                "ride_id": sr["ride_id"],
                "requester_id": sr["requester_id"],
                "requester_name": sr["requester_name"],
                "requester_badge": sr["requester_badge"],
                "seats_requested": sr["seats_requested"],
                "pickup_label": sr["pickup_label"],
                "pickup_lat": sr["pickup_lat"],
                "pickup_lng": sr["pickup_lng"],
                "drop_label": sr["drop_label"],
                "drop_lat": sr["drop_lat"],
                "drop_lng": sr["drop_lng"],
                "distance_km": sr["distance_km"],
                "solo_fare": sr["solo_fare"],
                "projected_host_fare": shares[0] if shares else ride["total_fare"],
                "projected_requester_fare": shares[-1] if shares else sr["solo_fare"],
                "projected_total_fare": combined_fare,
                "created_at": sr["created_at"],
            }
        )

    driver_card = None
    if ride["driver_id"]:
        driver_card = {
            "driver_id": ride["driver_id"],
            "driver_name": ride["driver_name"],
            "driver_phone": ride["driver_phone"],
            "driver_upi": ride["driver_upi"],
            "vehicle_number": ride["vehicle_number"],
            "vehicle_model": ride["vehicle_model"],
            "license_number": ride["license_number"],
            "seat_capacity": ride["max_seats"],
        }

    return {
        "id": ride["id"],
        "creator_id": ride["creator_id"],
        "driver_id": ride["driver_id"],
        "status": ride["status"],
        "is_solo": bool(ride["is_solo"]),
        "pickup_label": ride["pickup_label"],
        "pickup_lat": ride["pickup_lat"],
        "pickup_lng": ride["pickup_lng"],
        "drop_label": ride["drop_label"],
        "drop_lat": ride["drop_lat"],
        "drop_lng": ride["drop_lng"],
        "primary_distance_km": ride["primary_distance_km"],
        "total_fare": ride["total_fare"],
        "max_seats": ride["max_seats"],
        "seats_occupied": ride["seats_occupied"],
        "available_seats": max(0, ride["max_seats"] - ride["seats_occupied"]),
        "auto_number": ride["vehicle_number"] or ride["auto_number"],
        "driver": driver_card,
        "created_at": ride["created_at"],
        "started_at": ride["started_at"],
        "completed_at": ride["completed_at"],
        "riders": [
            {
                "user_id": r["user_id"],
                "full_name": r["full_name"],
                "commuter_badge": r["commuter_badge"],
                "seats_requested": r["seats_requested"],
                "pickup_label": r["pickup_label"],
                "pickup_lat": r["pickup_lat"],
                "pickup_lng": r["pickup_lng"],
                "drop_label": r["drop_label"],
                "drop_lat": r["drop_lat"],
                "drop_lng": r["drop_lng"],
                "distance_km": r["distance_km"],
                "distance_share_pct": round((r["distance_km"] / total_rider_distance) * 100),
                "solo_fare": r["solo_fare"],
                "split_fare": r["split_fare"],
                "saved_amount": r["saved_amount"],
                "payment_status": r["payment_status"],
                "payment_method": r["payment_method"],
                "paid_at": r["paid_at"],
            }
            for r in riders
        ],
        "messages": [dict(m) for m in messages],
        "pending_split_requests": pending_split_requests,
    }


def insert_rider_and_create_ride(
    conn: sqlite3.Connection,
    user: dict,
    payload: RideSearchRequest,
    ride_status: str,
    is_solo: bool = False,
) -> dict:
    """Insert a new ride and its initial rider row, returning full ride state."""
    dist_km = resolve_trip_distance_km(
        payload.pickup, payload.drop, payload.route_distance_km
    )
    solo_fare = calculate_auto_fare(dist_km)
    now = utc_now_iso()

    cur = conn.execute(
        """
        INSERT INTO rides (
            creator_id, driver_id, status, is_solo, pickup_label, pickup_lat, pickup_lng,
            drop_label, drop_lat, drop_lng, primary_distance_km, total_fare,
            max_seats, seats_occupied, auto_number, created_at
        ) VALUES (?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?)
        """,
        (
            user["id"],
            ride_status,
            1 if is_solo else 0,
            payload.pickup.label.strip(),
            payload.pickup.lat,
            payload.pickup.lng,
            payload.drop.label.strip(),
            payload.drop.lat,
            payload.drop.lng,
            dist_km,
            solo_fare,
            MAX_AUTO_SEATS,
            payload.seats_requested,
            now,
        ),
    )
    ride_id = cur.lastrowid

    conn.execute(
        """
        INSERT INTO ride_riders (
            ride_id, user_id, seats_requested, pickup_label, pickup_lat, pickup_lng,
            drop_label, drop_lat, drop_lng, distance_km, solo_fare, split_fare,
            saved_amount, joined_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
        """,
        (
            ride_id,
            user["id"],
            payload.seats_requested,
            payload.pickup.label.strip(),
            payload.pickup.lat,
            payload.pickup.lng,
            payload.drop.label.strip(),
            payload.drop.lat,
            payload.drop.lng,
            dist_km,
            solo_fare,
            solo_fare,
            now,
        ),
    )

    msg = (
        f"{user['full_name']} requested a solo auto. Dispatching to nearby captains..."
        if is_solo
        else f"{user['full_name']} opened an auto pool & notified nearby captains."
    )
    conn.execute(
        """
        INSERT INTO messages (ride_id, user_id, sender_name, sender_badge, content, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (ride_id, user["id"], "RikShare", "System", msg, now),
    )
    return build_ride_payload(conn, ride_id)


def fetch_user_history(conn: sqlite3.Connection, user: dict) -> list[dict]:
    """Return completed trip history tailored to Passenger (savings) or Driver (earnings)."""
    if user["role"] == "driver":
        rows = conn.execute(
            """
            SELECT r.id AS ride_id, r.status, r.total_fare, r.seats_occupied,
                   r.vehicle_number, r.pickup_label, r.drop_label,
                   r.primary_distance_km AS distance_km, r.completed_at,
                   (SELECT COUNT(*) FROM ride_riders rr WHERE rr.ride_id = r.id) AS co_rider_count
            FROM rides r
            WHERE r.driver_id = ? AND r.status = 'completed'
            ORDER BY r.completed_at DESC, r.id DESC
            LIMIT 30
            """,
            (user["id"],),
        ).fetchall()
        return [dict(r) for r in rows]

    rows = conn.execute(
        """
        SELECT r.id AS ride_id, r.status, r.total_fare, r.seats_occupied,
               r.vehicle_number, r.driver_name, r.created_at, r.completed_at,
               rr.pickup_label, rr.drop_label, rr.distance_km,
               rr.solo_fare, rr.split_fare, rr.saved_amount,
               (SELECT COUNT(*) FROM ride_riders rr2 WHERE rr2.ride_id = r.id) AS co_rider_count
        FROM ride_riders rr
        JOIN rides r ON r.id = rr.ride_id
        WHERE rr.user_id = ? AND r.status = 'completed'
        ORDER BY r.completed_at DESC, r.id DESC
        LIMIT 30
        """,
        (user["id"],),
    ).fetchall()
    return [dict(r) for r in rows]


def settle_ride_completion(conn: sqlite3.Connection, ride_id: int, actor_name: str) -> None:
    """Finalize ride, update passenger savings and driver earnings atomically."""
    ride = conn.execute("SELECT * FROM rides WHERE id = ?", (ride_id,)).fetchone()
    if not ride or ride["status"] == "completed":
        return

    recalculate_ride_fares(conn, ride_id)
    ride = conn.execute("SELECT * FROM rides WHERE id = ?", (ride_id,)).fetchone()
    riders = conn.execute(
        "SELECT * FROM ride_riders WHERE ride_id = ?", (ride_id,)
    ).fetchall()
    is_shared = len(riders) > 1
    now = utc_now_iso()

    conn.execute(
        "UPDATE rides SET status = 'completed', completed_at = ? WHERE id = ?",
        (now, ride_id),
    )

    for r in riders:
        conn.execute(
            """
            UPDATE users
            SET rides_shared = rides_shared + ?,
                total_saved = total_saved + ?
            WHERE id = ?
            """,
            (1 if is_shared else 0, r["saved_amount"], r["user_id"]),
        )

    if ride["driver_id"]:
        conn.execute(
            """
            UPDATE users
            SET trips_completed = trips_completed + 1,
                total_earnings = total_earnings + ?
            WHERE id = ?
            """,
            (ride["total_fare"], ride["driver_id"]),
        )

    conn.execute(
        """
        INSERT INTO messages (ride_id, user_id, sender_name, sender_badge, content, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            ride_id,
            ride["driver_id"] or ride["creator_id"],
            "RikShare",
            "System",
            f"Trip completed & ₹{ride['total_fare']} fare settled by {actor_name}.",
            now,
        ),
    )


# ---------------------------------------------------------------------------
# Auth Endpoints
# ---------------------------------------------------------------------------
@app.post("/api/auth/register")
def register(payload: RegisterRequest):
    identifier = payload.identifier.strip().lower()
    full_name = payload.full_name.strip()
    phone = payload.identifier.strip()
    now = utc_now_iso()

    vehicle_number = payload.vehicle_number.strip().upper()
    vehicle_model = payload.vehicle_model.strip()
    license_number = payload.license_number.strip().upper()
    seat_capacity = payload.seat_capacity
    upi_id = payload.upi_id.strip()

    if payload.role == "driver":
        if not vehicle_number or not vehicle_model or not license_number:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Drivers must provide Auto Number Plate, Auto Model, and Driving License ID.",
            )
        if upi_id and "@" not in upi_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Enter a valid UPI ID (e.g., ramesh@okicici).",
            )
        badge = "Verified Captain"
        is_online = 1
    else:
        badge = payload.commuter_badge.strip() or "Daily Commuter"
        vehicle_number = ""
        vehicle_model = ""
        license_number = ""
        upi_id = ""
        seat_capacity = 3
        is_online = 0

    with get_db() as conn:
        exists = conn.execute(
            "SELECT id FROM users WHERE identifier = ?", (identifier,)
        ).fetchone()
        if exists:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="An account with this phone number or email already exists.",
            )

        cur = conn.execute(
            """
            INSERT INTO users (
                role, full_name, identifier, phone, password_hash,
                commuter_badge, vehicle_number, vehicle_model, license_number,
                seat_capacity, is_online, rides_shared, total_saved,
                trips_completed, total_earnings, upi_id, is_demo, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 0, 0, ?, 0, ?)
            """,
            (
                payload.role,
                full_name,
                identifier,
                phone,
                hash_password(payload.password),
                badge,
                vehicle_number,
                vehicle_model,
                license_number,
                seat_capacity,
                is_online,
                upi_id,
                now,
            ),
        )
        user_id = cur.lastrowid
        token = create_session(conn, user_id)
        user_row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return {"token": token, "user": serialize_user(user_row)}


@app.post("/api/auth/login")
def login(payload: LoginRequest):
    identifier = payload.identifier.strip().lower()
    with get_db() as conn:
        user_row = conn.execute(
            "SELECT * FROM users WHERE identifier = ?", (identifier,)
        ).fetchone()
        if not user_row or not verify_password(payload.password, user_row["password_hash"]):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid phone/email or password.",
            )
        token = create_session(conn, user_row["id"])
        return {"token": token, "user": serialize_user(user_row)}


@app.get("/api/auth/me")
def auth_me(current_user: dict = Depends(get_current_user)):
    with get_db() as conn:
        user_row = conn.execute(
            "SELECT * FROM users WHERE id = ?", (current_user["id"],)
        ).fetchone()
        user_obj = serialize_user(user_row)
        history = fetch_user_history(conn, user_obj)
        return {"user": user_obj, "recent_rides": history}


@app.post("/api/auth/logout")
def logout(current_user: dict = Depends(get_current_user)):
    with get_db() as conn:
        conn.execute("DELETE FROM sessions WHERE token = ?", (current_user["token"],))
    return {"message": "Logged out successfully"}


# ---------------------------------------------------------------------------
# Passenger Ride Matching, Pooling & Fare-Splitting Endpoints
# ---------------------------------------------------------------------------
def fetch_outgoing_split_requests(conn: sqlite3.Connection, user_id: int) -> list[dict]:
    """Return passenger's active pending or recently resolved outgoing split requests."""
    rows = conn.execute(
        """
        SELECT sr.*, r.pickup_label AS host_pickup_label, r.drop_label AS host_drop_label,
               u.full_name AS host_name, u.commuter_badge AS host_badge
        FROM split_requests sr
        JOIN rides r ON r.id = sr.ride_id
        JOIN users u ON u.id = r.creator_id
        WHERE sr.requester_id = ? AND sr.status = 'pending'
          AND r.status IN ('searching_pool', 'waiting_driver', 'driver_assigned')
        ORDER BY sr.id DESC
        """,
        (user_id,),
    ).fetchall()
    return [dict(r) for r in rows]


@app.get("/api/rides/current")
def get_current_ride(current_user: dict = Depends(get_current_user)):
    """Return active/open ride for the logged-in passenger or driver."""
    with get_db() as conn:
        if current_user["role"] == "driver":
            row = conn.execute(
                """
                SELECT id FROM rides
                WHERE driver_id = ? AND status IN ('driver_assigned', 'in_progress')
                ORDER BY id DESC LIMIT 1
                """,
                (current_user["id"],),
            ).fetchone()
            return {
                "ride": build_ride_payload(conn, row["id"]) if row else None,
                "outgoing_requests": [],
            }

        row = conn.execute(
            """
            SELECT r.id
            FROM ride_riders rr
            JOIN rides r ON r.id = rr.ride_id
            WHERE rr.user_id = ?
              AND r.status IN ('searching_pool', 'waiting_driver', 'driver_assigned', 'in_progress')
            ORDER BY r.id DESC
            LIMIT 1
            """,
            (current_user["id"],),
        ).fetchone()

        return {
            "ride": build_ride_payload(conn, row["id"]) if row else None,
            "outgoing_requests": fetch_outgoing_split_requests(conn, current_user["id"]),
        }


@app.post("/api/rides/overlapping")
def list_overlapping_rides(
    payload: RideSearchRequest, current_user: dict = Depends(require_passenger)
):
    """Return all nearby/overlapping open pool rides so passengers can see who is going where."""
    dist_km = resolve_trip_distance_km(
        payload.pickup, payload.drop, payload.route_distance_km
    )
    solo_fare = calculate_auto_fare(dist_km)

    with get_db() as conn:
        open_rides = conn.execute(
            """
            SELECT r.*, u.full_name AS host_name, u.commuter_badge AS host_badge
            FROM rides r
            JOIN users u ON u.id = r.creator_id
            WHERE r.status IN ('searching_pool', 'waiting_driver', 'driver_assigned')
              AND r.is_solo = 0
              AND (r.max_seats - r.seats_occupied) >= ?
              AND r.creator_id != ?
              AND r.id NOT IN (
                  SELECT ride_id FROM ride_riders WHERE user_id = ?
              )
            ORDER BY r.id DESC
            """,
            (payload.seats_requested, current_user["id"], current_user["id"]),
        ).fetchall()

        pending_ride_ids = {
            row["ride_id"]
            for row in conn.execute(
                "SELECT ride_id FROM split_requests WHERE requester_id = ? AND status = 'pending'",
                (current_user["id"],),
            ).fetchall()
        }

        matches = []
        nearby_open = []
        for candidate in open_rides:
            if candidate["id"] in payload.exclude_ride_ids:
                continue
            geo_eval = evaluate_geo_match(candidate, payload.pickup, payload.drop)
            pickup_dist_km = haversine_km(
                candidate["pickup_lat"],
                candidate["pickup_lng"],
                payload.pickup.lat,
                payload.pickup.lng,
            )
            if not geo_eval and pickup_dist_km > 5.0:
                continue

            rider_rows = conn.execute(
                """
                SELECT rr.user_id, rr.distance_km, rr.pickup_label, rr.pickup_lat, rr.pickup_lng,
                       rr.drop_label, rr.drop_lat, rr.drop_lng, u.full_name, u.commuter_badge
                FROM ride_riders rr
                JOIN users u ON u.id = rr.user_id
                WHERE rr.ride_id = ?
                ORDER BY rr.id ASC
                """,
                (candidate["id"],),
            ).fetchall()
            all_distances = [r["distance_km"] for r in rider_rows] + [dist_km]
            combined_fare = calculate_auto_fare(max(all_distances))
            shares = allocate_proportional_shares(combined_fare, all_distances)
            projected_split = shares[-1]
            projected_savings = max(0, solo_fare - projected_split)

            if geo_eval:
                score = geo_eval["overlap_pct"] - (geo_eval["pickup_distance_m"] / 100.0)
                item = {
                    "is_exact_overlap": True,
                    "score": score,
                    "ride_id": candidate["id"],
                    "status": candidate["status"],
                    "host_name": candidate["host_name"],
                    "host_badge": candidate["host_badge"],
                    "pickup_label": candidate["pickup_label"],
                    "pickup_lat": candidate["pickup_lat"],
                    "pickup_lng": candidate["pickup_lng"],
                    "drop_label": candidate["drop_label"],
                    "drop_lat": candidate["drop_lat"],
                    "drop_lng": candidate["drop_lng"],
                    "seats_occupied": candidate["seats_occupied"],
                    "max_seats": candidate["max_seats"],
                    "available_seats": candidate["max_seats"] - candidate["seats_occupied"],
                    "pickup_distance_m": geo_eval["pickup_distance_m"],
                    "drop_distance_m": geo_eval["drop_distance_m"],
                    "overlap_pct": geo_eval["overlap_pct"],
                    "match_reason": geo_eval["match_reason"],
                    "my_distance_km": dist_km,
                    "solo_fare": solo_fare,
                    "estimated_split_fare": projected_split,
                    "estimated_savings": projected_savings,
                    "combined_total_fare": combined_fare,
                    "already_requested": candidate["id"] in pending_ride_ids,
                    "riders": [
                        {
                            "full_name": r["full_name"],
                            "commuter_badge": r["commuter_badge"],
                            "pickup_label": r["pickup_label"],
                            "drop_label": r["drop_label"],
                        }
                        for r in rider_rows
                    ],
                }
                matches.append(item)
            else:
                drop_dist_km = haversine_km(
                    candidate["drop_lat"],
                    candidate["drop_lng"],
                    payload.drop.lat,
                    payload.drop.lng,
                )
                nearby_open.append(
                    {
                        "is_exact_overlap": False,
                        "score": -pickup_dist_km,
                        "ride_id": candidate["id"],
                        "status": candidate["status"],
                        "host_name": candidate["host_name"],
                        "host_badge": candidate["host_badge"],
                        "pickup_label": candidate["pickup_label"],
                        "pickup_lat": candidate["pickup_lat"],
                        "pickup_lng": candidate["pickup_lng"],
                        "drop_label": candidate["drop_label"],
                        "drop_lat": candidate["drop_lat"],
                        "drop_lng": candidate["drop_lng"],
                        "seats_occupied": candidate["seats_occupied"],
                        "max_seats": candidate["max_seats"],
                        "available_seats": candidate["max_seats"] - candidate["seats_occupied"],
                        "pickup_distance_m": round(pickup_dist_km * 1000),
                        "drop_distance_m": round(drop_dist_km * 1000),
                        "overlap_pct": 0,
                        "match_reason": f"Pickup {pickup_dist_km:.1f} km away",
                        "my_distance_km": dist_km,
                        "solo_fare": solo_fare,
                        "estimated_split_fare": projected_split,
                        "estimated_savings": projected_savings,
                        "combined_total_fare": combined_fare,
                        "already_requested": candidate["id"] in pending_ride_ids,
                        "riders": [
                            {
                                "full_name": r["full_name"],
                                "commuter_badge": r["commuter_badge"],
                                "pickup_label": r["pickup_label"],
                                "drop_label": r["drop_label"],
                            }
                            for r in rider_rows
                        ],
                    }
                )

        matches.sort(key=lambda m: m["score"], reverse=True)
        nearby_open.sort(key=lambda m: m["score"], reverse=True)
        return {
            "matches": matches,
            "nearby_open": nearby_open,
            "outgoing_requests": fetch_outgoing_split_requests(conn, current_user["id"]),
        }


@app.post("/api/rides/{ride_id}/split-requests")
def send_split_request(
    ride_id: int,
    payload: RideJoinRequest,
    current_user: dict = Depends(require_passenger),
):
    """Send a fare-split request to an existing overlapping ride pool."""
    dist_km = resolve_trip_distance_km(
        payload.pickup, payload.drop, payload.route_distance_km
    )
    solo_fare = calculate_auto_fare(dist_km)
    now = utc_now_iso()

    with get_db() as conn:
        ride = conn.execute("SELECT * FROM rides WHERE id = ?", (ride_id,)).fetchone()
        if not ride or ride["status"] not in (
            "searching_pool",
            "waiting_driver",
            "driver_assigned",
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This ride pool is no longer available.",
            )
        if ride["is_solo"]:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Solo rides do not accept fare splitting.",
            )
        if ride["max_seats"] - ride["seats_occupied"] < payload.seats_requested:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Not enough seats remaining in this auto.",
            )
        already_member = conn.execute(
            "SELECT id FROM ride_riders WHERE ride_id = ? AND user_id = ?",
            (ride_id, current_user["id"]),
        ).fetchone()
        if already_member:
            raise HTTPException(status_code=409, detail="You are already in this ride.")

        existing_pending = conn.execute(
            """
            SELECT id FROM split_requests
            WHERE ride_id = ? AND requester_id = ? AND status = 'pending'
            """,
            (ride_id, current_user["id"]),
        ).fetchone()
        if existing_pending:
            return {
                "message": "Split request already sent.",
                "outgoing_requests": fetch_outgoing_split_requests(conn, current_user["id"]),
            }

        conn.execute(
            """
            INSERT INTO split_requests (
                ride_id, requester_id, status, seats_requested,
                pickup_label, pickup_lat, pickup_lng,
                drop_label, drop_lat, drop_lng,
                distance_km, solo_fare, created_at
            ) VALUES (?, ?, 'pending', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                ride_id,
                current_user["id"],
                payload.seats_requested,
                payload.pickup.label.strip(),
                payload.pickup.lat,
                payload.pickup.lng,
                payload.drop.label.strip(),
                payload.drop.lat,
                payload.drop.lng,
                dist_km,
                solo_fare,
                now,
            ),
        )
        return {
            "message": "Split request sent!",
            "outgoing_requests": fetch_outgoing_split_requests(conn, current_user["id"]),
        }


@app.get("/api/rides/split-requests/outgoing")
def get_outgoing_split_requests(current_user: dict = Depends(require_passenger)):
    with get_db() as conn:
        return {
            "outgoing_requests": fetch_outgoing_split_requests(conn, current_user["id"])
        }


@app.post("/api/rides/split-requests/{req_id}/cancel")
def cancel_outgoing_split_request(
    req_id: int, current_user: dict = Depends(require_passenger)
):
    with get_db() as conn:
        conn.execute(
            """
            UPDATE split_requests
            SET status = 'cancelled', responded_at = ?
            WHERE id = ? AND requester_id = ? AND status = 'pending'
            """,
            (utc_now_iso(), req_id, current_user["id"]),
        )
        return {
            "outgoing_requests": fetch_outgoing_split_requests(conn, current_user["id"])
        }


@app.post("/api/rides/{ride_id}/split-requests/{req_id}/respond")
def respond_to_split_request(
    ride_id: int,
    req_id: int,
    payload: SplitRespondRequest,
    current_user: dict = Depends(require_passenger),
):
    """Allow an existing participant in ride_id to accept or decline a split request."""
    now = utc_now_iso()
    with get_db() as conn:
        member = conn.execute(
            "SELECT id FROM ride_riders WHERE ride_id = ? AND user_id = ?",
            (ride_id, current_user["id"]),
        ).fetchone()
        if not member:
            raise HTTPException(status_code=403, detail="Not part of this ride.")

        sr = conn.execute(
            "SELECT * FROM split_requests WHERE id = ? AND ride_id = ?",
            (req_id, ride_id),
        ).fetchone()
        if not sr or sr["status"] != "pending":
            raise HTTPException(
                status_code=409, detail="Split request is no longer pending."
            )

        if payload.action == "decline":
            conn.execute(
                "UPDATE split_requests SET status = 'declined', responded_at = ? WHERE id = ?",
                (now, req_id),
            )
            return {"ride": build_ride_payload(conn, ride_id)}

        ride = conn.execute("SELECT * FROM rides WHERE id = ?", (ride_id,)).fetchone()
        if not ride or ride["status"] not in (
            "searching_pool",
            "waiting_driver",
            "driver_assigned",
        ):
            raise HTTPException(status_code=409, detail="Ride is no longer open.")
        if ride["is_solo"]:
            raise HTTPException(status_code=409, detail="Solo ride cannot split.")
        if ride["max_seats"] - ride["seats_occupied"] < sr["seats_requested"]:
            raise HTTPException(
                status_code=409, detail="Not enough seats remaining in this auto."
            )

        requester = conn.execute(
            "SELECT * FROM users WHERE id = ?", (sr["requester_id"],)
        ).fetchone()
        if not requester:
            raise HTTPException(status_code=404, detail="Requester not found.")

        # Cancel any solo-owned searching_pool ride of the requester cleanly.
        conn.execute(
            """
            UPDATE rides SET status = 'cancelled'
            WHERE creator_id = ? AND status = 'searching_pool' AND driver_id IS NULL AND id != ?
            """,
            (sr["requester_id"], ride_id),
        )

        already_in = conn.execute(
            "SELECT id FROM ride_riders WHERE ride_id = ? AND user_id = ?",
            (ride_id, sr["requester_id"]),
        ).fetchone()
        if not already_in:
            conn.execute(
                """
                INSERT INTO ride_riders (
                    ride_id, user_id, seats_requested, pickup_label, pickup_lat, pickup_lng,
                    drop_label, drop_lat, drop_lng, distance_km, solo_fare, split_fare,
                    saved_amount, joined_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                """,
                (
                    ride_id,
                    sr["requester_id"],
                    sr["seats_requested"],
                    sr["pickup_label"],
                    sr["pickup_lat"],
                    sr["pickup_lng"],
                    sr["drop_label"],
                    sr["drop_lat"],
                    sr["drop_lng"],
                    sr["distance_km"],
                    sr["solo_fare"],
                    sr["solo_fare"],
                    now,
                ),
            )

        if ride["status"] == "searching_pool":
            conn.execute(
                "UPDATE rides SET status = 'waiting_driver' WHERE id = ?", (ride_id,)
            )

        recalculate_ride_fares(conn, ride_id)
        conn.execute(
            "UPDATE split_requests SET status = 'accepted', responded_at = ? WHERE id = ?",
            (now, req_id),
        )
        # Cancel requester's other pending requests so they don't join two rides.
        conn.execute(
            """
            UPDATE split_requests SET status = 'cancelled', responded_at = ?
            WHERE requester_id = ? AND status = 'pending' AND id != ?
            """,
            (now, sr["requester_id"], req_id),
        )

        conn.execute(
            """
            INSERT INTO messages (ride_id, user_id, sender_name, sender_badge, content, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                ride_id,
                sr["requester_id"],
                "RikShare",
                "System",
                f"{requester['full_name']} ({requester['commuter_badge']}) joined via accepted split request!",
                now,
            ),
        )
        return {"ride": build_ride_payload(conn, ride_id)}


@app.get("/api/rides/history")
def get_ride_history(current_user: dict = Depends(get_current_user)):
    with get_db() as conn:
        user_row = conn.execute(
            "SELECT * FROM users WHERE id = ?", (current_user["id"],)
        ).fetchone()
        user_obj = serialize_user(user_row)
        return {
            "user": user_obj,
            "history": fetch_user_history(conn, user_obj),
        }


@app.post("/api/rides/search")
def search_ride_share(
    payload: RideSearchRequest, current_user: dict = Depends(require_passenger)
):
    """Find a geo-spatially compatible auto pool or open a new searching_pool request."""
    dist_km = resolve_trip_distance_km(
        payload.pickup, payload.drop, payload.route_distance_km
    )
    solo_fare = calculate_auto_fare(dist_km)

    with get_db() as conn:
        # Cancel stale searching_pool owned solely by this user if re-searching.
        stale = conn.execute(
            """
            SELECT r.id FROM rides r
            WHERE r.creator_id = ? AND r.status = 'searching_pool' AND r.driver_id IS NULL
              AND (SELECT COUNT(*) FROM ride_riders rr WHERE rr.ride_id = r.id) = 1
            """,
            (current_user["id"],),
        ).fetchall()
        for s_row in stale:
            conn.execute(
                "UPDATE rides SET status = 'cancelled' WHERE id = ?", (s_row["id"],)
            )

        active_row = conn.execute(
            """
            SELECT r.id
            FROM ride_riders rr
            JOIN rides r ON r.id = rr.ride_id
            WHERE rr.user_id = ?
              AND r.status IN ('searching_pool', 'waiting_driver', 'driver_assigned', 'in_progress')
            ORDER BY r.id DESC LIMIT 1
            """,
            (current_user["id"],),
        ).fetchone()
        if active_row:
            return {
                "outcome": "already_in_ride",
                "ride": build_ride_payload(conn, active_row["id"]),
            }

        open_rides = conn.execute(
            """
            SELECT r.*, u.full_name AS host_name, u.commuter_badge AS host_badge
            FROM rides r
            JOIN users u ON u.id = r.creator_id
            WHERE r.status IN ('searching_pool', 'waiting_driver', 'driver_assigned')
              AND r.is_solo = 0
              AND (r.max_seats - r.seats_occupied) >= ?
              AND r.creator_id != ?
              AND r.id NOT IN (
                  SELECT ride_id FROM ride_riders WHERE user_id = ?
              )
            ORDER BY r.id DESC
            """,
            (payload.seats_requested, current_user["id"], current_user["id"]),
        ).fetchall()

        best_candidate = None
        best_score = -1.0

        for candidate in open_rides:
            if candidate["id"] in payload.exclude_ride_ids:
                continue
            geo_eval = evaluate_geo_match(candidate, payload.pickup, payload.drop)
            if not geo_eval:
                continue

            existing_riders = conn.execute(
                "SELECT distance_km FROM ride_riders WHERE ride_id = ?",
                (candidate["id"],),
            ).fetchall()
            all_distances = [r["distance_km"] for r in existing_riders] + [dist_km]
            combined_fare = calculate_auto_fare(max(all_distances))
            shares = allocate_proportional_shares(combined_fare, all_distances)
            projected_split = shares[-1]
            projected_savings = max(0, solo_fare - projected_split)

            score = geo_eval["overlap_pct"] - (geo_eval["pickup_distance_m"] / 100.0)
            if score > best_score:
                best_score = score
                best_candidate = {
                    "ride_id": candidate["id"],
                    "host_name": candidate["host_name"],
                    "host_badge": candidate["host_badge"],
                    "pickup_label": candidate["pickup_label"],
                    "drop_label": candidate["drop_label"],
                    "seats_occupied": candidate["seats_occupied"],
                    "max_seats": candidate["max_seats"],
                    "available_seats": candidate["max_seats"] - candidate["seats_occupied"],
                    "driver_assigned": bool(candidate["driver_id"]),
                    "vehicle_number": candidate["vehicle_number"],
                    "pickup_distance_m": geo_eval["pickup_distance_m"],
                    "drop_distance_m": geo_eval["drop_distance_m"],
                    "overlap_pct": geo_eval["overlap_pct"],
                    "match_reason": geo_eval["match_reason"],
                    "my_distance_km": dist_km,
                    "solo_fare": solo_fare,
                    "estimated_split_fare": projected_split,
                    "estimated_savings": projected_savings,
                    "combined_total_fare": combined_fare,
                }

        if best_candidate:
            return {"outcome": "match_found", "candidate": best_candidate}

        ride_payload = insert_rider_and_create_ride(
            conn, current_user, payload, ride_status="searching_pool", is_solo=False
        )
        return {"outcome": "searching_pool", "ride": ride_payload}


@app.post("/api/rides/create")
def create_ride_room(
    payload: RideCreateRequest, current_user: dict = Depends(require_passenger)
):
    """Create a solo auto request (waiting_driver) or open pool request."""
    with get_db() as conn:
        active_row = conn.execute(
            """
            SELECT r.id
            FROM ride_riders rr
            JOIN rides r ON r.id = rr.ride_id
            WHERE rr.user_id = ?
              AND r.status IN ('searching_pool', 'waiting_driver', 'driver_assigned', 'in_progress')
            ORDER BY r.id DESC LIMIT 1
            """,
            (current_user["id"],),
        ).fetchone()
        if active_row:
            return {"ride": build_ride_payload(conn, active_row["id"])}

        if payload.is_solo:
            conn.execute(
                """
                UPDATE split_requests SET status = 'cancelled', responded_at = ?
                WHERE requester_id = ? AND status = 'pending'
                """,
                (utc_now_iso(), current_user["id"]),
            )
            conn.execute(
                """
                UPDATE rides SET status = 'cancelled'
                WHERE creator_id = ? AND status = 'searching_pool' AND driver_id IS NULL
                  AND (SELECT COUNT(*) FROM ride_riders rr WHERE rr.ride_id = rides.id) = 1
                """,
                (current_user["id"],),
            )

        ride_payload = insert_rider_and_create_ride(
            conn,
            current_user,
            payload,
            ride_status=payload.mode,
            is_solo=payload.is_solo,
        )
        return {"ride": ride_payload}


@app.post("/api/rides/{ride_id}/join")
def join_ride_room(
    ride_id: int,
    payload: RideJoinRequest,
    current_user: dict = Depends(require_passenger),
):
    """Accept a route match and join an open ride pool, recalculating proportional split."""
    dist_km = resolve_trip_distance_km(
        payload.pickup, payload.drop, payload.route_distance_km
    )
    solo_fare = calculate_auto_fare(dist_km)
    now = utc_now_iso()

    with get_db() as conn:
        ride = conn.execute("SELECT * FROM rides WHERE id = ?", (ride_id,)).fetchone()
        if not ride or ride["status"] not in (
            "searching_pool",
            "waiting_driver",
            "driver_assigned",
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This ride pool is no longer available.",
            )
        if ride["is_solo"]:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This ride is a solo request.",
            )
        if ride["max_seats"] - ride["seats_occupied"] < payload.seats_requested:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Not enough seats remaining in this auto.",
            )

        already = conn.execute(
            "SELECT id FROM ride_riders WHERE ride_id = ? AND user_id = ?",
            (ride_id, current_user["id"]),
        ).fetchone()
        if already:
            return {"ride": build_ride_payload(conn, ride_id)}

        conn.execute(
            """
            UPDATE rides SET status = 'cancelled'
            WHERE creator_id = ? AND status = 'searching_pool' AND driver_id IS NULL
            """,
            (current_user["id"],),
        )

        conn.execute(
            """
            INSERT INTO ride_riders (
                ride_id, user_id, seats_requested, pickup_label, pickup_lat, pickup_lng,
                drop_label, drop_lat, drop_lng, distance_km, solo_fare, split_fare,
                saved_amount, joined_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
            """,
            (
                ride_id,
                current_user["id"],
                payload.seats_requested,
                payload.pickup.label.strip(),
                payload.pickup.lat,
                payload.pickup.lng,
                payload.drop.label.strip(),
                payload.drop.lat,
                payload.drop.lng,
                dist_km,
                solo_fare,
                solo_fare,
                now,
            ),
        )

        # Promote searching_pool -> waiting_driver when a 2nd rider joins (keep driver_assigned if driver already took it).
        if ride["status"] == "searching_pool":
            conn.execute(
                "UPDATE rides SET status = 'waiting_driver' WHERE id = ?", (ride_id,)
            )

        recalculate_ride_fares(conn, ride_id)

        conn.execute(
            """
            INSERT INTO messages (ride_id, user_id, sender_name, sender_badge, content, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                ride_id,
                current_user["id"],
                "RikShare",
                "System",
                f"{current_user['full_name']} ({current_user['commuter_badge']}) joined the auto pool!",
                now,
            ),
        )

        return {"ride": build_ride_payload(conn, ride_id)}


@app.get("/api/rides/{ride_id}/status")
def get_ride_status(ride_id: int, current_user: dict = Depends(get_current_user)):
    """Lightweight polling endpoint accessible to participants and the assigned driver."""
    with get_db() as conn:
        ride = conn.execute("SELECT * FROM rides WHERE id = ?", (ride_id,)).fetchone()
        if not ride:
            raise HTTPException(status_code=404, detail="Ride not found.")

        is_driver = ride["driver_id"] == current_user["id"]
        is_rider = conn.execute(
            "SELECT id FROM ride_riders WHERE ride_id = ? AND user_id = ?",
            (ride_id, current_user["id"]),
        ).fetchone()
        if not (is_driver or is_rider):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You are not part of this ride.",
            )
        outgoing = (
            fetch_outgoing_split_requests(conn, current_user["id"])
            if current_user["role"] == "passenger"
            else []
        )
        return {
            "ride": build_ride_payload(conn, ride_id),
            "outgoing_requests": outgoing,
        }


@app.post("/api/rides/{ride_id}/messages")
def post_ride_message(
    ride_id: int,
    payload: MessageRequest,
    current_user: dict = Depends(get_current_user),
):
    content = payload.content.strip()
    if not content:
        raise HTTPException(status_code=400, detail="Message cannot be empty.")

    with get_db() as conn:
        ride = conn.execute("SELECT * FROM rides WHERE id = ?", (ride_id,)).fetchone()
        if not ride:
            raise HTTPException(status_code=404, detail="Ride not found.")

        is_driver = ride["driver_id"] == current_user["id"]
        is_rider = conn.execute(
            "SELECT id FROM ride_riders WHERE ride_id = ? AND user_id = ?",
            (ride_id, current_user["id"]),
        ).fetchone()
        if not (is_driver or is_rider):
            raise HTTPException(status_code=403, detail="Not part of this ride.")

        sender_badge = (
            "Captain" if current_user["role"] == "driver" else current_user["commuter_badge"]
        )
        conn.execute(
            """
            INSERT INTO messages (ride_id, user_id, sender_name, sender_badge, content, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                ride_id,
                current_user["id"],
                current_user["full_name"],
                sender_badge,
                content,
                utc_now_iso(),
            ),
        )
        return {"ride": build_ride_payload(conn, ride_id)}


@app.post("/api/rides/{ride_id}/complete")
def complete_ride_passenger(
    ride_id: int, current_user: dict = Depends(require_passenger)
):
    """Allow passenger settlement when testing solo/pooled without a driver or after arrival."""
    with get_db() as conn:
        ride = conn.execute("SELECT * FROM rides WHERE id = ?", (ride_id,)).fetchone()
        if not ride:
            raise HTTPException(status_code=404, detail="Ride not found.")
        member = conn.execute(
            "SELECT id FROM ride_riders WHERE ride_id = ? AND user_id = ?",
            (ride_id, current_user["id"]),
        ).fetchone()
        if not member:
            raise HTTPException(status_code=403, detail="Not part of this ride.")

        settle_ride_completion(conn, ride_id, current_user["full_name"])
        updated_user = conn.execute(
            "SELECT * FROM users WHERE id = ?", (current_user["id"],)
        ).fetchone()
        return {
            "ride": build_ride_payload(conn, ride_id),
            "user": serialize_user(updated_user),
        }


@app.post("/api/rides/{ride_id}/cancel")
def cancel_or_leave_ride(ride_id: int, current_user: dict = Depends(get_current_user)):
    """Cancel an open ride or leave a pool before trip starts."""
    with get_db() as conn:
        ride = conn.execute("SELECT * FROM rides WHERE id = ?", (ride_id,)).fetchone()
        if not ride:
            raise HTTPException(status_code=404, detail="Ride not found.")

        if ride["status"] in ("completed", "cancelled"):
            return {"message": "Ride already closed."}
        if ride["status"] == "in_progress":
            raise HTTPException(
                status_code=409,
                detail="Trip is already in progress and cannot be cancelled.",
            )

        member = conn.execute(
            "SELECT id FROM ride_riders WHERE ride_id = ? AND user_id = ?",
            (ride_id, current_user["id"]),
        ).fetchone()
        if not member:
            raise HTTPException(status_code=403, detail="Not part of this ride.")

        riders = conn.execute(
            "SELECT * FROM ride_riders WHERE ride_id = ? ORDER BY id ASC", (ride_id,)
        ).fetchall()

        if len(riders) <= 1:
            conn.execute(
                "UPDATE rides SET status = 'cancelled' WHERE id = ?", (ride_id,)
            )
            conn.execute(
                "UPDATE split_requests SET status = 'cancelled', responded_at = ? WHERE ride_id = ? AND status = 'pending'",
                (utc_now_iso(), ride_id),
            )
            return {"message": "Ride cancelled."}

        conn.execute(
            "DELETE FROM ride_riders WHERE ride_id = ? AND user_id = ?",
            (ride_id, current_user["id"]),
        )
        remaining = len(riders) - 1
        if ride["driver_id"]:
            next_status = "driver_assigned"
        elif remaining >= 2:
            next_status = "waiting_driver"
        else:
            next_status = "searching_pool"

        conn.execute("UPDATE rides SET status = ? WHERE id = ?", (next_status, ride_id))
        recalculate_ride_fares(conn, ride_id)
        conn.execute(
            """
            INSERT INTO messages (ride_id, user_id, sender_name, sender_badge, content, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                ride_id,
                current_user["id"],
                "RikShare",
                "System",
                f"{current_user['full_name']} left the auto pool.",
                utc_now_iso(),
            ),
        )
        return {"message": "Left ride pool."}


# ---------------------------------------------------------------------------
# Auto Driver (Captain) Dispatch Endpoints
# ---------------------------------------------------------------------------
@app.post("/api/rides/{ride_id}/payment-intent")
def set_rider_payment_intent(
    ride_id: int,
    payload: PaymentIntentRequest,
    current_user: dict = Depends(require_passenger),
):
    """Record whether passenger chose direct UPI Pay or Cash before Captain confirms."""
    with get_db() as conn:
        row = conn.execute(
            "SELECT id, payment_status FROM ride_riders WHERE ride_id = ? AND user_id = ?",
            (ride_id, current_user["id"]),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=403, detail="Not part of this ride.")
        if row["payment_status"] != "paid":
            conn.execute(
                """
                UPDATE ride_riders
                SET payment_status = 'pending_confirm', payment_method = ?
                WHERE id = ?
                """,
                (payload.method, row["id"]),
            )
        return {"ride": build_ride_payload(conn, ride_id)}


@app.post("/api/driver/duty")
def toggle_driver_duty(
    payload: DutyToggleRequest, current_user: dict = Depends(require_driver)
):
    """Toggle driver Online / Offline duty status."""
    with get_db() as conn:
        conn.execute(
            "UPDATE users SET is_online = ? WHERE id = ?",
            (1 if payload.is_online else 0, current_user["id"]),
        )
        user_row = conn.execute(
            "SELECT * FROM users WHERE id = ?", (current_user["id"],)
        ).fetchone()
        return {"user": serialize_user(user_row)}


@app.get("/api/driver/requests")
def get_driver_requests(current_user: dict = Depends(require_driver)):
    """Poll live incoming ride requests when Online + driver's current active ride."""
    with get_db() as conn:
        user_row = conn.execute(
            "SELECT * FROM users WHERE id = ?", (current_user["id"],)
        ).fetchone()
        is_online = bool(user_row["is_online"])

        active_row = conn.execute(
            """
            SELECT id FROM rides
            WHERE driver_id = ? AND status IN ('driver_assigned', 'in_progress')
            ORDER BY id DESC LIMIT 1
            """,
            (current_user["id"],),
        ).fetchone()
        active_ride = build_ride_payload(conn, active_row["id"]) if active_row else None

        requests_list = []
        if is_online and not active_ride:
            open_rows = conn.execute(
                """
                SELECT id FROM rides
                WHERE status IN ('searching_pool', 'waiting_driver')
                  AND driver_id IS NULL
                  AND seats_occupied <= ?
                ORDER BY id DESC
                LIMIT 20
                """,
                (user_row["seat_capacity"],),
            ).fetchall()
            requests_list = [build_ride_payload(conn, r["id"]) for r in open_rows]

        return {
            "user": serialize_user(user_row),
            "is_online": is_online,
            "active_ride": active_ride,
            "requests": requests_list,
        }


@app.post("/api/driver/upi")
def update_driver_upi(
    payload: DriverUpiRequest, current_user: dict = Depends(require_driver)
):
    """Update Captain UPI ID and sync onto any currently assigned ride."""
    upi = payload.upi_id.strip()
    if "@" not in upi or " " in upi:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Enter a valid UPI ID (e.g., ramesh@okicici).",
        )
    with get_db() as conn:
        conn.execute(
            "UPDATE users SET upi_id = ? WHERE id = ?", (upi, current_user["id"])
        )
        conn.execute(
            """
            UPDATE rides SET driver_upi = ?
            WHERE driver_id = ? AND status IN ('driver_assigned', 'in_progress')
            """,
            (upi, current_user["id"]),
        )
        user_row = conn.execute(
            "SELECT * FROM users WHERE id = ?", (current_user["id"],)
        ).fetchone()
        return {"user": serialize_user(user_row)}


@app.post("/api/driver/rides/{ride_id}/riders/{rider_user_id}/mark-paid")
def driver_mark_rider_paid(
    ride_id: int,
    rider_user_id: int,
    payload: MarkPaidRequest,
    current_user: dict = Depends(require_driver),
):
    """Allow assigned Captain to confirm a passenger's UPI or Cash payment."""
    now = utc_now_iso()
    with get_db() as conn:
        ride = conn.execute("SELECT * FROM rides WHERE id = ?", (ride_id,)).fetchone()
        if not ride or ride["driver_id"] != current_user["id"]:
            raise HTTPException(status_code=403, detail="Ride not assigned to you.")

        rr = conn.execute(
            """
            SELECT rr.*, u.full_name
            FROM ride_riders rr
            JOIN users u ON u.id = rr.user_id
            WHERE rr.ride_id = ? AND rr.user_id = ?
            """,
            (ride_id, rider_user_id),
        ).fetchone()
        if not rr:
            raise HTTPException(status_code=404, detail="Passenger not found on this ride.")

        if payload.paid:
            conn.execute(
                """
                UPDATE ride_riders
                SET payment_status = 'paid', payment_method = ?, paid_at = ?
                WHERE id = ?
                """,
                (payload.method, now, rr["id"]),
            )
            conn.execute(
                """
                INSERT INTO messages (ride_id, user_id, sender_name, sender_badge, content, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    ride_id,
                    current_user["id"],
                    "RikShare",
                    "System",
                    f"Captain confirmed ₹{rr['split_fare']} paid by {rr['full_name']} ({payload.method.upper()}).",
                    now,
                ),
            )
        else:
            conn.execute(
                """
                UPDATE ride_riders
                SET payment_status = 'unpaid', payment_method = '', paid_at = NULL
                WHERE id = ?
                """,
                (rr["id"],),
            )
        return {"ride": build_ride_payload(conn, ride_id)}


@app.post("/api/driver/rides/{ride_id}/accept")
def accept_ride_as_driver(
    ride_id: int, current_user: dict = Depends(require_driver)
):
    """Lock a ride to this driver and attach vehicle/captain details for passengers."""
    with get_db() as conn:
        driver_row = conn.execute(
            "SELECT * FROM users WHERE id = ?", (current_user["id"],)
        ).fetchone()
        if not driver_row["is_online"]:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Go Online / On Duty before accepting rides.",
            )

        busy = conn.execute(
            """
            SELECT id FROM rides
            WHERE driver_id = ? AND status IN ('driver_assigned', 'in_progress')
            """,
            (current_user["id"],),
        ).fetchone()
        if busy:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Complete your active trip before accepting a new one.",
            )

        ride = conn.execute("SELECT * FROM rides WHERE id = ?", (ride_id,)).fetchone()
        if (
            not ride
            or ride["driver_id"] is not None
            or ride["status"] not in ("searching_pool", "waiting_driver")
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Ride request was already accepted or cancelled.",
            )

        conn.execute(
            """
            UPDATE rides
            SET driver_id = ?,
                status = 'driver_assigned',
                auto_number = ?,
                driver_name = ?,
                driver_phone = ?,
                driver_upi = ?,
                vehicle_number = ?,
                vehicle_model = ?,
                license_number = ?
            WHERE id = ?
            """,
            (
                driver_row["id"],
                driver_row["vehicle_number"],
                driver_row["full_name"],
                driver_row["phone"] or driver_row["identifier"],
                driver_row["upi_id"],
                driver_row["vehicle_number"],
                driver_row["vehicle_model"],
                driver_row["license_number"],
                ride_id,
            ),
        )
        conn.execute(
            """
            INSERT INTO messages (ride_id, user_id, sender_name, sender_badge, content, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                ride_id,
                driver_row["id"],
                "RikShare",
                "System",
                (
                    f"Captain {driver_row['full_name']} assigned! "
                    f"Look for {driver_row['vehicle_number']} ({driver_row['vehicle_model']})."
                ),
                utc_now_iso(),
            ),
        )
        return {"ride": build_ride_payload(conn, ride_id)}


@app.post("/api/driver/rides/{ride_id}/start")
def start_ride_as_driver(
    ride_id: int, current_user: dict = Depends(require_driver)
):
    """Transition an accepted ride from driver_assigned to in_progress."""
    with get_db() as conn:
        ride = conn.execute("SELECT * FROM rides WHERE id = ?", (ride_id,)).fetchone()
        if not ride or ride["driver_id"] != current_user["id"]:
            raise HTTPException(status_code=403, detail="Ride not assigned to you.")
        if ride["status"] != "driver_assigned":
            raise HTTPException(
                status_code=409,
                detail="Ride must be in driver_assigned state to start.",
            )

        now = utc_now_iso()
        conn.execute(
            "UPDATE rides SET status = 'in_progress', started_at = ? WHERE id = ?",
            (now, ride_id),
        )
        conn.execute(
            """
            INSERT INTO messages (ride_id, user_id, sender_name, sender_badge, content, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                ride_id,
                current_user["id"],
                "RikShare",
                "System",
                f"Trip started by Captain {current_user['full_name']}.",
                now,
            ),
        )
        return {"ride": build_ride_payload(conn, ride_id)}


@app.post("/api/driver/rides/{ride_id}/complete")
def complete_ride_as_driver(
    ride_id: int, current_user: dict = Depends(require_driver)
):
    """Complete trip, credit total fare to driver earnings, and settle passenger savings."""
    with get_db() as conn:
        ride = conn.execute("SELECT * FROM rides WHERE id = ?", (ride_id,)).fetchone()
        if not ride or ride["driver_id"] != current_user["id"]:
            raise HTTPException(status_code=403, detail="Ride not assigned to you.")

        settle_ride_completion(conn, ride_id, f"Captain {current_user['full_name']}")
        driver_row = conn.execute(
            "SELECT * FROM users WHERE id = ?", (current_user["id"],)
        ).fetchone()
        return {
            "ride": build_ride_payload(conn, ride_id),
            "user": serialize_user(driver_row),
        }


# ---------------------------------------------------------------------------
# Health & Static File Serving
# ---------------------------------------------------------------------------
@app.get("/health")
def health_check():
    return {"status": "ok", "service": "RikShare"}


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.middleware("http")
async def add_static_no_cache_headers(request, call_next):
    """Ensure HTML/CSS/JS assets are never served stale across updates."""
    response = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return response


@app.get("/")
def serve_index():
    return FileResponse(os.path.join(STATIC_DIR, "index.html"))

"""Starter tests. Run from the backend folder:  pytest
Needs: pip install pytest httpx
"""
import os
import shutil
import tempfile

os.environ["DATABASE_URL"] = "sqlite:///./test_ward.db"
TEST_LOG_DIR = tempfile.mkdtemp(prefix="ward_test_logs_")
os.environ["LOCAL_LOG_DIR"] = TEST_LOG_DIR

from sqlalchemy import select  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import models  # noqa: E402
from app.database import Base, SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.security import hash_password, verify_password  # noqa: E402
from app.seed import run as seed_demo_data  # noqa: E402

client = TestClient(app)


def setup_function(_):
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    shutil.rmtree(TEST_LOG_DIR, ignore_errors=True)


def make_staff(email, role):
    db = SessionLocal()
    db.add(models.User(email=email, full_name=role.title(), hashed_password=hash_password("Password@123"), role=role))
    db.commit()
    db.close()


def login(email):
    res = client.post("/api/auth/login", json={"email": email, "password": "Password@123"})
    assert res.status_code == 200
    return {"Authorization": "Bearer " + res.json()["access_token"]}


def test_health():
    assert client.get("/api/health").json() == {"status": "ok"}


def test_seed_updates_existing_demo_account_passwords():
    demo_accounts = [
        ("admin@ward.local", "admin"),
        ("doctor@ward.local", "doctor"),
        ("nurse@ward.local", "nurse"),
        ("patient@ward.local", "patient"),
    ]
    db = SessionLocal()
    for email, role in demo_accounts:
        db.add(
            models.User(
                email=email,
                full_name=role.title(),
                hashed_password=hash_password("OldDemoPass123"),
                role=role,
            )
        )
    db.commit()
    db.close()

    seed_demo_data()

    db = SessionLocal()
    try:
        for email, _ in demo_accounts:
            user = db.scalars(select(models.User).where(models.User.email == email)).first()
            assert verify_password("09062026", user.hashed_password)
            assert not verify_password("OldDemoPass123", user.hashed_password)
    finally:
        db.close()


def test_patient_register_and_login():
    res = client.post("/api/auth/register", json={"email": "p@x.com", "password": "Password@123", "full_name": "Pat"})
    assert res.status_code == 201
    headers = login("p@x.com")
    assert client.get("/api/patients/me", headers=headers).status_code == 200


def test_patient_cannot_use_staff_endpoints():
    client.post("/api/auth/register", json={"email": "p@x.com", "password": "Password@123", "full_name": "Pat"})
    headers = login("p@x.com")
    assert client.get("/api/patients", headers=headers).status_code == 403
    assert client.get("/api/alerts", headers=headers).status_code == 403


def test_device_alert_flow():
    make_staff("admin@x.com", "admin")
    make_staff("nurse@x.com", "nurse")
    admin = login("admin@x.com")
    building = client.post("/api/buildings", json={"name": "B1"}, headers=admin).json()
    ward = client.post("/api/wards", json={"building_id": building["id"], "name": "W1"}, headers=admin).json()
    bed = client.post("/api/beds", json={"ward_id": ward["id"], "bed_number": "1", "device_key": "k1"}, headers=admin).json()
    assert bed["device_key"] == "k1"

    assert client.post("/api/alerts/device", json={}, headers={"X-Device-Key": "wrong"}).status_code == 401
    res = client.post("/api/alerts/device", json={"source": "bedside_button"}, headers={"X-Device-Key": "k1"})
    assert res.status_code == 200 and res.json()["status"] == "received"
    alert_id = res.json()["alert_id"]

    nurse = login("nurse@x.com")
    assert len(client.get("/api/alerts", headers=nurse).json()) == 1
    assert client.post(f"/api/alerts/{alert_id}/acknowledge", headers=nurse).status_code == 200
    assert client.post(f"/api/alerts/{alert_id}/resolve", json={}, headers=nurse).status_code == 200


def _ward_with_bed(admin):
    building = client.post("/api/buildings", json={"name": "B1"}, headers=admin).json()
    ward = client.post("/api/wards", json={"building_id": building["id"], "name": "W1"}, headers=admin).json()
    return client.post("/api/beds", json={"ward_id": ward["id"], "bed_number": "1", "device_key": "k1"}, headers=admin).json()


def test_local_pc_log_records_inventory_bed_and_alerts():
    from app import local_log
    from app.timeutil import utcnow

    make_staff("admin@x.com", "admin")
    make_staff("nurse@x.com", "nurse")
    admin = login("admin@x.com")
    bed = _ward_with_bed(admin)
    item = client.post("/api/inventory", json={"name": "Gloves", "quantity": 10, "reorder_level": 2}, headers=admin).json()
    assert client.post(f"/api/inventory/{item['id']}/adjust", json={"change": -3, "reason": "used"}, headers=admin).status_code == 200
    assert client.patch(f"/api/beds/{bed['id']}/status", json={"status": "maintenance"}, headers=admin).status_code == 200
    client.post("/api/alerts/device", json={"source": "bedside_button"}, headers={"X-Device-Key": "k1"})
    client.post("/api/alerts/device", json={"source": "bedside_button"}, headers={"X-Device-Key": "k1"})

    # The file exists on disk, independent of the database.
    path = local_log.file_for(utcnow().date())
    assert path.is_file()

    inv = list(local_log.read_events(utcnow().date(), "inventory"))
    adjust = [e for e in inv if e["action"] == "adjust_stock"][0]
    assert adjust["change"] == -3 and adjust["quantity_after"] == 7

    beds = list(local_log.read_events(utcnow().date(), "bed"))
    assert {"create_building", "create_ward", "create_bed", "set_bed_status"} <= {e["action"] for e in beds}

    alerts = [e["action"] for e in local_log.read_events(utcnow().date(), "alert")]
    assert alerts == ["alert_created", "alert_repeat"]

    # Admin can read it through the API; nurses cannot.
    days = client.get("/api/reports/local-log", headers=admin).json()["days"]
    assert days == [utcnow().date().isoformat()]
    events = client.get(f"/api/reports/local-log/{days[0]}?category=inventory", headers=admin).json()
    assert len(events) == 2
    assert client.get("/api/reports/local-log", headers=login("nurse@x.com")).status_code == 403
    assert client.get("/api/reports/local-log/not-a-date", headers=admin).status_code == 400


def test_local_log_survives_damaged_line_and_unwritable_folder(monkeypatch):
    from app import local_log
    from app.timeutil import utcnow

    assert local_log.write_event("adjust_stock", "x")
    with open(local_log.file_for(utcnow().date()), "a", encoding="utf-8") as fh:
        fh.write('{"cut off by power fail')  # half-written line
    assert len(list(local_log.read_events(utcnow().date()))) == 1

    # A broken log folder must not break the request.
    monkeypatch.setattr(local_log, "LOCAL_LOG_DIR", os.path.join(TEST_LOG_DIR, "file_not_dir"))
    os.makedirs(TEST_LOG_DIR, exist_ok=True)
    open(os.path.join(TEST_LOG_DIR, "file_not_dir"), "w").close()
    assert local_log.write_event("adjust_stock", "x") is False


def test_database_url_always_uses_psycopg2_driver():
    from app.config import normalize_database_url

    host = "user.ref:pw@aws-0-ap-south-1.pooler.supabase.com:6543/postgres"
    for scheme in ("postgres", "postgresql", "postgresql+psycopg", "postgresql+psycopg2"):
        assert normalize_database_url(f"{scheme}://{host}") == f"postgresql+psycopg2://{host}"
    assert normalize_database_url(f"postgresql://{host}?sslmode=require&pgbouncer=true&supa=base-pooler.x") == (
        f"postgresql+psycopg2://{host}?sslmode=require"
    )
    assert normalize_database_url(f"postgresql://{host}?pgbouncer=true") == f"postgresql+psycopg2://{host}"
    assert normalize_database_url("sqlite:///./ward.db") == "sqlite:///./ward.db"


def test_seed_if_empty_seeds_once_and_keeps_changed_passwords():
    from app.seed import DEMO_PASSWORD, seed_if_empty

    assert seed_if_empty() is True
    with SessionLocal() as db:
        admin = db.scalars(select(models.User).where(models.User.email == "admin@ward.local")).one()
        assert verify_password(DEMO_PASSWORD, admin.hashed_password)
        admin.hashed_password = hash_password("Changed@456")
        db.commit()
    assert seed_if_empty() is False
    with SessionLocal() as db:
        admin = db.scalars(select(models.User).where(models.User.email == "admin@ward.local")).one()
        assert verify_password("Changed@456", admin.hashed_password)

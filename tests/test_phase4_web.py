"""Phase 4 Web API：任务创建、归属校验、事件流、重试/取消。"""

from __future__ import annotations

import os

import pytest

import config
from core.models import Job, JobOptions, now_iso
from jobs.store import JobStore
from utils.file_manager import FileManager


JOB_ID = "j20260101_130000_web001"


@pytest.fixture()
def web_env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "users.db"))
    monkeypatch.setattr(config, "JOBS_DIR", str(tmp_path / "jobs"))
    monkeypatch.setattr(config, "OUTPUT_DIR", str(tmp_path / "output"))
    monkeypatch.setattr(config, "BGM_DIR", str(tmp_path / "bgm"))
    monkeypatch.setattr(config, "FONTS_DIR", str(tmp_path / "fonts"))
    monkeypatch.setattr(config, "JOBS_DB_PATH", str(tmp_path / "jobs.db"))

    import web.models as models
    monkeypatch.setattr(models, "DB_PATH", str(tmp_path / "users.db"))
    models.init_db()

    import web.admin_models as admin_models
    admin_db = str(tmp_path / "admin.db")
    monkeypatch.setattr(admin_models, "get_admin_db",
                        lambda: _admin_conn(admin_db))
    admin_models.init_admin_db()

    import web.app as web_app
    import web.job_api as job_api

    store = JobStore(str(tmp_path / "jobs.db"))
    fake = _FakeManager(store)
    monkeypatch.setattr(job_api, "_manager", fake)
    web_app.app.config.update(TESTING=True, SECRET_KEY="test-secret")
    return web_app.app, models, admin_models, store, fake


def _admin_conn(db_path: str):
    import sqlite3
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn


class _FakeManager:
    def __init__(self, store: JobStore):
        self.store = store

    def submit(self, keyword, *, user_id=0, username="", options=None, topic=""):
        options = options or JobOptions()
        job = Job(
            job_id=JOB_ID, user_id=user_id, username=username, keyword=keyword,
            topic=topic or keyword, status="queued", stage="intake",
            options=options, estimated_cost_usd=0.75,
            artifacts_dir=FileManager.job_dir(JOB_ID),
        )
        self.store.create_job(job, options)
        self.store.append_event(JOB_ID, "queued", {"job_id": JOB_ID})
        return job

    def retry(self, job_id, shot_indices=None):
        return self.store.requeue_job(job_id, reason="test retry")

    def cancel(self, job_id):
        return self.store.cancel_job(job_id)

    def get_status(self, job_id):
        return self.store.get_job_raw(job_id)


def _login(client, user_id):
    with client.session_transaction() as sess:
        sess["_user_id"] = str(user_id)
        sess["_fresh"] = True


def _make_user(models, name):
    user, error = models.User.create(name, "password123")
    assert user, error
    return user


def test_admin_job_monitor_endpoints(web_env):
    app, models, _, store, _ = web_env
    user = _make_user(models, "adminjob")
    conn = models.get_db()
    conn.execute("UPDATE users SET is_admin=1 WHERE id=?", (user.id,))
    conn.commit()
    conn.close()
    store.create_job(_job_record(JOB_ID, user.id))

    client = app.test_client()
    assert client.get("/api/admin/jobs").status_code in {401, 302}
    _login(client, user.id)

    data = client.get("/api/admin/jobs").get_json()
    assert data["count"] == 1
    assert data["items"][0]["job_id"] == JOB_ID
    costs = client.get("/api/admin/costs").get_json()
    assert "spent_usd" in costs and "by_provider" in costs
    providers = client.get("/api/admin/providers").get_json()
    assert {p["name"] for p in providers["items"]} >= {"agnes", "mock"}


def _job_record(job_id: str, user_id: int) -> Job:
    return Job(job_id=job_id, keyword="中国茶文化", topic="中国茶文化",
               user_id=user_id, username="adminjob",
               options=JobOptions(languages=["zh"], provider="mock"),
               artifacts_dir=FileManager.job_dir(job_id))


def test_public_asset_signed_route(web_env, tmp_path, monkeypatch):
    app, _, _, _, _ = web_env
    monkeypatch.setattr(config, "SECRET_KEY", "test-secret")
    asset_job = "j20260101_130000_abc123"
    ref = tmp_path / "jobs" / asset_job / "references"
    ref.mkdir(parents=True)
    (ref / "style.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
    rel = f"{asset_job}/references/style.png"

    from modules.video.asset_publisher import AssetPublisher
    pub = AssetPublisher(mode="local_http", base_url="https://example.com",
                        secret="test-secret")
    token = pub.sign(rel)

    client = app.test_client()
    assert client.get(f"/api/public/assets/{token}/{rel}").status_code == 200
    assert client.get(f"/api/public/assets/{token}/{rel}").mimetype == "image/png"
    bad = token[:-1] + ("0" if token[-1] != "0" else "1")
    assert client.get(f"/api/public/assets/{bad}/{rel}").status_code == 403
    assert client.get(
        f"/api/public/assets/{token}/{asset_job}/references/../secret.png"
    ).status_code in {403, 404}


def test_create_and_get_job(web_env, monkeypatch):
    app, models, admin_models, store, fake = web_env
    user = _make_user(models, "alice")
    client = app.test_client()
    _login(client, user.id)

    monkeypatch.setattr(config, "VIDEO_GENERATION_ENABLED", True)
    resp = client.post("/api/jobs", json={
        "theme": "中国茶文化", "langs": ["zh", "en"], "shots": 4, "seconds": 5,
        "provider": "mock", "dry_run": True,
    })
    assert resp.status_code == 202, resp.get_json()
    payload = resp.get_json()
    assert payload["job_id"] == JOB_ID
    assert payload["estimated_cost_usd"] == 0.75

    task = admin_models.TaskManager.get_by_job_id(JOB_ID)
    assert task and task["theme"] == "中国茶文化"

    detail = client.get(f"/api/jobs/{JOB_ID}").get_json()
    assert detail["user_id"] == user.id
    assert detail["options"]["provider"] == "mock"
    assert "last_event_seq" in detail

    listing = client.get("/api/jobs").get_json()
    assert listing["count"] == 1


def test_ownership_and_terminal_event_stream(web_env):
    app, models, admin_models, store, fake = web_env
    owner = _make_user(models, "owner")
    other = _make_user(models, "other")
    job = fake.submit("书法", user_id=owner.id, username=owner.username,
                      options=JobOptions(provider="mock"))
    store.finish_job(job.job_id, "succeeded", progress=100,
                     output_files=[], degraded=False)

    client = app.test_client()
    _login(client, other.id)
    assert client.get(f"/api/jobs/{job.job_id}").status_code == 403

    _login(client, owner.id)
    resp = client.get(f"/api/jobs/{job.job_id}/events?after_seq=0", buffered=False)
    assert resp.status_code == 200
    chunks = []
    for chunk in resp.response:
        chunks.append(chunk.decode("utf-8") if isinstance(chunk, bytes) else chunk)
        if "event: job" in "".join(chunks):
            break
    stream = "".join(chunks)
    assert "event: queued" in stream
    assert "event: job" in stream
    resp.close()


def test_retry_and_cancel_endpoints(web_env):
    app, models, admin_models, store, fake = web_env
    user = _make_user(models, "carol")
    job = fake.submit("京剧", user_id=user.id, username=user.username,
                      options=JobOptions(provider="mock"))
    client = app.test_client()
    _login(client, user.id)

    assert client.post(f"/api/jobs/{job.job_id}/cancel").status_code == 202
    assert store.get_job(job.job_id).status == "cancelled"

    resp = client.post(f"/api/jobs/{job.job_id}/retry",
                       json={"shot_indices": [2]})
    assert resp.status_code == 202
    assert store.get_job(job.job_id).status == "queued"

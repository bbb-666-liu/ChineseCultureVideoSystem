"""Phase 5：可选尾帧串联所需的本地资源签名发布。"""

from __future__ import annotations

import config
from modules.video.asset_publisher import AssetPublisher, resolve_local

JOB_ID = "j20260101_120000_abc123"


def test_asset_publisher_signs_and_resolves(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "JOBS_DIR", str(tmp_path / "jobs"))
    monkeypatch.setattr(config, "SECRET_KEY", "unit-test-secret")
    ref_dir = tmp_path / "jobs" / JOB_ID / "references"
    ref_dir.mkdir(parents=True)
    image = ref_dir / "style.png"
    image.write_bytes(b"png")

    pub = AssetPublisher(mode="local_http", base_url="https://example.com",
                        ttl=3600, secret="unit-test-secret")
    url = pub.publish(str(image), JOB_ID)
    assert url.startswith("https://example.com/api/public/assets/")
    token, rel = url.split("/api/public/assets/", 1)[1].split("/", 1)
    assert rel == f"{JOB_ID}/references/style.png"
    assert pub.verify(token, rel)
    assert not pub.verify(token, rel.replace("style.png", "evil.png"))
    assert resolve_local(rel) == str(image)

    expired = pub.sign(rel, now=1000)
    assert not pub.verify(expired, rel, now=1000 + 3601)


def test_asset_publisher_none_returns_empty(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "JOBS_DIR", str(tmp_path / "jobs"))
    image = tmp_path / "jobs" / JOB_ID / "references" / "style.png"
    image.parent.mkdir(parents=True)
    image.write_bytes(b"png")
    assert AssetPublisher(mode="none").publish(str(image), JOB_ID) == ""

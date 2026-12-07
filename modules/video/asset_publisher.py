"""
modules/video/asset_publisher.py — 本地参考图/关键帧的公开访问

视频 Provider 只接受公网 http(s) URL，不能读取本地 C:\\... 路径。
本模块把任务目录中的图片转换为带 HMAC 签名与 TTL 的 URL：

  ASSET_PUBLISH_MODE=none       不使用本地图片（调用方应回退 text 模式）
  ASSET_PUBLISH_MODE=local_http 通过 PUBLIC_BASE_URL + /api/public/assets/... 暴露
  ASSET_PUBLISH_MODE=oss        预留对象存储（未实现，返回空）

签名格式：<exp>.<hmac_sha256(relpath|exp)[:32]>
路由同时做路径白名单与 realpath 校验，防止目录穿越。
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
import time

import config

logger = logging.getLogger(__name__)

# 只允许任务目录下这些子目录中的图片
_ALLOWED_REL = re.compile(
    r"^j\d{8}_\d{6}_[0-9a-f]{6}/(references|keyframes|shots)/"
    r"[A-Za-z0-9._-]+\.(png|jpg|jpeg)$"
)


class AssetPublisher:
    def __init__(self, mode: str | None = None, base_url: str | None = None,
                 ttl: int | None = None, secret: str | None = None):
        self.mode = (mode if mode is not None else config.ASSET_PUBLISH_MODE or "none").lower()
        self.base_url = (base_url if base_url is not None else config.PUBLIC_BASE_URL or "").rstrip("/")
        self.ttl = int(ttl if ttl is not None else config.PUBLIC_ASSET_TTL)
        self.secret = (secret if secret is not None else config.SECRET_KEY).encode("utf-8")

    @property
    def available(self) -> bool:
        return self.mode == "local_http" and bool(self.base_url)

    # ------------------------------------------------------------------
    def publish(self, local_path: str, job_id: str) -> str:
        """把任务目录图片发布为签名 URL；不可用/非法路径返回空字符串。"""
        if not self.available or not local_path or not os.path.isfile(local_path):
            return ""
        try:
            rel = os.path.relpath(os.path.abspath(local_path),
                                  os.path.abspath(config.JOBS_DIR))
        except ValueError:
            return ""
        rel = rel.replace("\\", "/")
        if not _ALLOWED_REL.match(rel):
            logger.warning("资源发布拒绝非法路径: %s", local_path)
            return ""
        token = self.sign(rel)
        return f"{self.base_url}/api/public/assets/{token}/{rel}"

    # ------------------------------------------------------------------
    def sign(self, relpath: str, now: float | None = None) -> str:
        exp = int((now if now is not None else time.time()) + self.ttl)
        sig = hmac.new(self.secret, f"{relpath}|{exp}".encode("utf-8"),
                       hashlib.sha256).hexdigest()[:32]
        return f"{exp}.{sig}"

    def verify(self, token: str, relpath: str, now: float | None = None) -> bool:
        if not token or "." not in token or not _ALLOWED_REL.match(relpath):
            return False
        exp_s, sig = token.split(".", 1)
        try:
            exp = int(exp_s)
        except ValueError:
            return False
        if exp < (now if now is not None else time.time()):
            return False
        expected = hmac.new(
            self.secret, f"{relpath}|{exp}".encode("utf-8"), hashlib.sha256
        ).hexdigest()[:32]
        return hmac.compare_digest(sig, expected)


def resolve_local(relpath: str) -> str | None:
    """把签名路由中的相对路径映射为任务目录内的绝对路径。"""
    if not _ALLOWED_REL.match(relpath or ""):
        return None
    root = os.path.abspath(config.JOBS_DIR)
    path = os.path.abspath(os.path.join(root, *relpath.split("/")))
    if os.path.commonpath([root, path]) != root:
        return None
    return path if os.path.isfile(path) else None

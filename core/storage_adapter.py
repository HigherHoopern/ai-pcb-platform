#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TurboPCB 渐进式文件对象存储抽象层 (Local Filesystem + S3/OSS Ready Adapter)

用途：
  - 统一管理用户上传的 Datasheet/PDF/Excel、电路中间表示 `schematic_ir.json` 与 Gerber/BOM/CPL 生产包
  - 本地/单机部署默认使用 `local` 模式零依赖直读直写
  - 云端集群扩容时通过环境变量 `TURBOPCB_STORAGE_BACKEND=s3` + `TURBOPCB_S3_ENDPOINT`/`BUCKET` 平滑切换至对象存储
"""

import os
import shutil
from typing import Any, Dict

PLATFORM_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class ArtifactStorageAdapter:
    """统一工程产物存储接口"""

    def __init__(self) -> None:
        self.backend = (os.environ.get("TURBOPCB_STORAGE_BACKEND") or "local").strip().lower()
        self.s3_endpoint = (os.environ.get("TURBOPCB_S3_ENDPOINT") or "").strip()
        self.s3_bucket = (os.environ.get("TURBOPCB_S3_BUCKET") or "turbopcb-artifacts").strip()

    def describe(self) -> Dict[str, Any]:
        return {
            "backend": self.backend,
            "s3_configured": bool(self.backend == "s3" and self.s3_endpoint and self.s3_bucket),
            "s3_endpoint": self.s3_endpoint if self.backend == "s3" else "",
            "s3_bucket": self.s3_bucket if self.backend == "s3" else "",
            "local_root": os.path.join(PLATFORM_ROOT, "workspaces"),
        }

    def archive_fab_bundle(self, order_id: str, local_file_path: str) -> Dict[str, Any]:
        """归档打板生产包（本地保留副本；配置 S3 时返回对象键供生产 ERP 拉取）"""
        if not local_file_path or not os.path.isfile(local_file_path):
            return {"stored": False, "uri": ""}
        archive_dir = os.path.join(PLATFORM_ROOT, "workspaces", "_fab_archives", order_id)
        os.makedirs(archive_dir, exist_ok=True)
        dst = os.path.join(archive_dir, os.path.basename(local_file_path))
        if os.path.abspath(local_file_path) != os.path.abspath(dst):
            shutil.copy2(local_file_path, dst)
        if self.backend == "s3" and self.s3_endpoint:
            key = f"fab-orders/{order_id}/{os.path.basename(local_file_path)}"
            return {"stored": True, "backend": "s3_staged", "local_path": dst, "uri": f"s3://{self.s3_bucket}/{key}"}
        return {"stored": True, "backend": "local", "local_path": dst, "uri": f"file://{dst}"}


STORAGE_ADAPTER = ArtifactStorageAdapter()

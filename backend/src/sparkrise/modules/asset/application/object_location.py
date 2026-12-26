"""Asset-owned storage selection. Never send credentials to an address from a row."""
import hashlib
from typing import Any

from sparkrise.common.contracts.errors import ConflictError
from sparkrise.common.storage import build_object_storage


def write_driver(settings: Any, tenant_id: str) -> str:
    pilots = {s.strip() for s in settings.object_oss_pilot_tenants.split(",") if s.strip()}
    return "oss" if settings.object_driver == "oss" and (not pilots or tenant_id in pilots) else "minio"


def physical_bucket(settings: Any, driver: str, alias: str) -> str:
    if driver not in {"oss", "minio"} or alias not in {"asset", "artifact", "public"}:
        raise ConflictError(message="存储位置无法解析")
    prefix = "object_oss_bucket_" if driver == "oss" else "object_bucket_"
    return getattr(settings, prefix + alias)


def select_storage(settings: Any, alias: str, location: dict | None, *, default: Any = None) -> Any:
    if not location:
        if settings.object_driver == "oss":
            raise ConflictError(message="对象缺少物理位置，需先对账")
        return default if default is not None else build_object_storage(settings)
    driver = location["driver"]
    bucket = physical_bucket(settings, driver, alias)
    region = settings.object_region
    config = hashlib.sha256(f"{driver}:{region}:{bucket}".encode()).hexdigest()
    if (location["region"] != region or location["bucket"] != bucket
            or config != location["storage_config_id"]):
        raise ConflictError(message="已登记的物理位置未配置，禁止改读其他桶")
    mode = "oss" if driver == "oss" else "s3"
    if mode == settings.object_driver and default is not None:
        return default
    return build_object_storage(settings.model_copy(update={"object_driver": mode}))

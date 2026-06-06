from __future__ import annotations

import logging
import struct
from dataclasses import dataclass
from typing import Any

import objc

from ..core.config import AGGREGATE_UID_PREFIX
from ..core.logging_setup import get_logger, log_event
from .hal_trace import hal_trace

logger = get_logger("capture.aggregate_cleanup")

try:
    import CoreAudio  # type: ignore
    _COREAUDIO_AVAILABLE = True
    _IMPORT_ERROR: str | None = None
except Exception as _e:  # pragma: no cover - only fails outside macOS / missing deps
    CoreAudio = None  # type: ignore
    _COREAUDIO_AVAILABLE = False
    _IMPORT_ERROR = repr(_e)


# FourCharCode 'aggr' — kAudioDeviceTransportTypeAggregate fallback if symbol is absent.
_TRANSPORT_TYPE_AGGREGATE_FALLBACK = 0x61676772


@dataclass
class AggregateDeviceInfo:
    device_id: int
    uid: str | None


def _element_main() -> int:
    return getattr(
        CoreAudio,
        "kAudioObjectPropertyElementMain",
        getattr(CoreAudio, "kAudioObjectPropertyElementMaster", 0),
    )


def _make_address(selector: int):
    return CoreAudio.AudioObjectPropertyAddress(
        selector,
        CoreAudio.kAudioObjectPropertyScopeGlobal,
        _element_main(),
    )


def _get_property_size(object_id: int, selector: int) -> int:
    addr = _make_address(selector)
    # pyobjc 12.1: qualifier must be b"" not None (None fails C-array conversion).
    result = CoreAudio.AudioObjectGetPropertyDataSize(object_id, addr, 0, b"", None)
    if isinstance(result, tuple):
        status = int(result[0])
        size = int(result[-1])
    else:
        status, size = 0, int(result)
    if status != 0:
        raise RuntimeError(
            f"AudioObjectGetPropertyDataSize selector={selector:#010x} status={status}"
        )
    return size


def _get_property_data(object_id: int, selector: int, in_size: int) -> Any:
    addr = _make_address(selector)
    # pyobjc 12.1: qualifier must be b"" not None (None fails C-array conversion).
    result = CoreAudio.AudioObjectGetPropertyData(
        object_id, addr, 0, b"", in_size, None
    )
    if isinstance(result, tuple):
        if len(result) >= 3:
            status, _, data = int(result[0]), result[1], result[2]
        elif len(result) == 2:
            status, data = int(result[0]), result[1]
        else:
            status, data = 0, result[0]
    else:
        status, data = 0, result
    if status != 0:
        raise RuntimeError(
            f"AudioObjectGetPropertyData selector={selector:#010x} status={status}"
        )
    return data


def _as_str(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    # pyobjc 12.1 returns CFString-valued AudioObject properties as a
    # raw 8-byte CFStringRef pointer (the bridge no longer dereferences
    # it transparently). Unwrap via objc.objc_object so callers see a
    # real Python str instead of bytes.repr(). Project is arm64-only
    # (CLAUDE.md "macOS Apple Silicon only"), so the pointer is always
    # 64-bit; "<Q" is correct here without an architecture branch.
    if isinstance(value, (bytes, bytearray, memoryview)):
        b = bytes(value)
        if len(b) < 8:
            log_event(
                logger,
                "cfstring_deref_short_buffer",
                {"len": len(b), "hex": b.hex()},
                level=logging.WARNING,
            )
            return None
        try:
            ptr = struct.unpack("<Q", b[:8])[0]
        except struct.error as e:
            log_event(
                logger,
                "cfstring_deref_unpack_failed",
                {"len": len(b), "hex": b[:16].hex(), "error": repr(e)},
                level=logging.WARNING,
            )
            return None
        if ptr == 0:
            log_event(
                logger,
                "cfstring_deref_null_ptr",
                {"hex": b[:8].hex()},
                level=logging.WARNING,
            )
            return None
        try:
            cf = objc.objc_object(c_void_p=ptr)
            return str(cf)
        except Exception as e:
            log_event(
                logger,
                "cfstring_deref_bridge_failed",
                {"ptr_hex": f"{ptr:x}", "error": repr(e)},
                level=logging.WARNING,
            )
            return None
    try:
        return str(value)
    except Exception:
        return None


def _as_uint32(value: Any) -> int | None:
    if isinstance(value, int):
        return value
    if isinstance(value, (bytes, bytearray, memoryview)):
        b = bytes(value)
        if len(b) >= 4:
            return struct.unpack("<I", b[:4])[0]
    return None


def _as_uint32_array(value: Any, count: int) -> list[int]:
    if isinstance(value, (list, tuple)):
        return [int(x) for x in value]
    if isinstance(value, (bytes, bytearray, memoryview)):
        b = bytes(value)[: count * 4]
        if len(b) == count * 4:
            return list(struct.unpack(f"<{count}I", b))
    return []


def _list_all_device_ids() -> list[int]:
    size = _get_property_size(
        CoreAudio.kAudioObjectSystemObject, CoreAudio.kAudioHardwarePropertyDevices
    )
    if size <= 0:
        return []
    count = size // 4
    data = _get_property_data(
        CoreAudio.kAudioObjectSystemObject,
        CoreAudio.kAudioHardwarePropertyDevices,
        size,
    )
    return _as_uint32_array(data, count)


def _get_device_transport_type(device_id: int) -> int | None:
    try:
        data = _get_property_data(
            device_id, CoreAudio.kAudioDevicePropertyTransportType, 4
        )
        return _as_uint32(data)
    except Exception:
        return None


def _get_device_uid(device_id: int) -> str | None:
    try:
        data = _get_property_data(
            device_id, CoreAudio.kAudioDevicePropertyDeviceUID, 8
        )
        return _as_str(data)
    except Exception:
        return None


def _get_device_name(device_id: int) -> str | None:
    try:
        data = _get_property_data(device_id, CoreAudio.kAudioObjectPropertyName, 8)
        return _as_str(data)
    except Exception:
        return None


def iterate_aggregate_devices() -> list[AggregateDeviceInfo]:
    if not _COREAUDIO_AVAILABLE:
        log_event(
            logger,
            "coreaudio_unavailable",
            {"error": _IMPORT_ERROR},
            level=logging.WARNING,
        )
        return []
    try:
        ids = _list_all_device_ids()
    except Exception as e:
        log_event(
            logger,
            "device_enumeration_failed",
            {"error": repr(e)},
            level=logging.ERROR,
        )
        return []

    target_transport = getattr(
        CoreAudio,
        "kAudioDeviceTransportTypeAggregate",
        _TRANSPORT_TYPE_AGGREGATE_FALLBACK,
    )
    aggregates: list[AggregateDeviceInfo] = []
    for dev_id in ids:
        transport = _get_device_transport_type(dev_id)
        if transport != target_transport:
            continue
        uid = _get_device_uid(dev_id)
        aggregates.append(AggregateDeviceInfo(device_id=dev_id, uid=uid))
    return aggregates


def cleanup_phantom_aggregates() -> dict:
    result: dict = {
        "coreaudio_available": _COREAUDIO_AVAILABLE,
        "scanned": 0,
        "removed": 0,
        "removed_uids": [],
        "errors": [],
    }
    if not _COREAUDIO_AVAILABLE:
        log_event(
            logger,
            "phantom_cleanup_skipped",
            {"reason": "coreaudio_unavailable", "error": _IMPORT_ERROR},
            level=logging.WARNING,
        )
        return result

    hal_trace("phantom_cleanup_start", {})
    aggregates = iterate_aggregate_devices()
    result["scanned"] = len(aggregates)
    log_event(logger, "phantom_scan", {"aggregates_total": len(aggregates)})

    for agg in aggregates:
        if not agg.uid or not agg.uid.startswith(AGGREGATE_UID_PREFIX):
            continue
        hal_trace(
            "phantom_destroy_attempt",
            {"device_id": agg.device_id, "uid": agg.uid},
        )
        try:
            status = int(CoreAudio.AudioHardwareDestroyAggregateDevice(agg.device_id))
        except Exception as e:
            log_event(
                logger,
                "phantom_destroy_exception",
                {"uid": agg.uid, "error": repr(e)},
                level=logging.ERROR,
            )
            result["errors"].append({"uid": agg.uid, "error": repr(e)})
            continue
        if status == 0:
            result["removed"] += 1
            result["removed_uids"].append(agg.uid)
            log_event(logger, "phantom_destroyed", {"uid": agg.uid})
            hal_trace("phantom_destroyed", {"uid": agg.uid, "status": status})
        else:
            log_event(
                logger,
                "phantom_destroy_failed",
                {"uid": agg.uid, "status": status},
                level=logging.WARNING,
            )
            result["errors"].append({"uid": agg.uid, "status": status})
            hal_trace(
                "phantom_destroy_failed", {"uid": agg.uid, "status": status}
            )

    hal_trace(
        "phantom_cleanup_done",
        {"removed": result["removed"], "scanned": result["scanned"]},
    )
    log_event(
        logger,
        "phantom_cleanup_done",
        {
            "scanned": result["scanned"],
            "removed": result["removed"],
            "removed_uids": result["removed_uids"],
        },
    )
    return result


def get_default_output_device_name() -> str | None:
    if not _COREAUDIO_AVAILABLE:
        return None
    try:
        data = _get_property_data(
            CoreAudio.kAudioObjectSystemObject,
            CoreAudio.kAudioHardwarePropertyDefaultOutputDevice,
            4,
        )
        device_id = _as_uint32(data)
        if device_id is None or device_id == 0:
            return None
        return _get_device_name(device_id)
    except Exception as e:
        log_event(
            logger,
            "default_output_lookup_failed",
            {"error": repr(e)},
            level=logging.WARNING,
        )
        return None

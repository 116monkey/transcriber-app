"""TapManager — CoreAudio Process Tap + Aggregate Device lifecycle.

setup() creates a stereo global Process Tap and a private aggregate
device wired to that tap. IOProc registration and AudioDeviceStart
live in backend/capture/coreaudio_ioproc.py (commit #4); this module
deliberately stops at HAL object creation.

teardown() is idempotent and partial-state safe: it tolerates a
setup() that raised midway and silently no-ops on a fresh or already-
torn-down instance.

Binding style: pyobjc-framework-CoreAudio (same as
backend/capture/aggregate_cleanup.py). ctypes is reserved for the
IOProc C callback in commit #4 and is not used here.

Aggregate dict choices:
- IsPrivate=1: aggregate is not visible in System Settings → Sound.
- MainSubDevice=<default output UID>: clock source. Mandatory for
  tap-only aggregates so the writer gets a stable sample clock.
- SubTapDriftCompensation=1: tap and main_subdevice run in different
  clock domains and drift over multi-minute recordings; FIFO sync in
  wav_writer is about block jitter, not clock drift.
- TapAutoStart=0: do NOT pre-start the tap on aggregate creation.
  STEP 3 (AudioDeviceStart in #4) is the ONLY way the IOProc starts.
  Auto-start would hidden-start the tap before mic.start() runs in
  STEP 2 and poison HAL.

Phantom cleanup contract: the aggregate UID is built as
f"{AGGREGATE_UID_PREFIX}{tap_uuid}" where AGGREGATE_UID_PREFIX is
"transcriber-app-tap-" (backend/core/config.py:16). On backend
startup backend.capture.aggregate_cleanup.cleanup_phantom_aggregates()
walks all HAL aggregates and destroys any whose UID starts with that
prefix — that is how aggregates leaked by a crashed previous session
get reaped. Do not change the prefix without updating that consumer.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

from ..core.config import AGGREGATE_UID_PREFIX
from ..core.logging_setup import get_logger, log_event
from .aggregate_cleanup import _as_str, _as_uint32, _get_property_data
from .hal_trace import hal_trace

logger = get_logger("capture.tap_manager")


try:
    import CoreAudio  # type: ignore
    _COREAUDIO_AVAILABLE = True
    _IMPORT_ERROR: str | None = None
except Exception as _e:  # pragma: no cover - only fails outside macOS / missing deps
    CoreAudio = None  # type: ignore
    _COREAUDIO_AVAILABLE = False
    _IMPORT_ERROR = repr(_e)


# --- OSStatus mapping ------------------------------------------------
# Apple does not publicly document return codes for
# AudioHardwareCreateProcessTap. 'nope' is what real-world Process Tap
# projects (AudioCap, sudara gist) and Apple Developer forums (threads
# 133990, 825780) consistently observe when Screen Recording TCC is
# missing. Other non-zero statuses fall through to a generic TapError
# with raw_status preserved — raw OSStatus is ALWAYS logged via
# hal_trace + structured log_event, so a future unknown status is
# recoverable from the diagnostics bundle without code changes. The
# "silence after noErr" permission case is handled in AggregateCapture
# (#4) via an IOProc silence watchdog, not here.
_OSSTATUS_ILLEGAL_OPERATION = 1852797029   # 'nope' / kAudioHardwareIllegalOperationError


class TapError(RuntimeError):
    """Base error for TapManager. Carries raw OSStatus when available."""

    def __init__(self, message: str, *, raw_status: int | None = None) -> None:
        super().__init__(message)
        self.raw_status = raw_status


class ScreenRecordingPermissionError(TapError):
    """AudioHardwareCreateProcessTap denied because Screen Recording TCC is missing."""


@dataclass(frozen=True)
class TapResources:
    tap_id: int                  # AudioObjectID of the Process Tap
    tap_uuid: str                # CATapDescription.UUID().UUIDString()
    aggregate_id: int            # AudioObjectID of the private aggregate
    aggregate_uid: str           # f"{AGGREGATE_UID_PREFIX}{tap_uuid}"
    main_subdevice_uid: str      # UID of default output, used as clock source


# HAL property-read helpers (_get_property_data, _as_str, _as_uint32)
# are imported from aggregate_cleanup. A previous version of this
# module kept verbatim copies — that left two parallel sources of
# truth for one HAL access path, and a pyobjc 12.1 break (qualifier
# None → b"", CFString deref) had to be ported twice. Importing
# eliminates the structural mine. The helpers raise RuntimeError;
# _read_default_output_uid translates that to TapError at this
# module's boundary so callers see a consistent error ladder.


def _key_str(name: str) -> str:
    """Resolve a CoreAudio key constant to a Python str.

    pyobjc 12.1 exports kAudio*Key constants as bytes (b"uid",
    b"taps", b"drift", ...). Passing bytes-keyed dicts to
    AudioHardwareCreateAggregateDevice SEGFAULTS inside HAL — the
    CFDictionary path expects CFString keys. Decode here so the
    aggregate dict is always str-keyed.

    Fail fast (TapError) if pyobjc ever returns something neither
    bytes nor str — silent fallback would let a future SDK change
    crash deep in HAL without a clear signal at our boundary.
    """
    v = getattr(CoreAudio, name)
    if isinstance(v, str):
        return v
    if isinstance(v, (bytes, bytearray)):
        return v.decode("utf-8")
    raise TapError(
        f"unexpected_key_type: {name} resolved to "
        f"{type(v).__name__}; pyobjc CoreAudio API changed unexpectedly"
    )


class TapManager:
    def __init__(self) -> None:
        self._resources: TapResources | None = None
        # Partial-state tracking so teardown() can clean up after a
        # setup() that raised between tap creation and aggregate
        # creation. _resources is set ONLY on full success.
        self._partial_tap_id: int | None = None
        self._partial_aggregate_id: int | None = None

    def is_setup(self) -> bool:
        return self._resources is not None

    def aggregate_id(self) -> int:
        if self._resources is None:
            raise TapError("tap_manager_not_setup")
        return self._resources.aggregate_id

    def get_resources(self) -> TapResources:
        if self._resources is None:
            raise TapError("tap_manager_not_setup")
        return self._resources

    def setup(self) -> TapResources:
        if not _COREAUDIO_AVAILABLE:
            raise TapError(f"coreaudio_unavailable: {_IMPORT_ERROR}")
        if self._resources is not None:
            raise TapError("tap_manager_already_setup")
        if not hasattr(CoreAudio, "CATapDescription"):
            raise TapError(
                "catapdescription_unavailable: pyobjc-framework-CoreAudio "
                "does not expose CATapDescription on this system"
            )

        hal_trace("tap_manager_setup_start", {})

        # --- 1. CATapDescription ---
        try:
            desc = CoreAudio.CATapDescription.alloc().initStereoGlobalTapButExcludeProcesses_([])
            desc.setName_("TranscriberAppTap")
            uuid_obj = desc.UUID()
            if uuid_obj is None:
                raise TapError("catapdescription_uuid_none")
            tap_uuid = str(uuid_obj.UUIDString())
        except TapError:
            raise
        except Exception as e:
            hal_trace("tap_description_failed", {"error": repr(e)})
            log_event(
                logger,
                "tap_description_failed",
                {"error": repr(e)},
                level=logging.ERROR,
            )
            raise TapError(f"catapdescription_failed: {e}") from e

        # --- 2. AudioHardwareCreateProcessTap ---
        hal_trace("tap_create_attempt", {"tap_uuid": tap_uuid})
        try:
            status, tap_id = CoreAudio.AudioHardwareCreateProcessTap(desc, None)
        except Exception as e:
            hal_trace("tap_create_exception", {"error": repr(e)})
            raise TapError(f"AudioHardwareCreateProcessTap exception: {e}") from e
        status = int(status)
        tap_id = int(tap_id) if tap_id is not None else 0
        if status != 0:
            hal_trace(
                "tap_create_failed",
                {"raw_status": status, "tap_uuid": tap_uuid},
            )
            log_event(
                logger,
                "tap_create_failed",
                {"raw_status": status, "tap_uuid": tap_uuid},
                level=logging.ERROR,
            )
            if status == _OSSTATUS_ILLEGAL_OPERATION:
                raise ScreenRecordingPermissionError(
                    "AudioHardwareCreateProcessTap denied — Screen Recording "
                    "permission likely missing",
                    raw_status=status,
                )
            raise TapError(
                f"AudioHardwareCreateProcessTap status={status}",
                raw_status=status,
            )
        hal_trace("tap_create_ok", {"tap_id": tap_id, "tap_uuid": tap_uuid})
        self._partial_tap_id = tap_id

        # --- 3. Default output device UID (clock source for aggregate) ---
        hal_trace("default_output_lookup", {})
        try:
            main_subdevice_uid = self._read_default_output_uid()
        except TapError:
            # Roll back the just-created tap before propagating; no
            # aggregate exists yet, so the aggregate slot stays clean.
            self._safe_destroy_tap(tap_id)
            self._partial_tap_id = None
            raise
        if main_subdevice_uid is None:
            self._safe_destroy_tap(tap_id)
            self._partial_tap_id = None
            raise TapError("default_output_uid_unavailable")
        hal_trace("default_output_uid", {"uid": main_subdevice_uid})

        # --- 4. AudioHardwareCreateAggregateDevice ---
        # All keys go through _key_str: pyobjc 12.1 exports them as
        # bytes (b"uid", b"taps", ...), and HAL SEGFAULTs on
        # bytes-keyed CFDictionary. Both inner and outer dicts are
        # decoded — see _key_str docstring for the rationale.
        # kAudioAggregateDeviceUIDKey and kAudioSubTapUIDKey are both
        # literally "uid" in Apple headers; they live in different
        # dicts (outer aggregate vs inner sub-tap), so the duplicate
        # value is intentional and does not collide.
        aggregate_uid = f"{AGGREGATE_UID_PREFIX}{tap_uuid}"
        agg_dict = {
            _key_str("kAudioAggregateDeviceUIDKey"): aggregate_uid,
            _key_str("kAudioAggregateDeviceNameKey"): "TranscriberApp (system audio)",
            _key_str("kAudioAggregateDeviceIsPrivateKey"): 1,
            _key_str("kAudioAggregateDeviceMainSubDeviceKey"): main_subdevice_uid,
            _key_str("kAudioAggregateDeviceTapListKey"): [
                {
                    _key_str("kAudioSubTapUIDKey"): tap_uuid,
                    # Drift compensation MUST be on: tap and
                    # main_subdevice are separate clock domains; a
                    # 15-20 min recording drifts by tens of samples
                    # without it, and FIFO sync downstream cannot
                    # recover clock drift (only block jitter).
                    _key_str("kAudioSubTapDriftCompensationKey"): 1,
                }
            ],
            # TapAutoStart MUST be 0. Auto-start would silently begin
            # the tap on aggregate creation, before mic.start() runs in
            # STEP 2, poisoning HAL. STEP 3's explicit AudioDeviceStart
            # (in #4) is the only intended trigger.
            _key_str("kAudioAggregateDeviceTapAutoStartKey"): 0,
        }
        hal_trace(
            "aggregate_create_attempt",
            {"aggregate_uid": aggregate_uid, "main_subdevice_uid": main_subdevice_uid},
        )
        try:
            status, aggregate_id = CoreAudio.AudioHardwareCreateAggregateDevice(
                agg_dict, None
            )
        except Exception as e:
            self._safe_destroy_tap(tap_id)
            self._partial_tap_id = None
            hal_trace("aggregate_create_exception", {"error": repr(e)})
            raise TapError(
                f"AudioHardwareCreateAggregateDevice exception: {e}"
            ) from e
        status = int(status)
        aggregate_id = int(aggregate_id) if aggregate_id is not None else 0
        if status != 0:
            self._safe_destroy_tap(tap_id)
            self._partial_tap_id = None
            hal_trace(
                "aggregate_create_failed",
                {"raw_status": status, "aggregate_uid": aggregate_uid},
            )
            log_event(
                logger,
                "aggregate_create_failed",
                {"raw_status": status, "aggregate_uid": aggregate_uid},
                level=logging.ERROR,
            )
            raise TapError(
                f"AudioHardwareCreateAggregateDevice status={status}",
                raw_status=status,
            )
        hal_trace(
            "aggregate_create_ok",
            {"aggregate_id": aggregate_id, "aggregate_uid": aggregate_uid},
        )
        self._partial_aggregate_id = aggregate_id

        resources = TapResources(
            tap_id=tap_id,
            tap_uuid=tap_uuid,
            aggregate_id=aggregate_id,
            aggregate_uid=aggregate_uid,
            main_subdevice_uid=main_subdevice_uid,
        )
        self._resources = resources
        hal_trace(
            "tap_manager_setup_done",
            {
                "aggregate_id": aggregate_id,
                "aggregate_uid": aggregate_uid,
                "tap_uuid": tap_uuid,
            },
        )
        log_event(
            logger,
            "tap_manager_setup_done",
            {
                "aggregate_id": aggregate_id,
                "aggregate_uid": aggregate_uid,
                "tap_uuid": tap_uuid,
                "main_subdevice_uid": main_subdevice_uid,
            },
        )
        return resources

    def teardown(self) -> None:
        """Idempotent. Tolerates partial setup state from a failed start."""
        if not _COREAUDIO_AVAILABLE:
            return

        agg_id = self._partial_aggregate_id
        tap_id = self._partial_tap_id
        if self._resources is not None:
            agg_id = self._resources.aggregate_id
            tap_id = self._resources.tap_id

        if agg_id is None and tap_id is None:
            return

        hal_trace(
            "tap_manager_teardown_start",
            {"aggregate_id": agg_id, "tap_id": tap_id},
        )

        if agg_id is not None:
            self._safe_destroy_aggregate(agg_id)
        if tap_id is not None:
            self._safe_destroy_tap(tap_id)

        self._resources = None
        self._partial_tap_id = None
        self._partial_aggregate_id = None
        hal_trace("tap_manager_teardown_done", {})

    # --- internals ------------------------------------------------------

    def _safe_destroy_aggregate(self, aggregate_id: int) -> None:
        hal_trace("aggregate_destroy_attempt", {"aggregate_id": aggregate_id})
        try:
            status = int(CoreAudio.AudioHardwareDestroyAggregateDevice(aggregate_id))
        except Exception as e:
            log_event(
                logger,
                "aggregate_destroy_exception",
                {"aggregate_id": aggregate_id, "error": repr(e)},
                level=logging.ERROR,
            )
            hal_trace("aggregate_destroy_exception", {"error": repr(e)})
            return
        if status == 0:
            hal_trace("aggregate_destroyed", {"aggregate_id": aggregate_id})
            log_event(
                logger, "aggregate_destroyed", {"aggregate_id": aggregate_id}
            )
        else:
            log_event(
                logger,
                "aggregate_destroy_failed",
                {"aggregate_id": aggregate_id, "raw_status": status},
                level=logging.WARNING,
            )
            hal_trace(
                "aggregate_destroy_failed",
                {"aggregate_id": aggregate_id, "raw_status": status},
            )

    def _safe_destroy_tap(self, tap_id: int) -> None:
        hal_trace("tap_destroy_attempt", {"tap_id": tap_id})
        try:
            status = int(CoreAudio.AudioHardwareDestroyProcessTap(tap_id))
        except Exception as e:
            log_event(
                logger,
                "tap_destroy_exception",
                {"tap_id": tap_id, "error": repr(e)},
                level=logging.ERROR,
            )
            hal_trace("tap_destroy_exception", {"error": repr(e)})
            return
        if status == 0:
            hal_trace("tap_destroyed", {"tap_id": tap_id})
            log_event(logger, "tap_destroyed", {"tap_id": tap_id})
        else:
            log_event(
                logger,
                "tap_destroy_failed",
                {"tap_id": tap_id, "raw_status": status},
                level=logging.WARNING,
            )
            hal_trace(
                "tap_destroy_failed",
                {"tap_id": tap_id, "raw_status": status},
            )

    def _read_default_output_uid(self) -> str | None:
        # Same device-id-then-UID flow as
        # aggregate_cleanup.get_default_output_device_name (returns
        # DeviceUID instead of name). The imported helpers raise plain
        # RuntimeError; translate to TapError at this boundary so the
        # setup() rollback ladder and ScreenRecording mapping continue
        # to work uniformly. raw_status is forwarded if the upstream
        # attached it (it currently doesn't — aggregate_cleanup encodes
        # status only in the message string — but the contract is
        # future-proof via getattr).
        try:
            data = _get_property_data(
                CoreAudio.kAudioObjectSystemObject,
                CoreAudio.kAudioHardwarePropertyDefaultOutputDevice,
                4,
            )
        except RuntimeError as e:
            raise TapError(
                f"default_output_device_lookup_failed: {e}",
                raw_status=getattr(e, "raw_status", None),
            ) from e
        device_id = _as_uint32(data)
        if device_id is None or device_id == 0:
            return None
        try:
            uid_data = _get_property_data(
                device_id, CoreAudio.kAudioDevicePropertyDeviceUID, 8
            )
        except RuntimeError as e:
            raise TapError(
                f"device_uid_lookup_failed device_id={device_id}: {e}",
                raw_status=getattr(e, "raw_status", None),
            ) from e
        return _as_str(uid_data)

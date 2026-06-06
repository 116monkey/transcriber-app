"""ctypes binding for CoreAudio's IOProc C API.

pyobjc-framework-CoreAudio bridges Objective-C and CoreFoundation
calls fine (we use it from tap_manager.py for HAL object lifecycle),
but AudioDeviceCreateIOProcID's callback parameter is a raw C
function pointer. pyobjc has no general way to bridge an arbitrary
Python callable into a real C entry point that HAL's audio thread
can invoke. ctypes does — via CFUNCTYPE — so we drop down to it for
exactly that one boundary, isolated to this module.

Nothing in this file allocates HAL objects or calls any logic; it is
type declarations + library binding only.
"""
from __future__ import annotations

from ctypes import (
    CDLL,
    CFUNCTYPE,
    POINTER,
    Structure,
    c_int32,
    c_uint32,
    c_void_p,
)

_CA = CDLL("/System/Library/Frameworks/CoreAudio.framework/CoreAudio")


# --- AudioBuffer / AudioBufferList ---------------------------------
# AudioTimeStamp* parameters are opaque to us — we never read their
# fields. Declaring them as c_void_p removes the need for an
# AudioTimeStamp struct definition (and the c_uint8 SMPTETime padding
# that an earlier draft had to import).


class AudioBuffer(Structure):
    _fields_ = [
        ("mNumberChannels", c_uint32),
        ("mDataByteSize", c_uint32),
        ("mData", c_void_p),
    ]


class AudioBufferList(Structure):
    # Variable-length tail: mBuffers is actually [mNumberBuffers].
    # ctypes can't model that natively; declare [1] here and, when
    # mNumberBuffers > 1, take addressof(bl.mBuffers) and cast it to
    # (AudioBuffer * nbufs).from_address(addr). See _mixdown_split
    # in coreaudio_ioproc.py for the pattern.
    _fields_ = [
        ("mNumberBuffers", c_uint32),
        ("mBuffers", AudioBuffer * 1),
    ]


# --- IOProc C signature --------------------------------------------
# typedef OSStatus (*AudioDeviceIOProc)(
#     AudioObjectID inDevice,
#     const AudioTimeStamp* inNow,
#     const AudioBufferList* inInputData,
#     const AudioTimeStamp* inInputTime,
#     AudioBufferList* outOutputData,           // may be NULL (capture-only)
#     const AudioTimeStamp* inOutputTime,
#     void* inClientData);
AudioDeviceIOProc = CFUNCTYPE(
    c_int32,                    # OSStatus return
    c_uint32,                   # AudioObjectID inDevice
    c_void_p,                   # AudioTimeStamp* inNow (opaque)
    POINTER(AudioBufferList),   # inInputData
    c_void_p,                   # AudioTimeStamp* inInputTime (opaque)
    POINTER(AudioBufferList),   # outOutputData (may be NULL; never touched)
    c_void_p,                   # AudioTimeStamp* inOutputTime (opaque)
    c_void_p,                   # void* inClientData
)


# AudioDeviceIOProcID is an opaque pointer (Apple typedefs
# OpaqueAudioDeviceIOProcID*); a void pointer is the safe ctypes shape.
AudioDeviceIOProcID = c_void_p


# --- function bindings ---------------------------------------------
# Setting argtypes/restype on import so every caller gets the same
# (validated) signature.
_CA.AudioDeviceCreateIOProcID.argtypes = [
    c_uint32, AudioDeviceIOProc, c_void_p, POINTER(AudioDeviceIOProcID),
]
_CA.AudioDeviceCreateIOProcID.restype = c_int32

_CA.AudioDeviceDestroyIOProcID.argtypes = [c_uint32, AudioDeviceIOProcID]
_CA.AudioDeviceDestroyIOProcID.restype = c_int32

_CA.AudioDeviceStart.argtypes = [c_uint32, AudioDeviceIOProcID]
_CA.AudioDeviceStart.restype = c_int32

_CA.AudioDeviceStop.argtypes = [c_uint32, AudioDeviceIOProcID]
_CA.AudioDeviceStop.restype = c_int32


__all__ = [
    "_CA",
    "AudioBuffer",
    "AudioBufferList",
    "AudioDeviceIOProc",
    "AudioDeviceIOProcID",
]

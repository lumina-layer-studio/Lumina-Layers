"""Stream numeric editor arrays separately from the portable metadata tree.

No member is extracted to a supplied path and no executable codec is accepted.
"""
from __future__ import annotations

from io import BytesIO
import json
import math
import re
import zlib
from typing import Any, BinaryIO
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile

import numpy as np
import psutil

from api.session_value_codec import encode_session_value

_CHUNK_BYTES = 1024 * 1024
_MANIFEST_BYTES = 16 * 1024 * 1024
_TYPE = "__lumina_session_type__"


def _numeric_dtype(value: str) -> np.dtype:
    dtype = np.dtype(value)
    if dtype.fields or dtype.subdtype or dtype.kind not in "biuf" or dtype.itemsize not in (1, 2, 4, 8):
        raise ValueError("Project edit assets require numeric arrays")
    return dtype


def _storage_dtype(array: np.ndarray) -> np.dtype:
    if array.dtype.kind not in "iu" or not array.size:
        return array.dtype
    low, high = int(array.min()), int(array.max())
    for name in ("i1", "<i2", "<i4", "<i8"):
        candidate = np.dtype(name)
        bounds = np.iinfo(candidate)
        if bounds.min <= low and high <= bounds.max:
            return candidate if candidate.itemsize < array.dtype.itemsize else array.dtype
    # uint64 values beyond int64 must remain uint64, without truncation.
    return array.dtype


def write_snapshot(stream: BinaryIO, binding: dict[str, Any], checkpoint: dict[str, Any]) -> None:
    """Write bounded array chunks; the caller holds the editor read lock."""
    descriptors: dict[str, Any] = {}
    with ZipFile(stream, "w", compression=ZIP_DEFLATED, compresslevel=6, allowZip64=True) as archive:
        def encode(value: Any, depth: int = 0) -> Any:
            if depth > 64:
                raise ValueError("Project edit metadata is too deeply nested")
            if isinstance(value, (np.ndarray, bytes)):
                # Keep logical fields independent after restore, even if a live
                # cache happens to share its current and original array object.
                name = f"arrays/{len(descriptors)}.bin"
                array = np.frombuffer(value, dtype=np.uint8) if isinstance(value, bytes) else value
                _numeric_dtype(array.dtype.str)
                storage = _storage_dtype(array)
                descriptors[name] = {"dtype": array.dtype.str, "storage_dtype": storage.str, "shape": list(array.shape)}
                with archive.open(name, "w", force_zip64=True) as member:
                    # nditer also bounds copies for broadcast and strided views.
                    for chunk in np.nditer(array, flags=["external_loop", "buffered", "zerosize_ok"],
                                           op_flags=["readonly"], order="C",
                                           buffersize=max(1, _CHUNK_BYTES // array.dtype.itemsize)):
                        member.write(chunk.astype(storage, copy=False).tobytes())
                return {_TYPE: "binary" if isinstance(value, bytes) else "array", "member": name}
            if isinstance(value, np.generic):
                return encode(value.item(), depth + 1)
            if isinstance(value, dict):
                return {_TYPE: "dict", "items": [[encode(k, depth + 1), encode(v, depth + 1)] for k, v in value.items()]}
            if isinstance(value, (tuple, set, list)):
                items = [encode(v, depth + 1) for v in value]
                return items if isinstance(value, list) else {_TYPE: "tuple" if isinstance(value, tuple) else "set", "items": items}
            if value is None or isinstance(value, (str, bool, int, float)):
                return encode_session_value(value)
            raise ValueError("Project edit assets cannot contain executable objects")

        document = {"format": "lumina-editor-checkpoint", "version": 2, "binding": binding,
                    "checkpoint": encode(checkpoint), "arrays": descriptors}
        raw = json.dumps(document, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
        if len(raw) > _MANIFEST_BYTES:
            raise ValueError("Project edit metadata is too large")
        archive.writestr("manifest.json", raw)


def read_snapshot(source: bytes | BinaryIO, *, load_arrays: bool = True) -> dict[str, Any]:
    """Validate member sizes before allocating, then restore original array dtypes.

    Decoded allocation is checked against current available memory, not a fixed
    image-size or compression-ratio ceiling. Large uniform masks are legitimate.
    """
    stream = BytesIO(source) if isinstance(source, bytes) else source
    stream.seek(0)
    try:
        with ZipFile(stream, mode="r") as archive:
            members = archive.infolist()
            names = [member.filename for member in members]
            if len(names) > 16384 or len(set(names)) != len(names):
                raise ValueError("Project edit archive has duplicate or excessive members")
            if any(m.flag_bits & 1 or m.compress_type not in (ZIP_STORED, ZIP_DEFLATED) for m in members):
                raise ValueError("Unsupported project edit archive compression")
            info = archive.getinfo("manifest.json")
            if info.file_size > _MANIFEST_BYTES:
                raise ValueError("Project edit metadata is too large")
            with archive.open(info) as member:
                document = json.loads(member.read(_MANIFEST_BYTES + 1))
            if document["format"] != "lumina-editor-checkpoint" or document["version"] != 2:
                raise ValueError("Unsupported project edit asset")
            descriptors = document["arrays"]
            if not isinstance(descriptors, dict) or set(names) != {"manifest.json", *descriptors}:
                raise ValueError("Project edit archive contains unexpected members")
            allocation = 0
            for name, descriptor in descriptors.items():
                if not re.fullmatch(r"arrays/[0-9]+\.bin", name):
                    raise ValueError("Project edit archive member path is invalid")
                original = _numeric_dtype(descriptor["dtype"])
                storage = _numeric_dtype(descriptor["storage_dtype"])
                if original != storage and not (original.kind in "iu" and storage.kind in "iu" and storage.itemsize <= original.itemsize):
                    raise ValueError("Project edit array storage type is invalid")
                shape = descriptor["shape"]
                if not isinstance(shape, list) or len(shape) > 32 or any(type(n) is not int or n < 0 for n in shape):
                    raise ValueError("Project edit array shape is invalid")
                count = math.prod(shape)
                if count > np.iinfo(np.intp).max // original.itemsize:
                    raise ValueError("Project edit array shape is invalid")
                member_info = archive.getinfo(name)
                if member_info.file_size != count * storage.itemsize:
                    raise ValueError("Project edit array byte count does not match its shape")
                allocation += count * original.itemsize
            if load_arrays and allocation > psutil.virtual_memory().available:
                raise MemoryError("Project edit arrays exceed currently available memory")
            referenced: set[str] = set()

            def decode(value: Any, depth: int = 0) -> Any:
                if depth > 64:
                    raise ValueError("Project edit metadata is too deeply nested")
                if isinstance(value, list):
                    return [decode(v, depth + 1) for v in value]
                if not isinstance(value, dict):
                    return value
                kind = value.get(_TYPE)
                if kind in ("array", "binary"):
                    name = value["member"]
                    descriptor = descriptors[name]
                    if name in referenced:
                        raise ValueError("Project edit arrays must have independent members")
                    referenced.add(name)
                    if kind == "binary" and (descriptor["dtype"] != "|u1" or len(descriptor["shape"]) != 1):
                        raise ValueError("Project edit byte member is invalid")
                    if not load_arrays:
                        return None
                    dtype = _numeric_dtype(descriptor["dtype"])
                    storage = _numeric_dtype(descriptor["storage_dtype"])
                    output = np.empty(descriptor["shape"], dtype=dtype)
                    flat = output.reshape(-1)
                    chunk_elements = max(1, _CHUNK_BYTES // max(dtype.itemsize, storage.itemsize))
                    with archive.open(name) as member:
                        for start in range(0, flat.size, chunk_elements):
                            count = min(chunk_elements, flat.size - start)
                            raw = member.read(count * storage.itemsize)
                            if len(raw) != count * storage.itemsize:
                                raise ValueError("Project edit array is truncated")
                            values = np.frombuffer(raw, dtype=storage)
                            if dtype != storage and values.size:
                                bounds = np.iinfo(dtype)
                                if int(values.min()) < bounds.min or int(values.max()) > bounds.max:
                                    raise ValueError("Project edit array values exceed the original dtype")
                            flat[start:start + count] = values
                        if member.read(1):
                            raise ValueError("Project edit array contains trailing data")
                    if kind == "binary":
                        if output.nbytes > psutil.virtual_memory().available:
                            raise MemoryError("Project edit bytes exceed currently available memory")
                        return output.tobytes()
                    return output
                if kind == "dict":
                    return {decode(k, depth + 1): decode(v, depth + 1) for k, v in value["items"]}
                if kind in ("tuple", "set"):
                    items = [decode(v, depth + 1) for v in value["items"]]
                    return tuple(items) if kind == "tuple" else set(items)
                if kind == "float" and value["value"] in ("nan", "inf", "-inf"):
                    return float(value["value"])
                raise ValueError("Project edit assets contain an unsupported codec")

            checkpoint = decode(document["checkpoint"])
            if referenced != set(descriptors):
                raise ValueError("Project edit archive contains unreferenced arrays")
            if load_arrays:
                document["checkpoint"] = checkpoint
            return document
    except (BadZipFile, EOFError, zlib.error, UnicodeError, KeyError, TypeError, OverflowError, RecursionError) as exc:
        raise ValueError("Project edit asset is damaged or unsupported") from exc

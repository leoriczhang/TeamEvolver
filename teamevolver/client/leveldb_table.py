"""Bounded read-only LevelDB SSTable and raw Snappy decoders."""

import struct

from .doubao_journal import _masked_crc

_MAGIC = bytes.fromhex("57fb808b247547db")
_BLOCK_LIMIT = 8 * 1024 * 1024


def _varint(data, at, *, bits=32):
    result = 0
    for shift in range(0, bits, 7):
        byte = data[at]
        at += 1
        result |= (byte & 127) << shift
        if byte < 128 and result < 1 << bits:
            return result, at
    raise ValueError("Invalid LevelDB integer")


def _snappy(data):
    size, at = _varint(data, 0)
    if size > _BLOCK_LIMIT:
        raise ValueError("LevelDB block exceeds limit")
    output = bytearray()
    while at < len(data):
        tag, at = data[at], at + 1
        kind, count = tag & 3, tag >> 2
        if not kind:
            if count >= 60:
                end = at + count - 59
                if end > len(data):
                    raise ValueError("Truncated Snappy literal length")
                count, at = int.from_bytes(data[at:end], "little"), end
            count += 1
            if at + count > len(data) or len(output) + count > size:
                raise ValueError("Invalid Snappy literal")
            output.extend(data[at:at + count])
            at += count
            continue
        n = (1, 2, 4)[kind - 1]
        if at + n > len(data):
            raise ValueError("Truncated Snappy copy")
        offset = int.from_bytes(data[at:at + n], "little")
        at += n
        if kind == 1:
            count, offset = 4 + (count & 7), offset + ((tag & 224) << 3)
        else:
            count += 1
        if not 0 < offset <= len(output) or len(output) + count > size:
            raise ValueError("Invalid Snappy copy")
        pattern = output[-offset:][:count]
        output.extend((pattern * ((count + len(pattern) - 1) // len(pattern)))[:count])
    if len(output) != size:
        raise ValueError("Truncated Snappy block")
    return bytes(output)


def _block(table, handle):
    start, at = _varint(handle, 0, bits=64)
    length, _ = _varint(handle, at, bits=64)
    end = start + length
    if not 0 < length <= _BLOCK_LIMIT or end + 5 > len(table) - 48:
        raise ValueError("Invalid LevelDB block handle")
    body = table[start:end]
    kind, checksum = struct.unpack_from("<BI", table, end)
    # LevelDB table blocks put the type after, not before, the compressed data.
    if _masked_crc(body[0], body[1:] + bytes([kind])) != checksum:
        raise ValueError("Invalid LevelDB block checksum")
    if kind == 0:
        return body
    if kind == 1:
        return _snappy(body)
    raise ValueError("Unsupported LevelDB compression")


def _entries(block):
    count, = struct.unpack_from("<I", block, len(block) - 4)
    end = len(block) - 4 * (count + 1)
    if count < 1 or end < 0 or struct.unpack_from("<I", block, end)[0] != 0:
        raise ValueError("Invalid LevelDB index restarts")
    data = memoryview(block)[:end]
    key = b""
    at = 0
    while at < end:
        shared, at = _varint(data, at)
        delta_size, at = _varint(data, at)
        value_size, at = _varint(data, at)
        if shared > len(key):
            raise ValueError("Invalid LevelDB shared key")
        boundary = at + delta_size
        stop = boundary + value_size
        if stop > end:
            raise ValueError("Truncated LevelDB entry")
        delta, value = data[at:boundary], data[boundary:stop]
        at = stop
        key = key[:shared] + bytes(delta)
        yield key, value


def values(table, accepts):
    """Read matching value records only. A damaged block never supplies evidence."""
    if len(table) < 48 or not table.endswith(_MAGIC):
        return
    footer = table[-48:-8]
    try:
        _, at = _varint(footer, 0, bits=64)
        _, at = _varint(footer, at, bits=64)
        index = list(_entries(_block(table, footer[at:])))
    except (ValueError, IndexError, struct.error):
        return
    for _, handle in index:
        try:
            block = _block(table, handle)
            for key, value in _entries(block):
                if len(key) >= 8 and key[-8] == 1 and accepts(key[:-8]):
                    yield key[:-8], value
        except (ValueError, IndexError, struct.error):
            continue

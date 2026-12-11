#!/usr/bin/env python3
"""Audit deployable meshopt fallback sidecars for one local GLB."""

import argparse
import json
import re
import stat
import struct
import sys
from pathlib import Path
from urllib.parse import unquote

NAMES = {"EXT_meshopt_compression", "KHR_meshopt_compression"}
MAX_JSON = 16 * 1024 * 1024


class Invalid(ValueError):
    pass


def need(ok, message):
    if not ok:
        raise Invalid(message)


def obj(value, context):
    need(type(value) is dict, f"{context} must be an object")
    return value


def items(value, context):
    need(type(value) is list, f"{context} must be an array")
    return value


def nat(value, context, minimum=0):
    need(type(value) is int and value >= minimum, f"{context} must be an integer >= {minimum}")
    return value


def pairs(values):
    out = {}
    for k, v in values:
        need(k not in out, f"duplicate JSON key: {k!r}")
        out[k] = v
    return out


def bad_constant(value):
    raise Invalid(f"invalid JSON constant {value}")


def glb(path):
    with path.open("rb") as stream:
        size = stream.seek(0, 2)
        stream.seek(0)
        head = stream.read(20)
        need(len(head) == 20, "truncated GLB header")
        magic, ver, total, jlen, jtag = struct.unpack("<4sIII4s", head)
        need(magic == b"glTF" and ver == 2 and total == size, "invalid GLB 2 header/size")
        need(jtag == b"JSON" and 0 < jlen <= MAX_JSON and jlen % 4 == 0
             and 28 + jlen <= size, "expected bounded aligned JSON then BIN")
        doc = json.loads(stream.read(jlen).decode("utf-8"), object_pairs_hook=pairs,
                         parse_constant=bad_constant)
        blen, btag = struct.unpack("<I4s", stream.read(8))
        need(btag == b"BIN\x00" and blen % 4 == 0 and 28 + jlen + blen == size,
             "expected exactly one aligned BIN chunk")
        return obj(doc, "GLB JSON"), size, blen


def names(doc, key):
    seq = items(doc.get(key, []), key)
    need(all(type(x) is str for x in seq) and len(set(seq)) == len(seq),
         f"{key} must contain unique string names")
    return set(seq)


def exts(item, where):
    return obj(item.get("extensions", {}), where + ".extensions")


def local_name(uri, where):
    need(type(uri) is str and len(uri) <= 768
         and re.search(r"%(?![0-9A-Fa-f]{2})", uri) is None,
         f"{where}: invalid fallback URI")
    name = unquote(uri, encoding="utf-8", errors="strict")
    need(len(name) <= 240 and re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_. -]*\.bin", name, re.I)
         and re.fullmatch(r"CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9]", name.split(".")[0], re.I) is None,
         f"{where}: fallback URI must be a simple sibling .bin filename")
    return name


def span(item, lengths, where):
    b = nat(item.get("buffer"), where + ".buffer")
    a = nat(item.get("byteOffset", 0), where + ".byteOffset")
    n = nat(item.get("byteLength"), where + ".byteLength", 1)
    need(b < len(lengths) and a + n <= lengths[b], f"{where}: range outside declared buffer")
    return b, a, a + n


def union(ranges):
    end = total = 0
    for a, b in sorted(ranges):
        if b > end:
            total += b - max(a, end)
            end = b
    return total


def inspect(path):
    doc, size, bin_size = glb(path)
    meta = obj(doc.get("asset"), "asset")
    need(meta.get("version") == meta.get("minVersion", "2.0") == "2.0", "expected glTF 2.0")
    used, required = names(doc, "extensionsUsed"), names(doc, "extensionsRequired")
    need(required <= used, "required extensions must also be declared used")
    need(len(used & NAMES) == 1, "expected exactly one declared meshopt extension")
    ext = next(iter(used & NAMES))
    for image in items(doc.get("images", []), "images"):
        need("uri" not in obj(image, "image"), "images with URIs are outside this bundle profile")
    buffers = items(doc.get("buffers"), "buffers")
    need(bool(buffers), "embedded buffer 0 is missing")
    lengths, uris, marked = [], [], set()
    for i, entry in enumerate(buffers):
        where = f"buffers[{i}]"
        entry = obj(entry, where)
        lengths.append(nat(entry.get("byteLength"), where + ".byteLength", 1))
        need(i != 0 or "uri" not in entry, "buffer 0 must be embedded")
        uri = local_name(entry["uri"], where) if "uri" in entry else None
        uris.append(uri)
        bext = exts(entry, where)
        need(not (bext.keys() & NAMES) - {ext}, f"{where}: mixed/undeclared meshopt marker")
        if ext in bext:
            mark = obj(bext[ext], where + ".meshopt").get("fallback", False)
            need(type(mark) is bool, f"{where}: fallback marker must be boolean")
            if mark:
                marked.add(i)
    need(0 <= bin_size - lengths[0] <= 3, "BIN size disagrees with buffer 0")
    need(0 not in marked, "compressed BIN cannot also be marked as fallback")

    compressed, fallback, parents = [], [], {}
    for i, view in enumerate(items(doc.get("bufferViews"), "bufferViews")):
        where = f"bufferViews[{i}]"
        view = obj(view, where)
        buf, start, end = span(view, lengths, where)
        vext = exts(view, where)
        need(not (vext.keys() & NAMES) - {ext}, f"{where}: mixed/undeclared meshopt extension")
        if ext not in vext:
            need(buf == 0, f"{where}: ordinary view uses an external/placeholder buffer")
            continue
        data = obj(vext[ext], where + ".meshopt")
        cb, ca, cz = span(data, lengths, where + ".meshopt")
        need(cb == 0, f"{where}: meshopt source is not in embedded BIN")
        count = nat(data.get("count"), where + ".count", 1)
        stride = nat(data.get("byteStride"), where + ".byteStride", 1)
        need(count * stride == end - start, f"{where}: fallback length differs from count * stride")
        need(data.get("mode") in ("ATTRIBUTES", "TRIANGLES", "INDICES"), f"{where}: unsupported mode")
        compressed.append((ca, cz))
        if buf == 0:
            fallback.append((start, end))
        else:
            parents.setdefault(buf, []).append((start, end))

    need(bool(compressed), "no meshopt-compressed views")
    need(set(parents) == set(range(1, len(buffers))), "unclassified non-BIN buffer")
    grouped, logical = {}, 0
    for b, spans in parents.items():
        name = uris[b]
        if name is None:
            need(ext in required, f"buffer {b}: URI-free placeholder requires meshopt")
            logical += union(spans)
        else:
            e = grouped.setdefault(name, {"declared_bytes": 0, "spans": [], "indices": []})
            e["declared_bytes"] = max(e["declared_bytes"], lengths[b])
            e["spans"].extend(spans)
            e["indices"].append(b)

    result = []
    for name, line in sorted(grouped.items()):
        need(name != path.name, "fallback URI must not name the GLB itself")
        actual = None
        try:
            st = path.with_name(name).lstat()
        except FileNotFoundError:
            state = "missing"
        else:
            need(stat.S_ISREG(st.st_mode), f"{name}: fallback sidecar is not a regular file")
            actual = st.st_size
            state = "short" if actual < line["declared_bytes"] else "present"
        result.append({"path": name, "buffer_indices": sorted(line["indices"]),
                       "referenced_bytes": union(line["spans"]),
                       "declared_bytes": line["declared_bytes"],
                       "actual_file_bytes": actual, "status": state})
    issues = [f"{row['path']}: {row['status']} sidecar" for row in result
              if row["status"] != "present"]
    is_required = ext in required
    if is_required:
        issues.insert(0, f"{ext} is declared required")
    present = sum(row["actual_file_bytes"] or 0 for row in result)
    return {"meshopt": ext, "meshopt_required": is_required, "glb_bytes": size,
            "embedded_compressed_view_bytes": union(compressed),
            "embedded_fallback_view_bytes": union(fallback),
            "logical_placeholder_view_bytes": logical, "fallback_sidecars": result,
            "sidecar_file_bytes_present": present, "glb_plus_present_sidecar_bytes": size + present,
            "core_fallback_profile_ready": not issues, "core_fallback_blockers": issues}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("glb", type=Path)
    parser.add_argument("--profile", choices=("dual", "meshopt"), default="dual",
                        help="dual requires a complete core fallback; meshopt only audits structure")
    args = parser.parse_args(argv)
    try:
        result = inspect(args.glb)
    except (OSError, ValueError, RecursionError, struct.error) as exc:
        print(f"Invalid or unsupported bundle: {exc}", file=sys.stderr)
        return 2
    result["profile"] = args.profile
    result["policy_pass"] = args.profile == "meshopt" or result["core_fallback_profile_ready"]
    print(json.dumps(result, indent=2))
    return int(not result["policy_pass"])


if __name__ == "__main__":
    raise SystemExit(main())

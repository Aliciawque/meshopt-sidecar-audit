# Meshopt Sidecar Audit

Check whether your staged GLB bundle still includes the external uncompressed
fallback that it declares. A GLB exported for Meshopt-capable clients may work
without an optional fallback, while clients without the decoder need that
fallback. This check distinguishes those packaging policies and measures real
sibling file sizes, not just lengths declared inside the GLB.

Python 3.10+, standard library only. It never opens or modifies sidecar contents
and does not make network requests.

```sh
python3 meshopt_sidecar_audit.py examples/ext-optional.glb
python3 meshopt_sidecar_audit.py examples/ext-required.glb --profile meshopt
python3 meshopt_sidecar_audit.py examples/ext-required.glb
python3 -m unittest discover -s tests -v
```

The first two commands pass their selected policies; the third exits 1 because
the extension is required, not because a sidecar is missing. The examples
are actual gltfpack v1.2 outputs made from the included original triangle
(commit `9d9890c73011d75920af614485296d1e03e95448`). Reproduce each with
`-c` (required) or `-cf` (optional), and `-ce ext` or `-ce khr`:

```sh
gltfpack -i examples/triangle.obj -o examples/ext-optional.glb -cf -ce ext
gltfpack -i examples/triangle.obj -o examples/ext-required.glb -c -ce ext
gltfpack -i examples/triangle.obj -o examples/khr-optional.glb -cf -ce khr
gltfpack -i examples/triangle.obj -o examples/khr-required.glb -c -ce khr
```

Each optional GLB references 42 fallback bytes in a real 44-byte file; each
required GLB has 42 bytes of logical fallback ranges and no sidecar. Test your
actual staged release folder, not a build folder that may contain extra files:

```sh
gltfpack -i source.gltf -o staging/mesh.glb -cf -ce ext
python3 meshopt_sidecar_audit.py staging/mesh.glb
```

## Policies and reported bytes

- `dual` (default): the meshopt extension is not declared required and every
  fallback sidecar is a regular file large enough for its declared buffer.
- `meshopt`: requires only the scoped GLB metadata and ranges. A missing or
  short optional fallback is still reported, but does not fail this policy.
  This policy does not decode the compressed data or prove that any client loads it.
- Each reported sidecar gives the file's status, actual size if present,
  largest declared length, and union of referenced ranges. Same decoded filename
  is counted once. Extra bytes remain included in the local staged file total.
- URI-free non-BIN placeholders are counted as logical view ranges, not missing
  or shipped files. An embedded uncompressed fallback is already part of the
  GLB, not an extra sidecar. The reported disk sum is the GLB plus the observed
  sidecars, not what a particular client transfers or allocates.

Exit 0: chosen policy passes. Exit 1: valid report, chosen policy fails.
Exit 2: malformed or unsupported metadata/URI, or unable to inspect an input.
No partial JSON report on an input error.

## Scope

One local GLB 2.0, one mandatory embedded BIN chunk, and one of EXT or KHR
meshopt (not mixed). Meshopt sources and ordinary views must reference BIN.
External fallbacks must be direct, percent-decodable sibling ASCII .bin
filenames, never nested paths, URLs, query strings, data URIs or symlinks.
External images and unused non-BIN buffers are outside scope; unrelated
files in the staging folder are not counted. Supported bundle checks are not
general glTF validation, content hashing, shader/browser testing, CDN
verification, other required extension support or compression advice.

This complements single-file GLB footprint inspectors: a local fallback file
may separately ship, be truncated, or be absent, which the GLB alone cannot tell you.

References: [gltfpack v1.2 source](https://github.com/zeux/meshoptimizer/blob/v1.2/gltf/gltfpack.cpp),
[Khronos EXT fallback rules](https://github.com/KhronosGroup/glTF/tree/main/extensions/2.0/Vendor/EXT_meshopt_compression#fallback-buffers),
[Khronos KHR fallback rules](https://github.com/KhronosGroup/glTF/tree/main/extensions/2.0/Khronos/KHR_meshopt_compression#fallback-buffers).

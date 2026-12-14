### Enhancements

* Support building for the `wasi-wasm32` subdir: set `SHLIB_EXT` from the host subdir, don't fail on platforms without default compilers, and skip the overlinking check for platforms it has no binary format for.

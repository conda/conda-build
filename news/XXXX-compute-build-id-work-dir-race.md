### Bug fixes

* Fix `FileNotFoundError` in `Config.compute_build_id` when several conda-build processes sharing a build root start at the same time and another process moves the shared `work` directory away first. (#XXXX)

### Other

* Create the `Config` of `conda skeleton` with `get_or_merge_config`, like `conda build`, `conda render` and `conda debug`, so its tests use the isolated build root of the test fixtures. (#XXXX)

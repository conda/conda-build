### Enhancements

* <news item>

### Bug fixes

* Disallow soft links only while conda-build creates its build, host and test environments. Importing `conda_build` no longer sets `CONDA_ALLOW_SOFTLINKS=false`, which overrode `allow_softlinks` from condarc in every conda command because conda imports conda-build when it loads plugins. (conda/conda#17103)

### Deprecations

* <news item>

### Docs

* <news item>

### Other

* <news item>

### Enhancements

* Add `Config.variants_for(keys)` and `Config.input_variants_for(keys)`, which return one variant per combination of the requested keys without building the full variant matrix. Rendering no longer expands variant keys that the recipe does not use. (#6332)

### Bug fixes

* Do not combine values from different variants when an explicit list of variants is passed. (#6332)
* Match whole versions when filtering variants, so that selecting `3.10` no longer also selects `3.1`. (#6332)
* Match package names literally when applying variant pins, so that a `.` in a name no longer matches any character. (#6332)

### Deprecations

* <news item>

### Docs

* <news item>

### Other

* <news item>

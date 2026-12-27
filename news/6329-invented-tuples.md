### Bug fixes

* Fix a bug that caused conda-build to render extra variants. For example, requesting only Python 3.11 with NumPy 1.26 and Python 3.12 with NumPy 2 could produce all four combinations.

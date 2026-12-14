"""Library scanning, metadata, rule tags, safe file moves and the folder watcher.

Rules for everything in this package:
- Originals are opened ``rb`` only, through ``backend.sync.library``.
- Log messages carry ids, counts and error codes. Never file names, paths, dates or places.
"""

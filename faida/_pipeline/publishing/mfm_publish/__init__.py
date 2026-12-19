"""MFM secure multi-platform publishing layer.

Dry-run by default. Live publishing requires all of:
  pipeline.publishing.live = true
  pipeline.publish.dry_run = false
  _state/publishing.json live = true, dry_run = false
  explicit --confirm-live
and a DPAPI-protected token for each platform.
"""

__version__ = "1.0.0"

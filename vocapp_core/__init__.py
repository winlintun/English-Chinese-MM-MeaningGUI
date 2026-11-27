"""Core non-UI modules for VocApp.

Split out from vocapp.py so text normalization, database management,
online/offline dictionary lookups, theming, and exporters can be maintained
and tested independently while vocapp.py remains the runnable entry point
and public compatibility facade.
"""

"""The package version. The one place it is written down.

``pyproject.toml`` reads it at build time, ``sightradar.__version__`` re-exports
it, and the client sends it in the ``User-Agent`` header.
"""

__version__ = "1.2.0"

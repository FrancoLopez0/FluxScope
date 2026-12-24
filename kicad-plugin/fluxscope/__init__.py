"""KiCad action plugin entry point."""
from .plugin import FluxScopeAction

FluxScopeAction().register()

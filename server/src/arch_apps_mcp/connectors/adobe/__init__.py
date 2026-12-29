"""Illustrator, InDesign and Photoshop: three small connectors on one shared base."""
from .illustrator import IllustratorConnector
from .indesign import InDesignConnector
from .photoshop import PhotoshopConnector

__all__ = ["IllustratorConnector", "InDesignConnector", "PhotoshopConnector"]

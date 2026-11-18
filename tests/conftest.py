"""Shared test settings: the tests never open the blue glow window (glow.py) for real."""
import os

os.environ["ARCH_APPS_GLOW"] = "false"

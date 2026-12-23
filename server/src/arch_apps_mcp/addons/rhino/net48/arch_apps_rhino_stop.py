# -*- coding: utf-8 -*-
"""Run by the ArchAppsOff command: disconnects Claude from this Rhino."""
import scriptcontext as sc

bridge = sc.sticky.get("arch_apps_bridge")
if bridge:
    bridge.stop()
sc.sticky["arch_apps_bridge"] = None
print("Claude is disconnected from this Rhino. Type ArchApps to connect again.")

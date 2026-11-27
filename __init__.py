def classFactory(iface):
    from .plugin import RoadPlugin
    return RoadPlugin(iface)

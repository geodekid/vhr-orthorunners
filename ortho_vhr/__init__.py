def classFactory(iface):
    from .plugin import OrthoPlugin
    return OrthoPlugin(iface)

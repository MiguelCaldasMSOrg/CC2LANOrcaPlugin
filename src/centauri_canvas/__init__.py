import orca

from .page import ConnectionPage

# paho-mqtt opens a loopback socket pair for its own wake-ups. Declaring that host here means OrcaSlicer
# asks once at activation instead of denying the plugin's first connection on a worker thread. The
# printer's own address cannot be declared in advance. Set this to [] to declare no network access.
_DECLARED_NETWORK = ["http://127.0.0.1"]


@orca.plugin
class CentauriCanvas(orca.base):
    def register_capabilities(self):
        orca.request_permissions(threading=True, network=_DECLARED_NETWORK)
        orca.register_capability(ConnectionPage)

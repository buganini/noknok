from .base import Discovery
from .ble import Ble
from .coap import Coap
from .dnssd import DnsSd
from .ssdp import Ssdp
from .wsd import WsDiscovery

ALL = [DnsSd, WsDiscovery, Ssdp, Coap, Ble]

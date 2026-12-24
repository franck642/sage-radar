from radar.connectors.adzuna import AdzunaConnector
from radar.connectors.base import BaseConnector, ConnectorError
from radar.connectors.france_travail import FranceTravailConnector
from radar.connectors.google_cse import GoogleCseConnector
from radar.connectors.imap_alerts import ImapAlertsConnector
from radar.connectors.rss import RssConnector
from radar.connectors.serper import SerperConnector

# nom de connecteur -> classe (la clé « connector » d'une source, sinon son nom)
REGISTRY: dict[str, type[BaseConnector]] = {
    "gmail_alerts": ImapAlertsConnector,
    "france_travail": FranceTravailConnector,
    "adzuna": AdzunaConnector,
    "google_cse": GoogleCseConnector,
    "serper": SerperConnector,
    "rss": RssConnector,
}

__all__ = ["REGISTRY", "BaseConnector", "ConnectorError"]

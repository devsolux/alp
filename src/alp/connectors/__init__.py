"""Connectors: outside services ALP syncs into the KnowledgeStore and gives agents
tools for (see :mod:`alp.connectors.agent_tools`)."""

from alp.connectors._stubs import (
    Attachment,
    BaseConnector,
    Document,
    SyncStatus,
)
from alp.connectors.store import KnowledgeStore

__all__ = ["Attachment", "BaseConnector", "Document", "KnowledgeStore", "SyncStatus"]

# Auto-register built-in connectors
import alp.connectors.obsidian  # noqa: F401

try:
    import alp.connectors.gmail  # noqa: F401
except ImportError:
    pass

try:
    import alp.connectors.gmail_imap  # noqa: F401
except ImportError:
    pass

try:
    import alp.connectors.gdrive  # noqa: F401
except ImportError:
    pass  # httpx may not be installed

try:
    import alp.connectors.notion  # noqa: F401
except ImportError:
    pass

try:
    import alp.connectors.granola  # noqa: F401
except ImportError:
    pass

try:
    import alp.connectors.gcontacts  # noqa: F401
except ImportError:
    pass

try:
    import alp.connectors.imessage  # noqa: F401
except ImportError:
    pass

try:
    import alp.connectors.apple_notes  # noqa: F401
except ImportError:
    pass

try:
    import alp.connectors.apple_music  # noqa: F401
except ImportError:
    pass

try:
    import alp.connectors.apple_contacts  # noqa: F401
except ImportError:
    pass

try:
    import alp.connectors.apple_calendar  # noqa: F401
except ImportError:
    pass

try:
    import alp.connectors.slack_connector  # noqa: F401
except ImportError:
    pass

try:
    import alp.connectors.outlook  # noqa: F401
except ImportError:
    pass

try:
    import alp.connectors.imap  # noqa: F401
except ImportError:
    pass

try:
    import alp.connectors.gcalendar  # noqa: F401
except ImportError:
    pass

try:
    import alp.connectors.dropbox  # noqa: F401
except ImportError:
    pass  # httpx may not be installed

try:
    import alp.connectors.whatsapp  # noqa: F401
except ImportError:
    pass

try:
    import alp.connectors.oura  # noqa: F401
except ImportError:
    pass

try:
    import alp.connectors.apple_health  # noqa: F401
except ImportError:
    pass

try:
    import alp.connectors.strava  # noqa: F401
except ImportError:
    pass

try:
    import alp.connectors.spotify  # noqa: F401
except ImportError:
    pass

try:
    import alp.connectors.google_tasks  # noqa: F401
except ImportError:
    pass

try:
    import alp.connectors.weather  # noqa: F401
except ImportError:
    pass

try:
    import alp.connectors.github_notifications  # noqa: F401
except ImportError:
    pass

try:
    import alp.connectors.hackernews  # noqa: F401
except ImportError:
    pass

try:
    import alp.connectors.news_rss  # noqa: F401
except ImportError:
    pass

try:
    import alp.connectors.gchat  # noqa: F401
except ImportError:
    pass

try:
    import alp.connectors.gdocs  # noqa: F401
except ImportError:
    pass

try:
    import alp.connectors.gsheets  # noqa: F401
except ImportError:
    pass

try:
    import alp.connectors.gslides  # noqa: F401
except ImportError:
    pass

try:
    import alp.connectors.apple_reminders  # noqa: F401
except ImportError:
    pass

try:
    import alp.connectors.apple_mail  # noqa: F401
except ImportError:
    pass

try:
    import alp.connectors.icloud_drive  # noqa: F401
except ImportError:
    pass

from dataclasses import dataclass
from typing import Optional


@dataclass
class Participant:
    """
    Unified representation of a user/channel discovered in exports.
    Many fields are optional because Telegram export does not always provide them.
    """
    username: Optional[str] = None          # '@username'
    full_name: Optional[str] = None         # Display name in chat
    bio: Optional[str] = None               # Bio/About if available (usually not in exports)
    registration_date: Optional[str] = None # String for Excel (e.g. ISO date)
    has_channel: Optional[bool] = None      # If we can infer a personal channel

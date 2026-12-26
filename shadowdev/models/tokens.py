from dataclasses import dataclass, field


@dataclass(frozen=True)
class Tokens:
    """A developer's OAuth grant, at Atlassian or another platform (clients/oauth.py)."""
    access_token: str = field(repr=False)  # valid for about an hour
    refresh_token: str = field(repr=False)  # rotating: each refresh returns a new one, and the old one stops working
    expires_at: float

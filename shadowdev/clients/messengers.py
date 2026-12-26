"""The client of a chat that is read and written as the developer, by the host of their account: Slack, Mattermost or
Teams. All have Slack's methods and answer in its shapes: a message is {ts, user, text, thread_ts, latest_reply,
reactions: [{name, users}]}, its text mentions people as <@member>, and what is posted is in Slack's markup."""
from ..models import messenger as chats
from ..models.user import SlackAccount
from .mattermost import Mattermost
from .rest import HTTPError
from .slack import Slack
from .teams import Teams


def messenger(account: SlackAccount) -> Slack | Mattermost | Teams:
    """The developer's chat. A token is only ever sent to a host this server still knows."""
    if account.host == chats.SLACK:
        return Slack(account.token)
    if account.host == chats.TEAMS:
        return Teams(account.token)
    if account.host not in chats.HOSTS:
        raise HTTPError(f"{account.host} is not a chat of this server (CHAT_HOSTS)", 400)
    return Mattermost(account.token, account.host)

"""Whose ShadowDev this is. It has one user; a database from when it served a team can hold several people, and then the
page first asks which of them is here, and what becomes of the others. Nothing is decided, or deleted, by itself."""
from ..models.user import User
from ..repositories.users import UserRepository
from .accounts import AccountService, form_id
from .errors import UserError
from .run_queue import RunQueue

CHOICES = {
    "mine": "That is me too: move their accounts, projects and runs to mine",
    "keep": "Someone else: keep what is theirs, but run nothing for them",
    "delete": "Someone else: delete their accounts and runs",
}


class PeopleService:
    def __init__(self, users: UserRepository, accounts: AccountService, queue: RunQueue):
        self.users, self.accounts, self.queue = users, accounts, queue

    def undecided(self) -> list[User]:
        """The people to choose from; none when it is known whose this is."""
        return self.users.all() if self.users.owner_unknown() else []

    def decide(self, me: str, others: dict[str, str]) -> int:
        """`me`: the ID of who is here. `others`: ID -> what becomes of each other one (CHOICES). Returns `me`."""
        people = {u.id: u for u in self.undecided()}
        mine = form_id(me)
        chosen = {uid: others.get(str(uid), "") for uid in people if uid != mine}
        if mine not in people or not all(c in CHOICES for c in chosen.values()):
            raise UserError("Say which one you are, and what to do with each of the others.")
        if any(self.queue.load()):
            raise UserError("Runs are in progress or queued: wait until they are done, or stop them, then choose.")
        for uid, choice in chosen.items():
            if choice == "mine":
                self.users.merge(mine, uid)
            elif choice == "keep":
                self.users.set_paused(uid, True)
            else:
                self.accounts.delete_account(people[uid])
        self.users.set_owner(mine)
        self.users.record(mine, "Chose whose ShadowDev this is")
        return mine

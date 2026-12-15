"""Compatibility for extensions using the old trace category names."""
from app.modules.query.chat.service import specialist


class Supervisor:
    route = staticmethod(specialist)

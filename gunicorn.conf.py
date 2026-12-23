import re

from gunicorn.glogging import Logger

LINK_TOKEN = re.compile(r"(/(?:buchung|warteliste(?:/bestaetigen)?)/)(?!bestaetigen/)[^/\s?\"]+")


def redact(value):
    return LINK_TOKEN.sub(r"\1[redacted]", value) if isinstance(value, str) else value


class RedactingLogger(Logger):
    def atoms(self, *args, **kwargs):
        return {key: redact(value) for key, value in super().atoms(*args, **kwargs).items()}


logger_class = RedactingLogger

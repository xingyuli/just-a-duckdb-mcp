"""Opaque baseline issued by one service process for a Nacos config record."""

import json
from dataclasses import asdict, dataclass

from cryptography.fernet import Fernet, InvalidToken

from .client import NacosError


@dataclass(frozen=True)
class Baseline:
    connection_id: str
    endpoint: str
    endpoint_revision: str
    selection_id: str
    namespace_id: str
    group: str
    data_id: str
    record_id: str
    content_digest: str


class BaselineCodec:
    """Authenticate baseline bindings without retaining config bodies or per-read state."""

    def __init__(self):
        self._cipher = Fernet(Fernet.generate_key())

    def issue(self, baseline: Baseline) -> str:
        return self._cipher.encrypt(json.dumps(asdict(baseline)).encode()).decode("ascii")

    def resolve(self, token: str) -> Baseline:
        try:
            return Baseline(**json.loads(self._cipher.decrypt(token)))
        except InvalidToken:
            raise NacosError("Invalid Nacos baseline. Read the config again.") from None

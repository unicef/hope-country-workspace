import hashlib
import json
from typing import Any

from django.core.serializers.json import DjangoJSONEncoder


def stable_json(value: Any) -> str:
    return json.dumps(value, cls=DjangoJSONEncoder, sort_keys=True, allow_nan=False, separators=(",", ":"))


def json_checksum(value: Any) -> str:
    return hashlib.sha256(stable_json(value).encode()).hexdigest()

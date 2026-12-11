import re
from collections.abc import Callable

import pytest
import requests
import responses
from constance.test import override_config

from country_workspace.contrib.aurora.client import AuroraClient
from country_workspace.exceptions import RemoteError


@pytest.mark.parametrize(
    ("error_case", "status_code", "body", "expected_error"),
    [
        ("status", 404, {"results": []}, lambda url: f"404 Client Error: Not Found for url: {url}"),
        ("status", 403, {"results": []}, lambda url: f"403 Client Error: Forbidden for url: {url}"),
        (
            "request_exception",
            None,
            requests.RequestException("Connection error"),
            lambda url: f"Remote Error fetching {url}:",
        ),
        ("json_decode", 200, "invalid json", lambda url: f"Wrong JSON response fetching {url}"),
    ],
)
@pytest.mark.parametrize("fetch", [lambda c, p: list(c.get(p)), lambda c, p: c.retrieve(p)], ids=["get", "retrieve"])
@override_config(AURORA_API_URL="https://hope-dummy.org/api/rest", AURORA_API_TOKEN="dummy_token")
def test_client_exceptions(
    mocked_responses: responses.RequestsMock,
    fetch: Callable[[AuroraClient, str], object],
    error_case: str,
    status_code: int,
    body: dict | str,
    expected_error: Callable[[str], str],
) -> None:
    client = AuroraClient()
    path = "dummy_path"
    url = client._get_url(path)

    mapping = {
        "request_exception": lambda: {"body": body},
        "json_decode": lambda: {"body": body, "status": status_code},
        "status": lambda: {"json": body, "status": status_code},
    }
    mocked_responses.add(responses.GET, url, **mapping[error_case]())

    expected_message = expected_error(url)
    with pytest.raises(RemoteError, match=re.escape(expected_message)):
        fetch(client, path)


@override_config(AURORA_API_URL="https://hope-dummy.org/api/rest", AURORA_API_TOKEN="dummy_token")
def test_retrieve_returns_single_object(mocked_responses: responses.RequestsMock) -> None:
    client = AuroraClient()
    mocked_responses.add(responses.GET, client._get_url("registration/29"), json={"id": 29, "encrypt_data": False})

    assert client.retrieve("registration/29") == {"id": 29, "encrypt_data": False}


@override_config(AURORA_API_URL="https://hope-dummy.org/api/rest", AURORA_API_TOKEN="dummy_token")
def test_retrieve_rejects_non_object(mocked_responses: responses.RequestsMock) -> None:
    client = AuroraClient()
    url = client._get_url("registration/29")
    mocked_responses.add(responses.GET, url, json=[1, 2])

    with pytest.raises(RemoteError, match=re.escape(f"Wrong JSON response fetching {url}")):
        client.retrieve("registration/29")

from unittest.mock import Mock

import pytest
from pytest_mock import MockerFixture

from country_workspace.contrib.hope.client import HopeClient


@pytest.fixture
def hope_client(mocker: MockerFixture) -> HopeClient:
    return mocker.Mock(spec=HopeClient)


@pytest.fixture(params=[True, False])
def delta_sync(request: pytest.FixtureRequest) -> bool:
    return request.param


@pytest.fixture
def out(mocker: MockerFixture) -> Mock:
    return mocker.Mock()

from unittest.mock import Mock
from urllib.request import ProxyHandler

import pytest

from teamevolver.client import http as http_module
from teamevolver.client.http import API, ProbeError, require_ready


@pytest.mark.parametrize(("body", "accept"), [
    ({"ready": True, "role": "api"}, True),
    ({"ready": True, "role": "all"}, True),
    ({"ready": True, "role": "worker"}, False),
    ({"ready": False, "role": "all"}, False),
    ({"ready": True}, False),
    ({"ready": True, "role": ["api"]}, False),
])
def test_readiness_requires_a_ready_role_that_serves_the_api(monkeypatch, body, accept):
    request = Mock(return_value=(200, {}, body))
    monkeypatch.setattr(API, "request", request)
    target = "http://127.0.0.1:52127"
    if accept:
        require_ready(target, "pilot")
    else:
        with pytest.raises(ProbeError, match="not a ready TE API") as error:
            require_ready(target, "pilot")
        assert error.value.code == "TE_NOT_READY"
    request.assert_called_once_with("GET", "/readyz")


def test_literal_ip_bypasses_system_proxy_but_domain_keeps_default(monkeypatch):
    captured = {}

    def capture(*handlers):
        captured["handlers"] = handlers
        return Mock()

    monkeypatch.setattr(http_module, "build_opener", capture)
    API("http://115.190.184.69:52127", "pilot")
    proxy_handlers = [h for h in captured["handlers"] if isinstance(h, ProxyHandler)]
    assert len(proxy_handlers) == 1 and proxy_handlers[0].proxies == {}

    API("https://te.example.com", "pilot")
    assert not [h for h in captured["handlers"] if isinstance(h, ProxyHandler)]

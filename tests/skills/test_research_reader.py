import pytest

from team_skills.evolution import research_reader as reader


@pytest.mark.parametrize("link", [
    "http://example.com:443", "file:///secret", "ftp://example.com", "https://a:b@example.com/foo",
    "https://example.com:9443", "https://example.com:443@evil.com", "https://localhost", "https://company.internal",
    "https://127.0.0.1", "https://[::1]", "https://2130706433", "https://example.com/%2e%2e/x",
    "https://example.com/%255c/x", "https://example.com/\nHost:secret", "https://example.com/secret/value",
    "https://example.com/v?token=secret", "https://example.com/a?X-Amz-Signature=password",
    "https://example.com/v?next=https%3A%2F%2Fexample.com", "https://example.com/v?%61uth=secret",
    "https://example.com/%61ccess_token=secret", "https://example.com./user%40example.com",
])
def test_ineligible_reference_has_no_display_or_network_url(link):
    assert reader.public_url(link) == ""


def test_normalize_external_reference():
    url = "https://WWW.YouTube.com:443/watch?v=abcDEF_34&t=30s&utm_source=mail#frag"
    assert reader.public_url(url) == "https://www.youtube.com/watch?v=abcDEF_34&t=30s"
    assert reader.public_url("https://example.com/@public/说明").endswith("/@public/%E8%AF%B4%E6%98%8E")
    assert reader.public_url("https://example.com/文档?lang=zh-CN").endswith("?lang=zh-CN")


def test_plain_http_survives_normalization_without_implicit_upgrade():
    assert reader.public_url("http://Example.org:80/demo?theme=light") == "http://example.org/demo?theme=light"
    assert reader.public_links("请看 https://site.org/a 和 http://example.org/demo。") == [
        "https://site.org/a", "http://example.org/demo",
    ]
    for url in ("http://user:pw@example.org", "http://localhost/", "http://example.org/?signature=abcd",
                "http://example.org/?key=abcd", "http://10.0.0.1", "http://example.org/?next=https://foo.org"):
        assert reader.public_url(url) == ""


def test_long_readable_article_slug_does_not_open_opaque_or_signed_paths():
    site = "https://example.org/blog/"
    url = site + "seven-practical-lessons-on-planning-and-testing-an-educational-video-from-start-to-finish"
    assert reader.public_url(url) == url
    assert not reader.public_url(url + "?signature=private")
    assert not reader.public_url(site + "A1" * 40)
    assert not reader.public_url(site + "x" * 72)

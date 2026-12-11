from missav.core.model_discovery import extract_model_profiles


def test_extract_model_profiles_filters_directory_links_and_external_hosts():
    html = """
    <a href="/models/">Models</a>
    <a href="/models/evelin-stone/">Evelin Stone</a>
    <a href="/models/aften-opal/">Aften Opal</a>
    <a href="/models/page/2/">Next</a>
    <a href="https://example.com/models/other/">Other</a>
    <a href="/videos/example/">Video</a>
    """
    profiles = extract_model_profiles(html, "https://1porn.tv/models/", "1porn")

    assert profiles == [
        ("https://1porn.tv/models/evelin-stone/", "Evelin Stone"),
        ("https://1porn.tv/models/aften-opal/", "Aften Opal"),
    ]


def test_extract_model_profiles_supports_neporn_and_deduplicates():
    html = """
    <a href="/models/aften-opal/">Aften Opal</a>
    <a href="https://neporn.com/models/aften-opal/?ref=directory">Aften Opal duplicate</a>
    <a href="http://neporn.com/models/insecure/">Insecure</a>
    <a href="https://1porn.tv/models/wrong-site/">Wrong site</a>
    """
    profiles = extract_model_profiles(html, "https://neporn.com/models/", "neporn")

    assert profiles == [("https://neporn.com/models/aften-opal/", "Aften Opal")]


def test_extract_model_profiles_supports_watchporn_directory():
    html = """
    <a href="/models/">Pornstars</a>
    <a href="/models/penny-barber/">Penny Barber</a>
    <a href="/models/cory-chase/">Cory Chase</a>
    <a href="https://example.com/models/outside/">External</a>
    """
    profiles = extract_model_profiles(html, "https://watchporn.to/models/", "watchporn")
    assert profiles == [
        ("https://watchporn.to/models/penny-barber/", "Penny Barber"),
        ("https://watchporn.to/models/cory-chase/", "Cory Chase"),
    ]

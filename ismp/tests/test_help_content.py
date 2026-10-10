from ismp.help_content import (
    get_department_faqs,
    get_info_content,
)


def test_info_content_returns_a_dictionary():
    assert isinstance(get_info_content(), dict)


def test_department_faqs_returns_a_dictionary():
    assert isinstance(get_department_faqs(), dict)


def test_unknown_info_key_returns_none():
    assert get_info_content("unknown") is None


def test_unknown_department_returns_none():
    assert get_department_faqs("Unknown Department") is None

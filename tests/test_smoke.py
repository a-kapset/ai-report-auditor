import auditor


def test_auditor_package_imports():
    """Пакет auditor импортируется."""
    assert auditor.__doc__

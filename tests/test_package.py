import orchestrator


def test_package_version() -> None:
    assert getattr(orchestrator, "__version__", None) == "0.1.0"

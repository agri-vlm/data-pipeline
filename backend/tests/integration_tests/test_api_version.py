from src.main import app


def test_every_endpoint_except_health_is_versioned():
    unversioned = {path for path in app.openapi()["paths"] if not path.startswith("/api/v1/")}

    assert unversioned == {"/health"}

from starlette.applications import Starlette
from starlette.testclient import TestClient

from sentient.gateway.app import Interface


def test_the_page_is_asked_for_anew_and_its_files_are_kept(tmp_path):
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<html></html>")
    (tmp_path / "sw.js").write_text("//")
    (tmp_path / "assets" / "index-A.js").write_text("//")
    app = Starlette()
    app.mount("/", Interface(directory=str(tmp_path), html=True))
    with TestClient(app) as http:
        assert http.get("/").headers["cache-control"] == "no-cache"
        assert http.get("/sw.js").headers["cache-control"] == "no-cache"
        assert "immutable" in http.get("/assets/index-A.js").headers["cache-control"]
        again = http.get("/", headers={"If-None-Match": http.get("/").headers["etag"]})
        assert again.status_code == 304 and again.headers["cache-control"] == "no-cache"

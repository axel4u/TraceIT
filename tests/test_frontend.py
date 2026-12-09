import re

from fastapi.testclient import TestClient

from app import create_app


def test_index_serves_the_built_frontend(tmp_path):
    with TestClient(create_app(database=tmp_path/"frontend.sqlite3")) as client:
        page = client.get("/")
        assert page.status_code == 200
        assert 'id="root"' in page.text
        assets = re.findall(r'(?:src|href)="(/frontend/assets/[^"]+)"', page.text)
        assert {asset.rsplit(".", 1)[-1] for asset in assets} == {"js","css"}
        for asset in assets:
            assert client.get(asset).is_success

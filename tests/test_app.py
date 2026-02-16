import io
import os
import pytest
from app import app

@pytest.fixture
def client(tmp_path):
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    app.config['UPLOAD_FOLDER'] = str(uploads)
    app.config['TESTING'] = True
    with app.test_client() as client:
        yield client


def test_index(client):
    rv = client.get('/')
    assert rv.status_code == 200
    assert b'Image-Holder' in rv.data


def test_upload_and_list(client):
    data = {
        'file': (io.BytesIO(b"fakeimage"), 'test.png'),
    }
    rv = client.post('/upload', data=data, content_type='multipart/form-data', follow_redirects=True)
    assert rv.status_code == 200
    assert b'Uploaded Images' in rv.data or b'test.png' in rv.data
    files = os.listdir(app.config['UPLOAD_FOLDER'])
    assert 'test.png' in files

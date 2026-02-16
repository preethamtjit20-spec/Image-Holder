import io
import os
import pytest
from app import app

@pytest.fixture
def client(tmp_path):
    uploads = tmp_path / "uploads"
    staging = tmp_path / "staging"
    uploads.mkdir()
    staging.mkdir()
    app.config['UPLOAD_FOLDER'] = str(uploads)
    app.config['STAGING_FOLDER'] = str(staging)
    app.config['TESTING'] = True
    # clear any in-memory queues
    app.staging_queues.clear()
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


def test_multiple_uploads(client):
    data = {
        'file': [
            (io.BytesIO(b"first"), 'one.png'),
            (io.BytesIO(b"second"), 'two.jpg'),
        ]
    }
    rv = client.post('/upload', data=data, content_type='multipart/form-data', follow_redirects=True)
    assert rv.status_code == 200
    files = sorted(os.listdir(app.config['UPLOAD_FOLDER']))
    assert 'one.png' in files and 'two.jpg' in files


def test_server_side_staging_and_commit(client):
    # stage two files (disk mode default)
    rv1 = client.post('/stage', data={'file': (io.BytesIO(b'a'), 'a.png')}, content_type='multipart/form-data')
    assert rv1.status_code == 201
    rv2 = client.post('/stage', data={'file': (io.BytesIO(b'b'), 'b.jpg')}, content_type='multipart/form-data')
    assert rv2.status_code == 201

    # check queue
    q = client.get('/queue').get_json()
    ids = [it['id'] for it in q['items']]
    assert len(ids) == 2

    # remove one item
    item_to_remove = ids[0]
    rv_del = client.delete(f'/stage/{item_to_remove}')
    assert rv_del.status_code == 200
    q2 = client.get('/queue').get_json()
    assert len(q2['items']) == 1

    # commit remaining
    rv_commit = client.post('/commit')
    assert rv_commit.status_code == 200
    data = rv_commit.get_json()
    assert 'uploaded' in data and len(data['uploaded']) == 1
    uploaded_files = os.listdir(app.config['UPLOAD_FOLDER'])
    assert any(name.endswith('.jpg') or name.endswith('.png') for name in uploaded_files)

    # queue should be cleared
    q3 = client.get('/queue').get_json()
    assert q3['items'] == []


def test_memory_staging_and_commit(client):
    # enable memory staging for this test
    app.config['STAGING_MODE'] = 'memory'
    app.config['STAGING_MEMORY_LIMIT'] = 1024 * 1024  # 1MB for test

    rv1 = client.post('/stage', data={'file': (io.BytesIO(b'a'*100), 'mem1.png')}, content_type='multipart/form-data')
    assert rv1.status_code == 201
    rv2 = client.post('/stage', data={'file': (io.BytesIO(b'b'*200), 'mem2.jpg')}, content_type='multipart/form-data')
    assert rv2.status_code == 201

    q = client.get('/queue').get_json()
    assert len(q['items']) == 2

    # commit the memory-staged files
    rv_commit = client.post('/commit')
    assert rv_commit.status_code == 200
    data = rv_commit.get_json()
    assert len(data['uploaded']) == 2
    uploaded_files = os.listdir(app.config['UPLOAD_FOLDER'])
    assert 'mem1.png' in uploaded_files and 'mem2.jpg' in uploaded_files


def test_memory_staging_limit(client):
    app.config['STAGING_MODE'] = 'memory'
    app.config['STAGING_MEMORY_LIMIT'] = 10  # tiny
    # try to stage a file larger than limit
    rv = client.post('/stage', data={'file': (io.BytesIO(b'0'*100), 'big.png')}, content_type='multipart/form-data')
    assert rv.status_code == 413
    data = rv.get_json()
    assert 'staging memory limit' in data.get('error', '').lower()


def test_commit_saves_metadata_to_db_when_enabled(client, tmp_path, monkeypatch):
    # enable memory staging and set up a sqlite DB URL for tests
    app.config['STAGING_MODE'] = 'memory'
    db_path = tmp_path / 'meta.db'
    monkeypatch.setenv('DATABASE_URL', f'sqlite:///{db_path}')

    # stage and commit
    rv1 = client.post('/stage', data={'file': (io.BytesIO(b'x'), 'meta.png')}, content_type='multipart/form-data')
    assert rv1.status_code == 201
    rv_commit = client.post('/commit')
    assert rv_commit.status_code == 200
    # init DB and query using SQLAlchemy objects from app
    from app import init_db, DBSession, Image
    init_db()
    assert DBSession is not None
    s = DBSession()
    rows = s.query(Image).filter_by(filename='meta.png').all()
    s.close()
    assert len(rows) == 1
    assert rows[0].filename == 'meta.png'


def test_stage_existing_from_uploads(client, tmp_path):
    # create an uploaded file in uploads dir
    uploads = app.config['UPLOAD_FOLDER']
    os.makedirs(uploads, exist_ok=True)
    p = os.path.join(uploads, 'existing.png')
    with open(p, 'wb') as f:
        f.write(b'xyz')

    rv = client.post('/stage-existing', json={'filename': 'existing.png'})
    assert rv.status_code == 201
    q = client.get('/queue').get_json()
    assert any(it['filename'] == 'existing.png' for it in q['items'])


def test_stage_existing_nonexistent_returns_404(client):
    rv = client.post('/stage-existing', json={'filename': 'nope.png'})
    assert rv.status_code == 404


def test_stage_existing_with_memory_mode(client):
    app.config['STAGING_MODE'] = 'memory'
    uploads = app.config['UPLOAD_FOLDER']
    os.makedirs(uploads, exist_ok=True)
    p = os.path.join(uploads, 'memexisting.png')
    with open(p, 'wb') as f:
        f.write(b'hello')

    rv = client.post('/stage-existing', json={'filename': 'memexisting.png'})
    assert rv.status_code == 201
    q = client.get('/queue').get_json()
    assert any(it['filename'] == 'memexisting.png' for it in q['items'])

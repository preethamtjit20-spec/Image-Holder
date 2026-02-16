import os
from flask import Flask, render_template, request, redirect, url_for, send_from_directory, flash
from werkzeug.utils import secure_filename

# Optional S3 support — default is local filesystem
import boto3
from botocore.exceptions import ClientError

BASE_DIR = os.path.dirname(__file__)
UPLOAD_FOLDER = os.path.join(BASE_DIR, "uploads")
ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "gif"}

# STORAGE_BACKEND: 'local' (default) or 's3'
STORAGE_BACKEND = os.environ.get("STORAGE_BACKEND", "local")
S3_BUCKET = os.environ.get("S3_BUCKET")
S3_PRESIGNED_EXPIRES = int(os.environ.get("S3_PRESIGNED_EXPIRES", 3600))

# staging mode: 'disk' (default) or 'memory'
STAGING_MODE = os.environ.get("STAGING_MODE", "disk")
# memory staging limit (bytes) — default 512 MiB
STAGING_MEMORY_LIMIT = int(os.environ.get("STAGING_MEMORY_LIMIT", 512 * 1024 * 1024))

app = Flask(__name__, template_folder="templates")
app.config["UPLOAD_FOLDER"] = UPLOAD_FOLDER
app.config["STAGING_FOLDER"] = os.path.join(BASE_DIR, "staging")
app.config["MAX_CONTENT_LENGTH"] = 16 * 1024 * 1024  # 16 MB
app.config["STORAGE_BACKEND"] = STORAGE_BACKEND
app.config["STAGING_MODE"] = STAGING_MODE
app.config["STAGING_MEMORY_LIMIT"] = STAGING_MEMORY_LIMIT
app.secret_key = os.environ.get("SECRET_KEY", "change-me-in-production")

# in-memory staging queues (session_id -> list of staged items)
# Each staged item: {id, filename, path or data, size}
app.staging_queues = {}

# init S3 client only when requested (boto3 will pick credentials from env/role)
s3_client = None
if STORAGE_BACKEND == "s3" and S3_BUCKET:
    s3_client = boto3.client("s3")

# ---------------- Database (optional) ----------------
from sqlalchemy import create_engine, Column, Integer, String, DateTime, func
from sqlalchemy.orm import sessionmaker, declarative_base

DATABASE_URL = os.environ.get('DATABASE_URL')
_db_engine = None
DBSession = None
Base = declarative_base()

class Image(Base):
    __tablename__ = 'images'
    id = Column(Integer, primary_key=True)
    filename = Column(String, nullable=False)
    url = Column(String, nullable=False)
    uploaded_at = Column(DateTime, server_default=func.now())


def init_db():
    """Lazily initialize DB engine/session from `DATABASE_URL` env var."""
    global _db_engine, DBSession, DATABASE_URL
    DATABASE_URL = os.environ.get('DATABASE_URL')
    if not DATABASE_URL:
        return None
    if _db_engine is None:
        _db_engine = create_engine(DATABASE_URL, future=True)
        DBSession = sessionmaker(bind=_db_engine)
        Base.metadata.create_all(_db_engine)
    return _db_engine



def allowed_file(filename):
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS


@app.route("/", methods=["GET"])
def index():
    images = []
    # S3: list objects and expose presigned URLs
    if STORAGE_BACKEND == "s3" and s3_client and S3_BUCKET:
        try:
            resp = s3_client.list_objects_v2(Bucket=S3_BUCKET)
            contents = resp.get("Contents", []) if resp else []
            contents = sorted(contents, key=lambda c: c.get("LastModified"), reverse=True)
            for obj in contents:
                key = obj["Key"]
                url = s3_client.generate_presigned_url(
                    'get_object', Params={'Bucket': S3_BUCKET, 'Key': key}, ExpiresIn=S3_PRESIGNED_EXPIRES
                )
                images.append({"url": url, "name": key})
        except ClientError:
            images = []
    else:
        if os.path.exists(app.config["UPLOAD_FOLDER"]):
            images = sorted(os.listdir(app.config["UPLOAD_FOLDER"]), reverse=True)
    return render_template("index.html", images=images, storage=STORAGE_BACKEND)


from flask import jsonify, session
import uuid


@app.route("/upload", methods=["POST"])
def upload():
    # backward-compatible immediate upload (keeps previous behavior)
    if "file" not in request.files:
        flash("No file part")
        return redirect(url_for("index"))

    files = request.files.getlist("file")
    if not files or all(f.filename == "" for f in files):
        flash("No selected file")
        return redirect(url_for("index"))

    uploaded_any = False
    for file in files:
        if file and allowed_file(file.filename):
            filename = secure_filename(file.filename)
            # upload to S3 when configured, otherwise save locally
            if STORAGE_BACKEND == "s3" and s3_client and S3_BUCKET:
                try:
                    s3_client.upload_fileobj(file, S3_BUCKET, filename)
                    uploaded_any = True
                except ClientError:
                    flash(f"Upload to S3 failed: {filename}")
            else:
                os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)
                filepath = os.path.join(app.config["UPLOAD_FOLDER"], filename)
                file.save(filepath)
                uploaded_any = True
        else:
            if file.filename:
                flash(f"File type not allowed: {file.filename}")

    if uploaded_any:
        return redirect(url_for("index"))

    flash("No files uploaded")
    return redirect(url_for("index"))


# -------- Server-side staging endpoints --------
@app.route('/stage', methods=['POST'])
def stage_file():
    """Receive a single file and add it to a session-scoped server-side staging queue.

    Supports two modes controlled by `app.config['STAGING_MODE']`:
    - 'disk'  : save uploaded file to staging/<queue_id>/filename (default)
    - 'memory': keep file bytes in RAM (per-session); enforces STAGING_MEMORY_LIMIT
    """
    if 'file' not in request.files:
        return jsonify({'error': 'no file part'}), 400
    file = request.files['file']
    if file.filename == '':
        return jsonify({'error': 'no filename'}), 400
    if not allowed_file(file.filename):
        return jsonify({'error': 'file type not allowed'}), 400

    # ensure session has a queue id
    queue_id = session.get('queue_id')
    if not queue_id:
        queue_id = uuid.uuid4().hex
        session['queue_id'] = queue_id

    filename = secure_filename(file.filename)

    mode = app.config.get('STAGING_MODE', 'disk')
    if mode == 'memory':
        # read bytes into memory and enforce session limit
        data = file.read()
        size = len(data)
        # compute current memory usage for this queue
        cur = sum(i.get('size', 0) for i in app.staging_queues.get(queue_id, []) if 'data' in i)
        limit = app.config.get('STAGING_MEMORY_LIMIT', 512 * 1024 * 1024)
        if cur + size > limit:
            return jsonify({'error': 'staging memory limit exceeded'}), 413

        item = {
            'id': uuid.uuid4().hex,
            'filename': filename,
            'data': data,
            'size': size
        }
        app.staging_queues.setdefault(queue_id, []).append(item)
        return jsonify({'ok': True, 'item': {'id': item['id'], 'filename': item['filename'], 'size': item['size']}}), 201

    # default: disk-based staging (existing behavior)
    staging_dir = os.path.join(app.config['STAGING_FOLDER'], queue_id)
    os.makedirs(staging_dir, exist_ok=True)

    filepath = os.path.join(staging_dir, filename)
    file.save(filepath)

    item = {
        'id': uuid.uuid4().hex,
        'filename': filename,
        'path': filepath,
        'size': os.path.getsize(filepath)
    }
    app.staging_queues.setdefault(queue_id, []).append(item)

    return jsonify({'ok': True, 'item': {'id': item['id'], 'filename': item['filename'], 'size': item['size']}}), 201


@app.route('/queue', methods=['GET', 'DELETE'])
def queue_ops():
    queue_id = session.get('queue_id')
    if not queue_id:
        return jsonify({'items': []})

    if request.method == 'DELETE':
        # clear staging queue for this session
        items = app.staging_queues.pop(queue_id, [])
        for it in items:
            try:
                if 'path' in it and os.path.exists(it['path']):
                    os.remove(it['path'])
            except Exception:
                pass
        # remove staging dir
        try:
            staging_dir = os.path.join(app.config['STAGING_FOLDER'], queue_id)
            if os.path.isdir(staging_dir):
                os.rmdir(staging_dir)
        except Exception:
            pass
        session.pop('queue_id', None)
        return jsonify({'ok': True})

    # GET -> list staged items
    items = app.staging_queues.get(queue_id, [])
    return jsonify({'items': [{'id': i['id'], 'filename': i['filename'], 'size': i.get('size', 0)} for i in items]})


@app.route('/stage/<item_id>', methods=['DELETE'])
def unstage_item(item_id):
    queue_id = session.get('queue_id')
    if not queue_id:
        return jsonify({'error': 'no queue'}), 404
    items = app.staging_queues.get(queue_id, [])
    idx = next((idx for idx, it in enumerate(items) if it['id'] == item_id), None)
    if idx is None:
        return jsonify({'error': 'not found'}), 404
    it = items.pop(idx)
    try:
        if 'path' in it and os.path.exists(it['path']):
            os.remove(it['path'])
        # in-memory items have 'data'; nothing to delete on disk
    except Exception:
        pass
    return jsonify({'ok': True})


@app.route('/commit', methods=['POST'])
def commit_queue():
    """Move staged files to permanent storage (uploads or S3)."""
    queue_id = session.get('queue_id')
    if not queue_id:
        return jsonify({'error': 'no queue'}), 400
    items = app.staging_queues.get(queue_id, [])
    if not items:
        return jsonify({'error': 'empty queue'}), 400

    uploaded = []
    for it in list(items):
        filename = it['filename']
        # memory-mode item
        if 'data' in it:
            data = it['data']
            if STORAGE_BACKEND == 's3' and s3_client and S3_BUCKET:
                try:
                    from io import BytesIO
                    s3_client.upload_fileobj(BytesIO(data), S3_BUCKET, filename)
                    url = s3_client.generate_presigned_url('get_object', Params={'Bucket': S3_BUCKET, 'Key': filename}, ExpiresIn=S3_PRESIGNED_EXPIRES)
                    uploaded.append(filename)
                except ClientError:
                    continue
            else:
                os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)
                dest = os.path.join(app.config['UPLOAD_FOLDER'], filename)
                try:
                    with open(dest, 'wb') as fh:
                        fh.write(data)
                    # build public URL for metadata
                    url = url_for('uploaded_file', filename=filename, _external=True)
                    uploaded.append(filename)
                except Exception:
                    continue
        # disk-based item
        elif 'path' in it:
            staged_path = it['path']
            if STORAGE_BACKEND == 's3' and s3_client and S3_BUCKET:
                try:
                    with open(staged_path, 'rb') as fh:
                        s3_client.upload_fileobj(fh, S3_BUCKET, filename)
                    url = s3_client.generate_presigned_url('get_object', Params={'Bucket': S3_BUCKET, 'Key': filename}, ExpiresIn=S3_PRESIGNED_EXPIRES)
                    uploaded.append(filename)
                except ClientError:
                    continue
            else:
                os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)
                dest = os.path.join(app.config['UPLOAD_FOLDER'], filename)
                try:
                    os.replace(staged_path, dest)
                    url = url_for('uploaded_file', filename=filename, _external=True)
                    uploaded.append(filename)
                except Exception:
                    continue
        # store metadata in DB when configured
        try:
            init_db()
            if DBSession is not None:
                dbs = DBSession()
                img = Image(filename=filename, url=url)
                dbs.add(img)
                dbs.commit()
                dbs.close()
        except Exception:
            # non-fatal — metadata storage shouldn't break upload
            pass
    # clear staging entries
    app.staging_queues.pop(queue_id, None)
    try:
        staging_dir = os.path.join(app.config['STAGING_FOLDER'], queue_id)
        if os.path.isdir(staging_dir):
            os.rmdir(staging_dir)
    except Exception:
        pass
    session.pop('queue_id', None)

    return jsonify({'ok': True, 'uploaded': uploaded})


@app.route("/uploads/<path:filename>")
def uploaded_file(filename):
    # when using S3 we redirect to a presigned URL
    if STORAGE_BACKEND == "s3" and s3_client and S3_BUCKET:
        try:
            url = s3_client.generate_presigned_url(
                'get_object', Params={'Bucket': S3_BUCKET, 'Key': filename}, ExpiresIn=S3_PRESIGNED_EXPIRES
            )
            return redirect(url)
        except ClientError:
            flash("File not found")
            return redirect(url_for("index"))
    return send_from_directory(app.config["UPLOAD_FOLDER"], filename)


# Serve staged preview (session-scoped). This is temporary and only accessible for the session that staged the file.
@app.route('/stage-preview/<item_id>')
def stage_preview(item_id):
    queue_id = session.get('queue_id')
    if not queue_id:
        flash('Not found')
        return redirect(url_for('index'))
    items = app.staging_queues.get(queue_id, [])
    it = next((i for i in items if i['id'] == item_id), None)
    if not it:
        flash('Not found')
        return redirect(url_for('index'))
    # memory-mode items have no path; serve from memory
    if 'data' in it:
        from flask import Response
        return Response(it['data'], mimetype='application/octet-stream')
    return send_from_directory(os.path.dirname(it['path']), os.path.basename(it['path']))


# Stage an existing uploaded image (copy from uploads or S3 into the session staging queue)
import shutil

@app.route('/stage-existing', methods=['POST'])
def stage_existing():
    payload = request.get_json() or request.form
    filename = payload.get('filename') if isinstance(payload, dict) else None
    if not filename:
        return jsonify({'error': 'missing filename'}), 400
    filename = secure_filename(filename)

    queue_id = session.get('queue_id')
    if not queue_id:
        queue_id = uuid.uuid4().hex
        session['queue_id'] = queue_id

    # locate source bytes (S3 or uploads folder)
    mode = app.config.get('STAGING_MODE', 'disk')
    source_bytes = None
    if STORAGE_BACKEND == 's3' and s3_client and S3_BUCKET:
        try:
            obj = s3_client.get_object(Bucket=S3_BUCKET, Key=filename)
            source_bytes = obj['Body'].read()
        except ClientError:
            return jsonify({'error': 'source not found'}), 404
    else:
        src = os.path.join(app.config['UPLOAD_FOLDER'], filename)
        if not os.path.exists(src):
            return jsonify({'error': 'source not found'}), 404
        if mode == 'memory':
            with open(src, 'rb') as fh:
                source_bytes = fh.read()
        else:
            # disk-mode: copy file into staging dir
            staging_dir = os.path.join(app.config['STAGING_FOLDER'], queue_id)
            os.makedirs(staging_dir, exist_ok=True)
            dest = os.path.join(staging_dir, filename)
            shutil.copy2(src, dest)
            item = {'id': uuid.uuid4().hex, 'filename': filename, 'path': dest, 'size': os.path.getsize(dest)}
            app.staging_queues.setdefault(queue_id, []).append(item)
            return jsonify({'ok': True, 'item': {'id': item['id'], 'filename': filename, 'size': item['size']}}), 201

    # if we have source_bytes (S3 or memory-mode)
    if source_bytes is not None:
        size = len(source_bytes)
        if mode == 'memory':
            cur = sum(i.get('size', 0) for i in app.staging_queues.get(queue_id, []) if 'data' in i)
            limit = app.config.get('STAGING_MEMORY_LIMIT', 512 * 1024 * 1024)
            if cur + size > limit:
                return jsonify({'error': 'staging memory limit exceeded'}), 413
            item = {'id': uuid.uuid4().hex, 'filename': filename, 'data': source_bytes, 'size': size}
            app.staging_queues.setdefault(queue_id, []).append(item)
            return jsonify({'ok': True, 'item': {'id': item['id'], 'filename': filename, 'size': item['size']}}), 201
        else:
            # write to staging dir
            staging_dir = os.path.join(app.config['STAGING_FOLDER'], queue_id)
            os.makedirs(staging_dir, exist_ok=True)
            dest = os.path.join(staging_dir, filename)
            with open(dest, 'wb') as fh:
                fh.write(source_bytes)
            item = {'id': uuid.uuid4().hex, 'filename': filename, 'path': dest, 'size': os.path.getsize(dest)}
            app.staging_queues.setdefault(queue_id, []).append(item)
            return jsonify({'ok': True, 'item': {'id': item['id'], 'filename': filename, 'size': item['size']}}), 201


# --- startup checks -------------------------------------------------
# Warn when running with local storage but uploads/ does not appear to be a
# mounted persistent disk. On Render, enabling a Persistent Disk will make
# `/app/uploads` survive restarts/redeploys.
if app.config.get("STORAGE_BACKEND", "local") == "local":
    uploads_dir = app.config.get('UPLOAD_FOLDER')
    try:
        os.makedirs(uploads_dir, exist_ok=True)
    except Exception:
        pass
    if not os.path.ismount(uploads_dir):
        app.logger.warning(
            "Using local filesystem for uploads — files in `uploads/` are ephemeral on Render. "
            "Enable a Persistent Disk (Settings → Persistent Disk) or use S3 (STORAGE_BACKEND=s3) to retain files."
        )


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    debug = os.environ.get("FLASK_ENV", "").lower() == "development"
    app.run(host="0.0.0.0", port=port, debug=debug)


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

app = Flask(__name__, template_folder="templates")
app.config["UPLOAD_FOLDER"] = UPLOAD_FOLDER
app.config["MAX_CONTENT_LENGTH"] = 16 * 1024 * 1024  # 16 MB
app.config["STORAGE_BACKEND"] = STORAGE_BACKEND
app.secret_key = os.environ.get("SECRET_KEY", "change-me-in-production")

# init S3 client only when requested (boto3 will pick credentials from env/role)
s3_client = None
if STORAGE_BACKEND == "s3" and S3_BUCKET:
    s3_client = boto3.client("s3")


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


@app.route("/upload", methods=["POST"])
def upload():
    if "file" not in request.files:
        flash("No file part")
        return redirect(url_for("index"))
    file = request.files["file"]
    if file.filename == "":
        flash("No selected file")
        return redirect(url_for("index"))
    if file and allowed_file(file.filename):
        filename = secure_filename(file.filename)
        # upload to S3 when configured, otherwise save locally
        if STORAGE_BACKEND == "s3" and s3_client and S3_BUCKET:
            try:
                s3_client.upload_fileobj(file, S3_BUCKET, filename)
                return redirect(url_for("index"))
            except ClientError:
                flash("Upload to S3 failed")
                return redirect(url_for("index"))
        else:
            os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)
            filepath = os.path.join(app.config["UPLOAD_FOLDER"], filename)
            file.save(filepath)
            return redirect(url_for("index"))
    flash("File type not allowed")
    return redirect(url_for("index"))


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


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    debug = os.environ.get("FLASK_ENV", "").lower() == "development"
    app.run(host="0.0.0.0", port=port, debug=debug)

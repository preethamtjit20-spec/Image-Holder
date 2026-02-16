.PHONY: install run docker-build docker-run test

install:
	pip install -r requirements.txt

run:
	FLASK_APP=app.py FLASK_ENV=development flask run --host=0.0.0.0 --port=5000

docker-build:
	docker build -t image-holder:latest .

docker-run:
	docker run -p 8000:8000 --rm image-holder:latest

test:
	PYTHONPATH=. pytest -q

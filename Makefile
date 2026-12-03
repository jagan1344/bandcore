# One-command targets. `make run` builds the image and runs the end-to-end demo on the
# bundled RBI sample data (target: < 3 minutes including the build on a warm network).
.PHONY: run demo-local up down test bench

run:
	docker build -t bondcore . && docker run --rm bondcore

# Same demo without Docker (needs the Python environment from README "Local setup")
demo-local:
	python -m bondcore.demo

# Full stack: PostgreSQL + API + dashboard (http://localhost:3000)
up:
	docker compose up --build

down:
	docker compose down

test:
	python -m pytest -q

bench:
	python benchmarks/bench_engine.py

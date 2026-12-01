.PHONY: start stop recreate

start:
	docker compose up -d

stop:
	docker compose stop

recreate:
	docker compose up -d --build --force-recreate

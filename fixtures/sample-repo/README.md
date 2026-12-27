# souq-api

REST API for a small second-hand marketplace. Node 20, Postgres 16, one Redis
for sessions.

This repository is a fixture: it is a README with the kind of drift a real
README collects after a few months. `readme-doctor` audits it.

## Quickstart

```bash
cp .env.example .env
npm install
npm run dev
```

The dev server listens on http://localhost:8080.

## Build and run

```bash
npm run build
npm run start
```

## Database

```bash
docker compose up -d
node scripts/migrate.mjs
python3 scripts/seed.py
npm run db:reset
```

`db:reset` drops the schema and replays every migration. It refuses to run when
`NODE_ENV=production`.

## Checks

```bash
npm run lint
npm run test
npm run test:e2e
```

## Deploy

```bash
./scripts/deploy.sh
```

The script builds the image, tags it with the short commit hash and pushes it to
the registry. It expects `REGISTRY_USER` and `REGISTRY_TOKEN` in the
environment.

## Docs

- [Setup guide](https://example.com/changelog)
- [API reference](https://api.github.com/)
- [Changelog](https://github.com/marouane-benikkou/min-alsifr/blob/main/NOPE.md)
- [Old wiki](https://old-docs.souq-api.example/)
- [Status page](https://httpbin.org/status/503)
- [Python docs](https://docs.python.org/3/)

## License

MIT

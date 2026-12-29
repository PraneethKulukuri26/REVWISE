# A controlled demo on a public address

`infra/docker-compose.public.yml` adds what a public address needs. It is meant for the fictional demo data and a few
invited people, not for real company documents.

| Risk | What the setup does |
|---|---|
| Someone listens in | HTTPS with an automatic certificate (Caddy). Plain HTTP is only redirected |
| Strangers use it | Nothing works without an access token. Each visitor gets their own, with a role and an end date, and it can be revoked |
| A visitor runs up the model bill | At most 40 questions per workspace in 24 hours (`MAX_QUESTIONS_PER_DAY`), files of at most 25 MB |
| Harmful uploads | ClamAV checks every file. If it does not answer, uploads are refused. Scripts and macros are refused anyway |
| Other services are attacked | Only the ports 80 and 443 are open. The database, the scanner and the API are reachable only inside |
| A key leaks | Only the worker gets the model key. `.env.public` is ignored by git |

**What is missing for real company data:** single sign-on with an identity provider, backups, monitoring with alerts,
and a review by someone responsible for security.

## What you need

- A Linux server with Docker, 4 GB of memory (the virus scanner alone takes about 1.5 GB) and 15 GB of disk space.
- A domain name that points to it, and the ports 80 and 443 open.
- Optional: a model key **of its own** with a spending limit set at the provider. Without one, only questions that
  name a part, notice or procedure are answered.

## Start it

Create `.env.public` next to the README, readable only for you (`chmod 600 .env.public`):

```
DOMAIN=revwise.example.com
POSTGRES_PASSWORD=   # the output of: openssl rand -hex 24
MODEL_PROVIDER=rules # or anthropic / gemini, together with its key
MAX_QUESTIONS_PER_DAY=40
```

Write the values without the comments. Then:

```
docker compose --env-file .env.public -f infra/docker-compose.yml -f infra/docker-compose.public.yml --profile app up -d --build --wait
```

`bash infra/check-public.sh` starts the same setup on a test machine under `localhost` and checks it from outside:
HTTPS, closed ports, refused strangers and a refused test virus. GitHub runs it with every change.

## Invite and remove people

Run these with `docker compose ... exec worker` in front, with the same options as above:

| Task | Command |
|---|---|
| Invite someone for a week | `python -m packages.domain.create_token --tenant tn_hydraflow --role VIEWER --name "Guest 1" --days 7` |
| See who has access | `python -m packages.domain.tokens list` |
| Take access away | `python -m packages.domain.tokens revoke MEMBERSHIP_ID` |

A viewer can read everything but not ask questions. An engineer can ask and upload. Only an administrator can publish,
decide and send to Slack, so keep that role to yourself.

## Reset the demo

`python -m packages.domain.seed_demo` and then `python -m packages.retrieval.index` restore the sample documents.
Everything visitors uploaded or asked is deleted. Tokens keep working.

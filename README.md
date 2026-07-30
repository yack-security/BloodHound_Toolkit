# BloodHound Toolkit

A small CLI for running BloodHound Community Edition and using its API for authentication, graph collection uploads, saved queries, custom icons, analysis, and collected-data cleanup.

## Requirements

- Python 3.10+
- Docker with Docker Compose
- Git

## Setup

```bash
git clone https://github.com/yack-security/BloodHound_Toolkit.git
cd BloodHound_Toolkit
python3 -m pip install -r requirements.txt
cp env.example .env
cp bloodhound.config.json.example bloodhound.config.json

python3 bhtk.py -start
python3 bhtk.py -init
python3 bhtk.py --status
```

`-init` completes bootstrap password replacement and API-token creation in one successful run, and remains repeatable. It verifies both signed API access and password login. If configured credentials fail, it retries the newest initial password from the BloodHound logs and reapplies the configured password. It also recovers an interrupted password change.

## Common commands

```bash
# Stack lifecycle
python3 bhtk.py -start       # pull configured image, start, wait until ready
python3 bhtk.py -stop        # stop without removing containers or data
python3 bhtk.py -rc          # restart installed containers without pulling
python3 bhtk.py --status

# Authentication
python3 bhtk.py -init
python3 bhtk.py -va
python3 bhtk.py -cp
python3 bhtk.py -cak -uak

# Isolated BloodHound workspaces
python3 bhtk.py -ldb
python3 bhtk.py -db
python3 bhtk.py -sdb client-a
python3 bhtk.py --reset-workspace --yes

# Collection and analysis
python3 bhtk.py -uc ../collector-output
python3 bhtk.py -uc ../collector-output.zip
python3 bhtk.py -ra

# Queries and icons
python3 bhtk.py -isq
python3 bhtk.py -icq queries/network.json
python3 bhtk.py -icq queries/legacy.json --old
python3 bhtk.py -ici queries/custom-icons.json.example
python3 bhtk.py --export-queries saved-queries.zip
python3 bhtk.py -sqp
python3 bhtk.py -dq --yes

# Collected graph reset
python3 bhtk.py -cdb --yes
```

Run `python3 bhtk.py -h` for the complete option list. Exactly one primary action is accepted per invocation; options such as `--old`, `-uak`, `--query-scope`, `--yes`, and `-nb` modify that action.

## Behavior

### Lifecycle

- `-start` pulls all images configured in `docker-compose.yml` and starts the stack.
- `-stop` preserves containers and database data.
- `-rc` force-recreates the installed containers in dependency order so configuration changes apply. It never pulls images.
- Every lifecycle command checks Docker Compose failures and waits for BloodHound readiness where applicable.

### Database selection

Each selected name is a complete BloodHound workspace:

- Neo4j databases share `NEO4J_DATA_MOUNT` and remain separate inside that store.
- PostgreSQL state uses one persistent directory per Neo4j database under `POSTGRES_PROFILE_ROOT`.
- Accounts, API tokens, saved queries, ingest history, and other application state therefore stay with their graph database.

`-sdb NAME` selects an existing pair or creates a missing pair. Returning to a name restores that workspace's previous PostgreSQL state. A running switch recreates `app-db`, `graph-db`, and BloodHound without pulling images. A failed switch restores both the previous Neo4j name and PostgreSQL mount.

On upgrade, an existing `data/postgres-data` cluster is associated with the currently selected Neo4j database. It is not moved or copied. The association is stored in `POSTGRES_LEGACY_DATABASE_NAME` and `POSTGRES_LEGACY_DATA_MOUNT`.

A fresh workspace has a fresh BloodHound account database. BloodHound generates its initial password and writes it to the new container's logs. Run `-init` immediately to read that password, apply `BHE_PASSWORD`, create the active API token, and clear the non-secret initialization marker. Until then, the toolkit prevents database switching and `-rc`. The first `-start` may create the missing workspace with `--pull=never`; after PostgreSQL exists, `-start` only starts the existing containers and refuses to recreate a missing BloodHound container whose bootstrap log may have been lost. Normal restarts reuse the same PostgreSQL profile and do not require initialization.

### Resetting a workspace

`--reset-workspace` is destructive credential recovery for the selected workspace. It deletes every graph node and relationship in bounded batches, removes that workspace's PostgreSQL application state, recreates the installed containers without pulling images, and completes `-init` automatically. Neo4j schema and every other workspace remain untouched.

The reset removes users, API tokens, saved queries, custom icons, ingest history, and other application settings. It does not create a backup or reimport collection files. The configured `BHE_PASSWORD` is preserved and applied to the fresh admin account; stale token fields and `BHE_NEW_PASSWORD` are cleared.

Interactive use requires typing `yes`. Scripts must pass `--yes`:

```bash
python3 bhtk.py --reset-workspace --yes
python3 bhtk.py -uc ../collector-output.zip
```

If container recreation succeeds but automatic initialization fails, keep the new containers and run `python3 bhtk.py -init`. The initialization marker remains set so database switching and container recreation cannot discard the new bootstrap log.

### Clearing data

`-cdb` deletes collected graph data, file-ingest history, and data-quality history. It does not remove the current account, API token, saved queries, custom icons, or local files.

Large graph purges can take much longer than 15 minutes. `-cdb` waits without a fixed timeout and reports BloodHound's datapipe status and elapsed time every 15 seconds. Pressing Ctrl-C stops local monitoring, but the accepted purge continues inside BloodHound.

The toolkit will not submit `-cdb` while another purge is active because BloodHound preserves the first deletion request and silently ignores overlapping deletion options. Wait until `--status` reports `"status": "idle"`, then rerun `-cdb`. Other datapipe work, such as ingest or analysis, is allowed to finish before the clear request is submitted.

### Query and icon synchronization

Query input may be a single query object, an array, a ZIP of JSON files, or a URL. Inputs are validated before mutation. Exact duplicates are skipped. Because BloodHound requires unique saved-query names, different queries sharing a name receive a stable numeric suffix such as ` (2)`. Missing queries are sent through BloodHound's bulk import API.

Custom-icon input uses BloodHound's `custom_types` format:

```json
{
  "custom_types": {
    "KindA": {
      "icon": {
        "type": "font-awesome",
        "name": "house",
        "color": "#FFFFFF"
      }
    }
  }
}
```

Existing definitions are updated only when changed; identical definitions are skipped.

### Network and proxy

`BHE_BIND_ADDRESS` controls the host interface exposed by Docker and defaults to `0.0.0.0`. `BHE_DOMAIN` is the address used by the CLI to contact BloodHound and defaults to `127.0.0.1`.

Set `BHE_PROXY_URL` for persistent API proxying or use `--proxy URL` for one command:

```bash
python3 bhtk.py -icq queries/queries.json --proxy http://127.0.0.1:8181
```

### Python compatibility API

The previous import paths remain available. They are thin adapters over the same managers used by the CLI, so lifecycle, authentication, uploads, and query permissions have one implementation.

```python
import auth_flow
from lib import bh_utils, queries, utils
from lib.config import load_env_variables, update_env_variables

auth_flow.authenticate()
utils.restart_containers()
queries.set_query_scope(query_id, public=False, users=[user_id])

bh_utils.do_proxy = True
bh_utils.proxy_url = "http://127.0.0.1:8181"
```

## Development

```bash
python3 -m unittest discover -s tests -v
python3 -m compileall -q bhtk.py auth_flow.py lib tests
docker compose config --quiet
```

Library code raises toolkit exceptions and does not exit the process. The CLI is the only layer responsible for user output and exit status.

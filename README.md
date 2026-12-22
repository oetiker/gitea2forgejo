# gitea2forgejo

`g2f` converts a complete Gitea instance to Forgejo: database, secrets, configuration and files. Users keep their passwords, tokens, two-factor logins and SSH keys. Repositories, issues, pull requests, releases, packages and Actions history keep their IDs and URLs.

It supports one combination of versions:

| | Version |
|---|---|
| Source | Gitea **1.27.3**, database PostgreSQL |
| Target | Forgejo **16.0.5**, database PostgreSQL |

Any other Gitea version stops the conversion. Upgrade an older Gitea to 1.27.3 first. There is no way back from Gitea 28 to 1.27.3, so a Gitea 28 instance cannot use this tool.

Forgejo 16 no longer gets security fixes. Treat 16.0.5 as an intermediate step and upgrade Forgejo to a supported version above 16 before you open it to users. Forgejo 15 LTS is older than 16 and is not a possible target. With the sample instance of the end-to-end test, the database upgrade from 16.0.5 to 17.0.4 ran without errors. It was not tested with real data.

## Status

The tool was written for one migration that was cancelled in the end. A trial conversion of that instance's real data ran without a stop, and `g2f verify` found only links to Actions runs that Gitea had already deleted. No instance converted with `g2f` has gone into production.

The code was written with the help of an AI model (Claude). It is provided as is, without warranty and without planned maintenance. Do a trial run and keep your Gitea backup.

## Why a converter

Forgejo started as a fork of Gitea and can open Gitea databases up to version 1.22. Later Gitea versions changed the database in ways that Forgejo does not know, and Forgejo refuses to start on them. The import function of Forgejo copies repositories one by one through the API, without users, passwords, tokens, secrets, packages or Actions history.

## How it works

`g2f` works on copies only. It never connects to your live server or your live database.

1. **`g2f prepare`** starts an empty PostgreSQL in a podman container and restores your Gitea dump into the database `gitea`. It then runs `forgejo migrate` from the Forgejo container image on a second database, `forgejo`. So Forgejo itself creates the target schema.
2. **`g2f convert`** copies the rows from one database to the other, in one transaction.
   - Before the copy it checks the versions, looks for unfinished Actions runs, and compares the meaning of status and type numbers on both sides.
   - Tables that are the same on both sides are copied unchanged. Every table that differs has a rule that says what happens to each column.
   - TOTP secrets, Actions secrets and webhook authorization headers are decrypted with your `SECRET_KEY` and encrypted again in the format of Forgejo.
   - Gitea stores each re-run of an Actions job as a separate row, Forgejo stores it as an attempt of one job. The rows are combined, and run links in commit statuses are rewritten.
   - It is strict: a table, column or value that no rule covers stops the conversion, and nothing is written.
   - The result is `forgejo.pgdump` and `report.md`. The report lists every row and value that was dropped or changed, by table and row ID. It contains no data values.
3. **`g2f config`** writes a Forgejo `app.ini` from the Gitea one. It moves renamed settings, and writes Gitea's default where the default of Forgejo differs. It stops when a setting that controls access would be lost, until you confirm it with `--accept SECTION:KEY`.
4. **`g2f files`** copies repositories, LFS objects, packages, attachments, avatars, logs and keys into a new work directory. It lists files that the database refers to but that are missing.
5. **`g2f verify`** compares a local Gitea and a local Forgejo through their APIs: users, teams, repositories, counts of issues, pull requests, releases and comments, and the permission of every user on every repository.

## Requirements

- Linux with [podman](https://podman.io/) (rootless), [uv](https://docs.astral.sh/uv/) and Python 3.12 or later
- Free disk space for a second and a third copy of the Gitea data directory
- Access to `docker.io` and `code.forgejo.org` for the container images

```sh
git clone https://github.com/oetiker/gitea2forgejo.git
cd gitea2forgejo
uv sync
```

## Trial run

Do this first, on a machine that is not your Gitea server. The paths assume a Gitea in `/var/lib/gitea` with the default directory layout.

1. Choose a work directory outside any git repository. It will hold secrets, so its mode must be 0700.

   ```sh
   export G2F_WORK=/srv/g2f
   install -d -m 0700 $G2F_WORK $G2F_WORK/gitea
   ```

2. Put these copies there:
   - `$G2F_WORK/gitea/gitea.pgdump`: output of `pg_dump -Fc gitea`.
   - `$G2F_WORK/gitea/app.ini`: the Gitea configuration.
   - `$G2F_WORK/gitea/work/`: a copy of `/var/lib/gitea/`.
   - `$G2F_WORK/gitea/secret-key`: only when `app.ini` has a `SECRET_KEY_URI`, a copy of the file it names.
3. Convert the database. Add `--secret-key-file $G2F_WORK/gitea/secret-key` to `convert` when you have that file.

   ```sh
   uv run g2f prepare $G2F_WORK/gitea/gitea.pgdump
   uv run g2f convert --app-ini $G2F_WORK/gitea/app.ini \
       --repo-root $G2F_WORK/gitea/work/data/gitea-repositories
   ```

   When `convert` stops, it names the table and the reason. Correct the cause in Gitea and make a new dump. For a trial you can also change the scratch copy with `podman exec -it g2f-pg psql -U g2f -d gitea`, and then run `convert` again.
4. Read `$G2F_WORK/report.md`. Decide if you can accept every loss in it.
5. Copy the files and write the configuration. The database options describe the production database that Forgejo will use.

   ```sh
   uv run g2f files $G2F_WORK/gitea/work $G2F_WORK/forgejo-work
   uv run g2f config --db-host HOST:5432 --db-name forgejo --db-user forgejo \
       --db-passwd-file FILE --work-path /var/lib/forgejo \
       --out $G2F_WORK/forgejo-app.ini $G2F_WORK/gitea/app.ini
   ```

   Read the output of both commands. `files` names directories and files that it did not copy. `config` names settings that Forgejo does not read. Then replace the old paths in `forgejo-app.ini`, for example `/var/lib/gitea` with `/var/lib/forgejo`, and check that no Gitea path is left.
6. Optional: start Gitea 1.27.3 and Forgejo 16.0.5 locally on the two databases and run `g2f verify` (see `uv run g2f verify --help`). `e2e/run.py` shows how to start both in podman.

   **Isolate both instances first.** They hold your real webhooks, mirrors and mail settings and use them as soon as they start. Remove `data/queues` from the Gitea copy. Point every remote queue, cache, session, indexer and storage backend in `app.ini` to a local one. Give both containers at least these settings:

   ```sh
   -e GITEA__webhook__ALLOWED_HOST_LIST=loopback
   -e GITEA__mailer__ENABLED=false
   -e GITEA__mirror__ENABLED=false
   -e GITEA__cron_0X2E_update_mirrors__ENABLED=false
   -e GITEA__cron_0X2E_start_schedule_tasks__ENABLED=false
   -e GITEA__cron_0X2E_sync_external_users__ENABLED=false
   -e GITEA__cron_0X2E_update_checker__ENABLED=false
   ```

## Prepare Gitea

Do these steps in the live Gitea before the migration:

- Give every Actions workflow without a top-level `name:` the name of its file, for example `name: build.yml`. Forgejo leaves the name empty in the commit status, so a required status check would never match.
- Set the Default Token Permissions of Actions to Permissive and clear the Maximum Token Permissions, in every repository, organization and user. Forgejo has no such limit, and `g2f convert` stops when one is set.
- Look for user names that Forgejo reserves, for example `admin`. `forgejo doctor check --all` lists them in the trial.
- Look for storage paths outside `/var/lib/gitea/data` in `app.ini`. `g2f files` copies only the default layout. Copy other paths yourself.
- Find the custom directory (`GITEA_CUSTOM` or `--custom-path`). If it is not `custom` in the work directory, name it with `g2f files --custom DIR`. Custom templates may not work in Forgejo.

## Migrate

1. Wait for or cancel all Actions runs. Stop all `act_runner` services. Then stop Gitea and disable its service.
2. Make a new dump and new copies, stop the container of the trial (`podman stop g2f-pg`), and repeat steps 1 to 5 of the trial run in a new work directory. Compare the new `report.md` with the one from the trial.
3. Install Forgejo 16.0.5 on the server, but do not start it. It must run as the same system user as Gitea (here `git`).
4. Copy the result to the server. `/var/lib/forgejo` must not exist before.

   ```sh
   rsync -a $G2F_WORK/forgejo-work/ SERVER:/var/lib/forgejo/
   rsync $G2F_WORK/forgejo-app.ini SERVER:/etc/forgejo/app.ini
   ```

   On the server:

   ```sh
   chown -R git: /var/lib/forgejo
   chown root:git /etc/forgejo/app.ini
   chmod 0640 /etc/forgejo/app.ini
   ```

5. Restore the database into a new, empty database. Forgejo must never have opened it.

   ```sh
   createdb -O forgejo -E UTF8 -T template0 forgejo
   pg_restore --no-owner --role=forgejo --single-transaction --exit-on-error -d forgejo forgejo.pgdump
   ```

6. Repair the hooks and the SSH keys **before** Forgejo starts. Until then, an SSH push still goes to the old Gitea directory.

   ```sh
   F="sudo -u git forgejo --config /etc/forgejo/app.ini --work-path /var/lib/forgejo"
   $F admin regenerate hooks
   $F admin regenerate keys
   ```

7. Start Forgejo and run `$F doctor check --all`.
8. Replace each `act_runner` with `forgejo-runner`. Register it with the same labels and a token from `$F actions generate-runner-token`.
9. Make a backup, then upgrade Forgejo to a supported version. Read its release notes first.
10. When everything works, stop the container `g2f-pg` and delete the work directories. They contain secrets.

**To go back:** stop Forgejo, run `sudo -u git gitea --config /etc/gitea/app.ini admin regenerate keys`, and start Gitea. The Gitea database and `/var/lib/gitea` are unchanged. Work done in Forgejo is not copied back.

## Known limits

- Teams that are private in Gitea are visible in Forgejo. The report lists them.
- Data that Forgejo has no place for is dropped and listed in the report, for example time estimates, disabled runners and descriptions of secrets.
- Old U2F keys that Gitea never converted to WebAuthn are dropped. Gitea does not use them either.
- Reusable workflow runs, workflows from another repository, and unfinished repository migrations stop the conversion.
- Re-runs of old Actions jobs get the default token permissions of Forgejo.
- Artifacts, packages and other files in object storage (S3, MinIO, Azure) are not copied.

## Similar projects

- [ttad22/Gitea2Forgejo](https://github.com/ttad22/Gitea2Forgejo): migration in place for Gitea 1.22, which Forgejo 10 can open directly.
- [mat-ocl/GiteaToForgejo](https://github.com/mat-ocl/GiteaToForgejo): imports repositories one by one through the API. It works across versions, but does not carry over the whole instance.

## Tests

```sh
make test-unit   # without containers
make test-all    # with PostgreSQL and Forgejo in podman
make e2e         # a complete migration of a sample Gitea, see e2e/README.md
```

## License

MIT, see [LICENSE](LICENSE). The repository contains a database schema and a list of default settings from Gitea, see [NOTICE](NOTICE). It contains no Forgejo code.

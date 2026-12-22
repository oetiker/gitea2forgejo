# End-to-end test

`make e2e` seeds a real Gitea 1.27.3 in podman, converts it with `g2f` and starts Forgejo 16.0.5 on the result.
It needs podman, about 10 minutes and these images: postgres, `docker.gitea.com/gitea:1.27.3`,
`docker.io/gitea/act_runner`, `code.forgejo.org/forgejo/forgejo:16.0.5`, `code.forgejo.org/forgejo/runner`.

Set `G2F_E2E_WORK` to a directory outside any git repository; the work files go there. The run refuses to
start when that directory is not empty. Containers write files as sub-uids, so empty it with
`podman unshare rm -rf <dir>/*`.

Ports 35450 (PostgreSQL), 35451 (Gitea), 35452 (Forgejo), 35455 (prepare PostgreSQL). Every container runs with
`--cpus 1 --memory 2g`, at most three at once.

| Phase | What happens |
|---|---|
| A | Gitea and `act_runner` start, `seed.py` fills Gitea, `gitea dump` and `pg_dump` are taken, both stop |
| B | `g2f prepare`; the first `g2f convert` must stop at the restricted Actions token permissions of `acme/app`; the restriction is cleared in the prepared Gitea database; `g2f convert`, `g2f files`, `g2f config`, bytea cross-check |
| C | Forgejo starts on the converted database, `forgejo doctor`, `forgejo-runner`, the checks of `check.py` |
| D | Gitea starts again next to Forgejo, `g2f verify` runs; any output line not listed in `EXPECTED_VERIFY` fails |

## Notes

- Seeded: users with TOTP (alice) and a WebAuthn key (bob), tokens, an OAuth2 app, organisation `acme` with a private
  team, repository `acme/app` with issues, a time estimate, a reviewed pull request, a release with attachment, an LFS
  object, a generic package, an Actions secret and variable, a webhook with an authorization header, branch protection
  with a force-push allow-list, watches, public wiki access, two workflow runs with re-runs, a disabled runner.
- The LFS object is pushed over the LFS HTTP API because the host has no `git-lfs`.
- Gitea's image puts attachments, avatars and LFS outside `data/`. The run points them below `data/` so that `g2f files`
  finds them; without that, `g2f files` reports them as missing.
- WebAuthn runs in its own uv project, `e2e/webauthn/`, because `soft-webauthn` needs a `cryptography` older than the
  one `g2f` pins. The driver calls it as a subprocess; the device key is a JSON file in the work directory.
- The workflow is named `two-jobs.yml`: Gitea names the commit status of an unnamed workflow after its file, Forgejo leaves the name empty (`/ ok (push)`), so new statuses would not replace converted ones. Admins add `name: <file name>` to unnamed workflows before the migration.
- The workflow uses `wget`: neither runner image has `curl`.
- The webhook receiver is a Perl listener started inside the PostgreSQL container, so nothing is exposed on the host.

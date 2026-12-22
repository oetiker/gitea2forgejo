"""Fill action_user from Gitea's merged-PR trust.

Gitea 1.27.3 trusts a fork PR author only after a merged PR in the repository
(services/actions/notifier_helper.go ifNeedApprovalWith, HasMergedPullRequestInRepo); approving a run
grants nothing lasting. Forgejo 16.0.5 has no merged-PR rule (services/actions/trust.go:240
userIsExplicitlyTrustedWithPullRequest reads only action_user), so the grant is carried over as rows.
"""
import time

from g2f.db import rows
from g2f.rules.base import EXTRA_ROWS

Q = """SELECT DISTINCT i.repo_id, i.poster_id AS user_id
       FROM issue i
       JOIN pull_request pr ON pr.issue_id = i.id
       JOIN repository p ON p.id = i.repo_id
       JOIN "user" u ON u.id = i.poster_id
       WHERE i.is_pull AND pr.has_merged AND i.poster_id > 0
       ORDER BY i.repo_id, i.poster_id"""


def action_user_rows(ctx, gconn):
    now = int(time.time())                    # as Forgejo v14a: LastAccess = TimeStampNow()
    for repo_id, user_id in rows(gconn, Q):
        yield "action_user", {"user_id": user_id, "repo_id": repo_id, "trusted_with_pull_requests": True,
                              "last_access": now}


EXTRA_ROWS.append(action_user_rows)

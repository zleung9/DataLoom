"""Offline fault injection for the feedback worker. No real credentials or network."""

import time
from email.utils import formatdate
from unittest.mock import Mock

import pytest

from apps.worker import feedback as worker

SNAP = {"title": "界面", "body": "示例\n\n<!-- dataloom:sample -->"}
JOB = {"phase": "check", "snapshot": SNAP, "marker": "sample", "repo": worker.REPO}
ISSUE = dict(
    id=100,
    number=4,
    state="closed",
    performed_via_github_app={"id": 10},
    html_url="https://github.com/zleung9/DataLoom/issues/4",
    **SNAP,
)


def fake(rows):
    gh = worker.GitHub()
    gh.app_id = 10
    gh.call = Mock(return_value=(rows, None))
    return gh


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [dict(ISSUE, pull_request={})],
        [dict(ISSUE, performed_via_github_app=None)],
        [dict(ISSUE, performed_via_github_app={"id": 11})],
        [dict(ISSUE, title="changed")],
        [dict(ISSUE, body="changed" + SNAP["body"])],
        [dict(ISSUE, html_url="https://github.com/other/repo/issues/4")],
        [ISSUE, dict(ISSUE, id=101)],
        [ISSUE, dict(ISSUE, id=101, performed_via_github_app=None)],
    ],
)
def test_ambiguous_or_forged_never_trusted(rows):
    gh = fake(rows)
    with pytest.raises(worker.Failure):
        gh.run(JOB)
    gh.call.assert_called_once()
    assert len(gh.call.call_args.args) == 1 and "state=all" in gh.call.call_args.args[0]


def test_closed_and_pr():
    gh = fake([ISSUE, dict(ISSUE, id=101, pull_request={})])
    assert gh.run(JOB) == (ISSUE, None)


BOT = {"id": 99, "type": "Bot", "login": "feedback-test[bot]"}


def test_omitted_app_verified_by_trusted_bot_id():
    row = dict(ISSUE, user=BOT)
    del row["performed_via_github_app"]
    gh = fake(row)
    gh.slug = "feedback-test"
    gh.call.side_effect = [(row, None), (BOT, None), ([row], None)]
    assert gh.run(dict(JOB, phase="create")) == (row, None)
    assert gh.call.call_args.args == ("/users/feedback-test%5Bbot%5D",)
    assert gh.run(JOB) == (row, None)
    assert gh.call.call_count == 3


@pytest.mark.parametrize(
    "author, app, lookup",
    [
        (BOT, {"id": 11}, None),
        (BOT, {}, None),
        (dict(BOT, type="User"), None, None),
        (dict(BOT, id=100), None, BOT),
        (BOT, None, dict(BOT, type="User")),
        (BOT, None, dict(BOT, login="other[bot]")),
        (BOT, None, worker.Failure("denied", 60, True)),
    ],
)
def test_unverified_bot_never_authorizes_replay(author, app, lookup):
    row = dict(ISSUE, user=author, performed_via_github_app=app)
    gh = fake(row)
    gh.slug = "feedback-test"
    gh.call.side_effect = [
        (row, None),
        lookup if isinstance(lookup, Exception) else (lookup, None),
    ]
    with pytest.raises(worker.Failure) as err:
        gh.run(dict(JOB, phase="create"))
    assert not err.value.rejected
    assert gh.call.call_count == (1 if lookup is None else 2)


@pytest.mark.parametrize(
    "result",
    [
        dict(ISSUE, performed_via_github_app=None),
        dict(ISSUE, performed_via_github_app={"id": 11}),
        dict(ISSUE, title="other"),
        dict(ISSUE, body="other"),
    ],
)
def test_create_response_requires_exact_source_and_snapshot(result):
    gh = fake(result)
    with pytest.raises(worker.Failure) as err:
        gh.run(dict(JOB, phase="create"))
    assert not err.value.rejected
    gh.call.assert_called_once_with(gh.root + "/issues", SNAP)


def test_scan_limit(monkeypatch):
    gh = fake([ISSUE] + [{"body": "different"}] * 99)
    monkeypatch.setattr(worker.time, "sleep", lambda _: None)
    with pytest.raises(worker.Failure, match="上限"):
        gh.run(JOB)
    assert gh.call.call_count == 30


@pytest.mark.parametrize(
    "fault",
    [
        "app",
        "app_id",
        "slug",
        "installation",
        "more_installations",
        "wrong_installation",
        "permissions",
        "missing_metadata",
        "suspended",
        "selection",
        "count",
        "id",
        "name",
        "grant",
        "extra_grant",
        "metadata_write",
        "issues",
        "private",
        "archived",
        "target",
    ],
)
def test_invalid_installation_never_posts(monkeypatch, fault):
    monkeypatch.setenv("GITHUB_APP_ID", "10")
    monkeypatch.setenv("GITHUB_INSTALLATION_ID", "20")
    monkeypatch.setenv(
        "GITHUB_REPOSITORY", worker.NAME if fault != "target" else "other/repo"
    )
    monkeypatch.setattr(worker, "jwt", lambda: "signed")
    permissions = {"issues": "write", "metadata": "read"}
    installation = {
        "id": 21 if fault == "installation" else 20,
        "app_id": 11 if fault == "app" else 10,
        "app_slug": "wrong" if fault == "slug" else "feedback-test",
        "suspended_at": "now" if fault == "suspended" else None,
        "repository_selection": "all" if fault == "selection" else "selected",
        "permissions": dict(permissions, contents="write")
        if fault == "permissions"
        else permissions,
    }
    repo = {
        "id": 1 if fault == "id" else worker.REPO,
        "full_name": "other/repo" if fault == "name" else worker.NAME,
        "has_issues": fault != "issues",
        "private": fault == "private",
        "archived": fault == "archived",
    }
    if fault == "missing_metadata":
        installation["permissions"] = {"issues": "write"}
    installations = [installation]
    if fault == "more_installations":
        installations.append(dict(installation, id=22))
    if fault == "wrong_installation":
        installations = [dict(installation, id=22)]
    grants = {
        "grant": {},
        "extra_grant": dict(permissions, contents="write"),
        "metadata_write": dict(permissions, metadata="write"),
    }
    gh = worker.GitHub()
    gh.call = Mock(
        side_effect=[
            ({"id": 11 if fault == "app_id" else 10, "slug": "feedback-test"}, None),
            (installation, None),
            (installations, None),
            ({"token": "probe"}, None),
            (
                {"total_count": 2 if fault == "count" else 1, "repositories": [repo]},
                None,
            ),
            (
                {
                    "token": "limited",
                    "permissions": grants.get(fault, permissions),
                },
                None,
            ),
            (repo, None),
        ]
    )
    with pytest.raises(worker.Failure):
        gh.prepare()
    assert not any(call.args[0].endswith("/issues") for call in gh.call.call_args_list)


def test_limit_is_shared_between_lanes(monkeypatch):
    from urllib.error import HTTPError

    gate = worker.Throttle()
    transport = Mock()
    transport.open.side_effect = HTTPError(
        "mock",
        403,
        "",
        {
            "Retry-After": "120",
            "X-RateLimit-Reset": str(int(time.time()) + 180),
            "X-RateLimit-Remaining": "0",
        },
        None,
    )
    monkeypatch.setattr(worker, "build_opener", lambda *_: transport)
    for _ in range(2):
        gh = worker.GitHub(gate)
        gh.token = "fake"
        with pytest.raises(worker.Failure) as err:
            gh.call("/mock")
        assert err.value.rejected and err.value.delay >= 179
    transport.open.assert_called_once()
    assert (
        worker.rate_delay({"Retry-After": formatdate(time.time() + 150, usegmt=True)})
        >= 149
    )


def test_preflight_cannot_run_when_active(monkeypatch):
    monkeypatch.setenv("FEEDBACK_GITHUB", "1")
    with pytest.raises(worker.Failure, match="暂停"):
        worker.preflight()

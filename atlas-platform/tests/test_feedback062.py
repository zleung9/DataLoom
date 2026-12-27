"""Offline contract tests for the v0.6.2 Issue snapshot boundary."""

import pytest
from fastapi import FastAPI, HTTPException
from types import SimpleNamespace

from apps.api.modules.feedback import (
    NAME,
    IssueBinding,
    agent_stage_change,
    router,
    validate_issue_binding,
)


def test_agent_routes_are_exposed_without_a_github_client():
    app = FastAPI()
    app.include_router(
        router(
            SimpleNamespace(
                db_session=lambda: None,
                authenticate_session=lambda db, authorization: None,
            )
        )
    )
    paths = set(app.openapi()["paths"])
    assert "/api/v1/feedback/{id}/github" in paths
    assert "/api/v1/feedback/{id}/agent-state" in paths


def test_issue_binding_requires_allowlisted_repository_and_canonical_url():
    valid = IssueBinding(
        github_repo=NAME,
        github_issue_number=4,
        github_issue_url=f"https://github.com/{NAME}/issues/4",
    )
    validate_issue_binding(valid)
    with pytest.raises(HTTPException) as wrong_repo:
        validate_issue_binding(valid.model_copy(update={"github_repo": "someone/else"}))
    assert wrong_repo.value.status_code == 422
    with pytest.raises(HTTPException) as wrong_url:
        validate_issue_binding(valid.model_copy(update={"github_issue_url": "https://github.com/zleung9/DataLoom/issues/5"}))
    assert wrong_url.value.status_code == 422


def test_stage_updates_are_forward_only_with_explicit_blocked_recovery():
    agent_stage_change("discussion", "proposal_confirmed")
    agent_stage_change("proposal_confirmed", "blocked")
    agent_stage_change("blocked", "approved_for_implementation")
    with pytest.raises(HTTPException) as invalid:
        agent_stage_change("proposal_confirmed", "completed")
    assert invalid.value.status_code == 409

import hashlib
from datetime import datetime, timezone
from types import SimpleNamespace
import uuid

import pytest
from fastapi import HTTPException

from services.backend.app import main
from services.backend.app.main import _match_set_superseded_active_models


def test_joint_match_set_promotion_retires_both_policy_lines_and_legacy_independent():
    active = [
        SimpleNamespace(model_name="match_line"),
        SimpleNamespace(model_name="set_line"),
        SimpleNamespace(model_name="tennis_independent_boosting"),
        SimpleNamespace(model_name="unrelated_tennis_model"),
    ]
    policy = SimpleNamespace(
        match_model="match_line match_v1",
        set_model="set_line set_v1",
    )

    selected = _match_set_superseded_active_models(active, policy)

    assert selected == active[:3]


def test_joint_match_set_promotion_handles_same_policy_line_once():
    active = [
        SimpleNamespace(model_name="shared_line"),
        SimpleNamespace(model_name="unrelated_tennis_model"),
    ]
    policy = SimpleNamespace(
        match_model="shared_line v1",
        set_model="shared_line v1",
    )

    selected = _match_set_superseded_active_models(active, policy)

    assert selected == active[:1]


class _FakeQuery:
    def __init__(self, result):
        self.result = result

    def filter(self, *conditions):
        return self

    def one_or_none(self):
        return self.result

    def all(self):
        return self.result


class _FakeSession:
    def __init__(self, candidate, active):
        self.candidate = candidate
        self.active = active
        self.query_count = 0
        self.commit_count = 0

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def query(self, model):
        self.query_count += 1
        return _FakeQuery(self.candidate if self.query_count == 1 else self.active)

    def commit(self):
        self.commit_count += 1


class _FakeModelVersion:
    id = uuid.uuid4()
    sport_code = "tennis"
    status = "ACTIVE"


def test_match_set_promote_binds_release_hash_and_retires_both_old_targets_atomically(tmp_path, monkeypatch):
    artifact = tmp_path / "winner.joblib"
    artifact.write_bytes(b"frozen checkpoint bytes")
    digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
    candidate = SimpleNamespace(
        id=uuid.uuid4(),
        model_name="tennis_independent_match_set",
        version_tag="tennis_v1.0.0",
        sport_code="tennis",
        status="SHADOW",
        artifact_path=str(artifact),
        metrics={
            "checkpoint_sha256": digest,
            "match_set_release": {"status": "passed", "checkpoint_sha256": digest},
        },
    )
    def prior_model(name, tag, filename):
        path = tmp_path / filename
        path.write_bytes(filename.encode())
        return SimpleNamespace(id=uuid.uuid4(), model_name=name, version_tag=tag,
            market="match_winner", artifact_path=str(path), status="ACTIVE")

    prior_match = prior_model("match_line", "match_v2.0.0", "match.joblib")
    prior_set = prior_model("set_line", "set_v2.0.0", "set.joblib")
    prior_independent = prior_model("tennis_independent_boosting", "tennis_v1.0.0", "independent.joblib")
    unrelated = SimpleNamespace(model_name="unrelated_line", status="ACTIVE")
    active = [prior_match, prior_set, prior_independent, unrelated]
    session = _FakeSession(candidate, active)
    monkeypatch.setattr(main, "SessionLocal", lambda: session)
    monkeypatch.setattr(main, "ModelVersion", _FakeModelVersion)
    monkeypatch.setattr(main, "_match_set_superseded_active_models", lambda rows: rows[:3])

    result = main.promote_shadow_model(main.ShadowPromoteRequest(
        sport_code="tennis", model_version_id=str(candidate.id)
    ))

    assert result["status"] == "promoted"
    assert candidate.status == "ACTIVE"
    assert [row.status for row in active] == ["RETIRED", "RETIRED", "RETIRED", "ACTIVE"]
    assert len(candidate.metrics["match_set_rollback_predecessors"]) == 3
    assert session.commit_count == 1


def test_match_set_force_cannot_bypass_release_gate(tmp_path, monkeypatch):
    candidate = SimpleNamespace(
        id=uuid.uuid4(),
        model_name="tennis_independent_match_set",
        version_tag="tennis_v1.0.0",
        sport_code="tennis",
        status="SHADOW",
        metrics={},
    )
    session = _FakeSession(candidate, [])
    monkeypatch.setattr(main, "SessionLocal", lambda: session)
    monkeypatch.setattr(main, "ModelVersion", _FakeModelVersion)

    with pytest.raises(HTTPException, match="force is disabled"):
        main.promote_shadow_model(main.ShadowPromoteRequest(
            sport_code="tennis", model_version_id=str(candidate.id), force=True
        ))

    assert candidate.status == "SHADOW"
    assert session.commit_count == 0


@pytest.mark.parametrize("tamper_prior", [False, True])
def test_match_set_rollback_by_uuid_restores_saved_pair_and_fails_closed_on_hash_change(
    tmp_path, monkeypatch, tamper_prior
):
    class Field:
        def __eq__(self, other):
            return self

        def in_(self, values):
            return self

        def startswith(self, value):
            return self

    class ModelVersion:
        id = Field()
        sport_code = Field()
        status = Field()
        created_at = Field()
        version_tag = Field()

    def prior_model(name, tag, filename):
        path = tmp_path / filename
        path.write_bytes(filename.encode())
        return SimpleNamespace(id=uuid.uuid4(), model_name=name, version_tag=tag,
            market="match_winner", artifact_path=str(path), status="RETIRED", metrics={})

    prior_match = prior_model("match_line", "match_v2.0.0", "old-match.joblib")
    prior_set = prior_model("set_line", "set_v2.0.0", "old-set.joblib")
    predecessors = []
    for row in (prior_match, prior_set):
        predecessors.append({
            "model_version_id": str(row.id),
            "model_name": row.model_name,
            "version_tag": row.version_tag,
            "market": row.market,
            "artifact_path": row.artifact_path,
            "checkpoint_sha256": hashlib.sha256(tmp_path.joinpath(row.artifact_path.split("/")[-1]).read_bytes()).hexdigest(),
        })
    active_candidate = SimpleNamespace(
        id=uuid.uuid4(), model_name="tennis_independent_match_set", version_tag="tennis_v1.0.0",
        status="ACTIVE", sport_code="tennis", metrics={"match_set_rollback_predecessors": predecessors},
    )
    if tamper_prior:
        tmp_path.joinpath("old-set.joblib").write_bytes(b"changed after promotion")

    class Query:
        def __init__(self, result):
            self.result = result

        def filter(self, *conditions):
            return self

        def order_by(self, *conditions):
            return self

        def first(self):
            return self.result

        def all(self):
            return self.result

        def one_or_none(self):
            return self.result

    class Session:
        def __init__(self):
            self.results = [active_candidate, [prior_match, prior_set], prior_match]
            self.commit_count = 0
            self.query_index = 0

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def query(self, model):
            result = self.results[self.query_index]
            self.query_index += 1
            return Query(result)

        def commit(self):
            self.commit_count += 1

    session = Session()
    monkeypatch.setattr(main, "SessionLocal", lambda: session)
    monkeypatch.setattr(main, "ModelVersion", ModelVersion)
    monkeypatch.setattr(main, "desc", lambda value: value)

    request = main.ModelRollbackRequest(sport_code="tennis", model_version_id=str(prior_match.id))
    if tamper_prior:
        with pytest.raises(HTTPException) as raised:
            main.rollback_model_version(request)
        assert raised.value.status_code == 400
        assert raised.value.detail["error"] == "MATCH_SET_ROLLBACK_CHECKPOINT_CHANGED"
        assert active_candidate.status == "ACTIVE"
        assert [prior_match.status, prior_set.status] == ["RETIRED", "RETIRED"]
        assert session.commit_count == 0
        return

    result = main.rollback_model_version(request)

    assert result["status"] == "rolled_back"
    assert active_candidate.status == "RETIRED"
    assert [prior_match.status, prior_set.status] == ["ACTIVE", "ACTIVE"]
    assert {row["model_version_id"] for row in result["restored_active_versions"]} == {
        str(prior_match.id), str(prior_set.id)
    }
    assert session.commit_count == 1

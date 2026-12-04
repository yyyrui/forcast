"""K8s 部署紀錄與回滾：不連真的叢集，用 kubernetes 套件的資料類別組出假的 ReplicaSet。"""

from datetime import UTC, datetime
from types import SimpleNamespace

import mongomock
import pytest
from fastapi.testclient import TestClient
from kubernetes import client

from app.db import INCIDENTS, get_db
from app.main import app
from app.services.deployments import related_deployment
from app.services.k8s import CHANGE_CAUSE, REVISION, DeploymentHistory, RollbackError, get_deployment_history


def replica_set(revision: int, created: datetime, version: str, fault: str, owner: str = "demo-app"):
    return client.V1ReplicaSet(
        metadata=client.V1ObjectMeta(
            name=f"{owner}-{revision}",
            annotations={REVISION: str(revision), CHANGE_CAUSE: f"{version} 部署"},
            creation_timestamp=created,
            owner_references=[client.V1OwnerReference(api_version="apps/v1", kind="Deployment", name=owner, uid="x")],
        ),
        spec=client.V1ReplicaSetSpec(
            selector=client.V1LabelSelector(match_labels={"app": owner}),
            template=client.V1PodTemplateSpec(
                metadata=client.V1ObjectMeta(labels={"app": owner, "pod-template-hash": f"hash{revision}"}),
                spec=client.V1PodSpec(
                    containers=[
                        client.V1Container(
                            name=owner,
                            image="aiops-api:local",
                            env=[
                                client.V1EnvVar(name="APP_VERSION", value=version),
                                client.V1EnvVar(name="FAULT_RATE", value=fault),
                            ],
                        )
                    ]
                ),
            ),
        ),
    )


class FakeApps:
    """只實作用到的三個 AppsV1Api 方法。patch 之後 revision 加一，和真的 K8s 一樣。"""

    api_client = client.ApiClient()

    def __init__(self, replica_sets, current: int):
        self.replica_sets = replica_sets
        self.current = current
        self.patches = []

    def list_namespaced_replica_set(self, namespace):
        return client.V1ReplicaSetList(items=self.replica_sets)

    def read_namespaced_deployment(self, name, namespace):
        # 只會用到 metadata.annotations（新版 kubernetes 套件的 V1Deployment 一定要帶 spec，這裡用不到）
        return SimpleNamespace(metadata=client.V1ObjectMeta(annotations={REVISION: str(self.current)}))

    def patch_namespaced_deployment(self, name, namespace, body):
        self.patches.append(body)
        self.current += 1


V1_TIME = datetime(2026, 12, 4, 1, 0, tzinfo=UTC)
BAD_TIME = datetime(2026, 12, 4, 2, 28, tzinfo=UTC)


@pytest.fixture
def apps():
    return FakeApps(
        [
            replica_set(2, BAD_TIME, "v1.1", "0.3"),
            replica_set(1, V1_TIME, "v1.0", "0"),
            replica_set(1, V1_TIME, "v9", "0", owner="other-app"),  # 別的 Deployment 的，不算
        ],
        current=2,
    )


def test_history_reads_replica_sets(apps):
    records = DeploymentHistory(apps, "aiops", "demo-app").history()
    assert [(r["revision"], r["version"], r["timestamp"]) for r in records] == [
        (1, "v1.0", "2026-12-04 01:00:00"),
        (2, "v1.1", "2026-12-04 02:28:00"),
    ]
    assert records[1]["service"] == "demo-app"
    assert records[1]["description"] == "v1.1 部署"


def test_related_deployment_carries_revision(apps):
    records = DeploymentHistory(apps, "aiops", "demo-app").history()
    related = related_deployment(records, datetime(2026, 12, 4, 2, 30, tzinfo=UTC))
    assert related["version"] == "v1.1"
    assert related["revision"] == 2
    assert related["minutes_after_deploy"] == 2.0


def test_rollback_restores_previous_template(apps):
    result = DeploymentHistory(apps, "aiops", "demo-app").rollback(2)
    assert (result["from_revision"], result["to_revision"]) == (2, 1)

    replace, annotate = apps.patches[0]
    assert replace["op"] == "replace" and replace["path"] == "/spec/template"
    template = replace["value"]
    env = {e["name"]: e["value"] for e in template["spec"]["containers"][0]["env"]}
    assert env == {"APP_VERSION": "v1.0", "FAULT_RATE": "0"}  # 換回好的版本
    assert "pod-template-hash" not in template["metadata"]["labels"]
    assert annotate["path"] == "/metadata/annotations/kubernetes.io~1change-cause"


def test_rollback_refuses_when_current_is_not_the_bad_revision(apps):
    apps.current = 3  # 已經有人回滾過或又部署了新版
    with pytest.raises(RollbackError, match="目前是 revision 3"):
        DeploymentHistory(apps, "aiops", "demo-app").rollback(2)
    assert apps.patches == []


def test_rollback_needs_a_previous_revision():
    apps = FakeApps([replica_set(1, V1_TIME, "v1.0", "0")], current=1)
    with pytest.raises(RollbackError, match="沒有可以回滾"):
        DeploymentHistory(apps, "aiops", "demo-app").rollback(1)


# ---------- API：POST /incidents/{id}/rollback ----------


@pytest.fixture
def api(apps):
    db = mongomock.MongoClient(tz_aware=True)["test"]
    db[INCIDENTS].insert_many(
        [
            {
                "_id": "bad",
                "dataset_id": "prom-demo_app_error_rate",
                "metric": "demo_app_error_rate",
                "start": BAD_TIME,
                "end": BAD_TIME,
                "peak_time": BAD_TIME,
                "peak_value": 0.3,
                "expected": 0.0,
                "score": 30.0,
                "direction": "spike",
                "points": 10,
                "status": "done",
                "created_at": BAD_TIME,
                "related_deployment": {
                    "timestamp": BAD_TIME,
                    "service": "demo-app",
                    "version": "v1.1",
                    "minutes_after_deploy": 2.0,
                    "revision": 2,
                },
            },
            {"_id": "nodeploy", "status": "done", "related_deployment": None},
        ]
    )
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_deployment_history] = lambda: DeploymentHistory(apps, "aiops", "demo-app")
    yield TestClient(app)
    app.dependency_overrides.clear()


def test_rollback_endpoint(api, apps):
    res = api.post("/incidents/bad/rollback")
    assert res.status_code == 200
    assert res.json()["rollback"]["to_revision"] == 1
    assert len(apps.patches) == 1

    # 再按一次：目前已經不是 revision 2，拒絕，不會再退一版
    assert api.post("/incidents/bad/rollback").status_code == 409
    assert len(apps.patches) == 1


def test_rollback_without_k8s_deployment_is_400(api):
    assert api.post("/incidents/nodeploy/rollback").status_code == 400


def test_rollback_outside_k8s_is_503(api):
    app.dependency_overrides[get_deployment_history] = lambda: None
    assert api.post("/incidents/bad/rollback").status_code == 503

"""K8s：讀 demo-app 的部署歷史（給規則式部署關聯用），以及回滾。

K8s 的 Deployment 每次改到 Pod 範本（換 image、改環境變數），就建一個新的 ReplicaSet，
上面記著：
- revision（第幾版，annotation deployment.kubernetes.io/revision）
- 建立時間（= 這一版的部署時間）
- 當時的 Pod 範本（image、環境變數）
- change-cause（部署說明，部署時用 kubectl annotate 寫上）
所以部署紀錄不用另外存，直接讀這些 ReplicaSet 就有。

回滾和 kubectl rollout undo 一樣：把 Deployment 的 Pod 範本換回上一版 ReplicaSet 的範本，
K8s 就會用舊範本滾動更新。

限制：回滾時 K8s 會「重用」舊的 ReplicaSet，只把它的 revision 改成最新的號碼，建立時間不變。
所以回滾那一次在部署紀錄裡看起來還是原本的時間；規則式關聯主要看「新版本」的部署，影響不大。

權限：API 用的 ServiceAccount 只能讀這個 namespace 的 ReplicaSet、讀和修改 demo-app 這一個 Deployment
（見 k8s/rbac.yaml），就算 API 被攻破也動不了其他服務。
"""

import logging
from datetime import UTC, datetime
from functools import lru_cache

from kubernetes import client, config

from app.config import settings

logger = logging.getLogger(__name__)

REVISION = "deployment.kubernetes.io/revision"
CHANGE_CAUSE = "kubernetes.io/change-cause"


class RollbackError(Exception):
    pass


def _revision(obj) -> int:
    return int((obj.metadata.annotations or {}).get(REVISION, 0))


class DeploymentHistory:
    def __init__(self, apps: client.AppsV1Api, namespace: str, deployment: str) -> None:
        self.apps = apps
        self.namespace = namespace
        self.deployment = deployment

    def _replica_sets(self) -> list:
        """這個 Deployment 底下的所有 ReplicaSet（用 ownerReferences 判斷是誰的），依 revision 排序。"""
        items = self.apps.list_namespaced_replica_set(self.namespace).items
        owned = [
            rs
            for rs in items
            if any(
                ref.kind == "Deployment" and ref.name == self.deployment for ref in rs.metadata.owner_references or []
            )
        ]
        return sorted(owned, key=_revision)

    def history(self) -> list[dict]:
        """部署紀錄，格式和 data/simulated/deployments.json 一樣，再多一個 revision。

        timestamp 是 ReplicaSet 建立的時間。回滾時 K8s 沿用舊的 ReplicaSet（revision 改成最新），
        時間不會更新，所以回滾那一筆的時間是「那個版本第一次部署」的時間；回滾時間寫在 description。
        """
        records = []
        for rs in self._replica_sets():
            container = rs.spec.template.spec.containers[0]
            env = {e.name: e.value for e in container.env or []}
            records.append(
                {
                    # 不帶時區的 UTC 字串，和模擬資料同格式，related_deployment() 直接能用
                    "timestamp": rs.metadata.creation_timestamp.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S"),
                    "service": self.deployment,
                    "version": env.get("APP_VERSION") or container.image,
                    "revision": _revision(rs),
                    "commit": None,
                    "author": None,
                    "description": (rs.metadata.annotations or {}).get(CHANGE_CAUSE, ""),
                }
            )
        return records

    def current_revision(self) -> int:
        return _revision(self.apps.read_namespaced_deployment(self.deployment, self.namespace))

    def rollback(self, bad_revision: int) -> dict:
        """把 Deployment 退回 bad_revision 的前一版。

        只在「目前跑的還是 bad_revision」時才回滾：如果已經有人回滾過、或又部署了新版本，
        再退一版可能會退到錯的版本，所以拒絕（由人確認現況後再處理）。
        """
        current = self.current_revision()
        if current != bad_revision:
            raise RollbackError(
                f"目前是 revision {current}，不是事件相關的 revision {bad_revision}（可能已經回滾過或有新部署）"
            )
        previous = [rs for rs in self._replica_sets() if _revision(rs) < bad_revision]
        if not previous:
            raise RollbackError(f"revision {bad_revision} 之前沒有可以回滾的版本")
        target = previous[-1]

        template = self.apps.api_client.sanitize_for_serialization(target.spec.template)
        # pod-template-hash 是 K8s 自己加在 ReplicaSet 上的標籤，Deployment 的範本不能帶
        template.get("metadata", {}).get("labels", {}).pop("pod-template-hash", None)
        note = f"AIOps 回滾：revision {bad_revision} → {_revision(target)}（{datetime.now(UTC):%Y-%m-%d %H:%M} UTC）"
        # JSON Patch 的 replace：整個範本換掉（不是合併），和 kubectl rollout undo 一樣。
        # annotation 名稱裡的 / 要寫成 ~1
        patch = [
            {"op": "replace", "path": "/spec/template", "value": template},
            {"op": "add", "path": "/metadata/annotations/kubernetes.io~1change-cause", "value": note},
        ]
        self.apps.patch_namespaced_deployment(self.deployment, self.namespace, patch)
        logger.warning(note)
        return {"from_revision": bad_revision, "to_revision": _revision(target), "note": note}


@lru_cache
def get_deployment_history() -> DeploymentHistory | None:
    """有設定 K8S_TARGET_DEPLOYMENT（在 K8s 裡跑）才啟用；docker compose 時是 None，改用模擬資料。"""
    if not settings.k8s_target_deployment:
        return None
    # 用 Pod 掛進來的 ServiceAccount token 連 K8s API，不需要 kubeconfig
    config.load_incluster_config()
    return DeploymentHistory(client.AppsV1Api(), settings.k8s_namespace, settings.k8s_target_deployment)

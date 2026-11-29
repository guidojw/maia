#!/bin/bash
# Turns the Proxmox backup of the disk of a volume of the ssd-retain StorageClass on or off, see the README.
# It recreates the PersistentVolume with the backup option in its volume attributes, the disk and the claim stay.
# Usage: set-volume-backup.sh <namespace> <persistentvolumeclaim> on|off [--dry-run]
set -euo pipefail

if [[ $# -lt 3 || $# -gt 4 ]]; then
  echo "Usage: $0 <namespace> <persistentvolumeclaim> on|off [--dry-run]" >&2
  exit 1
fi

NAMESPACE=$1
PVC=$2
case $3 in
  on) WANTED=1 ;;
  off) WANTED=0 ;;
  *)
    echo "Usage: $0 <namespace> <persistentvolumeclaim> on|off [--dry-run]" >&2
    exit 1
    ;;
esac
DRY_RUN=false
[[ ${4:-} == "--dry-run" ]] && DRY_RUN=true

PV=$(kubectl get pvc --namespace "${NAMESPACE}" "${PVC}" -o jsonpath='{.spec.volumeName}')
if [[ -z ${PV} ]]; then
  echo "${NAMESPACE}/${PVC} is not bound to a volume." >&2
  exit 1
fi

# Deleting a PersistentVolume with another policy deletes the disk too.
RECLAIM_POLICY=$(kubectl get pv "${PV}" -o jsonpath='{.spec.persistentVolumeReclaimPolicy}')
if [[ ${RECLAIM_POLICY} != "Retain" ]]; then
  echo "${PV} has the reclaim policy ${RECLAIM_POLICY}, not Retain." >&2
  exit 1
fi

CURRENT=$(kubectl get pv "${PV}" -o jsonpath='{.spec.csi.volumeAttributes.backup}')
if [[ ${CURRENT} == "${WANTED}" ]]; then
  echo "${PV} (${NAMESPACE}/${PVC}) already has the backup $3."
  exit 0
fi

pods_using_pvc() {
  kubectl get pods --namespace "${NAMESPACE}" -o json |
    jq -r --arg pvc "${PVC}" '.items[]
      | select(.status.phase != "Succeeded" and .status.phase != "Failed")
      | select(any(.spec.volumes[]?; .persistentVolumeClaim.claimName == $pvc))
      | .metadata.name'
}

# Pods that were just scaled down are still shutting down for a moment.
for _ in $(seq 1 36); do
  PODS=$(pods_using_pvc)
  [[ -z ${PODS} || ${DRY_RUN} == true ]] && break
  sleep 5
done
if [[ -n ${PODS} ]]; then
  echo "These pods still use ${NAMESPACE}/${PVC}, scale them down first:" >&2
  echo "${PODS}" >&2
  exit 1
fi

NEW_PV=$(kubectl get pv "${PV}" -o json |
  jq --arg backup "${WANTED}" '{apiVersion, kind,
       metadata: (.metadata | {name, annotations, labels} | with_entries(select(.value != null))),
       spec: (.spec | .claimRef |= {apiVersion, kind, name, namespace, uid} | .csi.volumeAttributes.backup = $backup)}')

if [[ ${DRY_RUN} == true ]]; then
  echo "${NEW_PV}"
  exit 0
fi

# The disk is detached from the VM a moment after the last pod is gone.
for _ in $(seq 1 24); do
  ATTACHMENTS=$(kubectl get volumeattachment -o json |
    jq -r --arg pv "${PV}" '.items[] | select(.spec.source.persistentVolumeName == $pv) | .metadata.name')
  [[ -z ${ATTACHMENTS} ]] && break
  sleep 5
done
if [[ -n ${ATTACHMENTS} ]]; then
  echo "${PV} is still attached to a node (${ATTACHMENTS})." >&2
  exit 1
fi

BACKUP_FILE="${TMPDIR:-/tmp}/${PV}.json"
kubectl get pv "${PV}" -o json > "${BACKUP_FILE}"
echo "Saved the old ${PV} in ${BACKUP_FILE}."

# The pv-protection finalizer keeps the volume while the claim is bound, and comes back if it is removed before the delete.
kubectl delete pv "${PV}" --wait=false
kubectl patch pv "${PV}" --type merge --patch '{"metadata":{"finalizers":null}}'
kubectl wait --for=delete "pv/${PV}" --timeout=60s
echo "${NEW_PV}" | kubectl create -f -
kubectl wait --for=jsonpath='{.status.phase}'=Bound "pv/${PV}" --timeout=60s
echo "${PV} (${NAMESPACE}/${PVC}) has the backup $3."

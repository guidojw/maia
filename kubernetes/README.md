Kubernetes
================

Configuration files for my k3s cluster.

This repository uses the k3s-ansible playbook at: https://github.com/guidojw/k3s-ansible

## Provisioning cluster
Run the playbook with:
```sh
ansible-playbook site.yml -i inventory/my-cluster/hosts.ini --ask-become-pass
```

Then, copy the kubeconfig from the server:
```sh
scp user@maya:~/.kube/config ~/.kube/config
```

Then, apply the namespaces and the service-accounts templates:
```sh
kubectl apply -f kubernetes/namespaces.yaml kubernetes/service-accounts.yaml
```

Now you can get a kubeconfig for continuous deployment (i.e. GitHub Actions) by running:
```sh
./kubernetes/bin/get-service-account-config.sh
```

This wil output the kubeconfig to file `github-actions` in the project root.
If necessary, change the IP address in the cluster server config to an external domain/IP and then save it in a GitHub Actions secret.

## Storage

The volumes come from two kinds of StorageClass, both installed by the Ansible role `k3s_post`.

- **Proxmox CSI** (`ssd`, `ssd-retain`, `bulk`, `bulk-retain`): every volume is a disk of the `maia` VM on Proxmox. The classes with `-retain` keep the disk when the claim is deleted, `ssd` is the default class. At most 29 volumes can be attached to the VM at the same time (SCSI slots 1 to 29, a limit of the driver), the node label `csi.proxmox.sinextra.dev/max-volume-attachments` allows that many and the role restarts the CSI node plugin when it sets it, the driver reads the label when it starts.
- **local-path** (`local-path`): a volume is a directory under `/opt/local-path-provisioner` on the node's disk, so it uses no SCSI slot. It is removed with its claim, it can only be used on that node, its size is not enforced (a volume can fill the disk of the node) and it can't really be expanded. Use it for data you can lose. The role installs the provisioner with its own Helm chart and keeps `--disable local-storage` in the k3s arguments, as the k3s one would make its own class the default class. The class is not the default, so a claim without a class still gets `ssd`.

## Backing up volumes

The disks of the volumes of the `ssd-retain` StorageClass are disks of the `maia` VM on Proxmox (`vm-9999-pvc-<id>`), so Proxmox backs them up with the VM when their `backup` option is on. The driver's default is off, as restoring a VM with such disks is not straightforward, see below. It is on for the volumes of `ssd-retain` that hold databases and the configuration of the apps, and off for `ssd`, `bulk` and `bulk-retain`, and for the SeaweedFS ssd volume (`data-seaweedfs-volume-ssd-0`): it is the fast tier of the object storage, so bulk data like the rest of SeaweedFS, and only in `ssd-retain` because of the disk type. Turn it off for a volume like that with the script below. Only the disks that are attached to the VM at the time of the backup are in it, a disk is attached while a pod uses the volume.

- **New volumes:** the `ssd-retain` StorageClass has the parameter `backup: "true"`, set in [install_proxmox_csi_plugin.yml](../ansible/roles/k3s_post/tasks/install_proxmox_csi_plugin.yml). The parameters of a StorageClass can't be changed, so on a cluster that already has the class, delete it first and run the Ansible role again. The volumes are not affected by this: `kubectl delete storageclass ssd-retain`. Provisioning with that class fails until it is back.
- **Existing volumes:** their disks keep the option they were created with. The driver takes the options of a disk from the volume attributes stored in the PersistentVolume each time it attaches the disk, and those can't be changed, so a change made to the running disk (for example with a `VolumeAttributesClass`) is lost when the volume is detached, for example after a pod restarts (from reading the driver code, not tested). To keep it, [set-volume-backup.sh](bin/set-volume-backup.sh) recreates the PersistentVolume with `backup: "1"` (or `"0"` to turn it off) in its attributes: `./kubernetes/bin/set-volume-backup.sh <namespace> <persistentvolumeclaim> on|off`, add `--dry-run` to see the new PersistentVolume first. The disk and the PersistentVolumeClaim, with its data, labels and owner, stay as they are. Scale down everything that uses the volume first, the script waits for the pods and then for the disk to be detached, and gives up if they are still there. It also refuses a volume whose reclaim policy is not `Retain`, as deleting that PersistentVolume would delete the disk. It saves the old PersistentVolume as `<pv name>.json` in `$TMPDIR` (`/tmp` if that is not set). Do it one volume at a time:

  1. **Find what uses the volume:** the pods that mount the claim, and what owns them (a Deployment through its ReplicaSet, a StatefulSet or a CloudNativePG `Cluster`):

     ```sh
     kubectl get pods -n <namespace> -o json | jq -r '.items[] | select(any(.spec.volumes[]?; .persistentVolumeClaim.claimName == "<persistentvolumeclaim>")) | .metadata.name'
     kubectl get pod -n <namespace> <pod> -o jsonpath='{range .metadata.ownerReferences[*]}{.kind}/{.name}{"\n"}{end}'
     ```

  2. **Scale it down:** write down the current replicas first, to start it again with the same number:

     ```sh
     kubectl get -n <namespace> <deploy|statefulset>/<name> -o jsonpath='{.spec.replicas}{"\n"}'
     kubectl scale -n <namespace> <deploy|statefulset>/<name> --replicas 0
     ```

     Scale all the workloads that mount the claim, `kubectl scale` takes several (`deploy/a deploy/b`). For a CloudNativePG cluster, hibernate it instead: `kubectl annotate -n <namespace> cluster.postgresql.cnpg.io/<cluster> cnpg.io/hibernation=on --overwrite`. Its pod can take three minutes or more to stop, as it waits for open connections (`smartShutdownTimeout`, 180 seconds by default), so scale the apps that use the database down first to speed it up.

  3. **Run the script:** `./kubernetes/bin/set-volume-backup.sh <namespace> <persistentvolumeclaim> on|off`. It waits up to three minutes for the pods to be gone and up to two for the disk to be detached, so it can run right after the scale down.

  4. **Start it again:** `kubectl scale -n <namespace> <deploy|statefulset>/<name> --replicas <replicas>`. For a CloudNativePG cluster: `kubectl annotate -n <namespace> cluster.postgresql.cnpg.io/<cluster> cnpg.io/hibernation=off --overwrite`, then `kubectl wait -n <namespace> cluster.postgresql.cnpg.io/<cluster> --for=condition=Ready --timeout=5m`. While the volume is swapped, the claim is lost for a moment and the cluster can report `Cluster is unrecoverable and needs manual intervention`. It was healthy again after it resumed, so look at `kubectl get cluster.postgresql.cnpg.io -n <namespace>` again before you act on it.

  5. **Check:** the volume should have `backup` `1`, and the Backup option of its disk in the Proxmox web UI should be on:

     ```sh
     kubectl get pv -o custom-columns=NAME:.metadata.name,CLAIM:.spec.claimRef.name,NAMESPACE:.spec.claimRef.namespace,CLASS:.spec.storageClassName,BACKUP:.spec.csi.volumeAttributes.backup
     ```

  The script was used for the nine volumes of `ssd-retain` that existed when the class got `backup: "true"`, and tested on throwaway volumes before that.
- **Consistency:** a backup of a running VM is crash-consistent, with the guest agent the file systems are frozen for a moment. PostgreSQL recovers from that with its write-ahead log, which has not been tested here.

### Restoring

The names of the disks are the way back. The config in each backup (`qemu-server.conf`) lists the disks of the VM by slot with the name they had, for example `scsi5: ssd:vm-9999-pvc-<id>,...`, and the name is the last part of `volumeHandle` of the PersistentVolume. Show the config in the web UI of Proxmox Backup Server or Proxmox (Show Configuration of the backup), or run `proxmox-backup-client restore vm/<vmid>/<time> qemu-server.conf - --repository <repository>`. To know which volume belongs to which PersistentVolumeClaim, keep the output of the following command somewhere outside the cluster:

```sh
kubectl get pv -o custom-columns=NAME:.metadata.name,CLAIM:.spec.claimRef.name,NAMESPACE:.spec.claimRef.namespace,SIZE:.spec.capacity.storage,HANDLE:.spec.csi.volumeHandle
```

None of the following has been tested, try it with a test volume (a PersistentVolumeClaim with the class, a file on it, a backup, remove the file) before you need it.

1. **A few files of a volume:** in the web UI of Proxmox Backup Server open the snapshot of the VM and use File Restore on the disk of the volume (the slot in the config tells which), download the files, scale the app down, copy them back into the volume with a pod and scale it up. This works for ext4 file systems on the disk, which the driver creates.
2. **A whole volume:** scale the app down, restore the disk to a temporary VM with another VM ID using `qmrestore`, detach it from that VM, and give it the original name `vm-9999-pvc-<id>` on the storage with the tools of that storage (`lvrename`, `zfs rename` or `mv`, depending on its type), replacing the broken disk. Then scale the app up, the driver attaches the volume under that name.
3. **The whole VM:** restore the VM from the backup. The disks of the volumes come back as `vm-<vmid>-disk-<n>` in the slots they had, while the PersistentVolumes in the restored cluster still point at `vm-9999-pvc-<id>`. Map every slot to its original name with the config of the backup and rename the disks, then start the VM. Volumes that were not in the backup (the `ssd`, `bulk` and `bulk-retain` ones) are not restored, their disks have to still exist on the storage under their original names.

## Removing cluster
Run the playbook with:
```sh
ansible-playbook reset.yml -i inventory/my-cluster/hosts.ini --ask-become-pass
```

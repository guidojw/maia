# Reloader

[Reloader](https://github.com/stakater/Reloader) restarts a workload when a ConfigMap or Secret that it names in an annotation changes.

Install/upgrade with:

```sh
helm upgrade --install --atomic --dependency-update -n reloader reloader reloader
```

- **Scope:** Reloader only watches the namespaces in `reloader.reloader.namespaces` and its own, and the chart creates a Role in each of them, no ClusterRole. A workload in another namespace is ignored until its namespace is added to the list, for example `--set 'reloader.reloader.namespaces={pihole,media}'`. With `reloader.reloader.watchGlobally=true` it watches every namespace, which needs read access to the Secrets and ConfigMaps of the whole cluster.
- **Only named resources:** a workload is only restarted for the ConfigMaps and Secrets in its own annotations, not for everything it mounts (`reloader.stakater.com/auto`).
- **Strategy:** `annotations` puts the change on the pod template as an annotation `reloader.stakater.com/last-reloaded-from` instead of an environment variable. A later `helm upgrade` of the workload keeps it and does not restart the pods again when nothing else changed.
- **Jobs:** Jobs and CronJobs are ignored.
- **Hardening:** the container drops all capabilities, has a read-only root file system, and has memory and CPU limits. It keeps the Kubernetes API token, as it needs it to watch and to update the workloads.
